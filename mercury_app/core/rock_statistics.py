"""Volume-weighted pore-throat statistics on the first intrusion branch."""
from __future__ import annotations

from dataclasses import dataclass
from math import erfc, sqrt
from statistics import NormalDist

import numpy as np

from .rock_core import PSI_TO_MPA, saturation_per_volume
from mercury_app.i18n import tr

METHODS = {"radius": "矩法 · 半径 r", "phi": "矩法 · Φ", "permeability": "渗透率贡献",
           "probability": "正态概率法"}
QUANTILES = (5, 16, 25, 50, 75, 84, 95)
PROBABILITY_TICKS = [(NormalDist().inv_cdf(q / 100), str(q)) for q in QUANTILES]
METRICS = {
    "radius": ("平均半径 (μm)", "标准差 (μm)", "偏度", "峰度 β₂", "变异系数 CV"),
    "phi": ("平均 Φ", "标准差 (Φ)", "偏度", "峰度 β₂"),
    "permeability": ("渗透率贡献峰位 (μm)", "渗透率贡献峰值 (%)", "孔喉分布峰位 (μm)", "孔喉分布峰值 (%)"),
    "probability": ("图解均值 DM (Φ)", "分选系数 Sp (Φ)", "图解偏度 Skp", "图解峰态 Kp",
                    *(f"Φ{q}" for q in QUANTILES)),
}


@dataclass
class RockStatistics:
    values: list
    x: np.ndarray
    y: np.ndarray
    domain: str
    note: str
    # Interval intrusion share on the same x, drawn beside the permeability contribution.
    y2: np.ndarray | None = None
    # True when the probability percentages are mercury saturations of the pore volume.
    saturation: bool = False

    def rows(self):
        return [*self.values, self.domain, self.note]


STATISTIC_TAIL = ("统计压力区间 (MPa)", "统计说明")


def statistic_keys(method):
    """Source-language headers (table keys); shown through tr()."""
    return [*METRICS[method], *STATISTIC_TAIL]


def statistic_headers(method):
    """The headers in the interface language (for exports)."""
    return [tr(header) for header in statistic_keys(method)]


def probability_axis(statistics):
    """Axis label for a probability plot, and a legend suffix per sample when the bases differ."""
    drawn = [s.saturation for s in statistics if s.x.size]
    if drawn and all(drawn):
        return tr("累计汞饱和度 (%)"), {}
    if not any(drawn):
        return tr("累计进汞份额 (%)"), {}
    return tr("累计百分比 (%，依据见图例)"), {True: tr("（汞饱和度）"), False: tr("（进汞份额）")}


def probability_ticks(curves):
    spans = [(min(y), max(y)) for y in curves if len(y)]
    if not spans:
        return PROBABILITY_TICKS
    lo, hi = min(a for a, b in spans), max(b for a, b in spans)
    if lo == hi or sum(lo <= z <= hi for z, _ in PROBABILITY_TICKS) >= 2:
        return PROBABILITY_TICKS
    ticks = []
    for z in np.linspace(lo, hi, 5):
        percent = 50 * erfc(-z / sqrt(2))
        label = f"{percent:.4g}" if percent < 99 else np.format_float_positional(percent, trim="-")
        ticks.append((z, label))
    return ticks


def intrusion_statistics_slice(result):
    """Use the first intrusion, starting where the initial pressure descent ends."""
    turns = np.flatnonzero(result.is_extrusion >= .5)
    end = int(turns[0]) if turns.size else len(result.pressure)
    start = 0
    while start + 1 < end and result.pressure[start + 1] < result.pressure[start]:
        start += 1
    return slice(start, end)


def _bounded_branch(p, v, phi, limits):
    if limits is None:
        return p, v, phi
    lo, hi = limits
    if lo == hi:
        raise ValueError(tr("统计选区的两个压力端点重合"))
    if not p[0] <= lo < hi <= p[-1]:
        raise ValueError(tr("统计区间超出首轮进汞实测范围"))
    keep = (p >= lo) & (p <= hi)
    xp, xv, xf = p[keep], v[keep], phi[keep]
    for edge, start in ((lo, True), (hi, False)):
        if np.any(p == edge):
            continue
        j = np.searchsorted(p, edge)
        t = np.log(edge / p[j - 1]) / np.log(p[j] / p[j - 1])
        ev = v[j - 1] + t * (v[j] - v[j - 1])
        ef = phi[j - 1] + t * (phi[j] - phi[j - 1])
        xp = np.r_[edge, xp] if start else np.r_[xp, edge]
        xv = np.r_[ev, xv] if start else np.r_[xv, ev]
        xf = np.r_[ef, xf] if start else np.r_[xf, ef]
    return xp, xv, xf


def _percentile(phi, percent, q):
    if not percent[0] <= q <= percent[-1]:
        return np.nan
    j = np.searchsorted(percent, q)
    if percent[j] == q:
        return phi[j]
    return np.interp(q, percent[j-1:j+1], phi[j-1:j+1])


def _ratio(a, b):
    return a / b if b > 0 else np.nan


def _probability_curve(phi, percent):
    # Clip the two infinite tails for display only. Scale each cutoff to the
    # measured range so a valid curve entirely below 0.1% or above 99.9% survives.
    lo, hi = max(0., percent[0]), min(100., percent[-1])
    if hi <= lo:
        return np.empty(0), np.empty(0)
    lower = max(lo, .001 * hi)
    upper = min(hi, 100 - .001 * (100 - lo))
    levels = {lower, upper, *(q for q in QUANTILES if lower <= q <= upper)}
    inside = (percent >= lower) & (percent <= upper)
    points = set(zip(percent[inside], phi[inside]))
    points.update((q, _percentile(phi, percent, q)) for q in levels)
    points = sorted((q, value) for q, value in points if 0 < q / 100 < 1)
    normal = NormalDist()
    return (np.array([value for _, value in points]),
            np.array([normal.inv_cdf(q / 100) for q, _ in points]))


def analyze_statistics(result, method):
    inputs = result.core_inputs
    limits = inputs.stat_ranges.get(method)
    domain = tr("完整进汞段") if limits is None else f"{limits[0]:.8g} – {limits[1]:.8g}"

    notes = []

    def unavailable(reason):
        return RockStatistics([np.nan] * len(METRICS[method]), np.empty(0), np.empty(0),
                              domain, tr("；").join([*notes, reason]))

    branch = intrusion_statistics_slice(result)
    p = result.pressure[branch] * PSI_TO_MPA
    d = result.diameter[branch]
    v = result.cum_volume[branch]
    if branch.start:
        notes.append(tr("已从起始降压后的最低压力点开始统计，略过前 {0} 个点", branch.start))
    if len(p) < 2:
        return unavailable(tr("首轮进汞段不足两个测量点"))
    if not np.all(np.isfinite(p) & (p > 0) & np.isfinite(d) & (d > 0) & np.isfinite(v)):
        return unavailable(tr("进汞段含无效压力、孔径或孔容"))
    if np.any(np.diff(p) < 0) or np.any(np.diff(d) > 0):
        return unavailable(tr("进汞段压力或孔径次序异常"))
    if limits is None:
        domain = tr("{0:.8g} – {1:.8g}（完整）", p[0], p[-1])
    if inputs.monotone_volume and np.any(np.diff(v) < 0):
        envelope = np.maximum.accumulate(v)
        drops = np.count_nonzero(np.diff(v) < 0)
        notes.append(tr("首轮进汞有 {0} 处孔容回落，已取单调包络（最大修正 {1:.6g} mL/g）", drops, (envelope - v).max()))
        v = envelope
    phi = -np.log2(d / 1e6)  # Φ uses diameter in mm, SMP stores diameter in nm.
    try:
        p, v, phi = _bounded_branch(p, v, phi, limits)
    except ValueError as exc:
        return unavailable(str(exc))
    dv = np.diff(v)
    if np.any(dv < 0):
        return unavailable(tr("选区累计孔容回落，可在预处理中启用单调包络"))
    total = v[-1] - v[0]
    if total <= 0:
        return unavailable(tr("选区无进汞增量"))

    if method == "probability":
        per_volume = saturation_per_volume(result)
        if np.isfinite(per_volume):
            # A selection limits which points take part. Their saturations stay as measured.
            percent = per_volume * v
            notes.append(tr("按汞饱和度计（孔隙度 {0:g}%）", inputs.porosity_percent))
        else:
            percent = 100 * ((v - v[0]) / total)
            notes.append(tr("按选区进汞增量归一"))
        quantiles = [_percentile(phi, percent, q) for q in QUANTILES]
        q05, q16, q25, q50, q75, q84, q95 = quantiles
        inner_span = q84 - q16
        outer_span = q95 - q05
        graphic_mean = (q16 + q50 + q84) / 3
        sorting = inner_span / 4 + outer_span / 6.6
        skewness = (_ratio(q84 + q16 - 2 * q50, 2 * inner_span)
                    + _ratio(q95 + q05 - 2 * q50, 2 * outer_span))
        kurtosis = _ratio(outer_span, 2.44 * (q75 - q25))
        values = [graphic_mean, sorting, skewness, kurtosis, *quantiles]
        missing = [f"Φ{q}" for q, value in zip(QUANTILES, quantiles) if not np.isfinite(value)]
        if missing:
            notes.append(tr("选区覆盖 {0:.4g}%–{1:.4g}%，未覆盖", percent[0], percent[-1]) + tr("、").join(missing))
        if any(not np.isfinite(value) for value in values[:4]) and np.all(np.isfinite(quantiles)):
            notes.append(tr("分位间距为零，相关参数无定义"))
        x, y = _probability_curve(phi, percent)
        if not x.size:
            notes.append(tr("选区内没有介于 0% 和 100% 的可绘累计百分比"))
    elif method == "permeability":
        radius = 500 * np.exp2(-phi)
        positive = dv > 0
        x = ((radius[:-1] + radius[1:]) / 2)[positive]
        share = dv[positive] / total * 100
        # Kj = r̄j²·ΔSj / Σ(r̄i²·ΔSi): each interval's share of the capillary-bundle permeability.
        y = x**2 * share
        y = y / y.sum() * 100
        values = [x[np.argmax(y)], y.max(), x[np.argmax(share)], share.max()]
        notes.append(tr("区间按实测压力点划分，峰值随测点间距变化"))
        return RockStatistics(values, x, y, domain, tr("；").join(notes), share)
    else:
        series = 500 * np.exp2(-phi) if method == "radius" else phi
        positive = dv > 0
        x = ((series[:-1] + series[1:]) / 2)[positive]
        weight = dv[positive] / total
        mean = np.average(x, weights=weight)
        centered = x - mean
        sd = np.sqrt(np.average(centered**2, weights=weight)) if np.ptp(x) > 0 else 0.
        skew = np.average((centered / sd)**3, weights=weight) if sd > 0 else np.nan
        kurt = np.average((centered / sd)**4, weights=weight) if sd > 0 else np.nan
        values = [mean, sd, skew, kurt]
        if method == "radius":
            values.append(sd / mean)
        if sd == 0:
            notes.append(tr("标准差为零，偏度和峰度无定义"))
        y = weight * 100
    return RockStatistics(values, x, y, domain, tr("；").join(notes),
                          saturation=method == "probability" and any(note.startswith(tr("按汞饱和度计")) for note in notes))
