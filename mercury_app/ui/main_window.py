from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Iterable

import numpy as np

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PyQt5")

import pyqtgraph as pg
from pyqtgraph.Qt import QT_LIB, QtCore, QtGui, QtWidgets

from mercury_app.core import (
    blank_curve_from_smp,
    calculate_fractal_dimension,
    calculate_mayer_stowe,
    calculate_pore_structure,
    calculate_microactive,
    default_pore_structure_options,
    export_results_xlsx,
    load_smp,
    metrics_for_pressure_range,
    summary_metrics,
)
from mercury_app.update_checker import DEFAULT_UPDATE_REPOSITORY, UpdateInfo, check_for_update
from mercury_app.updater import UpdateDownloadError, download_update, launch_update_and_exit
from mercury_app.ui.plots import (
    DEFAULT_COLORS,
    FRACTAL_BACKBONE_COLOR,
    FRACTAL_PERCOLATION_COLOR,
    additional_sample_colors,
    DISTRIBUTION_X_MODES,
    DISTRIBUTION_Y_MODES,
    clip_log_curve_to_range,
    distribution_values,
    link_sample_curve_hover_plots,
    make_plot,
    plot_distribution_multi,
    plot_fractal_dimension_multi,
    plot_mayer_stowe_multi,
    plot_cumulative_percent_multi,
    plot_pressure_volume_multi,
    set_sample_curve_selected_plots,
    set_sample_curve_hover_plots,
    update_fractal_fit_items,
)
from mercury_app.version import __version__
from mercury_app.core.export_settings import AppSettings
from mercury_app.ui.export_settings import AppSettingsDialog, make_gear_icon
from mercury_app.ui.pore_table import PORE_HEADERS, PoreTableController
from mercury_app.ui.analysis_table import ANALYSIS_HEADERS, analysis_values
from mercury_app.ui.telemetry_ui import TelemetryUiMixin
from mercury_app.ui.import_picker import ImportFilePicker
from mercury_app.ui.native_import_picker import choose_import_files
from mercury_app.ui.cavity_throat import CavityThroatPage
from mercury_app.ui.rock_core import RockCorePage
from mercury_app import i18n
from mercury_app.i18n import tr


APP_NAME = "MIP综合分析-DragonScience"
APP_VERSION = __version__
APP_TITLE = f"{APP_NAME} v{APP_VERSION}"
LANGUAGE_SETTING_KEY = "ui/language"


def app_title() -> str:
    """The window title in the interface language."""
    return f"{tr(APP_NAME)} v{APP_VERSION}"
APP_USER_MODEL_ID = "MercurySmpAnalyzer.Zh"
APP_ICON_FILE = "mip-dragon-science-logo.ico"
UPDATE_REPOSITORY = DEFAULT_UPDATE_REPOSITORY
AUTO_UPDATE_CHECK_DELAY_MS = 3000
SUPPORTED_SMP_SUFFIXES = (".smp", ".prm")   # Micromeritics SMP, Quantachrome PRM
PRM_SMOOTHING_MODES = {"microactive": "MicroActive 平滑", "porowin": "PoroWin 11 点滑动平均"}
DEFAULT_PORE_STRUCTURE_PRESSURE_REGION = (400.0, 10000.0)
DEFAULT_FRACTAL_PRESSURE_REGION = (400.0, 10000.0)
FRACTAL_HEADERS = (
    "样品", "阈值压力 (psia)",
    "骨架形成区 D", "骨架形成区 RMS", "骨架形成区点数",
    "逾渗区 D", "逾渗区 RMS", "逾渗区点数",
)


Signal = getattr(QtCore, "Signal", None) or getattr(QtCore, "pyqtSignal")


def _natural_sort_key(text: str) -> tuple:
    """Match BET: numeric runs by value, text case-insensitively, stable ties."""
    parts = re.findall(r"\d+|\D+", str(text))
    key = tuple((0, int(part), "") if part.isdigit() else (1, 0, part.casefold()) for part in parts)
    return key + ((2, 0, str(text)),)


class NumericTableWidgetItem(QtWidgets.QTableWidgetItem):
    """Table item that keeps formatted text while sorting by its numeric value."""

    def __init__(self, text: str, value: float | None = None) -> None:
        super().__init__(text)
        self.numeric_value = float(value) if value is not None and np.isfinite(value) else float("nan")

    def __lt__(self, other) -> bool:
        if isinstance(other, NumericTableWidgetItem):
            left = self.numeric_value
            right = other.numeric_value
            if np.isfinite(left) and np.isfinite(right):
                return left < right
            if np.isfinite(left):
                return True
            if np.isfinite(right):
                return False
        return super().__lt__(other)


def _qt_enum_int(value) -> int:
    try:
        return int(value)
    except TypeError:
        return int(value.value)


def _make_update_available_icon(size: int = 28) -> QtGui.QIcon:
    pixmap = QtGui.QPixmap(size, size)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    scale = size / 28.0

    def s(value: float) -> float:
        return float(value) * scale

    cloud = QtGui.QPainterPath()
    cloud.moveTo(s(6.4), s(22.0))
    cloud.cubicTo(s(3.3), s(22.0), s(1.4), s(19.8), s(1.4), s(17.1))
    cloud.cubicTo(s(1.4), s(14.4), s(3.4), s(12.3), s(6.0), s(12.2))
    cloud.cubicTo(s(6.8), s(8.6), s(9.9), s(5.9), s(13.8), s(5.9))
    cloud.cubicTo(s(17.0), s(5.9), s(19.7), s(7.8), s(21.0), s(10.8))
    cloud.cubicTo(s(24.2), s(11.1), s(26.6), s(13.5), s(26.6), s(16.6))
    cloud.cubicTo(s(26.6), s(19.6), s(24.2), s(22.0), s(21.0), s(22.0))
    cloud.lineTo(s(6.4), s(22.0))
    cloud.closeSubpath()
    painter.setPen(QtCore.Qt.NoPen)
    painter.setBrush(QtGui.QColor("#2563eb"))
    painter.drawPath(cloud)

    arrow = QtGui.QPainterPath()
    arrow.setFillRule(QtCore.Qt.WindingFill)
    arrow.moveTo(s(14.0), s(8.6))
    arrow.cubicTo(s(12.9), s(8.6), s(12.0), s(9.5), s(12.0), s(10.6))
    arrow.lineTo(s(12.0), s(15.4))
    arrow.lineTo(s(8.4), s(15.4))
    arrow.lineTo(s(14.0), s(21.0))
    arrow.lineTo(s(19.6), s(15.4))
    arrow.lineTo(s(16.0), s(15.4))
    arrow.lineTo(s(16.0), s(10.6))
    arrow.cubicTo(s(16.0), s(9.5), s(15.1), s(8.6), s(14.0), s(8.6))
    arrow.closeSubpath()
    painter.setBrush(QtGui.QColor("#ffffff"))
    painter.drawPath(arrow)
    painter.end()
    return QtGui.QIcon(pixmap)


class UpdateCheckWorker(QtCore.QObject):
    finished = Signal(object, bool)
    failed = Signal(str, bool)

    def __init__(self, current_version: str, repository: str, manual: bool) -> None:
        super().__init__()
        self.current_version = current_version
        self.repository = repository
        self.manual = manual

    def run(self) -> None:
        try:
            info = check_for_update(self.current_version, repository=self.repository)
        except Exception as exc:
            self.failed.emit(str(exc), self.manual)
            return
        self.finished.emit(info, self.manual)


class UpdateDownloadWorker(QtCore.QObject):
    progress = Signal(int, int)
    finished = Signal(object, str)
    failed = Signal(str)

    def __init__(self, info: UpdateInfo) -> None:
        super().__init__()
        self.info = info

    def run(self) -> None:
        try:
            path = download_update(
                self.info,
                progress_callback=lambda downloaded, total: self.progress.emit(downloaded, total),
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.finished.emit(self.info, str(path))


class SelectAllCheckBox(QtWidgets.QCheckBox):
    def nextCheckState(self) -> None:
        if self.checkState() == QtCore.Qt.Checked:
            self.setCheckState(QtCore.Qt.Unchecked)
        else:
            self.setCheckState(QtCore.Qt.Checked)


class CenteredCheckBoxDelegate(QtWidgets.QStyledItemDelegate):
    INDICATOR_SIZE = 11

    @classmethod
    def _indicator_rect(cls, item_rect: QtCore.QRect) -> QtCore.QRect:
        rect = QtCore.QRect(0, 0, cls.INDICATOR_SIZE, cls.INDICATOR_SIZE)
        rect.moveCenter(item_rect.center())
        return rect

    def paint(self, painter, option, index) -> None:
        state = index.data(QtCore.Qt.CheckStateRole)
        if state is None:
            super().paint(painter, option, index)
            return

        base_option = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(base_option, index)
        base_option.features &= ~QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        base_option.text = ""
        style = option.widget.style() if option.widget is not None else QtWidgets.QApplication.style()
        style.drawControl(QtWidgets.QStyle.CE_ItemViewItem, base_option, painter, option.widget)

        checked = _check_state_value(state) == _check_state_value(QtCore.Qt.Checked)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        color = QtGui.QColor("#2563eb" if checked else "#6b7280")
        painter.setPen(QtGui.QPen(color, 1))
        painter.setBrush(QtGui.QBrush(QtGui.QColor("#2563eb" if checked else "#ffffff")))
        painter.drawEllipse(QtCore.QRectF(self._indicator_rect(option.rect)))
        painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:
        if not (index.flags() & QtCore.Qt.ItemIsEnabled and index.flags() & QtCore.Qt.ItemIsUserCheckable):
            return False
        if event.type() == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
            position = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if not self._indicator_rect(option.rect).contains(position):
                return False
        elif event.type() == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Space, QtCore.Qt.Key_Select):
            pass
        else:
            return False
        state = index.data(QtCore.Qt.CheckStateRole)
        new_state = QtCore.Qt.Unchecked if _check_state_value(state) == _check_state_value(QtCore.Qt.Checked) else QtCore.Qt.Checked
        return bool(model.setData(index, new_state, QtCore.Qt.CheckStateRole))


class SampleRowHoverFilter(QtCore.QObject):
    sampleHovered = Signal(int)

    def __init__(self, table) -> None:
        super().__init__(table)
        self.table = table
        self.row = -1
        views = [table]
        if hasattr(table, "_frozen_table"):
            views.append(table._frozen_table)
        self.views = {view.viewport(): view for view in views}
        for viewport, view in self.views.items():
            view.setMouseTracking(True)
            viewport.setMouseTracking(True)
            viewport.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj in self.views:
            row = self.row
            if event.type() == QtCore.QEvent.MouseMove:
                index = self.views[obj].indexAt(event.pos())
                row = (
                    index.column() - 1 if getattr(self.table, "_transposed", False) else index.row()
                ) if index.isValid() else -1
            elif event.type() in (QtCore.QEvent.Leave, QtCore.QEvent.Hide):
                row = -1
            if row != self.row:
                self.row = row
                self.sampleHovered.emit(row)
        return super().eventFilter(obj, event)


class FrozenColumnsHeaderView(QtWidgets.QHeaderView):
    """Paint the frozen boundary inside the header, without a body border."""

    def __init__(self, column_count: int, parent=None) -> None:
        super().__init__(QtCore.Qt.Horizontal, parent)
        self.frozen_column_count = column_count

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        column = self.frozen_column_count - 1
        if column >= self.count() or self.isSectionHidden(column):
            return
        x = min(
            self.sectionViewportPosition(column) + self.sectionSize(column) - 1,
            self.viewport().width() - 1,
        )
        if x >= 0:
            painter = QtGui.QPainter(self.viewport())
            painter.setPen(QtGui.QColor("#d1d5db"))
            painter.drawLine(x, 0, x, self.viewport().height() - 1)
            painter.end()


class SampleTableWidget(QtWidgets.QTableWidget):
    rowHovered = Signal(int)
    rowMoveRequested = Signal(int, int)
    smpFilesDropped = Signal(list)
    viewportResized = Signal()
    LONG_PRESS_MS = 220
    FROZEN_COLUMN_COUNT = 2

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self._syncing_frozen_columns = False
        self._hovered_row = -1
        self._drag_source_row = -1
        self._drag_start_pos = QtCore.QPoint()
        self._drag_timer = QtCore.QElapsedTimer()
        self._dragging_row = False
        self._drop_indicator = QtWidgets.QFrame(self.viewport())
        self._drop_indicator.setFixedHeight(2)
        self._drop_indicator.setStyleSheet("background: #2563eb;")
        self._drop_indicator.hide()
        # Both views share scrollbar values, so they must use the same units.
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self._init_frozen_columns()

    def frozen_header(self):
        return self._frozen_table.horizontalHeader()

    def setAlternatingRowColors(self, enable: bool) -> None:
        super().setAlternatingRowColors(enable)
        if hasattr(self, "_frozen_table"):
            self._frozen_table.setAlternatingRowColors(enable)

    def setShowGrid(self, show: bool) -> None:
        super().setShowGrid(show)
        if hasattr(self, "_frozen_table"):
            self._frozen_table.setShowGrid(show)

    def _init_frozen_columns(self) -> None:
        self._frozen_table = QtWidgets.QTableView(self)
        self._frozen_table.setHorizontalHeader(
            FrozenColumnsHeaderView(self.FROZEN_COLUMN_COUNT, self._frozen_table)
        )
        self._frozen_table.setModel(self.model())
        self._frozen_table.setSelectionModel(self.selectionModel())
        self._frozen_table.setAcceptDrops(True)
        self._frozen_table.viewport().setAcceptDrops(True)
        self._frozen_table.setFocusPolicy(QtCore.Qt.NoFocus)
        self._frozen_table.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._frozen_table.setShowGrid(self.showGrid())
        self._frozen_table.setAlternatingRowColors(False)
        self._frozen_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._frozen_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self._frozen_table.setEditTriggers(
            QtWidgets.QAbstractItemView.DoubleClicked
            | QtWidgets.QAbstractItemView.EditKeyPressed
            | QtWidgets.QAbstractItemView.AnyKeyPressed
        )
        self._frozen_table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self._frozen_table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._frozen_table.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._frozen_table.setMouseTracking(True)
        self._frozen_table.viewport().setMouseTracking(True)
        self._frozen_table.setStyleSheet(
            """
            QTableView {
                border: 0;
                background: #ffffff;
                alternate-background-color: #f7f7f7;
            }
            QTableView::item:selected {
                background: #e0ecff;
                color: #111827;
            }
            QTableView::item:focus {
                outline: none;
            }
            QTableView::indicator {
                width: 11px;
                height: 11px;
                border-radius: 6px;
                border: 1px solid #6b7280;
                background: white;
            }
            QTableView::indicator:checked {
                border: 1px solid #2563eb;
                background: #2563eb;
            }
            QHeaderView::section {
                background: #f9fafb;
                border: 0;
                border-right: 1px solid #d1d5db;
                border-bottom: 1px solid #d1d5db;
                color: #374151;
                font-weight: 600;
                padding: 4px 8px 4px 6px;
            }
            """
        )
        self._frozen_table.verticalHeader().hide()
        self._frozen_table.verticalHeader().setDefaultSectionSize(self.verticalHeader().defaultSectionSize())
        frozen_header = self._frozen_table.horizontalHeader()
        frozen_header.setSectionsMovable(False)
        frozen_header.setHighlightSections(False)
        frozen_header.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        frozen_header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        self.viewport().installEventFilter(self)
        self._frozen_table.viewport().installEventFilter(self)

        for column in range(self.model().columnCount()):
            self._frozen_table.setColumnHidden(column, column >= self.FROZEN_COLUMN_COUNT)

        self.horizontalHeader().sectionResized.connect(self._on_main_section_resized)
        frozen_header.sectionResized.connect(self._on_frozen_section_resized)
        self.verticalHeader().sectionResized.connect(self._on_main_row_resized)
        self.verticalScrollBar().valueChanged.connect(self._frozen_table.verticalScrollBar().setValue)
        self._frozen_table.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
        self._frozen_table.show()
        self.sync_frozen_row_heights()
        self._update_frozen_geometry()

    def setRowCount(self, rows: int) -> None:
        super().setRowCount(rows)
        self.sync_frozen_row_heights()

    def sync_frozen_row_heights(self) -> None:
        if not hasattr(self, "_frozen_table"):
            return
        self._frozen_table.verticalHeader().setDefaultSectionSize(self.verticalHeader().defaultSectionSize())
        for row in range(self.rowCount()):
            self._frozen_table.setRowHeight(row, self.rowHeight(row))

    def eventFilter(self, obj, event) -> bool:
        frozen_table = getattr(self, "_frozen_table", None)
        if obj is self.viewport():
            if event.type() == QtCore.QEvent.MouseMove:
                self._set_hovered_row(self.rowAt(event.pos().y()))
            elif event.type() in (QtCore.QEvent.Leave, QtCore.QEvent.Hide):
                self._set_hovered_row(-1)
            return super().eventFilter(obj, event)

        if frozen_table is not None and obj is frozen_table.viewport():
            if event.type() == QtCore.QEvent.MouseMove:
                self._set_hovered_row(self._frozen_table.rowAt(event.pos().y()))
            if event.type() in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove):
                if self._accept_file_drag_event(event):
                    return True
            if event.type() == QtCore.QEvent.Drop:
                if self._accept_file_drop_event(event):
                    return True
            if event.type() == QtCore.QEvent.ContextMenu:
                self.customContextMenuRequested.emit(QtCore.QPoint(0, event.pos().y()))
                return True
            if event.type() == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                self._begin_row_drag(self._frozen_to_main_viewport_pos(event.pos()))
                return False
            if event.type() == QtCore.QEvent.MouseMove:
                if self._update_row_drag(self._frozen_to_main_viewport_pos(event.pos()), event.buttons()):
                    return True
            if event.type() == QtCore.QEvent.MouseButtonRelease:
                if self._finish_row_drag(self._frozen_to_main_viewport_pos(event.pos()), event.button()):
                    return True
                if event.button() == QtCore.Qt.LeftButton:
                    self._reset_row_drag()
                return False
            if event.type() in (QtCore.QEvent.Leave, QtCore.QEvent.Hide):
                self._set_hovered_row(-1)
        return super().eventFilter(obj, event)

    def _frozen_to_main_viewport_pos(self, position: QtCore.QPoint) -> QtCore.QPoint:
        return self.viewport().mapFromGlobal(self._frozen_table.viewport().mapToGlobal(position))

    def scrollTo(self, index, hint=QtWidgets.QAbstractItemView.EnsureVisible) -> None:
        if not index.isValid():
            return
        horizontal_value = self.horizontalScrollBar().value()
        super().scrollTo(index, hint)
        if index.column() < self.FROZEN_COLUMN_COUNT or self.selectionBehavior() == QtWidgets.QAbstractItemView.SelectRows:
            self.horizontalScrollBar().setValue(horizontal_value)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_frozen_geometry()
        if event.size().width() != event.oldSize().width():
            self.viewportResized.emit()

    def setColumnWidth(self, column: int, width: int) -> None:
        super().setColumnWidth(column, width)
        if hasattr(self, "_frozen_table") and column < self.FROZEN_COLUMN_COUNT:
            self._frozen_table.setColumnWidth(column, width)
            self._update_frozen_geometry()

    def setRowHeight(self, row: int, height: int) -> None:
        super().setRowHeight(row, height)
        if hasattr(self, "_frozen_table"):
            self._frozen_table.setRowHeight(row, height)

    def _on_main_section_resized(self, logical_index: int, old_size: int, new_size: int) -> None:
        if logical_index >= self.FROZEN_COLUMN_COUNT or self._syncing_frozen_columns:
            self._update_frozen_geometry()
            return
        self._syncing_frozen_columns = True
        try:
            self._frozen_table.setColumnWidth(logical_index, new_size)
        finally:
            self._syncing_frozen_columns = False
        self._update_frozen_geometry()

    def _on_frozen_section_resized(self, logical_index: int, old_size: int, new_size: int) -> None:
        if logical_index >= self.FROZEN_COLUMN_COUNT or self._syncing_frozen_columns:
            return
        self._syncing_frozen_columns = True
        try:
            super().setColumnWidth(logical_index, new_size)
        finally:
            self._syncing_frozen_columns = False
        self._update_frozen_geometry()

    def _on_main_row_resized(self, logical_index: int, old_size: int, new_size: int) -> None:
        self._frozen_table.setRowHeight(logical_index, new_size)

    def _frozen_width(self) -> int:
        return sum(self.columnWidth(column) for column in range(self.FROZEN_COLUMN_COUNT))

    def _update_frozen_geometry(self) -> None:
        if not hasattr(self, "_frozen_table"):
            return
        main_header = self.horizontalHeader()
        frozen_header = self._frozen_table.horizontalHeader()
        header_height = max(main_header.sizeHint().height(), frozen_header.sizeHint().height())
        if main_header.height() != header_height:
            main_header.setFixedHeight(header_height)
        if frozen_header.height() != header_height:
            frozen_header.setFixedHeight(header_height)
        width = self._frozen_width()
        self._frozen_table.setGeometry(
            self.frameWidth(),
            self.frameWidth(),
            width,
            self.viewport().height() + header_height,
        )
        self._frozen_table.raise_()

    def mousePressEvent(self, event) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            self._begin_row_drag(event.pos())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        self._set_hovered_row(self.rowAt(event.pos().y()))
        if not self._update_row_drag(event.pos(), event.buttons()):
            super().mouseMoveEvent(event)
            return
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._finish_row_drag(event.pos(), event.button()):
            event.accept()
            return
        if event.button() == QtCore.Qt.LeftButton:
            self._reset_row_drag()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        self._set_hovered_row(-1)
        if not self._dragging_row:
            self._drop_indicator.hide()
        super().leaveEvent(event)

    def _set_hovered_row(self, row: int) -> None:
        try:
            row = int(row)
        except (TypeError, ValueError):
            row = -1
        row = row if 0 <= row < self.rowCount() else -1
        if row == self._hovered_row:
            return
        self._hovered_row = row
        self.rowHovered.emit(row)

    def _begin_row_drag(self, position: QtCore.QPoint) -> None:
        row = self.rowAt(position.y())
        if row >= 0:
            self._drag_source_row = row
            self._drag_start_pos = position
            self._drag_timer.start()
            self._dragging_row = False
            return
        self._reset_row_drag()

    def _update_row_drag(self, position: QtCore.QPoint, buttons) -> bool:
        if not (buttons & QtCore.Qt.LeftButton) or self._drag_source_row < 0:
            return False
        distance = (position - self._drag_start_pos).manhattanLength()
        if not self._dragging_row:
            if self._drag_timer.elapsed() < self.LONG_PRESS_MS or distance < QtWidgets.QApplication.startDragDistance():
                return True
            self._dragging_row = True
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            if hasattr(self, "_frozen_table"):
                self._frozen_table.setCursor(QtCore.Qt.ClosedHandCursor)

        insert_row = self._drop_insert_row(position)
        self._show_drop_indicator(insert_row)
        self._auto_scroll(position)
        return True

    def _finish_row_drag(self, position: QtCore.QPoint, button) -> bool:
        if button != QtCore.Qt.LeftButton or not self._dragging_row:
            return False
        source_row = self._drag_source_row
        insert_row = self._drop_insert_row(position)
        self._reset_row_drag()
        if source_row >= 0:
            self.rowMoveRequested.emit(source_row, insert_row)
        return True

    def _reset_row_drag(self) -> None:
        if self._dragging_row:
            self.unsetCursor()
            if hasattr(self, "_frozen_table"):
                self._frozen_table.unsetCursor()
        self._drag_source_row = -1
        self._dragging_row = False
        self._drop_indicator.hide()

    def _drop_insert_row(self, position: QtCore.QPoint) -> int:
        row_count = self.rowCount()
        if row_count == 0:
            return 0
        row = self.rowAt(position.y())
        if row < 0:
            return 0 if position.y() < 0 else row_count
        midpoint = self.rowViewportPosition(row) + self.rowHeight(row) / 2
        return row if position.y() < midpoint else row + 1

    def _show_drop_indicator(self, insert_row: int) -> None:
        row_count = self.rowCount()
        if row_count == 0:
            self._drop_indicator.hide()
            return
        if insert_row <= 0:
            y = self.rowViewportPosition(0)
        elif insert_row >= row_count:
            last_row = row_count - 1
            y = self.rowViewportPosition(last_row) + self.rowHeight(last_row)
        else:
            y = self.rowViewportPosition(insert_row)
        self._drop_indicator.setGeometry(0, max(0, int(y) - 1), self.viewport().width(), 2)
        self._drop_indicator.show()
        self._drop_indicator.raise_()

    def _auto_scroll(self, position: QtCore.QPoint) -> None:
        margin = 24
        step = 18
        scroll_bar = self.verticalScrollBar()
        if position.y() < margin:
            scroll_bar.setValue(scroll_bar.value() - step)
        elif position.y() > self.viewport().height() - margin:
            scroll_bar.setValue(scroll_bar.value() + step)

    def dragEnterEvent(self, event) -> None:
        if self._accept_file_drag_event(event):
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._accept_file_drag_event(event):
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if self._accept_file_drop_event(event):
            return
        super().dropEvent(event)

    def _accept_file_drag_event(self, event) -> bool:
        paths = self._smp_paths_from_mime_data(event.mimeData())
        if paths:
            event.acceptProposedAction()
            return True
        return False

    def _accept_file_drop_event(self, event) -> bool:
        paths = self._smp_paths_from_mime_data(event.mimeData())
        if not paths:
            return False
        event.acceptProposedAction()
        self.smpFilesDropped.emit(paths)
        return True

    @staticmethod
    def _smp_paths_from_mime_data(mime_data) -> list[str]:
        if not mime_data.hasUrls():
            return []
        paths = []
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_file() and path.suffix.lower() in SUPPORTED_SMP_SUFFIXES:
                paths.append(str(path))
        return paths


class FrozenFirstColumnTableWidget(SampleTableWidget):
    """Resizable value table with a frozen first column and no row dragging."""

    FROZEN_COLUMN_COUNT = 1

    def __init__(self, *args, **kwargs) -> None:
        self._selection_dragging = False
        self._selection_anchor = QtCore.QPersistentModelIndex()
        self._selection_baseline = QtCore.QItemSelection()
        super().__init__(*args, **kwargs)

    def _index_at_global_position(self, position):
        frozen = self._frozen_table
        local = frozen.viewport().mapFromGlobal(position)
        if frozen.viewport().rect().contains(local):
            return frozen.indexAt(local)
        return self.indexAt(self.viewport().mapFromGlobal(position))

    def _select_to_index(self, index) -> None:
        if not index.isValid() or not self._selection_anchor.isValid():
            return
        anchor = self._selection_anchor
        top = self.model().index(min(anchor.row(), index.row()), min(anchor.column(), index.column()))
        bottom = self.model().index(max(anchor.row(), index.row()), max(anchor.column(), index.column()))
        selection = QtCore.QItemSelection(self._selection_baseline)
        selection.merge(QtCore.QItemSelection(top, bottom), QtCore.QItemSelectionModel.Select)
        self.selectionModel().select(selection, QtCore.QItemSelectionModel.ClearAndSelect)
        self.selectionModel().setCurrentIndex(index, QtCore.QItemSelectionModel.NoUpdate)

    def eventFilter(self, obj, event) -> bool:
        frozen = getattr(self, "_frozen_table", None)
        if frozen is not None and obj in (self.viewport(), frozen.viewport()):
            kind = event.type()
            if kind == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                index = self._index_at_global_position(obj.mapToGlobal(event.pos()))
                if index.isValid():
                    self.setFocus(QtCore.Qt.MouseFocusReason)
                    if not (event.modifiers() & QtCore.Qt.ShiftModifier) or not self._selection_anchor.isValid():
                        self._selection_anchor = QtCore.QPersistentModelIndex(index)
                    self._selection_baseline = (
                        self.selectionModel().selection()
                        if event.modifiers() & QtCore.Qt.ControlModifier
                        else QtCore.QItemSelection()
                    )
                    self._selection_dragging = True
                    self._select_to_index(index)
                    return True
            elif kind == QtCore.QEvent.MouseMove and self._selection_dragging:
                position = obj.mapToGlobal(event.pos())
                self._select_to_index(self._index_at_global_position(position))
                self._auto_scroll(self.viewport().mapFromGlobal(position))
                return True
            elif kind == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
                if self._selection_dragging:
                    self._select_to_index(self._index_at_global_position(obj.mapToGlobal(event.pos())))
                    self._selection_dragging = False
                    return True
        return super().eventFilter(obj, event)

    def _begin_row_drag(self, position: QtCore.QPoint) -> None:
        self._reset_row_drag()

    def _update_row_drag(self, position: QtCore.QPoint, buttons) -> bool:
        return False

    def _finish_row_drag(self, position: QtCore.QPoint, button) -> bool:
        return False


def _check_state_value(state) -> int:
    value = getattr(state, "value", state)
    return int(value)


VISIBLE_COLUMN = 0
FILE_COLUMN = 1
TEST_TIME_COLUMN = 2
ANGLE_COLUMN = 3
TENSION_COLUMN = 4
HOVER_BASE_FONT_ROLE = QtCore.Qt.UserRole + 301
HOVER_BASE_FOREGROUND_ROLE = QtCore.Qt.UserRole + 302
PARAMETER_VALUE_ROLE = QtCore.Qt.UserRole + 303
REGION_LINE_COLOR = "#2563eb"
REGION_LINE_HOVER_COLOR = "#dc2626"
REGION_FILL_COLOR = (37, 99, 235, 34)
REGION_FILL_HOVER_COLOR = (37, 99, 235, 48)
DISTRIBUTION_REGION_LINE_COLOR = "#16a34a"
DISTRIBUTION_REGION_LINE_HOVER_COLOR = "#15803d"
DISTRIBUTION_REGION_FILL_COLOR = (22, 163, 74, 34)
DISTRIBUTION_REGION_FILL_HOVER_COLOR = (22, 163, 74, 48)
DISTRIBUTION_REGION_LABEL_HIDE_MS = 1800
DEFAULT_DISTRIBUTION_DIAMETER_REGION = (20.0, 90.0)
DEFAULT_PRESSURE_REGION = (2900.0, 9100.0)
DEFAULT_MAYER_STOWE_PRESSURE_REGION = (400.0, 10000.0)


class ParameterScrollArea(QtWidgets.QScrollArea):
    """Let the form set the sidebar width, including space for vertical scrolling."""

    def sizeHint(self) -> QtCore.QSize:
        hint = super().sizeHint()
        content = self.widget()
        if content is not None:
            width = content.sizeHint().width() + self.verticalScrollBar().sizeHint().width()
            hint.setWidth(width + 2 * self.frameWidth())
        return hint


class ParameterSpinBoxDelegate(QtWidgets.QStyledItemDelegate):
    """Reliable numeric editor for the contact-angle and surface-tension cells."""

    parameterCommitted = Signal(int, int, float)

    def createEditor(self, parent, option, index):
        editor = QtWidgets.QDoubleSpinBox(parent)
        editor.setDecimals(2)
        editor.setSingleStep(1.0)
        editor.setAccelerated(True)
        editor.setKeyboardTracking(False)
        editor.setAlignment(QtCore.Qt.AlignCenter)
        editor.setButtonSymbols(QtWidgets.QAbstractSpinBox.UpDownArrows)
        if index.column() == ANGLE_COLUMN:
            editor.setRange(90.000001, 179.999999)
        else:
            editor.setRange(100.000001, 599.999999)
        return editor

    def setEditorData(self, editor, index) -> None:
        value = index.data(PARAMETER_VALUE_ROLE)
        try:
            editor.setValue(float(value))
        except (TypeError, ValueError):
            editor.setValue(0.0)

    def setModelData(self, editor, model, index) -> None:
        editor.interpretText()
        value = float(editor.value())
        display = f"{value:.6g}"
        model.setData(index, display, QtCore.Qt.DisplayRole)
        model.setData(index, value, PARAMETER_VALUE_ROLE)
        row = index.row()
        column = index.column()
        QtCore.QTimer.singleShot(0, lambda: self.parameterCommitted.emit(row, column, value))


def _region_pen(color: str) -> QtGui.QPen:
    pen = pg.mkPen(color, width=3)
    pen.setStyle(QtCore.Qt.DashLine)
    return pen


class RegionEndpointLabel(pg.TextItem):
    def __init__(
        self,
        index: int,
        edit_callback,
        *,
        line_color: str = DISTRIBUTION_REGION_LINE_COLOR,
        text_color: str = "#064e3b",
    ) -> None:
        super().__init__(
            text="",
            color=text_color,
            anchor=(0.5, 1.0),
            fill=pg.mkBrush(255, 255, 255, 245),
            border=pg.mkPen(line_color),
        )
        self.index = int(index)
        self._edit_callback = edit_callback
        self.setZValue(20_000)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setAnchor((1.0 if self.index == 0 else 0.0, 1.0))

    def mouseClickEvent(self, event) -> None:
        if event.button() != QtCore.Qt.LeftButton:
            return
        if hasattr(event, "accept"):
            event.accept()
        self._edit_callback(self.index)


class RegionEndpointLineEdit(QtWidgets.QLineEdit):
    def __init__(
        self,
        parent=None,
        *,
        line_color: str = DISTRIBUTION_REGION_LINE_COLOR,
        text_color: str = "#064e3b",
    ) -> None:
        super().__init__(parent)
        self.cancel_requested = None
        self.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.setFrame(False)
        self.setFixedSize(48, 22)
        self.setStyleSheet(
            f"""
            QLineEdit {{
                border: 1px solid {line_color};
                border-radius: 0px;
                background: rgba(255, 255, 255, 245);
                color: {text_color};
                padding: 0px 2px;
                selection-background-color: #0078d7;
                selection-color: #ffffff;
            }}
            """
        )

    def keyPressEvent(self, event) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            if callable(self.cancel_requested):
                self.cancel_requested()
            event.accept()
            return
        super().keyPressEvent(event)


def _fractal_cell(value: float, digits: int) -> str:
    return f"{value:.{digits}f}" if np.isfinite(value) else "—"


class PressureRegionEndpointControls(QtCore.QObject):
    """Editable pressure labels with their own lifetime across plot redraws."""

    def __init__(self, window, plot) -> None:
        super().__init__(plot)
        self.window = window
        self.plot = plot
        self.region = None
        self.labels = []
        self.editing_index = None
        self.dirty = False
        self.is_log = True
        self.bounds = (0.0, 0.0)
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(DISTRIBUTION_REGION_LABEL_HIDE_MS)
        self.timer.timeout.connect(self.hide_labels)
        self.editor = RegionEndpointLineEdit(plot, line_color=REGION_LINE_COLOR, text_color="#1e3a8a")
        self.editor.hide()
        self.editor.cancel_requested = self.cancel
        self.editor.textEdited.connect(self._mark_dirty)
        self.editor.editingFinished.connect(self.commit)
        view = plot.getPlotItem().getViewBox()
        view.sigRangeChanged.connect(self.update_positions)
        view.sigResized.connect(self.update_positions)
        plot._click_projection_ignore_callback = self.ignore_coordinate_click

    def attach(self, region, pressure_values, *, is_log=True) -> None:
        self.detach()
        self.region = region
        self.is_log = is_log
        self.bounds = (float(np.nanmin(pressure_values)), float(np.nanmax(pressure_values)))
        for index in range(2):
            label = RegionEndpointLabel(index, self.begin_edit, line_color=REGION_LINE_COLOR, text_color="#1e3a8a")
            self.labels.append(label)
            self.plot.addItem(label, ignoreBounds=True)
        region.sigRegionChanged.connect(self._region_changed)
        region.sigRegionChangeFinished.connect(self.show_labels)
        self.show_labels()

    def detach(self) -> None:
        self.timer.stop()
        self._close_editor()
        if self.region is not None:
            self.region.sigRegionChanged.disconnect(self._region_changed)
            self.region.sigRegionChangeFinished.disconnect(self.show_labels)
        self.region = None
        for label in self.labels:
            self.plot.removeItem(label)
        self.labels = []

    def values(self) -> list[float]:
        values = sorted(float(value) for value in self.region.getRegion())
        return [10.0 ** value for value in values] if self.is_log else values

    def _mark_dirty(self, _text) -> None:
        self.dirty = True

    def _region_changed(self, *_args) -> None:
        if self.editing_index is not None and not self.dirty:
            self._close_editor()
        self.show_labels()

    def show_labels(self, *_args) -> None:
        if self.region is None:
            return
        self.update_positions()
        for index, label in enumerate(self.labels):
            label.setVisible(index != self.editing_index)
        if self.editing_index is None:
            self.timer.start()

    def hide_labels(self) -> None:
        if self.editing_index is None:
            for label in self.labels:
                label.hide()

    def update_positions(self, *_args) -> None:
        if self.region is None:
            return
        x_range, y_range = self.plot.getPlotItem().getViewBox().viewRange()
        for index, (label, x, pressure) in enumerate(zip(self.labels, sorted(self.region.getRegion()), self.values())):
            label.setText(self.window._format_axis_number(pressure))
            anchor, offset = self.window._region_label_anchor(self.plot, label, index, x, x_range)
            label.setAnchor((anchor, 1.0))
            label.setPos(self.window._view_x_with_pixel_offset_for(self.plot, x, offset), min(y_range))
            if self.editing_index == index:
                self.window._position_region_editor(self.plot, self.editor, label)

    def begin_edit(self, index: int) -> None:
        if self.region is None:
            return
        self.timer.stop()
        self.editing_index = index
        self.dirty = False
        self.editor.setText(self.window._format_axis_number(self.values()[index]))
        self.editor.setFont(self.labels[index].textItem.font())
        self.editor.show()
        self.editor.raise_()
        self.show_labels()
        self.editor.setFocus(QtCore.Qt.MouseFocusReason)
        self.editor.selectAll()

    def _close_editor(self) -> None:
        self.editing_index = None
        self.dirty = False
        self.editor.hide()
        self.editor.clearFocus()

    def cancel(self) -> None:
        self._close_editor()
        self.show_labels()

    def commit(self) -> None:
        if self.editing_index is None or self.region is None:
            return
        if not self.dirty or not self.editor.text().strip():
            self.cancel()
            return
        try:
            value = float(self.editor.text().strip().replace(",", ""))
            if not np.isfinite(value):
                raise ValueError
        except ValueError:
            self.window.statusBar().showMessage(tr("压力边界必须是有效数字。"), 4000)
            self.editor.selectAll()
            QtCore.QTimer.singleShot(0, lambda: self.editor.setFocus(QtCore.Qt.OtherFocusReason))
            return
        values = self.values()
        lower, upper = self.bounds
        epsilon = max(upper - lower, abs(values[1]), 1.0) * 1e-9
        if self.editing_index == 0:
            values[0] = max(lower, min(value, values[1] - epsilon))
        else:
            values[1] = min(upper, max(value, values[0] + epsilon))
        self._close_editor()
        self.region.setRegion(np.log10(values).tolist() if self.is_log else values)
        self.show_labels()

    def ignore_coordinate_click(self, scene_pos) -> bool:
        return self.editing_index is not None or any(
            label.isVisible() and label.sceneBoundingRect().adjusted(-4, -4, 4, 4).contains(scene_pos)
            for label in self.labels
        )


class ImportFileTable(QtWidgets.QTableWidget):
    """File list whose name column always shows the complete file name.

    The column is as wide as its longest name; a horizontal scroll bar appears
    when that exceeds the table, and short names still fill the free width.
    """

    NAME_COLUMN = 0

    def fit_name_column(self) -> None:
        header = self.horizontalHeader()
        content = max(self.sizeHintForColumn(self.NAME_COLUMN), header.sectionSizeHint(self.NAME_COLUMN)) + 12
        # The other columns resize to their contents lazily, so their current
        # section sizes may still describe the previous rows.
        others = sum(
            max(self.sizeHintForColumn(column), header.sectionSizeHint(column))
            for column in range(self.columnCount())
            if column != self.NAME_COLUMN and not self.isColumnHidden(column)
        )
        width = max(content, self.viewport().width() - others)
        if width != header.sectionSize(self.NAME_COLUMN):
            header.resizeSection(self.NAME_COLUMN, width)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_name_column()


class FileImportDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent=None,
        initial_dir: Path | str | None = None,
        existing_paths: Iterable[str] | None = None,
        available_sort: tuple[int, object] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlag(QtCore.Qt.WindowContextHelpButtonHint, False)
        self.setWindowTitle(tr("导入压汞文件（SMP / PRM）"))
        self.resize(1060, 640)
        self.setMinimumSize(860, 520)
        self.setAcceptDrops(True)
        self.current_directory = Path(initial_dir or Path.cwd())
        self._available_paths: list[Path] = []
        self._selected_paths: list[Path] = [Path(path) for path in (existing_paths or [])]
        self._available_sort_column = int(available_sort[0]) if available_sort is not None else 0
        self._available_sort_order = available_sort[1] if available_sort is not None else QtCore.Qt.AscendingOrder

        folder_label = QtWidgets.QLabel(tr("文件夹"))
        self.folder_edit = QtWidgets.QLineEdit(str(self.current_directory))
        self.folder_edit.returnPressed.connect(self._set_directory_from_edit)
        browse_button = QtWidgets.QToolButton()
        browse_button.setText(tr("选择文件夹"))
        browse_button.setToolTip(tr("浏览文件夹，可直接添加选中文件，也可只选择文件夹"))
        browse_button.clicked.connect(self._browse_directory)
        refresh_button = QtWidgets.QToolButton()
        refresh_button.setText(tr("刷新"))
        refresh_button.clicked.connect(self._scan_directory)

        folder_layout = QtWidgets.QHBoxLayout()
        folder_layout.addWidget(folder_label)
        folder_layout.addWidget(self.folder_edit, 1)
        folder_layout.addWidget(browse_button)
        folder_layout.addWidget(refresh_button)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText(tr("按文件名筛选"))
        self.search_edit.textChanged.connect(lambda _text: self._populate_tables())

        search_layout = QtWidgets.QHBoxLayout()
        search_layout.addWidget(QtWidgets.QLabel(tr("筛选")))
        search_layout.addWidget(self.search_edit, 1)

        self.available_table = self._make_file_table()
        self.selected_table = self._make_file_table()
        self.available_table.setSortingEnabled(True)
        self.available_table.horizontalHeader().sortIndicatorChanged.connect(self._on_available_sort_changed)
        self.available_table.itemDoubleClicked.connect(lambda _item: self._move_selected_to_right())
        self.selected_table.itemDoubleClicked.connect(lambda _item: self._move_selected_to_left())

        available_box = self._make_group(tr("可导入文件"), self.available_table)
        selected_box = self._make_group(tr("待导入文件"), self.selected_table)

        self.to_right_button = self._arrow_button(">", tr("添加选中文件"))
        self.to_left_button = self._arrow_button("<", tr("移回选中文件"))
        self.all_right_button = self._arrow_button(">>", tr("添加全部文件"))
        self.all_left_button = self._arrow_button("<<", tr("全部移回"))
        self.to_right_button.clicked.connect(self._move_selected_to_right)
        self.to_left_button.clicked.connect(self._move_selected_to_left)
        self.all_right_button.clicked.connect(self._move_all_to_right)
        self.all_left_button.clicked.connect(self._move_all_to_left)

        move_layout = QtWidgets.QVBoxLayout()
        move_layout.addStretch(1)
        for button in (self.to_right_button, self.to_left_button, self.all_right_button, self.all_left_button):
            move_layout.addWidget(button)
        move_layout.addStretch(1)

        self.move_up_button = self._arrow_button("↑", tr("上移选中文件"))
        self.move_down_button = self._arrow_button("↓", tr("下移选中文件"))
        self.move_up_button.clicked.connect(lambda: self._move_selected_rows(-1))
        self.move_down_button.clicked.connect(lambda: self._move_selected_rows(1))
        order_layout = QtWidgets.QHBoxLayout()
        order_layout.addStretch(1)
        order_layout.addWidget(self.move_up_button)
        order_layout.addWidget(self.move_down_button)

        selected_panel = QtWidgets.QWidget()
        selected_layout = QtWidgets.QVBoxLayout(selected_panel)
        selected_layout.setContentsMargins(0, 0, 0, 0)
        selected_layout.addWidget(selected_box, 1)
        selected_layout.addLayout(order_layout)

        picker_layout = QtWidgets.QHBoxLayout()
        picker_layout.addWidget(available_box, 1)
        picker_layout.addLayout(move_layout)
        picker_layout.addWidget(selected_panel, 1)

        self.count_label = QtWidgets.QLabel("")
        self.import_button = QtWidgets.QPushButton(tr("开始导入"))
        self.import_button.clicked.connect(self.accept)
        cancel_button = QtWidgets.QPushButton(tr("取消"))
        cancel_button.clicked.connect(self.reject)

        bottom_layout = QtWidgets.QHBoxLayout()
        bottom_layout.addWidget(self.count_label, 1)
        bottom_layout.addWidget(self.import_button)
        bottom_layout.addWidget(cancel_button)

        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(10)
        main_layout.addLayout(folder_layout)
        main_layout.addLayout(search_layout)
        main_layout.addLayout(picker_layout, 1)
        main_layout.addLayout(bottom_layout)

        for table in (self.available_table, self.selected_table):
            table.itemSelectionChanged.connect(self._update_buttons)
        self._scan_directory()

    def selected_paths(self) -> list[str]:
        return [str(path) for path in self._selected_paths]

    def available_sort(self) -> tuple[int, object]:
        return (self._available_sort_column, self._available_sort_order)

    @staticmethod
    def _make_group(title: str, table: QtWidgets.QTableWidget) -> QtWidgets.QGroupBox:
        group = QtWidgets.QGroupBox(title)
        layout = QtWidgets.QVBoxLayout(group)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(table)
        return group

    @staticmethod
    def _make_file_table() -> QtWidgets.QTableWidget:
        table = ImportFileTable(0, 4)
        table.setHorizontalHeaderLabels([tr("文件名"), tr("格式"), tr("修改时间"), tr("大小")])
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setSortingEnabled(False)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(26)
        table.horizontalHeader().setStretchLastSection(False)
        # Sized by ImportFileTable.fit_name_column so long names are never elided.
        table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Fixed)
        table.setTextElideMode(QtCore.Qt.ElideNone)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        return table

    @staticmethod
    def _arrow_button(text: str, tooltip: str) -> QtWidgets.QPushButton:
        button = QtWidgets.QPushButton(text)
        button.setFixedSize(44, 32)
        button.setToolTip(tooltip)
        return button

    def dragEnterEvent(self, event) -> None:
        if self._smp_paths_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._smp_paths_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = self._smp_paths_from_mime_data(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self._add_to_selected([Path(path) for path in paths])
            return
        super().dropEvent(event)

    def _browse_directory(self) -> None:
        if sys.platform == "win32":
            try:
                selection = choose_import_files(int(self.winId()), self.current_directory, SUPPORTED_SMP_SUFFIXES)
            except OSError as exc:
                QtWidgets.QMessageBox.warning(self, tr("无法打开文件选择窗口"), str(exc))
                return
            if selection is None:
                return
            selected_paths = selection.files
            directory = selection.directory if not selected_paths else None
        else:
            dialog = ImportFilePicker(self, self.current_directory, SUPPORTED_SMP_SUFFIXES)
            try:
                if dialog.exec_() != QtWidgets.QDialog.Accepted:
                    return
                directory = dialog.chosen_directory
                selected_paths = dialog.selectedFiles() if directory is None else []
            finally:
                dialog.deleteLater()

        paths: list[Path] = []
        rejected: list[Path] = []
        for filename in selected_paths:
            path = Path(filename)
            if path.is_file() and path.suffix.lower() in SUPPORTED_SMP_SUFFIXES:
                paths.append(path)
            else:
                rejected.append(path)
        if rejected:
            QtWidgets.QMessageBox.warning(
                self, tr("部分文件未添加"),
                tr("以下文件不存在或格式不受支持，未加入待导入列表：\n") + "\n".join(str(path) for path in rejected),
            )
        if directory is None and not paths:
            return
        directory = Path(directory) if directory is not None else paths[0].parent
        if not directory.is_dir():
            QtWidgets.QMessageBox.warning(self, tr("文件夹不存在"), str(directory))
            return
        if self.current_directory != directory:
            self.search_edit.clear()
        self.current_directory = directory
        self._add_to_selected(paths)
        self._scan_directory()
        if paths:
            self.selected_table.scrollToBottom()
            self.selected_table.setFocus()

    def _set_directory_from_edit(self) -> None:
        directory = Path(self.folder_edit.text().strip())
        if not directory.is_dir():
            QtWidgets.QMessageBox.warning(self, tr("文件夹不存在"), str(directory))
            self.folder_edit.setText(str(self.current_directory))
            return
        self.current_directory = directory
        self._scan_directory()

    def _scan_directory(self) -> None:
        directory = self.current_directory
        self.folder_edit.setText(str(directory))
        selected = {self._path_key(path) for path in self._selected_paths}
        try:
            files = [
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() in SUPPORTED_SMP_SUFFIXES and self._path_key(path) not in selected
            ]
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, tr("无法读取文件夹"), str(exc))
            files = []
        self._available_paths = sorted(files, key=lambda path: path.name.lower())
        self._populate_tables()

    def _populate_tables(self) -> None:
        query = self.search_edit.text().strip().lower()
        available = [path for path in self._available_paths if query in path.name.lower()]
        self._fill_table(self.available_table, available)
        self._fill_table(self.selected_table, self._selected_paths)
        self._update_buttons()

    def _fill_table(self, table: QtWidgets.QTableWidget, paths: list[Path]) -> None:
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for path in paths:
            row = table.rowCount()
            table.insertRow(row)
            values = [path.name, path.suffix.upper().lstrip("."), self._modified_text(path), self._size_text(path)]
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setData(QtCore.Qt.UserRole, str(path))
                if column in {1, 3}:
                    item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                table.setItem(row, column, item)
        table.setSortingEnabled(table is self.available_table)
        if table is self.available_table:
            table.sortItems(self._available_sort_column, self._available_sort_order)
        table.fit_name_column()

    def _on_available_sort_changed(self, column: int, order) -> None:
        self._available_sort_column = int(column)
        self._available_sort_order = order

    @staticmethod
    def _modified_text(path: Path) -> str:
        try:
            return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            return ""

    @staticmethod
    def _size_text(path: Path) -> str:
        try:
            size = path.stat().st_size
        except OSError:
            return ""
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size} B"

    @staticmethod
    def _path_key(path: Path) -> str:
        try:
            return str(path.resolve()).lower()
        except OSError:
            return str(path).lower()

    @staticmethod
    def _smp_paths_from_mime_data(mime_data) -> list[str]:
        return SampleTableWidget._smp_paths_from_mime_data(mime_data)

    def _selected_table_paths(self, table: QtWidgets.QTableWidget) -> list[Path]:
        rows = sorted({index.row() for index in table.selectionModel().selectedRows()})
        paths = []
        for row in rows:
            item = table.item(row, 0)
            if item is not None:
                paths.append(Path(str(item.data(QtCore.Qt.UserRole))))
        return paths

    def _move_selected_to_right(self) -> None:
        self._add_to_selected(self._selected_table_paths(self.available_table))

    def _move_all_to_right(self) -> None:
        self._add_to_selected(list(self._available_paths))

    def _add_to_selected(self, paths: list[Path]) -> None:
        if not paths:
            return
        selected_keys = {self._path_key(path) for path in self._selected_paths}
        for path in paths:
            if path.suffix.lower() not in SUPPORTED_SMP_SUFFIXES or not path.is_file():
                continue
            key = self._path_key(path)
            if key not in selected_keys:
                self._selected_paths.append(path)
                selected_keys.add(key)
        moved = {self._path_key(path) for path in paths}
        self._available_paths = [path for path in self._available_paths if self._path_key(path) not in moved]
        self._populate_tables()

    def _move_selected_to_left(self) -> None:
        self._remove_from_selected(self._selected_table_paths(self.selected_table))

    def _move_all_to_left(self) -> None:
        self._remove_from_selected(list(self._selected_paths))

    def _remove_from_selected(self, paths: list[Path]) -> None:
        if not paths:
            return
        removed = {self._path_key(path) for path in paths}
        self._selected_paths = [path for path in self._selected_paths if self._path_key(path) not in removed]
        existing = {self._path_key(path) for path in self._available_paths}
        for path in paths:
            if path.exists() and path.suffix.lower() in SUPPORTED_SMP_SUFFIXES and self._path_key(path) not in existing:
                self._available_paths.append(path)
                existing.add(self._path_key(path))
        self._available_paths.sort(key=lambda path: path.name.lower())
        self._populate_tables()

    def _move_selected_rows(self, direction: int) -> None:
        rows = sorted({index.row() for index in self.selected_table.selectionModel().selectedRows()})
        if not rows or (direction < 0 and rows[0] == 0) or (direction > 0 and rows[-1] >= len(self._selected_paths) - 1):
            return
        if direction > 0:
            rows = list(reversed(rows))
        for row in rows:
            target = row + direction
            self._selected_paths[row], self._selected_paths[target] = self._selected_paths[target], self._selected_paths[row]
        selected_after = [row + direction for row in rows]
        self._populate_tables()
        self.selected_table.clearSelection()
        for row in selected_after:
            self.selected_table.selectRow(row)

    def _update_buttons(self) -> None:
        has_available_selection = bool(self.available_table.selectionModel().selectedRows())
        has_selected_selection = bool(self.selected_table.selectionModel().selectedRows())
        self.to_right_button.setEnabled(has_available_selection)
        self.to_left_button.setEnabled(has_selected_selection)
        self.all_right_button.setEnabled(bool(self._available_paths))
        self.all_left_button.setEnabled(bool(self._selected_paths))
        self.move_up_button.setEnabled(has_selected_selection and min(self._selected_rows(self.selected_table), default=0) > 0)
        self.move_down_button.setEnabled(
            has_selected_selection
            and max(self._selected_rows(self.selected_table), default=-1) < len(self._selected_paths) - 1
        )
        self.import_button.setEnabled(bool(self._selected_paths))
        self.count_label.setText(tr("可导入 {0} 个，待导入 {1} 个", len(self._available_paths), len(self._selected_paths)))

    @staticmethod
    def _selected_rows(table: QtWidgets.QTableWidget) -> list[int]:
        return sorted({index.row() for index in table.selectionModel().selectedRows()})


class MainWindow(TelemetryUiMixin, QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.result = None
        self.results = []
        self.visible_results = []
        self.active_index = 0
        self._hovered_sample_row = -1
        self.metric_tables = []
        self.sample_items = []
        self.sample_colors = list(DEFAULT_COLORS)
        self._updating_sample_checks = False
        self.test_time_sort_ascending = False
        self.file_name_sort_ascending = False
        self.selected_pore_volume_sort_ascending = False
        self.region = None
        self.pressure_region_is_log = False
        self.pressure_region_labels = []
        self.pressure_region_editor = None
        self._editing_pressure_endpoint_index = None
        self._pressure_endpoint_editor_dirty = False
        self._pressure_endpoint_editor_finishing = False
        self._editing_pressure_endpoint = False
        self.pressure_region_label_timer = QtCore.QTimer(self)
        self.pressure_region_label_timer.setSingleShot(True)
        self.pressure_region_label_timer.setInterval(DISTRIBUTION_REGION_LABEL_HIDE_MS)
        self.pressure_region_label_timer.timeout.connect(self._hide_pressure_region_labels)
        self.mayer_pressure_region = None
        self.mayer_pressure_region_is_log = False
        self.mayer_pressure_region_labels = []
        self.mayer_pressure_region_editor = None
        self._editing_mayer_pressure_endpoint_index = None
        self._mayer_pressure_endpoint_editor_dirty = False
        self._mayer_pressure_endpoint_editor_finishing = False
        self._editing_mayer_pressure_endpoint = False
        self.mayer_pressure_region_label_timer = QtCore.QTimer(self)
        self.mayer_pressure_region_label_timer.setSingleShot(True)
        self.mayer_pressure_region_label_timer.setInterval(DISTRIBUTION_REGION_LABEL_HIDE_MS)
        self.mayer_pressure_region_label_timer.timeout.connect(self._hide_mayer_pressure_region_labels)
        self.distribution_curve_data = []
        # Branches drawn on the distribution plot, per sample: id(result) -> (intrusion, extrusion).
        self.distribution_branches = {}
        self.distribution_y_mode = "log"
        self.distribution_x_mode = "diameter"
        self._updating_distribution_controls = False
        self.mayer_stowe_results = []
        self.pore_structure_results = []
        self.pore_structure_options = {}
        self._updating_pore_structure_controls = False
        self.pore_structure_pressure_region = None
        self._pore_structure_update_timer = QtCore.QTimer(self)
        self._pore_structure_update_timer.setSingleShot(True)
        self._pore_structure_update_timer.setInterval(25)
        self._pore_structure_update_timer.timeout.connect(self._update_pore_structure_selection)
        self.fractal_results = []
        self.fractal_pressure_region = None
        # Fit limits as absolute pressures (psia); None follows the data.
        # Fit limits the user dragged, per sample: id(result) -> {"backbone"/
        # "percolation": (lower, upper)}.  A missing entry follows the data.
        self._fractal_user_ranges: dict[int, dict[str, tuple[float, float]]] = {}
        self._fractal_effective_ranges = (None, None)
        self._fractal_fit_regions = {}
        self._fractal_fit_items = {}
        self._fractal_scaling_refresh_pending = False
        # The page is only recalculated while it (or its table) is on screen.
        self._fractal_dirty = True
        self._fractal_pressure_plot_signature = None
        self._fractal_update_timer = QtCore.QTimer(self)
        self._fractal_update_timer.setSingleShot(True)
        self._fractal_update_timer.setInterval(25)
        self._fractal_update_timer.timeout.connect(self._update_fractal_selection)
        self.pore_structure_sort_column = -1
        self.pore_structure_sort_ascending = True
        self.fractal_sort_column = -1
        self.fractal_sort_ascending = True
        self.analysis_sort_column = -1
        self.analysis_sort_ascending = True
        # SegmentMetrics of the selected pressure range, keyed by id(result).
        self.segment_metrics = {}
        self.result_table_controllers = []
        self.distribution_region = None
        self.distribution_region_is_log = False
        self.distribution_region_labels = []
        self.distribution_region_editor = None
        self.distribution_region_editor_proxy = None
        self._editing_distribution_endpoint_index = None
        self._distribution_endpoint_editor_dirty = False
        self._distribution_endpoint_editor_finishing = False
        self.distribution_selected_curve = None
        self.distribution_selected_points = None
        self._editing_distribution_endpoint = False
        self.distribution_region_label_timer = QtCore.QTimer(self)
        self.distribution_region_label_timer.setSingleShot(True)
        self.distribution_region_label_timer.setInterval(DISTRIBUTION_REGION_LABEL_HIDE_MS)
        self.distribution_region_label_timer.timeout.connect(self._hide_distribution_region_labels)
        self._metrics_pending = False
        self._mayer_metrics_pending = False
        self._syncing_region_changes = False
        self._checking_for_updates = False
        self._update_thread = None
        self._update_worker = None
        self._update_download_thread = None
        self._update_download_worker = None
        self._update_progress_dialog = None
        self._available_update_info = None
        self.settings = QtCore.QSettings("DragonScience", "MercurySmpAnalyzerZh")
        # Before any widget is built, so every text is created in the saved language.
        i18n.set_language(self.settings.value(LANGUAGE_SETTING_KEY, i18n.current_language()))
        i18n.add_listener(self._on_language_changed)
        self.import_directory = self._read_directory_setting("import_directory")
        self.app_settings = AppSettings.from_settings(self.settings, self.import_directory)
        self._import_available_sort = (
            int(self.settings.value("import_available_sort_column", 0)),
            self._sort_order_from_setting(self.settings.value("import_available_sort_order", _qt_enum_int(QtCore.Qt.AscendingOrder))),
        )

        self.setAcceptDrops(True)
        self.setWindowTitle(app_title())
        self.resize(1200, 760)

        open_button = QtWidgets.QPushButton()
        open_button.clicked.connect(self.open_files)
        export_button = QtWidgets.QPushButton()
        export_button.clicked.connect(self.export_xls)
        self.settings_button = QtWidgets.QToolButton()
        self.settings_button.setIcon(make_gear_icon())
        self.settings_button.setIconSize(QtCore.QSize(20, 20))
        self.settings_button.setFixedSize(28, 32)
        self.settings_button.setAutoRaise(True)
        self.settings_button.setCursor(QtCore.Qt.PointingHandCursor)
        self.settings_button.setToolTip(tr("软件设置"))
        self.settings_button.clicked.connect(self.show_app_settings)
        self.update_available_button = QtWidgets.QToolButton()
        self.update_available_button.setIcon(_make_update_available_icon(28))
        self.update_available_button.setIconSize(QtCore.QSize(24, 24))
        self.update_available_button.setFixedSize(32, 32)
        self.update_available_button.setAutoRaise(True)
        self.update_available_button.setCursor(QtCore.Qt.PointingHandCursor)
        self.update_available_button.setToolTip(tr("发现新版本，点击更新"))
        self.update_available_button.clicked.connect(self._show_pending_update_dialog)
        self.update_available_button.hide()
        self.update_button = QtWidgets.QPushButton()
        self.update_button.setToolTip(tr("联网检查 Gitee/GitHub 更新源中是否有新版"))
        self.update_button.clicked.connect(self.check_for_updates)
        self._toolbar_buttons = (open_button, export_button, self.update_button)
        for button in self._toolbar_buttons:
            button.setFixedHeight(32)
            button.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        self._fit_toolbar_buttons()

        self.pressure_plot = make_plot(
            tr("压力 - 累计孔体积"),
            tr("累计孔体积 (mL/g)"),
            tr("压力 (psia)"),
        )
        self._connect_pressure_log_controls()
        setattr(self.pressure_plot, "_click_projection_ignore_callback", self._ignore_pressure_coordinate_click)
        self.pressure_plot.getPlotItem().getViewBox().sigRangeChanged.connect(
            self._on_pressure_view_range_changed
        )
        self.distribution_plot = make_plot(
            tr("孔径分布"),
            "dV/dlogD (mL/g)",
            tr("孔径 (nm)"),
            legend_position="right",
        )
        self._connect_distribution_log_controls()
        setattr(self.distribution_plot, "_click_projection_ignore_callback", self._ignore_distribution_coordinate_click)
        self.distribution_plot.getPlotItem().getViewBox().sigRangeChanged.connect(
            self._on_distribution_view_range_changed
        )
        self.mayer_stowe_cumulative_plot = make_plot(
            tr("Mayer–Stowe 累积体积粗于粒径"),
            tr("累积体积粗于该粒径 (%)"),
            tr("Mayer–Stowe 粒径 (nm)"),
            legend_position="right",
        )
        self.mayer_stowe_incremental_plot = make_plot(
            tr("Mayer–Stowe 增量体积分布"),
            "% Inc. Vol. (%)",
            tr("Mayer–Stowe 粒径 (nm)"),
            legend_position="right",
        )
        self.mayer_pressure_plot = make_plot(
            tr("压力 - 累计孔体积"),
            tr("累计孔体积 (mL/g)"),
            tr("压力 (psia)"),
        )
        self._connect_mayer_pressure_log_controls()
        setattr(
            self.mayer_pressure_plot,
            "_click_projection_ignore_callback",
            self._ignore_mayer_pressure_coordinate_click,
        )
        self.mayer_pressure_plot.getPlotItem().getViewBox().sigRangeChanged.connect(
            self._on_mayer_pressure_view_range_changed
        )
        self.pore_structure_percent_plot = make_plot(
            tr("累计体积百分比"),
            tr("累计体积 (%)"),
            tr("压力 (psia)"),
            legend_position="right",
        )
        self.pore_structure_pressure_plot = make_plot(
            tr("压力 - 累计孔体积"),
            tr("累计孔体积 (mL/g)"),
            tr("压力 (psia)"),
        )
        self.pore_pressure_endpoints = PressureRegionEndpointControls(self, self.pore_structure_pressure_plot)
        self.fractal_plot = make_plot(
            tr("分形维数"),
            tr("体积 (mL/g)"),
            tr("压力 (psia)"),
            legend_position="right",
            plain_left_axis=True,
        )
        self.fractal_pressure_plot = make_plot(
            tr("压力 - 累计孔体积"),
            tr("累计孔体积 (mL/g)"),
            tr("压力 (psia)"),
        )
        self.fractal_pressure_endpoints = PressureRegionEndpointControls(self, self.fractal_pressure_plot)
        self.rock_core_page = RockCorePage(self, NumericTableWidgetItem, PressureRegionEndpointControls)
        self.cavity_page = CavityThroatPage(self, PressureRegionEndpointControls)
        for plot in (
            self.distribution_plot,
            self.pressure_plot,
            self.mayer_stowe_cumulative_plot,
            self.mayer_stowe_incremental_plot,
            self.mayer_pressure_plot,
            self.pore_structure_percent_plot,
            self.pore_structure_pressure_plot,
            self.fractal_plot,
            self.fractal_pressure_plot,
            self.rock_core_page.plot,
            self.rock_core_page.pressure_plot,
            self.rock_core_page.stat_plot,
            self.cavity_page.plot,
            self.cavity_page.pressure_plot,
        ):
            setattr(plot, "_sample_curve_selected_callback", self._select_sample_from_curve)
            setattr(plot, "_sample_curve_hovered_callback", self._set_hovered_sample_row)
        link_sample_curve_hover_plots(
            self.distribution_plot,
            self.pressure_plot,
            self.mayer_stowe_cumulative_plot,
            self.mayer_stowe_incremental_plot,
            self.mayer_pressure_plot,
            self.pore_structure_percent_plot,
            self.pore_structure_pressure_plot,
            self.fractal_plot,
            self.fractal_pressure_plot,
            self.rock_core_page.plot,
            self.rock_core_page.pressure_plot,
            self.rock_core_page.stat_plot,
            self.cavity_page.plot,
            self.cavity_page.pressure_plot,
        )

        self.plot_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.plot_splitter.addWidget(self._build_distribution_upper())
        self.plot_splitter.addWidget(self.pressure_plot)
        self.plot_splitter.setChildrenCollapsible(False)
        self.plot_splitter.setHandleWidth(8)
        self.plot_splitter.setStretchFactor(0, 3)
        self.plot_splitter.setStretchFactor(1, 2)
        self.plot_splitter.setSizes([456, 304])
        self.plot_splitter.setStyleSheet(
            """
            QSplitter::handle:vertical {
                background: #e5e7eb;
                margin: 2px 0;
            }
            QSplitter::handle:vertical:hover {
                background: #93c5fd;
            }
            """
        )

        self.mayer_stowe_plot_tabs = QtWidgets.QTabWidget()
        self.mayer_stowe_plot_tabs.addTab(self.mayer_stowe_incremental_plot, tr("增量体积分布"))
        self.mayer_stowe_plot_tabs.addTab(self.mayer_stowe_cumulative_plot, tr("累计体积"))

        mayer_stowe_page = QtWidgets.QWidget()
        mayer_stowe_layout = QtWidgets.QVBoxLayout(mayer_stowe_page)
        mayer_stowe_layout.setContentsMargins(0, 0, 0, 0)
        mayer_stowe_layout.setSpacing(0)
        self.mayer_stowe_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.mayer_stowe_splitter.addWidget(self.mayer_stowe_plot_tabs)
        self.mayer_stowe_splitter.addWidget(self.mayer_pressure_plot)
        self.mayer_stowe_splitter.setChildrenCollapsible(False)
        self.mayer_stowe_splitter.setHandleWidth(8)
        self.mayer_stowe_splitter.setStretchFactor(0, 3)
        self.mayer_stowe_splitter.setStretchFactor(1, 2)
        self.mayer_stowe_splitter.setSizes([456, 304])
        self.mayer_stowe_splitter.setStyleSheet(self.plot_splitter.styleSheet())
        mayer_stowe_layout.addWidget(self.mayer_stowe_splitter, 1)

        pore_structure_page = self._build_pore_structure_page()

        self.analysis_tabs = QtWidgets.QTabWidget()
        self.analysis_tabs.addTab(self.plot_splitter, tr("孔径分布"))
        self.analysis_tabs.addTab(mayer_stowe_page, "Mayer Stowe")
        self.analysis_tabs.addTab(pore_structure_page, tr("孔结构"))
        self.analysis_tabs.addTab(self.cavity_page, tr("腔喉比"))
        self.analysis_tabs.addTab(self._build_fractal_dimension_page(), tr("分形维数"))
        self.analysis_tabs.addTab(self.rock_core_page, tr("岩心分析"))

        side_panel = QtWidgets.QWidget()
        side_layout = QtWidgets.QVBoxLayout(side_panel)
        side_layout.setContentsMargins(6, 6, 6, 6)
        side_layout.setSpacing(6)
        button_row = QtWidgets.QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(6)
        button_row.addWidget(open_button)
        button_row.addWidget(export_button)
        button_row.addWidget(self.settings_button)
        button_row.addStretch(1)
        button_row.addWidget(self.update_available_button)
        button_row.addWidget(self.update_button)
        side_layout.addLayout(button_row)

        self.select_all_check = SelectAllCheckBox()
        self.select_all_check.setTristate(True)
        self.select_all_check.setCheckState(QtCore.Qt.Checked)
        self.select_all_check.setFixedSize(14, 14)
        self.select_all_check.setCursor(QtCore.Qt.PointingHandCursor)
        self.select_all_check.setToolTip(tr("显示或隐藏全部样品"))
        self.select_all_check.stateChanged.connect(self.on_select_all_changed)
        self.select_all_check.setStyleSheet(
            """
            QCheckBox::indicator {
                width: 12px;
                height: 12px;
                border-radius: 7px;
                border: 1px solid #6b7280;
                background: white;
            }
            QCheckBox::indicator:checked {
                border: 1px solid #2563eb;
                background: #2563eb;
            }
            QCheckBox::indicator:indeterminate {
                border: 1px solid #2563eb;
                background: #93c5fd;
            }
            """
        )

        self.sample_list = SampleTableWidget(0, 5)
        self.sample_list.setHorizontalHeaderLabels(["", tr("文件名"), tr("测试时间"), tr("接触角"), tr("表面张力")])
        sample_header = self.sample_list.horizontalHeader()
        sample_header.setVisible(True)
        sample_header.setSectionsMovable(False)
        sample_header.setHighlightSections(False)
        sample_header.setStretchLastSection(True)
        sample_header.setMinimumSectionSize(24)
        self.sample_list.frozen_header().setMinimumSectionSize(24)
        sample_header.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        sample_header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        sample_header.sectionClicked.connect(self.on_sample_header_clicked)
        sample_header.sectionResized.connect(self._position_header_controls)
        self.sample_list.frozen_header().sectionResized.connect(self._position_header_controls)
        self.sample_list.horizontalHeaderItem(TEST_TIME_COLUMN).setToolTip(tr("点击按测试时间排序"))
        self.sample_list.horizontalHeaderItem(FILE_COLUMN).setToolTip(tr("点击按文件名排序（数字按大小），再次点击反向"))
        self.sample_list.horizontalHeaderItem(ANGLE_COLUMN).setTextAlignment(QtCore.Qt.AlignCenter)
        self.sample_list.horizontalHeaderItem(TENSION_COLUMN).setTextAlignment(QtCore.Qt.AlignCenter)
        self.sample_list.verticalHeader().setVisible(False)
        self.sample_list.verticalHeader().setDefaultSectionSize(28)
        self.sample_list.setShowGrid(False)
        self.sample_list.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.sample_list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.sample_list.setEditTriggers(
            QtWidgets.QAbstractItemView.DoubleClicked
            | QtWidgets.QAbstractItemView.EditKeyPressed
            | QtWidgets.QAbstractItemView.AnyKeyPressed
        )
        self.parameter_delegate = ParameterSpinBoxDelegate(self.sample_list)
        self.sample_list.setItemDelegateForColumn(ANGLE_COLUMN, self.parameter_delegate)
        self.sample_list.setItemDelegateForColumn(TENSION_COLUMN, self.parameter_delegate)
        self.parameter_delegate.parameterCommitted.connect(self.on_sample_parameter_committed)
        self.sample_visibility_delegate = CenteredCheckBoxDelegate(self.sample_list)
        self.sample_list.setItemDelegateForColumn(VISIBLE_COLUMN, self.sample_visibility_delegate)
        self.sample_list._frozen_table.setItemDelegateForColumn(VISIBLE_COLUMN, self.sample_visibility_delegate)
        self.sample_list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.sample_list.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.sample_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.sample_list.setMinimumHeight(60)
        self.sample_list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.sample_list.setColumnWidth(VISIBLE_COLUMN, 30)
        self.sample_list.setColumnWidth(FILE_COLUMN, 180)
        self.sample_list.setColumnWidth(TEST_TIME_COLUMN, 190)
        self.sample_list.currentCellChanged.connect(self.on_active_cell_changed)
        self.sample_list.itemChanged.connect(self.on_sample_item_changed)
        self.sample_list.itemClicked.connect(self.on_sample_item_clicked)
        self.sample_list.rowHovered.connect(self._on_sample_table_row_hovered)
        self.sample_list.rowMoveRequested.connect(self.move_sample_row)
        self.sample_list.smpFilesDropped.connect(self.add_dropped_files)
        self.sample_list.customContextMenuRequested.connect(self.show_sample_context_menu)
        self.sample_list.horizontalScrollBar().valueChanged.connect(self._position_header_controls)
        self.sample_list.viewportResized.connect(self._queue_sample_column_fit)
        self.sample_list.setStyleSheet(
            """
            QTableWidget {
                border: 1px solid #d1d5db;
                background: #ffffff;
            }
            QTableWidget::item:selected {
                background: #e0ecff;
                color: #111827;
            }
            QTableWidget::indicator {
                width: 11px;
                height: 11px;
                border-radius: 6px;
                border: 1px solid #6b7280;
                background: white;
            }
            QTableWidget::indicator:checked {
                border: 1px solid #2563eb;
                background: #2563eb;
            }
            QHeaderView::section {
                background: #f9fafb;
                border: 0;
                border-right: 1px solid #d1d5db;
                border-bottom: 1px solid #d1d5db;
                color: #374151;
                font-weight: 600;
                padding: 4px 8px 4px 6px;
            }
            """
        )
        self._size_sample_parameter_columns()
        self.select_all_check.setParent(self.sample_list.frozen_header())
        self.select_all_check.show()
        self.angle_info_title = tr("进汞接触角/°")
        self.angle_info_text = (
            tr("进汞接触角是汞进入孔道时使用的汞-样品接触角。<br><br>"
            "它表示汞对样品表面的非润湿程度。在 Washburn 方程中，它会直接影响压力到孔径的换算，因此修改它会使孔径和孔径分布整体偏移。<br><br>"
            "实际使用中，这个值通常来自代表性表面的接触角测试，或来自实验室针对相似材料验证过的方法参数。<br><br>"
            "当前值优先使用 SMP/MicroActive 方法中保存的值。如果文件里没有有效值，本软件会使用常见的 Micromeritics 推荐默认值：130°。")
        )
        self.surface_info_title = tr("表面张力/dynes/cm")
        self.surface_info_text = (
            tr("表面张力是 Washburn 方程中使用的汞表面张力。<br><br>"
            "它描述汞表面的能量状态，会和接触角、压力一起决定计算得到的孔径，因此修改它也会使孔径分布发生偏移。<br><br>"
            "实际使用中，这个值通常来自测试条件下的汞物性数据，或来自实验室/仪器方法中规定的 AutoPore 分析参数。<br><br>"
            "当前值优先使用 SMP/MicroActive 方法中保存的值。如果文件里没有有效值，本软件会使用常见的 Micromeritics 推荐默认值：485 dynes/cm。")
        )

        sample_panel = QtWidgets.QWidget()
        sample_panel_layout = QtWidgets.QVBoxLayout(sample_panel)
        sample_panel_layout.setContentsMargins(0, 0, 0, 0)
        sample_panel_layout.setSpacing(0)
        sample_panel_layout.addWidget(self.sample_list, 1)
        sample_panel.setMinimumHeight(88)

        self.metrics_stack = QtWidgets.QStackedWidget()
        self._show_empty_metric_table()
        self.selected_pore_volume_table = self._make_overview_table(tr("样品"), tr("选区孔容 (mL/g)"))
        self.selected_pore_volume_table.horizontalHeader().sectionClicked.connect(
            self._on_selected_pore_volume_header_clicked
        )
        self.pore_structure_summary_table = self._make_pore_structure_summary_table()
        self.analysis_result_table = self._make_sample_result_table(
            ANALYSIS_HEADERS, self._sort_analysis_results, tr("分析结果"))
        self.pore_table_controller = PoreTableController(self, self.pore_structure_summary_table, NumericTableWidgetItem)
        self.analysis_table_controller = PoreTableController(
            self, self.analysis_result_table, NumericTableWidgetItem,
            headers=ANALYSIS_HEADERS,
            sample_values=lambda _sample, result: analysis_values(result, self.segment_metrics.get(id(result)), self._entered_skeletal_density(result)),
            sort_handler=self._sort_analysis_results,
        )
        self.fractal_summary_table = self._make_sample_result_table(
            FRACTAL_HEADERS, self._sort_fractal_summary, tr("分形维数"))
        self.fractal_table_controller = PoreTableController(
            self, self.fractal_summary_table, NumericTableWidgetItem,
            headers=FRACTAL_HEADERS,
            sample_values=self._fractal_table_values,
            sort_handler=self._sort_fractal_summary,
        )
        self.result_table_controllers = [
            self.pore_table_controller, self.analysis_table_controller, self.fractal_table_controller,
            self.rock_core_page.table_controller]
        self.detail_sample_hover_filters = []
        for table in (self.selected_pore_volume_table, self.pore_structure_summary_table,
                      self.analysis_result_table, self.fractal_summary_table, self.rock_core_page.table):
            hover_filter = SampleRowHoverFilter(table)
            hover_filter.sampleHovered.connect(self._on_sample_table_row_hovered)
            self.detail_sample_hover_filters.append(hover_filter)
        self.detail_tabs = QtWidgets.QTabWidget()
        self.detail_tabs.addTab(self.metrics_stack, tr("样品信息"))
        self.detail_tabs.addTab(self.analysis_result_table, tr("分析结果"))
        self.detail_tabs.addTab(self.selected_pore_volume_table, tr("选区孔容"))
        self.detail_tabs.addTab(self.pore_structure_summary_table, tr("孔结构"))
        self.detail_tabs.addTab(self.fractal_summary_table, tr("分形维数"))
        self.detail_tabs.addTab(self.rock_core_page.table, tr("岩心结果"))
        self.analysis_tabs.currentChanged.connect(self._on_fractal_visibility_changed)
        self.detail_tabs.currentChanged.connect(self._on_fractal_visibility_changed)
        self.detail_tabs.currentChanged.connect(self._refresh_core_if_open)
        self.analysis_tabs.currentChanged.connect(self._on_core_tab_changed)

        self.left_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.left_splitter.addWidget(sample_panel)
        self.left_splitter.addWidget(self.detail_tabs)
        self.left_splitter.setChildrenCollapsible(False)
        self.left_splitter.setHandleWidth(8)
        self.left_splitter.setSizes([28 + 5 * 30 + 6, 520])
        self.left_splitter.setStyleSheet(
            """
            QSplitter::handle:vertical {
                background: #e5e7eb;
                margin: 2px 0;
            }
            QSplitter::handle:vertical:hover {
                background: #93c5fd;
            }
            """
        )
        side_layout.addWidget(self.left_splitter, 1)
        side_panel.setMinimumWidth(380)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        splitter.addWidget(side_panel)
        splitter.addWidget(self.analysis_tabs)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([380, 900])

        self.setCentralWidget(splitter)
        self.statusBar().showMessage(tr("导入或拖入 SMP / PRM 文件"))
        self._sync_select_all_state()
        QtCore.QTimer.singleShot(0, self._position_header_controls)
        QtCore.QTimer.singleShot(AUTO_UPDATE_CHECK_DELAY_MS, self._auto_check_for_updates)
        self._init_telemetry()

    def closeEvent(self, event) -> None:
        i18n.remove_listener(self._on_language_changed)
        self._close_telemetry()
        super().closeEvent(event)

    def _auto_check_for_updates(self) -> None:
        self.check_for_updates(manual=False)

    def check_for_updates(self, _checked: bool = False, *, manual: bool = True) -> None:
        if self._checking_for_updates:
            if manual:
                self.statusBar().showMessage(tr("正在检查软件更新..."), 3000)
            return

        self._checking_for_updates = True
        update_button = getattr(self, "update_button", None)
        if update_button is not None:
            update_button.setEnabled(False)
        if manual:
            self.statusBar().showMessage(tr("正在连接更新源检查软件更新..."), 3000)

        thread = QtCore.QThread(self)
        worker = UpdateCheckWorker(APP_VERSION, UPDATE_REPOSITORY, manual)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_update_check_finished)
        worker.failed.connect(self._on_update_check_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_update_check_worker)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_check_finished(self, info: UpdateInfo, manual: bool) -> None:
        self._finish_update_check(manual)
        if not info.update_available:
            self._set_update_available_indicator(None)
            message = tr("当前已是最新版本 v{0}", info.current_version)
            if manual:
                QtWidgets.QMessageBox.information(self, tr("软件更新"), message)
            return

        self._set_update_available_indicator(info)
        if not manual:
            self.statusBar().showMessage(tr("发现新版本 v{0}，点击软件更新左侧图标即可更新。", info.latest_version), 8000)
            self._show_startup_update_prompt(info)
            return

        self._show_update_available_dialog(info)

    def _show_startup_update_prompt(self, info: UpdateInfo) -> None:
        """Offer an update found by the automatic check, with its release notes, once per version.

        "稍后" and the title-bar × both just close it: the update icon stays for whenever the
        user wants to update, and the same version is not offered again at later starts
        (a newer one is).
        """
        if not self.isVisible():
            return
        if str(self.settings.value("updates/prompt_declined_version", "") or "") == info.latest_version:
            return
        if self._ask_startup_update(info):
            self._download_and_install_update(info)
        else:
            self.settings.setValue("updates/prompt_declined_version", info.latest_version)

    def _ask_startup_update(self, info: UpdateInfo) -> bool:
        release_notes = str(info.release_notes or "").strip() or tr("暂无更新说明。")
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setWindowTitle(tr("软件更新"))
        box.setText(tr("发现新版本 v{0}", info.latest_version))
        box.setInformativeText(
            tr("当前版本: v{0}\n最新版本: v{1}\n\n本次更新内容:\n{2}\n\n选择“稍后”后，下次启动不再提示这个版本；可随时点击软件更新左侧的图标更新。", info.current_version, info.latest_version, release_notes))
        update_button = box.addButton(tr("更新"), QtWidgets.QMessageBox.AcceptRole)
        later_button = box.addButton(tr("稍后"), QtWidgets.QMessageBox.RejectRole)
        box.setDefaultButton(update_button)
        box.setEscapeButton(later_button)
        exec_func = getattr(box, "exec", None) or box.exec_
        exec_func()
        return box.clickedButton() == update_button

    def _show_pending_update_dialog(self) -> None:
        info = self._available_update_info
        if info is None:
            self.check_for_updates(manual=True)
            return
        self._show_update_available_dialog(info)

    def _show_update_available_dialog(self, info: UpdateInfo) -> None:
        title = tr("发现新版本 v{0}", info.latest_version)
        download_hint = tr("安装包: {0}", info.asset_name) if info.asset_name else tr("安装包: 自动选择")
        release_notes = str(info.release_notes or "").strip()
        notes_hint = tr("\n\n本次更新内容:\n{0}", release_notes) if release_notes else tr("\n\n本次更新内容:\n暂无更新说明。")
        message = (
            tr("当前版本: v{0}\n最新版本: v{1}\n\n来源: DragonScience\n{2}{3}\n\n是否现在下载并重启到新版本？", info.current_version, info.latest_version, download_hint, notes_hint)
        )
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setWindowTitle(tr("软件更新"))
        box.setText(title)
        box.setInformativeText(message)
        update_button = box.addButton(tr("更新"), QtWidgets.QMessageBox.AcceptRole)
        box.addButton(tr("稍后"), QtWidgets.QMessageBox.RejectRole)
        exec_func = getattr(box, "exec", None) or box.exec_
        exec_func()
        if box.clickedButton() == update_button:
            self._download_and_install_update(info)

    def _set_update_available_indicator(self, info: UpdateInfo | None, *, enabled: bool = True) -> None:
        self._available_update_info = info
        button = getattr(self, "update_available_button", None)
        if button is None:
            return
        has_update = info is not None and bool(info.update_available)
        button.setVisible(has_update)
        button.setEnabled(bool(enabled))
        if has_update:
            button.setToolTip(tr("发现新版本 v{0}，点击更新", info.latest_version))
        else:
            button.setToolTip(tr("发现新版本，点击更新"))

    def _on_update_check_failed(self, message: str, manual: bool) -> None:
        self._finish_update_check(manual)
        if manual:
            QtWidgets.QMessageBox.warning(self, tr("软件更新检查失败"), message)
        else:
            self.statusBar().showMessage(tr("自动检查软件更新失败: {0}", message), 5000)

    def _finish_update_check(self, manual: bool) -> None:
        self._checking_for_updates = False
        update_button = getattr(self, "update_button", None)
        if update_button is not None:
            update_button.setEnabled(True)
        if not manual:
            self.settings.setValue("updates/last_auto_check_date", datetime.now().date().isoformat())

    def _clear_update_check_worker(self) -> None:
        self._update_thread = None
        self._update_worker = None

    def _download_and_install_update(self, info: UpdateInfo) -> None:
        if self._update_download_thread is not None:
            self.statusBar().showMessage(tr("正在下载软件更新..."), 3000)
            return
        if not info.download_url and not info.download_parts:
            self._open_update_page(info)
            return

        self._show_update_progress(info)
        update_button = getattr(self, "update_button", None)
        if update_button is not None:
            update_button.setEnabled(False)
        self._set_update_available_indicator(info, enabled=False)

        thread = QtCore.QThread(self)
        worker = UpdateDownloadWorker(info)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_update_download_progress)
        worker.finished.connect(self._on_update_download_finished)
        worker.failed.connect(self._on_update_download_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_update_download_worker)
        self._update_download_thread = thread
        self._update_download_worker = worker
        thread.start()

    def _show_update_progress(self, info: UpdateInfo) -> None:
        dialog = QtWidgets.QProgressDialog(tr("正在下载 v{0}...", info.latest_version), None, 0, 100, self)
        dialog.setWindowTitle(tr("软件更新"))
        dialog.setWindowModality(QtCore.Qt.WindowModal)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        dialog.setValue(0)
        dialog.setCancelButton(None)
        dialog.setStyleSheet(
            """
            QProgressBar {
                border: 1px solid #9ca3af;
                border-radius: 4px;
                text-align: center;
                background: #f3f4f6;
            }
            QProgressBar::chunk {
                background: #22c55e;
                border-radius: 3px;
            }
            """
        )
        self._update_progress_dialog = dialog
        dialog.show()

    def _on_update_download_progress(self, downloaded: int, total: int) -> None:
        dialog = self._update_progress_dialog
        if dialog is None:
            return
        if total > 0:
            dialog.setRange(0, 100)
            value = max(0, min(100, int(downloaded * 100 / total)))
            dialog.setValue(value)
            dialog.setLabelText(tr("正在下载软件更新... {0:.1f} / {1:.1f} MB", downloaded / 1024 / 1024, total / 1024 / 1024))
        else:
            dialog.setRange(0, 0)
            dialog.setLabelText(tr("正在下载软件更新... {0:.1f} MB", downloaded / 1024 / 1024))

    def _on_update_download_finished(self, info: UpdateInfo, path: str) -> None:
        dialog = self._update_progress_dialog
        if dialog is not None:
            dialog.setRange(0, 100)
            dialog.setValue(100)
            dialog.setLabelText(tr("下载完成，正在安装更新..."))
        self.statusBar().showMessage(tr("已下载 v{0}，正在准备更新，完成后将自动重启。", info.latest_version), 3000)
        QtCore.QTimer.singleShot(800, lambda: self._launch_downloaded_update(path))

    def _on_update_download_failed(self, message: str) -> None:
        dialog = self._update_progress_dialog
        if dialog is not None:
            dialog.close()
            self._update_progress_dialog = None
        update_button = getattr(self, "update_button", None)
        if update_button is not None:
            update_button.setEnabled(True)
        if self._available_update_info is not None:
            self._set_update_available_indicator(self._available_update_info, enabled=True)
        self._show_update_failed_dialog(message)

    def _clear_update_download_worker(self) -> None:
        self._update_download_thread = None
        self._update_download_worker = None

    def _launch_downloaded_update(self, path: str) -> None:
        try:
            launch_update_and_exit(Path(path), self._update_download_page())
        except UpdateDownloadError as exc:
            if self._update_progress_dialog is not None:
                self._update_progress_dialog.close()
                self._update_progress_dialog = None
            self._show_update_failed_dialog(str(exc))
            update_button = getattr(self, "update_button", None)
            if update_button is not None:
                update_button.setEnabled(True)
            if self._available_update_info is not None:
                self._set_update_available_indicator(self._available_update_info, enabled=True)
            return
        if self._update_progress_dialog is not None:
            self._update_progress_dialog.close()
            self._update_progress_dialog = None
        killer = threading.Timer(5.0, lambda: os._exit(0))
        killer.daemon = True
        killer.start()
        for widget in QtWidgets.QApplication.topLevelWidgets():
            widget.close()
        QtWidgets.QApplication.exit(0)

    def _update_download_page(self) -> str:
        info = self._available_update_info
        if info is None:
            return ""
        url = str(info.release_url or info.download_url or "").strip()
        return url if url.startswith("https://") else ""

    def _show_update_failed_dialog(self, message: str) -> None:
        url = self._update_download_page()
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle(tr("软件更新失败"))
        box.setText(tr("自动更新没有完成，请手动下载新版本。"))
        details = str(message or "").strip()
        if url:
            link = tr("下载地址：\n{0}", url)
            details = f"{details}\n\n{link}" if details else link
        box.setInformativeText(details)
        box.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        open_button = box.addButton(tr("打开下载页面"), QtWidgets.QMessageBox.AcceptRole) if url else None
        box.addButton(tr("关闭"), QtWidgets.QMessageBox.RejectRole)
        exec_func = getattr(box, "exec", None) or box.exec_
        exec_func()
        if open_button is not None and box.clickedButton() == open_button:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def _open_update_page(self, info: UpdateInfo) -> None:
        url = info.download_url or info.release_url
        if not url:
            QtWidgets.QMessageBox.warning(self, tr("软件更新"), tr("没有可打开的下载链接。"))
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def _connect_pressure_log_controls(self) -> None:
        controls = self.pressure_plot.getPlotItem().ctrl
        if hasattr(controls, "logXCheck"):
            controls.logXCheck.stateChanged.connect(self.on_pressure_log_changed)

    def _connect_mayer_pressure_log_controls(self) -> None:
        controls = self.mayer_pressure_plot.getPlotItem().ctrl
        if hasattr(controls, "logXCheck"):
            controls.logXCheck.stateChanged.connect(self.on_mayer_pressure_log_changed)

    def _connect_distribution_log_controls(self) -> None:
        controls = self.distribution_plot.getPlotItem().ctrl
        if hasattr(controls, "logXCheck"):
            controls.logXCheck.stateChanged.connect(self.on_distribution_log_changed)

    def dragEnterEvent(self, event) -> None:
        if SampleTableWidget._smp_paths_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if SampleTableWidget._smp_paths_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        file_paths = SampleTableWidget._smp_paths_from_mime_data(event.mimeData())
        if file_paths:
            event.acceptProposedAction()
            self.add_dropped_files(file_paths)
            return
        super().dropEvent(event)

    @staticmethod
    def _sort_order_from_setting(value):
        value = _qt_enum_int(value)
        if value == _qt_enum_int(QtCore.Qt.DescendingOrder):
            return QtCore.Qt.DescendingOrder
        return QtCore.Qt.AscendingOrder

    def _read_directory_setting(self, key: str) -> Path:
        value = str(self.settings.value(key, "") or "").strip()
        directory = Path(value) if value else Path.cwd()
        return directory if directory.is_dir() else Path.cwd()

    def _write_directory_setting(self, key: str, directory: Path) -> None:
        self.settings.setValue(key, str(directory))

    def open_files(self) -> None:
        existing_paths = [self._result_file_path(result) for result in self.results if self._result_file_path(result)]
        dialog = FileImportDialog(
            self,
            self.import_directory,
            existing_paths=existing_paths,
            available_sort=self._import_available_sort,
        )
        exec_func = getattr(dialog, "exec", dialog.exec_)
        if exec_func() != QtWidgets.QDialog.Accepted:
            self._import_available_sort = dialog.available_sort()
            return
        file_paths = dialog.selected_paths()
        self.import_directory = dialog.current_directory
        self._write_directory_setting("import_directory", self.import_directory)
        self._import_available_sort = dialog.available_sort()
        self.settings.setValue("import_available_sort_column", self._import_available_sort[0])
        self.settings.setValue("import_available_sort_order", _qt_enum_int(self._import_available_sort[1]))
        if not file_paths:
            return

        try:
            self.sync_files(file_paths)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, tr("导入失败"), str(exc))

    def set_interface_language(self, language: str) -> None:
        """Switch the interface language now and keep it for the next start."""
        language = i18n.normalize_language(language)
        self.settings.setValue(LANGUAGE_SETTING_KEY, language)
        i18n.set_language(language)

    def _on_language_changed(self, old: str, new: str) -> None:
        from mercury_app.ui.retranslate import retranslate_application

        message = self.statusBar().currentMessage()
        retranslate_application(old, new)
        self._fit_toolbar_buttons()
        self.pore_parameter_panel.updateGeometry()
        self._size_sample_parameter_columns()
        # Texts built from data (table headers, result rows, plot titles and
        # legends) are rebuilt in the new language.
        self.setWindowTitle(app_title())
        for controller in self.result_table_controllers:
            controller._layout_signature = None
        if self.results:
            self._refresh_after_file_set(active_index=self.active_index)
        else:
            for controller in self.result_table_controllers:
                controller.refresh()
        if message:
            self.statusBar().showMessage(i18n.retranslate_text(message, old, new))
        else:
            self.statusBar().clearMessage()

    def _fit_toolbar_buttons(self) -> None:
        labels = (i18n.trc("toolbar", "导入文件"), i18n.trc("toolbar", "导出文件"), i18n.trc("toolbar", "软件更新"))
        for button, label in zip(self._toolbar_buttons, labels):
            button.setText(label)
            button.setFixedWidth(max(96, button.fontMetrics().horizontalAdvance(label) + 24))

    def show_app_settings(self) -> None:
        dialog = AppSettingsDialog(
            self, self.app_settings, APP_VERSION, import_directory=self.import_directory,
            language_changed=self.set_interface_language,
        )
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        previous = self.app_settings
        self.app_settings = dialog.values()
        self.app_settings.save(self.settings)
        self.pore_table_controller.set_samples_as_columns(self.app_settings.samples_as_columns)
        rock = [(s.rock_parameters_enabled, s.rock_contact_angle_deg, s.rock_surface_tension_dynes_cm)
                for s in (previous, self.app_settings)]
        if rock[0] != rock[1] and self.app_settings.rock_parameters_enabled:
            self.statusBar().showMessage(
                tr("岩心分析默认参数（{0:g}°、{1:g} dynes/cm）将用于之后导入的文件。", rock[1][1], rock[1][2]), 8000)

    def export_xls(self) -> None:
        selected_results = [
            result
            for result, visible in zip(self.results, self.visible_results)
            if visible
        ]
        if not selected_results:
            QtWidgets.QMessageBox.information(self, tr("导出文件"), tr("没有选中的 SMP 文件可导出。"))
            return
        self._export_results(selected_results)

    def _export_results(self, selected_results, file_format: str | None = None) -> None:
        from mercury_app.core.pdf_export import build_report_from_window, write_pdf

        if not selected_results:
            return
        filters = {"xlsx": tr("Excel 工作簿 (*.xlsx)"), "pdf": tr("PDF 报告 (*.pdf)")}
        default_format = self.app_settings.export_format
        offered = [file_format] if file_format in filters else [default_format] + [
            key for key in filters if key != default_format
        ]
        default_name = tr("压汞导出_{0}个样品.{1}", len(selected_results), offered[0])
        file_path, chosen_filter = QtWidgets.QFileDialog.getSaveFileName(
            self, tr("导出文件"), str(self.app_settings.export_directory / default_name),
            ";;".join(filters[key] for key in offered), filters[offered[0]],
        )
        if not file_path:
            return
        dialog_path = file_path
        suffix = Path(file_path).suffix.lower().lstrip(".")
        if suffix not in offered:
            suffix = next((key for key in offered if filters[key] == chosen_filter), offered[0])
            file_path += f".{suffix}"
        if file_path != dialog_path and Path(file_path).exists():
            answer = QtWidgets.QMessageBox.question(
                self, tr("确认覆盖"), tr("文件已存在，是否覆盖？\n{0}", file_path),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No,
            )
            if answer != QtWidgets.QMessageBox.Yes:
                return
        started = time.monotonic()
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            # Flush pending selection updates before taking the export snapshot.
            if self.app_settings.export_distribution:
                self.update_metrics()
            if self.app_settings.export_mayer:
                self.update_mayer_stowe()
            if self.app_settings.export_pore:
                self.update_pore_structure()
            if self.app_settings.export_core:
                self.rock_core_page.apply_ranges()   # samples imported since the page was last shown
            report = build_report_from_window(self, selected_results, version=APP_VERSION,
                                              include_figures=suffix == "pdf",
                                              include_distribution=self.app_settings.export_distribution,
                                              include_mayer=self.app_settings.export_mayer,
                                              include_pore=self.app_settings.export_pore,
                                              include_cavity=self.app_settings.export_cavity,
                                              include_core=self.app_settings.export_core,
                                              include_fractal=self.app_settings.export_fractal)
            if suffix == "pdf":
                write_pdf(report, file_path)
            else:
                export_results_xlsx(
                    selected_results, file_path, result_tables=report.tables[2:], cavity_tables=report.cavity,
                    samples_as_columns=self.app_settings.samples_as_columns,
                )
        except Exception as exc:
            QtWidgets.QApplication.restoreOverrideCursor()
            self._record_telemetry(
                "export", format=suffix, status="failure", error_code="write_error",
                duration_ms=min(86400000, max(0, int((time.monotonic() - started) * 1000))),
            )
            QtWidgets.QMessageBox.critical(self, tr("导出失败"), str(exc))
            return
        QtWidgets.QApplication.restoreOverrideCursor()
        self.app_settings.export_directory = Path(file_path).parent
        self.app_settings.save(self.settings)
        self._record_telemetry(
            "export", format=suffix, status="success", error_code="none",
            duration_ms=min(86400000, max(0, int((time.monotonic() - started) * 1000))),
        )
        self.statusBar().showMessage(tr("已导出: {0}", file_path), 6000)
        QtWidgets.QMessageBox.information(
            self, tr("导出完成"), tr("已导出 {0} 个样品到：\n{1}", len(selected_results), file_path),
        )

    def _load_sample(self, file_path):
        """Load one file, with the rock-core Washburn parameters when that preference is on."""
        result = load_smp(file_path)
        preferences = self.app_settings
        raw_smp = getattr(result, "raw_smp", None)
        if not preferences.rock_parameters_enabled or raw_smp is None:
            return result
        theta, gamma = preferences.rock_contact_angle_deg, preferences.rock_surface_tension_dynes_cm
        if np.isclose(theta, raw_smp.adv_contact_angle_deg) and np.isclose(gamma, raw_smp.surface_tension_dynes_cm):
            return result
        return calculate_microactive(raw_smp, adv_contact_angle_deg=theta, surface_tension_dynes_cm=gamma)

    def load_file(self, file_path: str | Path) -> None:
        self.load_files([file_path])

    def load_files(self, file_paths) -> None:
        self._remove_region()
        self.results = [self._load_file_with_telemetry(file_path, self._load_sample) for file_path in file_paths]
        self.sample_colors = list(DEFAULT_COLORS)
        self.visible_results = [True] * len(self.results)
        self.active_index = 0
        self.result = self.results[0] if self.results else None
        self._refresh_after_file_set()

    def append_files(self, file_paths) -> None:
        existing_paths = {str(result.metadata.get("file_path", "")).lower() for result in self.results}
        new_results = []
        errors = []
        failed: list[tuple[str, str]] = []
        for file_path in file_paths:
            try:
                result = self._load_file_with_telemetry(file_path, self._load_sample)
            except (OSError, ValueError) as exc:
                # One unreadable file does not stop the others (dragging a mixed batch).
                errors.append(f"{Path(file_path).name}: {exc}")
                failed.append((str(file_path), "io_error" if isinstance(exc, OSError) else "parse_error"))
                continue
            key = str(result.metadata.get("file_path", "")).lower()
            if key not in existing_paths:
                existing_paths.add(key)
                new_results.append(result)

        if errors:
            self._show_import_failures(errors, failed)
        if not new_results:
            return

        raw_region = self._current_pressure_region()
        mayer_region = self._current_mayer_pressure_region()
        self._expand_sample_colors()
        self._remove_region()
        self.results.extend(new_results)
        self.visible_results.extend([True] * len(new_results))
        if self.result is None:
            self.active_index = 0
            self.result = self.results[0]

        self._refresh_after_file_set(
            raw_region=raw_region,
            mayer_region=mayer_region,
            active_index=self.active_index,
        )

    @staticmethod
    def _path_key(path: str | Path) -> str:
        try:
            return str(Path(path).resolve()).lower()
        except OSError:
            return str(path).lower()

    @staticmethod
    def _result_file_path(result) -> str:
        return str(result.metadata.get("file_path") or "")

    def sync_files(self, file_paths: Iterable[str]) -> None:
        existing_by_key = {
            self._path_key(self._result_file_path(result)): result
            for result in self.results
            if self._result_file_path(result)
        }
        new_results = []
        errors = []
        failed: list[tuple[str, str]] = []
        seen_keys: set[str] = set()
        for file_path in file_paths:
            path = Path(file_path)
            if path.suffix.lower() not in SUPPORTED_SMP_SUFFIXES:
                continue
            key = self._path_key(path)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            existing = existing_by_key.get(key)
            if existing is not None:
                new_results.append(existing)
                continue
            try:
                result = self._load_file_with_telemetry(path, self._load_sample)
            except (OSError, ValueError) as exc:
                errors.append(f"{path.name}: {exc}")
                failed.append((str(path), "io_error" if isinstance(exc, OSError) else "parse_error"))
                continue
            new_results.append(result)

        if errors:
            self._show_import_failures(errors, failed)
        if not new_results:
            return

        raw_region = self._current_pressure_region()
        mayer_region = self._current_mayer_pressure_region()
        self._remove_region()
        kept_visibility = {id(result): visible for result, visible in zip(self.results, self.visible_results)}
        self._expand_sample_colors()
        kept_ids = {id(result) for result in new_results}
        kept_colors = {id(result): color for result, color in zip(self.results, self.sample_colors)
                       if id(result) in kept_ids}
        added_colors = iter(additional_sample_colors(
            list(kept_colors.values()), len(new_results) - len(kept_colors)))
        active_result = self.results[self.active_index] if 0 <= self.active_index < len(self.results) else None
        if not any(id(result) in kept_ids for result in self.results):
            # A wholly new batch starts from the whole run, like after emptying the list.
            self.cavity_page.range = None
            self.rock_core_page.ranges.clear()
        self.results = new_results
        self.sample_colors = [kept_colors[id(result)] if id(result) in kept_colors else next(added_colors)
                              for result in new_results]
        self.visible_results = [kept_visibility.get(id(result), True) for result in new_results]
        if active_result in new_results:
            self.active_index = new_results.index(active_result)
        else:
            self.active_index = 0
        self.result = self.results[self.active_index] if self.results else None
        self._refresh_after_file_set(
            raw_region=raw_region,
            mayer_region=mayer_region,
            active_index=self.active_index,
        )

    def _refresh_after_file_set(
        self,
        raw_region: list[float] | None = None,
        mayer_region: list[float] | None = None,
        active_index: int | None = None,
    ) -> None:
        self.setWindowTitle(app_title())
        self._expand_sample_colors()
        self._build_metric_tabs(active_index=active_index)
        self._redraw_plots()
        self._add_distribution_selection_items()

        pressure = self._all_pressure_values()
        if pressure.size == 0:
            self.update_metrics()
            self.update_mayer_stowe()
            return

        if raw_region is None:
            raw_region = self._default_pressure_region_for_active_result(pressure)
        if mayer_region is None:
            mayer_region = self._clamp_pressure_region(list(DEFAULT_MAYER_STOWE_PRESSURE_REGION), pressure)

        self._add_pressure_region(raw_region, pressure)
        self._add_mayer_pressure_region(mayer_region, pressure)
        self.update_metrics()
        self.update_mayer_stowe()

    def add_dropped_files(self, file_paths: list[str]) -> None:
        if not file_paths:
            self.statusBar().showMessage(tr("拖入的文件里没有 SMP 或 PRM 文件。"), 4000)
            return
        try:
            before_count = len(self.results)
            self.append_files(file_paths)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, tr("拖拽导入失败"), str(exc))
            return

        added_count = len(self.results) - before_count
        if added_count > 0:
            self.statusBar().showMessage(tr("已通过拖拽导入 {0} 个文件。", added_count), 5000)
        else:
            self.statusBar().showMessage(tr("拖入的文件已在列表中。"), 5000)

    def _redraw_plots(self) -> None:
        self._refresh_core_if_open()
        self._plot_distribution()
        plot_pressure_volume_multi(self.pressure_plot, self.results, self.visible_results, self.sample_colors)
        plot_pressure_volume_multi(self.mayer_pressure_plot, self.results, self.visible_results, self.sample_colors)
        self.update_pore_structure()
        self._apply_active_sample_curve_selection()

    def _on_core_tab_changed(self) -> None:
        if self.analysis_tabs.currentWidget() is self.cavity_page:
            self.cavity_page.refresh()
        if self.analysis_tabs.currentWidget() is self.rock_core_page:
            with QtCore.QSignalBlocker(self.detail_tabs):
                self.detail_tabs.setCurrentWidget(self.rock_core_page.table)
            self.rock_core_page.refresh()
            self.rock_core_page.focus_result_section()

    def _core_is_open(self) -> bool:
        return (self.analysis_tabs.currentWidget() is self.rock_core_page or
                self.detail_tabs.currentWidget() is self.rock_core_page.table)

    def _refresh_core_if_open(self) -> None:
        if self.analysis_tabs.currentWidget() is self.cavity_page:
            self.cavity_page.refresh()
        if self._core_is_open():
            self.rock_core_page.refresh()

    def _build_metric_tabs(self, active_index: int | None = None) -> None:
        self._build_metric_tabs_with_options(active_index=active_index, preserve_column_widths=False)

    def _build_metric_tabs_with_options(
        self,
        active_index: int | None = None,
        preserve_column_widths: bool = False,
    ) -> None:
        for header in (self.sample_list.horizontalHeader(), self.sample_list.frozen_header()):
            header.setSortIndicatorShown(False)
        column_widths = self._sample_column_widths() if preserve_column_widths else None
        horizontal_scroll_value = (
            self.sample_list.horizontalScrollBar().value() if preserve_column_widths else None
        )
        self._hovered_sample_row = -1
        if hasattr(self.sample_list, "_hovered_row"):
            self.sample_list._hovered_row = -1
        for hover_filter in self.detail_sample_hover_filters:
            hover_filter.row = -1
        self._clear_sample_list()
        while self.metrics_stack.count():
            widget = self.metrics_stack.widget(0)
            self.metrics_stack.removeWidget(widget)
            widget.deleteLater()
        self.metric_tables = []
        self.sample_items = []

        self.sample_list.blockSignals(True)
        for index, result in enumerate(self.results):
            table = self._make_metric_table()
            self.metric_tables.append(table)
            self.metrics_stack.addWidget(table)
            self._add_sample_row(index, result)
        self._load_pore_structure_controls(self.active_index)
        self._rebuild_overview_tables()
        if not self.results:
            self._show_empty_metric_table()
        self.sample_list.blockSignals(False)
        if column_widths:
            self._restore_sample_column_widths(column_widths)
        else:
            self._resize_sample_columns_to_contents()
        self._sync_select_all_state()

        if self.results:
            index = 0 if active_index is None else max(0, min(active_index, len(self.results) - 1))
            self.on_active_tab_changed(index)
        if horizontal_scroll_value is not None:
            self._restore_sample_horizontal_scroll(horizontal_scroll_value)

    def _rebuild_overview_tables(self) -> None:
        self.selected_pore_volume_table.setRowCount(len(self.results))
        for row, result in enumerate(self.results):
            sample_name = self._sample_row_label(result)
            name_item = QtWidgets.QTableWidgetItem(sample_name)
            name_item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            self.selected_pore_volume_table.setItem(row, 0, name_item)
            volume_item = QtWidgets.QTableWidgetItem("")
            volume_item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            self.selected_pore_volume_table.setItem(row, 1, volume_item)
        current = {id(result) for result in self.results}
        self.segment_metrics = {key: value for key, value in self.segment_metrics.items() if key in current}
        for controller in self.result_table_controllers:
            controller.refresh()

    def _sample_column_widths(self) -> list[int]:
        return [self.sample_list.columnWidth(column) for column in range(self.sample_list.columnCount())]

    def _restore_sample_column_widths(self, widths: list[int]) -> None:
        for column, width in enumerate(widths[: self.sample_list.columnCount()]):
            self.sample_list.setColumnWidth(column, width)
        self._position_header_controls()

    def _restore_sample_horizontal_scroll(self, value: int) -> None:
        scroll_bar = self.sample_list.horizontalScrollBar()

        def restore() -> None:
            try:
                scroll_bar.setValue(max(scroll_bar.minimum(), min(int(value), scroll_bar.maximum())))
            except RuntimeError:
                # The window may close before the queued restore is delivered.
                return

        restore()
        QtCore.QTimer.singleShot(0, restore)

    def _resize_sample_columns_to_contents(self) -> None:
        self.sample_list.setColumnWidth(VISIBLE_COLUMN, 30)
        self.sample_list.resizeColumnToContents(FILE_COLUMN)
        self.sample_list.setColumnWidth(FILE_COLUMN, max(180, self.sample_list.columnWidth(FILE_COLUMN) + 18))
        self.sample_list.setColumnWidth(TEST_TIME_COLUMN, 190)
        self._size_sample_parameter_columns()
        self._position_header_controls()
        self._queue_sample_column_fit()

    def _size_sample_parameter_columns(self) -> None:
        header = self.sample_list.horizontalHeader()
        parameter_width = max(
            104,
            *(max(header.sectionSizeHint(column) + 8, self.sample_list.sizeHintForColumn(column))
              for column in (ANGLE_COLUMN, TENSION_COLUMN)),
        )
        self.sample_list.setColumnWidth(ANGLE_COLUMN, parameter_width)
        self.sample_list.setColumnWidth(TENSION_COLUMN, parameter_width)

    def _queue_sample_column_fit(self) -> None:
        if getattr(self, "_sample_column_fit_pending", False):
            return
        self._sample_column_fit_pending = True
        QtCore.QTimer.singleShot(0, self._fit_sample_columns_to_viewport)

    def _fit_sample_columns_to_viewport(self) -> None:
        self._sample_column_fit_pending = False
        table = self.sample_list
        parameter_width = table.columnWidth(ANGLE_COLUMN)
        remaining = (
            table.viewport().width()
            - table.columnWidth(VISIBLE_COLUMN)
            - table.columnWidth(FILE_COLUMN)
            - 2 * parameter_width
        )
        # Fit on viewport changes only; column dragging keeps Qt's normal
        # interactive behavior, with the final column filling the right edge.
        table.setColumnWidth(TEST_TIME_COLUMN, max(190, remaining))
        table.setColumnWidth(TENSION_COLUMN, parameter_width)
        self._position_header_controls()

    def _position_header_controls(self, *args) -> None:
        frozen_header = self.sample_list.frozen_header() if hasattr(self.sample_list, "frozen_header") else self.sample_list.horizontalHeader()
        if not frozen_header.isVisible():
            return
        size = self.select_all_check.size()
        x = frozen_header.sectionViewportPosition(VISIBLE_COLUMN) + (
            frozen_header.sectionSize(VISIBLE_COLUMN) - size.width()
        ) // 2
        y = (frozen_header.height() - size.height()) // 2
        self.select_all_check.setVisible(x + size.width() > 0 and x < frozen_header.width())
        self.select_all_check.setGeometry(x, y, size.width(), size.height())

    def show_header_info(self, title: str, text: str, section: int | None = None) -> None:
        html = (
            "<div style='white-space: normal; width: 420px;'>"
            f"<b>{title}</b><br><br>{text}"
            "</div>"
        )
        header = self.sample_list.horizontalHeader()
        if section is None:
            position = QtGui.QCursor.pos()
        else:
            x = header.sectionViewportPosition(section) + header.sectionSize(section) // 2
            position = header.mapToGlobal(QtCore.QPoint(x, header.height()))
        QtWidgets.QToolTip.showText(position, html, header, QtCore.QRect(), 16000)

    def show_sample_context_menu(self, position: QtCore.QPoint) -> None:
        index = self.sample_list.rowAt(position.y())
        column = self.sample_list.columnAt(position.x())
        if index < 0 or index >= len(self.results) or column < 0:
            menu = QtWidgets.QMenu(self.sample_list)
            clear_action = menu.addAction(tr("清空列表"))
            clear_action.setEnabled(bool(self.results))
            chosen = menu.exec_(self.sample_list.viewport().mapToGlobal(position))
            if chosen == clear_action:
                self.clear_sample_list()
            return

        selected_rows = self._selected_sample_rows()
        if index not in selected_rows:
            self.sample_list.clearSelection()
            self.sample_list.selectRow(index)
            self.sample_list.setCurrentCell(index, FILE_COLUMN)
            selected_rows = [index]

        menu = QtWidgets.QMenu(self.sample_list)
        menu.setStyleSheet(
            """
            QMenu {
                background: #ffffff;
                border: 1px solid #d1d5db;
                padding: 3px;
            }
            QMenu::item {
                color: #111827;
                background: transparent;
                padding: 6px 24px 6px 12px;
                margin: 0;
            }
            QMenu::item:selected {
                background: #e0ecff;
            }
            QMenu::indicator {
                width: 0;
                height: 0;
            }
            """
        )
        apply_action = None
        if column in (ANGLE_COLUMN, TENSION_COLUMN):
            value_key = "adv_contact_angle_deg" if column == ANGLE_COLUMN else "surface_tension_dynes_cm"
            value = self.results[index].metadata.get(value_key)
            value_text = self._format_parameter_value(value, "")
            label = tr("接触角") if column == ANGLE_COLUMN else tr("表面张力")
            apply_action = menu.addAction(tr("将此{0}（{1}）应用到全部样品", label, value_text))
            menu.addSeparator()

        delete_text = tr("删除") if len(selected_rows) <= 1 else tr("删除选中 {0} 个样品", len(selected_rows))
        delete_action = menu.addAction(delete_text)
        menu.addSeparator()
        excel_action = menu.addAction(tr("导出选中样品 Excel…"))
        pdf_action = menu.addAction(tr("导出选中样品 PDF…"))
        menu.addSeparator()
        clear_action = menu.addAction(tr("清空列表"))
        global_position = self.sample_list.viewport().mapToGlobal(position)
        selected_action = menu.exec_(global_position) if hasattr(menu, "exec_") else menu.exec(global_position)
        if apply_action is not None and selected_action == apply_action:
            self.apply_sample_parameter_to_all(index, column)
        elif selected_action == delete_action:
            self.delete_samples(selected_rows)
        elif selected_action == clear_action:
            self.clear_sample_list()
        elif selected_action in (excel_action, pdf_action):
            self._export_results([self.results[row] for row in selected_rows], "xlsx" if selected_action == excel_action else "pdf")

    def clear_sample_list(self) -> None:
        self.delete_samples(range(len(self.results)))
        self.statusBar().showMessage(tr("已清空列表"), 3000)

    def _selected_sample_rows(self) -> list[int]:
        rows = sorted({index.row() for index in self.sample_list.selectionModel().selectedRows()})
        return [row for row in rows if 0 <= row < len(self.results)]

    def delete_sample(self, index: int) -> None:
        self.delete_samples([index])

    def delete_samples(self, indexes: Iterable[int]) -> None:
        rows = sorted({int(index) for index in indexes if 0 <= int(index) < len(self.results)})
        if not rows:
            return

        active_result = self.result
        self._expand_sample_colors()
        raw_region = self._current_pressure_region()
        mayer_region = self._current_mayer_pressure_region()
        self._remove_region()
        for index in reversed(rows):
            self.pore_structure_options.pop(id(self.results[index]), None)
            self.distribution_branches.pop(id(self.results[index]), None)
            del self.results[index]
            del self.visible_results[index]
            if index < len(self.sample_colors):
                del self.sample_colors[index]

        if not self.results:
            self.sample_colors = list(DEFAULT_COLORS)
            self.pore_structure_options.clear()
            self.distribution_branches.clear()
            # A new batch starts from the whole run, not from the previous batch's selection.
            self.cavity_page.range = None
            self.rock_core_page.ranges.clear()

        target_index = next(
            (index for index, result in enumerate(self.results) if result is active_result),
            min(rows[0], len(self.results) - 1) if self.results else 0,
        )
        self.active_index = target_index
        self.result = self.results[target_index] if self.results else None
        self.setWindowTitle(app_title())

        self._build_metric_tabs()
        if self.results:
            self.on_active_tab_changed(target_index)
        self._redraw_plots()

        if not self.results:
            self.update_metrics()
            self.update_mayer_stowe()
            return

        self._add_distribution_selection_items()
        pressure = self._all_pressure_values()
        if pressure.size == 0:
            self.update_metrics()
            self.update_mayer_stowe()
            return

        if raw_region is None:
            raw_region = self._default_pressure_region_for_active_result(pressure)
        else:
            raw_region = self._clamp_pressure_region(raw_region, pressure)
        if mayer_region is None:
            mayer_region = self._clamp_pressure_region(list(DEFAULT_MAYER_STOWE_PRESSURE_REGION), pressure)
        else:
            mayer_region = self._clamp_pressure_region(mayer_region, pressure)

        self._add_pressure_region(raw_region, pressure)
        self._add_mayer_pressure_region(mayer_region, pressure)
        self.update_metrics()
        self.update_mayer_stowe()

    def _clear_sample_list(self) -> None:
        self.sample_list.blockSignals(True)
        self.sample_list.setRowCount(0)
        self.sample_list.blockSignals(False)

    def _add_sample_row(self, index: int, result) -> None:
        self.sample_list.insertRow(index)

        visible_item = QtWidgets.QTableWidgetItem()
        visible_item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsUserCheckable)
        visible_item.setCheckState(QtCore.Qt.Checked if self.visible_results[index] else QtCore.Qt.Unchecked)
        visible_item.setTextAlignment(QtCore.Qt.AlignCenter)
        self.sample_list.setItem(index, VISIBLE_COLUMN, visible_item)

        file_item = QtWidgets.QTableWidgetItem(self._sample_row_label(result))
        file_item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
        file_item.setToolTip(str(result.metadata.get("file_path", "")))
        file_item.setForeground(QtGui.QBrush(QtGui.QColor("#111827")))
        self.sample_list.setItem(index, FILE_COLUMN, file_item)

        test_time_item = QtWidgets.QTableWidgetItem(self._test_time_text(result))
        test_time_item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
        test_time_item.setToolTip(tr("来自文件记录的测试时间"))
        test_time_item.setForeground(QtGui.QBrush(QtGui.QColor("#111827")))
        self.sample_list.setItem(index, TEST_TIME_COLUMN, test_time_item)

        angle_item = self._make_parameter_item(result, "adv_contact_angle_deg", "adv_contact_angle_is_override", "deg")
        tension_item = self._make_parameter_item(
            result,
            "surface_tension_dynes_cm",
            "surface_tension_is_override",
            "dynes/cm",
        )
        self.sample_list.setItem(index, ANGLE_COLUMN, angle_item)
        self.sample_list.setItem(index, TENSION_COLUMN, tension_item)
        self.sample_items.append(visible_item)

    def _sample_row_label(self, result) -> str:
        return self._display_text(result.metadata.get("file_name"))

    def _test_time_text(self, result) -> str:
        return self._display_text(result.metadata.get("created"))

    def _make_parameter_item(self, result, value_key: str, override_key: str, suffix: str) -> QtWidgets.QTableWidgetItem:
        value = result.metadata.get(value_key)
        item = QtWidgets.QTableWidgetItem(self._format_parameter_value(value, ""))
        item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsEditable)
        item.setTextAlignment(QtCore.Qt.AlignCenter)
        item.setData(QtCore.Qt.UserRole, value_key)
        item.setData(PARAMETER_VALUE_ROLE, value)
        item.setForeground(
            QtGui.QBrush(QtGui.QColor("#111827" if result.metadata.get(override_key) else "#9ca3af"))
        )
        return item

    @staticmethod
    def _format_selected_pore_volume(value) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ""
        if not np.isfinite(number):
            return ""
        return f"{number:.6g}"

    def _make_metric_table(self) -> QtWidgets.QTableWidget:
        table = QtWidgets.QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([tr("参数"), tr("数值")])
        table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        return table

    def _make_overview_table(self, left_header: str, right_header: str) -> QtWidgets.QTableWidget:
        table = QtWidgets.QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([left_header, right_header])
        table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        table.setWordWrap(True)
        return table

    def _make_pore_structure_summary_table(self) -> QtWidgets.QTableWidget:
        return self._make_sample_result_table(
            PORE_HEADERS, self._sort_pore_structure_summary, tr("孔结构"),
            widths=(120, 160, 140, 140, 126, 130, 118, 126, 96, 90, 150, 130, 140),
        )

    def _make_sample_result_table(self, headers, sort_slot, copy_name: str, widths=()) -> QtWidgets.QTableWidget:
        """One row (or column) per sample, a frozen first column, copyable cells."""
        headers = [tr(header) for header in headers]
        table = FrozenFirstColumnTableWidget(0, len(headers))
        table.copy_name = copy_name
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectItems)
        table._frozen_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectItems)
        table._frozen_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda position, table=table: self._show_pore_structure_copy_menu(position, table))
        # QTableView otherwise selects a whole column on a header press.
        # Headers here trigger sorting; cell selection is reserved for copying.
        for header in (table.horizontalHeader(), table.frozen_header()):
            header.sectionPressed.disconnect()
            header.sectionEntered.disconnect()
        table.horizontalHeader().sectionClicked.connect(sort_slot)
        table.horizontalHeader().setSectionsClickable(True)
        table.horizontalHeader().setHighlightSections(False)
        table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        table.horizontalHeader().setStretchLastSection(False)
        table.horizontalHeader().setSortIndicatorShown(False)
        table.frozen_header().setSortIndicatorShown(False)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.setAlternatingRowColors(True)
        header_style = """
            QHeaderView::section {
                background: #f9fafb;
                border: 0;
                border-right: 1px solid #d1d5db;
                border-bottom: 1px solid #d1d5db;
                color: #374151;
                font-weight: 600;
                padding: 4px 8px 4px 6px;
            }
        """
        for header in (table.horizontalHeader(), table.frozen_header()):
            header.setStyleSheet(header_style)
            header.ensurePolished()
        header_font = QtGui.QFont(table.horizontalHeader().font())
        header_font.setBold(True)
        header_metrics = QtGui.QFontMetrics(header_font)
        for column in range(len(headers)):
            width = widths[column] if column < len(widths) else 126
            title_width = header_metrics.horizontalAdvance(headers[column]) + 20
            table.setColumnWidth(column, max(width, title_width, table.horizontalHeader().sectionSizeHint(column)))
        table._update_frozen_geometry()
        shortcut_class = getattr(QtGui, "QShortcut", None) or QtWidgets.QShortcut
        table.copy_shortcut = shortcut_class(QtGui.QKeySequence.Copy, table)
        table.copy_shortcut.setContext(QtCore.Qt.WidgetWithChildrenShortcut)
        table.copy_shortcut.activated.connect(lambda table=table: self._copy_pore_structure_selection(table))
        return table

    def _sort_analysis_results(self, column: int) -> None:
        if not 0 < column < len(ANALYSIS_HEADERS):
            return
        self.analysis_result_table.clearSelection()
        if column == self.analysis_sort_column:
            self.analysis_sort_ascending = not self.analysis_sort_ascending
        else:
            self.analysis_sort_column = int(column)
            self.analysis_sort_ascending = True
        values = {
            id(result): analysis_values(result, self.segment_metrics.get(id(result)), self._entered_skeletal_density(result))[column - 1][0]
            for result in self.results
        }
        self._sort_samples(lambda result: values.get(id(result), float("nan")), self.analysis_sort_ascending)

    def _sort_pore_structure_summary(self, column: int) -> None:
        if column == 0:
            return
        self.pore_structure_summary_table.clearSelection()
        if column == self.pore_structure_sort_column:
            self.pore_structure_sort_ascending = not self.pore_structure_sort_ascending
        else:
            self.pore_structure_sort_column = int(column)
            self.pore_structure_sort_ascending = True
        attribute_by_column = {
            4: "permeability_md",
            5: "threshold_pressure_psia",
            6: "characteristic_length_nm",
            7: "conductivity_formation_factor",
            8: "tortuosity_factor",
            9: "tortuosity",
            10: "interparticle_pressure_limit_psia",
            11: "interparticle_porosity_percent",
            12: "intraparticle_porosity_percent",
        }
        calculated_attribute = {1: "total_pore_area", 2: "bulk_density", 3: "apparent_density"}.get(column)
        if calculated_attribute is not None:
            values = {
                id(result): float(getattr(summary_metrics(result), calculated_attribute))
                for result in self.results
            }
            self._sort_samples(
                lambda result: values.get(id(result), float("nan")),
                self.pore_structure_sort_ascending,
            )
            return
        attribute = attribute_by_column.get(column)
        if attribute is None:
            return
        values = {
            id(result): float(getattr(analysis, attribute, float("nan")))
            for result, analysis in zip(self.results, self.pore_structure_results)
        }
        self._sort_samples(
            lambda result: values.get(id(result), float("nan")),
            self.pore_structure_sort_ascending,
        )

    def _show_pore_structure_copy_menu(self, position: QtCore.QPoint, table=None) -> None:
        table = table or self.pore_structure_summary_table
        selected = table.selectedIndexes()
        if not selected:
            return
        menu = QtWidgets.QMenu(table)
        menu.setStyleSheet("""
            QMenu {
                background: #ffffff;
                border: 1px solid #d1d5db;
                padding: 3px;
            }
            QMenu::item {
                color: #111827;
                background: transparent;
                padding: 6px 12px;
                margin: 0;
            }
            QMenu::item:selected { background: #e0ecff; }
            QMenu::indicator { width: 0; height: 0; }
        """)
        action = menu.addAction(tr("复制"))
        global_position = table.viewport().mapToGlobal(position)
        chosen = menu.exec_(global_position) if hasattr(menu, "exec_") else menu.exec(global_position)
        if chosen == action:
            self._copy_pore_structure_selection(table)

    def _copy_pore_structure_selection(self, table=None) -> None:
        table = table or self.pore_structure_summary_table
        selected = table.selectedIndexes()
        if not selected:
            return
        rows = {index.row() for index in selected}
        controller = next(c for c in self.result_table_controllers if c.table is table)
        rows = controller.rows_with_group_headings(rows)
        columns = sorted({0} | {index.column() for index in selected})
        selected_pairs = {(index.row(), index.column()) for index in selected}
        header = [table.horizontalHeaderItem(column).text() for column in columns]
        lines = ["\t".join(header)]
        for row in rows:
            values = []
            for column in columns:
                item = table.item(row, column)
                included = column == 0 or (row, column) in selected_pairs
                values.append(item.text() if item is not None and included else "")
            lines.append("\t".join(values))
        QtWidgets.QApplication.clipboard().setText("\n".join(lines))
        name = getattr(table, "copy_name", tr("孔结构"))
        self.statusBar().showMessage(tr("已复制所选{0}数据（含列名和样品名）", name), 2200)

    # ------------------------------------------------------------------
    # 孔径分布：分支与显示模式
    # ------------------------------------------------------------------
    def _build_distribution_upper(self) -> QtWidgets.QWidget:
        """The distribution plot with its option bar on the left, like the pore-structure page."""
        panel = QtWidgets.QWidget()
        panel.setMinimumWidth(220)
        panel.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        self.distribution_option_panel = panel
        panel_layout = QtWidgets.QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 10, 10, 10)
        panel_layout.setSpacing(8)

        branch_group = QtWidgets.QGroupBox(tr("显示曲线"))
        branch_layout = QtWidgets.QVBoxLayout(branch_group)
        self.distribution_intrusion_check = QtWidgets.QCheckBox(tr("进汞"))
        self.distribution_extrusion_check = QtWidgets.QCheckBox(tr("退汞"))
        self.distribution_intrusion_check.setChecked(True)
        self.distribution_intrusion_check.setToolTip(tr("显示当前样品进汞段的孔径分布（实线、圆点）。"))
        self.distribution_extrusion_check.setToolTip(
            tr("显示当前样品退汞段的孔径分布（虚线、三角）；没有退汞数据的样品不会画出曲线。"))
        for check in (self.distribution_intrusion_check, self.distribution_extrusion_check):
            check.stateChanged.connect(self._on_distribution_branch_changed)
            branch_layout.addWidget(check)
        panel_layout.addWidget(branch_group)

        display_group = QtWidgets.QGroupBox(tr("显示模式"))
        display_layout = QtWidgets.QFormLayout(display_group)
        self.distribution_y_combo = QtWidgets.QComboBox()
        for key, label in DISTRIBUTION_Y_MODES.items():
            self.distribution_y_combo.addItem(tr(label), key)
        self.distribution_y_combo.setToolTip(tr("切换孔径分布图的纵坐标：dV/dlogD、dV/dD 或 dV/dP。"))
        self.distribution_x_combo = QtWidgets.QComboBox()
        for key, label in DISTRIBUTION_X_MODES.items():
            self.distribution_x_combo.addItem(tr(label), key)
        self.distribution_x_combo.setToolTip(
            tr("切换孔径分布图的横坐标。按压力显示时，蓝色选区只在下方的压力 - 累计孔体积图上显示。"))
        for combo in (self.distribution_y_combo, self.distribution_x_combo):
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            combo.currentIndexChanged.connect(self._on_distribution_display_mode_changed)
        display_layout.addRow(tr("纵坐标"), self.distribution_y_combo)
        display_layout.addRow(tr("横坐标"), self.distribution_x_combo)
        panel_layout.addWidget(display_group)

        smoothing_group = QtWidgets.QGroupBox(tr("平滑方式"))
        smoothing_layout = QtWidgets.QVBoxLayout(smoothing_group)
        self.prm_smoothing_combo = QtWidgets.QComboBox()
        self.prm_smoothing_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        for key, label in PRM_SMOOTHING_MODES.items():
            self.prm_smoothing_combo.addItem(tr(label), key)
        self.prm_smoothing_combo.setToolTip(
            tr("当前样品的平滑方式。SMP 文件固定使用 MicroActive 平滑；康塔 PRM 文件默认使用 "
            "PoroWin 11 点滑动平均，可在这里切换。\n"
            "MicroActive 平滑：与 SMP 样品同一算法，便于互相比较。\n"
            "PoroWin 11 点滑动平均：压力、累计体积和孔径分布都按康塔 PoroWin 的方法计算，"
            "结果与康塔软件一致；数据表、选区孔容和孔结构结果随之变化。"))
        self.prm_smoothing_combo.currentIndexChanged.connect(self._on_prm_smoothing_changed)
        smoothing_layout.addWidget(self.prm_smoothing_combo)
        panel_layout.addWidget(smoothing_group)

        self.distribution_default_button = QtWidgets.QPushButton(tr("默认"))
        self.distribution_default_button.setToolTip(tr("当前样品恢复为只显示进汞曲线，平滑方式恢复为该文件格式的默认值"))
        self.distribution_default_button.clicked.connect(self.reset_distribution_branches)
        self.distribution_apply_all_button = QtWidgets.QPushButton(tr("全部应用"))
        self.distribution_apply_all_button.setToolTip(tr("把当前样品的进汞/退汞勾选应用到所有样品；当前样品是 PRM 文件时，它的平滑方式也应用到所有 PRM 样品"))
        self.distribution_apply_all_button.clicked.connect(self.apply_distribution_branches_to_all)
        self.distribution_all_default_button = QtWidgets.QPushButton(tr("全部默认"))
        self.distribution_all_default_button.setToolTip(tr("所有样品恢复为只显示进汞曲线，平滑方式恢复为各自文件格式的默认值"))
        self.distribution_all_default_button.clicked.connect(self.reset_all_distribution_branches)
        button_row = QtWidgets.QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(6)
        for button in (self.distribution_default_button, self.distribution_apply_all_button,
                       self.distribution_all_default_button):
            button_row.addWidget(button)
        panel_layout.addLayout(button_row)
        panel_layout.addStretch(1)

        upper = QtWidgets.QWidget()
        upper_layout = QtWidgets.QHBoxLayout(upper)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        upper_layout.setSpacing(0)
        upper_layout.addWidget(panel)
        self.distribution_option_toggle = QtWidgets.QToolButton()
        self.distribution_option_toggle.setText("◀")
        self.distribution_option_toggle.setFixedWidth(22)
        self.distribution_option_toggle.setToolTip(tr("隐藏选项栏"))
        self.distribution_option_toggle.clicked.connect(self._toggle_distribution_option_panel)
        upper_layout.addWidget(self.distribution_option_toggle, 0, QtCore.Qt.AlignTop)
        upper_layout.addWidget(self.distribution_plot, 1)
        return upper

    def _toggle_distribution_option_panel(self) -> None:
        visible = not self.distribution_option_panel.isVisible()
        self.distribution_option_panel.setVisible(visible)
        self.distribution_option_toggle.setText("◀" if visible else "▶")
        self.distribution_option_toggle.setToolTip(tr("隐藏选项栏") if visible else tr("显示选项栏"))

    def _distribution_branches_for(self, result) -> tuple[bool, bool]:
        return self.distribution_branches.get(id(result), (True, False))

    def _plot_distribution(self) -> None:
        self.distribution_curve_data = plot_distribution_multi(
            self.distribution_plot,
            self.results,
            self.visible_results,
            self.sample_colors,
            branches=[self._distribution_branches_for(result) for result in self.results],
            y_mode=self.distribution_y_mode,
            x_mode=self.distribution_x_mode,
        )

    def _redraw_distribution(self) -> None:
        """Redraw only the distribution plot and put the selection back on it."""
        self._remove_distribution_selection_items()
        self._plot_distribution()
        if self.results:
            self._add_distribution_selection_items()
        self._apply_active_sample_curve_selection()
        self.update_metrics()

    def _load_distribution_controls(self) -> None:
        result = self.results[self.active_index] if 0 <= self.active_index < len(self.results) else None
        intrusion, extrusion = self._distribution_branches_for(result) if result is not None else (True, False)
        self._updating_distribution_controls = True
        try:
            self.distribution_intrusion_check.setChecked(intrusion)
            self.distribution_extrusion_check.setChecked(extrusion)
        finally:
            self._updating_distribution_controls = False
        self._load_prm_smoothing_control(result)

    @staticmethod
    def _is_prm(result) -> bool:
        return getattr(getattr(result, "raw_smp", None), "source_format", "") == "prm"

    def _load_prm_smoothing_control(self, result) -> None:
        """Show the active sample's smoothing; an SMP sample is MicroActive with PoroWin greyed out."""
        combo = self.prm_smoothing_combo
        is_prm = self._is_prm(result)
        combo.model().item(combo.findData("porowin")).setEnabled(is_prm or result is None)
        combo.blockSignals(True)
        combo.setCurrentIndex(combo.findData(result.raw_smp.derivative_smoothing if is_prm else "microactive"))
        combo.blockSignals(False)

    def _set_prm_smoothing(self, indexes, mode: str) -> None:
        """Recalculate the PRM samples among ``indexes`` whose smoothing differs from ``mode``."""
        failures = []
        changed = 0
        for index in indexes:
            result = self.results[index]
            raw = result.raw_smp
            if not self._is_prm(result) or raw.derivative_smoothing == mode:
                continue
            previous = raw.derivative_smoothing
            raw.derivative_smoothing = mode
            try:
                updated = self._calculate_sample_with_parameters(
                    index,
                    float(result.metadata.get("adv_contact_angle_deg")),
                    float(result.metadata.get("surface_tension_dynes_cm")),
                )
            except Exception as exc:
                raw.derivative_smoothing = previous
                failures.append(f"{result.sample_name}: {exc}")
                continue
            self._replace_sample_result(index, updated)
            changed += 1
        if changed:
            self._refresh_visibility_dependent_ui()
        self._load_distribution_controls()
        if failures:
            self.statusBar().showMessage(tr("部分 PRM 样品未能重新计算：") + tr("；").join(failures), 8000)
        elif changed:
            self.statusBar().showMessage(
                tr("平滑方式：{0}（{1} 个 PRM 样品）", tr(PRM_SMOOTHING_MODES[mode]), changed), 5000)

    def _set_distribution_branches(self, results, branches: tuple[bool, bool]) -> None:
        for result in results:
            if branches == (True, False):
                self.distribution_branches.pop(id(result), None)
            else:
                self.distribution_branches[id(result)] = branches
        self._load_distribution_controls()
        self._redraw_distribution()

    def _on_distribution_branch_changed(self, _state=None) -> None:
        if self._updating_distribution_controls or not (0 <= self.active_index < len(self.results)):
            return
        self._set_distribution_branches(
            [self.results[self.active_index]],
            (self.distribution_intrusion_check.isChecked(), self.distribution_extrusion_check.isChecked()),
        )

    def reset_distribution_branches(self) -> None:
        if 0 <= self.active_index < len(self.results):
            self._set_prm_smoothing([self.active_index], "porowin")
            self._set_distribution_branches([self.results[self.active_index]], (True, False))

    def apply_distribution_branches_to_all(self) -> None:
        if 0 <= self.active_index < len(self.results):
            active = self.results[self.active_index]
            if self._is_prm(active):       # an SMP sample has no smoothing choice to hand on
                self._set_prm_smoothing(range(len(self.results)), active.raw_smp.derivative_smoothing)
            self._set_distribution_branches(
                self.results, self._distribution_branches_for(self.results[self.active_index]))

    def reset_all_distribution_branches(self) -> None:
        self._set_prm_smoothing(range(len(self.results)), "porowin")
        self._set_distribution_branches(self.results, (True, False))

    def _on_distribution_display_mode_changed(self, _index=None) -> None:
        self.distribution_y_mode = self.distribution_y_combo.currentData() or "log"
        self.distribution_x_mode = self.distribution_x_combo.currentData() or "diameter"
        self._redraw_distribution()

    def _on_prm_smoothing_changed(self, _index=None) -> None:
        """The smoothing choice belongs to the active sample (PRM only)."""
        if 0 <= self.active_index < len(self.results):
            self._set_prm_smoothing([self.active_index], self.prm_smoothing_combo.currentData() or "porowin")

    def _build_pore_structure_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        page_layout = QtWidgets.QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        parameter_panel = QtWidgets.QWidget()
        self.pore_parameter_panel = ParameterScrollArea()
        self.pore_parameter_panel.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.pore_parameter_panel.setWidgetResizable(True)
        self.pore_parameter_panel.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Expanding)
        self.pore_parameter_panel.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        panel_layout = QtWidgets.QVBoxLayout(parameter_panel)
        panel_layout.setContentsMargins(10, 10, 10, 10)
        panel_layout.setSpacing(8)

        area_group = QtWidgets.QGroupBox(tr("比表面积"))
        area_layout = QtWidgets.QFormLayout(area_group)
        self.pore_surface_area_mode_combo = QtWidgets.QComboBox()
        self.pore_surface_area_mode_combo.addItems([tr("BET 输入值"), tr("压汞计算值")])
        self.pore_surface_area_mode_combo.setCurrentIndex(1)
        self.pore_surface_area_mode_combo.setToolTip(
            tr("BET 输入值来自气体吸附比表面积；压汞计算值来自圆柱孔模型。该面积主要影响曲折因子。")
        )
        self.pore_surface_area_spin = self._pore_double_spin(0.0, 1.0e7, 4)
        self.pore_surface_area_spin.setToolTip(tr("输入样品的 BET 比表面积；官方界面截图中的示例为 500 m²/g。"))
        self.pore_calculated_surface_area_edit = QtWidgets.QLineEdit("—")
        self.pore_calculated_surface_area_edit.setReadOnly(True)
        self.pore_calculated_surface_area_edit.setToolTip(tr("当前样品由压汞数据计算的比表面积。"))
        area_layout.addRow(tr("来源"), self.pore_surface_area_mode_combo)
        area_layout.addRow("BET", self._pore_input_with_unit(self.pore_surface_area_spin, "m²/g"))
        area_layout.addRow(tr("压汞"), self._pore_input_with_unit(self.pore_calculated_surface_area_edit, "m²/g"))
        panel_layout.addWidget(area_group)

        density_group = QtWidgets.QGroupBox(tr("密度"))
        density_layout = QtWidgets.QFormLayout(density_group)
        self.pore_use_entered_density_check = QtWidgets.QCheckBox(tr("使用输入密度"))
        self.pore_use_entered_density_check.setToolTip(tr("不勾选时，体积密度和骨架密度由当前压汞数据计算。"))
        self.pore_bulk_density_spin = self._pore_double_spin(0.000001, 1000.0, 6)
        self.pore_skeletal_density_spin = self._pore_double_spin(0.000001, 1000.0, 6)
        self.pore_bulk_density_spin.setToolTip(tr("样品包络体积对应的体积密度，用于连通孔隙和渗透率计算。"))
        self.pore_skeletal_density_spin.setToolTip(tr("扣除可进入孔体积后的骨架/真密度；随结果显示和导出。曲折度按原厂报告反推的公式计算，只用到体积密度。"))
        density_layout.addRow(self.pore_use_entered_density_check)
        density_layout.addRow(tr("体积密度"), self._pore_input_with_unit(self.pore_bulk_density_spin, "g/mL"))
        density_layout.addRow(tr("骨架密度"), self._pore_input_with_unit(self.pore_skeletal_density_spin, "g/mL"))
        panel_layout.addWidget(density_group)

        transport_group = QtWidgets.QGroupBox(tr("传输参数"))
        transport_layout = QtWidgets.QFormLayout(transport_group)
        self.pore_use_entered_conductivity_check = QtWidgets.QCheckBox(tr("使用输入传导形成因子"))
        self.pore_use_entered_conductivity_check.setToolTip(
            tr("勾选后直接用输入值计算渗透率；不勾选时由 Katz–Thompson 的最大传导长度计算。")
        )
        self.pore_conductivity_spin = self._pore_double_spin(0.0, 1.0e6, 6)
        self.pore_permeability_constant_spin = self._pore_double_spin(0.000000001, 1.0e6, 6)
        self.pore_shape_exponent_spin = self._pore_double_spin(-0.99, 100.0, 3)
        self.pore_conductivity_spin.setToolTip(tr("孔隙介质电导率与孔内流体电导率之比 σ/σ₀。"))
        self.pore_permeability_constant_spin.setToolTip(tr("Katz–Thompson 常数 C，官方默认 1/226 ≈ 0.00442。"))
        self.pore_shape_exponent_spin.setToolTip(tr("Carniglia 孔形指数 ε；圆柱孔默认取 1。"))
        transport_layout.addRow(self.pore_use_entered_conductivity_check)
        transport_layout.addRow(i18n.trc("sidebar", "传导形成因子"), self.pore_conductivity_spin)
        transport_layout.addRow(tr("渗透率常数"), self.pore_permeability_constant_spin)
        transport_layout.addRow(tr("孔形指数"), self.pore_shape_exponent_spin)
        panel_layout.addWidget(transport_group)

        porosity_group = QtWidgets.QGroupBox(tr("孔隙率拆分"))
        porosity_layout = QtWidgets.QFormLayout(porosity_group)
        self.pore_interparticle_limit_spin = self._pore_double_spin(0.0001, 1.0e6, 2)
        self.pore_interparticle_limit_spin.setToolTip(
            tr("低于该压力的进汞量计为颗粒之间的空隙（粒间孔隙率），其余计为颗粒内部的孔（颗粒内孔隙率）；"
            "两者都以体积密度对应的样品体积为基准，按整条进汞曲线计算，不随蓝色选区变化。默认 50 psia。")
        )
        porosity_layout.addRow(tr("填充压力界限"), self._pore_input_with_unit(self.pore_interparticle_limit_spin, "psia"))
        panel_layout.addWidget(porosity_group)
        for form in (area_layout, density_layout, transport_layout, porosity_layout):
            form.setRowWrapPolicy(QtWidgets.QFormLayout.DontWrapRows)
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        panel_layout.addStretch(1)

        upper = QtWidgets.QWidget()
        upper_layout = QtWidgets.QHBoxLayout(upper)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        upper_layout.setSpacing(0)
        self.pore_parameter_panel.setWidget(parameter_panel)
        upper_layout.addWidget(self.pore_parameter_panel)
        self.pore_parameter_toggle = QtWidgets.QToolButton()
        self.pore_parameter_toggle.setText("◀")
        self.pore_parameter_toggle.setFixedWidth(22)
        self.pore_parameter_toggle.setToolTip(tr("隐藏参数栏"))
        self.pore_parameter_toggle.clicked.connect(self._toggle_pore_parameter_panel)
        upper_layout.addWidget(self.pore_parameter_toggle, 0, QtCore.Qt.AlignTop)
        upper_layout.addWidget(self.pore_structure_percent_plot, 1)
        upper.setMinimumHeight(0)
        self.pore_structure_percent_plot.setMinimumHeight(0)
        self.pore_structure_pressure_plot.setMinimumHeight(0)

        self.pore_structure_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.pore_structure_splitter.addWidget(upper)
        self.pore_structure_splitter.addWidget(self.pore_structure_pressure_plot)
        self.pore_structure_splitter.setChildrenCollapsible(True)
        self.pore_structure_splitter.setHandleWidth(8)
        self.pore_structure_splitter.setStretchFactor(0, 3)
        self.pore_structure_splitter.setStretchFactor(1, 2)
        self.pore_structure_splitter.setSizes([456, 304])
        self.pore_structure_splitter.setStyleSheet(self.plot_splitter.styleSheet())
        page_layout.addWidget(self.pore_structure_splitter, 1)

        for control in (
            self.pore_surface_area_mode_combo,
            self.pore_use_entered_density_check,
            self.pore_use_entered_conductivity_check,
        ):
            if isinstance(control, QtWidgets.QComboBox):
                control.currentIndexChanged.connect(self._on_pore_structure_controls_changed)
            else:
                control.stateChanged.connect(self._on_pore_structure_controls_changed)
        for control in (
            self.pore_surface_area_spin,
            self.pore_bulk_density_spin,
            self.pore_skeletal_density_spin,
            self.pore_conductivity_spin,
            self.pore_permeability_constant_spin,
            self.pore_shape_exponent_spin,
            self.pore_interparticle_limit_spin,
        ):
            control.valueChanged.connect(self._on_pore_structure_controls_changed)
        self._update_pore_structure_control_states()
        return page

    @staticmethod
    def _pore_input_with_unit(control: QtWidgets.QWidget, unit: str) -> QtWidgets.QWidget:
        field = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(field)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        if isinstance(control, QtWidgets.QLineEdit):
            control.setMinimumWidth(control.fontMetrics().horizontalAdvance("00000000.0000") + 12)
        control.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        label = QtWidgets.QLabel(unit)
        label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        layout.addWidget(control, 1)
        layout.addWidget(label)
        return field

    @staticmethod
    def _pore_double_spin(
        minimum: float,
        maximum: float,
        decimals: int,
        suffix: str = "",
    ) -> QtWidgets.QDoubleSpinBox:
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setDecimals(decimals)
        spin.setKeyboardTracking(False)
        spin.setSuffix(suffix)
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setMinimumWidth(spin.sizeHint().width())
        return spin

    def _toggle_pore_parameter_panel(self) -> None:
        visible = not self.pore_parameter_panel.isVisible()
        self.pore_parameter_panel.setVisible(visible)
        self.pore_parameter_toggle.setText("◀" if visible else "▶")
        self.pore_parameter_toggle.setToolTip(tr("隐藏参数栏") if visible else tr("显示参数栏"))

    def _show_empty_metric_table(self) -> None:
        table = self._make_metric_table()
        table.setRowCount(0)
        self.metrics_stack.addWidget(table)

    def _pore_options_for_result(self, result):
        key = id(result)
        options = self.pore_structure_options.get(key)
        if options is None:
            options = default_pore_structure_options(result)
            self.pore_structure_options[key] = options
        return options

    def _entered_skeletal_density(self, result) -> float | None:
        """The skeletal density typed on the pore-structure page, if it is in use."""
        options = self.pore_structure_options.get(id(result))
        if options is None or not options.use_entered_density or not options.skeletal_density_gmL:
            return None
        return float(options.skeletal_density_gmL)

    def _load_pore_structure_controls(self, index: int) -> None:
        if not (0 <= index < len(self.results)):
            self.pore_calculated_surface_area_edit.setText("—")
            return
        options = self._pore_options_for_result(self.results[index])
        summary = summary_metrics(self.results[index])
        self._show_pore_calculated_surface_area(summary.total_pore_area)
        calculated_bulk = summary.bulk_density
        calculated_skeletal = summary.apparent_density
        self._updating_pore_structure_controls = True
        try:
            self.pore_surface_area_mode_combo.setCurrentIndex(1 if options.use_calculated_surface_area else 0)
            self.pore_surface_area_spin.setValue(max(0.0, float(options.surface_area_m2g or 0.0)))
            self.pore_use_entered_density_check.setChecked(options.use_entered_density)
            bulk = options.bulk_density_gmL if options.use_entered_density else calculated_bulk
            skeletal = options.skeletal_density_gmL if options.use_entered_density else calculated_skeletal
            if np.isfinite(float(bulk or 0.0)) and float(bulk or 0.0) > 0:
                self.pore_bulk_density_spin.setValue(float(bulk))
            if np.isfinite(float(skeletal or 0.0)) and float(skeletal or 0.0) > 0:
                self.pore_skeletal_density_spin.setValue(float(skeletal))
            self.pore_use_entered_conductivity_check.setChecked(options.use_entered_conductivity_factor)
            self.pore_conductivity_spin.setValue(max(0.0, float(options.conductivity_formation_factor)))
            self.pore_permeability_constant_spin.setValue(max(1e-9, float(options.permeability_constant)))
            self.pore_shape_exponent_spin.setValue(float(options.pore_shape_exponent))
            self.pore_interparticle_limit_spin.setValue(float(options.interparticle_pressure_limit_psia))
        finally:
            self._updating_pore_structure_controls = False
        self._update_pore_structure_control_states()

    def _show_pore_calculated_surface_area(self, value: float) -> None:
        self.pore_calculated_surface_area_edit.setText(
            f"{value:.4f}" if np.isfinite(value) else "—"
        )

    def _update_pore_structure_control_states(self) -> None:
        calculated_area = self.pore_surface_area_mode_combo.currentIndex() == 1
        self.pore_surface_area_spin.setEnabled(not calculated_area)
        entered_density = self.pore_use_entered_density_check.isChecked()
        self.pore_bulk_density_spin.setEnabled(entered_density)
        self.pore_skeletal_density_spin.setEnabled(entered_density)
        # Match disabled density-field colors without disabling selection/copy.
        density_palette = self.pore_bulk_density_spin.lineEdit().palette()
        area_palette = self.pore_calculated_surface_area_edit.palette()
        for group in (QtGui.QPalette.Active, QtGui.QPalette.Inactive, QtGui.QPalette.Disabled):
            for role in (QtGui.QPalette.Base, QtGui.QPalette.Text):
                area_palette.setBrush(group, role, density_palette.brush(QtGui.QPalette.Disabled, role))
        self.pore_calculated_surface_area_edit.setPalette(area_palette)
        self.pore_conductivity_spin.setEnabled(self.pore_use_entered_conductivity_check.isChecked())

    def _on_pore_structure_controls_changed(self, _value=None) -> None:
        if self._updating_pore_structure_controls:
            return
        index = self.active_index
        if not (0 <= index < len(self.results)):
            return
        self._update_pore_structure_control_states()
        previous = self._pore_options_for_result(self.results[index])
        options = replace(
            previous,
            surface_area_m2g=float(self.pore_surface_area_spin.value()),
            use_calculated_surface_area=self.pore_surface_area_mode_combo.currentIndex() == 1,
            use_entered_density=self.pore_use_entered_density_check.isChecked(),
            bulk_density_gmL=float(self.pore_bulk_density_spin.value()),
            skeletal_density_gmL=float(self.pore_skeletal_density_spin.value()),
            use_entered_conductivity_factor=self.pore_use_entered_conductivity_check.isChecked(),
            conductivity_formation_factor=float(self.pore_conductivity_spin.value()),
            permeability_constant=float(self.pore_permeability_constant_spin.value()),
            pore_shape_exponent=float(self.pore_shape_exponent_spin.value()),
            interparticle_pressure_limit_psia=float(self.pore_interparticle_limit_spin.value()),
            use_entered_threshold_pressure=False,
            threshold_pressure_psia=None,
        )
        self.pore_structure_options[id(self.results[index])] = options
        self.update_pore_structure()

    def on_active_tab_changed(self, index: int) -> None:
        if 0 <= index < len(self.results):
            self.active_index = index
            self.result = self.results[index]
            self.metrics_stack.setCurrentIndex(index)
            if self.sample_list.currentRow() != index:
                self.sample_list.blockSignals(True)
                self.sample_list.setCurrentCell(index, FILE_COLUMN)
                self.sample_list.blockSignals(False)
            self.update_metrics()
            self.update_mayer_stowe()
            self._load_pore_structure_controls(index)
            self._load_distribution_controls()
            self.update_pore_structure()
            self._apply_active_sample_curve_selection()
            if self._core_is_open():
                self.rock_core_page.highlight_active()
            if self.analysis_tabs.currentWidget() is self.cavity_page:
                self.cavity_page.highlight_active()

    def on_sample_header_clicked(self, section: int) -> None:
        if section == ANGLE_COLUMN:
            self.show_header_info(self.angle_info_title, self.angle_info_text, section)
            return
        if section == TENSION_COLUMN:
            self.show_header_info(self.surface_info_title, self.surface_info_text, section)
            return
        if len(self.results) < 2:
            return
        if section == FILE_COLUMN:
            self.file_name_sort_ascending = not self.file_name_sort_ascending
            self.sort_samples_by_file_name(self.file_name_sort_ascending)
        elif section == TEST_TIME_COLUMN:
            self.test_time_sort_ascending = not self.test_time_sort_ascending
            self.sort_samples_by_test_time(self.test_time_sort_ascending)
        else:
            return
        order = QtCore.Qt.AscendingOrder if (
            self.file_name_sort_ascending if section == FILE_COLUMN else self.test_time_sort_ascending
        ) else QtCore.Qt.DescendingOrder
        for header in (self.sample_list.horizontalHeader(), self.sample_list.frozen_header()):
            header.setSortIndicator(section, order)
            header.setSortIndicatorShown(True)

    def _on_selected_pore_volume_header_clicked(self, section: int) -> None:
        if section != 1 or len(self.results) < 2:
            return
        self.selected_pore_volume_sort_ascending = not self.selected_pore_volume_sort_ascending
        self.sort_samples_by_selected_pore_volume(self.selected_pore_volume_sort_ascending)

    def sort_samples_by_file_name(self, ascending: bool) -> None:
        self._sort_samples(lambda result: _natural_sort_key(self._sample_row_label(result)), ascending)

    def sort_samples_by_test_time(self, ascending: bool) -> None:
        self._sort_samples(lambda result: self._test_time_sort_key(result), ascending)

    def sort_samples_by_selected_pore_volume(self, ascending: bool) -> None:
        self._sort_samples(lambda result: self._selected_pore_volume_sort_key(result), ascending)

    def _sort_samples(self, key_func, ascending: bool) -> None:
        active_result = self.result
        self._expand_sample_colors()
        pairs = []
        for index, result in enumerate(self.results):
            visible = self.visible_results[index] if index < len(self.visible_results) else True
            color = self.sample_colors[index] if index < len(self.sample_colors) else DEFAULT_COLORS[index % len(DEFAULT_COLORS)]
            pairs.append((result, visible, color))
        pairs.sort(key=lambda pair: key_func(pair[0]), reverse=not ascending)
        self.results = [pair[0] for pair in pairs]
        self.visible_results = [pair[1] for pair in pairs]
        self.sample_colors = [pair[2] for pair in pairs] + self.sample_colors[len(pairs):]

        active_index = 0
        for index, result in enumerate(self.results):
            if result is active_result:
                active_index = index
                break
        self.active_index = active_index
        self.result = self.results[active_index] if self.results else None

        self._build_metric_tabs_with_options(active_index=active_index, preserve_column_widths=True)
        self._refresh_visibility_dependent_ui()

    def move_sample_row(self, source_index: int, insert_index: int) -> None:
        if len(self.results) < 2 or not (0 <= source_index < len(self.results)):
            return

        insert_index = max(0, min(int(insert_index), len(self.results)))
        if insert_index in (source_index, source_index + 1):
            return

        active_result = self.result
        self._expand_sample_colors()
        moved_result = self.results.pop(source_index)
        moved_visible = self.visible_results.pop(source_index)
        moved_color = self.sample_colors.pop(source_index) if source_index < len(self.sample_colors) else None

        if insert_index > source_index:
            insert_index -= 1

        self.results.insert(insert_index, moved_result)
        self.visible_results.insert(insert_index, moved_visible)
        if moved_color is not None:
            self.sample_colors.insert(insert_index, moved_color)

        active_index = insert_index
        if active_result is not None:
            for index, result in enumerate(self.results):
                if result is active_result:
                    active_index = index
                    break

        self.active_index = active_index
        self.result = self.results[active_index] if self.results else None
        self._build_metric_tabs_with_options(active_index=active_index, preserve_column_widths=True)
        self._refresh_visibility_dependent_ui()

    def _expand_sample_colors(self) -> None:
        """Keep existing assignments and give every added sample an unused color."""
        if not self.sample_colors:
            self.sample_colors = list(DEFAULT_COLORS)
        self.sample_colors.extend(additional_sample_colors(
            self.sample_colors, len(self.results) - len(self.sample_colors)))

    @staticmethod
    def _test_time_sort_key(result) -> str:
        return str(result.metadata.get("created") or "")

    def _selected_pore_volume_sort_key(self, result) -> float:
        region = self._current_pressure_region()
        if region is None:
            return 0.0
        try:
            metrics = metrics_for_pressure_range(result, region[0], region[1])
            value = float(metrics.pore_volume)
        except Exception:
            return 0.0
        return value if np.isfinite(value) else 0.0

    def on_active_cell_changed(self, current_row: int, current_column: int, previous_row: int, previous_column: int) -> None:
        self.on_active_tab_changed(current_row)

    def _select_sample_from_curve(self, row: int) -> None:
        if row < 0 or row >= len(self.results):
            return
        current_column = self.sample_list.currentColumn()
        if current_column < 0:
            current_column = FILE_COLUMN
        self.sample_list.setCurrentCell(int(row), int(current_column))
        self.sample_list.selectRow(int(row))
        try:
            item = self.sample_list.item(int(row), FILE_COLUMN)
            if item is not None:
                self.sample_list.scrollToItem(item, QtWidgets.QAbstractItemView.PositionAtCenter)
        except Exception:
            pass
        self.statusBar().showMessage(tr("已切换到样品：{0}", self._sample_row_label(self.results[int(row)])), 2200)

    def _sample_hover_plots(self) -> tuple[object, ...]:
        return (
            self.distribution_plot,
            self.pressure_plot,
            self.mayer_stowe_cumulative_plot,
            self.mayer_stowe_incremental_plot,
            self.mayer_pressure_plot,
            self.pore_structure_percent_plot,
            self.pore_structure_pressure_plot,
            self.fractal_plot,
            self.fractal_pressure_plot,
            self.rock_core_page.plot,
            self.rock_core_page.pressure_plot,
            self.rock_core_page.stat_plot,
            self.cavity_page.plot,
            self.cavity_page.pressure_plot,
        )

    def _apply_active_sample_curve_selection(self) -> None:
        sample_index = self.active_index if 0 <= self.active_index < len(self.results) else None
        set_sample_curve_selected_plots(sample_index, *self._sample_hover_plots())
        if 0 <= self._hovered_sample_row < len(self.results):
            set_sample_curve_hover_plots(self._hovered_sample_row, *self._sample_hover_plots())

    def _on_sample_table_row_hovered(self, row: int) -> None:
        sample_index = int(row) if 0 <= int(row) < len(self.results) else None
        self._set_hovered_sample_row(sample_index)
        set_sample_curve_hover_plots(sample_index, *self._sample_hover_plots())

    def _set_hovered_sample_row(self, row: int | None) -> None:
        target = int(row) if row is not None and 0 <= int(row) < len(self.results) else -1
        if target == self._hovered_sample_row:
            return
        previous = self._hovered_sample_row
        self._hovered_sample_row = target
        self._apply_sample_row_hover(previous, False)
        self._apply_sample_row_hover(target, True)

    def _apply_sample_row_hover(self, row: int, hovered: bool) -> None:
        if row < 0 or row >= self.sample_list.rowCount():
            return

        was_updating = self._updating_sample_checks
        self._updating_sample_checks = True
        try:
            for table, columns in (
                (self.sample_list, range(1, self.sample_list.columnCount())),
                (self.selected_pore_volume_table, range(self.selected_pore_volume_table.columnCount())),
                (self.pore_structure_summary_table, ()),
                (self.analysis_result_table, ()),
                (self.fractal_summary_table, ()),
                (self.rock_core_page.table, ()),
            ):
                previous_block = table.blockSignals(True)
                try:
                    controller = next(
                        (c for c in self.result_table_controllers if c.table is table), None)
                    items = (
                        controller.sample_items(row) if controller is not None
                        else [table.item(row, column) for column in columns]
                    )
                    for item in items:
                        if item is not None:
                            self._set_sample_item_hover(item, hovered)
                finally:
                    table.blockSignals(previous_block)
                table.viewport().update()
                table.horizontalHeader().viewport().update()
                if hasattr(table, "_frozen_table"):
                    table._frozen_table.viewport().update()
                    table._frozen_table.horizontalHeader().viewport().update()
        finally:
            self._updating_sample_checks = was_updating

    @staticmethod
    def _set_sample_item_hover(item, hovered: bool) -> None:
        if hovered:
            if not isinstance(item.data(HOVER_BASE_FONT_ROLE), QtGui.QFont):
                item.setData(HOVER_BASE_FONT_ROLE, QtGui.QFont(item.font()))
            if not isinstance(item.data(HOVER_BASE_FOREGROUND_ROLE), QtGui.QBrush):
                item.setData(HOVER_BASE_FOREGROUND_ROLE, QtGui.QBrush(item.foreground()))
            font = QtGui.QFont(item.font())
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QtGui.QBrush(QtGui.QColor("#111827")))
        else:
            base_font = item.data(HOVER_BASE_FONT_ROLE)
            base_foreground = item.data(HOVER_BASE_FOREGROUND_ROLE)
            if isinstance(base_font, QtGui.QFont):
                item.setFont(QtGui.QFont(base_font))
                item.setData(HOVER_BASE_FONT_ROLE, None)
            if isinstance(base_foreground, QtGui.QBrush):
                item.setForeground(QtGui.QBrush(base_foreground))
                item.setData(HOVER_BASE_FOREGROUND_ROLE, None)

    def on_sample_item_clicked(self, item: QtWidgets.QTableWidgetItem) -> None:
        if item.column() in (ANGLE_COLUMN, TENSION_COLUMN):
            row = item.row()
            column = item.column()
            QtCore.QTimer.singleShot(0, lambda: self._begin_sample_parameter_edit(row, column))

    def _begin_sample_parameter_edit(self, row: int, column: int) -> None:
        item = self.sample_list.item(row, column)
        if item is not None and column in (ANGLE_COLUMN, TENSION_COLUMN):
            self.sample_list.setCurrentItem(item)
            self.sample_list.editItem(item)
            QtCore.QTimer.singleShot(0, self._clear_parameter_editor_selection)
            QtCore.QTimer.singleShot(5, self._clear_parameter_editor_selection)

    @staticmethod
    def _clear_parameter_editor_selection() -> None:
        editor = QtWidgets.QApplication.focusWidget()
        if isinstance(editor, QtWidgets.QDoubleSpinBox):
            editor.lineEdit().deselect()

    def on_sample_item_changed(self, item: QtWidgets.QTableWidgetItem) -> None:
        if self._updating_sample_checks:
            return
        index = item.row()
        if item.column() == VISIBLE_COLUMN:
            checked = _check_state_value(item.checkState()) == _check_state_value(QtCore.Qt.Checked)
            self.on_visibility_changed(index, checked)

    def on_visibility_changed(self, index: int, checked: bool) -> None:
        if not (0 <= index < len(self.visible_results)):
            return
        self.visible_results[index] = checked
        self._sync_select_all_state()
        self._refresh_visibility_dependent_ui()

    def on_sample_parameter_changed(self, index: int, column: int) -> None:
        if not (0 <= index < len(self.results)):
            return

        try:
            theta = self._parameter_value_from_cell(index, ANGLE_COLUMN)
            gamma = self._parameter_value_from_cell(index, TENSION_COLUMN)
        except ValueError as exc:
            self._restore_parameter_cells(index)
            self.statusBar().showMessage(str(exc), 5000)
            return

        self._apply_sample_parameters(index, theta, gamma)

    def on_sample_parameter_committed(self, index: int, column: int, value: float) -> None:
        if not (0 <= index < len(self.results)) or column not in (ANGLE_COLUMN, TENSION_COLUMN):
            return
        metadata = self.results[index].metadata
        theta = float(value) if column == ANGLE_COLUMN else float(metadata.get("adv_contact_angle_deg"))
        gamma = float(value) if column == TENSION_COLUMN else float(metadata.get("surface_tension_dynes_cm"))
        self._apply_sample_parameters(index, theta, gamma)

    def _calculate_sample_with_parameters(self, index: int, theta: float, gamma: float):
        self._validate_calculation_parameters(theta, gamma)

        raw_smp = self.results[index].raw_smp
        if raw_smp is None:
            raise ValueError(tr("无法重新计算：原始数据不可用。"))

        theta_override = None if np.isclose(theta, raw_smp.adv_contact_angle_deg) else theta
        gamma_override = None if np.isclose(gamma, raw_smp.surface_tension_dynes_cm) else gamma

        return calculate_microactive(
            raw_smp,
            adv_contact_angle_deg=theta_override,
            surface_tension_dynes_cm=gamma_override,
        )

    def _replace_sample_result(self, index: int, updated) -> None:
        previous_result = self.results[index]
        updated.core_inputs = previous_result.core_inputs
        previous_pore_options = self.pore_structure_options.pop(id(previous_result), None)
        self.results[index] = updated
        if previous_pore_options is not None:
            self.pore_structure_options[id(updated)] = previous_pore_options
        previous_branches = self.distribution_branches.pop(id(previous_result), None)
        if previous_branches is not None:
            self.distribution_branches[id(updated)] = previous_branches
        if index == self.active_index:
            self.result = updated

    def _apply_sample_parameters(self, index: int, theta: float, gamma: float) -> None:
        if not (0 <= index < len(self.results)):
            return

        try:
            updated = self._calculate_sample_with_parameters(index, theta, gamma)
        except Exception as exc:
            self._restore_parameter_cells(index)
            self.statusBar().showMessage(tr("重新计算失败：{0}", exc), 5000)
            return

        self._replace_sample_result(index, updated)
        self._restore_parameter_cells(index)
        self._refresh_visibility_dependent_ui()

    def apply_sample_parameter_to_all(self, source_index: int, column: int) -> None:
        if not (0 <= source_index < len(self.results)) or column not in (ANGLE_COLUMN, TENSION_COLUMN):
            return

        source_metadata = self.results[source_index].metadata
        value_key = "adv_contact_angle_deg" if column == ANGLE_COLUMN else "surface_tension_dynes_cm"
        target_value = float(source_metadata.get(value_key))
        updated_results = []
        try:
            for index, result in enumerate(self.results):
                theta = target_value if column == ANGLE_COLUMN else float(result.metadata.get("adv_contact_angle_deg"))
                gamma = target_value if column == TENSION_COLUMN else float(result.metadata.get("surface_tension_dynes_cm"))
                updated_results.append(self._calculate_sample_with_parameters(index, theta, gamma))
        except Exception as exc:
            self.statusBar().showMessage(tr("应用到全部样品失败：{0}", exc), 5000)
            return

        for index, updated in enumerate(updated_results):
            self._replace_sample_result(index, updated)
            self._restore_parameter_cells(index)
        self._refresh_visibility_dependent_ui()
        label = tr("接触角") if column == ANGLE_COLUMN else tr("表面张力")
        self.statusBar().showMessage(tr("已将{0}应用到全部 {1} 个样品。", label, len(updated_results)), 5000)

    def _parameter_value_from_cell(self, row: int, column: int) -> float:
        item = self.sample_list.item(row, column)
        if item is None:
            raise ValueError(tr("缺少计算参数。"))
        return self._parse_parameter_text(item.text())

    @staticmethod
    def _parse_parameter_text(text: str) -> float:
        normalized = (
            str(text)
            .strip()
            .lower()
            .replace(",", "")
            .replace("°", "")
            .replace("degrees", "")
            .replace("degree", "")
            .replace("deg", "")
            .replace("dynes/cm", "")
            .replace("dyne/cm", "")
        )
        if not normalized:
            raise ValueError(tr("计算参数不能为空。"))
        try:
            return float(normalized)
        except ValueError as exc:
            raise ValueError(tr("计算参数必须是数字。")) from exc

    @staticmethod
    def _validate_calculation_parameters(theta: float, gamma: float) -> None:
        if not 90.0 < theta < 180.0:
            raise ValueError(tr("进汞接触角必须在 90 到 180 度之间。"))
        if not 100.0 < gamma < 600.0:
            raise ValueError(tr("表面张力必须在 100 到 600 dynes/cm 之间。"))

    def _restore_parameter_cells(self, index: int) -> None:
        if not (0 <= index < len(self.results)):
            return
        result = self.results[index]
        self._updating_sample_checks = True
        self._set_parameter_cell(
            index,
            ANGLE_COLUMN,
            result.metadata.get("adv_contact_angle_deg"),
            "deg",
            bool(result.metadata.get("adv_contact_angle_is_override")),
        )
        self._set_parameter_cell(
            index,
            TENSION_COLUMN,
            result.metadata.get("surface_tension_dynes_cm"),
            "dynes/cm",
            bool(result.metadata.get("surface_tension_is_override")),
        )
        self._updating_sample_checks = False

    def _set_parameter_cell(self, row: int, column: int, value, suffix: str, is_override: bool) -> None:
        item = self.sample_list.item(row, column)
        if item is None:
            return
        item.setText(self._format_parameter_value(value, ""))
        item.setData(PARAMETER_VALUE_ROLE, value)
        item.setForeground(QtGui.QBrush(QtGui.QColor("#111827" if is_override else "#9ca3af")))

    def on_select_all_changed(self, state: int) -> None:
        if self._updating_sample_checks or not self.visible_results:
            return
        state_value = _check_state_value(state)
        if state_value == _check_state_value(QtCore.Qt.PartiallyChecked):
            return
        checked = state_value == _check_state_value(QtCore.Qt.Checked)
        self.visible_results = [checked] * len(self.visible_results)

        self.sample_list.blockSignals(True)
        for item in self.sample_items:
            item.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)
        self.sample_list.blockSignals(False)

        self._refresh_visibility_dependent_ui()

    def _sync_select_all_state(self) -> None:
        if not self.visible_results:
            state = QtCore.Qt.Unchecked
        elif all(self.visible_results):
            state = QtCore.Qt.Checked
        elif any(self.visible_results):
            state = QtCore.Qt.PartiallyChecked
        else:
            state = QtCore.Qt.Unchecked

        self._updating_sample_checks = True
        self.select_all_check.setEnabled(bool(self.visible_results))
        self.select_all_check.setCheckState(state)
        self._updating_sample_checks = False

    def _refresh_visibility_dependent_ui(self) -> None:
        raw_region = self._current_pressure_region()
        mayer_region = self._current_mayer_pressure_region()
        self._remove_region()
        self._redraw_plots()
        self._add_distribution_selection_items()
        pressure = self._all_pressure_values()
        if pressure.size:
            if raw_region is None:
                raw_region = list(DEFAULT_PRESSURE_REGION)
            if mayer_region is None:
                mayer_region = list(DEFAULT_MAYER_STOWE_PRESSURE_REGION)
            self._add_pressure_region(raw_region, pressure)
            self._add_mayer_pressure_region(mayer_region, pressure)
        self.update_metrics()
        self.update_mayer_stowe()

    def _all_pressure_values(self) -> np.ndarray:
        arrays = [
            result.pressure[np.isfinite(result.pressure)]
            for result in self.results
            if result.pressure.size
        ]
        return np.concatenate(arrays) if arrays else np.array([])

    @staticmethod
    def _default_pressure_region(pressure: np.ndarray) -> list[float]:
        lo = float(np.nanmin(pressure))
        hi = float(np.nanmax(pressure))
        span = hi - lo
        return [lo + span * 0.25, lo + span * 0.55]

    def _default_pressure_region_for_active_result(self, pressure: np.ndarray) -> list[float]:
        return self._clamp_pressure_region(list(DEFAULT_PRESSURE_REGION), pressure)

    def _default_pressure_region_from_diameter_range(self) -> list[float] | None:
        if self.result is None:
            return None
        bounds = self._active_diameter_bounds()
        if bounds is None:
            return None
        default_min, default_max = sorted(DEFAULT_DISTRIBUTION_DIAMETER_REGION)
        bounds_min, bounds_max = sorted((float(bounds[0]), float(bounds[1])))
        diameter_min = max(bounds_min, float(default_min))
        diameter_max = min(bounds_max, float(default_max))
        if not (
            np.isfinite(diameter_min)
            and np.isfinite(diameter_max)
            and diameter_min < diameter_max
        ):
            return None
        return self._pressure_from_diameter_range(self.result, diameter_min, diameter_max)

    def _clamp_pressure_region(self, raw_region: list[float], pressure: np.ndarray) -> list[float]:
        lo = float(np.nanmin(pressure))
        hi = float(np.nanmax(pressure))
        region_lo, region_hi = sorted((float(raw_region[0]), float(raw_region[1])))
        region_lo = max(lo, min(region_lo, hi))
        region_hi = max(lo, min(region_hi, hi))
        if region_lo < region_hi:
            return [region_lo, region_hi]
        return self._default_pressure_region(pressure)

    def _make_selection_region(
        self,
        values,
        bounds=None,
        movable: bool = True,
        *,
        line_color: str = REGION_LINE_COLOR,
        hover_line_color: str = REGION_LINE_HOVER_COLOR,
        fill_color: tuple[int, int, int, int] = REGION_FILL_COLOR,
        hover_fill_color: tuple[int, int, int, int] = REGION_FILL_HOVER_COLOR,
    ):
        region = pg.LinearRegionItem(
            values,
            bounds=bounds,
            movable=movable,
            brush=pg.mkBrush(*fill_color),
            hoverBrush=pg.mkBrush(*hover_fill_color),
            pen=_region_pen(line_color),
            hoverPen=_region_pen(hover_line_color),
            swapMode="block",
        )
        self._style_selection_region(region, line_color=line_color, hover_line_color=hover_line_color)
        return region

    @staticmethod
    def _style_selection_region(
        region,
        *,
        line_color: str = REGION_LINE_COLOR,
        hover_line_color: str = REGION_LINE_HOVER_COLOR,
    ) -> None:
        for line in getattr(region, "lines", []):
            line.setPen(_region_pen(line_color))
            line.setHoverPen(_region_pen(hover_line_color))
            line.setCursor(QtCore.Qt.SizeHorCursor)

    def _add_pressure_region(self, raw_region: list[float], pressure: np.ndarray) -> None:
        self._add_pressure_region_for(raw_region, pressure, mayer=False)

    def _add_mayer_pressure_region(self, raw_region: list[float], pressure: np.ndarray) -> None:
        self._add_pressure_region_for(raw_region, pressure, mayer=True)

    def _add_pressure_region_for(
        self,
        raw_region: list[float],
        pressure: np.ndarray,
        *,
        mayer: bool,
    ) -> None:
        if pressure.size == 0:
            return
        raw_region = self._clamp_pressure_region(raw_region, pressure)
        is_log = self._pressure_log_enabled_for(mayer)
        if mayer:
            self.mayer_pressure_region_is_log = is_log
        else:
            self.pressure_region_is_log = is_log
        region = self._make_selection_region(
            self._pressure_to_region_values_for(raw_region[0], raw_region[1], mayer=mayer),
            bounds=self._pressure_to_region_values_for(
                np.nanmin(pressure),
                np.nanmax(pressure),
                mayer=mayer,
            ),
            movable=True,
        )
        changed_callback = self.on_mayer_pressure_region_changed if mayer else self.on_pressure_region_changed
        label_callback = (
            self._on_mayer_pressure_region_label_changed
            if mayer
            else self._on_pressure_region_label_changed
        )
        finished_callback = (
            self._on_mayer_pressure_region_change_finished
            if mayer
            else self._on_pressure_region_change_finished
        )
        region.sigRegionChanged.connect(changed_callback)
        region.sigRegionChanged.connect(label_callback)
        finished_signal = getattr(region, "sigRegionChangeFinished", None)
        if finished_signal is not None:
            finished_signal.connect(finished_callback)
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        plot.addItem(region, ignoreBounds=True)
        labels = [
            RegionEndpointLabel(
                0,
                self._begin_mayer_pressure_region_endpoint_edit
                if mayer
                else self._begin_pressure_region_endpoint_edit,
                line_color=REGION_LINE_COLOR,
                text_color="#1e3a8a",
            ),
            RegionEndpointLabel(
                1,
                self._begin_mayer_pressure_region_endpoint_edit
                if mayer
                else self._begin_pressure_region_endpoint_edit,
                line_color=REGION_LINE_COLOR,
                text_color="#1e3a8a",
            ),
        ]
        for label in labels:
            label.hide()
            plot.addItem(label, ignoreBounds=True)
        if mayer:
            self.mayer_pressure_region = region
            self.mayer_pressure_region_labels = labels
        else:
            self.region = region
            self.pressure_region_labels = labels
        self._show_pressure_region_labels_for(mayer=mayer, auto_hide=True)

    def _remove_region(self) -> None:
        self._remove_pressure_region_for(mayer=False)
        self._remove_pressure_region_for(mayer=True)
        self._remove_distribution_selection_items()

    def _remove_pressure_region_for(self, *, mayer: bool) -> None:
        region = self.mayer_pressure_region if mayer else self.region
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        timer = self.mayer_pressure_region_label_timer if mayer else self.pressure_region_label_timer
        timer.stop()
        self._hide_pressure_region_editor_for(mayer=mayer)
        if region is not None:
            callbacks = (
                (
                    self.on_mayer_pressure_region_changed,
                    self._on_mayer_pressure_region_label_changed,
                    self._on_mayer_pressure_region_change_finished,
                )
                if mayer
                else (
                    self.on_pressure_region_changed,
                    self._on_pressure_region_label_changed,
                    self._on_pressure_region_change_finished,
                )
            )
            for signal_name, callback in (
                ("sigRegionChanged", callbacks[0]),
                ("sigRegionChanged", callbacks[1]),
                ("sigRegionChangeFinished", callbacks[2]),
            ):
                signal = getattr(region, signal_name, None)
                if signal is not None:
                    try:
                        signal.disconnect(callback)
                    except (RuntimeError, TypeError):
                        pass
            try:
                plot.removeItem(region)
            except RuntimeError:
                pass
        for label in labels:
            try:
                plot.removeItem(label)
            except RuntimeError:
                pass
        if mayer:
            self.mayer_pressure_region = None
            self.mayer_pressure_region_is_log = False
            self.mayer_pressure_region_labels = []
        else:
            self.region = None
            self.pressure_region_is_log = False
            self.pressure_region_labels = []

    def on_pressure_region_changed(self) -> None:
        if self._syncing_region_changes:
            return
        self.queue_metrics_update()

    def on_mayer_pressure_region_changed(self) -> None:
        if self._syncing_region_changes:
            return
        self.queue_mayer_stowe_update()

    def _on_pressure_region_label_changed(self) -> None:
        self._cancel_pressure_region_editor_if_unchanged_for(mayer=False)
        self._show_pressure_region_labels_for(mayer=False, auto_hide=True)

    def _on_mayer_pressure_region_label_changed(self) -> None:
        self._cancel_pressure_region_editor_if_unchanged_for(mayer=True)
        self._show_pressure_region_labels_for(mayer=True, auto_hide=True)

    def _on_pressure_region_change_finished(self) -> None:
        self._show_pressure_region_labels_for(mayer=False, auto_hide=True)

    def _on_mayer_pressure_region_change_finished(self) -> None:
        self._show_pressure_region_labels_for(mayer=True, auto_hide=True)

    def _on_pressure_view_range_changed(self, *_args) -> None:
        if any(self._safe_item_is_visible(label) for label in self.pressure_region_labels):
            self._update_pressure_region_labels_for(mayer=False)

    def _on_mayer_pressure_view_range_changed(self, *_args) -> None:
        if any(self._safe_item_is_visible(label) for label in self.mayer_pressure_region_labels):
            self._update_pressure_region_labels_for(mayer=True)

    def on_pressure_log_changed(self) -> None:
        self._on_pressure_log_changed_for(mayer=False)

    def on_mayer_pressure_log_changed(self) -> None:
        self._on_pressure_log_changed_for(mayer=True)

    def _on_pressure_log_changed_for(self, *, mayer: bool) -> None:
        region = self.mayer_pressure_region if mayer else self.region
        if not self.results or region is None:
            return
        raw_lo, raw_hi = self._region_to_pressure_values_for(*region.getRegion(), mayer=mayer)
        if mayer:
            self.mayer_pressure_region_is_log = self._pressure_log_enabled_for(True)
        else:
            self.pressure_region_is_log = self._pressure_log_enabled_for(False)
        pressure = self._all_pressure_values()
        self._syncing_region_changes = True
        try:
            if pressure.size:
                region.setBounds(
                    self._pressure_to_region_values_for(
                        np.nanmin(pressure),
                        np.nanmax(pressure),
                        mayer=mayer,
                    )
                )
            region.setRegion(self._pressure_to_region_values_for(raw_lo, raw_hi, mayer=mayer))
        finally:
            self._syncing_region_changes = False
        self._show_pressure_region_labels_for(mayer=mayer, auto_hide=True)
        if mayer:
            self.queue_mayer_stowe_update()
        else:
            self.queue_metrics_update()

    def _pressure_log_enabled(self) -> bool:
        return self._pressure_log_enabled_for(False)

    def _pressure_log_enabled_for(self, mayer: bool) -> bool:
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        controls = plot.getPlotItem().ctrl
        return bool(getattr(controls, "logXCheck").isChecked()) if hasattr(controls, "logXCheck") else False

    def _pressure_to_region_values(self, pressure_min: float, pressure_max: float) -> list[float]:
        return self._pressure_to_region_values_for(pressure_min, pressure_max, mayer=False)

    def _mayer_pressure_to_region_values(self, pressure_min: float, pressure_max: float) -> list[float]:
        return self._pressure_to_region_values_for(pressure_min, pressure_max, mayer=True)

    def _pressure_to_region_values_for(
        self,
        pressure_min: float,
        pressure_max: float,
        *,
        mayer: bool,
    ) -> list[float]:
        lo, hi = sorted((float(pressure_min), float(pressure_max)))
        if self._pressure_log_enabled_for(mayer) and lo > 0 and hi > 0:
            return [float(np.log10(lo)), float(np.log10(hi))]
        return [lo, hi]

    def _region_to_pressure_values(self, region_min: float, region_max: float) -> list[float]:
        return self._region_to_pressure_values_for(region_min, region_max, mayer=False)

    def _mayer_region_to_pressure_values(self, region_min: float, region_max: float) -> list[float]:
        return self._region_to_pressure_values_for(region_min, region_max, mayer=True)

    def _region_to_pressure_values_for(
        self,
        region_min: float,
        region_max: float,
        *,
        mayer: bool,
    ) -> list[float]:
        lo, hi = sorted((float(region_min), float(region_max)))
        is_log = self.mayer_pressure_region_is_log if mayer else self.pressure_region_is_log
        if is_log:
            return [float(10.0**lo), float(10.0**hi)]
        return [lo, hi]

    def _current_pressure_region(self) -> list[float] | None:
        if self.region is None:
            return None
        try:
            return self._region_to_pressure_values(*self.region.getRegion())
        except RuntimeError:
            return None

    def _current_mayer_pressure_region(self) -> list[float] | None:
        if self.mayer_pressure_region is None:
            return None
        try:
            return self._mayer_region_to_pressure_values(*self.mayer_pressure_region.getRegion())
        except RuntimeError:
            return None

    def _show_pressure_region_labels_for(self, *, mayer: bool, auto_hide: bool) -> None:
        if not self._update_pressure_region_labels_for(mayer=mayer):
            return
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        editing_index = (
            self._editing_mayer_pressure_endpoint_index
            if mayer
            else self._editing_pressure_endpoint_index
        )
        editor_visible = editor is not None and not editor.isHidden()
        for index, label in enumerate(labels):
            if editor_visible and editing_index == index:
                label.hide()
            else:
                label.show()
        editing = self._editing_mayer_pressure_endpoint if mayer else self._editing_pressure_endpoint
        if auto_hide and not editing:
            timer = self.mayer_pressure_region_label_timer if mayer else self.pressure_region_label_timer
            timer.start()

    def _hide_pressure_region_labels(self) -> None:
        self._hide_pressure_region_labels_for(mayer=False)

    def _hide_mayer_pressure_region_labels(self) -> None:
        self._hide_pressure_region_labels_for(mayer=True)

    def _hide_pressure_region_labels_for(self, *, mayer: bool) -> None:
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        for label in labels:
            try:
                label.hide()
            except RuntimeError:
                pass

    def _update_pressure_region_labels_for(self, *, mayer: bool) -> bool:
        region = self.mayer_pressure_region if mayer else self.region
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        if region is None or len(labels) < 2 or not region.isVisible():
            self._hide_pressure_region_labels_for(mayer=mayer)
            return False
        try:
            region_values = sorted(float(value) for value in region.getRegion())
            pressure_values = self._region_to_pressure_values_for(
                region_values[0],
                region_values[1],
                mayer=mayer,
            )
            view_range = plot.getPlotItem().getViewBox().viewRange()
        except RuntimeError:
            self._hide_pressure_region_labels_for(mayer=mayer)
            return False
        if not view_range or len(view_range) != 2:
            self._hide_pressure_region_labels_for(mayer=mayer)
            return False
        (x_min, x_max), (y_min, y_max) = view_range
        if not np.isfinite(y_min) or not np.isfinite(y_max):
            self._hide_pressure_region_labels_for(mayer=mayer)
            return False
        y_position = min(float(y_min), float(y_max))
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        editing_index = (
            self._editing_mayer_pressure_endpoint_index
            if mayer
            else self._editing_pressure_endpoint_index
        )
        editor_dirty = (
            self._mayer_pressure_endpoint_editor_dirty
            if mayer
            else self._pressure_endpoint_editor_dirty
        )
        editor_visible = editor is not None and not editor.isHidden()
        for label_index, (label, x_position, pressure_value) in enumerate(
            zip(labels, region_values, pressure_values)
        ):
            label.setText(self._format_axis_number(pressure_value))
            anchor_x, pixel_offset = self._region_label_anchor(
                plot,
                label,
                label_index,
                float(x_position),
                (float(x_min), float(x_max)),
            )
            label.setAnchor((anchor_x, 1.0))
            label_x = self._view_x_with_pixel_offset_for(plot, float(x_position), pixel_offset)
            label.setPos(label_x, y_position)
            if editor_visible and editing_index == label_index:
                if not editor_dirty:
                    self._set_pressure_region_editor_text_for(
                        self._format_axis_number(pressure_value),
                        mayer=mayer,
                    )
                self._position_pressure_region_editor_for(
                    label_x,
                    y_position,
                    anchor_x,
                    label,
                    mayer=mayer,
                )
        return True

    @staticmethod
    def _region_label_anchor(plot, label, label_index: int, x_position: float, x_range) -> tuple[float, float]:
        view_box = plot.getPlotItem().getViewBox()
        try:
            scene_rect = view_box.sceneBoundingRect()
            scene_x = float(view_box.mapViewToScene(QtCore.QPointF(float(x_position), 0.0)).x())
            label_width = max(28.0, float(label.boundingRect().width()))
        except Exception:
            x_min, x_max = sorted(x_range)
            span = max(abs(x_max - x_min), 1e-12)
            at_left_edge = float(x_position) - x_min < span * 0.08
            at_right_edge = x_max - float(x_position) < span * 0.08
            if int(label_index) <= 0:
                return (0.0, 5.0) if at_left_edge else (1.0, -5.0)
            return (1.0, -5.0) if at_right_edge else (0.0, 5.0)
        margin = 6.0
        if int(label_index) <= 0:
            if scene_x - label_width - margin < scene_rect.left():
                return 0.0, 5.0
            return 1.0, -5.0
        if scene_x + label_width + margin > scene_rect.right():
            return 1.0, -5.0
        return 0.0, 5.0

    @staticmethod
    def _view_x_with_pixel_offset_for(plot, x_position: float, pixel_offset: float) -> float:
        view_box = plot.getPlotItem().getViewBox()
        try:
            scene_pos = view_box.mapViewToScene(QtCore.QPointF(float(x_position), 0.0))
            shifted = QtCore.QPointF(scene_pos.x() + float(pixel_offset), scene_pos.y())
            return float(view_box.mapSceneToView(shifted).x())
        except Exception:
            return float(x_position)

    def _ensure_pressure_region_editor_for(self, *, mayer: bool) -> RegionEndpointLineEdit:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        if editor is not None:
            return editor
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        editor = RegionEndpointLineEdit(plot, line_color=REGION_LINE_COLOR, text_color="#1e3a8a")
        if mayer:
            editor.cancel_requested = self._cancel_mayer_pressure_region_endpoint_edit
            editor.textEdited.connect(self._mark_mayer_pressure_region_editor_dirty)
            editor.editingFinished.connect(self._finish_mayer_pressure_region_endpoint_edit)
            self.mayer_pressure_region_editor = editor
        else:
            editor.cancel_requested = self._cancel_pressure_region_endpoint_edit
            editor.textEdited.connect(self._mark_pressure_region_editor_dirty)
            editor.editingFinished.connect(self._finish_pressure_region_endpoint_edit)
            self.pressure_region_editor = editor
        editor.hide()
        return editor

    def _mark_pressure_region_editor_dirty(self, _text: str) -> None:
        self._pressure_endpoint_editor_dirty = True

    def _mark_mayer_pressure_region_editor_dirty(self, _text: str) -> None:
        self._mayer_pressure_endpoint_editor_dirty = True

    def _set_pressure_region_editor_text_for(self, text: str, *, mayer: bool) -> None:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        if editor is None:
            return
        was_blocked = editor.blockSignals(True)
        try:
            editor.setText(text)
        finally:
            editor.blockSignals(was_blocked)

    def _position_pressure_region_editor_for(
        self,
        x_position: float,
        y_position: float,
        anchor_x: float,
        label,
        *,
        mayer: bool,
    ) -> None:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        self._position_region_editor(plot, editor, label)

    @staticmethod
    def _position_region_editor(plot, editor, label) -> None:
        if editor is None:
            return
        try:
            rect = label.sceneBoundingRect()
            top_left = plot.mapFromScene(rect.topLeft())
            bottom_right = plot.mapFromScene(rect.bottomRight())
            if hasattr(top_left, "toPoint"):
                top_left = top_left.toPoint()
            if hasattr(bottom_right, "toPoint"):
                bottom_right = bottom_right.toPoint()
            x1, y1 = int(top_left.x()), int(top_left.y())
            x2, y2 = int(bottom_right.x()), int(bottom_right.y())
            left = min(x1, x2)
            top = min(y1, y2)
            width = max(28, abs(x2 - x1))
            height = max(20, abs(y2 - y1))
            editor.setFixedSize(width, height)
            left = max(4, min(left, max(4, plot.width() - width - 4)))
            top = max(4, min(top, max(4, plot.height() - height - 4)))
            editor.move(left, top)
        except Exception:
            pass

    def _begin_pressure_region_endpoint_edit(self, endpoint_index: int) -> None:
        self._begin_pressure_region_endpoint_edit_for(endpoint_index, mayer=False)

    def _begin_mayer_pressure_region_endpoint_edit(self, endpoint_index: int) -> None:
        self._begin_pressure_region_endpoint_edit_for(endpoint_index, mayer=True)

    def _begin_pressure_region_endpoint_edit_for(self, endpoint_index: int, *, mayer: bool) -> None:
        values = self._current_mayer_pressure_region() if mayer else self._current_pressure_region()
        if values is None:
            return
        index = 0 if int(endpoint_index) <= 0 else 1
        editor = self._ensure_pressure_region_editor_for(mayer=mayer)
        if mayer:
            self._editing_mayer_pressure_endpoint_index = index
            self._mayer_pressure_endpoint_editor_dirty = False
            self._editing_mayer_pressure_endpoint = True
            self.mayer_pressure_region_label_timer.stop()
        else:
            self._editing_pressure_endpoint_index = index
            self._pressure_endpoint_editor_dirty = False
            self._editing_pressure_endpoint = True
            self.pressure_region_label_timer.stop()
        self._set_pressure_region_editor_text_for(self._format_axis_number(values[index]), mayer=mayer)
        editor.show()
        editor.raise_()
        self._show_pressure_region_labels_for(mayer=mayer, auto_hide=False)
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        if index < len(labels):
            try:
                editor.setFont(labels[index].textItem.font())
            except Exception:
                pass
            labels[index].hide()
        editor.setFocus(QtCore.Qt.MouseFocusReason)
        editor.selectAll()

    def _finish_pressure_region_endpoint_edit(self) -> None:
        self._finish_pressure_region_endpoint_edit_for(mayer=False)

    def _finish_mayer_pressure_region_endpoint_edit(self) -> None:
        self._finish_pressure_region_endpoint_edit_for(mayer=True)

    def _finish_pressure_region_endpoint_edit_for(self, *, mayer: bool) -> None:
        finishing = (
            self._mayer_pressure_endpoint_editor_finishing
            if mayer
            else self._pressure_endpoint_editor_finishing
        )
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        if finishing or editor is None or editor.isHidden():
            return
        if mayer:
            self._mayer_pressure_endpoint_editor_finishing = True
        else:
            self._pressure_endpoint_editor_finishing = True
        try:
            self._commit_pressure_region_endpoint_edit_for(mayer=mayer)
        finally:
            if mayer:
                self._mayer_pressure_endpoint_editor_finishing = False
            else:
                self._pressure_endpoint_editor_finishing = False

    def _commit_pressure_region_endpoint_edit_for(self, *, mayer: bool) -> None:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        endpoint_index = (
            self._editing_mayer_pressure_endpoint_index
            if mayer
            else self._editing_pressure_endpoint_index
        )
        dirty = self._mayer_pressure_endpoint_editor_dirty if mayer else self._pressure_endpoint_editor_dirty
        region = self.mayer_pressure_region if mayer else self.region
        values = self._current_mayer_pressure_region() if mayer else self._current_pressure_region()
        if editor is None or endpoint_index is None or region is None or values is None:
            self._hide_pressure_region_editor_for(mayer=mayer)
            return
        text = editor.text().strip()
        if not text or not dirty:
            self._cancel_pressure_region_endpoint_edit_for(mayer=mayer)
            return
        pressure = self._all_pressure_values()
        if pressure.size == 0:
            self._cancel_pressure_region_endpoint_edit_for(mayer=mayer)
            return
        lower_bound = float(np.nanmin(pressure))
        upper_bound = float(np.nanmax(pressure))
        try:
            new_value = float(text.replace(",", ""))
        except ValueError:
            self.statusBar().showMessage(tr("压力边界必须是数字。"), 4000)
            editor.selectAll()
            QtCore.QTimer.singleShot(0, lambda editor=editor: editor.setFocus(QtCore.Qt.OtherFocusReason))
            return
        span = max(abs(upper_bound - lower_bound), abs(values[1]), 1.0)
        epsilon = span * 1e-9
        if endpoint_index == 0:
            new_value = max(lower_bound, min(float(new_value), values[1] - epsilon))
            if new_value >= values[1]:
                self.statusBar().showMessage(tr("左侧压力边界必须小于右侧边界。"), 4000)
                return
            values[0] = new_value
        else:
            new_value = min(upper_bound, max(float(new_value), values[0] + epsilon))
            if new_value <= values[0]:
                self.statusBar().showMessage(tr("右侧压力边界必须大于左侧边界。"), 4000)
                return
            values[1] = new_value
        self._hide_pressure_region_editor_for(mayer=mayer)
        try:
            region.setRegion(self._pressure_to_region_values_for(values[0], values[1], mayer=mayer))
        except RuntimeError:
            return
        self._show_pressure_region_labels_for(mayer=mayer, auto_hide=True)

    def _cancel_pressure_region_endpoint_edit(self) -> None:
        self._cancel_pressure_region_endpoint_edit_for(mayer=False)

    def _cancel_mayer_pressure_region_endpoint_edit(self) -> None:
        self._cancel_pressure_region_endpoint_edit_for(mayer=True)

    def _cancel_pressure_region_endpoint_edit_for(self, *, mayer: bool) -> None:
        self._hide_pressure_region_editor_for(mayer=mayer)
        self._show_pressure_region_labels_for(mayer=mayer, auto_hide=True)

    def _cancel_pressure_region_editor_if_unchanged_for(self, *, mayer: bool) -> None:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        dirty = self._mayer_pressure_endpoint_editor_dirty if mayer else self._pressure_endpoint_editor_dirty
        if editor is None or editor.isHidden() or dirty:
            return
        self._hide_pressure_region_editor_for(mayer=mayer)

    def _hide_pressure_region_editor_for(self, *, mayer: bool) -> None:
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        if editor is not None:
            try:
                editor.hide()
                editor.clearFocus()
            except RuntimeError:
                pass
        if mayer:
            self._editing_mayer_pressure_endpoint = False
            self._editing_mayer_pressure_endpoint_index = None
            self._mayer_pressure_endpoint_editor_dirty = False
        else:
            self._editing_pressure_endpoint = False
            self._editing_pressure_endpoint_index = None
            self._pressure_endpoint_editor_dirty = False

    def _ignore_pressure_coordinate_click(self, scene_pos: QtCore.QPointF) -> bool:
        return self._ignore_pressure_coordinate_click_for(scene_pos, mayer=False)

    def _ignore_mayer_pressure_coordinate_click(self, scene_pos: QtCore.QPointF) -> bool:
        return self._ignore_pressure_coordinate_click_for(scene_pos, mayer=True)

    def _ignore_pressure_coordinate_click_for(self, scene_pos: QtCore.QPointF, *, mayer: bool) -> bool:
        editing = self._editing_mayer_pressure_endpoint if mayer else self._editing_pressure_endpoint
        editor = self.mayer_pressure_region_editor if mayer else self.pressure_region_editor
        labels = self.mayer_pressure_region_labels if mayer else self.pressure_region_labels
        plot = self.mayer_pressure_plot if mayer else self.pressure_plot
        if editing:
            return True
        if editor is not None:
            try:
                plot_pos = plot.mapFromScene(scene_pos)
                if (not editor.isHidden()) and editor.geometry().adjusted(-3, -3, 3, 3).contains(plot_pos):
                    return True
            except RuntimeError:
                pass
        for label in labels:
            try:
                if label.isVisible() and label.sceneBoundingRect().adjusted(-4.0, -4.0, 4.0, 4.0).contains(scene_pos):
                    return True
            except RuntimeError:
                continue
        return False

    def _add_distribution_selection_items(self) -> None:
        self.distribution_region_is_log = self._distribution_log_enabled()
        self.distribution_region = self._make_selection_region(
            [0.0, 0.0],
            movable=True,
            line_color=DISTRIBUTION_REGION_LINE_COLOR,
            hover_line_color=DISTRIBUTION_REGION_LINE_HOVER_COLOR,
            fill_color=DISTRIBUTION_REGION_FILL_COLOR,
            hover_fill_color=DISTRIBUTION_REGION_FILL_HOVER_COLOR,
        )
        self.distribution_region.setVisible(False)
        self.distribution_region.sigRegionChanged.connect(self.on_distribution_region_changed)
        self.distribution_region.sigRegionChanged.connect(self._on_distribution_region_label_changed)
        finished_signal = getattr(self.distribution_region, "sigRegionChangeFinished", None)
        if finished_signal is not None:
            finished_signal.connect(self._on_distribution_region_change_finished)
        self.distribution_plot.addItem(self.distribution_region, ignoreBounds=True)
        self.distribution_region_labels = [
            RegionEndpointLabel(0, self._begin_distribution_region_endpoint_edit),
            RegionEndpointLabel(1, self._begin_distribution_region_endpoint_edit),
        ]
        for label in self.distribution_region_labels:
            label.hide()
            self.distribution_plot.addItem(label, ignoreBounds=True)
        self.distribution_selected_curve = self.distribution_plot.plot(
            [],
            [],
            pen=pg.mkPen(DISTRIBUTION_REGION_LINE_COLOR, width=3),
        )
        self.distribution_selected_points = self.distribution_plot.plot(
            [],
            [],
            pen=None,
            symbol="o",
            symbolSize=7,
            symbolPen=pg.mkPen(DISTRIBUTION_REGION_LINE_COLOR, width=1),
            symbolBrush=pg.mkBrush("#dcfce7"),
        )

    def _remove_distribution_selection_items(self) -> None:
        self.distribution_region_label_timer.stop()
        self._hide_distribution_region_editor()
        if self.distribution_region is not None:
            try:
                self.distribution_region.sigRegionChanged.disconnect(self.on_distribution_region_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                self.distribution_region.sigRegionChanged.disconnect(self._on_distribution_region_label_changed)
            except (RuntimeError, TypeError):
                pass
            finished_signal = getattr(self.distribution_region, "sigRegionChangeFinished", None)
            if finished_signal is not None:
                try:
                    finished_signal.disconnect(self._on_distribution_region_change_finished)
                except (RuntimeError, TypeError):
                    pass
            try:
                self.distribution_plot.removeItem(self.distribution_region)
            except RuntimeError:
                pass
            self.distribution_region = None
            self.distribution_region_is_log = False
        for label in self.distribution_region_labels:
            try:
                self.distribution_plot.removeItem(label)
            except RuntimeError:
                pass
        self.distribution_region_labels = []
        if self.distribution_selected_curve is not None:
            try:
                self.distribution_plot.removeItem(self.distribution_selected_curve)
            except RuntimeError:
                pass
            self.distribution_selected_curve = None
        if self.distribution_selected_points is not None:
            try:
                self.distribution_plot.removeItem(self.distribution_selected_points)
            except RuntimeError:
                pass
            self.distribution_selected_points = None

    def on_distribution_region_changed(self) -> None:
        if self._syncing_region_changes or self.distribution_region is None:
            return
        if self.result is None or self.region is None:
            return
        if self.active_index >= len(self.visible_results) or not self.visible_results[self.active_index]:
            return

        try:
            diameter_min, diameter_max = self._region_to_diameter_values(*self.distribution_region.getRegion())
        except RuntimeError:
            return

        pressure_region = self._pressure_from_diameter_range(self.result, diameter_min, diameter_max)
        if pressure_region is None:
            return

        pressure = self._all_pressure_values()
        if pressure.size:
            # A collapsed green selection represents zero volume, including while dragging.
            pressure_region = np.clip(pressure_region, np.min(pressure), np.max(pressure))

        self.pressure_region_is_log = self._pressure_log_enabled()
        self._syncing_region_changes = True
        try:
            if pressure.size:
                self.region.setBounds(self._pressure_to_region_values(np.nanmin(pressure), np.nanmax(pressure)))
            self.region.setRegion(self._pressure_to_region_values(pressure_region[0], pressure_region[1]))
        finally:
            self._syncing_region_changes = False
        self.queue_metrics_update()

    def _on_distribution_region_label_changed(self) -> None:
        self._cancel_distribution_region_editor_if_unchanged()
        self._show_distribution_region_labels(auto_hide=True)

    def _on_distribution_region_change_finished(self) -> None:
        self._show_distribution_region_labels(auto_hide=True)

    def _on_distribution_view_range_changed(self, *_args) -> None:
        if any(self._safe_item_is_visible(label) for label in self.distribution_region_labels):
            self._update_distribution_region_labels()

    def _ignore_distribution_coordinate_click(self, scene_pos: QtCore.QPointF) -> bool:
        if self._editing_distribution_endpoint:
            return True
        editor = self.distribution_region_editor
        if editor is not None:
            try:
                plot_pos = self.distribution_plot.mapFromScene(scene_pos)
                if (not editor.isHidden()) and editor.geometry().adjusted(-3, -3, 3, 3).contains(plot_pos):
                    return True
            except RuntimeError:
                pass
        for label in self.distribution_region_labels:
            try:
                if label.isVisible() and label.sceneBoundingRect().adjusted(-4.0, -4.0, 4.0, 4.0).contains(scene_pos):
                    return True
            except RuntimeError:
                continue
        return False

    @staticmethod
    def _safe_item_is_visible(item) -> bool:
        try:
            return bool(item.isVisible())
        except RuntimeError:
            return False

    def _show_distribution_region_labels(self, *, auto_hide: bool) -> None:
        if not self._update_distribution_region_labels():
            return
        editing_index = self._editing_distribution_endpoint_index
        editor_visible = self._distribution_region_editor_visible()
        for index, label in enumerate(self.distribution_region_labels):
            if editor_visible and editing_index == index:
                label.hide()
            else:
                label.show()
        if auto_hide and not self._editing_distribution_endpoint:
            self.distribution_region_label_timer.start()

    def _hide_distribution_region_labels(self) -> None:
        for label in self.distribution_region_labels:
            try:
                label.hide()
            except RuntimeError:
                pass

    def _distribution_region_editor_visible(self) -> bool:
        editor = self.distribution_region_editor
        if editor is None:
            return False
        try:
            return not bool(editor.isHidden())
        except RuntimeError:
            return False

    def _update_distribution_region_labels(self) -> bool:
        if (
            self.distribution_region is None
            or len(self.distribution_region_labels) < 2
            or not self.distribution_region.isVisible()
        ):
            self._hide_distribution_region_labels()
            return False

        try:
            region_values = sorted(float(value) for value in self.distribution_region.getRegion())
            diameter_values = self._region_to_diameter_values(region_values[0], region_values[1])
            view_range = self.distribution_plot.getPlotItem().getViewBox().viewRange()
        except RuntimeError:
            self._hide_distribution_region_labels()
            return False

        if not view_range or len(view_range) != 2:
            self._hide_distribution_region_labels()
            return False
        (x_min, x_max), (y_min, y_max) = view_range
        if not np.isfinite(y_min) or not np.isfinite(y_max):
            self._hide_distribution_region_labels()
            return False

        y_position = min(float(y_min), float(y_max))
        for label_index, (label, x_position, diameter) in enumerate(
            zip(self.distribution_region_labels, region_values, diameter_values)
        ):
            label.setText(self._format_axis_number(diameter))
            anchor_x, pixel_offset = self._distribution_region_label_anchor(
                label,
                label_index,
                float(x_position),
                (float(x_min), float(x_max)),
            )
            label.setAnchor((anchor_x, 1.0))
            label_x = self._view_x_with_pixel_offset(float(x_position), pixel_offset)
            label.setPos(label_x, y_position)
            if self._distribution_region_editor_visible() and self._editing_distribution_endpoint_index == label_index:
                if not self._distribution_endpoint_editor_dirty:
                    self._set_distribution_region_editor_text(self._format_axis_number(diameter))
                self._position_distribution_region_editor(label_x, y_position, anchor_x, label)
        return True

    def _distribution_region_label_anchor(
        self,
        label,
        label_index: int,
        x_position: float,
        x_range: tuple[float, float],
    ) -> tuple[float, float]:
        view_box = self.distribution_plot.getPlotItem().getViewBox()
        try:
            scene_rect = view_box.sceneBoundingRect()
            scene_x = float(view_box.mapViewToScene(QtCore.QPointF(float(x_position), 0.0)).x())
            label_width = max(28.0, float(label.boundingRect().width()))
        except Exception:
            x_min, x_max = sorted(x_range)
            span = max(abs(x_max - x_min), 1e-12)
            at_left_edge = float(x_position) - x_min < span * 0.08
            at_right_edge = x_max - float(x_position) < span * 0.08
            if int(label_index) <= 0:
                return (0.0, 5.0) if at_left_edge else (1.0, -5.0)
            return (1.0, -5.0) if at_right_edge else (0.0, 5.0)

        margin = 6.0
        if int(label_index) <= 0:
            if scene_x - label_width - margin < scene_rect.left():
                return 0.0, 5.0
            return 1.0, -5.0
        if scene_x + label_width + margin > scene_rect.right():
            return 1.0, -5.0
        return 0.0, 5.0

    def _view_x_with_pixel_offset(self, x_position: float, pixel_offset: float) -> float:
        view_box = self.distribution_plot.getPlotItem().getViewBox()
        try:
            scene_pos = view_box.mapViewToScene(QtCore.QPointF(float(x_position), 0.0))
            shifted = QtCore.QPointF(scene_pos.x() + float(pixel_offset), scene_pos.y())
            return float(view_box.mapSceneToView(shifted).x())
        except Exception:
            return float(x_position)

    def _ensure_distribution_region_editor(self) -> RegionEndpointLineEdit:
        if self.distribution_region_editor is not None:
            return self.distribution_region_editor

        editor = RegionEndpointLineEdit(self.distribution_plot)
        editor.cancel_requested = self._cancel_distribution_region_endpoint_edit
        editor.textEdited.connect(self._mark_distribution_region_editor_dirty)
        editor.editingFinished.connect(self._finish_distribution_region_endpoint_edit)
        editor.hide()
        self.distribution_region_editor = editor
        self.distribution_region_editor_proxy = None
        return editor

    def _mark_distribution_region_editor_dirty(self, _text: str) -> None:
        self._distribution_endpoint_editor_dirty = True

    def _set_distribution_region_editor_text(self, text: str) -> None:
        editor = self.distribution_region_editor
        if editor is None:
            return
        was_blocked = editor.blockSignals(True)
        try:
            editor.setText(text)
        finally:
            editor.blockSignals(was_blocked)

    def _position_distribution_region_editor(
        self,
        x_position: float,
        y_position: float,
        anchor_x: float,
        label: pg.TextItem | None = None,
    ) -> None:
        editor = self.distribution_region_editor
        if editor is None:
            return
        try:
            if label is not None:
                rect = label.sceneBoundingRect()
                top_left = self.distribution_plot.mapFromScene(rect.topLeft())
                bottom_right = self.distribution_plot.mapFromScene(rect.bottomRight())
                if hasattr(top_left, "toPoint"):
                    top_left = top_left.toPoint()
                if hasattr(bottom_right, "toPoint"):
                    bottom_right = bottom_right.toPoint()
                x1, y1 = int(top_left.x()), int(top_left.y())
                x2, y2 = int(bottom_right.x()), int(bottom_right.y())
                left = min(x1, x2)
                top = min(y1, y2)
                width = max(28, abs(x2 - x1))
                height = max(20, abs(y2 - y1))
                editor.setFixedSize(width, height)
            else:
                view_box = self.distribution_plot.getPlotItem().getViewBox()
                scene_pos = view_box.mapViewToScene(QtCore.QPointF(float(x_position), float(y_position)))
                plot_pos = self.distribution_plot.mapFromScene(scene_pos)
                if hasattr(plot_pos, "toPoint"):
                    plot_pos = plot_pos.toPoint()
                width = int(editor.width())
                height = int(editor.height())
                left = int(plot_pos.x()) - width if float(anchor_x) >= 0.5 else int(plot_pos.x())
                top = int(plot_pos.y()) - height
            left = max(4, min(left, max(4, self.distribution_plot.width() - width - 4)))
            top = max(4, min(top, max(4, self.distribution_plot.height() - height - 4)))
            editor.move(left, top)
        except Exception:
            pass

    def _begin_distribution_region_endpoint_edit(self, endpoint_index: int) -> None:
        if self.distribution_region is None:
            return
        diameter_region = self._current_distribution_region()
        if diameter_region is None:
            return
        values = sorted(float(value) for value in diameter_region)
        index = 0 if int(endpoint_index) <= 0 else 1
        editor = self._ensure_distribution_region_editor()
        self._editing_distribution_endpoint_index = index
        self._distribution_endpoint_editor_dirty = False
        self._editing_distribution_endpoint = True
        self.distribution_region_label_timer.stop()
        self._set_distribution_region_editor_text(self._format_axis_number(values[index]))
        editor.show()
        editor.raise_()
        self._show_distribution_region_labels(auto_hide=False)
        if index < len(self.distribution_region_labels):
            try:
                editor.setFont(self.distribution_region_labels[index].textItem.font())
            except Exception:
                pass
            self.distribution_region_labels[index].hide()
        editor.setFocus(QtCore.Qt.MouseFocusReason)
        editor.selectAll()

    def _finish_distribution_region_endpoint_edit(self) -> None:
        if self._distribution_endpoint_editor_finishing:
            return
        if not self._distribution_region_editor_visible():
            return
        self._distribution_endpoint_editor_finishing = True
        try:
            self._commit_distribution_region_endpoint_edit()
        finally:
            self._distribution_endpoint_editor_finishing = False

    def _commit_distribution_region_endpoint_edit(self) -> None:
        editor = self.distribution_region_editor
        endpoint_index = self._editing_distribution_endpoint_index
        if editor is None or endpoint_index is None:
            self._hide_distribution_region_editor()
            return
        text = editor.text().strip()
        if not text or not self._distribution_endpoint_editor_dirty:
            self._cancel_distribution_region_endpoint_edit()
            return
        diameter_region = self._current_distribution_region()
        if diameter_region is None:
            self._cancel_distribution_region_endpoint_edit()
            return
        values = sorted(float(value) for value in diameter_region)
        bounds = self._active_diameter_bounds()
        if bounds is None:
            lower_bound, upper_bound = values[0], values[1]
        else:
            lower_bound, upper_bound = sorted(float(value) for value in bounds)
        if not (np.isfinite(lower_bound) and np.isfinite(upper_bound)) or lower_bound >= upper_bound:
            self._cancel_distribution_region_endpoint_edit()
            return

        try:
            new_value = float(text.replace(",", ""))
        except ValueError:
            self.statusBar().showMessage(tr("孔径边界必须是数字。"), 4000)
            editor.selectAll()
            QtCore.QTimer.singleShot(0, lambda editor=editor: editor.setFocus(QtCore.Qt.OtherFocusReason))
            return

        span = max(abs(upper_bound - lower_bound), abs(values[1]), 1.0)
        epsilon = span * 1e-9
        if endpoint_index == 0:
            new_value = max(lower_bound, min(float(new_value), values[1] - epsilon))
            if new_value >= values[1]:
                self.statusBar().showMessage(tr("左侧孔径边界必须小于右侧边界。"), 4000)
                editor.selectAll()
                QtCore.QTimer.singleShot(0, lambda editor=editor: editor.setFocus(QtCore.Qt.OtherFocusReason))
                return
            values[0] = new_value
        else:
            new_value = min(upper_bound, max(float(new_value), values[0] + epsilon))
            if new_value <= values[0]:
                self.statusBar().showMessage(tr("右侧孔径边界必须大于左侧边界。"), 4000)
                editor.selectAll()
                QtCore.QTimer.singleShot(0, lambda editor=editor: editor.setFocus(QtCore.Qt.OtherFocusReason))
                return
            values[1] = new_value

        self._hide_distribution_region_editor()
        try:
            self.distribution_region.setRegion(self._diameter_to_region_values(values[0], values[1]))
        except RuntimeError:
            return
        self._show_distribution_region_labels(auto_hide=True)

    def _cancel_distribution_region_endpoint_edit(self) -> None:
        self._hide_distribution_region_editor()
        self._show_distribution_region_labels(auto_hide=True)

    def _cancel_distribution_region_editor_if_unchanged(self) -> None:
        editor = self.distribution_region_editor
        if editor is None or not self._distribution_region_editor_visible():
            return
        if self._distribution_endpoint_editor_dirty:
            return
        self._hide_distribution_region_editor()

    def _hide_distribution_region_editor(self) -> None:
        editor = self.distribution_region_editor
        if editor is not None:
            try:
                editor.hide()
                editor.clearFocus()
            except RuntimeError:
                pass
        self._editing_distribution_endpoint = False
        self._editing_distribution_endpoint_index = None
        self._distribution_endpoint_editor_dirty = False

    @staticmethod
    def _format_axis_number(value: float) -> str:
        if not np.isfinite(value):
            return ""
        abs_value = abs(value)
        if abs_value >= 100:
            return f"{value:,.0f}"
        if abs_value >= 10:
            return f"{value:,.1f}".rstrip("0").rstrip(".")
        if abs_value >= 1:
            return f"{value:,.2f}".rstrip("0").rstrip(".")
        if abs_value >= 0.01:
            return f"{value:.3f}".rstrip("0").rstrip(".")
        if abs_value == 0:
            return "0"
        return f"{value:.6f}".rstrip("0").rstrip(".")

    def on_distribution_log_changed(self) -> None:
        if self.distribution_region is None:
            return
        raw_region = self._current_distribution_region()
        self.distribution_region_is_log = self._distribution_log_enabled()
        self._syncing_region_changes = True
        try:
            self._update_distribution_region_bounds()
        finally:
            self._syncing_region_changes = False
        if raw_region is not None:
            self._set_distribution_region(raw_region[0], raw_region[1], visible=self.distribution_region.isVisible())
        self.queue_metrics_update()

    def _distribution_log_enabled(self) -> bool:
        controls = self.distribution_plot.getPlotItem().ctrl
        return bool(getattr(controls, "logXCheck").isChecked()) if hasattr(controls, "logXCheck") else False

    def _diameter_to_region_values(self, diameter_min: float, diameter_max: float) -> list[float]:
        lo, hi = sorted((float(diameter_min), float(diameter_max)))
        if self._distribution_log_enabled() and lo > 0 and hi > 0:
            return [float(np.log10(lo)), float(np.log10(hi))]
        return [lo, hi]

    def _region_to_diameter_values(self, region_min: float, region_max: float) -> list[float]:
        lo, hi = sorted((float(region_min), float(region_max)))
        if self.distribution_region_is_log:
            return [float(10.0**lo), float(10.0**hi)]
        return [lo, hi]

    def _current_distribution_region(self) -> list[float] | None:
        if self.distribution_region is None:
            return None
        try:
            return self._region_to_diameter_values(*self.distribution_region.getRegion())
        except RuntimeError:
            return None

    def _set_distribution_region(self, diameter_min: float, diameter_max: float, *, visible: bool = True) -> None:
        if self.distribution_region is None:
            return
        self.distribution_region_is_log = self._distribution_log_enabled()
        self._syncing_region_changes = True
        try:
            self._update_distribution_region_bounds()
            self.distribution_region.setRegion(self._diameter_to_region_values(diameter_min, diameter_max))
            self.distribution_region.setVisible(visible)
        finally:
            self._syncing_region_changes = False
        if visible:
            self._update_distribution_region_labels()
        else:
            self._hide_distribution_region_labels()

    def _update_distribution_region_bounds(self) -> None:
        if self.distribution_region is None:
            return
        bounds = self._active_diameter_bounds()
        if bounds is None:
            self.distribution_region.setBounds((None, None))
            return
        self.distribution_region.setBounds(self._diameter_to_region_values(bounds[0], bounds[1]))

    def _active_diameter_bounds(self) -> list[float] | None:
        if self.result is None:
            return None
        mask = (
            np.isfinite(self.result.diameter)
            & (self.result.diameter > 0)
            & (self.result.is_extrusion < 0.5)
        )
        if not np.any(mask):
            return None
        return [float(np.nanmin(self.result.diameter[mask])), float(np.nanmax(self.result.diameter[mask]))]

    @staticmethod
    def _washburn_constant(result) -> float:
        mask = (
            np.isfinite(result.pressure)
            & (result.pressure > 0)
            & np.isfinite(result.diameter)
            & (result.diameter > 0)
            & (result.is_extrusion < 0.5)
        )
        if not np.any(mask):
            mask = (
                np.isfinite(result.pressure)
                & (result.pressure > 0)
                & np.isfinite(result.diameter)
                & (result.diameter > 0)
            )
        if not np.any(mask):
            return float("nan")
        return float(np.nanmedian(result.pressure[mask] * result.diameter[mask]))

    def _diameter_from_pressure_range(
        self,
        result,
        pressure_min: float,
        pressure_max: float,
    ) -> list[float] | None:
        constant = self._washburn_constant(result)
        if not np.isfinite(constant) or constant <= 0:
            return None
        lo, hi = sorted((float(pressure_min), float(pressure_max)))
        if lo <= 0 or hi <= 0:
            return None
        diameters = [constant / hi, constant / lo]
        return sorted(diameters)

    def _pressure_from_diameter_range(
        self,
        result,
        diameter_min: float,
        diameter_max: float,
    ) -> list[float] | None:
        constant = self._washburn_constant(result)
        if not np.isfinite(constant) or constant <= 0:
            return None
        lo, hi = sorted((float(diameter_min), float(diameter_max)))
        if lo <= 0 or hi <= 0:
            return None
        pressures = [constant / hi, constant / lo]
        return sorted(pressures)

    def queue_metrics_update(self) -> None:
        if self._metrics_pending:
            return
        self._metrics_pending = True
        QtCore.QTimer.singleShot(25, self.update_metrics)

    def queue_mayer_stowe_update(self) -> None:
        if self._mayer_metrics_pending:
            return
        self._mayer_metrics_pending = True
        QtCore.QTimer.singleShot(25, self.update_mayer_stowe)

    def update_metrics(self) -> None:
        self._metrics_pending = False
        if not self.results or self.region is None:
            return

        try:
            lo, hi = self._region_to_pressure_values(*self.region.getRegion())
        except RuntimeError:
            return

        self._refresh_all_metric_tables(lo, hi)
        self._update_distribution_selection(lo, hi)

    def update_mayer_stowe(self) -> None:
        self._mayer_metrics_pending = False
        if not self.results or self.mayer_pressure_region is None:
            self._clear_mayer_stowe()
            return
        try:
            lo, hi = self._mayer_region_to_pressure_values(*self.mayer_pressure_region.getRegion())
        except RuntimeError:
            return
        self._refresh_mayer_stowe(lo, hi)

    def update_pore_structure(self, *, refresh_pressure_plot: bool = True) -> None:
        self._pore_structure_update_timer.stop()
        area = (
            summary_metrics(self.results[self.active_index]).total_pore_area
            if 0 <= self.active_index < len(self.results)
            else float("nan")
        )
        self._show_pore_calculated_surface_area(area)
        pressure_values = self._all_pressure_values()
        pressure_region = self._current_pore_structure_pressure_region()
        if refresh_pressure_plot:
            self.pore_pressure_endpoints.detach()
        if not self.results or pressure_values.size == 0:
            if not refresh_pressure_plot:
                self.pore_pressure_endpoints.detach()
            self.pore_structure_results = []
            plot_cumulative_percent_multi(
                self.pore_structure_percent_plot, [], [], self.sample_colors, None
            )
            plot_pressure_volume_multi(
                self.pore_structure_pressure_plot, [], [], self.sample_colors
            )
            self.pore_structure_pressure_region = None
            self._refresh_pore_structure_summary_table()
            self.request_fractal_update()
            return

        if pressure_region is None:
            pressure_region = self._clamp_pressure_region(
                list(DEFAULT_PORE_STRUCTURE_PRESSURE_REGION), pressure_values
            )
        pressure_min, pressure_max = pressure_region
        self.pore_structure_results = [
            calculate_pore_structure(
                result,
                self._pore_options_for_result(result),
                pressure_min=pressure_min,
                pressure_max=pressure_max,
            )
            for result in self.results
        ]
        plot_cumulative_percent_multi(
            self.pore_structure_percent_plot,
            self.pore_structure_results,
            self.visible_results,
            self.sample_colors,
            self.active_index if self.results else None,
        )
        # During a drag, preserve the lower plot, region, and endpoint editors:
        # rebuilding them would remove the item currently holding the mouse.
        if refresh_pressure_plot:
            plot_pressure_volume_multi(
                self.pore_structure_pressure_plot,
                self.results,
                self.visible_results,
                self.sample_colors,
            )
            self.pore_structure_pressure_region = None
            self._add_pore_structure_pressure_region(pressure_region, pressure_values)
        self._refresh_pore_structure_summary_table()
        if refresh_pressure_plot:
            self.request_fractal_update()
        self._apply_active_sample_curve_selection()

    def _current_pore_structure_pressure_region(self) -> list[float] | None:
        if self.pore_structure_pressure_region is None:
            return None
        try:
            left, right = self.pore_structure_pressure_region.getRegion()
        except RuntimeError:
            return None
        return sorted([10.0 ** float(left), 10.0 ** float(right)])

    def _add_pore_structure_pressure_region(
        self,
        values: list[float] | tuple[float, float],
        pressure_values: np.ndarray,
    ) -> None:
        lo, hi = self._clamp_pressure_region(list(values), pressure_values)
        lower_bound = float(np.nanmin(pressure_values))
        upper_bound = float(np.nanmax(pressure_values))
        region = self._make_selection_region(
            [float(np.log10(lo)), float(np.log10(hi))],
            bounds=[float(np.log10(lower_bound)), float(np.log10(upper_bound))],
            movable=True,
        )
        region.setZValue(9000)
        region.sigRegionChanged.connect(self.queue_pore_structure_update)
        region.sigRegionChangeFinished.connect(self.queue_pore_structure_update)
        self.pore_structure_pressure_plot.addItem(region, ignoreBounds=True)
        self.pore_structure_pressure_region = region
        self.pore_pressure_endpoints.attach(region, pressure_values)

    def queue_pore_structure_update(self) -> None:
        # Coalesce rapid moves without postponing updates until the drag ends.
        if not self._pore_structure_update_timer.isActive():
            self._pore_structure_update_timer.start()

    def _update_pore_structure_selection(self) -> None:
        if self.pore_structure_pressure_region is not None:
            self.update_pore_structure(refresh_pressure_plot=False)

    def _refresh_pore_structure_summary_table(self) -> None:
        self.pore_table_controller.refresh()
        # The compressibility rows of the analysis table use the density entered here.
        self.analysis_table_controller.refresh()

    # ------------------------------------------------------------------
    # 分形维数 (Fractal Dimension)
    # ------------------------------------------------------------------
    def _build_fractal_dimension_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        self.fractal_page = page
        page_layout = QtWidgets.QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        header = QtWidgets.QWidget()
        header_layout = QtWidgets.QHBoxLayout(header)
        header_layout.setContentsMargins(10, 6, 10, 6)
        header_layout.setSpacing(10)
        self.fractal_summary_label = QtWidgets.QLabel("—")
        self.fractal_summary_label.setTextFormat(QtCore.Qt.RichText)
        self.fractal_summary_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.fractal_summary_label.setWordWrap(True)
        self.fractal_reset_ranges_button = QtWidgets.QPushButton(tr("默认拟合区间"))
        self.fractal_reset_ranges_button.setToolTip(tr("让当前样品的骨架形成区和逾渗区拟合区间恢复为跟随其数据范围的默认值。"))
        self.fractal_reset_ranges_button.clicked.connect(self._reset_fractal_fit_ranges)
        header_layout.addWidget(self.fractal_summary_label, 1)
        header_layout.addWidget(self.fractal_reset_ranges_button, 0, QtCore.Qt.AlignTop)
        page_layout.addWidget(header)

        self.fractal_plot.setMinimumHeight(0)
        self.fractal_pressure_plot.setMinimumHeight(0)
        self.fractal_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.fractal_splitter.addWidget(self.fractal_plot)
        self.fractal_splitter.addWidget(self.fractal_pressure_plot)
        self.fractal_splitter.setChildrenCollapsible(True)
        self.fractal_splitter.setHandleWidth(8)
        self.fractal_splitter.setStretchFactor(0, 3)
        self.fractal_splitter.setStretchFactor(1, 2)
        self.fractal_splitter.setSizes([456, 304])
        self.fractal_splitter.setStyleSheet(self.plot_splitter.styleSheet())
        page_layout.addWidget(self.fractal_splitter, 1)
        return page

    def _fractal_table_values(self, sample: int, _result) -> list[tuple[float, str]]:
        analysis = self.fractal_results[sample] if sample < len(self.fractal_results) else None
        if analysis is None:
            return [(float("nan"), "—")] * (len(FRACTAL_HEADERS) - 1)
        values = [(analysis.threshold_pressure_psia, _fractal_cell(analysis.threshold_pressure_psia, 2))]
        for fit in (analysis.backbone, analysis.percolation):
            values += [
                (fit.dimension, _fractal_cell(fit.dimension, 3)),
                (fit.rms_error, _fractal_cell(fit.rms_error, 4)),
                (float(fit.point_count), str(fit.point_count)),
            ]
        return values

    def _sort_fractal_summary(self, column: int) -> None:
        if not 0 < column < len(FRACTAL_HEADERS):
            return
        self.fractal_summary_table.clearSelection()
        if column == self.fractal_sort_column:
            self.fractal_sort_ascending = not self.fractal_sort_ascending
        else:
            self.fractal_sort_column = int(column)
            self.fractal_sort_ascending = True
        values = {
            id(result): self._fractal_table_values(sample, result)[column - 1][0]
            for sample, result in enumerate(self.results)
        }
        self._sort_samples(lambda result: values.get(id(result), float("nan")), self.fractal_sort_ascending)

    def _fractal_is_on_screen(self) -> bool:
        return (
            self.analysis_tabs.currentWidget() is self.fractal_page
            or self.detail_tabs.currentWidget() is self.fractal_summary_table
        )

    def request_fractal_update(self) -> None:
        """Samples, visibility or the active sample changed.

        Redrawing two more plots on every such change is noticeable, so the
        work is postponed until the fractal page or its table is shown.
        """
        if self._fractal_is_on_screen():
            self.update_fractal_dimension()
        else:
            self._fractal_dirty = True

    def _on_fractal_visibility_changed(self, _index: int = -1) -> None:
        if self._fractal_dirty and self._fractal_is_on_screen():
            self.update_fractal_dimension()

    def _fractal_pressure_signature(self) -> tuple:
        return (
            tuple(id(result) for result in self.results),
            tuple(bool(value) for value in self.visible_results),
            tuple(self.sample_colors[: len(self.results)]),
        )

    def update_fractal_dimension(
        self,
        *,
        refresh_pressure_plot: bool = True,
        refresh_scaling_plot: bool = True,
    ) -> None:
        self._fractal_update_timer.stop()
        self._fractal_scaling_refresh_pending = False
        self._fractal_dirty = False
        pressure_values = self._all_pressure_values()
        pressure_region = self._current_fractal_pressure_region()
        signature = self._fractal_pressure_signature()
        if (
            refresh_pressure_plot
            and pressure_region is not None
            and signature == self._fractal_pressure_plot_signature
        ):
            # Only the active sample changed: the lower curves are still valid.
            refresh_pressure_plot = False
        if refresh_pressure_plot:
            self.fractal_pressure_endpoints.detach()
        if not self.results or pressure_values.size == 0:
            self.fractal_pressure_endpoints.detach()
            self.fractal_results = []
            self._fractal_fit_regions = {}
            self._fractal_effective_ranges = (None, None)
            self._fractal_fit_items = plot_fractal_dimension_multi(
                self.fractal_plot, [], [], self.sample_colors, None
            )
            plot_pressure_volume_multi(self.fractal_pressure_plot, [], [], self.sample_colors)
            self.fractal_pressure_region = None
            self._fractal_pressure_plot_signature = None
            self._refresh_fractal_summary()
            return

        if pressure_region is None:
            pressure_region = self._clamp_pressure_region(
                list(DEFAULT_FRACTAL_PRESSURE_REGION), pressure_values
            )
        self.fractal_results = self._calculate_fractal_results(*pressure_region)
        active = self._active_fractal_result()
        if refresh_scaling_plot:
            self._fractal_fit_items = plot_fractal_dimension_multi(
                self.fractal_plot,
                self.fractal_results,
                self.visible_results,
                self.sample_colors,
                self.active_index if self.results else None,
            )
            self._add_fractal_fit_regions()
        else:
            update_fractal_fit_items(self._fractal_fit_items, active)
        # During a drag of the pressure selection, keep the lower plot alive:
        # rebuilding it would remove the item currently holding the mouse.
        if refresh_pressure_plot:
            plot_pressure_volume_multi(
                self.fractal_pressure_plot,
                self.results,
                self.visible_results,
                self.sample_colors,
            )
            self.fractal_pressure_region = None
            self._add_fractal_pressure_region(pressure_region, pressure_values)
            self._fractal_pressure_plot_signature = signature
        self._refresh_fractal_summary()
        # Re-highlight only what was redrawn here; restyling every plot of the
        # window on each step of a drag is what made dragging stutter.
        if refresh_scaling_plot:
            sample_index = self.active_index if 0 <= self.active_index < len(self.results) else None
            set_sample_curve_selected_plots(sample_index, self.fractal_plot, self.fractal_pressure_plot)

    def _active_fractal_result(self):
        if 0 <= self.active_index < len(self.fractal_results):
            return self.fractal_results[self.active_index]
        return None

    def _fractal_user_range(self, key: str):
        """Fit limits the user set for the active sample, None when following the data."""
        if not 0 <= self.active_index < len(self.results):
            return None
        return self._fractal_user_ranges.get(id(self.results[self.active_index]), {}).get(key)

    @property
    def fractal_backbone_range(self):
        return self._fractal_user_range("backbone")

    @property
    def fractal_percolation_range(self):
        return self._fractal_user_range("percolation")

    def _calculate_fractal_results(self, pressure_min: float, pressure_max: float) -> list:
        """Every sample has its own fit limits; unset limits follow its own data."""
        if not self.results:
            return []
        loaded = {id(result) for result in self.results}
        self._fractal_user_ranges = {
            key: value for key, value in self._fractal_user_ranges.items() if key in loaded
        }
        analyses = []
        for result in self.results:
            user = self._fractal_user_ranges.get(id(result), {})
            analyses.append(calculate_fractal_dimension(
                result, pressure_min, pressure_max, user.get("backbone"), user.get("percolation")
            ))

        def effective(fit):
            if np.isfinite(fit.lower) and np.isfinite(fit.upper) and 0 < fit.lower < fit.upper:
                return (float(fit.lower), float(fit.upper))
            return None

        active = analyses[self.active_index if 0 <= self.active_index < len(analyses) else 0]
        # The two regions drawn in the plot belong to the active sample.
        self._fractal_effective_ranges = (effective(active.backbone), effective(active.percolation))
        return analyses

    def _current_fractal_pressure_region(self) -> list[float] | None:
        if self.fractal_pressure_region is None:
            return None
        try:
            left, right = self.fractal_pressure_region.getRegion()
        except RuntimeError:
            return None
        return sorted([10.0 ** float(left), 10.0 ** float(right)])

    def _add_fractal_pressure_region(self, values, pressure_values: np.ndarray) -> None:
        lo, hi = self._clamp_pressure_region(list(values), pressure_values)
        region = self._make_selection_region(
            [float(np.log10(lo)), float(np.log10(hi))],
            bounds=[
                float(np.log10(np.nanmin(pressure_values))),
                float(np.log10(np.nanmax(pressure_values))),
            ],
            movable=True,
        )
        region.setZValue(9000)
        region.sigRegionChanged.connect(self._queue_fractal_pressure_update)
        region.sigRegionChangeFinished.connect(self._queue_fractal_pressure_update)
        self.fractal_pressure_plot.addItem(region, ignoreBounds=True)
        self.fractal_pressure_region = region
        self.fractal_pressure_endpoints.attach(region, pressure_values)

    def _add_fractal_fit_regions(self) -> None:
        """Backbone limits are two green lines, percolation limits two blue lines."""
        self._fractal_fit_regions = {}
        styles = {
            "backbone": (FRACTAL_BACKBONE_COLOR, DISTRIBUTION_REGION_LINE_HOVER_COLOR, (22, 163, 74)),
            "percolation": (FRACTAL_PERCOLATION_COLOR, REGION_LINE_HOVER_COLOR, (37, 99, 235)),
        }
        for (key, (color, hover_color, rgb)), limits in zip(styles.items(), self._fractal_effective_ranges):
            if limits is None:
                continue
            region = self._make_selection_region(
                [float(np.log10(limits[0])), float(np.log10(limits[1]))],
                movable=True,
                line_color=color,
                hover_line_color=hover_color,
                fill_color=(*rgb, 14),
                hover_fill_color=(*rgb, 30),
            )
            region.setZValue(8500 if key == "backbone" else 8400)
            region.sigRegionChanged.connect(self._on_fractal_fit_region_changed)
            self.fractal_plot.addItem(region, ignoreBounds=True)
            self._fractal_fit_regions[key] = region

    def _on_fractal_fit_region_changed(self, region=None) -> None:
        for key, item in self._fractal_fit_regions.items():
            if item is not region:
                continue
            try:
                left, right = sorted(float(value) for value in item.getRegion())
            except RuntimeError:
                return
            if 0 <= self.active_index < len(self.results):
                sample = id(self.results[self.active_index])
                self._fractal_user_ranges.setdefault(sample, {})[key] = (10.0 ** left, 10.0 ** right)
        if not self._fractal_update_timer.isActive():
            self._fractal_update_timer.start()

    def _queue_fractal_pressure_update(self) -> None:
        # Moving the pressure selection changes Pt and the volume baseline.
        self._fractal_scaling_refresh_pending = True
        if not self._fractal_update_timer.isActive():
            self._fractal_update_timer.start()

    def _update_fractal_selection(self) -> None:
        if self.fractal_pressure_region is None:
            return
        self.update_fractal_dimension(
            refresh_pressure_plot=False,
            refresh_scaling_plot=self._fractal_scaling_refresh_pending,
        )

    def _reset_fractal_fit_ranges(self) -> None:
        """Back to the default limits for the active sample only."""
        if 0 <= self.active_index < len(self.results):
            self._fractal_user_ranges.pop(id(self.results[self.active_index]), None)
        self.update_fractal_dimension(refresh_pressure_plot=False)

    @staticmethod
    def _fractal_fit_text(title: str, color: str, fit) -> str:
        if fit.is_valid:
            body = f"D = {fit.dimension:.3f}"
        elif np.isfinite(fit.lower):
            body = tr("区间内数据点不足")
        else:
            body = "—"
        return f'<span style="color:{color};font-weight:600;">■ {title}</span> {body}'

    def _refresh_fractal_summary(self) -> None:
        active = self._active_fractal_result()
        if active is None or not np.isfinite(active.threshold_pressure_psia):
            self.fractal_summary_label.setText(active.warning if active is not None and active.warning else "—")
        else:
            parts = [
                self._fractal_fit_text(tr("骨架形成区"), FRACTAL_BACKBONE_COLOR, active.backbone),
                self._fractal_fit_text(tr("逾渗区"), FRACTAL_PERCOLATION_COLOR, active.percolation),
            ]
            if active.warning:
                parts.append(active.warning)
            self.fractal_summary_label.setText("    ".join(parts))
        self.fractal_table_controller.refresh()

    def _clear_mayer_stowe(self) -> None:
        self.mayer_stowe_results = []
        plot_mayer_stowe_multi(
            self.mayer_stowe_cumulative_plot,
            self.mayer_stowe_incremental_plot,
            [],
            [],
            self.sample_colors,
        )

    def _refresh_mayer_stowe(self, pressure_min: float, pressure_max: float) -> None:
        self.mayer_stowe_results = [
            calculate_mayer_stowe(result, pressure_min, pressure_max) for result in self.results
        ]
        plot_mayer_stowe_multi(
            self.mayer_stowe_cumulative_plot,
            self.mayer_stowe_incremental_plot,
            self.mayer_stowe_results,
            self.visible_results,
            self.sample_colors,
        )
        self._apply_active_sample_curve_selection()

    def _refresh_all_metric_tables(self, pressure_min: float, pressure_max: float) -> None:
        self.segment_metrics = {
            id(result): metrics_for_pressure_range(result, pressure_min, pressure_max)
            for result in self.results
        }
        self.analysis_table_controller.refresh()
        for index, result in enumerate(self.results):
            if index >= len(self.metric_tables):
                continue
            table = self.metric_tables[index]
            metrics = self.segment_metrics[id(result)]
            if index < self.selected_pore_volume_table.rowCount():
                item = self.selected_pore_volume_table.item(index, 1)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.selected_pore_volume_table.setItem(index, 1, item)
                item.setText(f"{metrics.pore_volume:.6g}")
            summary_rows = [
                (tr("文件"), self._display_text(result.metadata.get("file_name"))),
                (tr("样品名称"), self._display_text(result.metadata.get("sample_name"))),
                (tr("空白校正"), result.metadata.get("blank_correction_label") or tr("无")),
                (tr("测试人员"), self._display_text(result.metadata.get("operator"))),
                (tr("提交者"), self._display_text(result.metadata.get("submitter"))),
                (tr("测试时间"), self._display_text(result.metadata.get("created"))),
                (tr("测试仪器"), self._display_text(result.metadata.get("instrument_name"))),
                (tr("测试软件"), self._software_display_text(result)),
                (
                    tr("膨胀计常数"),
                    "—" if result.metadata.get("source_format") == "prm"
                    else f"{result.metadata.get('penetrometer_constant_uL_per_pF', 0.0):.6g} uL/pF",
                ),
                (tr("样品质量"), f"{result.metadata.get('sample_mass_g', 0.0):.6g} g"),
                (tr("数据点数"), str(result.data_point_count)),
            ]
            for row_index in range(table.rowCount()):
                table.removeCellWidget(row_index, 1)
            table.setRowCount(len(summary_rows))

            for row_index, (name, value) in enumerate(summary_rows):
                table.setItem(row_index, 0, QtWidgets.QTableWidgetItem(name))
                item = QtWidgets.QTableWidgetItem(value)
                table.setItem(row_index, 1, item)
                if name == tr("空白校正"):
                    table.setCellWidget(row_index, 1, self._make_blank_combo(index, result))

    def _make_blank_combo(self, index: int, result) -> QtWidgets.QComboBox:
        """空白校正下拉：无 / 文件内嵌空白 / 已选外部空白 / 选择空白文件…"""
        combo = QtWidgets.QComboBox()
        combo.setObjectName("blankCorrectionCombo")
        combo.addItem(tr("无"), "none")
        embedded = result.metadata.get("blank_embedded_label")
        if embedded:
            combo.addItem(tr("{0}（文件内嵌）", embedded), "file")
        source = result.metadata.get("blank_correction_source", "none")
        if source == "external":
            combo.addItem(result.metadata.get("blank_correction_label") or tr("外部空白"), "external")
        combo.addItem(tr("选择空白文件…"), "browse")
        combo.setCurrentIndex(max(combo.findData(source), 0))
        combo.setToolTip(tr("选择用于扣除的空白（背景）数据；默认采用文件测试时设置的空白。"))
        # activated fires only on user interaction. The handler rebuilds this
        # table (and this combo), so run it after the signal has returned.
        combo.activated.connect(
            lambda position, i=index, c=combo: QtCore.QTimer.singleShot(
                0, lambda kind=c.itemData(position): self.on_blank_correction_selected(i, kind)))
        return combo

    def _choose_blank_file(self, start_dir: str) -> str:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("选择空白校正文件"), start_dir, tr("压汞文件 (*.SMP *.smp *.PRM *.prm)"))
        return path

    def on_blank_correction_selected(self, index: int, kind: str) -> None:
        if not (0 <= index < len(self.results)):
            return
        result = self.results[index]
        smp = result.raw_smp
        if smp is None or kind == "external":
            return
        previous = smp.blank_selection
        try:
            if kind == "browse":
                path = self._choose_blank_file(os.path.dirname(smp.file_path))
                if not path:
                    self._refresh_visibility_dependent_ui()
                    return
                smp.blank_selection = blank_curve_from_smp(path)
            else:
                smp.blank_selection = None if kind == "none" else "file"
            updated = self._calculate_sample_with_parameters(
                index,
                float(result.metadata.get("adv_contact_angle_deg")),
                float(result.metadata.get("surface_tension_dynes_cm")),
            )
        except Exception as exc:
            smp.blank_selection = previous
            self._refresh_visibility_dependent_ui()
            self.statusBar().showMessage(tr("空白校正未更改：{0}", exc), 8000)
            return
        self._replace_sample_result(index, updated)
        self._restore_parameter_cells(index)
        self._refresh_visibility_dependent_ui()
        self.statusBar().showMessage(
            tr("空白校正：{0}", updated.metadata.get('blank_correction_label') or tr('无')), 5000)

    @staticmethod
    def _summary_value_text(template: str, *values: float) -> str:
        if not all(np.isfinite(value) for value in values):
            return "—"
        return template.format(*values)

    @staticmethod
    def _display_text(value) -> str:
        text = str(value or "").strip()
        return text if text else tr("未记录")

    @staticmethod
    def _format_parameter_value(value, suffix: str) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ""
        if suffix == "deg":
            return f"{number:.6g}°"
        return f"{number:.6g}"

    def _metric_parameter_text(self, result, value_key: str, suffix: str) -> str:
        value = self._format_parameter_value(result.metadata.get(value_key), suffix)
        return f"{value} {suffix}" if suffix != "deg" and value else value

    def _software_display_text(self, result) -> str:
        name = str(result.metadata.get("analysis_software") or "").strip()
        version = str(result.metadata.get("analysis_software_version") or "").strip()
        if name and version:
            return f"{name} {version}"
        if name:
            return name
        return self._display_text(result.metadata.get("software_version"))

    def _update_distribution_selection(self, pressure_min: float, pressure_max: float) -> None:
        if self.result is None or self.distribution_selected_curve is None:
            return
        if self.active_index >= len(self.visible_results) or not self.visible_results[self.active_index]:
            self._clear_distribution_selection_data()
            if self.distribution_region is not None:
                self.distribution_region.setVisible(False)
            self._hide_distribution_region_labels()
            return

        lo, hi = sorted((float(pressure_min), float(pressure_max)))
        # The blue range lives on a pore-size axis; against pressure the lower plot shows it.
        diameter_region = (None if self.distribution_x_mode == "pressure"
                           else self._diameter_from_pressure_range(self.result, lo, hi))
        if diameter_region is None:
            self._clear_distribution_selection_data()
            if self.distribution_region is not None:
                self.distribution_region.setVisible(False)
            self._hide_distribution_region_labels()
            return

        active_bounds = self._active_diameter_bounds()
        if active_bounds is not None:
            diameter_region[0] = max(active_bounds[0], min(diameter_region[0], active_bounds[1]))
            diameter_region[1] = max(active_bounds[0], min(diameter_region[1], active_bounds[1]))

        if self.distribution_region is not None:
            self._set_distribution_region(diameter_region[0], diameter_region[1], visible=True)

        if not self._distribution_branches_for(self.result)[0]:
            # Only the extrusion branch of this sample is drawn: nothing to highlight.
            self._clear_distribution_selection_data()
            return
        branch_mask, values = distribution_values(self.result, self.distribution_y_mode)
        mask = branch_mask & (self.result.pressure >= lo) & (self.result.pressure <= hi)

        curve_x, curve_y = self._selected_distribution_curve_from_full_curve(diameter_region[0], diameter_region[1])
        self.distribution_selected_curve.setData(curve_x, curve_y)

        if not np.any(mask):
            if self.distribution_selected_points is not None:
                self.distribution_selected_points.setData([], [])
            return

        x_values = self.result.diameter[mask]
        y_values = values[mask]
        order = np.argsort(x_values)
        x_values = x_values[order]
        y_values = y_values[order]

        if self.distribution_selected_points is not None:
            self.distribution_selected_points.setData(x_values, y_values)

    def _selected_distribution_curve_from_full_curve(
        self,
        diameter_min: float,
        diameter_max: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        if self.active_index >= len(self.distribution_curve_data):
            return np.array([]), np.array([])
        data = self.distribution_curve_data[self.active_index]
        if not data:
            return np.array([]), np.array([])
        return clip_log_curve_to_range(
            data["curve_x"],
            data["curve_y"],
            float(diameter_min),
            float(diameter_max),
        )

    def _clear_distribution_selection_data(self) -> None:
        if self.distribution_selected_curve is not None:
            self.distribution_selected_curve.setData([], [])
        if self.distribution_selected_points is not None:
            self.distribution_selected_points.setData([], [])

def _resource_path(relative_path: str) -> Path:
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return bundle_root / relative_path


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _app_icon() -> QtGui.QIcon:
    icon_path = _resource_path(f"assets/{APP_ICON_FILE}")
    return QtGui.QIcon(str(icon_path)) if icon_path.exists() else QtGui.QIcon()


def run(argv: list[str] | None = None) -> int:
    _set_windows_app_id()
    QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    app = QtWidgets.QApplication(argv or sys.argv)
    app.setApplicationName("MercurySmpAnalyzerZh")
    app.setApplicationDisplayName("")
    app.setStyle("windowsvista")
    app.setFont(QtGui.QFont("Microsoft YaHei UI", 9))
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = MainWindow()
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.show()
    exec_func = getattr(app, "exec", app.exec_)
    return exec_func()
