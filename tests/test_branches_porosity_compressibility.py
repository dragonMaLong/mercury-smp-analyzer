"""Extrusion distributions and display modes, the porosity split, and compressibility."""
import os
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mercury_app.core import calculate_pore_structure, load_smp, summary_metrics  # noqa: E402
from mercury_app.core.metrics import compressibility  # noqa: E402
from mercury_app.core.pore_structure import default_pore_structure_options, porosity_split  # noqa: E402
from mercury_app.ui.analysis_table import ANALYSIS_HEADERS, analysis_values  # noqa: E402
from mercury_app.ui.plots import distribution_plot_data, distribution_values  # noqa: E402

DATA = Path(__file__).resolve().parents[2]
SAMPLE = DATA / "2-1.SMP"
needs_sample = pytest.mark.skipif(not SAMPLE.exists(), reason="sample file not available")


def test_porosity_split_interpolates_at_the_limit_and_adds_up():
    pressure, volume = np.array([10.0, 40.0, 60.0, 1000.0]), np.array([0.0, 0.1, 0.3, 0.5])
    limit, inter, intra = porosity_split(pressure, volume, 0.8, 50.0)
    assert limit == 50.0
    assert inter == pytest.approx(100 * 0.2 * 0.8)          # halfway between 40 and 60 psia
    assert inter + intra == pytest.approx(100 * 0.5 * 0.8)   # the two parts make the total
    assert porosity_split(pressure, volume, 0.8, 5.0)[1:] == (0.0, pytest.approx(40.0))
    assert porosity_split(pressure, volume, 0.8, 5000.0)[1:] == (pytest.approx(40.0), 0.0)
    assert all(np.isnan(porosity_split(pressure, volume, float("nan"), 50.0)[1:]))


@needs_sample
def test_pore_structure_reports_the_split_for_the_chosen_limit():
    from dataclasses import replace
    result = load_smp(SAMPLE)
    options = default_pore_structure_options(result)
    assert options.interparticle_pressure_limit_psia == 50.0
    default = calculate_pore_structure(result, options)
    total = default.interparticle_porosity_percent + default.intraparticle_porosity_percent
    assert total == pytest.approx(100 * result.total_pore_volume * default.bulk_density_gmL, rel=1e-9)
    higher = calculate_pore_structure(result, replace(options, interparticle_pressure_limit_psia=500.0))
    assert higher.interparticle_pressure_limit_psia == 500.0
    assert higher.interparticle_porosity_percent > default.interparticle_porosity_percent
    # the split describes the whole intrusion branch, whatever range is selected
    ranged = calculate_pore_structure(result, options, 400.0, 10000.0)
    assert ranged.interparticle_porosity_percent == pytest.approx(default.interparticle_porosity_percent)


def _line_result(slope=2.0e-6):
    class Result:
        pressure = np.array([100.0, 1000.0, 2000.0, 3000.0, 4000.0, 3000.0])
        cum_volume = 0.3 + slope * pressure
        is_extrusion = np.array([0, 0, 0, 0, 0, 1.0])
    return Result()


def test_compressibility_follows_the_poremaster_formula():
    modulus, beta = compressibility(_line_result(), 1000.0, 4000.0, 2.0)
    assert modulus == pytest.approx(6894.76 / (2.0 * 2.0e-6))
    assert beta == pytest.approx(1.0 / modulus)
    # checked against PoreMaster 8.01, tagged copy of its zeolite demo file:
    # slope 1.6219E-05 (cc/g)/psi with He density 2 g/cc -> 2.1256E+08 N/m², 4.7046E-09 m²/N
    assert 6894.76 / (2.0 * 1.6219e-5) == pytest.approx(2.1256e8, rel=1e-4)
    for args in ((_line_result(), 1000.0, 1000.0, 2.0),        # a single pressure
                 (_line_result(), 1000.0, 4000.0, float("nan")),  # no density
                 (_line_result(-1e-6), 1000.0, 4000.0, 2.0)):  # volume falling with pressure
        assert all(np.isnan(compressibility(*args)))


@needs_sample
def test_analysis_table_ends_with_modulus_and_compressibility():
    from mercury_app.core import metrics_for_pressure_range
    result = load_smp(SAMPLE)
    assert ANALYSIS_HEADERS[-2:] == ("体积弹性模量 (N/m²)", "固体压缩率 (m²/N)")
    segment = metrics_for_pressure_range(result, 10000.0, 60000.0)
    values = analysis_values(result, segment)
    expected = compressibility(result, 10000.0, 60000.0, summary_metrics(result).apparent_density)
    assert [value for value, _text in values[-2:]] == pytest.approx(list(expected), nan_ok=True)
    doubled = analysis_values(result, segment, 2 * summary_metrics(result).apparent_density)
    if np.isfinite(expected[0]):
        assert doubled[-2][0] == pytest.approx(expected[0] / 2)
    assert [text for _value, text in analysis_values(result)[-2:]] == ["—", "—"]


@needs_sample
def test_extrusion_distribution_is_positive_and_modes_are_consistent():
    result = load_smp(SAMPLE)
    assert np.any(result.is_extrusion >= 0.5)
    intrusion = distribution_plot_data(result)
    mask = (result.is_extrusion < 0.5) & (result.diameter > 0) & np.isfinite(result.log_diff_intrusion)
    assert np.array_equal(np.sort(intrusion["x"]), np.sort(result.diameter[mask]))   # default unchanged
    extrusion = distribution_plot_data(result, extrusion=True)
    assert extrusion["x"].size and np.all(extrusion["y"] >= 0) and extrusion["y"].max() > 0
    # the stored extrusion derivative is negative where the volume really falls
    branch, _ = distribution_values(result, "log", extrusion=True)
    assert np.nanmin(result.log_diff_intrusion[branch]) < 0
    # dV/dP = dV/dD · D / P, and the pressure axis carries the same points
    mask, linear = distribution_values(result, "linear")
    _, per_pressure = distribution_values(result, "pressure")
    assert per_pressure[mask] == pytest.approx(linear[mask] * result.diameter[mask] / result.pressure[mask])
    by_pressure = distribution_plot_data(result, y_mode="pressure", x_mode="pressure")
    assert np.all(np.diff(by_pressure["x"]) >= 0) and by_pressure["x"].size == intrusion["x"].size


@needs_sample
def test_distribution_option_bar_drives_branches_per_sample_and_modes_for_all():
    from pyqtgraph.Qt import QtWidgets
    from mercury_app.ui.main_window import MainWindow
    other = DATA / "2-TF700-1-1129.SMP"
    if not other.exists():
        pytest.skip("second sample file not available")
    application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow()
    try:
        window.load_files([str(SAMPLE), str(other)])
        first, second = window.results
        plot = window.distribution_plot.getPlotItem()

        def curves():
            return len(plot.listDataItems())

        assert window.analysis_tabs.widget(0) is window.plot_splitter
        assert window.distribution_intrusion_check.isChecked() and not window.distribution_extrusion_check.isChecked()
        base = curves()
        window.on_active_tab_changed(0)
        window.distribution_extrusion_check.setChecked(True)            # only the current sample
        assert window._distribution_branches_for(first) == (True, True)
        assert window._distribution_branches_for(second) == (True, False)
        assert curves() == base + 2
        window.on_active_tab_changed(1)                                 # the boxes follow the sample
        assert not window.distribution_extrusion_check.isChecked()
        window.on_active_tab_changed(0)
        assert window.distribution_extrusion_check.isChecked()
        window.distribution_apply_all_button.click()
        assert window._distribution_branches_for(second) == (True, True)
        window.distribution_default_button.click()                      # current sample only
        assert window._distribution_branches_for(first) == (True, False)
        assert window._distribution_branches_for(second) == (True, True)
        window.distribution_all_default_button.click()
        assert window.distribution_branches == {} and curves() == base

        window.distribution_intrusion_check.setChecked(False)           # nothing of this sample is drawn
        assert window.distribution_curve_data[0] is None
        assert window.distribution_selected_curve.xData is None or not len(window.distribution_selected_curve.xData)
        window.distribution_default_button.click()

        window.distribution_y_combo.setCurrentIndex(window.distribution_y_combo.findData("pressure"))
        assert window.distribution_y_mode == "pressure"
        assert "dV/dP" in plot.getAxis("left").labelText
        window.distribution_x_combo.setCurrentIndex(window.distribution_x_combo.findData("pressure"))
        assert "压力" in plot.getAxis("bottom").labelText
        assert not window.distribution_region.isVisible()               # the range stays on the lower plot
        assert window.distribution_curve_data[0]["x"].max() == pytest.approx(
            np.nanmax(first.pressure[first.is_extrusion < 0.5]))
        window.distribution_x_combo.setCurrentIndex(window.distribution_x_combo.findData("diameter"))
        assert window.distribution_region.isVisible()
        window.distribution_y_combo.setCurrentIndex(window.distribution_y_combo.findData("log"))

        # the limit typed on the pore-structure page reaches the table
        window.pore_interparticle_limit_spin.setValue(500.0)
        assert window.pore_structure_results[window.active_index].interparticle_pressure_limit_psia == 500.0
        window.delete_samples([0, 1])
        assert window.distribution_branches == {}
    finally:
        window.close()
        window.deleteLater()
        application.processEvents()
