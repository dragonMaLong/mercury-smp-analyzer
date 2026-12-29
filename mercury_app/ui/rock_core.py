from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from mercury_app.core.rock_core import (
    ENVELOPE_HEADER, PD_HEADER, POROSITY_HEADER, PSI_TO_MPA, PRESSURE_LABEL, RELATIVE_LABEL, SATURATION_LABEL,
    analyze_core, CORE_HEADERS, SUGGESTED_PD_HEADER,
)
from mercury_app.core.rock_statistics import METHODS, analyze_statistics, intrusion_statistics_slice, statistic_keys
from .plots import (
    make_plot, plot_core_curves, plot_pressure_volume_multi, plot_rock_statistics,
    set_sample_curve_selected_plots,
)
from .pore_table import PoreTableController
from mercury_app.i18n import tr

# Source-language keys, translated where they are shown.
SAMPLE_HEADER = "样品"
CORE_CHART_TITLE = "毛细压力曲线"
STATISTIC_GROUPS = (("radius", "半径矩法"), ("phi", "Φ 矩法"), ("permeability", "渗透率贡献"),
                    ("probability", "正态概率法"))


class RockValueDelegate(QtWidgets.QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        # The embedded controls draw these values. Keep the item text for copying.
        if self.parent().cellWidget(index.row(), index.column()) is not None:
            option.text = ""


class RockCorePage(QtWidgets.QWidget):
    def __init__(self, window, numeric_item_class, endpoint_controls):
        super().__init__()
        self.window = window
        self.indices = []
        self.stats = {}
        self.cores = {}
        self.pressure_region = None
        self._drawn = []   # (sample index, id(result)) of the samples the page was last drawn for
        self.ranges = {}   # method -> (low, high) MPa, shared by all samples; absent = whole intrusion branch
        self._region_owner = None
        self._sort_column = None
        self._sort_ascending = True
        self.mean_line = None
        self._pd_edits = {}
        self.range_timer = QtCore.QTimer(self)
        self.range_timer.setSingleShot(True)
        self.range_timer.setInterval(25)
        self.range_timer.timeout.connect(self._render_range_change)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.method = "core"
        self.chart_buttons = {}
        self.chart_group = QtWidgets.QButtonGroup(self)
        chart_choices = QtWidgets.QHBoxLayout()
        chart_choices.setContentsMargins(8, 0, 4, 0)
        for method, title in (("core", CORE_CHART_TITLE), *METHODS.items()):
            button = QtWidgets.QRadioButton(tr(title))
            self.chart_group.addButton(button)
            self.chart_buttons[method] = button
            chart_choices.addWidget(button)
            button.clicked.connect(lambda _, key=method: self._select_chart(key))
        self.chart_buttons[self.method].setChecked(True)
        chart_choices.addStretch()
        self.stat_issue = QtWidgets.QLabel()
        self.stat_issue.setTextFormat(QtCore.Qt.PlainText)
        self.stat_issue.setWordWrap(True)
        self.plot = make_plot("", tr(PRESSURE_LABEL), tr(RELATIVE_LABEL), plain_left_axis=True, legend_position="right")
        self.stat_plot = make_plot("", "", "", legend_position="right")
        self.pressure_plot = make_plot(tr("压力 - 累计孔体积"), tr("累计孔体积 (mL/g)"), tr("压力 (psia)"))
        self.endpoints = endpoint_controls(window, self.pressure_plot)
        for plot, title in ((self.plot, None),
                            (self.pressure_plot, tr("压力 - 累计孔体积")), (self.stat_plot, None)):
            plot.setTitle(title, color="#26364a")
            for side in ("left", "bottom"):
                plot.getAxis(side).setTextPen("#334155")
                plot.getAxis(side).setPen("#64748b")
        self.plots = QtWidgets.QStackedWidget()
        for plot in (self.plot, self.stat_plot):
            self.plots.addWidget(plot)
        upper = QtWidgets.QWidget()
        top = QtWidgets.QVBoxLayout(upper)
        top.setContentsMargins(0, 0, 0, 0)
        top.addLayout(chart_choices)
        top.addWidget(self.stat_issue)
        top.addWidget(self.plots, 1)
        self.chart_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.chart_splitter.addWidget(upper)
        self.chart_splitter.addWidget(self.pressure_plot)
        self.chart_splitter.setChildrenCollapsible(False)
        self.chart_splitter.setSizes([435, 250])
        layout.addWidget(self.chart_splitter, 1)

        # Source-language keys; the table controller translates them when shown.
        headers = [SAMPLE_HEADER, PD_HEADER, POROSITY_HEADER, ENVELOPE_HEADER,
                   *(h for h in CORE_HEADERS if h != PD_HEADER)]
        self.section_starts = {"core": 0}
        parameter_groups = {}
        for method, title in STATISTIC_GROUPS:
            metric = len(headers) - 1
            self.section_starts[method] = metric
            parameter_groups[metric] = title
            headers.extend(statistic_keys(method))
        self.table = window._make_sample_result_table(headers, self._sort_table, tr("岩心结果"))
        self.table.setItemDelegate(RockValueDelegate(self.table))
        self.table_controller = PoreTableController(
            window, self.table, numeric_item_class, headers=headers, sample_values=self._table_values,
            sort_handler=self._sort_table, visible_only=True, orientation_setting="display/rock_samples_as_columns",
            configure_cell=self._configure_parameter_cell, parameter_groups=parameter_groups)
        self.refresh()

    def _select_chart(self, method):
        if self.method != method:
            self.method = method
            self.refresh()
            self.focus_result_section()

    def _table_values(self, _sample, result):
        core = self.cores.get(id(result))
        if core is None:
            return [(np.nan, "—")] * (len(self.table_controller.headers) - 1)
        inputs = result.core_inputs
        pd = core.values[CORE_HEADERS.index(PD_HEADER)]  # the value in use, entered or suggested
        raw = [pd, inputs.porosity_percent, tr("启用") if inputs.monotone_volume else tr("关闭"),
               *(value for label, value in zip(CORE_HEADERS, core.values) if label != PD_HEADER)]
        for method in METHODS:
            raw.extend(self.stats[id(result)][method].rows())
        values = []
        for value in raw:
            if isinstance(value, str):
                values.append((np.nan, value or "—"))
            elif value is None or not np.isfinite(value):
                values.append((np.nan, "—"))
            else:
                values.append((value, f"{value:.6g}"))
        return values

    def _sort_table(self, column):
        if column <= 0:
            return
        self._sort_ascending = not self._sort_ascending if self._sort_column == column else True
        self._sort_column = column

        def key(result):
            number, text = self._table_values(None, result)[column - 1]
            if np.isfinite(number):
                return 0, number
            # Intervals sort by their lower endpoint. Status rows sort by their text.
            if " – " in text:
                return 0, float(text.partition(" – ")[0])
            return 1, text

        self.table.clearSelection()
        self.window._sort_samples(key, self._sort_ascending)

    def focus_result_section(self):
        if not self.indices:
            return
        metric = self.section_starts[self.method]
        sample = self.window.active_index
        if sample not in self.indices:
            sample = self.indices[0]
        controller = self.table_controller
        row, col = (controller.parameter_rows[metric], sample + 1) if controller.samples_as_columns else (sample, metric + 1)
        item = self.table.item(row, col)
        if item is not None:
            self.table.scrollToItem(item, QtWidgets.QAbstractItemView.PositionAtTop)
            if controller.samples_as_columns and metric in controller.parameter_groups:
                self.table.scrollToItem(self.table.item(row - 1, 0), QtWidgets.QAbstractItemView.PositionAtTop)
            # Qt scrollToItem does not reserve space for the overlaid frozen column.
            bar = self.table.horizontalScrollBar()
            bar.setValue(bar.value() + self.table.columnViewportPosition(col) - self.table.columnWidth(0))

    def _configure_parameter_cell(self, row, column, label, result):
        if label not in (PD_HEADER, POROSITY_HEADER, ENVELOPE_HEADER):
            return
        cell = self.table.cellWidget(row, column)
        if cell is not None and cell.result is result and cell.parameter == label:
            return
        inputs = result.core_inputs
        cell = QtWidgets.QWidget()
        cell.result, cell.parameter = result, label
        layout = QtWidgets.QHBoxLayout(cell)
        layout.setContentsMargins(6, 1, 3, 1)
        layout.setSpacing(4)
        if label == POROSITY_HEADER:
            edit = QtWidgets.QLineEdit()
            edit.setFrame(False)
            edit.setMinimumWidth(24)
            edit.setPlaceholderText(tr("输入孔隙度"))
            edit.setAccessibleName(tr("{0} 孔隙度 %", result.sample_name))
            edit.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            edit.setToolTip(tr("输入岩样孔隙度（%）后，按孔隙体积换算汞饱和度；留空则使用相对进汞量。"))
            edit.setText("" if inputs.porosity_percent is None else str(inputs.porosity_percent))
            layout.addWidget(edit)
            edit.editingFinished.connect(lambda: self._commit_porosity(result, edit))
            self.table.setCellWidget(row, column, cell)
            return
        check = QtWidgets.QCheckBox()
        check.setAccessibleName(f"{result.sample_name} {tr(label)}")
        layout.addWidget(check)
        if label == PD_HEADER:
            edit = QtWidgets.QLineEdit()
            edit.setFrame(False)
            edit.setMinimumWidth(24)
            edit.setPlaceholderText(tr("输入 Pd"))
            edit.setAccessibleName(tr("{0} 排驱压力 MPa", result.sample_name))
            edit.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            edit.setToolTip(tr("排驱压力（MPa），用于计算对应喉道半径和均质系数。\n"
                            "留空时采用按 1% 增量判据得到的建议值，并在说明中标注；输入数值后以输入值为准。"))
            edit.setText(self._pd_text(inputs.displacement_mpa))
            layout.addWidget(edit)
            self._pd_edits[id(result)] = edit
            self._show_pd_suggestion(result)
            check.setToolTip(tr("启用该样品的 Pd；取消勾选则不计算对应喉道半径和均质系数。"))
            check.setChecked(inputs.use_displacement)
            check.toggled.connect(lambda on: self._set_parameters(result, displacement_enabled=on))
            edit.editingFinished.connect(lambda: self._commit_pd(result, edit))
        else:
            check.setChecked(inputs.monotone_volume)
            check.setToolTip(tr("统计时，累计进汞量回落的测点沿用此前最高值。"))
            check.toggled.connect(lambda on: self._set_parameters(result, monotone_volume=on))
            layout.addStretch()
        self.table.setCellWidget(row, column, cell)

    def _suggested_pd(self, result):
        core = self.cores.get(id(result))
        value = core.values[CORE_HEADERS.index(SUGGESTED_PD_HEADER)] if core is not None else np.nan
        return float(value) if np.isfinite(value) else None

    @staticmethod
    def _pd_text(value):
        # Rounded for display only. The stored Pd keeps its full precision.
        return "" if value is None else f"{value:.6g}"

    def _show_pd_suggestion(self, result):
        edit = self._pd_edits.get(id(result))
        if edit is None:
            return
        value = self._suggested_pd(result)
        try:
            edit.setPlaceholderText(tr("输入 Pd") if value is None else tr("建议 {0}", self._pd_text(value)))
        except RuntimeError:  # the table dropped this editor
            self._pd_edits.pop(id(result), None)

    def _commit_porosity(self, result, edit):
        try:
            value = float(edit.text()) if edit.text().strip() else None
            if value is not None and not 0 < value <= 100:
                raise ValueError
        except ValueError:
            value = result.core_inputs.porosity_percent
            self.window.statusBar().showMessage(tr("孔隙度须为 0 到 100 之间的百分数。"), 4000)
        edit.setText("" if value is None else str(value))
        self._set_parameters(result, porosity_percent=value)

    def _commit_pd(self, result, edit):
        current = result.core_inputs.displacement_mpa
        try:
            value = float(edit.text()) if edit.text().strip() else None
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError
            if current is not None and edit.text().strip() == self._pd_text(current):
                value = current  # the rounded display was left untouched
        except ValueError:
            value = current
            self.window.statusBar().showMessage(tr("Pd 须为大于零的有效数值。"), 4000)
        edit.setText(self._pd_text(value))
        self._set_parameters(result, displacement_mpa=value, displacement_enabled=result.core_inputs.use_displacement)

    def _set_parameters(self, result, **changes):
        inputs = replace(result.core_inputs, **changes)
        if inputs == result.core_inputs:
            return
        result.core_inputs = inputs
        if id(result) not in self.cores:
            return
        self.cores[id(result)] = analyze_core(result)
        self.stats[id(result)] = {method: analyze_statistics(result, method) for method in METHODS}
        self._show_pd_suggestion(result)
        if self.table_controller._refreshing:
            return
        if self.method == "core":
            if "porosity_percent" in changes:
                self._draw_core()
            self.table_controller.refresh()
        else:
            self._render_range_change()

    def _detach_region(self):
        if self.pressure_region is not None:
            self.endpoints.detach()
            self.pressure_region.sigRegionChanged.disconnect(self._range_changed)
            self.pressure_region.sigRegionChangeFinished.disconnect(self._finish_range_change)
            self.pressure_plot.removeItem(self.pressure_region)
            self.pressure_region = None
        self._region_owner = None

    @staticmethod
    def _branch_bounds(result):
        """Pressure span (psia) of the branch the statistics use, or None when it has no usable span."""
        branch = result.pressure[intrusion_statistics_slice(result)]
        if len(branch) < 2 or not np.all(np.isfinite(branch) & (branch > 0)) or branch[0] >= branch[-1]:
            return None
        return float(branch[0]), float(branch[-1])

    def apply_ranges(self):
        """Give every loaded sample the page's selection of each method, cut to its own measured span."""
        for result in self.window.results:
            span = self._branch_bounds(result)
            ranges = {}
            for method, (low, high) in self.ranges.items():
                if span is None:
                    continue
                first, last = span[0] * PSI_TO_MPA, span[1] * PSI_TO_MPA
                cut = (max(low, first), min(high, last))
                if cut[0] >= cut[1]:
                    ranges[method] = (low, high)   # no overlap: reported as outside the measured range
                elif cut != (first, last):
                    ranges[method] = cut
            if ranges != result.core_inputs.stat_ranges:
                result.core_inputs = replace(result.core_inputs, stat_ranges=ranges)

    def _sync_region(self):
        """One selection per method, shared by all samples and spanning the visible ones."""
        spans = [span for span in (self._branch_bounds(self.window.results[i]) for i in self.indices) if span]
        bounds = (min(s[0] for s in spans), max(s[1] for s in spans)) if spans and self.method != "core" else None
        owner = (self.method, bounds) if bounds else None
        if owner == self._region_owner:
            return
        self._detach_region()
        if owner is None:
            return
        bounds = np.array(bounds)
        limits = self.ranges.get(self.method)
        values = bounds if limits is None else np.clip(np.asarray(limits) / PSI_TO_MPA, *bounds)
        region = self.window._make_selection_region(np.log10(values), bounds=np.log10(bounds))
        region.setZValue(9000)
        self.pressure_plot.addItem(region, ignoreBounds=True)
        self.pressure_region = region
        self._region_owner = owner
        self.endpoints.attach(region, bounds)
        region.sigRegionChanged.connect(self._range_changed)
        region.sigRegionChangeFinished.connect(self._finish_range_change)

    def _range_changed(self):
        # Commit immediately so exports and sample switches always see the plotted interval.
        if (self._region_owner is None or self._region_owner[0] != self.method or self.pressure_region is None
                or self._drawn != self._shown()):
            return
        low, high = self.endpoints.bounds
        left, right = np.clip(self.endpoints.values(), low, high)
        # The plotted coordinates are log10(psia). Snap round-off at the measured endpoints.
        if np.isclose(left, low, rtol=1e-12, atol=0):
            left = low
        if np.isclose(right, high, rtol=1e-12, atol=0):
            right = high
        chosen = None if left == low and right == high else (left * PSI_TO_MPA, right * PSI_TO_MPA)
        if chosen == self.ranges.get(self.method):
            return
        if chosen is None:
            self.ranges.pop(self.method, None)
        else:
            self.ranges[self.method] = chosen
        self.apply_ranges()
        w = self.window
        for i in self.indices:
            self.stats[id(w.results[i])][self.method] = analyze_statistics(w.results[i], self.method)
        if not self.range_timer.isActive():
            self.range_timer.start()

    def _finish_range_change(self):
        if self.range_timer.isActive():
            self.range_timer.stop()
            self._render_range_change()

    def _render_range_change(self):
        self._draw_statistics()
        self.table_controller.refresh()
        self._mark_mean()
        self._show_stat_issue()
        set_sample_curve_selected_plots(self.window.active_index, self.stat_plot)

    def _shown(self):
        w = self.window
        return [(i, id(w.results[i])) for i, shown in enumerate(w.visible_results[:len(w.results)]) if shown]

    def highlight_active(self):
        if self._drawn != self._shown():   # samples were removed, reordered or hidden since the last drawing
            self.refresh()
            return
        self._sync_region()
        self._mark_mean()
        self._show_stat_issue()

    def _show_stat_issue(self):
        # A missing overlay should be attributable even when a different sample is selected.
        issues = []
        for index in sorted(self.indices, key=lambda i: i != self.window.active_index):
            if index >= len(self.window.results):
                continue
            result = self.window.results[index]
            stats = self.stats.get(id(result), {}).get(self.method)
            if stats is None or (stats.x.size and np.all(np.isfinite(stats.values))):
                continue
            label = self.window._sample_row_label(result)
            issues.append(f"{label} · {stats.note}")
        self.stat_issue.setText(issues[0] if issues else "")
        self.stat_issue.setToolTip("\n".join(issues))
        self.stat_issue.setVisible(self.method != "core" and bool(issues))

    def _mark_mean(self):
        if self.mean_line is not None and self.mean_line in self.stat_plot.getPlotItem().items:
            self.stat_plot.removeItem(self.mean_line)
        self.mean_line = None
        if self.method in ("core", "probability", "permeability"):
            return
        stat = self.stats.get(id(self.window.result), {}).get(self.method)
        if stat is not None and stat.x.size:
            mean = stat.values[0]
            x = np.log10(mean) if self.method == "radius" else mean
            self.mean_line = pg.InfiniteLine(x, angle=90, movable=False,
                                             pen=pg.mkPen("#616f83", style=QtCore.Qt.DashLine),
                                             label=tr("均值 {0:.4g}", mean),
                                             labelOpts={"position": .78, "color": "#475569"})
            self.stat_plot.addItem(self.mean_line, ignoreBounds=True)

    def _draw_statistics(self):
        w = self.window
        series = [(i, w._sample_row_label(w.results[i]), w.sample_colors[i], self.stats[id(w.results[i])][self.method])
                  for i in self.indices]
        plot_rock_statistics(self.stat_plot, series, self.method)

    def _draw_core(self):
        w = self.window
        samples = [(i, w._sample_row_label(w.results[i]), w.sample_colors[i], self.cores[id(w.results[i])])
                   for i in self.indices]
        # One axis for all curves: saturation only when every plotted sample has a porosity.
        drawn = [core for *_, core in samples if core.intrusion_x.size]
        saturation = bool(drawn) and all(core.has_saturation for core in drawn)
        plot_core_curves(self.plot, samples, tr(SATURATION_LABEL if saturation else RELATIVE_LABEL), saturation)
        set_sample_curve_selected_plots(w.active_index, self.plot)

    def refresh(self):
        w = self.window
        self.range_timer.stop()
        self._detach_region()
        self.indices = [i for i, shown in enumerate(w.visible_results[:len(w.results)]) if shown]
        self._drawn = [(i, id(w.results[i])) for i in self.indices]
        self.apply_ranges()
        self.cores = {id(w.results[i]): analyze_core(w.results[i]) for i in self.indices}
        self.stats = {id(w.results[i]): {m: analyze_statistics(w.results[i], m) for m in METHODS}
                      for i in self.indices}
        if self.method != "core":
            self.plots.setCurrentWidget(self.stat_plot)
            self._draw_statistics()
        else:
            self.plots.setCurrentWidget(self.plot)
            self._draw_core()
        plot_pressure_volume_multi(self.pressure_plot, w.results, w.visible_results, w.sample_colors)
        self.table_controller.refresh()
        loaded = {id(result) for result in w.results}
        self._pd_edits = {key: edit for key, edit in self._pd_edits.items() if key in loaded}
        for i in self.indices:
            self._show_pd_suggestion(w.results[i])
        self.highlight_active()
        set_sample_curve_selected_plots(w.active_index, self.plots.currentWidget(), self.pressure_plot)
