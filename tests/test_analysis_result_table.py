"""The "分析结果" tab lists per-sample results and follows the selected range."""
from __future__ import annotations

import numpy as np
import pytest

from mercury_app.core import summary_metrics
from mercury_app.core.metrics import metrics_for_pressure_range
from mercury_app.core.models import MercuryResult
from mercury_app.ui.analysis_table import ANALYSIS_HEADERS, SELECTION_START, analysis_values


def _result(name: str, scale: float) -> MercuryResult:
    pressure = np.array([1., 10., 100., 1000., 10000.])
    volume = scale * np.array([0.0, 0.05, 0.2, 0.35, 0.4])
    rows = [
        {
            "pressure": p,
            "diameter": 180000. / p,
            "cum_vol": v,
            "incr_vol": i,
            "log_diff": i,
            "pct_total": float("nan"),
            "pct_incr": float("nan"),
        }
        for p, v, i in zip(pressure, volume, np.diff(volume, prepend=0.))
    ]
    return MercuryResult.from_rows(
        {
            "file_name": name,
            "sample_name": name,
            "sample_mass_g": 1.,
            "adv_contact_angle_deg": 130.,
            "surface_tension_dynes_cm": 485.,
            "penetrometer_bulb_volume_mL": 2.,
            "mercury_mass_g": 13.5,
            "mercury_density_gmL": 13.5,
        },
        rows,
    )


def test_values_pair_each_result_with_its_pressure_row():
    result = _result("A.SMP", 1.)
    summary = summary_metrics(result)
    segment = metrics_for_pressure_range(result, 10., 1000.)
    values = dict(zip(ANALYSIS_HEADERS[1:], analysis_values(result, segment)))

    assert len(values) == len(ANALYSIS_HEADERS) - 1
    names = list(values)
    assert not any("对应" in name for name in names)
    assert values["总入汞体积 (mL/g)"] == (pytest.approx(summary.total_intrusion_volume), "0.4")
    assert values["最大压力 (psia)"][1] == "10000"
    assert values["孔隙率 (%)"][0] == pytest.approx(summary.porosity)
    assert values["压力范围 (psia)"][1] == "10 – 1000"
    assert values["孔容 (mL/g)"][0] == pytest.approx(segment.pore_volume)
    assert names[:2] == ["进汞接触角 (°)", "表面张力 (dynes/cm)"]
    assert (values["进汞接触角 (°)"], values["表面张力 (dynes/cm)"]) == ((130., "130"), (485., "485"))
    assert "选区数据点数" not in values

    without_range = analysis_values(result)
    assert without_range[:SELECTION_START - 1] == analysis_values(result, segment)[:SELECTION_START - 1]
    assert all(text == "—" for _, text in without_range[SELECTION_START - 1:])


def test_volume_with_fractional_log_bins_is_additive():
    result = _result("A.SMP", 1.)
    def select(lo, hi):
        return metrics_for_pressure_range(result, lo, hi)

    # 10–100 psia contains 0.15 mL/g. Both edges can be strictly inside it.
    left, middle, right = 10**1.25, 10**1.5, 10**1.75
    half = select(right, left)
    assert half.point_count == 0 and np.isnan(half.peak_value)
    assert half.pore_volume == pytest.approx(.075)
    assert half.pore_volume_percent == pytest.approx(18.75)
    assert (half.diameter_min, half.diameter_max) == pytest.approx((180000/right, 180000/left))
    assert select(left, middle).pore_volume + select(middle, right).pore_volume == pytest.approx(half.pore_volume)
    assert select(1, middle).pore_volume + select(middle, 10000).pore_volume == pytest.approx(.4)
    assert select(10, 100).pore_volume == pytest.approx(.15)
    assert select(100, 100).pore_volume == 0
    assert select(.1, .9).pore_volume == select(10001, 20000).pore_volume == 0
    assert select(.1, 20000).pore_volume == pytest.approx(.4)


def test_volume_uses_adjacent_eligible_intervals_and_keeps_positive_increments():
    result = _result("B.SMP", 1.)
    result.pressure[:] = [1., 10., 10., 100., 10.]
    result.incremental_volume[:] = [0, .1, .02, -.03, .04]
    result.is_extrusion[-1] = 1
    assert metrics_for_pressure_range(result, 1, 10).pore_volume == pytest.approx(.12)
    assert metrics_for_pressure_range(result, 10, 100).pore_volume == 0
    all_branches = metrics_for_pressure_range(result, 10**1.25, 10**1.75, intrusion_only=False)
    assert all_branches.pore_volume == pytest.approx(.02)
    result.pressure[2] = np.nan
    result.incremental_volume[3] = .2
    assert metrics_for_pressure_range(result, 20, 50).pore_volume == 0


def test_green_edges_update_volume_without_crossing_a_point(qt_runtime, monkeypatch):
    from pyqtgraph.Qt import QtTest
    from mercury_app.ui import main_window
    from mercury_app.core.pdf_export import build_report_from_window

    window = main_window.MainWindow()
    result = _result("A.SMP", 1.)
    monkeypatch.setattr(main_window, "load_smp", lambda _path: result)
    window.load_file("A.SMP")

    def move_green(lo, hi):
        updated = QtTest.QSignalSpy(window.selected_pore_volume_table.itemChanged)
        window.distribution_region.setRegion(window._diameter_to_region_values(lo, hi))
        assert len(updated) or updated.wait(3000)

    for hi in (30., 45., 60.):
        diameters = (180000 / hi, 180000 / 20.)
        move_green(*diameters)
        amount = .15 * np.log10(hi / 20.)
        metrics = window.segment_metrics[id(result)]
        assert metrics.point_count == 0 and metrics.pore_volume == pytest.approx(amount)
        assert float(window.selected_pore_volume_table.item(0, 1).text()) == pytest.approx(amount, rel=5e-6)
        assert window._selected_pore_volume_sort_key(result) == pytest.approx(amount)
        report = build_report_from_window(window, [result], include_figures=False)
        table = next(t for t in report.tables if t.title == "选区孔容")
        volume = table.columns[0][1][table.row_labels.index("孔容")]
        assert float(volume.split()[0]) == pytest.approx(amount, rel=5e-6)
    move_green(9000., 9000.)
    assert window.segment_metrics[id(result)].pore_volume == 0


def test_tab_follows_selection_orientation_and_sorting(qt_runtime):
    from mercury_app.ui.main_window import MainWindow, QtCore

    window = MainWindow()
    try:
        assert window.detail_tabs.tabText(1) == "分析结果"
        assert window.detail_tabs.widget(1) is window.analysis_result_table
        window.results = [_result("B.SMP", 2.), _result("A.SMP", 1.)]
        window.visible_results = [True, True]
        window._build_metric_tabs()
        table = window.analysis_result_table
        controller = window.analysis_table_controller
        controller.set_samples_as_columns(True)
        assert window.pore_table_controller.samples_as_columns

        def column(sample):
            return {name: table.item(row, sample + 1).text() for row, name in enumerate(ANALYSIS_HEADERS[1:])}

        window._refresh_all_metric_tables(10., 1000.)
        assert [table.horizontalHeaderItem(i).text() for i in range(3)] == ["参数", "B.SMP", "A.SMP"]
        assert table.rowCount() == len(ANALYSIS_HEADERS) - 1
        assert [table.item(row, 0).text() for row in range(table.rowCount())] == list(ANALYSIS_HEADERS[1:])
        assert column(0)["总入汞体积 (mL/g)"] == "0.8"
        assert column(1)["压力范围 (psia)"] == "10 – 1000"
        wide = column(1)["孔容 (mL/g)"]
        window._refresh_all_metric_tables(10., 100.)
        assert column(1)["压力范围 (psia)"] == "10 – 100"
        assert float(column(1)["孔容 (mL/g)"]) < float(wide)
        assert column(1)["总入汞体积 (mL/g)"] == "0.4"

        # Results moved out of the sample information table.
        info = window.metric_tables[0]
        info_names = [info.item(row, 0).text() for row in range(info.rowCount())]
        assert "样品质量" in info_names and "数据点数" in info_names
        assert not {"孔隙率", "总入汞体积", "最大压力", "孔容", "压力范围", "进汞接触角", "表面张力"} & set(info_names)

        # Either result table switches both; the pore-structure table keeps its rows.
        window.pore_table_controller.toggle()
        assert not controller.samples_as_columns
        assert (table.rowCount(), table.columnCount()) == (2, len(ANALYSIS_HEADERS))
        assert table.horizontalHeaderItem(3).text() == "总入汞体积 (mL/g)"
        assert table.item(1, 3).text() == "0.4"
        assert len(controller.sample_items(1)) == len(ANALYSIS_HEADERS)

        window._sort_analysis_results(3)
        assert [result.metadata["file_name"] for result in window.results] == ["A.SMP", "B.SMP"]
        window._sort_analysis_results(3)
        assert [result.metadata["file_name"] for result in window.results] == ["B.SMP", "A.SMP"]
        assert table.item(0, 0).text() == "B.SMP"

        index = table.model().index(1, 3)
        table.selectionModel().select(index, QtCore.QItemSelectionModel.ClearAndSelect)
        window._copy_pore_structure_selection(table)
        assert qt_runtime.clipboard().text().splitlines() == ["样品\t总入汞体积 (mL/g)", "A.SMP\t0.4"]
    finally:
        window.close()
        qt_runtime.processEvents()


def test_frozen_parameter_names_follow_vertical_scrolling(qt_runtime):
    from mercury_app.ui.main_window import MainWindow

    window = MainWindow()
    try:
        window.results = [_result("A.SMP", 1.), _result("B.SMP", 2.)]
        window.visible_results = [True, True]
        window._build_metric_tabs()
        window.analysis_table_controller.set_samples_as_columns(True)
        window._refresh_all_metric_tables(10., 1000.)
        window.detail_tabs.setCurrentIndex(1)
        window.resize(800, 537)
        window.show()
        qt_runtime.processEvents()
        table = window.analysis_result_table
        frozen = table._frozen_table
        assert table.verticalScrollBar().maximum() > 0
        # Scroll from either side, including the bottom, and compare displayed
        # row positions rather than scrollbar units or implementation settings.
        for view in (table, frozen):
            for value in (view.verticalScrollBar().maximum() // 2,
                          view.verticalScrollBar().maximum(), 0):
                view.verticalScrollBar().setValue(value)
                qt_runtime.processEvents()
                assert table.rowAt(10) == frozen.rowAt(10)
                for row in range(table.rowCount()):
                    assert table.rowViewportPosition(row) == frozen.rowViewportPosition(row)
    finally:
        window.close()
        qt_runtime.processEvents()
