"""Cavity to throat size ratio against tables read from AutoPore V 9600 2.03."""
import sys
from pathlib import Path

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mercury_app.core import load_smp  # noqa: E402
from mercury_app.core.cavity_throat import calculate_cavity_throat  # noqa: E402

DATA = PROJECT_ROOT.parent
VENDOR = {
    "2-1.SMP": [(84.4290, 20.814), (85.8627, 20.738), (87.1931, 19.905), (88.4922, 18.074), (89.7193, 14.648),
                (90.7496, 11.122), (92.0274, 8.076), (93.4001, 6.121), (95.0224, 6.089), (95.9839, 6.021),
                (96.7858, 6.042), (97.6138, 6.168), (98.2435, 6.335), (99.2243, 6.951), (99.6932, 8.065)],
    "6-50PtA9114-1221.SMP": [(97.7018, 291.648), (98.4833, 125.385), (99.1604, 60.582), (99.7890, 6.341)],
    "4-SS-16.SMP": [(97.2381, 6.759), (99.1079, 1.525)],
    "2-TF700-1-1129.SMP": [],
}


@pytest.mark.parametrize("name", VENDOR)
def test_rows_match_the_autopore_table(name):
    path = DATA / name
    if not path.exists():
        pytest.skip("AutoPore sample is unavailable")
    table = calculate_cavity_throat(load_smp(path))
    expected = np.array(VENDOR[name]).reshape(-1, 2)
    assert len(table.ratio) == len(expected)
    assert bool(table.note) == (len(expected) == 0)
    np.testing.assert_allclose(table.percent_filled, expected[:, 0], atol=2e-4)
    np.testing.assert_allclose(table.ratio, expected[:, 1], rtol=1e-3, atol=1e-3)


def test_receding_angle_and_volume_fallback_follow_the_vendor():
    path = DATA / "2-1.SMP"
    if not path.exists():
        pytest.skip("AutoPore sample is unavailable")
    result = load_smp(path)
    base = calculate_cavity_throat(result)
    # Vendor table of a copy with the receding angle set to 140°: every ratio × cos140/cos130.
    result.metadata["rec_contact_angle_deg"] = 140.0
    np.testing.assert_allclose(calculate_cavity_throat(result).ratio[[0, 7, 14]], [24.806, 7.295, 9.611], rtol=1e-3)
    result.metadata["rec_contact_angle_deg"] = 130.0
    # Vendor table of a copy whose 7th listed point fell back: listed at the previous volume, 13.910.
    start = int(np.flatnonzero(np.isclose(result.pressure, base.pressure[6]))[0])
    result.cum_volume[start] = result.cum_volume[start - 1] - 0.0117
    dipped = calculate_cavity_throat(result)
    assert len(dipped.ratio) == 15
    assert dipped.percent_filled[6] == dipped.percent_filled[5]
    np.testing.assert_allclose(dipped.ratio[6], 13.910, rtol=2e-3)
    np.testing.assert_allclose(np.delete(dipped.ratio, 6), np.delete(base.ratio, 6), rtol=1e-12)


RANGED = {   # vendor tables of copies of 2-1.SMP with the calculation pressure range stored in the file
    (50.0, 61000.0): [(64.2970, 14.520), (67.8750, 11.157), (72.3126, 8.076), (77.0797, 6.121), (82.7139, 6.089),
                      (86.0528, 6.021), (88.8377, 6.042), (91.7133, 6.168), (93.9000, 6.335), (97.3060, 6.951),
                      (98.9346, 8.065)],
    (0.1, 3000.0): [(86.9882, 20.814), (88.4654, 20.738), (89.8361, 19.905), (91.1746, 18.074), (92.4388, 14.648),
                    (93.5004, 11.122), (94.8169, 8.076), (96.2312, 6.109), (97.9027, 6.039), (98.8933, 5.988),
                    (99.7196, 6.033), (100.0, 6.071)],
    (50.0, 3000.0): [(71.6138, 14.520), (75.5990, 11.157), (80.5415, 8.076), (85.8512, 6.109), (92.1265, 6.039),
                     (95.8454, 5.988), (98.9472, 6.033), (100.0, 6.071)],
    (0.1, 1000.0): [(94.0311, 20.814), (95.6279, 20.738), (97.1096, 19.905), (98.5564, 18.074), (99.9231, 14.648),
                    (100.0, 14.424)],
}


@pytest.mark.parametrize("limits", RANGED)
def test_pressure_range_matches_the_autopore_table(limits):
    path = DATA / "2-1.SMP"
    if not path.exists():
        pytest.skip("AutoPore sample is unavailable")
    result = load_smp(path)
    table = calculate_cavity_throat(result, limits)
    expected = np.array(RANGED[limits])
    assert len(table.ratio) == len(expected)
    np.testing.assert_allclose(table.percent_filled, expected[:, 0], atol=5e-4)
    np.testing.assert_allclose(table.ratio, expected[:, 1], rtol=1e-3, atol=1e-3)
    whole = calculate_cavity_throat(result)
    wide = calculate_cavity_throat(result, (0.0, 1e9))
    assert wide.pressure_range is None and wide.ratio.tolist() == whole.ratio.tolist()
    assert calculate_cavity_throat(result, (500.0, 510.0)).note


def test_filled_share_stays_within_bounds_and_a_disjoint_range_is_named():
    path = DATA / "2513-3#.SMP"
    if not path.exists() or not (DATA / "2-1.SMP").exists():
        pytest.skip("AutoPore sample is unavailable")
    table = calculate_cavity_throat(load_smp(path), (1.0, 470.0))   # the spline dips below 416 psia's volume here
    assert len(table.ratio) and table.percent_filled.max() == pytest.approx(100.0)
    assert table.percent_filled.min() >= 0 and np.all(np.diff(table.percent_filled) >= 0)
    outside = calculate_cavity_throat(load_smp(DATA / "2-1.SMP"), (34000.0, 34500.0))
    assert outside.pressure_range == (34000.0, 34500.0) and "没有交集" in outside.note


def test_the_chosen_range_and_the_right_reason_are_reported_when_nothing_is_calculated():
    path, descending = DATA / "2-1.SMP", DATA / "BASF400.SMP"
    if not path.exists() or not descending.exists():
        pytest.skip("AutoPore sample is unavailable")
    result = load_smp(path)
    result.is_extrusion[:] = 0.0                                   # a run without an extrusion branch
    table = calculate_cavity_throat(result, (500.0, 3000.0))
    assert "没有退汞数据" in table.note and table.pressure_range == (500.0, 3000.0)
    assert calculate_cavity_throat(result, (0.0, 1e9)).pressure_range is None
    # This run starts at 0.48335 psia and steps down to 0.48201: a range holding only that point overlaps it.
    table = calculate_cavity_throat(load_smp(descending), (0.4815, 0.483))
    assert table.note and "没有交集" not in table.note
    # Only the lower limit moved to 0.483 psia: every row keeps a finite share within 0–100 %.
    result = load_smp(descending)
    table = calculate_cavity_throat(result, (0.483, float(result.pressure.max())))
    assert np.all(np.isfinite(table.percent_filled)) and np.all(np.isfinite(table.ratio))
    assert not len(table.ratio) or (table.percent_filled.min() >= 0 and table.percent_filled.max() <= 100 + 1e-9)
    assert bool(table.note) == (len(table.ratio) == 0)


def test_page_sits_after_pore_structure_and_draws_each_visible_sample():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    path = DATA / "2-1.SMP"
    if not path.exists():
        pytest.skip("AutoPore sample is unavailable")
    from pyqtgraph.Qt import QtWidgets
    from mercury_app.ui.main_window import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow()
    try:
        window.load_files([str(path), str(DATA / "2-TF700-1-1129.SMP")])
        page = window.cavity_page
        index = window.analysis_tabs.indexOf(page)
        assert window.analysis_tabs.tabText(index - 1) == "孔结构" and window.analysis_tabs.tabText(index) == "腔喉比"
        window.analysis_tabs.setCurrentIndex(index)
        curves = [item for item in page.plot.listDataItems() if item.xData is not None and len(item.xData)]
        assert len(curves) == 1 and len(curves[0].xData) == 15       # the second sample has no row to list
        assert page.plot.getAxis("bottom").labelText == "孔隙填充百分比 (%)"
        assert not page.issue.isHidden() and "2-TF700" in page.issue.text() + page.issue.toolTip()
        assert page.pressure_plot.listDataItems()
        # The blue selection is the calculation pressure range of every sample (vendor table for 0.1–3000 psia).
        page.refresh()
        assert page.pressure_region is not None
        low = page.endpoints.bounds[0]
        page.pressure_region.setRegion(np.log10([low, 3000.0]))
        table = page.tables[0]
        assert table.pressure_range == pytest.approx((low, 3000.0)) and len(table.ratio) == 12
        np.testing.assert_allclose(table.ratio[-1], 6.071, rtol=1e-3)
        assert len(next(i for i in page.plot.listDataItems() if i.xData is not None and len(i.xData)).xData) == 12
        from mercury_app.core.pdf_export import build_report_from_window
        report = build_report_from_window(window, [window.results[0]], include_figures=False)
        assert report.cavity[0][1].ratio.tolist() == table.ratio.tolist()
        page.pressure_region.setRegion(np.log10(page.endpoints.bounds))
        assert page.range_for(window.results[0]) is None and len(page.tables[0].ratio) == 15
        # The other sample follows the same selection, whichever sample is selected.
        page.pressure_region.setRegion(np.log10([200.0, 3000.0]))
        assert page.tables[0].pressure_range == pytest.approx((200.0, 3000.0))
        assert page.tables[1].pressure_range == pytest.approx((200.0, 3000.0))
        region = page.pressure_region
        window.on_active_tab_changed(1)
        assert page.pressure_region is region and page.endpoints.values() == pytest.approx([200.0, 3000.0])
        window.on_active_tab_changed(0)
        page.pressure_region.setRegion(np.log10(page.endpoints.bounds))
        # Deleting a sample redraws both pages; emptying the list drops the selection of the old batch.
        page.pressure_region.setRegion(np.log10([200.0, 3000.0]))
        window.delete_samples([1])
        assert list(page.tables) == [0] and page.range == pytest.approx((200.0, 3000.0))
        window.load_files([str(DATA / "2-TF700-1-1129.SMP")])
        window.analysis_tabs.setCurrentWidget(window.rock_core_page)
        window.rock_core_page.chart_buttons["radius"].click()
        low, high = window.rock_core_page.endpoints.bounds
        window.rock_core_page.pressure_region.setRegion(np.log10([low * 2, high / 2]))
        window.delete_samples([1])
        assert window.rock_core_page.indices == [0] and "radius" in window.rock_core_page.ranges
        window.delete_samples([0])
        assert page.range is None and window.rock_core_page.ranges == {}
        window.load_files([str(path), str(DATA / "2-TF700-1-1129.SMP")])
        window.analysis_tabs.setCurrentWidget(page)
        assert len(page.tables[0].ratio) == 15 and window.results[0].core_inputs.stat_ranges == {}
        # Replacing the whole batch in the import window also returns to the default selection.
        page.pressure_region.setRegion(np.log10([50.0, 3000.0]))
        window.sync_files([str(DATA / "4-SS-16.SMP")])
        assert page.range is None
        window.analysis_tabs.setCurrentWidget(page)
        page.refresh()
        assert len(page.tables[0].ratio) == 2
        # Keeping one of the old samples keeps the selection.
        page.pressure_region.setRegion(np.log10([50.0, 3000.0]))
        window.sync_files([str(DATA / "4-SS-16.SMP"), str(path)])
        assert page.range == pytest.approx((50.0, 3000.0))
        window.sync_files([str(path), str(DATA / "2-TF700-1-1129.SMP")])
        assert page.range == pytest.approx((50.0, 3000.0))
        page.pressure_region.setRegion(np.log10(page.endpoints.bounds))
        page.refresh()
        window.visible_results[0] = False
        window._redraw_plots()
        assert not [item for item in page.plot.listDataItems() if item.xData is not None and len(item.xData)]
    finally:
        window.close()
        app.processEvents()
