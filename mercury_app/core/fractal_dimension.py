from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .models import MercuryResult
from .pore_structure import _calculated_threshold_pressure, _intrusion_data
from mercury_app.i18n import tr


# AutoPore reports a dimension from as few as two points in a region.
MIN_FIT_POINTS = 2


@dataclass(frozen=True)
class FractalRegionFit:
    """Least-squares fit of log10(V) = (3 - D) * log10(P) + log10(alpha)."""

    lower: float
    upper: float
    point_count: int = 0
    dimension: float = float("nan")
    slope: float = float("nan")
    intercept: float = float("nan")
    rms_error: float = float("nan")

    @property
    def is_valid(self) -> bool:
        return bool(np.isfinite(self.dimension))

    def line(self) -> tuple[np.ndarray, np.ndarray]:
        """End points of the fitted line over its own range (linear units)."""
        if not self.is_valid:
            return np.array([], dtype=float), np.array([], dtype=float)
        x = np.array([self.lower, self.upper], dtype=float)
        return x, 10.0 ** (self.slope * np.log10(x) + self.intercept)


@dataclass(frozen=True)
class FractalDimensionResult:
    sample_name: str
    threshold_pressure_psia: float
    pressure: np.ndarray
    volume: np.ndarray
    backbone: FractalRegionFit = field(default_factory=lambda: FractalRegionFit(float("nan"), float("nan")))
    percolation: FractalRegionFit = field(default_factory=lambda: FractalRegionFit(float("nan"), float("nan")))
    threshold_is_calculated: bool = True
    warning: str = ""

    @property
    def is_valid(self) -> bool:
        return bool(self.pressure.size) and np.isfinite(self.threshold_pressure_psia)

    @property
    def pressure_above_threshold(self) -> np.ndarray:
        """P - Pt, the abscissa of AutoPore's "Volume Scaling" graph."""
        return self.pressure - self.threshold_pressure_psia


def calculate_fractal_dimension(
    result: MercuryResult,
    pressure_min: float | None = None,
    pressure_max: float | None = None,
    backbone_range: tuple[float, float] | None = None,
    percolation_range: tuple[float, float] | None = None,
    threshold_pressure_psia: float | None = None,
) -> FractalDimensionResult:
    """AutoPore-style fractal dimensions of the first intrusion curve.

    The threshold pressure Pt is the steepest point of the intrusion curve
    inside the selected pressure range (same algorithm as the pore-structure
    page).  The scaling data are the points of the selection above Pt, with
    y = volume intruded since the lower selection boundary (both boundaries
    are interpolated).  Each region, given as an absolute pressure range, is
    fitted with a straight line in log-log coordinates and D = 3 - slope.

    The AutoPore manual writes the abscissa as P - Pt, but AutoPore V 9600
    2.03.00 plots and fits its two region graphs against P itself (only its
    "Volume Scaling" graph uses P - Pt).  The displayed dimensions of
    2-M5G2.SMP (2.686 / 2.430) are reproduced with P, not with P - Pt, so the
    fit follows the software.
    """

    pressure, volume, _diameter = _intrusion_data(result)
    if pressure.size < 3:
        return _empty_result(result.sample_name, tr("有效进汞数据点不足。"))

    lo = float(pressure[0] if pressure_min is None else pressure_min)
    hi = float(pressure[-1] if pressure_max is None else pressure_max)
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return _empty_result(result.sample_name, tr("压力选区无效。"))
    lo, hi = sorted((lo, hi))
    lo = max(lo, float(pressure[0]))
    hi = min(hi, float(pressure[-1]))
    if lo >= hi:
        return _empty_result(result.sample_name, tr("压力选区内没有进汞数据。"))

    threshold_is_calculated = not (
        threshold_pressure_psia is not None
        and np.isfinite(threshold_pressure_psia)
        and threshold_pressure_psia > 0
    )
    if threshold_is_calculated:
        threshold = _calculated_threshold_pressure(pressure, volume, pressure_min=lo, pressure_max=hi)
    else:
        threshold = float(threshold_pressure_psia)

    inner = pressure[(pressure > lo) & (pressure < hi)]
    selected_pressure = np.concatenate(([lo], inner, [hi]))
    selected_volume = np.interp(selected_pressure, pressure, volume)
    relative_volume = selected_volume - selected_volume[0]
    keep = (selected_pressure > threshold) & (relative_volume > 0) & np.isfinite(relative_volume)
    x = np.asarray(selected_pressure[keep], dtype=float)
    y = np.asarray(relative_volume[keep], dtype=float)
    if x.size == 0:
        return FractalDimensionResult(
            sample_name=result.sample_name,
            threshold_pressure_psia=float(threshold),
            pressure=x,
            volume=y,
            threshold_is_calculated=threshold_is_calculated,
            warning=tr("阈值压力以上没有可用数据点。"),
        )

    default_backbone, default_percolation = default_fractal_ranges(x)
    return FractalDimensionResult(
        sample_name=result.sample_name,
        threshold_pressure_psia=float(threshold),
        pressure=x,
        volume=y,
        backbone=fit_fractal_region(x, y, backbone_range or default_backbone),
        percolation=fit_fractal_region(x, y, percolation_range or default_percolation),
        threshold_is_calculated=threshold_is_calculated,
    )


def default_fractal_ranges(
    pressure: np.ndarray,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Backbone = lower half of the points, percolation = upper half.

    The split is made by point count rather than by axis span, so that each
    half has data to fit.
    """
    x = np.asarray(pressure, dtype=float)
    x = np.unique(x[np.isfinite(x) & (x > 0)])
    if x.size == 0:
        return (1.0, 10.0), (10.0, 100.0)
    if x.size < 4:
        low, high = float(x[0]), float(x[-1])
        if high <= low:
            low, high = low / 2.0, high * 2.0
        middle = float(np.sqrt(low * high))
        return (low, middle), (middle, high)
    backbone_end = max(1, int(np.ceil(x.size * 0.45)) - 1)
    percolation_start = min(x.size - 2, int(np.floor(x.size * 0.55)))
    backbone_end = min(backbone_end, x.size - 2)
    percolation_start = max(percolation_start, backbone_end + 1)
    return (float(x[0]), float(x[backbone_end])), (float(x[percolation_start]), float(x[-1]))


def fit_fractal_region(
    pressure: np.ndarray,
    volume: np.ndarray,
    limits: tuple[float, float],
) -> FractalRegionFit:
    lower, upper = sorted((float(limits[0]), float(limits[1])))
    x = np.asarray(pressure, dtype=float)
    y = np.asarray(volume, dtype=float)
    # Tolerate round-off at boundaries that were themselves derived from data.
    tolerance = 1e-9
    selected = (x >= lower * (1.0 - tolerance)) & (x <= upper * (1.0 + tolerance)) & (x > 0) & (y > 0)
    count = int(np.count_nonzero(selected))
    if count < MIN_FIT_POINTS:
        return FractalRegionFit(lower=lower, upper=upper, point_count=count)
    log_x = np.log10(x[selected])
    log_y = np.log10(y[selected])
    if float(np.ptp(log_x)) <= 0:
        return FractalRegionFit(lower=lower, upper=upper, point_count=count)
    slope, intercept = np.polyfit(log_x, log_y, 1)
    residual = log_y - (slope * log_x + intercept)
    return FractalRegionFit(
        lower=lower,
        upper=upper,
        point_count=count,
        dimension=float(3.0 - slope),
        slope=float(slope),
        intercept=float(intercept),
        rms_error=float(np.sqrt(np.mean(residual**2))),
    )


def _empty_result(sample_name: str, warning: str) -> FractalDimensionResult:
    empty = np.array([], dtype=float)
    return FractalDimensionResult(
        sample_name=sample_name,
        threshold_pressure_psia=float("nan"),
        pressure=empty,
        volume=empty,
        warning=warning,
    )
