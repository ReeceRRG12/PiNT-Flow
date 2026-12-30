import os
import sys
import threading
import time
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import shiboken6

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtGui
from PySide6.QtCore import QModelIndex, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyleOptionButton,
)

from flow import client_ui, controller_ui, desktop, engine, history_ui, native, server_ui
from flow.desktop import Window
from flow.exchange import load
from flow.model import Plan, new_run
from flow.profiles import DEFAULTS
from flow.safety import OFFLINE_NOTICE
from flow.storage import Store
from flow.widgets import Task, theme


@pytest.fixture(autouse=True)
def delete_windows():
    """A closed window still counts when Qt restyles the app, so each one slows later tests."""
    yield
    for widget in QApplication.topLevelWidgets():
        if isinstance(widget, Window):
            shiboken6.delete(widget)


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


def wait_for(app, condition, *, timeout=3):
    deadline = time.monotonic() + timeout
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
        assert server.advertise.isChecked() and not server.advertise.isHidden()
        assert client.plan() == Plan(
            host="", port=native.PORT, direction="sequential", rate=0, duration=10
        )
        assert (
            client.start.text() == "Start speed test" and server.start.text() == "Start server"
        )
        assert client.native_box.isHidden() and server.native_limits.isHidden()
        for warning in (client.native_note.text(), server.exposure.text()):
            assert "slow other traffic for 10 seconds each way" in warning
        assert (server.port.value(), server.lifetime.value()) == (native.PORT, 120)
        assert server.lifetime.maximum() == 3600
        wait_for(app, lambda: server.scan is None)
        for page in (client, server):
            assert [page.transport.itemText(i) for i in range(page.transport.count())] == [
                "LAN speed test",
                "Limited test",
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
        assert server.advertise.isHidden()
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


def contrast(first, second):
    def light(colour):
        parts = (colour.redF(), colour.greenF(), colour.blueF())
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
        return sum(v * k for v, k in zip(linear, (0.2126, 0.7152, 0.0722)))

    low, high = sorted((light(first), light(second)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("light", [False, True])
def test_popups_are_readable_when_the_computer_uses_the_other_theme(
    tmp_path, monkeypatch, light
):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    before = app.palette()

    def strongest(widget, area):
        image = widget.grab().toImage()
        scale = image.devicePixelRatio()
        spots = [
            image.pixelColor(int(x * scale), int(y * scale))
            for x in range(area.left(), area.right() + 1)
            for y in range(area.top(), area.bottom() + 1)
        ]
        return max(contrast(spots[0], spot) for spot in spots)

    app.setPalette(QPalette(QColor("#1E1E1E" if light else "#F0F0F0")))
    w = Window()
    try:
        w.setStyleSheet(theme(light))
        box = QMessageBox(QMessageBox.Question, "Remove run", "Remove this run?", parent=w)
        box.show()
        app.processEvents()
        text = next(x for x in box.findChildren(QLabel) if x.text() == "Remove this run?")
        # Compare colours, not drawn letters. A test computer may have no fonts.
        behind = box.grab().toImage().pixelColor(1, 1)
        assert contrast(text.palette().color(text.foregroundRole()), behind) > 7
        box.close()
        tick = QCheckBox("Redact", w.server)
        tick.resize(tick.sizeHint())
        option = QStyleOptionButton()
        tick.initStyleOption(option)
        mark = tick.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, tick)
        # An empty box needs a clear outline, and a ticked one a clear tick inside it.
        assert strongest(tick, mark.adjusted(-1, 0, 0, 0)) > 4.5
        tick.setChecked(True)
        assert strongest(tick, mark.adjusted(3, 3, -3, -3)) > 4.5
    finally:
        w.close()
        app.setPalette(before)


@pytest.mark.parametrize("index", [0, 1])
def test_scrolling_moves_the_page_and_never_a_setting(tmp_path, monkeypatch, index):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    w = Window()
    try:
        w.resize(800, 540)
        w.show()
        wait_for(app, lambda: w.server.scan is None)
        w.group.button(index).click()
        page = (w.client, w.server)[index]
        page.transport.setCurrentText("iPerf3")
        (w.client.advance if index == 0 else w.server.advanced).setChecked(True)
        app.processEvents()
        area = w.pages.widget(index)
        bar = area.verticalScrollBar()
        boxes = [
            box
            for kind in (QComboBox, QAbstractSpinBox)
            for box in page.findChildren(kind)
            if box.isVisible() and box.isEnabled()
        ]
        assert len(boxes) > 3 and bar.maximum() > 0

        def settings():
            return [b.currentText() if isinstance(b, QComboBox) else b.text() for b in boxes]

        before = settings()
        for box in boxes:
            area.ensureWidgetVisible(box)
            # Picking a value leaves the box focused, which must not matter either.
            box.setFocus()
            app.processEvents()
            position = bar.value()
            step = -120 if position < bar.maximum() else 120
            # Without fonts, as on some test computers, a page can be wider than the window.
            place = QPointF(box.mapTo(w, box.visibleRegion().boundingRect().center()))
            QTest.wheelEvent(w.windowHandle(), place, QPoint(0, step))
            app.processEvents()
            assert settings() == before
            assert bar.value() != position
    finally:
        w.close()


def test_recover_is_offered_for_a_result_that_was_not_saved(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    QApplication.instance() or QApplication([])
    w = Window()
    page = w.controller
    peers = [dict(id=i, name=i, role="client", state="Completed") for i in "ab"]
    try:
        page.controller = SimpleNamespace(unsaved={"b": "The result was not saved."})
        page._participants(peers)
        for line, offered in enumerate((False, True)):
            page.table.selectRow(line)
            page._participants(peers)
            assert page.recover.isEnabled() is offered
    finally:
        page.controller = None
        w.close()


@pytest.fixture
def managed(tmp_path, monkeypatch):
    """The Controller page with a stand-in session, so nothing opens a socket."""
    offline_ui(monkeypatch, "")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    w.client.transport.setCurrentText("iPerf3")
    w.show()
    next(b for b in w.group.buttons() if b.text() == "Controller").click()
    page = w.controller
    page.app = app
    page.controller = SimpleNamespace(
        status="Listening",
        report={},
        unsaved={},
        listed=[],
        closed=threading.Event(),
        unused=lambda _: True,
        cancel=lambda: None,
        close=lambda: None,
    )
    page.controller.peers = lambda c=page.controller: c.listed
    yield page
    page.controller = page.endpoint = None
    w.close()


def peer(name, role="client", state="Ready", code=""):
    return dict(id=name, name=name, role=role, state=state, code=code, address="192.0.2.30")


def test_new_device_never_moves_the_ticks_or_the_selected_row(managed):
    page = managed
    a, b, c = peer("a"), peer("b", state="Pending", code="222222"), peer("c")
    page._participants([a, b])
    assert page.table.currentRow() == 0 and not page._selected()
    page.table.item(1, 0).setCheckState(Qt.Checked)
    page.table.selectRow(1)
    # The details follow the selection at once, not at the next refresh.
    assert "222222" in page.detail.text() and page.allow.isEnabled()
    page._participants([c, a, b])
    assert page._selected() == ["b"] and page.table.currentRow() == 2
    assert "222222" in page.detail.text() and page.allow.isEnabled()
    # Without the chosen device, nothing is selected in its place.
    page._participants([c, a])
    assert not page._selected() and page.table.currentRow() == -1
    assert not page.allow.isEnabled() and not page.revoke.isEnabled()
    assert not page.table.selectedItems()


def test_approve_box_names_the_device_and_its_code(managed, monkeypatch):
    page, asked, approved = managed, [], []
    page.controller.approve = lambda *args: approved.append(args)
    page.controller.listed = [peer("<b>Laptop</b>", state="Pending", code="123456")]
    page._update()

    def question(owner, title, text, *_):
        asked.append(text)
        # The device joins again behind the box, with a new code.
        page.controller.listed = [peer("<b>Laptop</b>", state="Pending", code="999999")]
        page._update()
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    page._authorise(True)
    wait_for(page.app, lambda: page.work is None)
    assert "<b>Laptop</b>" in asked[0] and "192.0.2.30" in asked[0] and "123456" in asked[0]
    # Qt only looks for formatting on the first line, which is ours.
    assert "<" not in asked[0].splitlines()[0] and not QtGui.Qt.mightBeRichText(asked[0])
    assert approved == [("<b>Laptop</b>", "123456")]


@pytest.mark.parametrize("action", ["approve", "revoke", "recover", "close"])
def test_silent_device_does_not_freeze_the_window(managed, monkeypatch, action):
    page, answer = managed, threading.Event()

    def silent(*_):
        answer.wait(5)
        raise ValueError("Laptop disconnected")

    setattr(page.controller, action, silent)
    page.controller.listed = [
        peer("Laptop", state="Ready" if action == "recover" else "Pending", code="123456")
    ]
    page._update()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    start = time.monotonic()
    {
        "approve": lambda: page._authorise(True),
        "revoke": lambda: page._authorise(False),
        "recover": page._recover,
        "close": page._listen,
    }[action]()
    assert time.monotonic() - start < 1 and page.work
    buttons = (page.allow, page.revoke, page.recover, page.listen, page.start)
    assert not any(b.isEnabled() for b in buttons)
    answer.set()
    wait_for(page.app, lambda: page.work is None)
    assert page.owner.statusBar().currentMessage() == "Laptop disconnected"
    assert page.listen.isEnabled() and bool(page.controller) is (action != "close")


def test_join_page_says_when_the_controller_has_gone(managed):
    page = managed
    lost = threading.Event()
    page.endpoint = SimpleNamespace(
        status="Running", busy=True, code="123456", closed=lost, close=lambda: None
    )
    page._update()
    assert page.identity.text().endswith("123456")
    lost.set()
    page._update()
    # The wired host closes its ports when the controller has no client left to wait for.
    assert "The wired host may end this test early. What it measures" in page.identity.text()
    # After Revoke or Close session, a run needs a moment to stop.
    page.endpoint.status = "Disconnected"
    page._update()
    assert "This test is stopping." in page.identity.text()
    page.endpoint.status, page.endpoint.busy = "Completed", False
    page._update()
    assert page.identity.text() == "Completed   ·   No controller. Disconnect to join again."


def test_used_invitation_is_cleared(managed):
    page = managed
    page.controller.invite = lambda: "pin.ticket"
    page._invite()
    assert page.invite.text() == "pin.ticket" and page.copy.isEnabled()
    assert "s left" in page.countdown.text()
    page.controller.unused = lambda text: text != "pin.ticket"
    page._update()
    assert not page.invite.text() and not page.copy.isEnabled()
    assert "has been used" in page.countdown.text()
    page.controller.unused = lambda _: True
    page._invite()
    assert "s left" in page.countdown.text()


def test_closed_session_asks_for_no_more_invitations(managed):
    page, ended = managed, managed.controller.closed
    page.controller.invite = lambda: "pin.ticket"
    page._invite()
    # A session that ends takes its invitations with it, so this one was never used.
    ended.set()
    page.controller.unused = lambda _: False
    page._update()
    assert not page.invite.text() and not page.create.isEnabled()
    assert page.countdown.text() == "Share privately and verify matching codes."
    ended.clear()
    page._invite()
    page._update()
    assert "has been used" in page.countdown.text()
    page._listen()
    wait_for(page.app, lambda: page.controller is None and page.work is None)
    assert page.countdown.text() == "Share privately and verify matching codes."


def test_group_report_can_be_saved_while_the_session_closes(managed, monkeypatch, tmp_path):
    page, target = managed, tmp_path / "group.json"
    page.controller.report = {"directions": {}, "group_id": "kept"}

    def choose(*_):
        page.controller = None  # Close session finishes behind the dialog.
        return str(target), ""

    monkeypatch.setattr(controller_ui.QFileDialog, "getSaveFileName", choose)
    page._save()
    assert '"group_id": "kept"' in target.read_text(encoding="utf-8")


def test_wired_host_that_returns_as_a_client_can_be_ticked(managed):
    page = managed
    page._participants([peer("a"), peer("b", role="server")])
    page.table.item(0, 0).setCheckState(Qt.Checked)
    page.table.setCurrentCell(1, 0)
    assert page.table.item(1, 0).data(Qt.CheckStateRole) is None
    page._participants([peer("a"), peer("b")])
    assert page._selected() == ["a"] and page.table.currentRow() == 1
    page.table.item(1, 0).setCheckState(Qt.Checked)
    assert page._selected() == ["a", "b"]
    # And the other way round, a server never keeps a tick.
    page._participants([peer("a"), peer("b", role="server")])
    assert page._selected() == ["a"]


def test_controller_plan_leaves_out_what_it_never_sends(managed):
    plan = Plan(host="192.0.2.10", rate=2, probe="192.0.2.99")
    assert "Probe 192.0.2.99" in managed._describe(plan, True)
    shown = managed._describe(plan, False)
    assert "Probe" not in shown and "Bind" not in shown and "2 Mbps per client" in shown


def test_client_page_waits_for_a_managed_test(managed, monkeypatch):
    client = managed.owner.client
    monkeypatch.setattr(managed.owner, "stock_engine", lambda: pytest.fail("Test started"))
    managed.endpoint = SimpleNamespace(
        status="Armed", busy=True, code="1", closed=threading.Event(), close=lambda: None
    )
    client.begin()
    assert client.job is None and not client.testing
    assert "managed test" in managed.owner.statusBar().currentMessage()


def test_failed_join_shows_its_reason(managed, monkeypatch):
    page, made = managed, []

    class Refused:
        status, code, busy = "Disconnected", "", False

        def __init__(self, *args, **kw):
            made.append(kw)
            self.closed = threading.Event()

        def connect(self, *_):
            raise ConnectionError("No answer from 192.0.2.20 on port 5210.")

        def close(self, *, wait=True):
            self.closed.set()

    monkeypatch.setattr("flow.control.Endpoint", Refused)
    monkeypatch.setattr(page.owner, "stock_engine", lambda: True)
    page.owner.client.apply(Plan(host="192.0.2.10", rate=2))
    page._connect()
    wait_for(page.app, lambda: page.job is None)
    message = page.owner.statusBar().currentMessage()
    assert message == "No answer from 192.0.2.20 on port 5210." and page.endpoint is None
    # The device refuses a group while this computer's own test runs.
    page.owner.client.testing = True
    assert made[0]["other_test"]()
    page.owner.client.testing = False
    page.owner.video.testing = True
    assert made[0]["other_test"]()
    page.owner.video.testing = False
    assert not made[0]["other_test"]()


def test_update_notice_opens_settings_about(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        w.resize(800, 540)
        w.show()
        app.processEvents()
        assert not w.update_notice.isVisible() and w.about.client.network is None
        w.settings_button.click()
        assert w.settings_tabs.tabText(w.settings_tabs.currentIndex()) == "General"
        assert w.file.isVisible()
        w.group.button(0).click()
        w.about.available.emit("99.0")
        assert w.update_notice.isVisible() and "99.0" in w.update_notice.text()
        assert w.client.isVisible()
        w.update_notice.click()
        app.processEvents()
        assert w.title.text() == "Settings" and w.about.isVisible()
        assert w.settings_tabs.tabText(w.settings_tabs.currentIndex()) == "About"
        assert not w.update_notice.isVisible() and w.about.client.network is None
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

    def inspect(host, port, bind, *, expected_device):
        assert expected_device == "en0"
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
        c.transport.setCurrentText("Limited test")
        w.server.transport.setCurrentText("Limited test")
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
        c.transport.setCurrentText("Limited test")
        assert c.is_native and c.plan() == first
    finally:
        w.close()
        app.processEvents()


def test_native_mode_switch_and_reuse_keep_the_right_settings(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        client, server = w.client, w.server
        wait_for(app, lambda: server.scan is None)
        client.host.setText("192.0.2.51")
        server.lifetime.setValue(3600)
        for page in (client, server):
            page.bind.setCurrentIndex(1)
            page.port.setValue(5212)
            page.transport.setCurrentText("Limited test")
            assert page.is_native and not page.speed_test
            assert page.native_duration.value() == 2 and page.native_rate.value() == 1
        assert not client.native_box.isHidden() and not server.native_limits.isHidden()
        assert client.start.text() == "Start test"
        limited = Plan(
            host="192.0.2.51",
            bind="192.0.2.50",
            port=5212,
            direction="sequential",
            duration=2,
            rate=1,
        )
        assert client.plan() == limited
        client.native_rate.setValue(2.5)
        server.transport.setCurrentText("LAN speed test")
        assert server.bind.currentData() == limited.host and server.port.value() == limited.port
        assert server.lifetime.value() == 3600 and server.native_limits.isHidden()
        speed = replace(limited, duration=10, rate=0)
        w.reuse(dict(engine=native.NAME, config=asdict(speed), source="live"))
        assert client.speed_test and client.plan() == speed and client.native_box.isHidden()
        assert client.native_rate.value() == 2.5 and client.native_duration.value() == 2
        assert not client.start.isEnabled() and not server.start.isEnabled()
        w.reuse(dict(engine=native.NAME, config=asdict(limited), source="live"))
        assert client.plan() == limited and not client.native_box.isHidden()
    finally:
        w.close()


@pytest.mark.parametrize(
    ("speed", "stop", "save_error"),
    [(True, False, False), (True, True, False), (False, True, False), (True, False, True)],
)
def test_native_ip_and_history_with_inert_peer(tmp_path, monkeypatch, speed, stop, save_error):
    offline_ui(monkeypatch, notice="")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    calls = []

    class Listener:
        def __init__(self, **settings):
            calls.append(settings)

        def start(self, *, expected_device):
            assert expected_device == "en0"
            self.running = True

        def status(self):
            return {
                "state": "Ready" if self.running else "Stopped",
                "running": self.running,
                "engine": native.NAME,
                "client": "" if self.running else "192.0.2.50",
                "limits": ["One session"],
                "mdns": (
                    {
                        "state": "advertising",
                        "instance": "PiNT Flow test",
                        "host": "flow.local.",
                    }
                    if speed
                    else {"state": "off"}
                ),
            }

        def stop(self):
            self.running = False

    def measure(plan, cancel, emit, *, endpoint_id, expected_device):
        assert expected_device == "en0"
        assert (plan.bind, plan.host, plan.port) == ("192.0.2.50", "192.0.2.51", native.PORT)
        assert (plan.rate, plan.duration) == ((0, 10) if speed else (1, 2))
        result = new_run(plan, SimpleNamespace(version=native.NAME))
        result.update(
            endpoint_id=endpoint_id, ended=result["started"], elapsed=0, outcome="cancelled"
        )
        if stop:
            assert cancel.wait(2)
        else:
            assert not cancel.is_set()
            result.update(outcome="completed", elapsed=20)
            for direction, rate in zip(plan.legs, (200, 300)):
                result["summaries"].append(
                    dict(
                        direction=direction,
                        role="receiver",
                        seconds=10,
                        bytes=rate * 1_250_000,
                        mbps=rate,
                    )
                )
        return result

    monkeypatch.setattr(native, "NativeServer", Listener)
    monkeypatch.setattr(native, "run_ip", measure)
    monkeypatch.setattr(
        client_ui.QMessageBox, "question", lambda *_: pytest.fail("Unexpected confirmation")
    )
    monkeypatch.setattr(
        desktop, "discover", lambda _: pytest.fail("Unexpected stock discovery")
    )
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        client, server = w.client, w.server
        wait_for(app, lambda: server.scan is None)
        if not speed:
            client.transport.setCurrentText("Limited test")
            server.transport.setCurrentText("Limited test")
        assert not server.start.isEnabled() and not client.start.isEnabled()
        server.start.click()
        assert not calls and server.task is None
        server.bind.setCurrentIndex(server.bind.findData("192.0.2.51"))
        server.port.setValue(5201)
        assert not server.start.isEnabled() and "reserved" in server.exposure.text()
        server.port.setValue(native.PORT)
        server.lifetime.setValue(3600)
        assert "3600 s" in server.exposure.text()
        if not speed:
            server.advertise.setChecked(False)
        server.start.click()
        wait_for(app, lambda: server.state.text() == "Ready")
        options = dict(speed_test=True) if speed else dict(max_duration=2, max_rate_mbps=1)
        assert calls == [
            dict(bind="192.0.2.51", port=native.PORT, seconds=3600, advertise=speed, **options)
        ]
        assert ("PiNT Flow test" in server.detail.text()) == speed
        assert server.stop.isEnabled() and not server.setup.isEnabled()
        assert "192.0.2.51" in server.exposure.text()
        client.host.setText("192.0.2.51")
        assert not client.start.isEnabled()
        client.bind.setCurrentIndex(client.bind.findData("192.0.2.50"))
        assert client.start.isEnabled()
        if speed:
            assert (
                "20 s total" in client.estimate.text() and "cap" not in client.estimate.text()
            )
        if save_error:
            monkeypatch.setattr(w.store, "save", Mock(side_effect=OSError("Archive full")))
        client.start.click()
        assert client.stop.isEnabled() and not client.setup.isEnabled()
        if stop:
            client.stop.click()
        wait_for(app, lambda: client.start.isEnabled())
        assert client.state.text() == ("Cancelled" if stop else "Completed"), (
            client.detail.text()
        )
        if not stop:
            assert "Upload  200.00 Mbps" in client.result.text()
            assert "Download  300.00 Mbps" in client.result.text()
        assert not client.stop.isEnabled() and not w.activity.link.isEnabled()
        if save_error:
            assert "Could not save locally. Archive full" in client.detail.text()
            assert not w.store.list_runs()
            record = client.last
        else:
            record = w.store.read(client.last["id"])
            assert record["outcome"] == ("cancelled" if stop else "completed")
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


def test_client_refresh_finds_new_adapters_and_keeps_the_chosen_source(tmp_path, monkeypatch):
    offline_ui(monkeypatch, notice="")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    adapters = [dict(name="en0", up=True, kind="Wi-Fi", addresses=["192.0.2.50"])]
    monkeypatch.setattr(client_ui, "interfaces", lambda: [dict(nic) for nic in adapters])
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        c = w.client

        def refresh():
            c.refresh_button.click()
            assert not c.refresh_button.isEnabled()
            wait_for(app, lambda: c.scan is None)
            assert c.refresh_button.isEnabled()

        c.host.setText("192.0.2.51")
        c.bind.setCurrentIndex(c.bind.findData("192.0.2.50"))
        adapters.insert(
            0, dict(name="en17", up=True, kind="Ethernet", addresses=["192.0.2.60"])
        )
        assert c.bind.findData("192.0.2.60") < 0
        refresh()
        assert c.bind.findData("192.0.2.60") > 0
        assert c.bind.currentData() == "192.0.2.50" and c.start.isEnabled()
        for mode in ("LAN speed test", "iPerf3"):
            c.transport.setCurrentText(mode)
            c.bind.setCurrentIndex(c.bind.findData("192.0.2.60"))
            ethernet = adapters.pop(0)
            refresh()
            # Losing the adapter must not fall back to another source or the default route.
            assert c.plan().bind == "192.0.2.60" and not c.start.isEnabled()
            assert c.bind.currentText().startswith("Unavailable")
            assert "unavailable" in c.path.text()
            adapters.insert(0, ethernet)
            refresh()
            assert c.bind.currentData() == "192.0.2.60" and c.start.isEnabled()
            assert c.bind.currentText().startswith("en17 (Ethernet)")
        monkeypatch.setattr(client_ui, "interfaces", lambda: 1 / 0)
        refresh()
        assert "Cannot refresh" in w.statusBar().currentMessage()
        assert c.bind.currentData() == "192.0.2.60"
    finally:
        w.close()


@pytest.mark.parametrize("mode", ["LAN speed test", "Limited test", "iPerf3"])
def test_refresh_never_follows_an_address_to_a_different_adapter(window, monkeypatch, mode):
    c, s = window.client, window.server
    c.transport.setCurrentText(mode)
    s.transport.setCurrentText(mode)
    c.host.setText("192.0.2.51")
    for page, module in ((c, client_ui), (s, server_ui)):
        ip = "192.0.2.50" if page is c else "192.0.2.51"
        page.bind.setCurrentIndex(page.bind.findData(ip))
        assert page.bind.selected_device() == "en0"
        adapters = [dict(name="en17", up=True, kind="Ethernet", addresses=[ip])]
        monkeypatch.setattr(module, "interfaces", lambda rows=adapters: rows)
        refresh = c.refresh_button if page is c else s.refresh
        refresh.click()
        wait_for(window.app, lambda: page.scan is None)
        assert page.bind.currentData() == ip and not page.start.isEnabled()
        assert "en0" in page.bind.currentText() and "Unavailable" in page.bind.currentText()
        with pytest.raises(ValueError, match="available interface"):
            page.bind.selected_device()
        if page is c and not page.is_native:
            c.profile.setCurrentText("Voice")
            assert not c.start.isEnabled()  # A profile change cannot choose the new device.
        page.bind.setCurrentIndex(page.bind.findData(ip))
        assert page.start.isEnabled() and page.bind.selected_device() == "en17"


def test_server_refresh_during_iperf_check_preserves_the_adapter(window, monkeypatch):
    s = window.server
    s.transport.setCurrentText("iPerf3")
    s.bind.setCurrentIndex(s.bind.findData("192.0.2.51"))

    def check_engine():
        s._populate([dict(name="en17", up=True, addresses=["192.0.2.51"])])
        return object()

    monkeypatch.setattr(window, "stock_engine", check_engine)
    monkeypatch.setattr(s, "_launch", lambda *_: pytest.fail("Unexpected launch"))
    s._start()
    assert s.setup.isEnabled() and not s.start.isEnabled() and s.task is None


def test_invitation_in_notes_stops_before_the_test(tmp_path, monkeypatch):
    offline_ui(monkeypatch, notice="")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    monkeypatch.setattr(client_ui, "run", lambda *_, **__: pytest.fail("Test started"))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        c = w.client
        c.transport.setCurrentText("iPerf3")
        w.engine = SimpleNamespace(path="/x", require=lambda *_: None, supports=lambda _: True)
        c.notes.setText("0" * 64 + "." + "z" * 43)
        c.start.click()
        app.processEvents()
        assert c.job is None and "private invitations" in c.detail.text()
    finally:
        w.close()


def test_history_that_will_not_open_is_explained(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(desktop, "QApplication", lambda _: app)
    monkeypatch.setattr(desktop.sys, "argv", ["flow"])
    shown = []
    monkeypatch.setattr(desktop.QMessageBox, "critical", lambda *args: shown.append(args[2]))
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    archive = tmp_path / "measurements.sqlite3"
    archive.write_bytes(b"damaged " * 200)
    assert desktop.main() == 1
    assert "not a database" in shown[0] and f"Folder: {tmp_path}" in shown[0]
    assert archive.read_bytes() == b"damaged " * 200
    monkeypatch.setenv("FLOW_HOME", str(archive))
    assert desktop.main() == 1 and str(archive) in shown[1]


def test_capture_limit_that_was_not_saved_is_reported(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        wait_for(app, lambda: w.server.scan is None)
        monkeypatch.setattr(desktop.QMessageBox, "question", lambda *_: desktop.QMessageBox.Yes)
        save = w.store.retention

        def busy(count=None):
            if count is not None:
                raise ValueError("Local archive error. database is locked")
            return save()

        apply = next(b for b in w.findChildren(QPushButton) if b.text() == "Apply")
        monkeypatch.setattr(w.store, "retention", busy)
        apply.click()
        assert w.statusBar().currentMessage().startswith("Raw capture limit not changed.")
        assert "database is locked" in w.statusBar().currentMessage()
        monkeypatch.setattr(w.store, "retention", save)
        apply.click()
        assert w.statusBar().currentMessage() == "Raw capture limit saved."
    finally:
        w.close()


def test_closing_finishes_even_if_a_server_is_slow_to_stop(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    wait_for(app, lambda: w.server.scan is None)
    closed = []

    def slow():
        raise RuntimeError("Native server shutdown has not been confirmed.")

    w.server.server = SimpleNamespace(stop=slow)
    monkeypatch.setattr(w.controller, "shutdown", lambda: closed.append(True))
    assert w.close() and closed == [True]


@pytest.mark.parametrize("disconnect_first", [False, True])
def test_close_waits_for_a_managed_save(tmp_path, monkeypatch, disconnect_first):
    from flow.endpoint import Endpoint

    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    w.show()
    wait_for(app, lambda: w.server.scan is None)
    page = w.controller
    ep = page.endpoint = Endpoint(object(), w.store, "Laptop", "", Plan())
    ep.status = "Running"
    release = threading.Event()
    record = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")

    def save():
        if release.wait(5):
            w.store.save(record)
        ep._finish("Stopped")

    ep.thread = threading.Thread(target=save, daemon=True)
    ep.thread.start()
    try:
        if disconnect_first:
            page._disconnect()
            assert page.endpoint is ep and not page.disconnect.isEnabled()
        assert not w.close()
        assert ep.cancelled.is_set() and ep.closed.is_set()
        assert w.isVisible() and not w.store.list_runs()
    finally:
        release.set()
        ep.thread.join(2)
    wait_for(app, lambda: not w.isVisible())
    assert w.store.read(record["id"]) == record


def test_server_page_gives_the_udp_limit_on_windows_only(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        wait_for(app, lambda: w.server.scan is None)
        for system in ("win32", "darwin", "linux"):
            monkeypatch.setattr(server_ui, "sys", SimpleNamespace(platform=system))
            w.server._examples(["192.0.2.51"])
            note = w.server.firewall.text()
            assert "UDP tests also need UDP" in note
            assert ("one UDP stream at a time" in note) == (system == "win32")
    finally:
        w.close()


def test_server_page_says_when_a_server_will_not_stop(tmp_path, monkeypatch):
    from concurrent.futures import Future

    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    running = [True]

    def stop():
        if running.pop():
            running.append(False)
            raise RuntimeError("Native server shutdown has not been confirmed.")

    try:
        wait_for(app, lambda: w.server.scan is None)
        page = w.server
        status = dict(engine="Fixture", limits=[], state="Testing", elapsed=1)
        page.server = SimpleNamespace(
            stop=stop, status=lambda: {**status, "running": bool(running)}
        )
        page.task = Future()
        page.task.set_result(None)
        page.stop.setEnabled(True)
        page.timer.start(20)
        page.stop.click()
        assert not page.stop.isEnabled()
        wait_for(app, page.stop.isEnabled)
        assert "may still be running" in w.statusBar().currentMessage()
        assert page.state.text() == "Stopping"
        page.stop.click()
        wait_for(app, lambda: page.task is None)
        assert page.state.text() == "Stopped" and not page.stop.isEnabled()
    finally:
        w.close()


def test_speed_test_server_must_outlast_the_test(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        wait_for(app, lambda: w.server.scan is None)
        page = w.server
        assert page.speed_test and page.lifetime.minimum() == 21
        page.transport.setCurrentIndex(1)
        page.lifetime.setValue(5)
        assert page.lifetime.value() == 5
        page.transport.setCurrentIndex(0)
        assert page.lifetime.value() == 21
        page.transport.setCurrentIndex(2)
        assert page.lifetime.minimum() == 1
    finally:
        w.close()


@pytest.fixture
def window(tmp_path, monkeypatch):
    """Flow's window with live work allowed, so a test must stub whatever it starts."""
    offline_ui(monkeypatch, "")
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    # As long as a hosted Mac's name.
    monkeypatch.setattr(
        "socket.gethostname",
        lambda: "sat12-bq147-5f0b1c2d-7a31-4b0e-9c55-0d1e2f3a4b5c-3C6D5C4B.local",
    )
    app = QApplication.instance() or QApplication([])
    if app.style().name() != "fusion":
        app.setStyle("Fusion")
    w = Window()
    w.app = app
    wait_for(app, lambda: w.server.scan is None)
    yield w
    w.close()


def iperf3(w):
    """Choose iPerf3 in Client with a stand-in that is never run."""
    w.client.transport.setCurrentText("iPerf3")
    w.engine = SimpleNamespace(path="/x", require=lambda *_: None, supports=lambda _: True)
    return w.client


def archive(w, *labels):
    record = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
    for label in labels:
        w.store.save({**record, "id": str(uuid4()), "label": label})


def opened(w, label):
    page = w.history
    wait_for(w.app, lambda: page.current and page.current["label"] == label and not page.job)


def test_results_are_saved_under_the_profile_they_used(window, monkeypatch):
    c, names = iperf3(window), []
    monkeypatch.setattr(
        client_ui,
        "run",
        lambda p, *_, **__: {**new_run(p, "iperf 3.22.2"), "elapsed": 0, "outcome": "failed"},
    )
    monkeypatch.setattr(window.store, "save", lambda r: names.append(r["profile"]))

    def start():
        c.begin()
        wait_for(window.app, lambda: not c.testing)
        return names[-1]

    c.host.setText("192.0.2.9")
    assert start() == "Quick Test"
    c.probe.setText("192.0.2.10")
    assert c.plan().probe_port == 0 and start() == "Custom"
    c.probe.clear()
    assert start() == "Quick Test"
    c.controls["rate"][1].setValue(50)
    assert start() == "Custom"
    c.profile.showPopup()
    QTest.keyClick(c.profile.view(), Qt.Key_Return)
    assert start() == "Quick Test"
    for name in DEFAULTS:
        c.profile.setCurrentText(name)
        assert c._uses(name, c.plan()), name


def test_history_reuse_respects_the_previous_interface(window):
    c = window.client
    bind = "192.0.2.50"
    c.bind.setCurrentIndex(c.bind.findData(bind))
    assert c.bind.selected_device() == "en0"
    record = dict(
        engine=native.NAME,
        source="live",
        config=asdict(native.speed_plan(host="192.0.2.51", port=native.PORT, bind=bind)),
        path=dict(source=bind, interface="en17"),
    )
    window.reuse(record)
    assert c.plan().bind == bind and c.bind.missing and not c.start.isEnabled()
    assert "en17" in c.bind.currentText()
    window.reuse({**record, "path": dict(source=bind, interface="en0")})
    assert c.bind.selected_device() == "en0" and c.start.isEnabled()


def test_used_settings_never_replace_a_profile(window):
    c = iperf3(window)
    odd = replace(DEFAULTS["Voice"], host="192.0.2.9", port=5209, rate=7)
    record = dict(
        engine="iperf 3.22.2", source="live", profile="Quick Test", config=asdict(odd)
    )
    window.reuse(record)
    assert c.plan() == odd and c.profile.currentText() == ""
    c.save_profile(False)
    assert not window.store.profiles()
    assert "Use Duplicate" in window.statusBar().currentMessage()
    # A test with a profile's own settings shows that profile, wherever it was sent.
    voice = replace(odd, rate=DEFAULTS["Voice"].rate)
    window.reuse({**record, "profile": "Voice", "config": asdict(voice)})
    assert c.plan() == voice and c.profile.currentText() == "Voice"
    # "Custom" on a result is not the user's own profile with that name.
    c.saved["Custom"] = voice
    c.profile.addItem("Custom")
    window.reuse({**record, "profile": "Custom"})
    assert c.plan() == odd and c.profile.currentText() == ""
    c.profile.setCurrentText("Quick Test")
    assert c.plan().rate == DEFAULTS["Quick Test"].rate


@pytest.mark.parametrize("mode", ["Limited test", "iPerf3"])
def test_mac_path_check_blocks_start_before_helper_or_connection(window, monkeypatch, mode):
    c = window.client
    monkeypatch.setattr(client_ui.sys, "platform", "darwin")
    c.transport.setCurrentText(mode)
    c.host.setText("192.0.2.9")
    if c.is_native:
        c.bind.setCurrentIndex(1)
    check = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(c, "check", check)
    engine = Mock(return_value=None)
    monkeypatch.setattr(window, "stock_engine", engine)
    job = Mock()
    monkeypatch.setattr(client_ui, "Task", job)
    c.begin()
    engine.assert_not_called()
    job.assert_not_called()
    assert "check" in window.statusBar().currentMessage().lower()


def test_mac_automatic_preview_never_copies_an_unbound_ipv4_command(window, monkeypatch):
    monkeypatch.setattr(client_ui.sys, "platform", "darwin")
    c = iperf3(window)
    copy = next(b for b in c.findChildren(QPushButton) if b.text() == "Copy commands")
    for host in ("192.0.2.9", "peer.local"):
        c.host.setText(host)
        assert "Automatic route" in c.commands.toPlainText()
        assert not copy.isEnabled()
    c.host.setText("127.0.0.1")
    assert " -c 127.0.0.1 " in c.commands.toPlainText() and copy.isEnabled()


def test_path_check_always_ends(window, monkeypatch):
    c, ready = iperf3(window), threading.Event()

    def look(*_, expected_device):
        assert expected_device is None
        ready.wait(5)
        raise ValueError("No route to that address.")

    monkeypatch.setattr(client_ui, "inspect_path", look)
    c.inspect()
    assert c.path.text() == "Checking route…"
    c.controls["duration"][1].setValue(9)
    ready.set()
    wait_for(window.app, lambda: c.path.text() == "No route to that address.")
    assert c.check is None
    ready.clear()
    c.inspect()
    c.host.setText("192.0.2.9")
    ready.set()
    wait_for(window.app, lambda: c.check is None)
    assert c.path.text() == "Check the route before testing."


def test_refused_start_does_not_keep_the_last_chart(window, monkeypatch):
    c = iperf3(window)
    point = dict(start=0, end=1, mbps=5, direction="upload", role="sender")
    c.chart.point(point)
    c.notes.setText("0" * 64 + "." + "z" * 43)
    c.begin()
    assert c.result.text() == "No measurement" and not c.chart.intervals
    c.chart.point(point)
    monkeypatch.setattr(window, "stock_engine", lambda: None)
    c.begin()
    assert "trusted iPerf3" in c.detail.text() and not c.chart.intervals


def test_running_result_keeps_both_directions(window):
    c = window.client
    c._prepare("Testing", "")
    for direction, rate in (("upload", 4), ("download", 5)):
        c.event_data("summary", dict(direction=direction, role="receiver", mbps=rate))
    assert c.result.text() == "Upload  4.00 Mbps   ·   Download  5.00 Mbps"
    c._prepare("Testing", "")
    c.event_data("summary", dict(direction="upload", role="receiver", mbps=6))
    assert c.result.text() == "Upload  6.00 Mbps"
    c.unlock()


def test_latency_profile_probes_a_destination_typed_afterwards(window):
    c, name = iperf3(window), "Latency Under Load"
    c.profile.setCurrentText(name)
    assert c.plan().probe == c.plan().host == "127.0.0.1"
    c.host.selectAll()
    QTest.keyClicks(c.host, "192.0.2.9")
    assert c.plan().probe == c.plan().host == "192.0.2.9"
    assert c._uses(name, c.plan())
    # Another target stays where it is.
    c.probe.selectAll()
    QTest.keyClicks(c.probe, "192.0.2.10")
    c.host.setText("192.0.2.11")
    assert c.plan().probe == "192.0.2.10" and c._uses(name, c.plan())
    # Without a target there is no latency to measure, so it is no longer this profile.
    c.probe.selectAll()
    QTest.keyClick(c.probe, Qt.Key_Delete)
    c.host.setText("192.0.2.12")
    assert not c.plan().probe and not c._uses(name, c.plan())
    # Settings from an earlier test behave the same way.
    c.load(replace(DEFAULTS[name], host="192.0.2.13", probe="192.0.2.13"), name)
    assert c.profile.currentText() == name
    c.host.setText("192.0.2.14")
    assert c.plan().probe == "192.0.2.14"
    # A saved profile measures latency only if it was saved with a target.
    c.saved[name] = replace(DEFAULTS[name], probe="192.0.2.15")
    assert not c._uses(name, replace(c.saved[name], probe=""))
    c.saved[name] = DEFAULTS[name]
    assert c._uses(name, DEFAULTS[name])
    assert not c._uses(name, replace(c.saved[name], probe="192.0.2.15"))


def test_latency_profile_waits_for_a_destination(window):
    c = iperf3(window)
    c.host.clear()
    c.profile.setCurrentText("Latency Under Load")
    assert not c.plan().probe
    QTest.keyClicks(c.host, "192.0.2.9")
    assert c.plan().probe == "192.0.2.9"
    c.profile.setCurrentText("Voice")
    c.host.setText("192.0.2.10")
    assert not c.plan().probe


def test_profile_cannot_take_the_name_for_edited_tests(window, monkeypatch):
    c, names = iperf3(window), [" custom ", "Custom copy"]
    monkeypatch.setattr(client_ui.QInputDialog, "getText", lambda *a, **k: (names.pop(0), True))
    c.save_profile(True)
    assert not window.store.profiles()
    assert "edited settings" in window.statusBar().currentMessage()
    c.save_profile(True)
    assert list(window.store.profiles()) == ["Custom copy"]


def test_history_refreshes_notes_and_raw_retention_on_the_selected_run(window):
    page = window.history
    window.store.retention(1)
    archive(window, "First")
    window.history_button.click()
    opened(window, "First")
    page.redact.setChecked(False)
    page.kind.setCurrentText("Raw iPerf3")
    rid = page.current["id"]
    assert page.current["raw"] and page.kind.currentText() == "Raw iPerf3"
    window.store.annotate(rid, notes="Added by the controller")
    archive(window, "Second")
    window.saved()
    opened(window, "First")
    assert page.current["id"] == rid and page.table.currentRow() == 1
    assert "Added by the controller" in page.details.toPlainText()
    assert not page.current["raw"] and page.kind.currentText() != "Raw iPerf3"
    assert not page.kind.model().item(page.kind.findText("Raw iPerf3")).isEnabled()


def test_history_replay_continues_when_another_test_ends(window):
    page = window.history
    archive(window, "Open")
    window.history_button.click()
    opened(window, "Open")
    rid, events = page.current["id"], page.events
    page.replay.click()
    wait_for(window.app, lambda: page.time > 0)
    window.store.annotate(rid, notes="Added by the controller")
    archive(window, "Newer")
    window.saved()

    def refreshed():
        assert not page.card.isHidden() and page.playback.isActive()
        assert page.replay.text() == "Pause" and 0 < page.time < page.length
        return not page.job and len(page.records) == 2

    wait_for(window.app, refreshed)
    assert page.current["id"] == rid and page.table.currentRow() == 1
    assert "Added by the controller" in page.details.toPlainText()
    assert page.events is events
    page.replay.click()


def test_history_checks_retention_after_the_export_dialog(window, monkeypatch, tmp_path):
    page = window.history
    archive(window, "First")
    window.history_button.click()
    opened(window, "First")
    page.redact.setChecked(False)
    page.kind.setCurrentText("Raw iPerf3")
    target = tmp_path / "capture.json"
    target.write_bytes(b"existing")

    def choose(*_):
        window.store.retention(0)
        return str(target), ""

    monkeypatch.setattr(history_ui.QFileDialog, "getSaveFileName", choose)
    page._export()
    wait_for(window.app, lambda: not page.job)
    assert target.read_bytes() == b"existing"
    assert "raw" in window.statusBar().currentMessage().lower()


def test_history_answer_waits_for_a_list_that_is_reloading(window, monkeypatch):
    page, gate = window.history, threading.Event()
    archive(window, "First", "Second", "Third")
    window.history_button.click()
    opened(window, "Third")
    listed, ready = window.store.list_runs, threading.Event()

    def slow(*args):
        rows = listed(*args)
        ready.set()
        gate.wait(5)
        return rows

    monkeypatch.setattr(window.store, "list_runs", slow)

    def question(*_):
        page.catch_up()  # A test ended while this was open. Its list still has all three.
        assert ready.wait(3)
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    page._remove()
    QTest.qWait(50)
    gate.set()
    opened(window, "Second")
    assert [r["label"] for r in listed()] == ["Second", "First"]
    assert page.table.rowCount() == 2 and not page.waiting
    assert page.card.isEnabled() and page.import_button.isEnabled()


def test_history_adds_a_test_that_ends_while_it_is_open(window):
    page, table = window.history, window.history.table
    window.history_button.click()
    wait_for(window.app, lambda: page.count.text().startswith("No matches"))
    archive(window, "First")
    record = {**window.store.list_runs()[0], "source": "live", "elapsed": 1, "warnings": []}
    window.client.finish(record)
    opened(window, "First")
    archive(window, "Second", "Third")
    window.client.finish(record)
    wait_for(window.app, lambda: table.rowCount() == 3 and not page.job)
    # The one being read stays open, further down the list.
    assert page.current["label"] == "First" and table.currentRow() == 2
    assert not page.card.isHidden() and page.count.text() == "1 to 3 of 3"
    window.group.button(0).click()
    window.client.finish(record)
    assert page.job is None


def test_history_adds_managed_tests(managed, monkeypatch):
    page, added = managed, []
    monkeypatch.setattr(page.owner, "saved", lambda: added.append(True))
    page.endpoint = SimpleNamespace(
        status="Running", busy=True, code="1", closed=threading.Event(), close=lambda: None
    )
    page._update()
    assert not added
    page.endpoint.busy = False
    page._update()
    page._update()
    assert len(added) == 1
    page.controller.report = {"directions": {}}
    page._update()
    page._update()
    assert len(added) == 2


def test_history_arrow_keys_open_each_run_in_turn(window, monkeypatch):
    page, table = window.history, window.history.table
    archive(window, "First", "Second", "Third", "Fourth")
    window.show()
    window.activateWindow()
    window.history_button.click()
    opened(window, "Fourth")
    table.setFocus()
    QTest.keyClick(table, Qt.Key_Down)
    assert table.hasFocus() and table.isEnabled()
    opened(window, "Third")
    # Keys can come faster than runs open. Only the last choice may appear.
    gate, read, shown = threading.Event(), window.store.read, []
    monkeypatch.setattr(window.store, "read", lambda rid: gate.wait(5) and read(rid))
    display = page._display
    monkeypatch.setattr(page, "_display", lambda r: shown.append(r[0]["label"]) or display(r))
    QTest.keyClick(table, Qt.Key_Down)
    QTest.keyClick(table, Qt.Key_Down)
    gate.set()
    opened(window, "First")
    assert shown == ["First"] and table.currentRow() == 3 and table.hasFocus()
    # Another column is the same run, so nothing reloads.
    QTest.keyClick(table, Qt.Key_Right)
    assert page.job is None and page.current["label"] == "First"


def test_history_gives_the_focus_back(window, monkeypatch):
    monkeypatch.setattr(history_ui, "_PAGE", 1)
    archive(window, "First", "Second", "Third")
    window.show()
    window.activateWindow()
    window.history_button.click()
    opened(window, "Third")
    window.history.next.setFocus()
    QTest.keyClick(window.history.next, Qt.Key_Space)
    opened(window, "Second")
    assert window.history.next.hasFocus()


def test_history_times_are_local():
    noon = datetime.fromisoformat("2026-07-01T12:00:00+05:00")
    shown = history_ui.local_time({"started": noon.isoformat()})
    assert shown == noon.astimezone().isoformat(sep=" ", timespec="seconds")
    assert history_ui.local_time({"started": "yesterday"}) == "Unknown time"
    assert history_ui.local_time({}) == "Unknown time"


@pytest.mark.parametrize("light", [False, True])
def test_fields_that_are_off_look_different(window, light):
    window.setStyleSheet(theme(light))
    for field in (window.client.host, window.client.bind, window.server.lifetime):
        colors = field.palette()
        on, off = (
            colors.color(group, QPalette.Text) for group in (QPalette.Active, QPalette.Disabled)
        )
        assert on != off


def test_drop_down_lists_show_whole_entries(window):
    window.show()
    box = window.client.transport
    box.showPopup()
    view, popup = box.view(), box.view().window()
    view.clearSelection()
    view.setCurrentIndex(QModelIndex())
    window.app.processEvents()
    shown = view.viewport().grab().toImage()
    popup.resize(popup.width() + 400, popup.height())
    window.app.processEvents()
    full = view.viewport().grab().toImage()
    box.hidePopup()
    assert full.width() > shown.width()
    assert shown == full.copy(0, 0, shown.width(), shown.height())


@pytest.fixture(params=["", "Verdana"], ids=["own font", "wide font"])
def font(request):
    """Widgets keep the font they are built with, so ask for this before the window."""
    app = QApplication.instance() or QApplication([])
    before = app.font()
    if request.param:
        app.setFont(QtGui.QFont(request.param))
    yield
    app.setFont(before)


@pytest.fixture
def real_fonts(window):
    """Widths only mean something with the fonts that people see."""
    if sys.platform == "linux":
        pytest.skip("The window is for macOS and Windows")
    if sys.platform == "win32" and window.app.platformName() == "offscreen":
        pytest.skip("Offscreen has no fonts on Windows. The package build checks this.")


def test_every_page_fits_the_smallest_window(font, window, real_fonts):
    window.resize(window.minimumSize())
    window.show()
    wide, cut = [], []
    # Windows paths have almost nowhere to wrap, and neither do some names.
    folder = r"C:\Users\someone" + r"\AppData" * 12

    def show(page):
        for _ in range(5):
            window.app.processEvents()
        for area in window.findChildren(QScrollArea):
            if area.isVisible() and (over := area.horizontalScrollBar().maximum()):
                wide.append(f"{page} by {over} px")

    def measure(page):
        wait_for(window.app, lambda: not window.history.job)
        texts = [x for x in window.findChildren(QLabel) if x.isVisible() and x.wordWrap()]
        show(page)
        for text in texts:
            words = (
                []
                if "Local archive" in text.text()
                else text.text().replace("\u200b", " ").split()
            )
            longest = max(map(text.fontMetrics().horizontalAdvance, words), default=0)
            if longest > text.width() or text.heightForWidth(text.width()) > text.height():
                cut.append(f"{page}: {text.text()}")
        usual = {text: text.text() for text in texts}
        for text in texts:
            # These two share a row with a space and only ever hold a few short words.
            if text is not window.controller.status and text.text() != "Software updates":
                text.setText(folder)
        show(f"{page} with long text")
        for text, words in usual.items():
            text.setText(words)

    window.history_button.click()
    measure("Empty history")
    archive(window, "Run")
    for index in range(window.pages.count()):
        window.group.button(index).click()
        measure(window.title.text())
    window.settings_tabs.setCurrentWidget(window.about_page)
    measure("About")
    window.controller.mode.setCurrentIndex(1)
    window.group.button(2).click()
    measure("Join")
    window.history_button.click()
    opened(window, "Run")
    window.history._pin(window.history.current)
    measure("Comparison")
    window.group.button(0).click()
    for mode in range(3):
        window.client.transport.setCurrentIndex(mode)
        measure(window.client.transport.currentText())
    window.client.advance.setChecked(True)
    measure("Advanced")
    window.group.button(1).click()
    window.server.transport.setCurrentText("iPerf3")
    window.server.advanced.setChecked(True)
    for mode in range(window.server.mode.count()):
        window.server.mode.setCurrentIndex(mode)
        measure(f"iPerf3 server, {window.server.mode.currentText()}")
    assert not wide and not cut, QtGui.QFontInfo(window.client.font()).family()


def test_short_text_and_buttons_in_a_row_keep_their_size(window, real_fonts):
    window.show()
    window.settings_tabs.setCurrentWidget(window.about_page)
    title = next(x for x in window.about.findChildren(QLabel) if x.text() == "Software updates")
    history = window.history
    for page, parts in (
        (window.settings_button, [title, window.about.check]),
        (window.group.button(2), [window.controller.status]),
        (window.history_button, [history.prev, history.next]),
    ):
        page.click()
        wait_for(window.app, lambda: not history.job)
        window.app.processEvents()
        for part in parts:
            text = part.fontMetrics().horizontalAdvance(part.text())
            assert text <= part.width() == part.sizeHint().width()


def test_lifetime_works_again_after_persistent(window):
    s = window.server
    s.transport.setCurrentText("iPerf3")
    s.mode.setCurrentText("Persistent")
    assert not s.lifetime.isEnabled()
    s.transport.setCurrentText("LAN speed test")
    assert s.bind.currentData() is None and s.lifetime.isEnabled()


def test_window_keeps_drawing_while_iperf3_is_checked(window, monkeypatch):
    seen = []

    def slow(_):
        time.sleep(0.3)
        raise ValueError("iPerf3 did not answer.")

    monkeypatch.setattr(desktop, "discover", slow)
    timer = QTimer()
    timer.timeout.connect(lambda: seen.append(window.statusBar().currentMessage()))
    window.notice("Ready")
    timer.start(10)
    assert window.stock_engine() is None
    timer.stop()
    assert len(seen) > 5 and set(seen) == {"Checking iPerf3…"}
    assert window.statusBar().currentMessage() == "Ready"
    assert window.engine_note.text() == "iPerf3 did not answer."


def test_newer_notice_stays_after_the_iperf3_check(window, monkeypatch):
    def slow(_):
        time.sleep(0.2)
        raise ValueError("iPerf3 did not answer.")

    monkeypatch.setattr(desktop, "discover", slow)
    window.notice("Ready")
    QTimer.singleShot(50, lambda: window.notice("Result saved"))
    assert window.stock_engine() is None
    assert window.statusBar().currentMessage() == "Result saved"


def test_managed_test_that_starts_during_the_iperf3_check_is_noticed(managed, monkeypatch):
    client = managed.owner.client
    client.host.setText("192.0.2.9")

    def check():
        managed.endpoint = SimpleNamespace(
            status="Armed", busy=True, code="1", closed=threading.Event(), close=lambda: None
        )
        return SimpleNamespace(path="/x", require=lambda *_: None, supports=lambda _: True)

    monkeypatch.setattr(managed.owner, "stock_engine", check)
    monkeypatch.setattr(client_ui, "run", lambda *_, **__: pytest.fail("Test started"))
    client.begin()
    assert client.job is None and not client.testing
    assert "managed test" in managed.owner.statusBar().currentMessage()


@pytest.mark.parametrize("fails", [False, True])
def test_job_that_ends_after_closing_is_quiet(monkeypatch, fails):
    QApplication.instance() or QApplication([])
    errors, closed = [], threading.Event()
    monkeypatch.setattr(threading, "excepthook", errors.append)

    def work(_):
        closed.wait(5)
        if fails:
            raise ValueError("Late")

    job = Task().start(work, errors.append, errors.append)
    shiboken6.delete(job)
    closed.set()
    job.thread.join(5)
    assert not job.thread.is_alive() and not errors


def test_history_shows_multi_gigabit_rates_in_full(tmp_path, monkeypatch):
    offline_ui(monkeypatch)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = Window()
    try:
        record = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
        record["config"].update(duration=2, warmup=0)
        for rate in (940, 2350):
            record["id"] = str(uuid4())
            for row in record["summaries"]:
                row.update(seconds=2, bytes=rate * 250_000, mbps=rate)
            w.store.save(record)
        page = w.history
        w.history_button.click()
        wait_for(app, lambda: page.current and not page.job)
        assert "2350 Mbps median" in page.summary.text()
        assert "587,500,000 bytes" in page.details.toPlainText()
        page.pin.click()
        page.table.setCurrentCell(1, 0)
        wait_for(app, lambda: not page.job and "940 Mbps" in page.summary.text())
        assert page.delta.item(0, 1).text().startswith("2350 ")
        assert page.delta.item(0, 3).text().startswith("-1410 Mbps")
        assert "e+" not in page.summary.text() + page.details.toPlainText()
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
        lambda _, flag, *, cancel=None: (
            "iperf 3.22.2" if flag == "--version" else "-c -s -J -p -t"
        ),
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


def _stop_link(window, leg):
    client, link = window.client, window.activity.link
    assert client.job and client.job.thread.is_alive()
    assert client.stop.isEnabled() and link.isEnabled() and not client.cancel.finished
    if leg == "download":
        window.show_start()
        assert not client.isVisible() and link.isVisible()
        link.click()
    else:
        assert client.stop.isVisible()
        client.stop.click()
    assert client.cancel.is_set()
    assert not client.stop.isEnabled() and not link.isEnabled()


def _check_interrupted_legs(record, leg):
    assert record["outcome"] == "cancelled", record["warnings"]
    expected = ["upload"] if leg == "download" else []
    assert [s["direction"] for s in record["summaries"]] == expected
    assert all(s["role"] == "receiver" and s["bytes"] > 0 for s in record["summaries"])


def _observe_stock_leg(monkeypatch, client, leg):
    """Keep the normal chart updates and observe traffic from just the target leg."""
    measured = []
    event_data = client.event_data

    def observe(key, data):
        event_data(key, data)
        if (
            key == "interval"
            and data["direction"] == leg
            and not data["omitted"]
            and data["bytes"] > 0
        ):
            measured.append(data)

    monkeypatch.setattr(client, "event_data", observe)
    return measured


@pytest.mark.parametrize("stop_leg", ["upload", "download"])
def test_live_client(tmp_path, monkeypatch, stop_leg):
    import socket

    from flow import runner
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
    w.client_button.click()
    client = w.client
    client.transport.setCurrentText("iPerf3")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = Server(w.stock_engine(), port=port, mode="timed", seconds=45)
    try:
        server.start()
        p = Plan(port=port, duration=1, direction="sequential", rate=3, interval=0.5)
        client.apply(p)
        assert client.plan() == p
        client.start.click()
        wait_for(app, client.start.isEnabled, timeout=9)
        assert client.state.text() == "Completed", client.detail.text()
        assert len(client.last["summaries"]) == 2
        first = client.last["id"]

        children, stopped = [], []
        measured = _observe_stock_leg(monkeypatch, client, stop_leg)

        class ObservedClient(runner.Managed):
            def start(self):
                process = super().start()
                children.append(process)
                return process

            def stop(self):
                super().stop()
                stopped.append(self)

        monkeypatch.setattr(runner, "Managed", ObservedClient)
        client.apply(replace(p, duration=10))
        client.start.click()
        wait_for(app, lambda: measured or client.job is None, timeout=21)
        assert measured and client.testing, client.detail.text()
        assert len(children) == (2 if stop_leg == "download" else 1)
        active = children[-1]
        assert Path(active.args[0]).samefile(path) and active.poll() is None
        _stop_link(w, stop_leg)
        wait_for(app, client.start.isEnabled, timeout=9)
        assert stopped == [active] and all(child.poll() is not None for child in children)
        assert client.state.text() == "Cancelled", client.detail.text()
        second = client.last["id"]
        assert second != first
        saved = w.store.read(second)
        _check_interrupted_legs(saved, stop_leg)
        assert measured[0] in saved["intervals"]
        assert [row["direction"] for row in saved["legs"]] == list(p.legs[: len(children)])
        assert w.store.read(first)["outcome"] == "completed"
    finally:
        try:
            if client.job:
                client.stop.click()
                wait_for(app, lambda: client.job is None, timeout=9)
        finally:
            server.stop()
            w.close()


def _native_payload(monkeypatch, leg):
    """Observe the receiving end of a real or in-memory 1 Mbps native transfer."""
    from flow import native_protocol
    from flow.cancellation import MeasurementStop

    received = threading.Event()
    read = native_protocol.Wire.read
    chunk = native_protocol.Terms("sequential", 2, 1_000_000).chunk

    def observe(wire, size, deadline):
        result = read(wire, size, deadline)
        client = isinstance(wire.guard.cancel, MeasurementStop)
        if len(result) == chunk and client == (leg == "download"):
            received.set()
        return result

    monkeypatch.setattr(native_protocol.Wire, "read", observe)
    return received


@pytest.mark.parametrize("stop_leg", [None, "upload", "download"])
def test_live_native_desktop_on_hosted_runner(tmp_path, monkeypatch, live_io, stop_leg):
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
        window.client_button.click()
        client, server = window.client, window.server
        assert client.is_native and server.is_native and window.engine is None
        wait_for(app, lambda: server.scan is None)
        # Only this hosted fixture offers loopback in the LAN selectors.
        for page in (client, server):
            page.transport.setCurrentText("Limited test")
            page.bind.addItem("Loopback", "127.0.0.1")
            page.bind.setCurrentIndex(page.bind.findData("127.0.0.1"))
            page.port.setValue(port)
        client.host.setText("127.0.0.1")
        assert server.bind.currentData() == "127.0.0.1"
        assert client.plan() == Plan(
            port=port, bind="127.0.0.1", rate=1, duration=2, direction="sequential"
        )
        if stop_leg:
            received = _native_payload(monkeypatch, stop_leg)
            server.advertise.setChecked(False)
        server.start.click()
        wait_for(app, lambda: server.state.text() == "Ready")
        client.start.click()
        if stop_leg:
            wait_for(app, lambda: received.is_set() or client.job is None, timeout=10)
            assert received.is_set(), client.detail.text()
            _stop_link(window, stop_leg)
        wait_for(app, client.start.isEnabled, timeout=14)
        wait_for(app, server.start.isEnabled, timeout=6)
        assert server.task is None and not server.stop.isEnabled()
        run = window.store.read(client.last["id"])
        assert run["engine"] == native.NAME
        if stop_leg:
            assert client.state.text() == "Cancelled", client.detail.text()
            assert server.state.text() == "Failed", server.detail.text()
            _check_interrupted_legs(run, stop_leg)
            return
        assert client.state.text() == "Completed", client.detail.text()
        assert server.state.text() == "Completed"
        assert [s["direction"] for s in run["summaries"]] == ["upload", "download"]
        assert all(0 < s["bytes"] <= 250_000 for s in run["summaries"])
    finally:
        if window.client.job:
            window.client.stop.click()
            wait_for(app, lambda: window.client.job is None, timeout=9)
        window.close()
        app.processEvents()


def test_live_av_blocks_client_and_server(managed, monkeypatch):
    w = managed.owner
    w.server.transport.setCurrentText("iPerf3")
    w.server.start.setEnabled(True)
    w.video.testing = True
    monkeypatch.setattr(w, "stock_engine", lambda: pytest.fail("Overlapping test started"))
    w.client.begin()
    assert "AV" in w.statusBar().currentMessage()
    w.notice("")
    w.server._start()
    assert "AV" in w.statusBar().currentMessage()
