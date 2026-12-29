from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.interpolate import Akima1DInterpolator
from scipy.optimize import minimize_scalar

from .metrics import summary_metrics
from .models import MercuryResult
from mercury_app.i18n import tr


NM2_TO_MDARCY = 1.0e-18 / 9.869233e-16
# AutoPore reports print permeability as nm² / 1000 (57 local reports agree),
# while its tortuosity is consistent with the exact darcy conversion.
REPORT_NM2_TO_MDARCY = 1.0e-3
TIE_BAND = 0.01


@dataclass(frozen=True)
class PoreStructureOptions:
    """Inputs used by the AutoPore-style pore-structure calculation."""

    surface_area_m2g: float | None = None
    use_calculated_surface_area: bool = True
    use_entered_density: bool = False
    bulk_density_gmL: float | None = None
    skeletal_density_gmL: float | None = None
    use_entered_conductivity_factor: bool = False
    conductivity_formation_factor: float = 0.025
    permeability_constant: float = 0.00442
    pore_shape_exponent: float = 1.0
    use_entered_threshold_pressure: bool = False
    threshold_pressure_psia: float | None = None
    # Intrusion below this pressure is taken as filling of the voids between particles.
    interparticle_pressure_limit_psia: float = 50.0


@dataclass(frozen=True)
class PoreStructureResult:
    sample_name: str
    pressure: np.ndarray
    cumulative_percent: np.ndarray
    permeability_md: float
    threshold_pressure_psia: float
    characteristic_length_nm: float
    conductivity_formation_factor: float
    tortuosity_factor: float
    tortuosity: float
    surface_area_m2g: float
    bulk_density_gmL: float
    skeletal_density_gmL: float
    threshold_is_calculated: bool
    conductivity_is_calculated: bool
    warning: str = ""
    interparticle_pressure_limit_psia: float = float("nan")
    interparticle_porosity_percent: float = float("nan")
    intraparticle_porosity_percent: float = float("nan")

    @property
    def is_valid(self) -> bool:
        return bool(self.pressure.size) and np.isfinite(self.threshold_pressure_psia)

    def as_display_lines(self) -> list[str]:
        return [
            tr("渗透率：{0} mdarcy", _fmt(self.permeability_md, 4)),
            tr("阈值压力：{0} psia", _fmt(self.threshold_pressure_psia, 2)),
            tr("特征长度：{0} nm", _fmt(self.characteristic_length_nm, 2)),
            tr("传导形成因子：{0}", _fmt(self.conductivity_formation_factor, 4)),
            tr("曲折因子：{0}", _fmt(self.tortuosity_factor, 4)),
            tr("曲折度：{0}", _fmt(self.tortuosity, 4)),
        ]


def default_pore_structure_options(result: MercuryResult) -> PoreStructureOptions:
    summary = summary_metrics(result)
    bet_area = _number(result.metadata.get("bet_surface_area_m2g"))
    if not _positive(bet_area):
        bet_area = summary.total_pore_area
    bulk = _number(result.metadata.get("bulk_density_gmL"))
    if not _positive(bulk):
        bulk = summary.bulk_density
    skeletal = _number(result.metadata.get("true_density_gmL"))
    if not _positive(skeletal):
        skeletal = summary.apparent_density
    return PoreStructureOptions(
        surface_area_m2g=float(bet_area) if _positive(bet_area) else None,
        bulk_density_gmL=float(bulk) if _positive(bulk) else None,
        skeletal_density_gmL=float(skeletal) if _positive(skeletal) else None,
    )


def calculate_pore_structure(
    result: MercuryResult,
    options: PoreStructureOptions | None = None,
    pressure_min: float | None = None,
    pressure_max: float | None = None,
) -> PoreStructureResult:
    """Calculate the AutoPore-style Katz–Thompson pore-structure summary.

    The threshold is found from the maximum interior slope peak of an Akima
    interpolation of cumulative intrusion against pressure.  Permeability follows the
    Katz–Thompson procedure described in Micromeritics' AutoPore V calculation
    manual.  The result intentionally retains calculated/input provenance.
    """

    options = options or default_pore_structure_options(result)
    summary = summary_metrics(result)
    pressure, volume, diameter = _intrusion_data(result)
    if pressure.size < 3:
        return _empty_result(result.sample_name, tr("有效进汞数据点不足。"))

    total_volume = float(volume[-1])
    if not _positive(total_volume):
        return _empty_result(result.sample_name, tr("总进汞量≤0，孔结构指标不可计算。"))
    # Normalised selection; None when the whole intrusion branch is analysed.
    selection = None
    if pressure_min is not None or pressure_max is not None:
        lo = float(pressure[0] if pressure_min is None else pressure_min)
        hi = float(pressure[-1] if pressure_max is None else pressure_max)
        if not (np.isfinite(lo) and np.isfinite(hi)):
            return _empty_result(result.sample_name, tr("选区无效。"))
        lo, hi = sorted((lo, hi))
        lo, hi = max(lo, float(pressure[0])), min(hi, float(pressure[-1]))
        if np.count_nonzero((pressure >= lo) & (pressure <= hi)) < 3:
            # Never fall back to the whole curve: that would present
            # full-curve numbers as the result of the selection.
            return _empty_result(result.sample_name, tr("选区实测点不足（少于 3 个），无法计算。"))
        if lo > float(pressure[0]) or hi < float(pressure[-1]):
            selection = (lo, hi)
    curve_pressure, cumulative_percent = _selected_cumulative_percent(
        pressure, volume, pressure_min, pressure_max
    )
    washburn_constant = float(np.nanmedian(pressure * diameter))

    threshold_is_calculated = not (
        options.use_entered_threshold_pressure and _positive(options.threshold_pressure_psia)
    )
    if threshold_is_calculated:
        threshold_pressure = _calculated_threshold_pressure(
            pressure,
            volume,
            pressure_min=pressure_min,
            pressure_max=pressure_max,
        )
    else:
        threshold_pressure = float(options.threshold_pressure_psia)
    threshold_pressure = float(np.clip(threshold_pressure, pressure[0], pressure[-1]))
    characteristic_length = washburn_constant / threshold_pressure

    calculated_bulk = summary.bulk_density
    calculated_skeletal = summary.apparent_density
    bulk_density = (
        _number(options.bulk_density_gmL)
        if options.use_entered_density
        else calculated_bulk
    )
    skeletal_density = (
        _number(options.skeletal_density_gmL)
        if options.use_entered_density
        else calculated_skeletal
    )
    if not _positive(bulk_density):
        bulk_density = _number(options.bulk_density_gmL)
    if not _positive(skeletal_density):
        skeletal_density = _number(options.skeletal_density_gmL)

    permeability_constant = max(_number(options.permeability_constant, 0.00442), 1e-15)
    conductivity_is_calculated = not options.use_entered_conductivity_factor
    if options.use_entered_conductivity_factor:
        conductivity_factor = max(_number(options.conductivity_formation_factor), 0.0)
        permeability_nm2 = permeability_constant * characteristic_length**2 * conductivity_factor
    else:
        permeability_nm2 = _calculated_permeability_nm2(
            pressure,
            volume,
            diameter,
            threshold_pressure,
            characteristic_length,
            bulk_density,
            selection,
        )
        conductivity_factor = (
            permeability_nm2 / (permeability_constant * characteristic_length**2)
            if characteristic_length > 0
            else float("nan")
        )
    permeability_md = permeability_nm2 * REPORT_NM2_TO_MDARCY

    calculated_area = summary.total_pore_area
    surface_area = calculated_area if options.use_calculated_surface_area else _number(options.surface_area_m2g)
    if not _positive(surface_area):
        surface_area = calculated_area
    pore_shape_exponent = max(_number(options.pore_shape_exponent, 1.0), -0.99)
    if options.use_calculated_surface_area:
        tortuosity_factor = _porosity_tortuosity_factor(bulk_density, total_volume)
    else:
        tortuosity_factor = _tortuosity_factor(calculated_area, surface_area, pore_shape_exponent)
    # Limiting the moment to a selected range is this program's assumption:
    # there is no AutoPore reference for tortuosity with a selection.  The
    # selection edges are interpolated so that an interval cut by an edge
    # still contributes its part inside the selection.
    moment_volume, moment_diameter = volume, diameter
    if selection is not None:
        lo, hi = selection
        inner = (pressure > lo) & (pressure < hi)
        moment_pressure = np.concatenate(([lo], pressure[inner], [hi]))
        moment_volume = np.interp(moment_pressure, pressure, volume)
        moment_diameter = washburn_constant / moment_pressure
    tortuosity = _tortuosity(
        moment_volume,
        moment_diameter,
        permeability_md / NM2_TO_MDARCY if np.isfinite(permeability_md) else float("nan"),
        bulk_density,
    )

    limit, inter_porosity, intra_porosity = porosity_split(
        pressure, volume, bulk_density, options.interparticle_pressure_limit_psia)

    warnings = []
    if not _positive(bulk_density):
        warnings.append(tr("缺少有效体积密度"))
    if not _positive(skeletal_density):
        warnings.append(tr("缺少有效骨架密度"))
    if not _positive(surface_area):
        warnings.append(tr("缺少有效比表面积"))
    return PoreStructureResult(
        sample_name=result.sample_name,
        pressure=curve_pressure,
        cumulative_percent=np.clip(cumulative_percent, 0.0, 100.0),
        permeability_md=float(permeability_md),
        threshold_pressure_psia=float(threshold_pressure),
        characteristic_length_nm=float(characteristic_length),
        conductivity_formation_factor=float(conductivity_factor),
        tortuosity_factor=float(tortuosity_factor),
        tortuosity=float(tortuosity),
        surface_area_m2g=float(surface_area),
        bulk_density_gmL=float(bulk_density),
        skeletal_density_gmL=float(skeletal_density),
        threshold_is_calculated=threshold_is_calculated,
        conductivity_is_calculated=conductivity_is_calculated,
        warning=tr("；").join(warnings),
        interparticle_pressure_limit_psia=limit,
        interparticle_porosity_percent=inter_porosity,
        intraparticle_porosity_percent=intra_porosity,
    )


def porosity_split(pressure, volume, bulk_density, pressure_limit) -> tuple[float, float, float]:
    """(limit, interparticle %, intraparticle %) of the whole intrusion branch.

    The volume intruded up to the filling pressure limit (linear in pressure between
    measured points) fills the voids between particles; the rest fills pores inside
    them.  Both are referred to the bulk volume 1 / bulk density, as in PoreMaster.
    A limit outside the measured pressures assigns all of the volume to one side.
    """
    nan = float("nan")
    limit = _number(pressure_limit)
    if not (_positive(limit) and _positive(bulk_density)) or len(pressure) == 0:
        return (limit if _positive(limit) else nan), nan, nan
    total = float(volume[-1])
    if limit <= pressure[0]:
        below = 0.0 if limit < pressure[0] else float(volume[0])
    else:
        below = float(np.interp(limit, pressure, volume))
    return float(limit), 100.0 * below * bulk_density, 100.0 * (total - below) * bulk_density


def _selected_cumulative_percent(
    pressure: np.ndarray,
    volume: np.ndarray,
    pressure_min: float | None,
    pressure_max: float | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Normalize only the selected intrusion increment, as in Mayer–Stowe.

    Insert interpolated boundary points so the actual selection starts at zero
    and ends at 100, even when its edges fall between measurement pressures.
    Keep these display arrays separate from the transport calculations.
    """
    empty = np.array([], dtype=float)
    if pressure.size == 0:
        return empty, empty
    lo = float(pressure[0] if pressure_min is None else pressure_min)
    hi = float(pressure[-1] if pressure_max is None else pressure_max)
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return empty, empty
    lo, hi = sorted((lo, hi))
    lo = max(lo, float(pressure[0]))
    hi = min(hi, float(pressure[-1]))
    if lo >= hi:
        return empty, empty
    inner = pressure[(pressure > lo) & (pressure < hi)]
    selected_pressure = np.concatenate(([lo], inner, [hi]))
    selected_volume = np.interp(selected_pressure, pressure, volume)
    increment = float(selected_volume[-1] - selected_volume[0])
    if increment <= 0:
        return empty, empty
    percent = 100.0 * (selected_volume - selected_volume[0]) / increment
    return selected_pressure, np.clip(percent, 0.0, 100.0)


def _intrusion_data(result: MercuryResult) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mask = (
        np.isfinite(result.pressure)
        & (result.pressure > 0)
        & np.isfinite(result.cum_volume)
        & np.isfinite(result.diameter)
        & (result.diameter > 0)
        & (result.is_extrusion < 0.5)
    )
    pressure = np.asarray(result.pressure[mask], dtype=float)
    volume = np.asarray(result.cum_volume[mask], dtype=float)
    diameter = np.asarray(result.diameter[mask], dtype=float)
    if pressure.size:
        # Keep the points in measured order and skip any whose pressure does
        # not exceed the previous kept one (e.g. the small pressure dip right
        # after filling).  Sorting instead puts such a point in front and
        # creates an artificial slope peak; AutoPore's thresholds for the
        # affected files are only reproduced this way.
        keep = pressure > np.concatenate(([-np.inf], np.maximum.accumulate(pressure)[:-1]))
        pressure, volume, diameter = pressure[keep], volume[keep], diameter[keep]
    return pressure, volume, diameter


def _calculated_threshold_pressure(
    pressure: np.ndarray,
    volume: np.ndarray,
    pressure_min: float | None = None,
    pressure_max: float | None = None,
) -> float:
    if pressure_min is not None or pressure_max is not None:
        lo = float(pressure[0] if pressure_min is None else pressure_min)
        hi = float(pressure[-1] if pressure_max is None else pressure_max)
        lo, hi = sorted((lo, hi))
        selected = (pressure >= lo) & (pressure <= hi)
        # The caller rejects selections with fewer than three measured points.
        pressure = pressure[selected]
        volume = volume[selected]
    if pressure.size < 3:
        return float("nan")
    if pressure.size < 5:
        slopes = np.gradient(volume, pressure)
        return float(pressure[int(np.nanargmax(slopes))])
    volume_spline = Akima1DInterpolator(pressure, volume)
    node_slopes = np.asarray(volume_spline.derivative()(pressure), dtype=float)
    slope_spline = Akima1DInterpolator(pressure, node_slopes)

    # AutoPore maximizes the second Akima spline at an interior stationary
    # point.  End points are selection boundaries rather than candidate
    # threshold peaks; treating them as candidates makes the result track the
    # left calculation bar incorrectly.
    stationary = np.asarray(slope_spline.derivative().roots(extrapolate=False), dtype=float)
    stationary = stationary[
        np.isfinite(stationary)
        & (stationary > pressure[0])
        & (stationary < pressure[-1])
    ]
    if stationary.size:
        stationary = np.sort(stationary)
        curvature = np.asarray(slope_spline.derivative(2)(stationary), dtype=float)
        if np.any(curvature < 0):
            stationary = stationary[curvature < 0]
        values = np.asarray(slope_spline(stationary), dtype=float)
        finite = np.isfinite(values)
        if np.any(finite):
            candidates = stationary[finite]
            candidate_values = values[finite]
            # Two slope maxima of practically equal height: AutoPore reports
            # the lower-pressure one (2-TF700-1-1129: 1.017 psia with slope
            # 0.2291, not 1.143 psia with 0.2302).  Empirical 1 % tie band;
            # the next-closest pair in 62 reports is 1.07 % apart and agrees.
            peak = float(np.nanmax(candidate_values))
            near = candidate_values >= peak * (1.0 - TIE_BAND) if peak > 0 else candidate_values >= peak
            return float(candidates[int(np.argmax(near))])

    interior = np.arange(1, pressure.size - 1)
    if interior.size:
        return float(pressure[int(interior[np.nanargmax(node_slopes[interior])])])
    return float(pressure[int(np.nanargmax(node_slopes))])


def _calculated_permeability_nm2(
    pressure: np.ndarray,
    volume: np.ndarray,
    diameter: np.ndarray,
    threshold_pressure: float,
    characteristic_length: float,
    bulk_density: float,
    selection: tuple[float, float] | None = None,
) -> float:
    if not (_positive(characteristic_length) and _positive(bulk_density)):
        return float("nan")
    log_pressure = np.log10(pressure)
    volume_spline = Akima1DInterpolator(log_pressure, volume)
    # Mercury intruded below the start of a selected range is not pore volume
    # of the analysed family; without a selection this is the first point.
    start_volume = float(volume[0])
    washburn_constant = float(np.nanmedian(pressure * diameter))
    smallest_length = 0.0
    if selection is not None:
        start_volume = float(volume_spline(np.log10(selection[0])))
        # Lmax may not lie beyond the right edge of the selection.
        smallest_length = washburn_constant / selection[1]
    threshold_volume = float(volume_spline(np.log10(threshold_pressure)))
    if not np.isfinite(threshold_volume) or float(volume[-1]) <= threshold_volume:
        return float("nan")

    # AutoPore's Lmax: Akima spline through D³·(V − Vthreshold) at every
    # measured point (including those above Lc, where it is negative), then
    # the global maximum for D ≤ Lc.  A local search or a spline through only
    # the points beyond the threshold lands on the wrong peak for some samples.
    x = np.asarray(diameter, dtype=float)
    conductance = np.asarray((volume - threshold_volume) * x**3, dtype=float)
    order = np.argsort(x)
    x, conductance = x[order], conductance[order]
    unique = np.concatenate(([True], np.diff(x) > 0))
    x, conductance = x[unique], conductance[unique]
    upper = min(float(characteristic_length), float(x[-1]))
    lower = max(float(x[0]), smallest_length)
    if upper <= lower:
        return float("nan")
    if x.size >= 3:
        spline = Akima1DInterpolator(x, conductance)
        grid = np.geomspace(lower, upper, 20001)
        values = np.asarray(spline(grid), dtype=float)
        best = int(np.nanargmax(values))
        lo, hi = grid[max(best - 1, 0)], grid[min(best + 1, grid.size - 1)]
        optimum = minimize_scalar(lambda value: -float(spline(value)), bounds=(float(lo), float(hi)), method="bounded")
        maximum_length = float(optimum.x) if optimum.success and float(spline(optimum.x)) >= values[best] else float(grid[best])
    else:
        below = (x <= upper) & (x >= lower)
        if not np.any(below):
            return float("nan")
        maximum_length = float(x[below][int(np.nanargmax(conductance[below]))])

    # The conductance maximum is located on the volume above the threshold,
    # but φ·S(Lmax) in the Katz–Thompson expression is ρ_bulk times everything
    # intruded up to Lmax (matches the AutoPore reports; the above-threshold
    # fraction gives about half the reported permeability).
    volume_at_maximum = float(volume_spline(np.log10(washburn_constant / maximum_length)))
    if not np.isfinite(volume_at_maximum):
        volume_at_maximum = float(np.interp(maximum_length, diameter[::-1], volume[::-1]))
    filled_volume = volume_at_maximum - start_volume
    return float(
        (1.0 / 89.0)
        * maximum_length**2
        * (maximum_length / characteristic_length)
        * float(bulk_density)
        * filled_volume
    )


def _tortuosity_factor(calculated_area: float, bet_area: float, exponent: float) -> float:
    if not (_positive(calculated_area) and _positive(bet_area)):
        return float("nan")
    # Carniglia constriction correction.  At the cylindrical-pore default
    # epsilon=1 this reduces to sqrt(0.92*S_BET/S_MIP), matching AutoPore.
    return float((0.92 * bet_area / calculated_area) ** (1.0 / (1.0 + exponent)))


def _porosity_tortuosity_factor(bulk_density: float, total_volume: float) -> float:
    """Carniglia's porosity correlation, printed by AutoPore when no BET area is entered."""
    if not (_positive(bulk_density) and _positive(total_volume)):
        return float("nan")
    return float(2.23 - 1.13 * bulk_density * total_volume)


def _tortuosity(
    volume: np.ndarray,
    diameter: np.ndarray,
    permeability_nm2: float,
    bulk_density: float,
) -> float:
    """sqrt(π·ρ_bulk·Σ(ΔV·D²) / (96·K)) over the whole intrusion branch."""
    if not (_positive(permeability_nm2) and _positive(bulk_density)):
        return float("nan")
    mean_diameter = 0.5 * (diameter[:-1] + diameter[1:])
    pore_moment = float(np.sum(np.diff(volume) * mean_diameter**2))
    if pore_moment <= 0:
        return float("nan")
    return float(np.sqrt(np.pi * bulk_density * pore_moment / (96.0 * permeability_nm2)))


def _empty_result(sample_name: str, warning: str) -> PoreStructureResult:
    return PoreStructureResult(
        sample_name=sample_name,
        pressure=np.array([], dtype=float),
        cumulative_percent=np.array([], dtype=float),
        permeability_md=float("nan"),
        threshold_pressure_psia=float("nan"),
        characteristic_length_nm=float("nan"),
        conductivity_formation_factor=float("nan"),
        tortuosity_factor=float("nan"),
        tortuosity=float("nan"),
        surface_area_m2g=float("nan"),
        bulk_density_gmL=float("nan"),
        skeletal_density_gmL=float("nan"),
        threshold_is_calculated=True,
        conductivity_is_calculated=True,
        warning=warning,
    )


def _number(value, default: float = float("nan")) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    return number if np.isfinite(number) else float(default)


def _positive(value) -> bool:
    try:
        return bool(np.isfinite(float(value)) and float(value) > 0)
    except (TypeError, ValueError):
        return False


def _fmt(value: float, digits: int) -> str:
    if not np.isfinite(value):
        return "—"
    return f"{value:.{digits}f}"
