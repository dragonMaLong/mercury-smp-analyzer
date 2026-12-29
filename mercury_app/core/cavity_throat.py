"""腔喉比（Cavity to Throat Size Ratio），按 AutoPore V 9600 2.03 的报表反推。

同一累计体积下，退汞压力对应腔体尺寸，进汞压力对应喉道尺寸：
    腔喉比 = D_退汞(V) / D_进汞 = (cos θ退 / cos θ进) · P_进汞 / P_退汞(V)
P_退汞(V) 由退汞曲线的 1/P 对体积做 Akima 插值得到。已用 9 个样品及改动副本
（退汞接触角、进汞回落、计算压力范围的上下限）与原厂表格逐行核对。

设了计算压力范围时：只用范围内的进汞、退汞点；百分比以下限处体积为 0%、上限处体积为
100%（两处体积由进汞曲线 V(P) 的 Akima 插值得到）；上限落在量程内时在上限处补一行。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import Akima1DInterpolator
from mercury_app.i18n import tr

PERCENT_LABEL = "孔隙填充百分比 (%)"
RATIO_LABEL = "腔喉比"


@dataclass(frozen=True)
class CavityThroatResult:
    percent_filled: np.ndarray = field(default_factory=lambda: np.array([]))
    ratio: np.ndarray = field(default_factory=lambda: np.array([]))
    pressure: np.ndarray = field(default_factory=lambda: np.array([]))  # intrusion pressure of each row, psia
    note: str = ""
    pressure_range: tuple[float, float] | None = None  # the limits applied, psia; None for the whole run


def calculate_cavity_throat(result, pressure_range=None) -> CavityThroatResult:
    finite = np.isfinite(result.pressure) & (result.pressure > 0) & np.isfinite(result.cum_volume)
    extrusion = finite & (result.is_extrusion >= 0.5)
    intrusion = finite & ~(result.is_extrusion >= 0.5)
    pressure = result.pressure[intrusion]
    requested = None   # the selection as chosen, reported even when nothing can be calculated
    if pressure_range is not None:
        low, high = sorted(float(value) for value in pressure_range)
        if not pressure.size or low > pressure.min() or high < pressure.max():
            requested = (low, high)
    if extrusion.sum() < 2:
        return CavityThroatResult(note=tr("没有退汞数据，无法计算腔喉比。"), pressure_range=requested)
    if intrusion.sum() < 2:
        return CavityThroatResult(note=tr("进汞数据不足，无法计算腔喉比。"), pressure_range=requested)
    # The vendor lists a point whose volume fell back at the highest volume reached before it.
    volume = np.maximum.accumulate(result.cum_volume[intrusion])
    total, base, limits = float(volume[-1]), 0.0, None
    if total <= 0:
        return CavityThroatResult(note=tr("总进汞量≤0，无法计算腔喉比。"), pressure_range=requested)
    if pressure_range is not None:
        # The first points of a run can step down in pressure, so the span is min–max, not first–last.
        if low > pressure.max() or high < pressure.min():
            return CavityThroatResult(note=tr("所选压力范围与该样品的实测进汞压力范围没有交集。"),
                                      pressure_range=(low, high))
        low, high = max(low, float(pressure.min())), min(high, float(pressure.max()))
        # Volume at a limit: Akima through the rising pressures, starting at the lowest point of an
        # initial pressure descent so that the whole measured span is covered.
        start = 0
        while start + 1 < len(pressure) and pressure[start + 1] < pressure[start]:
            start += 1
        rising = np.zeros(len(pressure), dtype=bool)
        rising[start:] = pressure[start:] > np.concatenate(([-np.inf], np.maximum.accumulate(pressure[start:])[:-1]))
        nodes_p, nodes_v = pressure[rising], volume[rising]
        spline = Akima1DInterpolator(nodes_p, nodes_v) if len(nodes_p) >= 5 else None

        def at(value):
            value = min(max(value, nodes_p[0]), nodes_p[-1])
            return float(spline(value)) if spline is not None else float(np.interp(value, nodes_p, nodes_v))
        cut_low, cut_high = low > pressure.min(), high < pressure.max()
        if cut_low or cut_high:
            limits = (low, high)
            inside_range = (pressure >= low) & (pressure <= high)
            pressure, volume = pressure[inside_range], volume[inside_range]
            # The spline can dip below a measured neighbour; the volume at a limit never passes the
            # measured points inside the range, so the filled share stays within 0–100 %.
            at_low = min(float(at(low)), float(volume[0])) if volume.size else float(at(low))
            at_high = max(float(at(high)), float(volume[-1])) if volume.size else float(at(high))
            if cut_high and not (pressure.size and pressure[-1] == high):
                pressure, volume = np.append(pressure, high), np.append(volume, at_high)
            base = at_low if cut_low else 0.0
            total = at_high if cut_high else total
            extrusion &= (result.pressure >= low) & (result.pressure <= high)
            if extrusion.sum() < 2 or pressure.size < 2 or total <= base:
                return CavityThroatResult(note=tr("所选压力范围内的进汞或退汞点不足，无法计算腔喉比。"),
                                          pressure_range=limits)
    measured = result.cum_volume if result.measured_volume is None else result.measured_volume
    # Extrusion can only release mercury: running minimum from its own first point.
    nodes = []
    for v, p in sorted(zip(np.minimum.accumulate(measured[extrusion]), result.pressure[extrusion])):
        if not nodes or v > nodes[-1][0]:  # of equal volumes keep the lowest pressure
            nodes.append((v, p))
    if len(nodes) < 2:
        return CavityThroatResult(note=tr("退汞段体积没有变化，无法计算腔喉比。"), pressure_range=limits)
    x = np.array([n[0] for n in nodes])
    y = 1.0 / np.array([n[1] for n in nodes])
    inside = (volume >= x[0]) & (volume <= x[-1])
    if not inside.any():
        return CavityThroatResult(note=tr("进汞点的体积均不在退汞曲线的体积范围内。"), pressure_range=limits)
    theta = math.cos(math.radians(float(result.metadata.get("adv_contact_angle_deg") or 130.0)))
    receding = math.cos(math.radians(float(result.metadata.get("rec_contact_angle_deg") or 130.0)))
    inverse_pressure = _akima_repeated_end(x, y, volume[inside])
    return CavityThroatResult(100.0 * (volume[inside] - base) / (total - base),
                              receding / theta * pressure[inside] * inverse_pressure, pressure[inside], "", limits)


def _akima_repeated_end(x, y, targets):
    """Akima through (x, y): usual end slopes at the low end, last slope repeated at the top;
    each interval is limited to the values at its two ends."""
    m = np.diff(y) / np.diff(x)
    if len(m) == 1:
        return y[0] + m[0] * (targets - x[0])
    m = np.concatenate(([3 * m[0] - 2 * m[1], 2 * m[0] - m[1]], m, [m[-1], m[-1]]))
    w1, w2 = np.abs(m[3:] - m[2:-1]), np.abs(m[1:-2] - m[:-3])
    flat = w1 + w2 == 0
    t = np.where(flat, (m[1:-2] + m[2:-1]) / 2, (w1 * m[1:-2] + w2 * m[2:-1]) / np.where(flat, 1, w1 + w2))
    j = np.clip(np.searchsorted(x, targets, side="right") - 1, 0, len(x) - 2)
    h = x[j + 1] - x[j]
    s = (targets - x[j]) / h
    value = ((2 * s**3 - 3 * s**2 + 1) * y[j] + (s**3 - 2 * s**2 + s) * h * t[j]
             + (-2 * s**3 + 3 * s**2) * y[j + 1] + (s**3 - s**2) * h * t[j + 1])
    return np.clip(value, np.minimum(y[j], y[j + 1]), np.maximum(y[j], y[j + 1]))
