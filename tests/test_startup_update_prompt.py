"""The automatic update check offers a new version, with its notes, once per version."""
from types import SimpleNamespace

from mercury_app.ui.main_window import MainWindow, QtWidgets


def _info(version="1.2.0", update=True):
    return SimpleNamespace(current_version="1.1.9", latest_version=version, update_available=update,
                           release_notes="1. 新增 PRM 导入\n2. 新增退汞曲线", asset_name="x.exe")


def test_startup_prompt_shows_notes_once_per_version(monkeypatch):
    window = MainWindow()
    window.show()
    asked, installed, answer = [], [], [False]
    monkeypatch.setattr(window, "_ask_startup_update", lambda info: asked.append(info.latest_version) or answer[0])
    monkeypatch.setattr(window, "_download_and_install_update", lambda info: installed.append(info.latest_version))
    manual = []
    monkeypatch.setattr(window, "_show_update_available_dialog", lambda info: manual.append(info.latest_version))

    window._on_update_check_finished(_info(), manual=False)          # "稍后" or the × button
    assert asked == ["1.2.0"] and installed == []
    assert window._available_update_info is not None                 # the icon still offers the update
    window._on_update_check_finished(_info(), manual=False)          # next start: not asked again
    assert asked == ["1.2.0"]
    window._on_update_check_finished(_info(), manual=True)           # the manual check still shows its dialog
    assert manual == ["1.2.0"] and asked == ["1.2.0"]

    answer[0] = True                                                 # a newer version is offered again
    window._on_update_check_finished(_info("1.2.1"), manual=False)
    assert asked == ["1.2.0", "1.2.1"] and installed == ["1.2.1"]
    window._on_update_check_finished(_info(update=False), manual=False)
    assert asked == ["1.2.0", "1.2.1"]
    window.close()


def test_startup_prompt_text_contains_the_release_notes(monkeypatch):
    window = MainWindow()
    shown = {}

    def fake_exec(box):
        shown["text"] = box.text() + "\n" + box.informativeText()
        shown["buttons"] = [button.text() for button in box.buttons()]
        return 0

    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", fake_exec)
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", fake_exec, raising=False)
    assert window._ask_startup_update(_info()) is False
    assert "v1.2.0" in shown["text"] and "新增 PRM 导入" in shown["text"] and "新增退汞曲线" in shown["text"]
    assert shown["buttons"] == ["更新", "稍后"]
    window.close()
