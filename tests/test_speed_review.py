"""Pre-test reviews with synthetic adapters and no engine, listener or route lookup."""

import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from flow import client_ui, native, server_ui
from flow.widgets import Task
from tests.test_ui import wait_for


@pytest.fixture
def pages(monkeypatch):
    app = QApplication.instance() or QApplication([])
    rows = [
        dict(name="LAN A", up=True, kind="Ethernet", addresses=["192.0.2.10"]),
        dict(name="LAN B", up=True, kind="Wi-Fi", addresses=["192.0.2.12"]),
    ]
    for module in (client_ui, server_ui):
        monkeypatch.setattr(module, "socket", SimpleNamespace(gethostname=lambda: "Test desk"))
        monkeypatch.setattr(module, "interfaces", lambda: rows)
        monkeypatch.setattr(module, "OFFLINE_NOTICE", "Offline test")
    owner = SimpleNamespace(
        store=SimpleNamespace(profiles=dict), engine=None, notice=Mock(), stock_engine=Mock()
    )
    client = client_ui.Client(owner)
    server = server_ui.ServerPage(owner)
    try:
        wait_for(app, lambda: server.scan is None)
        yield client, server
        owner.stock_engine.assert_not_called()
        assert client.job is server.task is None
        assert not client.start.isEnabled() and not server.start.isEnabled()
    finally:
        server.shutdown()
        for page in (client, server):
            page.close()
            shiboken6.delete(page)


def test_review_tracks_local_role_and_explicit_advanced_choices(pages):
    client, _ = pages
    client.show()
    client.host.setText("192.0.2.20")
    client.bind.setCurrentIndex(1)
    text = client.estimate.text()
    assert "This computer (client) · Test desk · LAN A (Ethernet)  ·  192.0.2.10" in text
    assert "Other end (server) · 192.0.2.20 · Port 5202" in text
    assert native.NAME in text and "send, then receive" in text
    assert "no rate limit" in text and "20 s total" in text
    before = client.plan()
    QTest.keyClick(client.advance, Qt.Key_Space)
    assert client.plan() == before and client.choices.isVisible()
    QTest.keyClick(client.limit_choice, Qt.Key_Space)
    assert client.is_native and not client.speed_test and client.choices.isHidden()
    client.bind.setCurrentIndex(2)
    client.native_direction.setCurrentText("Download")
    client.native_rate.setValue(1.123456)
    client.native_duration.setValue(7)
    text = client.estimate.text()
    assert "LAN B" in text and "192.0.2.12" in text
    assert "receive from server" in text and "1.123456 Mbps" in text and "7 s total" in text
    client.advance.click()
    client.stock_choice.click()
    assert not client.is_native and client.advanced.isVisible()
    client.host.setText("192.0.2.20")
    client.controls["direction"][1].setCurrentText("Both simultaneously")
    client.controls["streams"][1].setValue(2)
    text = client.estimate.text()
    assert "Automatic route" in text and "iPerf3 TCP" in text
    assert "Send and receive simultaneously" in text and "2 × 10 Mbps" in text
    assert "40 Mbps total" in text and "3 s total" in text
    assert client.check is None


def test_path_problems_stay_beside_the_choice_until_it_changes(pages, monkeypatch):
    client, _ = pages
    failed = Mock(side_effect=ValueError("Cannot verify the selected interface."))
    monkeypatch.setattr(client_ui, "native_path", failed)
    client.bind.setCurrentIndex(1)
    client.host.setText("192.0.2.10")
    assert "different LAN hosts" in client.path.text()
    client.host.setText("192.0.2.20")
    failed.assert_not_called()
    client.inspect_button.click()
    wait_for(QApplication.instance(), lambda: not client.path_action.isHidden())
    assert "Cannot verify" in client.path.text() and "refresh" in client.path_action.text()
    failed.assert_called_once_with(
        "192.0.2.20", native.PORT, "192.0.2.10", expected_device="LAN A"
    )
    client.bind.setCurrentIndex(2)
    assert client.path_action.isHidden() and "Cannot verify" not in client.path.text()
    client.bind.restore("192.0.2.12", "LAN A")
    assert "unavailable" in client.path.text() and "Refresh" in client.path.text()
    assert "Unavailable" in client.estimate.text()


def test_long_names_wrap_only_in_review_labels(pages):
    client, server = pages
    name = "synthetic-" * 6 + "lab"
    client.computer = server.computer = name
    client.transport.setCurrentText("iPerf3")
    client.host.setText(name)
    server.bind.setCurrentIndex(1)
    assert client.plan().host == name
    for review in (client.estimate, server.review):
        assert name not in review.text()
        assert name in review.text().replace("\u200b", "")


def test_worker_route_replaces_preview_and_ignores_late_inspection(pages, monkeypatch):
    c, _ = pages
    app = QApplication.instance()
    c.host.setText("192.0.2.20")
    c.bind.setCurrentIndex(1)
    old = dict(
        interface="LAN A",
        source="192.0.2.10",
        destination="192.0.2.20",
        family="IPv4",
        kind="Ethernet",
        warnings=[],
    )
    new = dict(old, interface="LAN B", source="192.0.2.12", destination="192.0.2.21")
    release = threading.Event()
    monkeypatch.setattr(client_ui, "native_path", lambda *a, **k: release.wait(2) and old)
    c.inspect()
    try:
        c.event_data("path", new)
    finally:
        release.set()
    wait_for(app, lambda: c.check is None)
    assert c.route_preview == new and "LAN B" in c.path.text()
    c.choose_stock()
    c.host.setText("fixture.example")
    c.route_preview = old
    c.preview()
    assert "LAN A" in c.estimate.text()
    c.path_action.show()
    c.event_data("path", new)
    c.unlock()
    assert c.path_action.isHidden()
    for text in (c.estimate.text(), c.path.text()):
        assert "LAN B" in text and "192.0.2.21" in text and "LAN A" not in text


def test_completed_path_and_measurement_tasks_are_disposed(pages, monkeypatch):
    c, _ = pages
    app = QApplication.instance()
    c.bind.setCurrentIndex(1)
    c.host.setText("192.0.2.20")
    path = dict(
        interface="LAN A",
        source="192.0.2.10",
        destination="192.0.2.20",
        family="IPv4",
        kind="Ethernet",
        warnings=[],
    )
    inspect = Mock(side_effect=[path, ValueError("unavailable")] * 2)
    monkeypatch.setattr(client_ui, "native_path", inspect)
    for _ in range(4):
        c.inspect()
        wait_for(app, lambda: c.check is None)
    assert inspect.call_count == 4
    finished, failed = Mock(), Mock()
    monkeypatch.setattr(c, "finish", finished)
    for work in (lambda emit: 1, Mock(side_effect=ValueError("failed"))):
        c._measure(work, failed)
        wait_for(app, lambda: c.job is None)
    finished.assert_called_once_with(1)
    failed.assert_called_once_with("failed")
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not c.findChildren(Task)


def test_host_review_distinguishes_listener_lifetime_and_load_limits(pages):
    _, server = pages
    server.bind.setCurrentIndex(2)
    text = server.review.text()
    assert "This computer (server) · Test desk" in text and "192.0.2.12" in text
    assert "LAN B" in text and "unknown until connection" in text and native.NAME in text
    assert "receive the upload, then send the download" in text
    assert "20 s total" in text and "120 s" in text and "mDNS on" in text
    server.transport.setCurrentText("Limited test")
    server.native_duration.setValue(4)
    server.native_rate.setValue(7.5)
    server.advertise.setChecked(False)
    server.lifetime.setValue(75)
    text = server.review.text()
    assert "client chooses" in text and "7.5 Mbps" in text and "4 s per direction" in text
    assert "75 s" in text and "mDNS off" in text
    server.owner.engine = SimpleNamespace(supports=lambda _: True)
    server.transport.setCurrentText("iPerf3")
    server.bind.setCurrentIndex(server.bind.findData("192.0.2.10"))
    server.advanced.setChecked(True)
    server.rate.setValue(42)
    server.duration.setValue(8)
    server.mode.setCurrentText("Persistent")
    text = server.review.text()
    assert "iPerf3" in text and "LAN A" in text and "192.0.2.10" in text
    assert "Abort above 42 Mbps" in text and "no traffic shaping" in text
    assert "8 s maximum including warm-up" in text and "until stopped" in text
    server.advanced.setChecked(False)
    assert "No rate threshold" in server.review.text() and "42 Mbps" not in server.review.text()
