"""BET-style gear settings, adapted to mercury intrusion analysis."""
from __future__ import annotations

import math
from pathlib import Path

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from mercury_app.core.export_settings import AppSettings, EXPORT_FORMATS, EXPORT_SECTIONS
from mercury_app.i18n import LANGUAGES, current_language, tr

CONTACT_EMAIL = "kuailelong101@163.com"


def make_gear_icon(size: int = 28, color: str = "#475569") -> QtGui.QIcon:
    pixmap = QtGui.QPixmap(size, size)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    c = size / 2.0
    gear = QtGui.QPainterPath()
    gear.setFillRule(QtCore.Qt.OddEvenFill)
    points = []
    for k in range(8):
        base = 2 * math.pi * k / 8
        for angle, radius in ((base - math.pi / 8 + .05, size * .34),
                              (base - math.pi / 8 * .45, size * .46),
                              (base + math.pi / 8 * .45, size * .46),
                              (base + math.pi / 8 - .05, size * .34)):
            points.append(QtCore.QPointF(c + radius * math.cos(angle), c + radius * math.sin(angle)))
    gear.addPolygon(QtGui.QPolygonF(points))
    gear.closeSubpath()
    gear.addEllipse(QtCore.QPointF(c, c), size * .15, size * .15)
    painter.setPen(QtCore.Qt.NoPen)
    painter.setBrush(QtGui.QColor(color))
    painter.drawPath(gear)
    painter.end()
    return QtGui.QIcon(pixmap)


class AppSettingsDialog(QtWidgets.QDialog):
    def __init__(self, parent, current: AppSettings, version: str,
                 import_directory: Path | None = None, language_changed=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("设置"))
        self.setMinimumWidth(460)
        self._import_directory = import_directory
        self._language_changed = language_changed
        layout = QtWidgets.QVBoxLayout(self)
        # Wrapped labels (longer in English) keep their full height.
        layout.setSizeConstraint(QtWidgets.QLayout.SetMinimumSize)

        # First, and labelled in both languages, so it is found without reading Chinese.
        language_box = QtWidgets.QGroupBox(tr("语言 / Language"))
        language_form = QtWidgets.QFormLayout(language_box)
        self.language_combo = QtWidgets.QComboBox()
        for code, name in LANGUAGES.items():
            self.language_combo.addItem(name, code)
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(current_language())))
        self.language_combo.setToolTip(tr("选择后立即生效，下次启动保持此语言"))
        self.language_combo.currentIndexChanged.connect(self._on_language_selected)
        language_form.addRow(tr("界面语言 / Language"), self.language_combo)
        layout.addWidget(language_box)

        export_box = QtWidgets.QGroupBox(tr("导出设置"))
        export_form = QtWidgets.QFormLayout(export_box)
        self.format_combo = QtWidgets.QComboBox()
        for key, label in EXPORT_FORMATS.items():
            self.format_combo.addItem(tr(label), key)
        self.format_combo.setCurrentIndex(max(0, self.format_combo.findData(current.export_format)))
        export_form.addRow(tr("默认导出格式"), self.format_combo)
        directory_row = QtWidgets.QHBoxLayout()
        self.directory_edit = QtWidgets.QLineEdit(str(current.export_directory))
        self.directory_edit.setReadOnly(True)
        browse = QtWidgets.QPushButton(tr("更改..."))
        browse.clicked.connect(self._choose_directory)
        directory_row.addWidget(self.directory_edit, 1)
        directory_row.addWidget(browse)
        export_form.addRow(tr("默认导出文件夹"), directory_row)
        sections = QtWidgets.QGridLayout()
        self.section_checks = {}
        for index, (key, title) in enumerate(EXPORT_SECTIONS.items()):
            check = QtWidgets.QCheckBox(tr(title))
            check.setChecked(getattr(current, f"export_{key}"))
            self.section_checks[key] = check
            sections.addWidget(check, index // 3, index % 3)
        self.section_checks["core"].setToolTip(tr("包含岩心分析表，以及半径矩法、Φ 矩法、渗透率贡献、正态概率法四张统计表和对应的图。"))
        export_form.addRow(tr("导出时包含"), sections)
        layout.addWidget(export_box)

        display_box = QtWidgets.QGroupBox(tr("结果显示"))
        display_form = QtWidgets.QFormLayout(display_box)
        self.orientation_combo = QtWidgets.QComboBox()
        self.orientation_combo.addItem(tr("样品按列"), True)
        self.orientation_combo.addItem(tr("样品按行"), False)
        self.orientation_combo.setCurrentIndex(0 if current.samples_as_columns else 1)
        self.orientation_combo.setToolTip(tr("控制孔结构结果表和 Excel 分析表的行列方向。"))
        display_form.addRow(tr("结果表方向"), self.orientation_combo)
        layout.addWidget(display_box)

        rock_box = QtWidgets.QGroupBox(tr("岩心分析默认参数"))
        rock_form = QtWidgets.QGridLayout(rock_box)
        rock_form.setColumnStretch(1, 1)
        self.rock_check = QtWidgets.QCheckBox(tr("导入文件时采用下列参数，替代文件内的接触角和表面张力"))
        self.rock_check.setChecked(current.rock_parameters_enabled)
        self.rock_check.setToolTip(
            tr("岩心毛管压力行业常用接触角 140°、表面张力 480 dynes/cm，即 Pc(MPa)·r(μm) = 0.735。\n"
            "勾选后对之后导入的文件生效，并在下次打开软件时继续使用；\n"
            "已导入的样品可在样品列表中修改接触角和表面张力。"))
        rock_form.addWidget(self.rock_check, 0, 0, 1, 3)
        self.rock_angle_spin = QtWidgets.QDoubleSpinBox()
        self.rock_angle_spin.setRange(90.1, 179.9)
        self.rock_angle_spin.setDecimals(1)
        self.rock_angle_spin.setValue(current.rock_contact_angle_deg)
        self.rock_tension_spin = QtWidgets.QDoubleSpinBox()
        self.rock_tension_spin.setRange(100.1, 599.9)
        self.rock_tension_spin.setDecimals(1)
        self.rock_tension_spin.setValue(current.rock_surface_tension_dynes_cm)
        for row, (name, spin, unit) in enumerate((
            (tr("进汞接触角"), self.rock_angle_spin, "°"),
            (tr("汞表面张力"), self.rock_tension_spin, "dynes/cm"),
        ), start=1):
            label = QtWidgets.QLabel(name)
            label.setBuddy(spin)
            spin.setAccessibleName(f"{name} ({unit})")
            rock_form.addWidget(label, row, 0)
            rock_form.addWidget(spin, row, 1)
            rock_form.addWidget(QtWidgets.QLabel(unit), row, 2)
            spin.setEnabled(current.rock_parameters_enabled)
            self.rock_check.toggled.connect(spin.setEnabled)
        layout.addWidget(rock_box)

        about_box = QtWidgets.QGroupBox(tr("关于与反馈"))
        about_layout = QtWidgets.QVBoxLayout(about_box)
        about_layout.addWidget(QtWidgets.QLabel(tr("当前版本：v{0}", version)))
        contact = QtWidgets.QLabel(tr("导入失败或发现问题，请联系：<br><a href=\"mailto:{0}\">{1}</a>", CONTACT_EMAIL, CONTACT_EMAIL))
        contact.setTextFormat(QtCore.Qt.RichText)
        contact.setOpenExternalLinks(True)
        contact.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        contact.setWordWrap(True)
        about_layout.addWidget(contact)
        about_buttons = QtWidgets.QHBoxLayout()
        supported = QtWidgets.QPushButton(tr("查看支持的设备型号"))
        supported.clicked.connect(self._show_supported_instruments)
        about_buttons.addWidget(supported)
        copy = QtWidgets.QPushButton(tr("复制邮箱"))
        copy.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(CONTACT_EMAIL))
        about_buttons.addWidget(copy)
        open_import = QtWidgets.QPushButton(tr("打开上次导入的文件夹"))
        open_import.setEnabled(bool(import_directory and Path(import_directory).is_dir()))
        open_import.clicked.connect(self._open_import_directory)
        about_buttons.addWidget(open_import)
        about_buttons.addStretch(1)
        about_layout.addLayout(about_buttons)
        layout.addWidget(about_box)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText(tr("确定"))
        buttons.button(QtWidgets.QDialogButtonBox.Cancel).setText(tr("取消"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_language_selected(self, _index: int) -> None:
        if self._language_changed is not None:
            self._language_changed(str(self.language_combo.currentData()))

    def _choose_directory(self) -> None:
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, tr("选择默认导出文件夹"), self.directory_edit.text())
        if chosen:
            self.directory_edit.setText(str(Path(chosen)))

    def _show_supported_instruments(self) -> None:
        QtWidgets.QMessageBox.information(self, tr("支持的设备型号"),
            tr("Micromeritics AutoPore / MicroActive\n文件格式：压汞 SMP (.SMP)\n\nQuantachrome（康塔）PoreMaster / PoroWin\n文件格式：压汞 PRM (.PRM)\n\n支持读取入汞/退汞数据、Washburn 参数与样品信息，并计算孔径分布、Mayer-Stowe 和孔结构结果。\n\n不同软件版本的文件可能存在差异；无法导入时可联系 {0}。", CONTACT_EMAIL))

    def _open_import_directory(self) -> None:
        if self._import_directory:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self._import_directory)))

    def values(self) -> AppSettings:
        return AppSettings(str(self.format_combo.currentData()), Path(self.directory_edit.text()),
                           bool(self.orientation_combo.currentData()),
                           self.rock_check.isChecked(), float(self.rock_angle_spin.value()),
                           float(self.rock_tension_spin.value()),
                           **{f"export_{key}": check.isChecked() for key, check in self.section_checks.items()})
