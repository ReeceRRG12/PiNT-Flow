import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QPushButton

from flow import engine
from flow.desktop import Window
from flow.widgets import theme


def test_desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    w = Window(str(tmp_path / "missing"))
    w.show()
    for light in (False, True):
        w.setStyleSheet(theme(light))
        for i in range(w.pages.count()):
            w.group.button(i).click()
            app.processEvents()
            assert w.title.text() == w.group.button(i).text()
    assert not w.server.server
    w.client.start.click()
    assert w.client.state.text() == "Unavailable"
    for _ in range(10):
        app.processEvents()
        time.sleep(0.01)
    w.close()


def test_bundled_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_HOME", str(tmp_path / "state"))
    root = tmp_path / "_internal"
    private = root / "engine" / "iperf3.exe"
    private.parent.mkdir(parents=True)
    private.touch(mode=0o700)
    custom = tmp_path / "another.exe"
    custom.touch(mode=0o700)
    monkeypatch.setattr(
        engine, "sys", SimpleNamespace(platform="win32", frozen=True, _MEIPASS=str(root))
    )
    monkeypatch.setattr(
        engine,
        "probe",
        lambda _, flag: "iperf 3.22.2" if flag == "--version" else "-c -s -J -p -t",
    )
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        assert w.engine.path == str(private.resolve())
        assert "Bundled" in w.health.text() and not w.server.server
        w.file.setText(str(custom))
        w.load_engine(True)
        assert w.engine.path == str(custom.resolve())
        assert w.config.value("engine") == str(custom)
    finally:
        w.close()
    app.processEvents()
    w = Window()
    try:
        assert w.engine.path == str(custom.resolve())
        assert "Custom" in w.health.text()
        reset = next(b for b in w.findChildren(QPushButton) if b.text() == "Use bundled iPerf3")
        reset.click()
        assert w.file.text() == w.config.value("engine") == ""
        assert w.engine.path == str(private.resolve())
        assert "Bundled" in w.health.text() and not w.server.server
    finally:
        w.close()


def test_live_client(tmp_path, monkeypatch):
    import socket

    import pytest

    from flow.model import Plan
    from flow.server import Server

    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window(path)
    w.show()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = Server(w.engine, port=port, mode="timed", seconds=30)
    try:
        server.start()
        p = Plan(port=port, duration=1, direction="sequential", rate=3, interval=0.5)
        w.client.apply(p)
        assert w.client.plan() == p
        w.client.start.click()
        deadline = time.monotonic() + 9
        while not w.client.start.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert w.client.state.text() == "Completed", w.client.detail.text()
        assert len(w.client.last["summaries"]) == 2
        w.client.start.click()
        for _ in range(20):
            app.processEvents()
            time.sleep(0.02)
        w.client.stop.click()
        while not w.client.start.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        assert w.client.state.text() == "Cancelled"
    finally:
        server.stop()
        w.close()
