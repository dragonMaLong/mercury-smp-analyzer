from __future__ import annotations

import numpy as np
from pyqtgraph.Qt import QtCore, QtWidgets

from mercury_app.core.cavity_throat import PERCENT_LABEL, RATIO_LABEL, calculate_cavity_throat
from .plots import make_plot, plot_cavity_throat, plot_pressure_volume_multi, set_sample_curve_selected_plots
from mercury_app.i18n import tr


class CavityThroatPage(QtWidgets.QWidget):
    """腔喉比 against the filled share of the pore volume, above the pressure–volume curves.

    The blue selection on the lower plot is the calculation pressure range of all samples.
    """

    def __init__(self, window, endpoint_controls):
        super().__init__()
        self.window = window
        self.range = None           # (low, high) psia for all samples; None = each sample's whole run
        self.tables = {}            # sample index -> CavityThroatResult of the visible samples
        self.pressure_region = None
        self._region_bounds = None
        self._drawn = []            # (sample index, id(result)) of the samples the tables belong to
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.issue = QtWidgets.QLabel()
        self.issue.setTextFormat(QtCore.Qt.PlainText)
        self.issue.setWordWrap(True)
        self.issue.setContentsMargins(8, 4, 8, 0)
        self.plot = make_plot(tr("腔喉比"), tr(RATIO_LABEL), tr(PERCENT_LABEL))  # curves end at the right edge
        self.pressure_plot = make_plot(tr("压力 - 累计孔体积"), tr("累计孔体积 (mL/g)"), tr("压力 (psia)"))
        self.endpoints = endpoint_controls(window, self.pressure_plot)
        upper = QtWidgets.QWidget()
        top = QtWidgets.QVBoxLayout(upper)
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.issue)
        top.addWidget(self.plot, 1)
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.splitter.addWidget(upper)
        self.splitter.addWidget(self.pressure_plot)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([456, 304])
        layout.addWidget(self.splitter, 1)

    def range_for(self, _result=None):
        return self.range

    def refresh(self):
        w = self.window
        shown = [i for i, visible in enumerate(w.visible_results[:len(w.results)]) if visible]
        self._drawn = [(i, id(w.results[i])) for i in shown]
        self.tables = {i: calculate_cavity_throat(w.results[i], self.range) for i in shown}
        self._detach_region()
        plot_pressure_volume_multi(self.pressure_plot, w.results, w.visible_results, w.sample_colors)
        self._draw()
        self.highlight_active()

    def _draw(self):
        w = self.window
        plot_cavity_throat(self.plot, [(i, w._sample_row_label(w.results[i]), w.sample_colors[i % len(w.sample_colors)],
                                        table) for i, table in self.tables.items()])
        set_sample_curve_selected_plots(w.active_index, self.plot)
        self._show_issue()

    def _show_issue(self):
        # A sample without a curve should be attributable; the selected one comes first.
        w = self.window
        issues = [f"{w._sample_row_label(w.results[i])} · {table.note}"
                  for i, table in sorted(self.tables.items(), key=lambda t: t[0] != w.active_index) if table.note]
        self.issue.setText(issues[0] if issues else "")
        self.issue.setToolTip("\n".join(issues))
        self.issue.setVisible(bool(issues))

    def _shown(self):
        w = self.window
        return [(i, id(w.results[i])) for i, visible in enumerate(w.visible_results[:len(w.results)]) if visible]

    def highlight_active(self):
        if self._drawn != self._shown():   # samples were removed, reordered or hidden since the last drawing
            self.refresh()
            return
        self._sync_region()
        self._show_issue()
        set_sample_curve_selected_plots(self.window.active_index, self.plot, self.pressure_plot)

    def _detach_region(self):
        if self.pressure_region is not None:
            self.endpoints.detach()
            self.pressure_region.sigRegionChanged.disconnect(self._range_changed)
            self.pressure_plot.removeItem(self.pressure_region)
            self.pressure_region = None
        self._region_bounds = None

    def _sync_region(self):
        """One selection for all samples, spanning the intrusion pressures of the visible ones."""
        w = self.window
        spans = []
        for i in self.tables:
            r = w.results[i]
            branch = r.pressure[(r.is_extrusion < 0.5) & np.isfinite(r.pressure) & (r.pressure > 0)]
            if len(branch) >= 2 and branch.min() < branch.max():
                spans.append((float(branch.min()), float(branch.max())))
        bounds = (min(s[0] for s in spans), max(s[1] for s in spans)) if spans else None
        if bounds == self._region_bounds:
            return
        self._detach_region()
        if bounds is None:
            return
        values = np.clip(np.asarray(self.range or bounds, dtype=float), *bounds)
        region = w._make_selection_region(np.log10(values), bounds=np.log10(bounds))
        region.setZValue(9000)
        self.pressure_plot.addItem(region, ignoreBounds=True)
        self.pressure_region = region
        self._region_bounds = bounds
        self.endpoints.attach(region, np.array(bounds))
        region.sigRegionChanged.connect(self._range_changed)

    def _range_changed(self):
        if self.pressure_region is None or self._drawn != self._shown():
            return
        low, high = self.endpoints.bounds
        left, right = np.clip(self.endpoints.values(), low, high)
        # The plotted coordinates are log10(psia). Snap round-off at the measured endpoints.
        if np.isclose(left, low, rtol=1e-12, atol=0):
            left = low
        if np.isclose(right, high, rtol=1e-12, atol=0):
            right = high
        chosen = None if left == low and right == high else (float(left), float(right))
        if chosen == self.range:
            return
        self.range = chosen
        w = self.window
        self.tables = {i: calculate_cavity_throat(w.results[i], chosen) for i in self.tables}
        self._draw()
