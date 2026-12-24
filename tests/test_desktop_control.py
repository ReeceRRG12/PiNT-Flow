"""Two desktop clients and one headless server on real, bounded loopback sockets."""

import json
import os
import socket
import time
from contextlib import ExitStack

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from flow.desktop import Window
from flow.endpoint import Endpoint
from flow.model import Plan
from flow.pilot import LOOP, free_ports
from flow.safety import OFFLINE_NOTICE
from flow.storage import Store


def test_desktop_controller_join_clients(tmp_path, monkeypatch):
    if OFFLINE_NOTICE:
        pytest.skip(OFFLINE_NOTICE)
    path = os.environ.get("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE for the managed desktop loopback test")
    app = QApplication.instance() or QApplication([])
    first = free_ports(3)
    control_port = first + 2
    plan = Plan(host=LOOP, port=first, duration=2, rate=2, interval=0.5, direction="download")

    def until(condition, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return
            time.sleep(0.02)
        pytest.fail("Timed out waiting for the desktop session")

    with ExitStack() as cleanup:

        def desktop(name):
            monkeypatch.setenv("FLOW_HOME", str(tmp_path / name))
            window = Window(path)
            cleanup.callback(window.close)
            window.show()
            window.client.transport.setCurrentText("iPerf3")
            window.stock_engine()
            window.client.apply(plan)
            assert window.client.plan() == plan
            next(b for b in window.group.buttons() if b.text() == "Controller").click()
            return window.controller

        page = desktop("controller")
        clients = [desktop("client-a"), desktop("client-b")]
        host = Endpoint(
            page.owner.engine, Store(tmp_path / "server"), "Wired", "", plan, 2, server=True
        )
        cleanup.callback(host.close)
        page.bind.setText(LOOP)
        page.port.setValue(control_port)
        page.listen.click()
        assert page.controller is not None
        assert not page.start.isEnabled()

        # Supply modal responses only. Use the real UI actions and TLS control traffic.
        questions = []

        def confirm(owner, title, *args):
            questions.append(title)
            return QMessageBox.No if len(questions) == 1 else QMessageBox.Yes

        monkeypatch.setattr(QMessageBox, "question", confirm)

        def approve(endpoint):
            until(lambda: endpoint.store.endpoint in page.keys)
            i = page.keys.index(endpoint.store.endpoint)
            page.table.selectRow(i)
            until(lambda: page.allow.isEnabled() and endpoint.code in page.detail.text())
            assert page.table.item(i, 2).text() == "Pending"
            if not questions:
                page.allow.click()
                assert not endpoint.approved and not host.listeners
            page.allow.click()
            until(lambda: page.table.item(i, 2).text() == "Ready")
            assert endpoint.approved

        page.create.click()
        host.connect(LOOP, control_port, page.invite.text())
        approve(host)
        for i, client in enumerate(clients):
            page.create.click()
            client.mode.setCurrentText("Join client")
            client.name.setText(f"Client {i}")
            client.group.setText(f"AP-{i}")
            client.address.setText(LOOP)
            client.remote_port.setValue(control_port)
            client.slots.setValue(2)
            client.token.setText(page.invite.text())
            client.connect_button.click()
            until(lambda: client.job is None)
            assert client.endpoint and not client.token.text()
            assert client.endpoint.code in client.identity.text()
            approve(client.endpoint)

        ids = [c.owner.store.endpoint for c in clients]
        for key in ids:
            page.table.item(page.keys.index(key), 0).setCheckState(Qt.Checked)
        until(page.start.isEnabled)
        page.start.click()
        assert questions == ["Approve device"] * 4 + ["Confirm group"]
        until(page.report.isVisible, timeout=25)
        assert page.status.text() == "Completed", page.report.toPlainText()[:500]
        output = tmp_path / "group.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
        page.save_group.click()
        report = json.loads(output.read_text())
        assert report["schema"] == "network.group/1" and not report["missing"]
        assert set(report["clients"]) == set(ids)
        for client in clients:
            evidence = report["clients"][client.owner.store.endpoint]
            assert (
                evidence["state"] == "Completed"
                and evidence["summaries"][0]["role"] == "receiver"
            )
            assert evidence["summaries"][0]["bytes"] > 0
            assert client.owner.store.read(evidence["run_id"])["group_id"] == report["group_id"]
            client.disconnect.click()
            assert client.endpoint is None
        assert not host.listeners
        page.listen.click()
        until(host.closed.is_set)
        until(lambda: page.controller is None)
    for port in (first, first + 1, control_port):
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind((LOOP, port))
            check.listen()
