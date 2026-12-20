import os
import time
from dataclasses import asdict
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QPushButton

from flow import client_ui, controller_ui, desktop, engine, native, server_ui
from flow.desktop import Window
from flow.model import Plan, new_run
from flow.safety import OFFLINE_NOTICE
from flow.storage import Store
from flow.widgets import theme


def offline_ui(monkeypatch, notice="Offline test"):
    """Isolate every UI test double from the host's interfaces and live operations."""
    for module in (client_ui, controller_ui, desktop, server_ui):
        monkeypatch.setattr(module, "OFFLINE_NOTICE", notice)
    monkeypatch.setattr(desktop, "interfaces", lambda: [])
    for module, address in ((client_ui, "192.0.2.50"), (server_ui, "192.0.2.51")):
        adapters = [
            dict(name="en0", up=True, kind="Wi-Fi", addresses=[address]),
            dict(name="lo0", up=True, addresses=["127.0.0.1", "::1"]),
            dict(name="en1", up=False, addresses=["192.0.2.49"]),
        ]
        monkeypatch.setattr(module, "interfaces", lambda rows=adapters: rows)


def wait_for(app, condition):
    deadline = time.monotonic() + 3
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert condition()


def test_desktop(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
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
    try:
        client, server = w.client, w.server
        assert w.engine is None and client.check is None and not server.server
        assert client.is_native and server.is_native
        assert client.plan() == Plan(
            host="", port=native.PORT, direction="sequential", rate=1, duration=2
        )
        assert (server.port.value(), server.lifetime.value()) == (native.PORT, 120)
        assert server.lifetime.maximum() == 3600
        wait_for(app, lambda: server.scan is None)
        for page in (client, server):
            assert [page.transport.itemText(i) for i in range(page.transport.count())] == [
                "IP test",
                "iPerf3",
            ]
            assert page.bind.currentData() is None and page.bind.count() == 2
            assert "Wi-Fi" in page.bind.itemText(1)
            assert page.bind.findData("127.0.0.1") < 0
            assert page.bind.findData("0.0.0.0") < 0 and page.bind.findData("::1") < 0
        client.host.setText("192.0.2.51")
        client.bind.setCurrentIndex(1)
        server.bind.setCurrentIndex(1)
        assert not client.start.isEnabled() and not server.start.isEnabled()
        assert (
            not w.controller.listen.isEnabled() and not w.controller.connect_button.isEnabled()
        )
        assert client.inspect_button.isEnabled()
        client.transport.setCurrentText("iPerf3")
        server.transport.setCurrentText("iPerf3")
        assert client.port.value() == server.port.value() == 5201
        assert (server.lifetime.maximum(), server.lifetime.value()) == (86400, 300)
        assert not client.inspect_button.isEnabled() and not client.start.isEnabled()
        assert not server.start.isEnabled() and server.mode.currentData() == "timed"
        assert server.bind.currentData() == "127.0.0.1"
        assert server.bind.findData("0.0.0.0") >= 0
        assert w.stock_engine() is None
        assert not client.is_native and not server.is_native
    finally:
        w.close()


@pytest.mark.parametrize(
    ("outcome", "label"),
    [
        ("simulated", "Simulated"),
        ("failed", "Simulation failed"),
        ("partial", "Simulation partial"),
        ("cancelled", "Simulation stopped"),
    ],
)
def test_simulation_and_source_preview_are_offline(tmp_path, monkeypatch, outcome, label):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    calls = []

    def inspect(host, port, bind):
        calls.append((host, port, bind))
        return dict(
            source=bind,
            destination=host,
            interface="en0",
            family="IPv4",
            kind="Unknown",
            warnings=["No connection"],
        )

    def simulate(*, cancel):
        assert not cancel.is_set()
        return dict(
            source="simulated",
            outcome=outcome,
            elapsed=4,
            intervals=[],
            summaries=[],
            warnings=[],
        )

    monkeypatch.setattr(client_ui, "native_path", inspect)
    monkeypatch.setattr("flow.simulation.simulate", simulate)
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        assert not calls
        w.client.host.setText("192.0.2.51")
        w.client.bind.setCurrentIndex(w.client.bind.findData("192.0.2.50"))
        assert not calls
        w.client.inspect_button.click()
        wait_for(app, lambda: "No connection" in w.client.path.text())
        assert calls == [("192.0.2.51", native.PORT, "192.0.2.50")]
        assert "Wi-Fi" in w.client.path.text()
        w.client.demo.click()
        wait_for(app, lambda: w.client.demo.isEnabled())
        assert w.client.state.text() == label
        assert not w.client.start.isEnabled() and not w.store.list_runs()
        assert w.client.setup.isEnabled()
    finally:
        w.close()


def test_rate_limits_and_history_stay_with_chosen_engine(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    stock = Plan(port=5211, duration=3, rate=0.000001)
    Store().save_profile("Low rate", stock)
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        c = w.client
        for widget in (c.native_rate, w.server.native_rate):
            assert isinstance(widget, QDoubleSpinBox)
            assert (widget.minimum(), widget.maximum(), widget.singleStep()) == (0.1, 100, 0.1)
            widget.setValue(0.1)
            widget.stepUp()
            assert widget.value() == 0.2
            widget.setValue(1.123456)
        assert c.plan().rate == w.server.native_rate.value() == 1.123456
        first = c.plan()
        c.select_profile("Low rate")
        c.save_profile(False)
        assert c.is_native and c.plan() == first
        assert Store().profiles() == {"Low rate": stock}
        record = dict(engine="iperf 3.22.2", config=asdict(stock), source="live")
        w.reuse(record)
        assert c.is_native and c.plan() == first
        assert "Select iPerf3" in w.statusBar().currentMessage()
        c.transport.setCurrentText("iPerf3")
        c.profile.setCurrentText("Low rate")
        assert c.plan() == stock and c.plan().per_stream == 1
        c.controls["rate"][1].setValue(5)
        for values in (
            {"engine": native.NAME},
            {"engine": "PiNT Flow TCP/2"},
            {"engine": "unknown"},
            {"source": "simulated"},
            {"redacted": True},
        ):
            w.reuse({**record, **values})
            assert not c.is_native and c.plan().rate == 5
        w.reuse(record)
        assert not c.is_native and c.plan() == stock
        assert w.engine is None and not c.start.isEnabled()
        c.transport.setCurrentText("IP test")
        assert c.is_native and c.plan() == first
    finally:
        w.close()
        app.processEvents()


def test_native_ip_and_history_with_inert_peer(tmp_path, monkeypatch):
    offline_ui(monkeypatch, notice="")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    calls = []

    class Listener:
        def __init__(self, **settings):
            calls.append(settings)

        def start(self):
            self.running = True

        def status(self):
            return {
                "state": "Ready" if self.running else "Stopped",
                "running": self.running,
                "engine": native.NAME,
                "client": "" if self.running else "192.0.2.50",
                "limits": ["One session"],
            }

        def stop(self):
            self.running = False

    def measure(plan, cancel, emit, *, endpoint_id):
        assert not cancel.is_set()
        assert (plan.bind, plan.host, plan.port) == ("192.0.2.50", "192.0.2.51", native.PORT)
        result = new_run(plan, SimpleNamespace(version=native.NAME))
        result.update(
            endpoint_id=endpoint_id, ended=result["started"], elapsed=0, outcome="cancelled"
        )
        return result

    monkeypatch.setattr(native, "NativeServer", Listener)
    monkeypatch.setattr(native, "run_ip", measure)
    monkeypatch.setattr(
        desktop, "discover", lambda _: pytest.fail("Unexpected stock discovery")
    )
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        client, server = w.client, w.server
        wait_for(app, lambda: server.scan is None)
        assert not server.start.isEnabled() and not client.start.isEnabled()
        server.start.click()
        assert not calls and server.task is None
        server.bind.setCurrentIndex(server.bind.findData("192.0.2.51"))
        server.port.setValue(5201)
        assert not server.start.isEnabled() and "reserved" in server.exposure.text()
        server.port.setValue(native.PORT)
        server.lifetime.setValue(3600)
        assert "3600 s" in server.exposure.text()
        server.start.click()
        wait_for(app, lambda: server.state.text() == "Ready")
        assert calls == [
            dict(
                bind="192.0.2.51",
                port=native.PORT,
                seconds=3600,
                max_duration=2,
                max_rate_mbps=1,
            )
        ]
        assert "192.0.2.51" in server.exposure.text()
        client.host.setText("192.0.2.51")
        assert not client.start.isEnabled()
        client.bind.setCurrentIndex(client.bind.findData("192.0.2.50"))
        assert client.start.isEnabled()
        client.start.click()
        wait_for(app, lambda: client.start.isEnabled())
        assert client.state.text() == "Cancelled", client.detail.text()
        record = w.store.read(client.last["id"])
        assert record["engine"] == native.NAME and record["config"] == asdict(client.plan())
        server.stop.click()
        wait_for(app, lambda: server.start.isEnabled())
        assert server.client.text() == "No client connected"
        client.transport.setCurrentText("iPerf3")
        w.reuse(record)
        assert not client.is_native
        assert "Select" in w.statusBar().currentMessage()
    finally:
        w.close()


def test_bundled_settings(tmp_path, monkeypatch):
    offline_ui(monkeypatch, notice="")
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
        assert w.engine is None
        w.stock_engine()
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
        assert w.engine is None
        w.stock_engine()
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

    from flow.server import Server

    if OFFLINE_NOTICE:
        pytest.skip(OFFLINE_NOTICE)
    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window(path)
    w.show()
    w.client.transport.setCurrentText("iPerf3")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = Server(w.stock_engine(), port=port, mode="timed", seconds=30)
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


def test_live_native_desktop_on_hosted_runner(tmp_path, monkeypatch, live_io):
    """Use an independent native client and server in one hosted desktop session."""
    import socket

    if (
        os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        pytest.skip("Hosted runner only")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "discover", lambda *_: pytest.fail("Unexpected iPerf3"))
    app = QApplication.instance() or QApplication([])
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    window = Window()
    try:
        window.show()
        client, server = window.client, window.server
        assert client.is_native and server.is_native and window.engine is None
        wait_for(app, lambda: server.scan is None)
        # Only this hosted fixture offers loopback in the LAN selectors.
        for page in (client, server):
            page.bind.addItem("Loopback", "127.0.0.1")
            page.bind.setCurrentIndex(page.bind.findData("127.0.0.1"))
            page.port.setValue(port)
        client.host.setText("127.0.0.1")
        assert server.bind.currentData() == "127.0.0.1"
        assert client.plan() == Plan(
            port=port, bind="127.0.0.1", rate=1, duration=2, direction="sequential"
        )
        server.start.click()
        wait_for(app, lambda: server.state.text() == "Ready")
        client.start.click()
        deadline = time.monotonic() + 14
        while not client.start.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        assert client.state.text() == "Completed", client.detail.text()
        wait_for(app, lambda: server.start.isEnabled())
        assert server.state.text() == "Completed"
        run = window.store.read(client.last["id"])
        assert run["engine"] == native.NAME
        assert [s["direction"] for s in run["summaries"]] == ["upload", "download"]
        assert all(0 < s["bytes"] <= 250_000 for s in run["summaries"])
    finally:
        window.close()
        app.processEvents()
