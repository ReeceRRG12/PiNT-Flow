"""Qt walkthroughs. Every device, result and active operation is synthetic."""

import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from flow import desktop, safety
from flow.exchange import export, load
from flow.model import Plan, new_run
from flow.widgets import theme
from tests.test_av_history import EXAMPLE, sample
from tests.test_ui import (
    _check_interrupted_legs,
    _native_payload,
    _observe_stock_leg,
    _stop_link,
    offline_ui,
    wait_for,
)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    monkeypatch.setattr("socket.gethostname", lambda: "Test desk")
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    offline_ui(monkeypatch, safety.NOTICE)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    w = desktop.Window()
    w.show()
    w.activateWindow()
    wait_for(app, lambda: w.server.scan is None and w.isActiveWindow())
    monkeypatch.setattr(w, "stock_engine", Mock(side_effect=AssertionError("Engine lookup")))
    try:
        yield w
        w.stock_engine.assert_not_called()
        assert w.engine is None and w.about.client.network is None
    finally:
        wait_for(app, lambda: not w.history.job and not w.history.av.busy)
        w.close()
        shiboken6.delete(w)


def settle():
    for _ in range(6):
        QApplication.processEvents()


def inside(w, control):
    viewport = w.pages.currentWidget().viewport()
    area = control.rect().translated(control.mapTo(viewport, QPoint()))
    return control.isVisible() and viewport.rect().contains(area)


def press(control, key=Qt.Key_Space, modifiers=Qt.NoModifier):
    assert control.hasFocus(), control.accessibleName()
    QTest.keyClick(control, key, modifiers)
    settle()


@pytest.fixture
def layout_fonts(desk):
    # As in test_ui.real_fonts, the Windows offscreen plugin has no system fonts.
    # Both hosted Windows runners execute these cases with the native plugin.
    if sys.platform == "win32" and QApplication.platformName() == "offscreen":
        pytest.skip("The native Windows walkthrough step measures the layout with real fonts.")


@pytest.mark.parametrize("light", [True, False])
@pytest.mark.parametrize("size", [(800, 540), (1140, 810)])
def test_keyboard_routes_and_compact_review(desk, light, size, layout_fonts):
    w = desk
    w.resize(*size)
    w.setStyleSheet(theme(light))
    settle()
    start = w.start
    assert start.isVisible() and w.start_button.isChecked()
    assert w.size().toTuple() == size
    routes = [
        (start.link, "Test a link", w.client.transport),
        (start.host, "Host a test", w.server.transport),
        (start.av, "Check an AV path", w.video.role),
        (start.compare, "Compare results", w.history.tabs),
    ]
    for i, (tile, name, destination) in enumerate(routes):
        assert tile.accessibleName() == name and inside(w, tile)
        assert start.link.hasFocus() and inside(w, start.advanced)
        for j in range(i):
            press(routes[j][0], Qt.Key_Tab)
        press(tile)
        assert inside(w, destination) and destination.hasFocus()
        assert not w.pages.currentWidget().horizontalScrollBar().maximum()
        press(destination, Qt.Key_Home, Qt.AltModifier)
    assert w.client.check is None and not w.client.job and not w.server.task and not w.video.job
    assert not w.video.approve.isChecked() and not w.activity.isVisible()
    start.advanced.setFocus()
    press(start.advanced)
    assert w.client.choices.isVisible() and w.client.is_native
    assert w.client.advance.hasFocus()
    w.client.choose_stock()
    assert not w.client.is_native and w.client.advanced.isVisible()
    w.show_start()
    press(start.link)
    assert not w.client.is_native and w.client.advanced.isVisible()
    assert w.client.check is None
    # Resize the already open advanced form, then review all three modes.
    w.resize(800, 540)
    settle()
    assert not w.pages.currentWidget().horizontalScrollBar().maximum()
    w.client.transport.setCurrentIndex(0)
    w.client.host.setText("192.0.2.51")
    for page in (w.client, w.server):
        page.bind.setCurrentIndex(1)
    w.resize(*size)
    for route, summary, action in (
        (start.link, w.client.estimate, w.client.demo),
        (start.host, w.server.review, w.server.start),
        (start.av, w.video.review, w.video.start),
    ):
        w.show_start()
        route.click()
        settle()
        area = w.pages.currentWidget()
        area.ensureWidgetVisible(action)
        settle()
        assert not area.horizontalScrollBar().maximum()
        assert inside(w, summary) and inside(w, action)
        assert summary.heightForWidth(summary.width()) <= summary.height()


@pytest.mark.parametrize("light", [True, False])
def test_keyboard_history_walkthroughs_and_no_traffic(
    desk, light, monkeypatch, tmp_path, layout_fonts
):
    w, app = desk, QApplication.instance()
    w.setStyleSheet(theme(light))
    w.resize(800, 540)
    h = w.history
    press(w.start.link, Qt.Key_Tab)
    press(w.start.host, Qt.Key_Tab)
    press(w.start.av, Qt.Key_Tab)
    press(w.start.compare)
    wait_for(app, lambda: not h.job)
    examples = Path(__file__).parents[1] / "docs/integration/examples"
    for suffix in ("a", "b"):
        path = examples / f"simulated-client-{suffix}.json"
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
        h.import_button.setFocus()
        press(h.import_button)
        wait_for(app, lambda: h.current and not h.job)
    assert h.current["label"] == "SIMULATED AP-B"
    h.table.setFocus()
    press(h.table, Qt.Key_Down)
    wait_for(app, lambda: not h.job)
    h.pin.setFocus()
    press(h.pin)
    h.table.setFocus()
    press(h.table, Qt.Key_Up)
    wait_for(app, lambda: not h.job)
    assert h.baseline["label"] == "SIMULATED AP-A" and h.current["label"] == "SIMULATED AP-B"
    assert h.delta.isVisible()
    assert "+10 Mbps" in h.delta.item(0, 3).text() and "port" in h.conditions.text()
    h.replay.setFocus()
    press(h.replay)
    assert h.playback.isActive()
    h.tabs.setFocus()
    press(h.tabs, Qt.Key_Right)
    assert not h.playback.isActive()
    v = h.av
    wait_for(app, lambda: not v.busy)
    settle()
    assert v.isVisible() and not h.runs.isVisible()
    press(h.tabs, Qt.Key_Tab)
    other = tmp_path / "second.json"
    other.write_bytes(EXAMPLE.read_bytes())
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames", lambda *_: ([str(EXAMPLE), str(other)], "")
    )
    press(v.open)
    wait_for(app, lambda: not v.busy)
    settle()
    assert "Identical" in v.summary.text() and inside(w, v.summary)
    assert v.baseline.result["highest_clean_mbps"] == 600
    assert (
        v.current.result["recommended_mbps"] == 485
        and v.current.result["headroom_percent"] == 30
    )
    assert v.details.hasFocus()
    assert v.details.mapTo(w.pages.currentWidget().viewport(), QPoint()).y() < 180
    press(v.details, Qt.Key_End, Qt.ControlModifier)
    assert v.details.currentRow() == v.details.rowCount() - 1
    assert not w.store.list_av()[1] and len(w.store.list_runs()) == 2
    for size in ((1140, 810), (800, 540)):
        w.resize(*size)
        settle()
        assert not w.pages.currentWidget().horizontalScrollBar().maximum()
        assert not v.details.horizontalScrollBar().maximum()
        assert inside(w, v.details) and inside(w, v.summary)
        assert v.details.rowHeight(v.details.currentRow()) >= v.details.sizeHintForRow(
            v.details.currentRow()
        )
    w.video_button.click()
    w.video.finish(sample("ceiling"))
    assert not w.store.list_av()[1]
    w.video.keep.setFocus()
    press(w.video.keep)
    wait_for(app, lambda: not v.busy)
    assert w.store.list_av()[1] == 1
    w.history_button.click()
    wait_for(app, lambda: not v.busy)
    settle()
    assert (
        v.current.result["ceiling_reached_cleanly"]
        and v.current.result["highest_clean_mbps"] == 735
    )
    assert "withheld" in v.summary.text() and "ceilings" in v.summary.text()
    assert h.baseline["label"] == "SIMULATED AP-A" and len(w.store.list_runs()) == 2
    assert w.client.check is None and w.video.job is w.client.job is w.server.task is None
    assert not w.video.approve.isChecked() and not w.video.token.text()


def test_history_live_file_claim_and_local_start(desk, monkeypatch, tmp_path):
    h, app = desk.history, QApplication.instance()
    start = "2026-10-25T01:30:00+00:00"
    local = datetime.fromisoformat(start).astimezone().isoformat(" ", "seconds")
    fixture = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
    claim = dict(fixture, source="live", started=start, warnings=[], raw=[])
    path = tmp_path / "claim.json"
    export(claim, path, "json")
    # Existing archives did not record whether a live-labelled run came from a file.
    local_run = new_run(Plan(), "fixture")
    local_run.update(started=None, ended=None, elapsed=0)
    desk.store.save(local_run)
    simulation = new_run(Plan(), "fixture", simulated=True)
    simulation.update(ended=simulation["started"], elapsed=0, outcome="simulated")
    desk.store.save(simulation)
    desk.start.compare.click()
    wait_for(app, lambda: not h.job and h.current is not None)
    assert "SIMULATED" in h.subtitle.text()
    notice = Mock()
    monkeypatch.setattr(desk, "notice", notice)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    h.import_button.click()
    wait_for(app, lambda: not h.job and h.current and h.current["id"] == claim["id"])
    assert "Origin unverified" in notice.call_args.args[0]
    h.source.setCurrentIndex(h.source.findData("live"))
    wait_for(app, lambda: not h.job and h.table.rowCount() == 2)
    for row in range(2):
        assert "Live as recorded" in h.table.item(row, 3).text()
    assert h.table.item(0, 1).text().replace("\n", " ") == local
    assert h.table.item(1, 1).text() == "Unknown time"
    assert "LIVE AS RECORDED" in h.subtitle.text() and local in h.subtitle.text()
    assert "cannot verify its origin" in h.details.toPlainText()
    h.pin.click()
    h.table.setCurrentCell(1, 0)
    wait_for(app, lambda: not h.job and h.current and h.current["started"] is None)
    assert "LIVE AS RECORDED" in h.base_name.text() and local in h.base_name.text()
    assert h.baseline["source"] == h.current["source"] == "live"
    assert h.current["id"] == local_run["id"] and "IMPORTED" not in h.subtitle.text()
    assert desk.store.read(claim["id"]) == claim


def test_installer_stop_route_with_recorded_stock_intervals(desk, monkeypatch):
    from scripts.check_windows_stop import PLAN, check_history, history
    from tests.test_windows_package import installed_stop_records

    def accessible(widget, field=QAccessible.Text.Name):
        return QAccessible.queryAccessibleInterface(widget).text(field)

    client = desk.client
    assert accessible(desk.start.advanced) == "Advanced"
    desk.start.advanced.click()
    assert (
        client.stock_choice.isVisible() and accessible(client.stock_choice) == "iPerf3 settings"
    )
    client.stock_choice.click()
    assert client.plan() == Plan(direction="sequential")
    duration = client.controls["duration"][1]
    assert accessible(duration) == "Measured per leg"
    duration.setValue(10)
    assert client.plan() == PLAN
    assert accessible(client.host) == "Destination"
    assert accessible(client.host, QAccessible.Text.Value) == "127.0.0.1"
    assert accessible(client.start) == "Start test" and not client.start.isEnabled()
    assert accessible(desk.activity.link) == "Stop link test"
    assert accessible(client.detail) == (
        "Receiver rates take priority. Dashed traces show sender observations."
    )
    assert not client.job and not client.check

    # The installed app handles both cancellations in one session. Replay the
    # same sequence through the real event queue without pressing Start.
    def interrupt(record, leg, patch):
        point = record["intervals"][-1]
        measured = _observe_stock_leg(patch, client, leg)
        client._prepare("Preparing", "Fixture")
        client.testing = True

        def replay(emit):
            emit("phase", dict(name="measured", at=0))
            if leg == "download":
                emit("interval", record["intervals"][0])
                emit("summary", record["summaries"][0])
            else:
                emit("interval", point | dict(direction="download"))
            emit("interval", point | dict(omitted=True))
            emit("interval", point | dict(bytes=0, mbps=0))
            emit("interval", point)
            assert client.cancel.wait(6)
            return record

        app = QApplication.instance()
        client._measure(replay, client.fail, client.event_data, save=desk.store.save)
        try:
            wait_for(app, lambda: measured or client.job is None)
            assert measured == [point]
            label = accessible(client.detail)
            assert label.startswith(leg.title()) and label.endswith("20.00 Mbps")
            assert f"{point['role'].title()} interval" in label
            assert desk.activity.link.isVisible() and desk.activity.link.isEnabled()
            desk.activity.link.click()
            assert client.cancel.is_set()
        finally:
            if client.job and client.stop.isEnabled():
                client.stop.click()
            wait_for(app, lambda: client.job is None)
        assert accessible(client.state) == "Cancelled", client.detail.text()
        assert client.plan() == PLAN
        assert desk.store.read(record["id"])["outcome"] == "cancelled"

    for record, leg in zip(installed_stop_records(), PLAN.legs, strict=True):
        with monkeypatch.context() as patch:
            interrupt(record, leg, patch)
    check_history(history(desk.store.path), "fixture")


@pytest.mark.parametrize("leg", ["upload", "download"])
def test_stop_while_native_payload_is_arriving_in_memory(desk, monkeypatch, leg):
    app, client = QApplication.instance(), desk.client
    desk.client_button.click()
    received = _native_payload(monkeypatch, leg)
    client.demo.click()
    try:
        wait_for(app, lambda: received.is_set() or client.job is None, timeout=7)
        assert received.is_set(), client.detail.text()
        _stop_link(desk, leg)
    finally:
        if client.job and client.stop.isEnabled():
            client.stop.click()
        wait_for(app, lambda: client.job is None)
    assert client.state.text() == "Simulation stopped", client.detail.text()
    assert client.last["source"] == "simulated"
    _check_interrupted_legs(client.last, leg)
    assert not desk.store.list_runs() and not desk.activity.link.isVisible()
    assert all(t.name != "PiNT Flow simulated peer" for t in threading.enumerate())


@pytest.mark.parametrize("close_window", [False, True], ids=["stay-open", "close-during-save"])
def test_link_stop_closes_before_history_save(desk, close_window):
    app, client, link = QApplication.instance(), desk.client, desk.activity.link
    record = load(Path(__file__).parent / "fixtures/v1/tcp-forward.json")
    record.update(elapsed=2, outcome="completed")
    saving, release, saved = threading.Event(), threading.Event(), threading.Event()
    close_attempts = []

    class ObserveClose(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Close:
                close_attempts.append(saved.is_set())
            return False

    if close_window:
        observer = ObserveClose(desk)
        desk.installEventFilter(observer)

    def save(result):
        saving.set()
        assert release.wait(10)
        desk.store.save(result)
        saved.set()

    client._prepare("Preparing", "Fixture")
    client.testing = True
    client._measure(lambda emit: record, client.fail, save=save)
    try:
        assert saving.wait(3)
        wait_for(app, lambda: not client.stop.isEnabled())
        desk.settings_button.click()
        client.tick()
        assert client.state.text() == link.text() == "Saving result…"
        assert link.isVisible() and not link.isEnabled()
        assert client.testing and client.job and not client.setup.isEnabled()
        assert not client.start.isEnabled() and not client.demo.isEnabled()
        link.click()
        client.stop.click()
        if close_window:
            assert not desk.close()
            # Observe a real retry from the window's timer while the writer is blocked.
            wait_for(app, lambda: len(close_attempts) >= 2)
            assert desk.closing and desk.isVisible() and not any(close_attempts)
            assert "finish saving" in desk.statusBar().currentMessage()
            assert not client.stop.isEnabled() and not link.isEnabled()
        assert not client.cancel.is_set()
    finally:
        release.set()
        wait_for(app, lambda: client.job is None and not (desk.closing and desk.isVisible()))
    if close_window:
        assert close_attempts[-1] and not desk.isVisible()
    else:
        assert desk.isVisible() and client.setup.isEnabled()
    assert not client.testing and not link.isVisible() and not client.cancel.is_set()
    assert client.state.text() == "Completed", client.detail.text()
    assert desk.store.read(record["id"])["outcome"] == "completed"


@pytest.mark.parametrize("global_stop", [False, True])
def test_stop_during_queued_completion_and_next_measurement(desk, monkeypatch, global_stop):
    app, client, link = QApplication.instance(), desk.client, desk.activity.link
    button = link if global_stop else client.stop
    active = threading.Event()

    def simulate(*, cancel):
        if active.is_set():
            assert cancel.wait(3)
        result = new_run(Plan(), "fixture", simulated=True)
        result.update(elapsed=1, outcome="cancelled" if cancel.is_set() else "simulated")
        return result

    monkeypatch.setattr("flow.simulation.simulate", simulate)
    client.demo.click()
    previous = client.cancel
    # Hold back Qt delivery until the worker has returned. A click can arrive first.
    client.job.thread.join(3)
    assert not client.job.thread.is_alive() and button.isEnabled()
    button.click()
    assert not previous.is_set() and not client.stop.isEnabled() and not link.isEnabled()
    assert "Stopping" not in link.text()
    wait_for(app, lambda: client.job is None)
    assert client.state.text() == "Simulated"

    active.set()
    client.demo.click()
    client.measurement_finished.emit(previous)  # Stale completion cannot disable a new run.
    assert client.stop.isEnabled() and link.isEnabled()
    button.click()
    assert client.cancel.is_set() and not previous.is_set()
    assert not link.isEnabled() and not client.stop.isEnabled()
    wait_for(app, lambda: client.job is None)
    assert client.state.text() == "Simulation stopped"
    assert not desk.store.list_runs()


@pytest.mark.parametrize("kind", ["link", "host", "av"])
def test_navigation_keeps_stop_in_view_until_teardown(desk, kind):
    w = desk
    w.resize(800, 540)
    page = dict(link=w.client, host=w.server, av=w.video)[kind]
    # Leave the original Stop slots in place. No workers are launched.
    if kind == "link":
        page.testing = True
    elif kind == "host":
        page.task = object()
    else:
        page.starting = True
    page.stop.setEnabled(True)
    try:
        w.history_button.click()
        settle()
        stop = getattr(w.activity, kind)
        assert stop.isVisible() and stop.isEnabled()
        assert w.rect().contains(stop.mapTo(w, stop.rect().bottomRight()))
        w.show_start()
        stop.setFocus()
        press(stop)
        assert page.cancel.is_set()
        w.settings_button.click()
        assert stop.isVisible() and "Stopping" in stop.text() and not stop.isEnabled()
    finally:
        w.client.testing = w.video.starting = False
        w.server.task = None
    w.show_start()
    assert not w.activity.isVisible()


def test_navigation_keeps_path_work_visible(desk):
    thread = SimpleNamespace(is_alive=lambda: True)
    desk.client.check = SimpleNamespace(thread=thread)
    desk.server_button.click()
    assert desk.activity.path.isVisible()
    desk.activity.path.click()
    assert desk.client.isVisible()
    desk.client.check = None
    desk.show_start()
    assert not desk.activity.isVisible()


def test_editing_engine_revokes_pending_av_approval(desk, monkeypatch):
    # Fake the role only. All live controls and checks remain held.
    monkeypatch.setattr(desk.video.role, "currentData", lambda: "client")
    desk.video.approve.setChecked(True)
    desk.file.setText("different engine")
    assert not desk.video.approve.isChecked()
    desk.video.approve.setChecked(True)
    desk.load_engine(save=True)
    assert not desk.video.approve.isChecked()


def test_global_stop_works_during_a_blocked_av_save(desk, monkeypatch):
    w, app = desk, QApplication.instance()
    entered, release = threading.Event(), threading.Event()
    save = w.store.save_av

    def blocked(data):
        entered.set()
        assert release.wait(2)
        return save(data)

    monkeypatch.setattr(w.store, "save_av", blocked)
    w.video_button.click()
    w.video.finish(sample("edge"))
    w.client.testing = True
    w.client.stop.setEnabled(True)
    try:
        w.video.keep.click()
        wait_for(app, entered.is_set)
        w.show_start()
        assert w.activity.link.isVisible()
        QTimer.singleShot(0, w.activity.link.click)
        wait_for(app, w.client.cancel.is_set)
        assert w.history.av.busy and not w.video.keep.isEnabled()
    finally:
        release.set()
        w.client.unlock()
    wait_for(app, lambda: not w.history.av.busy)
    assert w.store.list_av()[1] == 1


def test_disconnect_keeps_pending_join_visible(desk):
    page = desk.controller
    page.endpoint = SimpleNamespace(busy=False, close=Mock())
    page.job = Mock()
    try:
        page._disconnect()
        page.endpoint.close.assert_called_once_with(wait=False)
        desk.show_start()
        assert desk.activity.joined.isVisible()
        assert "Cancelling join" in page.identity.text()
    finally:
        page.job = None
        page._update()
    desk.activity.sync()
    assert not page.endpoint and desk.activity.joined.isHidden()
