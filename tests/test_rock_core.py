from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mercury_app.core.rock_core import analyze_core, CoreInputs, PSI_TO_MPA, PD_HEADER, ENVELOPE_HEADER
from mercury_app.core.rock_statistics import analyze_statistics, probability_ticks, statistic_headers


def sample(pd=None, with_return=True):
    p = np.array([1, 10, 100, 10, 1], dtype=float)
    n = 5 if with_return else 3
    return SimpleNamespace(pressure=p[:n] / PSI_TO_MPA, diameter=2000 / p[:n],
                           cum_volume=np.array([0., .25, .75, .55, .30])[:n],
                           is_extrusion=np.array([0, 0, 0, 1, 1])[:n],
                           core_inputs=CoreInputs(displacement_mpa=pd))


def test_first_intrusion_is_the_reference_for_both_branches():
    rock = sample(pd=2)
    core = analyze_core(rock)
    np.testing.assert_allclose(core.intrusion_x, [0, 100/3, 100])
    np.testing.assert_allclose(core.withdrawal_x, [100, 100*.55/.75, 40])
    assert core.values[:7] == pytest.approx([10**1.25, 10**-1.25, 60, .75, .30, 2, .5])


def test_intrusion_without_withdrawal_or_manual_inputs():
    rock = sample(with_return=False)
    core = analyze_core(rock)
    assert core.intrusion_x[-1] == pytest.approx(100)
    assert core.values[0] == pytest.approx(10**1.25)
    assert not core.withdrawal_x.size and "无退汞段" in core.values[-1]
    assert np.isnan([core.values[i] for i in (2, 4)]).all()
    # No entered Pd: the suggested one is used and reported as such.
    assert core.values[5:7] == pytest.approx([1, 1]) and "Pd 为自动建议值" in core.values[-1]
    rock.core_inputs = CoreInputs(displacement_enabled=False)
    off = analyze_core(rock)
    assert np.isnan(off.values[5:7]).all() and "自动建议值" not in off.values[-1]
    rock.cum_volume[:] = 0
    empty = analyze_core(rock)
    assert not empty.intrusion_x.size and np.isnan(empty.values[0])


def test_saturation_needs_an_entered_porosity(monkeypatch):
    from mercury_app.core import rock_core

    rock = sample()
    names = rock_core.core_headers()
    plain = dict(zip(names, analyze_core(rock).values))
    assert np.isnan([plain[k] for k in names[9:14]]).all() and not analyze_core(rock).has_saturation
    # 20 % porosity at 2 g/mL holds 0.1 mL/g of pores: 1 mL/g of mercury would be 1000 %.
    monkeypatch.setattr(rock_core, "bulk_density", lambda result: 2.0)
    rock.cum_volume = rock.cum_volume / 10
    rock.core_inputs = CoreInputs(porosity_percent=20)
    core = analyze_core(rock)
    values = dict(zip(names, core.values))
    assert values["最大汞饱和度 Smax (%)"] == pytest.approx(75)
    assert values["最小非饱和孔隙体积 Smin (%)"] == pytest.approx(25)
    assert values["残余汞饱和度 SR (%)"] == pytest.approx(30)
    assert values["退汞效率 (%)"] == pytest.approx(60)
    # 50 % saturation lies halfway between 25 % at 10 MPa and 75 % at 100 MPa.
    assert values["饱和度中值压力 P50 (MPa)"] == pytest.approx(10**1.5)
    assert values["中值喉道半径 R50 (μm)"] == pytest.approx(10**-1.5)
    assert values["半进汞量压力 (MPa)"] == pytest.approx(10**1.25)
    np.testing.assert_allclose(core.curves(True)[0], [0, 25, 75])
    np.testing.assert_allclose(core.curves(False)[0], [0, 100/3, 100])
    prob = analyze_statistics(rock, "probability")
    assert "汞饱和度" in prob.note and np.isnan(prob.values[-1]) and np.isfinite(prob.values[7])
    rock.core_inputs = CoreInputs(porosity_percent=5)
    assert "超过 100%" in analyze_core(rock).values[-1]


def test_displacement_suggestion_and_homogeneity():
    p = np.array([.1, .2, .4, .8, 1.6])
    rock = SimpleNamespace(pressure=p / PSI_TO_MPA, diameter=2000 / p,
                           cum_volume=np.array([0., .002, .004, .5, 1.]), is_extrusion=np.zeros(5),
                           core_inputs=CoreInputs())
    names = __import__("mercury_app.core.rock_core", fromlist=["x"]).core_headers()
    values = dict(zip(names, analyze_core(rock).values))
    # Increments are 0.2 %, 0.2 %, 49.6 %: the jump starts at 0.4 MPa.
    assert values["排驱压力建议值 (MPa，增量≥1%)"] == pytest.approx(.4)
    assert values[PD_HEADER] == pytest.approx(.4) and "Pd 为自动建议值" in values["说明"]
    automatic = values["均质系数 α"]
    rock.core_inputs = CoreInputs(displacement_enabled=False)
    assert np.isnan(dict(zip(names, analyze_core(rock).values))["均质系数 α"])
    rock.core_inputs = CoreInputs(displacement_mpa=.4)
    values = dict(zip(names, analyze_core(rock).values))
    assert "自动建议值" not in values["说明"] and values["均质系数 α"] == pytest.approx(automatic)
    rmax = 1 / .4
    mean = ((2.5 + 1.25) / 2 * .496 + (1.25 + .625) / 2 * .5) / .996
    assert values["对应喉道半径 (μm)"] == pytest.approx(rmax)
    assert values["均质系数 α"] == pytest.approx(mean / rmax)


def test_permeability_contribution_weights_intervals_by_radius_squared():
    rock = sample()
    rock.diameter[:3] = [1e6, 5e5, 2.5e5]
    rock.cum_volume[:3] = [0, 1, 2]
    stats = analyze_statistics(rock, "permeability")
    np.testing.assert_allclose(stats.x, [375, 187.5])
    np.testing.assert_allclose(stats.y2, [50, 50])
    np.testing.assert_allclose(stats.y, [80, 20])
    assert stats.values == pytest.approx([375, 80, 375, 50])
    assert len(stats.rows()) == len(statistic_headers("permeability"))


def test_rock_parameters_preference_applies_on_import(tmp_path):
    from mercury_app.core.export_settings import AppSettings
    from mercury_app.ui.main_window import MainWindow, QtCore

    settings = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    assert not AppSettings.from_settings(settings).rock_parameters_enabled
    AppSettings("xlsx", tmp_path, True, True, 140.0, 480.0).save(settings)
    assert AppSettings.from_settings(settings) == AppSettings("xlsx", tmp_path, True, True, 140.0, 480.0)
    path = Path(__file__).resolve().parents[2] / "1-6.SMP"
    if not path.exists():
        pytest.skip("Local sample file unavailable")
    w = MainWindow()
    w.load_files([path])
    stored = w.result.metadata["adv_contact_angle_deg"], w.result.metadata["surface_tension_dynes_cm"]
    factor = analyze_core(w.result).values[0] * analyze_core(w.result).values[1]
    w.app_settings = AppSettings.from_settings(settings)
    w.load_files([path])
    assert (w.result.metadata["adv_contact_angle_deg"], w.result.metadata["surface_tension_dynes_cm"]) == (140, 480)
    assert w.result.metadata["adv_contact_angle_is_override"] == (not np.isclose(stored[0], 140))
    core = analyze_core(w.result)
    assert core.values[0] * core.values[1] == pytest.approx(.7354, abs=2e-4)
    assert factor != pytest.approx(.7354, abs=2e-4) or stored == (140, 480)


def test_weighted_moments_and_quantiles():
    rock = sample()
    rock.diameter[:3] = [1e6, 5e5, 2.5e5]  # Φ = 0, 1, 2
    rock.cum_volume[:3] = [0, 1, 2]
    radii = analyze_statistics(rock, "radius")
    np.testing.assert_allclose(radii.x, [375, 187.5])
    np.testing.assert_allclose(radii.values, [281.25, 93.75, 0, 1, 1/3])
    assert analyze_statistics(rock, "phi").values == pytest.approx([1, .5, 0, 1])
    prob = analyze_statistics(rock, "probability")
    assert prob.values[:4] == pytest.approx([1, 1.36/4 + 1.8/6.6, 0, 1.8/2.44])
    assert prob.values[4:] == pytest.approx([.1, .32, .5, 1, 1.5, 1.68, 1.9])
    rock.core_inputs = CoreInputs(stat_ranges={"probability": (10., 100.)})
    cut = analyze_statistics(rock, "probability")
    assert cut.values[4:] == pytest.approx([1.05, 1.16, 1.25, 1.5, 1.75, 1.84, 1.95])


def test_clipping_plateaus_and_negative_increments():
    rock = sample()
    rock.core_inputs = CoreInputs(stat_ranges={"radius": (10**.5, 10**1.5)})
    cut = analyze_statistics(rock, "radius")
    assert cut.y == pytest.approx([100/3, 200/3])
    assert cut.x == pytest.approx([(10**-.5 + .1)/2, (.1 + 10**-1.5)/2])
    assert analyze_statistics(rock, "phi").x.size == 2
    rock.core_inputs = CoreInputs(stat_ranges={"phi": (.1, 200)})
    assert "超出" in analyze_statistics(rock, "phi").note
    rock.cum_volume[:3] = [0., .25, .21]
    rock.core_inputs = CoreInputs(monotone_volume=False)
    assert "回落" in analyze_statistics(rock, "radius").note
    rock.core_inputs = CoreInputs(monotone_volume=True)
    adjusted = analyze_statistics(rock, "radius")
    assert adjusted.values[1] == 0 and np.isnan(adjusted.values[3])
    assert adjusted.y == pytest.approx([100])
    rock.cum_volume[:3] = [0, .25, .75]
    rock.pressure[1] = rock.pressure[0]
    rock.diameter[1] = rock.diameter[0]
    assert analyze_statistics(rock, "radius").y == pytest.approx([100/3, 200/3])
    rock.pressure[1] = np.nan
    assert not analyze_statistics(rock, "probability").x.size


def test_initial_pressure_descent_and_probability_tail():
    rock = sample()
    rock.pressure[:3] = np.array([10.1, 10., 100.]) / PSI_TO_MPA
    rock.diameter[:3] = 2000 / np.array([10.1, 10., 100.])
    raw_volume = rock.cum_volume.copy()
    stats = analyze_statistics(rock, "probability")
    assert "略过前 1 个点" in stats.note and np.isfinite(stats.values).all()
    assert len(stats.x) >= 2 and np.isfinite(stats.y).all()
    assert all(0 < float(label) < .1 for _, label in probability_ticks([[-4., -3.5]]))
    np.testing.assert_array_equal(rock.cum_volume, raw_volume)
    rock.pressure[:3] = [10, 50, 20]
    assert "次序异常" in analyze_statistics(rock, "probability").note


def test_rock_orientation_has_its_own_default_and_preference():
    from mercury_app.ui.main_window import MainWindow, QtCore

    settings = QtCore.QSettings()
    settings.setValue("display/samples_as_columns", False)
    window = MainWindow()
    rock = window.rock_core_page.table_controller
    assert rock.samples_as_columns and not window.analysis_table_controller.samples_as_columns
    assert rock.table.horizontalHeaderItem(0).text() == "参数"
    window.analysis_table_controller.toggle()
    rock.toggle()
    assert window.analysis_table_controller.samples_as_columns
    reopened = MainWindow()
    assert not reopened.rock_core_page.table_controller.samples_as_columns
    assert reopened.analysis_table_controller.samples_as_columns


def parameter_widgets(page, label, sample):
    from pyqtgraph.Qt import QtWidgets
    metric = page.table_controller.headers.index(label)
    row, col = (metric - 1, sample + 1) if page.table_controller.samples_as_columns else (sample, metric)
    cell = page.table.cellWidget(row, col)
    return cell.findChild(QtWidgets.QCheckBox), cell.findChild(QtWidgets.QLineEdit)


def test_0214_overlay_and_strict_mode():
    from mercury_app.ui.main_window import MainWindow
    root = Path(__file__).resolve().parents[2]
    files = [root / "0214.SMP", root / "1-6.SMP"]
    if not all(f.exists() for f in files):
        pytest.skip("Local 0214 reference file unavailable")
    w = MainWindow()
    w.load_files(files)
    p = w.rock_core_page
    w.analysis_tabs.setCurrentWidget(p)
    w.on_active_tab_changed(0)
    raw = w.result.cum_volume.copy()
    for method in ("radius", "phi", "probability"):
        p.chart_buttons[method].click()
        assert len(p.stat_plot._sample_legend_graphics_entries) == 2
        stats = p.stats[id(w.result)][method]
        assert "2 处孔容回落" in stats.note and np.all(np.isfinite(stats.values))
    assert p.stats[id(w.result)]["radius"].values[0] == pytest.approx(61.42831122)
    assert p.stats[id(w.result)]["probability"].values[0] == pytest.approx(6.10126562)
    check, _ = parameter_widgets(p, ENVELOPE_HEADER, 0)
    assert check.isChecked()
    check.click()
    assert len(p.stat_plot._sample_legend_graphics_entries) == 1
    assert "0214" in p.stat_issue.text() and "回落" in p.stat_issue.text()
    np.testing.assert_array_equal(w.result.cum_volume, raw)


def test_sample_edits_visibility_and_exports(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from pyqtgraph.Qt import QtCore, QtTest
    from mercury_app.ui.main_window import MainWindow, QtWidgets
    from mercury_app.core.pdf_export import build_report_from_window, write_pdf

    files = [Path(__file__).resolve().parents[2] / s for s in ("2-M5G2.SMP", "1-6.SMP")]
    if not all(f.exists() for f in files):
        pytest.skip("Local sample files unavailable")
    w = MainWindow()
    w.load_files(files)
    p = w.rock_core_page
    w.analysis_tabs.setCurrentWidget(p)
    assert w.analysis_tabs.tabText(w.analysis_tabs.indexOf(p) - 1) == "分形维数"
    assert w.detail_tabs.currentWidget() is p.table
    assert w.detail_tabs.tabText(w.detail_tabs.currentIndex() - 1) == "分形维数"
    assert set(p.chart_buttons) == {"core", "radius", "phi", "permeability", "probability"}
    assert p.chart_buttons["core"].isChecked() and p.plots.currentWidget() is p.plot
    assert p.pressure_plot.plotItem.titleLabel.text == "压力 - 累计孔体积"
    assert p.plot.getAxis("bottom").labelText == "相对进汞量 (%)"
    w.detail_tabs.setCurrentIndex(1)
    assert w.detail_tabs.currentWidget() is w.analysis_result_table
    w.detail_tabs.setCurrentWidget(p.table)
    assert p.indices == [0, 1] and len(p.plot._sample_legend_graphics_entries) == 2
    (x0, x1), (y0, y1) = p.plot.viewRange()
    assert x0 <= 0 and x1 >= 100 and y0 < 0 < y1
    controller = p.table_controller
    controller.set_samples_as_columns(True)
    for method, title in (("radius", "半径矩法"), ("phi", "Φ 矩法"), ("probability", "正态概率法")):
        start = p.section_starts[method]
        row = controller.parameter_rows[start]
        heading = p.table.item(row - 1, 0)
        assert heading.text() == title and heading.font().bold()
        assert heading.textAlignment() == QtCore.Qt.AlignCenter
        assert controller.sample_index_for_cell(row - 1, 1) == -1
        for i, name in enumerate(statistic_headers(method)):
            assert p.table.item(row + i, 0).text() == name
        assert float(p.table.item(row, 1).text()) == pytest.approx(p.stats[id(w.results[0])][method].values[0], rel=1e-5)
        assert controller.rows_with_group_headings([row + 1, row]) == [row - 1, row, row + 1]
    assert controller in w.result_table_controllers
    assert p.table.copy_name == "岩心结果" and p.table.frozen_header().transpose_button
    p.table.setCurrentCell(0, 2)
    assert w.active_index == 1
    assert p.pressure_region is None
    check, editor = parameter_widgets(p, PD_HEADER, 1)
    assert check.isChecked() and not editor.text()
    assert "Pd 为自动建议值" in p.cores[id(w.result)].values[-1]
    editor.setFocus()
    QtTest.QTest.keyClicks(editor, "0.1")
    QtTest.QTest.keyClick(editor, QtCore.Qt.Key_Return)
    assert w.result.core_inputs.displacement_mpa == pytest.approx(.1)
    assert w.result.core_inputs.use_displacement
    assert p.cores[id(w.result)].values[5] == pytest.approx(.1)
    assert "自动建议值" not in p.cores[id(w.result)].values[-1]
    check.click()
    assert np.isnan(p.cores[id(w.result)].values[5])
    check.click()
    assert p.cores[id(w.result)].values[5] == pytest.approx(.1)
    check.click()
    assert np.isnan(p.cores[id(w.result)].values[6]) and editor.text() == "0.1"
    check.click()
    assert w.results[0].core_inputs.use_displacement and w.results[0].core_inputs.displacement_mpa is None
    assert [e["sample_index"] for e in p.plot._sample_legend_graphics_entries] == [0, 1]
    p.chart_buttons["radius"].click()
    region = p.pressure_region
    assert region.movable and p.endpoints.region is region
    region.setRegion(np.log10(np.array([.1, 10]) / PSI_TO_MPA))
    assert w.result.core_inputs.stat_ranges["radius"] == pytest.approx((.1, 10))
    assert p.pressure_region is region
    p.endpoints.begin_edit(0)
    p.endpoints.editor.setText("20")
    p.endpoints.dirty = True
    p.endpoints.commit()
    expected = (20 * PSI_TO_MPA, 10)
    assert w.result.core_inputs.stat_ranges["radius"] == pytest.approx(expected)
    assert "radius" in w.results[0].core_inputs.stat_ranges   # one selection for all samples
    p.chart_buttons["probability"].click()
    assert p.endpoints.values() == pytest.approx(p.endpoints.bounds)
    assert len(p.stat_plot._sample_legend_graphics_entries) == 2
    p.chart_buttons["radius"].click()
    assert np.array(p.endpoints.values()) * PSI_TO_MPA == pytest.approx(expected)
    w.move_sample_row(1, 0)
    w._apply_sample_parameters(0, 139.0, 481.0)
    assert w.results[0].core_inputs.stat_ranges["radius"] == pytest.approx(expected)
    headers = p.table_controller.headers
    pd_column = headers.index("排驱压力 Pd (MPa)")
    assert p.table.item(pd_column - 1, 1).text() == "0.1"
    # The other sample has no entered Pd, so its suggested value is shown and flagged.
    assert float(p.table.item(pd_column - 1, 2).text()) > 0
    assert "Pd 为自动建议值" in p.cores[id(w.results[1])].values[-1]
    w.visible_results[1] = False
    w._refresh_visibility_dependent_ui()
    assert p.table.isColumnHidden(2) and not p.table.isColumnHidden(1)
    w.analysis_table_controller.toggle()
    assert controller.samples_as_columns
    controller.toggle()
    assert not controller.samples_as_columns and p.table.isRowHidden(1) and p.table._frozen_table.isRowHidden(1)
    assert p.table.horizontalHeaderItem(p.section_starts["radius"] + 1).text() == "半径矩法 · 平均半径 (μm)"
    assert p.table.item(0, pd_column).text() == "0.1"
    check, edit = parameter_widgets(p, PD_HEADER, 0)
    assert check.isChecked() and edit.text() == "0.1"
    check.click()
    assert not w.results[0].core_inputs.use_displacement
    report_off = build_report_from_window(w, [w.results[0]], include_figures=False, include_core=True)
    core_table = next(t for t in report_off.tables if t.title == "岩心分析")
    assert core_table.columns[0][1][core_table.row_labels.index("启用排驱压力 Pd")] == "关闭"
    check.click()
    controller.toggle()
    assert not p.table.isRowHidden(1) and p.table.isColumnHidden(2)
    dest = tmp_path / "core.xlsx"
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(dest), ""))
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *args: None)
    w.export_xls()
    wb = load_workbook(dest)
    assert "岩心分析" in wb.sheetnames and "分形维数" in wb.sheetnames
    labels = [c.value for row in wb["岩心分析"] for c in row]
    assert {"井号", "取样深度 (m)", "实测比孔容 (mL/g)", "最大汞饱和度 (%)"}.isdisjoint(labels)
    assert "退汞终点剩余汞量 (mL/g)" in labels
    assert {"矩法 · 半径 r", "矩法 · Φ", "正态概率法"} <= set(wb.sheetnames)
    mean = float(p.table.item(controller.parameter_rows[p.section_starts["radius"]], 1).text())
    assert any(c.value == pytest.approx(mean, rel=1e-5) for row in wb["矩法 · 半径 r"]
               for c in row if isinstance(c.value, float))
    probability_mean = p.stats[id(w.results[0])]["probability"].values[0]
    assert any(c.value == pytest.approx(probability_mean, rel=1e-5) for row in wb["正态概率法"]
               for c in row if isinstance(c.value, float))
    wb.close()
    report = build_report_from_window(w, [w.results[0]], include_core=True)
    capillary = next(figure for figure in report.figures if figure.title == "岩心毛管压力曲线")
    assert capillary.x_label == "相对进汞量 (%)" and max(capillary.series[0].x) == pytest.approx(100)
    assert report.figures[-1].y_ticks and report.figures[-1].series
    assert report.figures[-1].y_label == "累计进汞份额 (%)"
    assert write_pdf(report, tmp_path / "core.pdf") > 0
    p.pressure_region.setRegion(np.log10(p.endpoints.bounds))
    assert "radius" not in w.result.core_inputs.stat_ranges and p.ranges == {}
    assert all(r.core_inputs.stat_ranges == {} for r in w.results)
    w.delete_samples([0, 1])
    assert p.table.columnCount() == 1 and p.pressure_region is None


def test_porosity_entry_and_suggested_pd_in_the_table():
    from pyqtgraph.Qt import QtCore, QtTest
    from mercury_app.core.rock_core import POROSITY_HEADER, SATURATION_LABEL, core_headers
    from mercury_app.ui.main_window import MainWindow

    path = Path(__file__).resolve().parents[2] / "1-6.SMP"
    if not path.exists():
        pytest.skip("Local sample file unavailable")
    w = MainWindow()
    w.load_files([path])
    p = w.rock_core_page
    w.analysis_tabs.setCurrentWidget(p)
    names = core_headers()
    suggestion = p.cores[id(w.result)].values[names.index("排驱压力建议值 (MPa，增量≥1%)")]
    check, pd_edit = parameter_widgets(p, PD_HEADER, 0)
    assert np.isfinite(suggestion) and pd_edit.placeholderText() == f"建议 {suggestion:.6g}"
    assert check.isChecked() and pd_edit.text() == "" and w.result.core_inputs.displacement_mpa is None
    core = p.cores[id(w.result)]
    assert core.values[names.index(PD_HEADER)] == suggestion and "Pd 为自动建议值" in core.values[-1]
    column = p.table_controller.headers.index(PD_HEADER)
    assert p.table.item(column - 1, 1).text() == f"{suggestion:.6g}"
    alpha = p.cores[id(w.result)].values[names.index("均质系数 α")]
    assert 0 < alpha <= 1
    _, edit = parameter_widgets(p, POROSITY_HEADER, 0)
    edit.setFocus()
    QtTest.QTest.keyClicks(edit, "250")
    QtTest.QTest.keyClick(edit, QtCore.Qt.Key_Return)
    assert w.result.core_inputs.porosity_percent is None and edit.text() == ""
    QtTest.QTest.keyClicks(edit, "60")
    QtTest.QTest.keyClick(edit, QtCore.Qt.Key_Return)
    assert w.result.core_inputs.porosity_percent == 60
    core = p.cores[id(w.result)]
    smax = core.values[names.index("最大汞饱和度 Smax (%)")]
    assert core.has_saturation and smax > 0
    assert p.plot.getAxis("bottom").labelText == SATURATION_LABEL
    column = p.table_controller.headers.index("最大汞饱和度 Smax (%)")
    assert float(p.table.item(column - 1, 1).text()) == pytest.approx(smax, rel=1e-5)
    edit.clear()
    QtTest.QTest.keyClick(edit, QtCore.Qt.Key_Return)
    assert p.plot.getAxis("bottom").labelText == "相对进汞量 (%)"
