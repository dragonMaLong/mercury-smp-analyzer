"""Mercury–air capillary pressure from the first intrusion/withdrawal cycle."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from mercury_app.i18n import tr

PSI_TO_MPA = 0.006894757293168
RELATIVE_LABEL = "相对进汞量 (%)"
SATURATION_LABEL = "汞饱和度 SHg (%)"
PRESSURE_LABEL = "毛管压力 (MPa)"
PD_HEADER = "排驱压力 Pd (MPa)"
AUTO_PD_NOTE = "Pd 为自动建议值，未经人工确认"
POROSITY_HEADER = "孔隙度 (%，输入)"
ENVELOPE_HEADER = "统计时采用单调包络"
PD_STEP_PERCENT = 1.0


@dataclass(frozen=True)
class CoreInputs:
    displacement_mpa: float | None = None
    monotone_volume: bool = True
    stat_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    displacement_enabled: bool | None = None
    porosity_percent: float | None = None

    @property
    def use_displacement(self) -> bool:
        # On unless switched off. With no entered value the suggested Pd is used.
        return self.displacement_enabled is not False


# Source-language keys: tables look columns up by these; shown through tr().
SUGGESTED_PD_HEADER = "排驱压力建议值 (MPa，增量≥1%)"
CORE_HEADERS = ("半进汞量压力 (MPa)", "半进汞量喉道半径 (μm)", "退汞效率 (%)",
                "最大进汞量 (mL/g)", "退汞终点剩余汞量 (mL/g)",
                PD_HEADER, "对应喉道半径 (μm)", "均质系数 α",
                SUGGESTED_PD_HEADER,
                "最大汞饱和度 Smax (%)", "最小非饱和孔隙体积 Smin (%)", "残余汞饱和度 SR (%)",
                "饱和度中值压力 P50 (MPa)", "中值喉道半径 R50 (μm)", "说明")


def core_headers() -> list[str]:
    """The headers in the interface language (for exports)."""
    return [tr(header) for header in CORE_HEADERS]


@dataclass
class CoreAnalysis:
    intrusion_x: np.ndarray
    intrusion_mpa: np.ndarray
    withdrawal_x: np.ndarray
    withdrawal_mpa: np.ndarray
    values: list
    # Smax / 100 when a porosity was entered, otherwise NaN.
    saturation_ratio: float = np.nan

    @property
    def has_saturation(self) -> bool:
        return bool(np.isfinite(self.saturation_ratio))

    def curves(self, saturation: bool):
        """Both branches against mercury saturation, or against relative intrusion."""
        ratio = self.saturation_ratio if saturation else 1.0
        return self.intrusion_x * ratio, self.withdrawal_x * ratio


def bulk_density(result) -> float:
    """Envelope density from the mercury fill pressure of the same run."""
    from .metrics import summary_metrics

    try:
        value = float(summary_metrics(result).bulk_density)
    except Exception:
        return np.nan
    return value if np.isfinite(value) and value > 0 else np.nan


def saturation_per_volume(result) -> float:
    """Percent of pore volume per mL/g of mercury. NaN when no porosity was entered."""
    porosity = result.core_inputs.porosity_percent
    if porosity is None or not 0 < porosity <= 100:
        return np.nan
    return bulk_density(result) * 1e4 / porosity


def _first_crossing(pressure, volume, target):
    """Interpolate on the displayed semi-log curve, without extrapolation."""
    crossings = np.flatnonzero(volume >= target)
    if not crossings.size:
        return np.nan
    i = crossings[0]
    if volume[i] == target:
        return pressure[i]
    if i == 0:
        return np.nan
    fraction = (target - volume[i - 1]) / (volume[i] - volume[i - 1])
    return np.exp(np.log(pressure[i - 1]) + fraction * np.log(pressure[i] / pressure[i - 1]))


def _suggested_displacement(pressure, percent):
    """Field rule: the point before the first increment of at least 1 %."""
    start = 0  # the run may open with a short pressure descent, which is not intrusion
    while start + 1 < len(pressure) and pressure[start + 1] < pressure[start]:
        start += 1
    steps = np.flatnonzero(np.diff(percent[start:]) >= PD_STEP_PERCENT)
    return float(pressure[start + steps[0]]) if steps.size else np.nan


def _homogeneity(pressure, volume, radius, pd, rmax, monotone):
    """α = Σ(r̄ᵢ·ΔSᵢ) / (rmax·ΣΔSᵢ) over the intrusion above Pd."""
    start = 0
    while start + 1 < len(pressure) and pressure[start + 1] < pressure[start]:
        start += 1
    p, v, r = pressure[start:], volume[start:], radius[start:]
    if len(p) < 2 or np.any(np.diff(p) < 0) or not np.all(np.isfinite(r) & (r > 0)) or not p[0] <= pd < p[-1]:
        return np.nan
    if monotone:
        v = np.maximum.accumulate(v)
    above = p > pd
    first = np.interp(np.log(pd), np.log(p), v)
    v = np.r_[first, v[above]]
    r = np.r_[rmax, r[above]]
    dv = np.diff(v)
    if np.any(dv < 0) or dv.sum() <= 0:
        return np.nan
    return float(np.sum((r[:-1] + r[1:]) / 2 * dv) / dv.sum() / rmax)


def analyze_core(result) -> CoreAnalysis:
    inputs = result.core_inputs
    pressure = result.pressure * PSI_TO_MPA
    volume = result.cum_volume
    withdrawal = result.is_extrusion >= 0.5
    turns = np.flatnonzero(withdrawal)
    boundary = int(turns[0]) if turns.size else len(pressure)
    next_cycle = np.flatnonzero(~withdrawal[boundary:])
    end = boundary + int(next_cycle[0]) if next_cycle.size else len(pressure)
    valid = np.isfinite(pressure) & (pressure > 0) & np.isfinite(volume)
    intrusion = np.flatnonzero(valid[:boundary])
    out = boundary + np.flatnonzero(valid[boundary:end])
    p, v = pressure[intrusion], volume[intrusion]
    maximum = float(np.max(v)) if len(v) else np.nan
    end_volume = volume[out[-1]] if out.size and out[-1] == end - 1 else np.nan
    efficiency = 100 * (1 - end_volume / maximum) if 0 <= end_volume <= maximum and maximum > 0 else np.nan
    radius = result.diameter[intrusion] / 2000  # μm
    radius_factors = p * radius  # MPa × radius in μm
    factors = radius_factors[np.isfinite(radius_factors) & (radius_factors > 0)]
    radius_factor = np.median(factors) if factors.size else np.nan
    midpoint = _first_crossing(p, v, maximum / 2) if maximum > 0 else np.nan
    notes = []
    if not (maximum > 0):
        notes.append(tr("缺少有效进汞数据"))
    if not out.size:
        notes.append(tr("无退汞段"))
    elif not np.isfinite(efficiency):
        notes.append(tr("退汞终点无效"))

    # Saturation needs the pore volume of the plug, so it exists only with an entered porosity.
    per_volume = saturation_per_volume(result) if maximum > 0 else np.nan
    smax = smin = residual = p50 = np.nan
    if inputs.porosity_percent is not None and maximum > 0:
        if not np.isfinite(per_volume):
            notes.append(tr("缺少有效孔隙度或体积密度，未换算汞饱和度"))
        else:
            smax = per_volume * maximum
            smin = 100 - smax
            residual = per_volume * end_volume if end_volume >= 0 else np.nan
            p50 = _first_crossing(p, v, 50 / per_volume)
            notes.append(tr("汞饱和度按孔隙度 {0:g}% 和体积密度 {1:.4g} g/mL 换算", inputs.porosity_percent, per_volume * inputs.porosity_percent / 10000.0))
            if smax > 100 + 1e-9:
                notes.append(tr("最大汞饱和度超过 100%，Smin 为负值、不能按孔隙比例解读，请核对孔隙度"))
            elif smax < 50:
                notes.append(tr("最大汞饱和度不足 50%，无饱和度中值压力"))
    scale = per_volume if np.isfinite(per_volume) else (100 / maximum if maximum > 0 else np.nan)
    suggestion = _suggested_displacement(p, scale * v) if maximum > 0 else np.nan
    pd = np.nan
    if inputs.use_displacement:
        if inputs.displacement_mpa is not None:
            pd = inputs.displacement_mpa
        elif np.isfinite(suggestion):
            pd = suggestion
            notes.append(tr(AUTO_PD_NOTE))
    if np.isfinite(pd) and (not p.size or not np.min(p) <= pd <= np.max(p)):
        notes.append(tr("排驱压力超出测量范围"))
        pd = np.nan
    rmax = radius_factor / pd
    alpha = _homogeneity(p, v, radius, pd, rmax, inputs.monotone_volume) if np.isfinite(rmax) else np.nan

    values = [midpoint, radius_factor / midpoint, efficiency, maximum,
              end_volume if end_volume >= 0 else np.nan, pd, rmax, alpha, suggestion,
              smax, smin, residual, p50, radius_factor / p50, tr("；").join(notes)]
    if maximum > 0:
        # Join both branches at reversal for plotting only.
        branch = np.r_[intrusion[-1], out] if out.size else out
        return CoreAnalysis(100 * v / maximum, p, 100 * volume[branch] / maximum,
                            pressure[branch], values, smax / 100)
    empty = np.empty(0)
    return CoreAnalysis(empty, empty, empty, empty, values)
