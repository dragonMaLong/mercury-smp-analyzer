"""Optional usage statistics hooks shared by the main window and settings."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from pyqtgraph.Qt import QtCore, QtWidgets

from mercury_app import failed_file_upload
from mercury_app.core import load_smp
from mercury_app.telemetry import TelemetryClient, configured_endpoint, storage_directory
from mercury_app.ui.telemetry_settings import TelemetrySettingsDialog, startup_environment
from mercury_app.ui.usage_timer import UsageTimer
from mercury_app.version import __version__
from mercury_app.i18n import tr


def telemetry_instrument(result) -> str:
    """Map parsed metadata to a fixed category; never return its original text."""
    if getattr(result, "metadata", {}).get("source_format") == "prm":
        return "quantachrome"
    name = str(getattr(result, "metadata", {}).get("instrument_name", "")).casefold()
    if "autopore" in name or "auto pore" in name:
        if re.search(r"\biv\b|\b95\d{2}\b", name):
            return "autopore_iv"
        if re.search(r"\bv\b|\b96\d{2}\b", name):
            return "autopore_v"
        return "autopore_other"
    if "micromeritics" in name:
        return "micromeritics_other"
    return "other"


class TelemetryUiMixin:
    def _init_telemetry(self) -> None:
        """Call once after the window's tabs and status bar have been built."""
        if hasattr(self, "_telemetry_initialized"):
            return
        self._telemetry = None
        self._telemetry_initialized = False
        self._telemetry_closed = False
        self._telemetry_startup_sent = False
        self._usage_timer = None
        self.privacy_button = QtWidgets.QToolButton(self)
        self.privacy_button.setText(tr("隐私设置"))
        self.privacy_button.setAutoRaise(True)
        self.privacy_button.setToolTip(tr("管理可选的压汞软件使用统计"))
        self.privacy_button.clicked.connect(self.show_telemetry_settings)
        self.statusBar().addPermanentWidget(self.privacy_button)
        # Keep the entry point available for a future release, but hide it for now.
        self.privacy_button.hide()
        self.analysis_tabs.currentChanged.connect(lambda index: self._record_feature_view(index, "plot"))
        self.detail_tabs.currentChanged.connect(lambda index: self._record_feature_view(index, "results"))
        QtCore.QTimer.singleShot(800, self._initialize_telemetry)

    def _initialize_telemetry(self) -> None:
        if getattr(self, "_telemetry_closed", False) or getattr(self, "_telemetry_initialized", False):
            return
        self._telemetry_initialized = True
        try:
            storage = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.GenericDataLocation)
            # Explicit application directory keeps IDs/preferences separate from BET.
            directory = storage_directory(storage)
            if directory is None:
                return
            self._telemetry = TelemetryClient(directory, __version__, configured_endpoint())
            self._record_telemetry_startup()
        except Exception:
            # Optional telemetry can never prevent analysis or window startup.
            return

    def show_telemetry_settings(self) -> None:
        client = getattr(self, "_telemetry", None)
        if client is not None and client.storage_busy:
            client.close()
            self._telemetry = None
            self._telemetry_initialized = False
        self._initialize_telemetry()
        client = getattr(self, "_telemetry", None)
        if client is None:
            QtWidgets.QMessageBox.information(self, tr("隐私设置"), tr("无法访问统计设置存储，使用统计保持关闭。"))
            return
        if client.storage_busy:
            QtWidgets.QMessageBox.information(
                self, tr("隐私设置"), tr("使用统计由另一个压汞软件窗口管理，本窗口不会记录或发送统计。\n"
                "请关闭其他压汞软件窗口后，再打开这里管理统计设置。"),
            )
            return
        dialog = TelemetrySettingsDialog(client, self)
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            self._apply_telemetry_consent(dialog.enable_check.isChecked())

    def _apply_telemetry_consent(self, enabled: bool) -> None:
        client = getattr(self, "_telemetry", None)
        if client is None:
            return
        if not client.set_enabled(enabled):
            QtWidgets.QMessageBox.warning(self, tr("隐私设置"), tr("无法保存统计设置，统计已保持关闭。"))
        if client.enabled:
            self._record_telemetry_startup()
        else:
            self._telemetry_startup_sent = False
            if self._usage_timer is not None:
                self._usage_timer.finish()
                self._usage_timer.deleteLater()
                self._usage_timer = None

    def _record_telemetry(self, name: str, **data) -> None:
        client = getattr(self, "_telemetry", None)
        if client is not None:
            try:
                client.record(name, **data)
            except Exception:
                pass

    def _record_telemetry_startup(self) -> None:
        client = getattr(self, "_telemetry", None)
        if client is None or not client.enabled or self._telemetry_startup_sent:
            return
        self._telemetry_startup_sent = True
        self._usage_timer = UsageTimer(self)
        try:
            self._record_telemetry("startup", **startup_environment(self.screen()))
        except Exception:
            pass

    def _record_feature_view(self, index: int, surface: str) -> None:
        features = (
            ("pore_distribution", "mayer_stowe", "pore_structure") if surface == "plot"
            # "分析结果" has no category in the deployed protocol yet; it is not recorded.
            else ("sample_info", None, "selected_pore_volume", "pore_structure")
        )
        if 0 <= index < len(features) and features[index] is not None:
            self._record_telemetry("feature_view", feature=features[index], surface=surface)

    def _load_file_with_telemetry(self, path, loader=None):
        started = time.monotonic()
        error_code = "none"
        result = None
        extension = {".smp": "smp", ".prm": "prm"}.get(Path(path).suffix.lower(), "other")
        parser = {"smp": "micromeritics", "prm": "quantachrome"}.get(extension, "unknown")
        try:
            result = (loader or load_smp)(path)
            if result.data_point_count <= 0:
                error_code = "no_points"
            return result
        except OSError:
            error_code = "io_error"
            raise
        except ValueError:
            error_code = "parse_error"
            raise
        except Exception:
            error_code = "unexpected_error"
            raise
        finally:
            fields = {"instrument": telemetry_instrument(result)} if result is not None else {}
            self._record_telemetry(
                "import_file", extension=extension, parser=parser,
                status="success" if error_code == "none" else "failure", error_code=error_code,
                duration_ms=min(86400000, max(0, int((time.monotonic() - started) * 1000))), **fields,
            )

    def _show_import_failures(self, errors: list[str], failed: list[tuple[str, str]]) -> None:
        """Report files that were not loaded and offer to send them to the developer.

        Nothing is uploaded unless the user presses OK, and the dialog says what that
        sends and where.  The title-bar × (or Esc) closes it without sending.
        """
        from mercury_app.ui.export_settings import CONTACT_EMAIL
        text = "\n".join(errors) + tr("\n\n导入失败或发现问题，请联系：{0}", CONTACT_EMAIL)
        try:
            endpoint = failed_file_upload.upload_endpoint(configured_endpoint())
        except Exception:
            endpoint = ""
        files = [(path, code) for path, code in failed if Path(path).is_file()]
        files = files[:failed_file_upload.MAX_FILES_PER_SEND]
        if not endpoint or not files:
            QtWidgets.QMessageBox.warning(self, tr("部分文件未加载"), text)
            return
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, tr("部分文件未加载"), text,
                                    QtWidgets.QMessageBox.NoButton, self)
        box.setInformativeText(tr("同意把未加载的 {0} 个文件上传到软件开发者的服务器", len(files)))
        send_button = box.addButton("OK", QtWidgets.QMessageBox.AcceptRole)
        # A hidden reject button keeps the title-bar × (and Esc) enabled and makes
        # them close without sending; with one button they would trigger it instead.
        close_button = box.addButton(QtWidgets.QMessageBox.Cancel)
        close_button.hide()
        box.setEscapeButton(close_button)
        box.setDefaultButton(send_button)
        exec_func = getattr(box, "exec", None) or box.exec_
        exec_func()
        if box.clickedButton() is send_button:
            self._send_failed_files(endpoint, files)

    def _send_failed_files(self, endpoint: str, files: list[tuple[str, str]]) -> None:
        """Upload in the background and stay silent, whether or not the files arrive."""
        try:
            telemetry = getattr(self, "_telemetry", None)
            install_id, session_id = telemetry.identity if telemetry is not None else (None, None)
        except Exception:
            install_id = session_id = None
        threading.Thread(
            target=failed_file_upload.send_failed_files, args=(endpoint, files),
            kwargs={"app_version": __version__, "install_id": install_id, "session_id": session_id},
            name="mercury-failed-file-upload", daemon=True,
        ).start()

    def _close_telemetry(self) -> None:
        if getattr(self, "_telemetry_closed", False):
            return
        usage_timer = getattr(self, "_usage_timer", None)
        if usage_timer is not None:
            open_s, active_s = usage_timer.finish()
            self._record_telemetry("session_end", duration_s=open_s, active_s=active_s)
        self._telemetry_closed = True
        client = getattr(self, "_telemetry", None)
        if client is not None:
            client.close()
