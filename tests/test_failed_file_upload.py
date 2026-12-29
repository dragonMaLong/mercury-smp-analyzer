"""Sending a file that failed to import: only after the user presses OK, and only the stated files."""
import json
import threading
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from mercury_app import failed_file_upload as upload
from mercury_app.ui.main_window import MainWindow, QtWidgets
from mercury_telemetry.schema import validate_event
from mercury_telemetry.upload import upload_extension


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    received = []

    class Handler(BaseHTTPRequestHandler):
        status = 200

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((urlsplit(self.path), body, self.headers.get("User-Agent")))
            reply = json.dumps({"stored": True, "duplicate": False}).encode()
            self.send_response(Handler.status)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/bet-telemetry/api/v1/events", received, Handler
    httpd.shutdown()
    httpd.server_close()


def test_upload_address_sits_beside_the_statistics_address():
    assert upload.upload_endpoint("https://example.test/bet-telemetry/api/v1/events") == \
        "https://example.test/bet-telemetry/api/v1/failed-files"
    assert upload.upload_endpoint("") == "" and upload.upload_endpoint("https://example.test/other") == ""
    assert upload_extension("a.PRM") == "prm" and upload_extension("a.smp") == "smp" and upload_extension("a.xls") == "other"


def test_file_is_sent_as_is_with_fixed_fields(server, tmp_path):
    events, received, _handler = server
    path = tmp_path / "样品 1.PRM"
    content = b"SAMPLE WEIGHT : 1.0\n" * 200
    path.write_bytes(content)
    assert upload.send_failed_file(upload.upload_endpoint(events), str(path), app_version="1.2.0",
                                   error_code="parse_error") is True
    url, body, agent = received[0]
    fields = {key: value[0] for key, value in parse_qs(url.query).items()}
    assert url.path == "/bet-telemetry/api/v1/failed-files"
    assert fields == {"app_id": "mercury_smp", "app_version": "1.2.0", "extension": "prm",
                      "error_code": "parse_error", "encoding": "deflate", "name": "样品 1.PRM"}
    assert zlib.decompress(body) == content and agent == "Mercury-Telemetry/1.2.0"
    assert str(tmp_path) not in url.query                     # the folder is never sent


def test_refusals_are_reported_per_file(server, tmp_path):
    events, received, handler = server
    endpoint = upload.upload_endpoint(events)
    good, empty = tmp_path / "a.smp", tmp_path / "empty.smp"
    good.write_bytes(b"x" * 10)
    empty.write_bytes(b"")
    handler.status = 429
    failed = upload.send_failed_files(endpoint, [(str(good), "parse_error"), (str(empty), "parse_error"),
                                                 (str(tmp_path / "missing.smp"), "io_error")], app_version="1.2.0")
    assert failed == [(str(good), upload.BUSY), (str(empty), upload.EMPTY), (str(tmp_path / "missing.smp"), upload.UNREADABLE)]
    assert len(received) == 1


def _window_with_dialog(monkeypatch, press_ok):
    window = MainWindow()
    shown, sent = {}, []

    def fake_exec(box):
        shown["text"] = box.text() + "\n" + box.informativeText()
        buttons = box.buttons()
        shown["buttons"] = [button.text() for button in buttons if not button.isHidden()]
        target = next(b for b in buttons if (b.text() == "OK") == press_ok)
        monkeypatch.setattr(QtWidgets.QMessageBox, "clickedButton", lambda self: target)
        return 0

    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", fake_exec)
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", fake_exec, raising=False)
    monkeypatch.setattr(window, "_send_failed_files", lambda endpoint, files: sent.append((endpoint, files)))
    return window, shown, sent


@pytest.mark.parametrize("press_ok", [True, False])
def test_failed_import_offers_to_send_and_sends_only_on_ok(monkeypatch, tmp_path, press_ok):
    monkeypatch.setenv("MERCURY_TELEMETRY_URL", "https://example.test/bet-telemetry/api/v1/events")
    window, shown, sent = _window_with_dialog(monkeypatch, press_ok)
    bad = tmp_path / "broken.prm"
    bad.write_text("SAMPLE WEIGHT : 1.0\n", encoding="latin1")
    window.sync_files([str(bad)])
    assert "broken.prm" in shown["text"] and "同意把未加载的 1 个文件上传到软件开发者的服务器" in shown["text"]
    assert shown["buttons"] == ["OK"]
    expected = [("https://example.test/bet-telemetry/api/v1/failed-files", [(str(bad), "parse_error")])]
    assert sent == (expected if press_ok else [])
    window.close()


def test_without_a_statistics_address_nothing_is_offered(monkeypatch, tmp_path):
    monkeypatch.setenv("MERCURY_TELEMETRY_URL", "")
    window = MainWindow()
    warned, sent = [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *args: warned.append(args[2]))
    monkeypatch.setattr(window, "_send_failed_files", lambda *args: sent.append(args))
    bad = tmp_path / "broken.prm"
    bad.write_text("x\n", encoding="latin1")
    window.append_files([str(bad)])                           # dragging in: one bad file is reported, not fatal
    assert len(warned) == 1 and "broken.prm" in warned[0] and sent == []
    window.close()


def test_statistics_name_prm_imports():
    event = {"event_id": "3f0c9b0e-6f1d-4c5a-9f43-0d1c2b3a4e5f", "occurred_at": "2026-12-29T00:00:00Z",
             "name": "import_file", "data": {"status": "success", "duration_ms": 5, "error_code": "none",
                                             "extension": "prm", "parser": "quantachrome", "instrument": "quantachrome"}}
    assert validate_event(event)["data"]["extension"] == "prm"
    window = MainWindow()
    recorded = []
    window._record_telemetry = lambda name, **fields: recorded.append((name, fields))
    with pytest.raises(ValueError):
        window._load_file_with_telemetry("PRIVATE.prm", lambda path: (_ for _ in ()).throw(ValueError("bad")))
    assert recorded[0][1]["extension"] == "prm" and recorded[0][1]["parser"] == "quantachrome"
    assert "PRIVATE" not in json.dumps(recorded)
    window.close()
