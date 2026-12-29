from __future__ import annotations

import numpy as np

from .models import MercuryResult, PoreSummary, SegmentMetrics


def metrics_for_pressure_range(
    result: MercuryResult,
    pressure_min: float,
    pressure_max: float,
    intrusion_only: bool = True,
) -> SegmentMetrics:
    """Prorate measured positive increments over their log-pressure intervals.

    Pressure and Washburn diameter span the same logarithmic width. Peak and
    point count still refer to measured points inside the selected range.
    """
    lo, hi = sorted((float(pressure_min), float(pressure_max)))
    p = result.pressure
    valid = np.isfinite(p) & (p > 0)
    if intrusion_only:
        valid &= result.is_extrusion < 0.5

    indexes = np.flatnonzero(valid & (p >= lo) & (p <= hi))
    diameters = result.diameter[indexes]
    log_diff = result.log_diff_intrusion[indexes]

    # Row i stores the volume gained *since* row i-1. Keep acquisition order:
    # sorting or dropping invalid rows would connect unrelated measurements.
    p0, p1 = p[:-1], p[1:]
    pairs = valid[:-1] & valid[1:]
    lower, upper = np.minimum(p0, p1), np.maximum(p0, p1)
    left, right = np.maximum(lo, lower), np.minimum(hi, upper)
    overlap = pairs & (left < right)
    increments = result.incremental_volume
    positive = np.isfinite(increments) & (increments > 0)
    bins = overlap & positive[1:]
    fraction = (np.log1p((right[bins] - left[bins]) / left[bins])
                / np.log1p((upper[bins] - lower[bins]) / lower[bins]))
    pore_volume = float(np.sum(increments[1:][bins] * fraction))

    # A repeated pressure or a run's first reading has no width to prorate.
    # Count a reported increment there once when partitioning the measured span.
    point_bins = valid & positive
    point_bins[1:] &= ~pairs | (p0 == p1)
    if point_bins.any() and lo < hi:
        first_pressure = np.min(p[valid])
        include = np.where(p == first_pressure, (p >= lo) & (p < hi), (p > lo) & (p <= hi))
        pore_volume += float(np.sum(increments[point_bins & include]))

    pore_percent = 0.0
    if indexes.size or overlap.any():
        total_volume = result.total_pore_volume
        pore_percent = pore_volume / total_volume * 100.0 if total_volume > 0 else float("nan")

    # Include the clipped edges in the reported diameter span, even when
    # the selection lies entirely between two recorded diameters.
    span = [diameters[np.isfinite(diameters) & (diameters > 0)]]
    for edge in (lo, hi):
        crossing = pairs & (lower < edge) & (edge < upper)
        edge_d = result.diameter[1:][crossing] * (p1[crossing] / edge)
        span.append(edge_d[np.isfinite(edge_d) & (edge_d > 0)])
    covered_diameters = np.concatenate(span)

    finite_peak_mask = np.isfinite(log_diff)
    if np.any(finite_peak_mask):
        local_peak_index = int(np.nanargmax(np.where(finite_peak_mask, log_diff, -np.inf)))
        peak_diameter = float(diameters[local_peak_index])
        peak_value = float(log_diff[local_peak_index])
    else:
        peak_diameter = float("nan")
        peak_value = float("nan")

    return SegmentMetrics(
        pressure_min=lo,
        pressure_max=hi,
        diameter_min=float(np.min(covered_diameters)) if covered_diameters.size else float("nan"),
        diameter_max=float(np.max(covered_diameters)) if covered_diameters.size else float("nan"),
        pore_volume=pore_volume,
        pore_volume_percent=pore_percent,
        peak_diameter=peak_diameter,
        peak_value=peak_value,
        point_count=int(indexes.size),
    )


PSI_TO_PA = 6894.76


def compressibility(result: MercuryResult, pressure_min: float, pressure_max: float,
                    skeletal_density: float) -> tuple[float, float]:
    """(bulk modulus in N/m², solid compressibility in m²/N) from a pressure range.

    Least-squares line of cumulative intrusion (mL/g) against pressure (psia) over the
    measured intrusion points inside the range, as PoreMaster does for its tagged points:
    modulus = 6894.76 / (skeletal density × slope), compressibility = 1 / modulus.
    Meaningful where the pores are already filled and the curve only rises because the
    solid is compressed.  NaN when the range holds fewer than two pressures, the slope is
    not positive, or the density is missing.
    """
    nan = (float("nan"), float("nan"))
    lo, hi = sorted((float(pressure_min), float(pressure_max)))
    p, v = result.pressure, result.cum_volume
    inside = np.isfinite(p) & np.isfinite(v) & (result.is_extrusion < 0.5) & (p >= lo) & (p <= hi)
    p, v = p[inside], v[inside]
    density = float(skeletal_density) if skeletal_density is not None else float("nan")
    if p.size < 2 or np.ptp(p) <= 0 or not (np.isfinite(density) and density > 0):
        return nan
    centred = p - p.mean()
    slope = float(np.sum(centred * (v - v.mean())) / np.sum(centred * centred))
    if not (np.isfinite(slope) and slope > 0):
        return nan
    modulus = PSI_TO_PA / (density * slope)
    return modulus, 1.0 / modulus


def summary_metrics(result: MercuryResult, bulk_density_pressure: float | None = None) -> PoreSummary:
    """返回类 MicroActive 的整样品汇总参数。"""
    total_volume = result.total_pore_volume
    total_pressure = result.max_pressure
    total_area = _total_pore_area(result)
    median_volume = total_volume / 2.0 if total_volume > 0 else float("nan")
    median_volume_pressure, median_volume_diameter = _median_by_cumulative_volume(result, median_volume)
    median_area_pressure, median_area_diameter = _median_by_cumulative_area(result, total_area / 2.0)
    average_diameter = 4000.0 * total_volume / total_area if total_area > 0 and total_volume > 0 else float("nan")
    if bulk_density_pressure is None:
        indexes = _intrusion_indexes(result)
        bulk_density_pressure = float(np.min(result.pressure[indexes])) if indexes.size else 0.5
    bulk_density = _bulk_density_at_pressure(result, bulk_density_pressure)

    apparent_density = float("nan")
    porosity = float("nan")
    if np.isfinite(bulk_density) and bulk_density > 0 and total_volume > 0:
        denominator = (1.0 / bulk_density) - total_volume
        if denominator > 0:
            apparent_density = 1.0 / denominator
            porosity = (1.0 - bulk_density / apparent_density) * 100.0

    return PoreSummary(
        total_intrusion_pressure=total_pressure,
        total_intrusion_volume=total_volume,
        total_pore_area=total_area,
        median_volume_pressure=median_volume_pressure,
        median_volume_diameter=median_volume_diameter,
        median_volume=median_volume,
        median_area_pressure=median_area_pressure,
        median_area_diameter=median_area_diameter,
        median_area=total_area / 2.0,
        average_pore_diameter=average_diameter,
        bulk_density_pressure=bulk_density_pressure,
        bulk_density=bulk_density,
        apparent_density_pressure=total_pressure,
        apparent_density=apparent_density,
        porosity=porosity,
    )


def _intrusion_indexes(result: MercuryResult) -> np.ndarray:
    return np.flatnonzero(
        np.isfinite(result.pressure)
        & (result.pressure > 0)
        & np.isfinite(result.diameter)
        & (result.diameter > 0)
        & np.isfinite(result.cum_volume)
        & (result.is_extrusion < 0.5)
    )


def _area_intervals(result: MercuryResult) -> list[tuple[int, int, float, float]]:
    indexes = _intrusion_indexes(result)
    intervals = []
    for previous_index, current_index in zip(indexes[:-1], indexes[1:]):
        delta_volume = result.cum_volume[current_index] - result.cum_volume[previous_index]
        if not np.isfinite(delta_volume) or delta_volume <= 0:
            continue
        diameter_midpoint = (result.diameter[previous_index] + result.diameter[current_index]) / 2.0
        if not np.isfinite(diameter_midpoint) or diameter_midpoint <= 0:
            continue
        area = 4000.0 * delta_volume / diameter_midpoint
        intervals.append((int(previous_index), int(current_index), float(delta_volume), float(area)))
    return intervals


def _total_pore_area(result: MercuryResult) -> float:
    return float(sum(area for _, _, _, area in _area_intervals(result)))


def _median_by_cumulative_volume(result: MercuryResult, target_volume: float) -> tuple[float, float]:
    indexes = _intrusion_indexes(result)
    if indexes.size == 0 or not np.isfinite(target_volume):
        return float("nan"), float("nan")

    for previous_index, current_index in zip(indexes[:-1], indexes[1:]):
        previous_volume = result.cum_volume[previous_index]
        current_volume = result.cum_volume[current_index]
        if not (np.isfinite(previous_volume) and np.isfinite(current_volume)):
            continue
        lower = min(previous_volume, current_volume)
        upper = max(previous_volume, current_volume)
        if not (lower <= target_volume <= upper):
            continue
        fraction = _safe_fraction(target_volume - previous_volume, current_volume - previous_volume)
        pressure = _interpolate(result.pressure[previous_index], result.pressure[current_index], fraction)
        return pressure, _diameter_from_pressure(result, pressure)

    closest_index = int(indexes[np.nanargmin(np.abs(result.cum_volume[indexes] - target_volume))])
    pressure = float(result.pressure[closest_index])
    return pressure, float(result.diameter[closest_index])


def _median_by_cumulative_area(result: MercuryResult, target_area: float) -> tuple[float, float]:
    if not np.isfinite(target_area):
        return float("nan"), float("nan")

    cumulative_area = 0.0
    for previous_index, current_index, _, area in _area_intervals(result):
        next_area = cumulative_area + area
        if cumulative_area <= target_area <= next_area:
            fraction = _safe_fraction(target_area - cumulative_area, area)
            pressure = _interpolate(result.pressure[previous_index], result.pressure[current_index], fraction)
            return pressure, _diameter_from_pressure(result, pressure)
        cumulative_area = next_area

    return float("nan"), float("nan")


def _bulk_density_at_pressure(result: MercuryResult, pressure: float) -> float:
    mass = _metadata_number(result, "sample_mass_g")
    bulk_volume = _metadata_number(result, "sample_bulk_volume_mL")
    if np.isfinite(mass) and mass > 0 and np.isfinite(bulk_volume) and bulk_volume > 0:
        # PRM files give the bulk sample volume directly; as in PoroWin, bulk density is
        # weight / volume whatever the pressure.
        return mass / bulk_volume
    bulb_volume = _metadata_number(result, "penetrometer_bulb_volume_mL")
    mercury_mass = _metadata_number(result, "mercury_mass_g")
    mercury_density = _metadata_number(result, "mercury_density_gmL")
    inputs = (mass, bulb_volume, mercury_mass, mercury_density)
    if any((not np.isfinite(value)) or value <= 0 for value in inputs):
        return float("nan")

    intrusion_volume = _cumulative_volume_at_pressure(result, pressure) * mass
    sample_envelope_volume = bulb_volume - (mercury_mass / mercury_density) + intrusion_volume
    if sample_envelope_volume <= 0:
        return float("nan")
    return mass / sample_envelope_volume


def _cumulative_volume_at_pressure(result: MercuryResult, pressure: float) -> float:
    indexes = _intrusion_indexes(result)
    if indexes.size == 0:
        return 0.0
    pressures = result.pressure[indexes]
    volumes = result.cum_volume[indexes]
    order = np.argsort(pressures)
    pressures = pressures[order]
    volumes = volumes[order]
    return float(np.interp(float(pressure), pressures, volumes))


def _diameter_from_pressure(result: MercuryResult, pressure: float) -> float:
    if not np.isfinite(pressure) or pressure <= 0:
        return float("nan")
    mask = np.isfinite(result.pressure) & (result.pressure > 0) & np.isfinite(result.diameter) & (result.diameter > 0)
    if not np.any(mask):
        return float("nan")
    washburn_constant = float(np.nanmedian(result.pressure[mask] * result.diameter[mask]))
    return washburn_constant / pressure


def _metadata_number(result: MercuryResult, key: str) -> float:
    try:
        value = float(result.metadata.get(key, float("nan")))
    except (TypeError, ValueError):
        return float("nan")
    return value if np.isfinite(value) else float("nan")


def _interpolate(start: float, stop: float, fraction: float) -> float:
    return float(start + fraction * (stop - start))


def _safe_fraction(numerator: float, denominator: float) -> float:
    if denominator == 0 or not np.isfinite(denominator):
        return 0.0
    return float(numerator / denominator)
