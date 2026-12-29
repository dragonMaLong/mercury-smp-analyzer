"""Interface language: catalogue completeness, live switching, persistence, exports."""
import ast
import io
import json
import re
import unicodedata
from pathlib import Path

import pytest

from mercury_app import i18n

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT.parent
CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff00-\uffef]")
PLACEHOLDER = re.compile(r"\{\d*(?:![rsa])?(?::[^{}]*)?\}")
# Not interface text: the framework itself, and keywords matched against release asset names.
DATA_ONLY = {"i18n.py": None, "update_checker.py": {"中文", "压汞"}}
SMP_FILES = [DATA / name for name in ("2-M5G2.SMP", "1-6.SMP")]


@pytest.fixture(autouse=True)
def chinese_afterwards():
    yield
    i18n.set_language("zh")


def catalogue() -> dict[str, str]:
    return json.loads((ROOT / "mercury_app" / "locales" / "en.json").read_text(encoding="utf-8"))


def source_strings() -> dict[str, str]:
    """Chinese texts passed to tr() and Chinese constants translated where they are used."""
    found: dict[str, str] = {}
    for path in sorted((ROOT / "mercury_app").rglob("*.py")):
        skipped = DATA_ONLY.get(path.name, set())
        if skipped is None:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            text = None
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr" and node.args:
                if isinstance(node.args[0], ast.Constant):
                    text = node.args[0].value
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and CJK.search(node.value):
                child, parent = node, parents.get(node)
                while parent is not None and not isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    child, parent = parent, parents.get(parent)
                inside = parent is not None and ((child is parent.body) if isinstance(parent, ast.Lambda) else child in parent.body)
                if not inside and not isinstance(parents.get(node), ast.Expr):
                    text = node.value
            if isinstance(text, str) and CJK.search(text) and text not in skipped:
                found.setdefault(text, f"{path.relative_to(ROOT)}:{node.lineno}")
    return found


def test_every_interface_text_has_an_english_translation():
    translations = catalogue()
    missing = {text: where for text, where in source_strings().items() if not translations.get(text)}
    assert missing == {}, "add these texts to mercury_app/locales/en.json"


def test_no_chinese_text_inside_a_function_bypasses_tr():
    """A Chinese literal in a function body is shown or compared; both must go through tr()."""
    bare = []
    for path in sorted((ROOT / "mercury_app").rglob("*.py")):
        if DATA_ONLY.get(path.name, set()) is None:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and CJK.search(node.value)):
                continue
            parent = parents.get(node)
            if isinstance(parent, ast.Expr):  # docstring
                continue
            if isinstance(parent, ast.Call) and getattr(parent.func, "id", None) in ("tr", "_fill") and parent.args[0] is node:
                continue
            if isinstance(parent, ast.Call) and getattr(parent.func, "attr", None) == "trc" and parent.args[1] is node:
                continue  # a wording that depends on where it is shown
            child, scope = node, parent
            while scope is not None and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                child, scope = scope, parents.get(scope)
            if scope is None:
                continue  # module or class level: a source-language key, translated where it is shown
            if not isinstance(scope, ast.Lambda) and child not in scope.body:
                continue  # default argument or decorator
            bare.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.value[:30]}")
    assert bare == []


def test_translations_keep_placeholders_line_breaks_and_markup():
    for zh, en in catalogue().items():
        strip = lambda text: text.replace("{{", "").replace("}}", "")
        assert sorted(PLACEHOLDER.findall(strip(zh))) == sorted(PLACEHOLDER.findall(strip(en))), zh
        assert zh.count("\n") == en.count("\n"), zh
        tags = lambda text: sorted(tag for tag in re.findall(r"<[^>]+>", text) if tag != "<br>")
        assert tags(zh) == tags(en), zh
        assert CJK.search(en) is None, en


def test_english_texts_map_back_to_one_chinese_source():
    # Switching back from English looks the source up by the English text.
    by_english: dict[str, list[str]] = {}
    for zh, en in catalogue().items():
        if not zh.startswith("toolbar" + i18n.CONTEXT_SEPARATOR):  # toolbar buttons retain their source keys
            by_english.setdefault(en, []).append(zh)
    norm = lambda text: re.sub(r"\s", "", unicodedata.normalize("NFKC", text))
    # "入汞" is written only into exported files, which are never switched back.
    assert {en: zh for en, zh in by_english.items() if len({norm(z) for z in zh}) > 1} == {"Intrusion": ["入汞", "进汞"]}


def test_tr_formats_and_falls_back_to_chinese():
    assert i18n.tr("可导入 {0} 个，待导入 {1} 个", 3, 0) == "可导入 3 个，待导入 0 个"
    i18n.set_language("en")
    assert i18n.tr("可导入 {0} 个，待导入 {1} 个", 3, 0) == "3 available, 0 to import"
    assert i18n.tr("某段不在目录中的文字") == "某段不在目录中的文字"
    i18n.set_language("xx")  # unknown languages fall back to Chinese
    assert i18n.current_language() == "zh"


def test_shown_texts_round_trip_including_values():
    for zh in ("导入文件", "可导入 3 个，待导入 0 个", "正在下载软件更新... 1.5 / 3.0 MB"):
        en = i18n.retranslate_text(zh, "zh", "en")
        assert CJK.search(en) is None, en
        assert i18n.retranslate_text(en, "en", "zh") == zh
    assert i18n.retranslate_text("A.SMP", "zh", "en") == "A.SMP"


def visible_texts(window) -> list[str]:
    """Texts a user can read: widgets, items, headers, tooltips and plot labels."""
    import pyqtgraph as pg
    from PyQt5 import QtWidgets

    texts = [window.windowTitle(), window.statusBar().currentMessage()]
    for widget in [window, *window.findChildren(QtWidgets.QWidget)]:
        texts += [widget.toolTip(), widget.windowTitle()]
        for action in widget.actions():
            texts += [action.text(), action.toolTip()]
        if isinstance(widget, (QtWidgets.QLabel, QtWidgets.QAbstractButton)):
            texts.append(widget.text())
        if isinstance(widget, QtWidgets.QGroupBox):
            texts.append(widget.title())
        if isinstance(widget, QtWidgets.QLineEdit):
            texts.append(widget.placeholderText())
        if isinstance(widget, QtWidgets.QComboBox):
            texts += [widget.itemText(i) for i in range(widget.count())]
        if isinstance(widget, QtWidgets.QTabBar):
            texts += [widget.tabText(i) for i in range(widget.count())]
            texts += [widget.tabToolTip(i) for i in range(widget.count())]
        if isinstance(widget, QtWidgets.QTableWidget):
            for column in range(widget.columnCount()):
                item = widget.horizontalHeaderItem(column)
                texts += [item.text(), item.toolTip()] if item else []
            for row in range(widget.rowCount()):
                item = widget.verticalHeaderItem(row)
                texts += [item.text()] if item else []
                for column in range(widget.columnCount()):
                    item = widget.item(row, column)
                    texts += [item.text(), item.toolTip()] if item else []
        if isinstance(widget, pg.GraphicsView) and widget.scene() is not None:
            for item in widget.scene().items():
                if isinstance(item, pg.AxisItem):
                    texts.append(item.labelText)
                elif isinstance(item, pg.LabelItem):
                    texts.append(item.text)
                elif isinstance(item, pg.TextItem):
                    texts.append(item.textItem.toPlainText())
    return [text for text in texts if isinstance(text, str) and text]


def loaded_window(tmp_path):
    from test_prm_import import _write_prm
    from mercury_app.ui.main_window import MainWindow

    window = MainWindow()
    files = [_write_prm(tmp_path / "quanta.prm"), *(path for path in SMP_FILES if path.is_file())]
    window.load_files(files)
    return window


def visit_every_page(window):
    for tabs in (window.analysis_tabs, window.detail_tabs, window.mayer_stowe_plot_tabs):
        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
    for button in window.rock_core_page.chart_buttons.values():
        button.click()


def chinese_left(window):
    """Chinese texts still shown, apart from sample names and notes written when the file was imported."""
    names = set()
    for result in window.results:
        names |= {str(result.metadata.get(key, "")) for key in ("file_name", "sample_name", "file_path")}
    return sorted({text for text in visible_texts(window)
                   if CJK.search(text) and not any(name and name in text for name in names)})


def test_switch_translates_the_whole_window_without_restart(tmp_path):
    window = loaded_window(tmp_path)
    visit_every_page(window)
    chinese = sorted(set(visible_texts(window)))
    window.set_interface_language("en")
    visit_every_page(window)
    assert chinese_left(window) == []
    assert window.windowTitle().startswith("MIP Analysis-DragonScience v")
    window.set_interface_language("zh")
    visit_every_page(window)
    assert sorted(set(visible_texts(window))) == chinese


def test_compact_english_controls_fit_after_switch_and_restart(qt_runtime, request):
    from mercury_app.ui.main_window import ANGLE_COLUMN, TENSION_COLUMN, MainWindow, QtCore, QtGui, QtWidgets

    # Match the desktop entry point; the headless Qt fallback uses a different font.
    previous_font = qt_runtime.font()
    request.addfinalizer(lambda: qt_runtime.setFont(previous_font))
    qt_runtime.setFont(QtGui.QFont("Microsoft YaHei UI", 9))
    first = MainWindow()
    first.set_interface_language("en")
    for window in (first, MainWindow()):
        window.setAttribute(QtCore.Qt.WA_DontShowOnScreen)
        window.show()
        qt_runtime.processEvents()
        assert [button.text() for button in window._toolbar_buttons] == ["Import", "Export", "Update"]
        header = window.sample_list.horizontalHeader()
        for column in (ANGLE_COLUMN, TENSION_COLUMN):
            assert header.sectionSize(column) >= header.sectionSizeHint(column)
        for button, expected in ((window.distribution_apply_all_button, "Apply all"),
                                 (window.distribution_all_default_button, "Reset all")):
            assert button.text() == expected
            assert button.width() >= button.sizeHint().width()
        window.analysis_tabs.setCurrentIndex(2)
        qt_runtime.processEvents()
        panel = window.pore_parameter_panel
        assert panel.viewport().width() >= panel.widget().sizeHint().width()
        assert panel.horizontalScrollBar().maximum() == 0
        for spin in panel.findChildren(QtWidgets.QDoubleSpinBox):
            longest = max(spin.fontMetrics().horizontalAdvance(spin.textFromValue(value))
                          for value in (spin.minimum(), spin.maximum()))
            assert spin.lineEdit().width() >= longest + 4
        window.close()


def test_choice_is_saved_and_used_at_next_start(tmp_path):
    from mercury_app.ui.main_window import MainWindow

    MainWindow().set_interface_language("en")
    i18n.set_language("zh")  # as after a restart, before the saved choice is read
    restarted = loaded_window(tmp_path)
    assert i18n.current_language() == "en"
    visit_every_page(restarted)
    assert chinese_left(restarted) == []


def test_tables_keep_their_columns_and_inputs_in_english(tmp_path):
    """Headers are looked up by their Chinese key; the look-ups must not depend on the language."""
    window = loaded_window(tmp_path)
    page = window.rock_core_page
    values = {language: None for language in ("zh", "en")}
    for language in values:
        window.set_interface_language(language)
        window.analysis_tabs.setCurrentWidget(page)  # the page calculates when it is shown
        result = window.results[0]
        values[language] = (page._suggested_pd(result), len(page._table_values(0, result)),
                            [len(controller.headers) for controller in window.result_table_controllers])
    assert values["zh"] == values["en"]
    assert values["en"][0] is not None


def test_settings_dialog_offers_language_first_and_switches_immediately(tmp_path):
    from PyQt5 import QtWidgets
    from mercury_app.ui.export_settings import AppSettingsDialog

    window = loaded_window(tmp_path)
    dialog = AppSettingsDialog(window, window.app_settings, "9.9.9", language_changed=window.set_interface_language)
    assert "Language" in dialog.findChildren(QtWidgets.QGroupBox)[0].title()
    combo = dialog.language_combo
    assert [combo.itemText(i) for i in range(combo.count())] == ["简体中文", "English"]

    def dialog_texts():
        texts = [dialog.windowTitle()]
        for widget in dialog.findChildren(QtWidgets.QWidget):
            texts.append(widget.toolTip())
            if isinstance(widget, (QtWidgets.QLabel, QtWidgets.QAbstractButton)):
                texts.append(widget.text())
            if isinstance(widget, QtWidgets.QGroupBox):
                texts.append(widget.title())
            if isinstance(widget, QtWidgets.QComboBox) and widget is not combo:
                texts += [widget.itemText(i) for i in range(widget.count())]
        return sorted(text for text in texts if text)

    chinese = dialog_texts()
    for _ in range(2):  # repeated switches in one open dialog
        combo.setCurrentIndex(combo.findData("en"))
        assert i18n.current_language() == "en"
        assert [text for text in dialog_texts() if CJK.search(text)] == []
        combo.setCurrentIndex(combo.findData("zh"))
        assert dialog_texts() == chinese
    dialog.deleteLater()


def test_english_exports_have_no_chinese_labels(tmp_path):
    from openpyxl import load_workbook
    from mercury_app.core.excel_export import export_results_xlsx
    from mercury_app.core.pdf_export import build_report_from_window

    window = loaded_window(tmp_path)
    window.set_interface_language("en")
    # Notes written while the file was imported keep the import language; reload in English.
    window.load_files([Path(result.metadata["file_path"]) for result in window.results])
    names = set()
    for result in window.results:
        names |= {str(result.metadata.get(key, "")) for key in ("file_name", "sample_name", "file_path")}
    foreign = lambda value: isinstance(value, str) and CJK.search(value) and not any(n and n in value for n in names)

    report = build_report_from_window(window, list(window.results), "9.9.9", include_figures=False)
    left = [report.title, report.subtitle, report.footnote]
    for table in report.tables:
        left += [table.title, table.note, *table.row_labels]
        left += [cell for _label, cells in table.columns for cell in cells]
    assert sorted({text for text in left if foreign(text)}) == []

    path = tmp_path / "export.xlsx"
    export_results_xlsx(list(window.results), path, result_tables=report.tables[2:], cavity_tables=report.cavity)
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    left = [sheet.title for sheet in workbook.worksheets if CJK.search(sheet.title)]
    for sheet in workbook.worksheets:
        left += [value for row in sheet.iter_rows(values_only=True) for value in row if foreign(value)]
    workbook.close()
    assert sorted(set(left)) == []
