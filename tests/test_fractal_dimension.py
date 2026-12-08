from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mercury_app.core import calculate_fractal_dimension, load_smp
from mercury_app.core.fractal_dimension import default_fractal_ranges, fit_fractal_region

SAMPLE_FILE = Path(__file__).resolve().parents[2] / "2-M5G2.SMP"


def _power_law_result(dimension: float = 2.6, threshold: float = 100.0):
    """Sharp step at the threshold followed by I ∝ (P − Pt)^(3 − D)."""
    above = np.geomspace(1.0, 5000.0, 40)
    pressure = np.concatenate(([10.0, 40.0, 80.0, 99.0], threshold + above))
    tail = 0.5 * above ** (3.0 - dimension)
    volume = np.concatenate(([0.0, 0.0, 0.0, 0.0], tail))
    return SimpleNamespace(
        sample_name="synthetic",
        pressure=pressure,
        cum_volume=volume,
        diameter=180.0 / pressure,
        is_extrusion=np.zeros_like(pressure),
    )


def test_fit_recovers_power_law_dimension() -> None:
    x = np.geomspace(1.0, 1000.0, 25)
    fit = fit_fractal_region(x, 0.2 * x ** 0.35, (2.0, 500.0))
    assert fit.dimension == pytest.approx(2.65)
    assert fit.rms_error == pytest.approx(0.0, abs=1e-12)
    assert 0 < fit.point_count < 25
    line_x, line_y = fit.line()
    np.testing.assert_allclose(line_y, 0.2 * line_x ** 0.35)


def test_region_without_enough_points_is_invalid() -> None:
    x = np.geomspace(1.0, 1000.0, 25)
    fit = fit_fractal_region(x, x ** 0.5, (5000.0, 9000.0))
    assert not fit.is_valid
    assert fit.point_count == 0
    assert fit.line()[0].size == 0


def test_fractal_volume_tick_labels_follow_zoom_multiplier(qt_runtime) -> None:
    from mercury_app.ui.main_window import MainWindow
    from mercury_app.ui.plots import plot_fractal_dimension_multi

    window = MainWindow()
    window.analysis_tabs.setCurrentWidget(window.fractal_page)
    window.show()
    plot = window.fractal_plot
    analysis = calculate_fractal_dimension(
        _power_law_result(), 50.0, 4000.0, threshold_pressure_psia=100.0,
    )
    plot_fractal_dimension_multi(plot, [analysis], [True], ["#2563eb"])
    axis = plot.getAxis("left")
    for multiplier in (1.0, 0.001, 1.0):
        plot.setYRange(np.log10(multiplier), np.log10(6 * multiplier), padding=0)
        qt_runtime.processEvents()
        scale = axis.autoSIPrefixScale * axis.scale
        assert scale == pytest.approx(1 / multiplier)
        ticks = np.log10(np.array([1, 2, 5]) * multiplier)
        assert axis.tickStrings(ticks, scale, None) == ["1", "2", "5"]


def test_volume_is_relative_to_lower_selection_boundary_and_above_threshold() -> None:
    result = _power_law_result(dimension=2.6, threshold=100.0)
    analysis = calculate_fractal_dimension(result, 50.0, 4000.0, threshold_pressure_psia=100.0)
    assert analysis.is_valid and not analysis.threshold_is_calculated
    assert np.all(analysis.pressure > 100.0)
    # Right selection boundary is an interpolated point.
    assert analysis.pressure[-1] == pytest.approx(4000.0)
    np.testing.assert_allclose(analysis.pressure_above_threshold, analysis.pressure - 100.0)
    assert analysis.volume[-1] == pytest.approx(0.5 * 3900.0 ** 0.4, rel=1e-3)
    backbone, percolation = default_fractal_ranges(analysis.pressure)
    assert backbone[0] < backbone[1] < percolation[0] < percolation[1]
    assert analysis.backbone.is_valid and analysis.percolation.is_valid


@pytest.mark.skipif(not SAMPLE_FILE.exists(), reason="AutoPore sample is unavailable")
def test_dimensions_match_autopore_v9600_screen() -> None:
    # AutoPore V 9600 2.03.00, 2-M5G2.SMP, selection ≈ 10.4 – 9180 psia:
    #   Threshold Pressure (Calculated): 22.08 psia
    #   Percolation region (≈1431 – 3459 psia, 6 points): Fractal Dimension 2.686
    #   Backbone region    (≈1380 – 1974 psia, 2 points): Fractal Dimension 2.430
    analysis = calculate_fractal_dimension(
        load_smp(SAMPLE_FILE), 10.37, 9183.0,
        backbone_range=(1380.0, 1974.0), percolation_range=(1431.0, 3459.0),
    )
    assert analysis.threshold_pressure_psia == pytest.approx(22.08, abs=0.005)
    assert analysis.pressure[0] == pytest.approx(22.46, abs=0.01)
    assert analysis.volume[0] == pytest.approx(0.196, abs=0.005)
    assert (analysis.percolation.point_count, analysis.backbone.point_count) == (6, 2)
    assert f"{analysis.percolation.dimension:.3f}" == "2.686"
    assert f"{analysis.backbone.dimension:.3f}" == "2.430"


@pytest.mark.skipif(not SAMPLE_FILE.exists(), reason="AutoPore sample is unavailable")
def test_fractal_page_updates_with_selection_and_fit_regions() -> None:
    from mercury_app.ui.main_window import FRACTAL_HEADERS, MainWindow

    window = MainWindow()
    window.load_files([SAMPLE_FILE, SAMPLE_FILE])
    window.on_active_tab_changed(0)
    assert window.analysis_tabs.tabText(4) == "分形维数"
    # Nothing is calculated until the page (or its table) is shown.
    assert window._fractal_dirty and window.fractal_results == []
    window.analysis_tabs.setCurrentIndex(4)
    assert not window._fractal_dirty
    assert window.fractal_reset_ranges_button.text() == "默认拟合区间"
    table = window.fractal_summary_table
    controller = window.fractal_table_controller
    assert controller in window.result_table_controllers
    controller.set_samples_as_columns(False)
    assert (table.rowCount(), table.columnCount()) == (2, len(FRACTAL_HEADERS))
    assert len(window.fractal_results) == 2
    assert set(window._fractal_fit_regions) == {"backbone", "percolation"}
    label = window.fractal_summary_label.text()
    assert "骨架形成区" in label and "逾渗区" in label
    assert "阈值压力" not in label and "（" not in label
    legend_names = [entry[1].text for entry in window.fractal_plot.plotItem.legend.items]
    assert any(name.startswith("阈值压力：") for name in legend_names)

    # Moving the pressure selection recalculates the threshold.
    window.fractal_pressure_region.setRegion([float(np.log10(10.37)), float(np.log10(9183.0))])
    window._update_fractal_selection()
    assert window.fractal_results[0].threshold_pressure_psia == pytest.approx(22.08, abs=0.005)

    # Dragging a fit region stores user limits and refits without a redraw.
    fit_items = window._fractal_fit_items
    window._fractal_fit_regions["percolation"].setRegion([float(np.log10(1431.0)), float(np.log10(3459.0))])
    window._update_fractal_selection()
    assert window.fractal_percolation_range == pytest.approx((1431.0, 3459.0))
    assert window._fractal_fit_items is fit_items
    assert table.item(0, 5).text() == "2.686"
    assert "D = 2.686" in window.fractal_summary_label.text()

    # The table follows the shared "结果表方向" setting.
    controller.toggle()
    assert window.pore_table_controller.samples_as_columns
    assert (table.rowCount(), table.columnCount()) == (len(FRACTAL_HEADERS) - 1, 3)
    assert table.item(4, 0).text() == "逾渗区 D" and table.item(4, 1).text() == "2.686"
    controller.toggle()

    # Fit limits belong to the sample: the other one keeps its own defaults.
    default_d = table.item(1, 5).text()
    assert default_d != "2.686"
    window.on_active_tab_changed(1)
    assert window.fractal_percolation_range is None
    left, right = window._fractal_fit_regions["percolation"].getRegion()
    assert (10.0 ** left, 10.0 ** right) != pytest.approx((1431.0, 3459.0))
    window._reset_fractal_fit_ranges()  # only affects the active sample
    assert table.item(0, 5).text() == "2.686"
    window.on_active_tab_changed(0)
    assert window.fractal_percolation_range == pytest.approx((1431.0, 3459.0))
    left, right = window._fractal_fit_regions["percolation"].getRegion()
    assert (10.0 ** left, 10.0 ** right) == pytest.approx((1431.0, 3459.0))

    window._reset_fractal_fit_ranges()
    assert window.fractal_percolation_range is None
    assert table.item(0, 5).text() == default_d

    # Switching the active sample keeps the lower plot and its selection.
    region = window.fractal_pressure_region
    window.on_active_tab_changed(1)
    assert window.fractal_pressure_region is region
    assert not window._fractal_dirty

    # Off screen, changes only mark the page dirty; the table tab refreshes it.
    window.analysis_tabs.setCurrentIndex(0)
    window.detail_tabs.setCurrentIndex(0)
    window.on_active_tab_changed(0)
    assert window._fractal_dirty
    window.detail_tabs.setCurrentWidget(table)
    assert not window._fractal_dirty
