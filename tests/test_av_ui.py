"""Exercise only the AV widget, in memory and with a temporary JSON export."""

import json
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from flow import av, av_ui
from flow.av import live
from flow.av_ui import VideoPath
from flow.widgets import theme


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    widget = VideoPath()
    widget.show()
    app.processEvents()
    yield widget
    widget.cancel.set()
    if widget.job:
        widget.job.thread.join(1)
    widget.close()
    app.processEvents()
    # Dispose of each top-level widget before Qt's shared application shuts down.
    shiboken6.delete(widget)


def wait_for(condition):
    deadline = time.monotonic() + 3
    while not condition() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    assert condition()


def finish(page):
    wait_for(lambda: page.job is None)
    assert page.result, page.status.text()
    assert not page.approve.isChecked() and not page.start.isEnabled()


def test_load_examples_and_require_fresh_approval(page):
    assert not page.start.isEnabled()
    page.begin()
    assert not page.job
    for scenario in av.SCENARIOS:
        page.scenario.setCurrentIndex(page.scenario.findData(scenario))
        assert page.settings() == av.example_settings(scenario)
        assert page.preview.text() == av.preview(page.settings())
        assert not page.start.isEnabled()
        page.approve.click()
        assert page.start.isEnabled()
    page.scenario.setCurrentIndex(page.scenario.findData("healthy"))
    page.approve.setChecked(True)
    for change in (
        lambda: page.profile.setCurrentIndex(page.profile.findData("custom")),
        lambda: page.bitrate.setValue(150),
        lambda: page.ceiling.setValue(600),
        lambda: page.local.setCurrentIndex(1),
        page.reverse.click,
        lambda: page.mode.setCurrentIndex(1),
    ):
        change()
        assert not page.start.isEnabled() and not page.approve.isChecked()
        page.approve.click()
    assert page.settings().bitrate_mbps == 150 and page.settings().reverse
    page.profile.setCurrentIndex(page.profile.findData("fixed"))
    assert page.bitrate.isVisible() and page.bitrate.minimum() == 200
    assert page.bitrate.maximum() == 950 and page.bitrate.value() >= 200


def test_simulate_and_export(page, tmp_path, monkeypatch):
    simulate = av.simulate

    def fast(*args, **kwargs):
        return simulate(*args, **(kwargs | {"tick": 0}))

    monkeypatch.setattr(av, "simulate", fast)
    page.approve.click()
    page.start.click()
    finish(page)
    assert page.result["outcome"] == "completed"
    assert page.highest.text() == "500 Mbps"
    assert page.working.text() == "404 Mbps"
    assert "Mbps sent" in page.delivery.text() and "Mbps received" in page.delivery.text()
    assert page.text.toPlainText() == av.report(page.result)
    path = tmp_path / "simulation.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    page.save.click()
    assert json.loads(path.read_text(encoding="utf-8")) == page.result
    page.reverse.click()
    assert page.results.isHidden() and page.result is None


def test_stop_active_simulation(page):
    page.approve.click()
    page.start.click()
    assert not page.fields.isEnabled() and not page.start.isEnabled()
    assert page.stop.isEnabled()
    page.stop.click()
    assert page.cancel.is_set() and not page.stop.isEnabled()
    finish(page)
    assert page.result["outcome"] == "cancelled"
    assert page.highest.text() == page.working.text() == "None"
    assert page.fields.isEnabled() and page.approve.isEnabled()


TOKEN = "a" * 64 + "." + "b" * 43


@pytest.fixture
def fake_link(monkeypatch):
    """Replace both launch paths before simulating the UI of a live-capable build.

    The actual engine, transport and checkout guard remain untouched.
    """
    api = SimpleNamespace(
        Link=live.Link,
        preview_live=live.preview_live,
        valid_invitation=live.valid_invitation,
        run_client=Mock(),
        run_peer=Mock(),
    )
    monkeypatch.setattr(av_ui, "live", api)
    monkeypatch.setattr(
        av_ui, "safety", SimpleNamespace(OFFLINE_NOTICE="", require_live=Mock())
    )
    monkeypatch.setattr(av_ui, "native_path", Mock(return_value={"mtu": 1500}))
    monkeypatch.setattr(av_ui, "socket", SimpleNamespace(gethostname=lambda: "AV desk"))
    return api


def configure(page, role):
    page.owner = SimpleNamespace(
        stock_engine=Mock(return_value=object()),
        prepare_av_engine=lambda cancel, ready, failed: ready(page.owner.stock_engine()),
        closing=False,
        client=SimpleNamespace(testing=False, sources={("Link A", "192.0.2.1"): "Ethernet"}),
        server=SimpleNamespace(task=None),
        controller=SimpleNamespace(endpoint=None),
    )
    assert page.role.currentData() == "simulation"
    page.role.setCurrentIndex(page.role.findData(role))
    page.local_ip.setCurrentIndex(page.local_ip.findData("192.0.2.1"))
    page.peer_ip.setText("192.0.2.2")
    page.begin()
    assert not page.job and not page.owner.stock_engine.called


@pytest.fixture
def held(fake_link):
    av_ui.safety.OFFLINE_NOTICE = "Offline"
    return fake_link


def test_offline_mode_blocks_both_roles(held, page):
    configure(page, "client")
    page.token.setText(TOKEN)
    for role in ("client", "peer"):
        index = page.role.findData(role)
        assert not page.role.model().item(index).isEnabled()
        page.role.setCurrentIndex(index)
        assert page.preview.text() == "Offline"
        assert not page.approve.isEnabled() and not page.start.isEnabled()
        page.begin()
    assert not page.owner.stock_engine.called
    assert not held.run_peer.called and not held.run_client.called


def test_live_client_preview_approval_and_report(fake_link, page, tmp_path, monkeypatch):
    configure(page, "client")
    page.token.setText("incomplete")
    assert not page.approve.isEnabled()
    page.token.setText(TOKEN)
    link = live.Link("192.0.2.1", "192.0.2.2")
    assert page.preview.text() == live.preview_live(page.settings(), link, peer=False)
    assert TOKEN not in page.preview.text()
    page.approve.click()
    page.control.setValue(5201)
    assert not page.approve.isChecked() and not page.approve.isEnabled()
    page.control.setValue(5212)
    page.approve.click()
    page.peer_ip.setText("192.0.2.3")
    assert not page.approve.isChecked()
    page.peer_ip.setText("192.0.2.2")
    fake_link.run_client.return_value = av.simulate(page.settings(), approved=True) | {
        "source": "live",
        "scenario": None,
        "measurement": {
            "client_ip": link.local_ip,
            "peer_ip": link.peer_ip,
            "port": link.port,
            "control_port": link.control_port,
            "started_utc": "2026-12-26T12:00:00+00:00",
            "supervised_by": "peer",
        },
    }
    page.approve.click()
    page.start.click()
    finish(page)
    page.owner.stock_engine.assert_called_once_with()
    args, options = fake_link.run_client.call_args
    assert args == (page.settings(), link, page.owner.stock_engine.return_value, TOKEN)
    assert options["approved"] is True and options["cancel"] is page.cancel
    assert options["expected_device"] == "Link A"
    assert not page.token.text() and not page.approve.isEnabled()
    assert "Live" in page.heading.text() and "both IP addresses" in page.delivery.text()
    assert page.text.toPlainText() == av.report(page.result)
    assert link.local_ip in page.text.toPlainText() and link.peer_ip in page.text.toPlainText()
    assert TOKEN not in page.text.toPlainText()
    path = tmp_path / "example.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    page.save.click()
    data = path.read_text(encoding="utf-8")
    assert json.loads(data) == page.result and TOKEN not in data


@pytest.mark.parametrize("action", ["stop", "close", "edit", "missing"])
def test_engine_lookup_cannot_revive_approval(fake_link, page, action):
    configure(page, "peer")

    def lookup():
        page.begin()  # Re-entry while the first engine check is pending.
        if action == "stop":
            page.stop.click()
        elif action == "close":
            page.owner.closing = True
            page.halt()
        elif action == "edit":
            page.port.setValue(5203)
        else:
            return None
        return object()

    page.owner.stock_engine.side_effect = lookup
    page.approve.click()
    page.start.click()
    page.owner.stock_engine.assert_called_once_with()
    assert not page.job and not fake_link.run_peer.called
    assert not page.start.isEnabled() and not page.approve.isChecked()


@pytest.mark.parametrize("changed", [False, True])
def test_live_peer_stop_clears_invitation(fake_link, page, monkeypatch, changed):
    clipboard = Mock()
    monkeypatch.setattr(av_ui, "QApplication", SimpleNamespace(clipboard=lambda: clipboard))
    configure(page, "peer")

    def peer(settings, link, engine, *, approved, cancel, progress, invite, expected_device):
        assert approved and expected_device == "Link A"
        invite(TOKEN)
        cancel.wait(2)
        invite(TOKEN)  # A late event cannot restore the cancelled invitation.
        raise ValueError(TOKEN)

    fake_link.run_peer.side_effect = peer
    page.approve.click()
    page.start.click()
    wait_for(lambda: page.pairing.isVisible())
    assert page.invite.text() == TOKEN and page.stop.isEnabled()
    page.copy_invite.click()
    clipboard.setText.assert_called_once_with(TOKEN)
    clipboard.text.return_value = "new text" if changed else TOKEN
    page.stop.click()
    assert not page.invite.text() and page.pairing.isHidden()
    wait_for(lambda: page.job is None)
    assert not page.invite.text() and TOKEN not in page.status.text()
    assert clipboard.clear.call_count == (0 if changed else 1)


def test_invitation_disappears_on_pairing_before_the_test_ends(fake_link, page):
    configure(page, "peer")
    joined = threading.Event()

    def peer(*_, invite, cancel, **kwargs):
        invite(TOKEN)
        joined.wait(2)
        invite("")
        cancel.wait(2)
        raise ValueError("Cancelled")

    fake_link.run_peer.side_effect = peer
    page.approve.click()
    page.start.click()
    wait_for(lambda: page.pairing.isVisible())
    joined.set()
    wait_for(lambda: page.pairing.isHidden())
    assert not page.invite.text() and page.stop.isEnabled() and page.job
    page.stop.click()
    wait_for(lambda: page.job is None)


@pytest.mark.parametrize("role", ["client", "peer"])
@pytest.mark.parametrize("other", ["client", "server", "managed", "during-check"])
def test_live_av_waits_for_other_measurements(fake_link, page, role, other):
    configure(page, role)
    if role == "client":
        page.token.setText(TOKEN)
    if other == "client":
        page.owner.client.testing = True
    elif other == "server":
        page.owner.server.task = object()
    elif other == "managed":
        page.owner.controller.endpoint = SimpleNamespace(busy=True)
    else:

        def lookup():
            page.owner.controller.endpoint = SimpleNamespace(busy=True)
            return object()

        page.owner.stock_engine.side_effect = lookup
    page.approve.click()
    page.start.click()
    assert not page.job and not page.approve.isChecked()
    assert "finish" in page.status.text().lower()
    fake_link.run_client.assert_not_called()
    fake_link.run_peer.assert_not_called()
    assert not page.testing


def test_live_av_stays_busy_until_stop_completes(fake_link, page):
    configure(page, "peer")
    release = threading.Event()

    def peer(*_, **kwargs):
        release.wait(1)
        raise ValueError("Cancelled")

    fake_link.run_peer.side_effect = peer
    page.approve.click()
    page.start.click()
    try:
        assert page.testing
        page.stop.click()
        assert page.testing
    finally:
        release.set()
        wait_for(lambda: page.job is None)
    assert not page.testing


@pytest.mark.parametrize("role", ["client", "peer"])
@pytest.mark.parametrize(
    "local,reverse,action",
    [
        ("encoder", False, "Sends from encoder to decoder"),
        ("decoder", False, "Receives at decoder from encoder"),
        ("encoder", True, "Receives at encoder from decoder"),
        ("decoder", True, "Sends from decoder to encoder"),
    ],
)
def test_av_review_describes_this_end(fake_link, page, role, local, reverse, action):
    configure(page, role)
    page.local.setCurrentIndex(page.local.findData(local))
    page.reverse.setChecked(reverse)
    if role == "client":
        page.token.setText(TOKEN)
    remote = "peer" if role == "client" else "client"
    assert f"This computer ({role}) · AV desk · Link A · 192.0.2.1" in page.review.text()
    assert f"{action} ({remote}) · 192.0.2.2" in page.review.text()
    for detail in ("iPerf3", "500 Mbps", "940 Mbps ceiling", "30 s confirmation"):
        assert detail in page.preview.text()
    assert TOKEN not in page.review.text() + page.preview.text() + page.route.text()
    assert page.approve.isEnabled() and not page.start.isEnabled()
    page.approve.click()
    page.reverse.click()
    assert not page.start.isEnabled()
    page.owner.stock_engine.assert_not_called()
    fake_link.run_client.assert_not_called()
    fake_link.run_peer.assert_not_called()


def test_av_refresh_never_follows_a_moved_address(fake_link, page, monkeypatch):
    configure(page, "peer")
    monkeypatch.setattr(av_ui, "local_sources", lambda: {("Link B", "192.0.2.1"): "Wi-Fi"})
    page.approve.click()
    page.refresh_button.click()
    wait_for(lambda: page.scan is None)
    assert not page.approve.isChecked() and not page.approve.isEnabled()
    assert page.local_ip.missing and "Select an active adapter" in page.route.text()
    page.local_ip.setCurrentIndex(page.local_ip.findData("192.0.2.1"))
    assert page.approve.isEnabled() and not page.start.isEnabled()
    assert "Link B" in page.review.text()
    av_ui.native_path.assert_called_with(
        "192.0.2.2", 5201, "192.0.2.1", expected_device="Link B"
    )
    page.approve.click()
    av_ui.native_path.return_value = {"mtu": 1200}
    page.start.click()
    assert not page.approve.isChecked() and not page.approve.isEnabled()
    assert "MTU of at least 1228" in page.route.text()
    page.owner.stock_engine.assert_not_called()
    fake_link.run_peer.assert_not_called()


def test_av_rechecks_adapter_after_engine_check(fake_link, page):
    configure(page, "client")
    page.token.setText(TOKEN)

    def moved():
        av_ui.native_path.side_effect = ValueError(
            "Address moved. Refresh and select it again."
        )
        return object()

    page.owner.stock_engine.side_effect = moved
    page.approve.click()
    page.start.click()
    wait_for(lambda: page.job is None)
    assert not page.approve.isChecked() and not page.token.text()
    assert "Address moved" in page.route.text() and "Refresh" in page.route.text()
    fake_link.run_client.assert_not_called()


@pytest.mark.parametrize("action", ["stop", "close", "edit", "complete"])
def test_delayed_av_check_keeps_input_responsive(page, fake_link, monkeypatch, action):
    from flow import desktop

    configure(page, "peer")
    started, release = threading.Event(), threading.Event()
    approved = object()

    def delayed(path, *, cancel):
        assert path == "fixture" and cancel is page.cancel
        started.set()
        assert release.wait(2)
        return approved

    monkeypatch.setattr(desktop, "discover", delayed)
    owner = QObject(page)
    for key, value in vars(page.owner).items():
        setattr(owner, key, value)
    page.owner = owner
    owner._show_engine = Mock()
    owner.file = Mock()
    owner.file.text.return_value = "fixture"
    owner.prepare_av_engine = lambda *args: desktop.Window._lookup_av_engine(owner, *args)
    fake_link.run_peer.return_value = av.simulate(page.settings(), approved=True)
    page.approve.click()
    try:
        page.start.click()
        wait_for(started.is_set)
        assert page.starting and page.stop.isEnabled() and page.testing
        if action == "stop":
            QTimer.singleShot(0, lambda: QTest.keyClick(page.stop, Qt.Key_Space))
            wait_for(page.cancel.is_set)
        elif action == "close":
            owner.closing = True
            page.halt()
        elif action == "edit":
            owner.file.text.return_value = "changed"
        assert not fake_link.run_peer.called
    finally:
        release.set()
    wait_for(lambda: not page.starting and not page.job)
    assert not page.testing and not page.approve.isChecked()
    assert owner.av_lookup is None
    assert (
        owner._show_engine.call_count
        == fake_link.run_peer.call_count
        == int(action == "complete")
    )


@pytest.mark.parametrize("light", [False, True])
def test_keep_av_is_explicit_and_preserves_evidence_on_failure(page, light):
    page.setStyleSheet(theme(light))
    page.owner = SimpleNamespace(history=Mock())
    result = av.simulate(page.settings(), approved=True)
    page.finish(result)
    keep = page.owner.history.keep_av
    keep.assert_not_called()
    keep.side_effect = ValueError("Archive full.")
    page.keep.setFocus()
    QTest.keyClick(page.keep, Qt.Key_Space)
    keep.assert_called_once()
    assert keep.call_args.args[0] is result
    assert "Archive full" in page.saved.text() and page.keep.isEnabled()
    assert page.result == result and page.save.isEnabled()
    keep.side_effect = lambda result, saved, failed: saved()
    QTest.keyClick(page.keep, Qt.Key_Space)
    assert "Simulated" in page.saved.text() and not page.keep.isEnabled()
    assert keep.call_count == 2 and not page.approve.isChecked()
