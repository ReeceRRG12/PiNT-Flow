"""A failed listener shutdown must keep its owner and a visible retry action."""

import os
import subprocess
from concurrent.futures import Future
from threading import Event
from unittest.mock import Mock

import pytest

from flow import process, server
from flow.engine import Engine


def listener():
    engine = Engine("fixture", "fixture", frozenset(("-s", "-B", "-p", "--version4")))
    host = server.Server(engine, bind="192.0.2.10", mode="timed", seconds=1)
    host._state = "Ready"
    host._start = 1
    host._process = Mock(child=object())
    host._process.poll.return_value = None
    return host


def on_stop(host):
    """Finish the fake watcher inside join, without a thread or a listening socket."""
    watcher = host._thread = Mock()
    watcher.is_alive.return_value = False

    def finish(timeout):
        assert 0 < timeout <= 5 and host._cancelled.is_set()
        watcher.join.side_effect = None
        host._watch(host._process)

    watcher.join.side_effect = finish


def test_stop_rechecks_child_even_after_watcher_has_exited():
    host = listener()
    child = host._process
    on_stop(host)
    child.stop.side_effect = subprocess.TimeoutExpired("fixture", 1)
    with pytest.raises(RuntimeError, match="confirm iPerf3 shutdown"):
        host.stop()
    assert host.status()["running"] and host.status()["state"] == "Failed"
    assert "confirm iPerf3 shutdown" in host.status()["error"]
    child.stop.assert_called_once()
    # Even a successful return from stop is insufficient while poll reports no exit.
    child.stop.side_effect = None
    with pytest.raises(RuntimeError, match="confirm iPerf3 shutdown"):
        host.stop()
    assert child.stop.call_count == 2 and host.status()["running"]
    child.poll.return_value = 0
    host.stop()
    assert not host.status()["running"] and host.status()["state"] == "Stopped"
    assert not host.status()["error"]


def test_partial_startup_error_survives_a_successful_retry():
    host = listener()
    child = host._process
    child.stop.side_effect = OSError("fixture failure")
    host._finish(child, "Failed", "Cannot start watcher.")
    assert "Cannot start watcher." in host.status()["error"]
    assert "fixture failure" in host.status()["error"] and host.status()["running"]
    child.stop.side_effect = None
    child.poll.return_value = 1
    host.stop()
    assert host.status()["error"] == "Cannot start watcher."
    assert not host.status()["running"] and host.status()["state"] == "Failed"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    import shiboken6
    from PySide6.QtWidgets import QApplication

    from flow import desktop, safety
    from tests.test_ui import offline_ui, wait_for

    monkeypatch.setenv("FLOW_HOME", str(tmp_path))
    monkeypatch.setattr("socket.gethostname", lambda: "Test desk")
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    offline_ui(monkeypatch, safety.NOTICE)
    app = QApplication.instance() or QApplication([])
    window = desktop.Window()
    window.resize(800, 540)
    window.show()
    page = window.server
    wait_for(app, lambda: page.scan is None)
    page.transport.setCurrentText("iPerf3")
    page.server = listener()
    page.task = Future()
    page.task.set_result(None)
    page.setup.setEnabled(False)
    page.stop.setEnabled(True)
    try:
        yield window, lambda condition: wait_for(app, condition)
    finally:
        page.timer.stop()
        page.pool.shutdown(wait=False, cancel_futures=True)
        shiboken6.delete(window)


def test_expiry_failure_keeps_retry_visible_on_other_pages(desk, monkeypatch):
    window, wait = desk
    page = window.server
    host = page.server
    child = host._process
    monkeypatch.setattr(server, "monotonic", lambda: 4)
    child.stop.side_effect = OSError("fixture failure")
    host._watch(child)  # Lifetime already exceeded. No socket inspection.
    page._poll()
    window.settings_button.click()
    assert page.task and not page.setup.isEnabled()
    assert window.activity.host.isVisible() and window.activity.host.isEnabled()
    assert "Retry" in window.activity.host.text()
    assert "fixture failure" in page.detail.text() and not page.timer.isActive()
    child.stop.side_effect = lambda: setattr(child.poll, "return_value", 0)
    window.activity.host.click()
    wait(lambda: page.task is None)
    window.activity.sync()
    assert child.stop.call_count == 2 and page.setup.isEnabled()
    assert not window.activity.host.isVisible() and page.state.text() == "Stopped"


def test_poll_waits_for_stop_future_before_releasing_server(desk):
    window, _ = desk
    page = window.server
    page.cancel.set()
    page.ending = Future()
    page.server._state = "Stopped"
    page._poll()
    assert page.task and not page.setup.isEnabled()
    page.ending.set_exception(RuntimeError("late failure"))
    page._poll()
    assert page.task and page.retry_stop and page.stop.isEnabled()
    assert "late failure" in page.detail.text()


def test_close_waits_for_explicit_retry_after_unconfirmed_shutdown(desk):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    window, wait = desk
    page = window.server
    on_stop(page.server)
    child = page.server._process
    release = Event()

    def delayed_stop():
        assert release.wait(2)
        raise OSError("fixture failure")

    child.stop.side_effect = delayed_stop
    window.settings_button.click()
    try:
        assert not window.close() and window.isVisible()
        assert page.ending and not page.ending.done()
    finally:
        release.set()
    wait(lambda: page.retry_stop)
    assert window.isVisible() and page.isVisible() and page.task
    assert not page.timer.isActive() and page.stop.isEnabled()
    assert "fixture failure" in page.detail.text()
    viewport = window.pages.currentWidget().viewport()
    assert viewport.rect().contains(
        page.stop.rect().translated(page.stop.mapTo(viewport, QPoint()))
    )
    assert not window.close()
    child.stop.assert_called_once()
    child.stop.side_effect = lambda: setattr(child.poll, "return_value", 0)
    QTest.keyClick(page.stop, Qt.Key_Space)
    wait(lambda: not window.isVisible())
    assert child.stop.call_count == 2 and page.task is None


def closing_check(window, monkeypatch):
    """The window is asked to close while iPerf3 is still being checked."""
    child = window.server.server._process
    on_stop(window.server.server)
    child.stop.side_effect = lambda: setattr(child.poll, "return_value", 0)
    # The server still has to stop, so close() is refused and the check then succeeds.
    monkeypatch.setattr(window, "stock_engine", lambda: window.close() or Mock())


def test_client_never_starts_a_test_once_flow_is_closing(desk, monkeypatch):
    from flow import client_ui

    window, wait = desk
    client = window.client
    run, question = Mock(), Mock(return_value=client_ui.QMessageBox.Yes)
    monkeypatch.setattr(client_ui, "OFFLINE_NOTICE", "")
    monkeypatch.setattr(client_ui, "run", run)
    monkeypatch.setattr(client_ui.QMessageBox, "question", question)
    client.transport.setCurrentText("iPerf3")
    client.host.setText("192.0.2.9")
    closing_check(window, monkeypatch)
    client.begin()
    assert window.closing and not client.testing and client.job is None
    question.assert_not_called()
    wait(lambda: not window.isVisible())
    run.assert_not_called()


def test_controller_never_joins_once_flow_is_closing(desk, monkeypatch):
    from flow import control
    from flow.model import Plan

    window, wait = desk
    page, endpoint = window.controller, Mock()
    monkeypatch.setattr(control, "Endpoint", endpoint)
    monkeypatch.setattr(page, "_plan", lambda: Plan(host="192.0.2.9", rate=1))
    closing_check(window, monkeypatch)
    page._connect()
    assert window.closing and page.endpoint is None and page.job is None
    endpoint.assert_not_called()
    wait(lambda: not window.isVisible())


def test_close_waits_for_a_history_export(desk):
    window, wait = desk
    window.server.task = None
    release, written = Event(), []
    window.history._work(lambda: release.wait(3), written.append)
    try:
        assert not window.close() and window.isVisible()
        assert "History" in window.statusBar().currentMessage()
        assert not written
    finally:
        release.set()
    wait(lambda: not window.isVisible())
    assert written == [True]


def test_nothing_starts_until_iperf3_has_stopped(desk, monkeypatch, lingering):
    from flow import client_ui, server_ui
    from flow.start_ui import HELD_NOTICE

    window, wait = desk
    host = window.server
    host.task = None
    host.setup.setEnabled(True)
    for module in (client_ui, server_ui):
        monkeypatch.setattr(module, "OFFLINE_NOTICE", "")
    lookup = Mock(side_effect=AssertionError("Engine lookup"))
    monkeypatch.setattr(window, "stock_engine", lookup)
    with pytest.raises(process.StopError, match="could not confirm"):
        process.stop(lingering)
    window.activity.sync()
    retry = window.activity.helper
    assert retry.isVisible() and retry.isEnabled() and retry.text() == "Retry iPerf3 stop"

    window.client.transport.setCurrentText("iPerf3")
    for start in (window.client.begin, host._start):
        window.notice("")
        host.start.setEnabled(True)
        start()
        assert window.statusBar().currentMessage() == HELD_NOTICE
    assert window.client.job is None and host.task is None
    with pytest.raises(ValueError, match="Retry iPerf3 stop"):
        window.video._require_idle()

    retry.click()
    assert not retry.isEnabled() and retry.text() == "Stopping iPerf3…"
    wait(lambda: retry.isEnabled())
    assert lingering.stop.call_count == 2 and retry.isVisible()
    assert window.statusBar().currentMessage() == process.NOT_STOPPED
    lingering.stop.side_effect = lambda: setattr(lingering.poll, "return_value", -9)
    retry.click()
    wait(lambda: not retry.isVisible())
    window.video._require_idle()
    assert not window.client._other_test()


def test_close_keeps_trying_until_iperf3_has_stopped(desk, lingering):
    window, wait = desk
    window.server.task = None
    with pytest.raises(process.StopError):
        process.stop(lingering)
    assert not window.close() and window.isVisible()
    wait(lambda: lingering.stop.call_count >= 3)
    assert window.isVisible() and "iPerf3" in window.statusBar().currentMessage()
    lingering.stop.side_effect = lambda: setattr(lingering.poll, "return_value", -9)
    wait(lambda: not window.isVisible())
