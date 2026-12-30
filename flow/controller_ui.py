"""Explicit, session-only control and local client authorisation."""

import json
import socket
from ipaddress import ip_address
from time import monotonic

from PySide6.QtCore import QIODevice, QSaveFile, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .safety import OFFLINE_NOTICE
from .widgets import Task, button, combo, field, label, panel, row, spin


class ControllerPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.controller = self.endpoint = self.job = self.work = self.previous = None
        self.keys = []
        self.peers = []
        self.used = self.testing = False
        self.disconnecting = False
        self.expiry = 0
        self.approved = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(
            label(
                "Managed sessions use iPerf3. Choose iPerf3 in Client to set the plan. "
                "For an IP test, use Client and Server directly.",
                "muted",
                True,
            )
        )
        self.mode = combo(["Controller", "Join client"])
        self.mode.setAccessibleName("Session role")
        self.status = label("Offline", "subtitle", True)
        layout.addLayout(row(self.mode, None, self.status))

        self.host_box, host = panel()
        self.bind = QLineEdit("127.0.0.1")
        self.port = spin(1, 65535, 5210)
        self.listen = button("Create session", self._listen, "primary")
        self.listen.setEnabled(not OFFLINE_NOTICE)
        host.addLayout(
            row(field("Control address", self.bind), field("TCP port", self.port), self.listen)
        )
        self.invite = QLineEdit()
        self.invite.setReadOnly(True)
        self.invite.setPlaceholderText("One invitation per device")
        self.invite.setAccessibleName("Private invitation")
        self.create = button("New invitation", self._invite)
        self.copy = button("Copy", lambda: QApplication.clipboard().setText(self.invite.text()))
        host.addLayout(row(self.invite, self.create, self.copy))
        self.countdown = label(
            "Share invitations privately. Compare codes before approval.", "muted", True
        )
        host.addWidget(self.countdown)
        layout.addWidget(self.host_box)

        self.peers_box, box = panel()
        box.addWidget(label("Participants", "subtitle"))
        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName("Participants. Tick each client to include.")
        self.table.setHorizontalHeaderLabels(
            ["Device", "Role", "State", "AP label", "Progress"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.currentCellChanged.connect(lambda *_: self._details())
        self.table.setStyleSheet(
            "QTableWidget{min-height:118px;} QHeaderView::section{padding:3px;border-radius:0;}"
        )
        box.addWidget(self.table)
        self.detail = label("Invite a wired server and clients.", "muted", True)
        self.allow = button("Approve match", lambda: self._authorise(True))
        self.revoke = button("Revoke", lambda: self._authorise(False))
        box.addWidget(self.detail)
        self.recover = button("Recover last group", self._recover)
        box.addLayout(row(self.allow, self.revoke, None, self.recover))
        self.baseline = spin(0.0, 1000000, 0, " Mbps")
        self.baseline.setSpecialValueText("Unknown")
        self.start = button("Start group", self._start, "primary")
        self.start.setEnabled(False)
        self.stop = button("Stop group", lambda: self._action(self.controller.cancel))
        box.addLayout(row(field("Wired baseline", self.baseline), None, self.stop, self.start))
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setAccessibleName("Group results")
        self.report.hide()
        box.addWidget(self.report)
        self.save_group = button("Save group JSON…", lambda: self._action(self._save))
        box.addWidget(self.save_group)
        layout.addWidget(self.peers_box)

        self.join_box, join = panel()
        self.address = QLineEdit("127.0.0.1")
        self.remote_port = spin(1, 65535, 5210)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.name = QLineEdit(socket.gethostname())
        self.group = QLineEdit()
        self.slots = spin(1, 4, 4)
        self.identity = label("Disconnected", "subtitle", True)
        join.addLayout(
            row(field("Controller IP", self.address), field("TCP port", self.remote_port))
        )
        join.addLayout(field("Private invitation", self.token))
        join.addLayout(
            row(
                field("Client name", self.name),
                field("Manual AP label", self.group),
                field("Port count", self.slots),
            )
        )
        join.addWidget(
            label(
                "Joining allows only the Client destination, listed ports and finite test limits for this session. To include this computer, join its own session once. AP labels do not verify association.",
                "muted",
                True,
            )
        )
        join.addWidget(self.identity)
        self.connect_button = button("Authorise and join", self._connect, "primary")
        self.connect_button.setEnabled(not OFFLINE_NOTICE)
        self.cancel = button("Stop test", lambda: self._action(self.endpoint.cancel))
        self.disconnect = button("Disconnect", self._disconnect)
        join.addLayout(row(self.connect_button, None, self.cancel, self.disconnect))
        layout.addWidget(self.join_box)
        self.plan_info = label("", "muted", True)
        layout.addWidget(self.plan_info)
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self._update)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update)
        self.timer.start(350)
        self._update()

    def _action(self, fn):
        try:
            fn()
        except Exception as exc:
            self.owner.notice(str(exc)[:320])
        self._update()

    def _background(self, fn, then=lambda: None):
        """A silent device can take several seconds to give up on, so never wait for one here."""

        def done(error=""):
            self.work.deleteLater()
            self.work = None
            then()
            if error:
                self.owner.notice(error[:320])
            self._update()

        self.work = Task(self).start(
            lambda _: fn(), lambda _: done(), lambda error: done(error or "Unknown error.")
        )
        self._update()

    def _listen(self):
        if OFFLINE_NOTICE:
            self.owner.notice(OFFLINE_NOTICE)
            return

        def closed():
            self.controller = None
            self.invite.clear()

        def create():
            from .control import Controller

            self.controller = Controller(
                self.bind.text().strip(), self.port.value(), self.owner.store
            )
            self.port.setValue(self.controller.port)
            self.previous = None
            self.used = False
            self.report.hide()

        if self.controller:
            self._background(self.controller.close, closed)
        else:
            self._action(create)

    def _invite(self):
        def generate():
            self.invite.setText(self.controller.invite())
            self.expiry = monotonic() + 120
            self.used = False

        self._action(generate)

    def _save(self):
        report = self.controller.report  # The session can close while the dialog is open.
        path, _ = QFileDialog.getSaveFileName(
            self, "Save unredacted group evidence", "group.json", "JSON (*.json)"
        )
        if path:
            target = QSaveFile(path)
            data = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2).encode()
            if (
                not target.open(QIODevice.WriteOnly)
                or target.write(data) != len(data)
                or not target.commit()
            ):
                raise ValueError("Could not save group report.")

    def _recover(self):
        i, c = self.table.currentRow(), self.controller
        if i >= 0:
            rid = self.keys[i]
            self._background(lambda: c.recover(rid))

    def _authorise(self, approve):
        i = self.table.currentRow()
        if i < 0:
            return
        c, rid, p = self.controller, self.keys[i], self.peers[i]
        if not approve:
            self._background(lambda: c.revoke(rid))
            return
        code = p.get("code") or ""
        # The other device chose its name. Qt never reads a later line as formatting.
        question = (
            "Approve this device only if its screen shows the same code.\n\n"
            f"{p.get('name')}   ·   {p.get('address')}\nApproval code   {code}"
        )
        if (
            QMessageBox.question(
                self,
                "Approve device",
                question,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self._background(lambda: c.approve(rid, code))

    def _selected(self):
        return [
            key
            for i, key in enumerate(self.keys)
            if self.table.item(i, 0).checkState() == Qt.Checked
        ]

    def _plan(self):
        if OFFLINE_NOTICE:
            raise ValueError(OFFLINE_NOTICE)
        if self.owner.client.is_native:
            raise ValueError("Choose iPerf3 in Client to prepare a managed session.")
        p = self.owner.client.plan()
        p.validate()
        if (
            ip_address(p.host).is_unspecified
            or not p.rate
            or p.direction == "sequential"
            or p.repetitions != 1
        ):
            raise ValueError(
                "In Client, choose a fixed IP, finite rate and one upload, download or bidirectional run."
            )
        return p

    def _start(self):
        def launch():
            ids = self._selected()
            p = self._plan()
            client = self.owner.client
            if (
                QMessageBox.question(
                    self,
                    "Confirm group",
                    f"Run only the {len(ids)} ticked clients at {p.load * len(ids):g} Mbps total?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                == QMessageBox.Yes
            ):
                self.controller.start(
                    p, ids, self.baseline.value(), client.code.text(), client.notes.text()
                )

        self._action(launch)

    def _connect(self):
        def connect():
            from .control import Endpoint

            plan = self._plan()
            if not self.owner.stock_engine():
                raise ValueError("Select iPerf3 in Settings first.")
            if self.owner.closing:
                return
            ep = Endpoint(
                self.owner.engine,
                self.owner.store,
                self.name.text(),
                self.group.text(),
                plan,
                slots=self.slots.value(),
                other_test=lambda: self.owner.client.testing or self.owner.video.testing,
                expected_device=self.owner.client.bind.selected_device(),
            )
            args = (
                self.address.text().strip(),
                self.remote_port.value(),
                self.token.text().strip(),
            )
            self.token.clear()
            self.endpoint = ep
            self.approved = self._describe(plan, True)

            def done(error):
                self.job.deleteLater()
                self.job = None
                if error and self.endpoint is ep and not self.disconnecting:
                    self._disconnect()
                    self.owner.notice(error[:320])
                self._update()

            self.job = Task(self).start(
                lambda _: ep.connect(*args),
                lambda _: done(""),
                lambda error: done(error or "Connection failed."),
            )

        self._action(connect)

    def _disconnect(self):
        if self.endpoint:
            self.disconnecting = True
            self.endpoint.close(wait=False)
        self._update()

    def _participants(self, peers):
        # A device can come back with another role, and only clients have a tick box.
        same = [(p["id"], p["role"]) for p in peers] == [
            (p["id"], p["role"]) for p in self.peers
        ]
        self.peers = peers
        keys = [p["id"] for p in peers]
        if not same:
            # Approve and Revoke act on the selected row, so it must stay with the same device.
            ticked, i = self._selected(), self.table.currentRow()
            chosen = self.keys[i] if i >= 0 else keys[0] if not self.keys else None
            self.keys = keys
            self.table.clearContents()
            self.table.setRowCount(len(keys))
            for i, p in enumerate(peers):
                for j in range(5):
                    item = QTableWidgetItem()
                    if not j and p["role"] == "client":
                        item.setCheckState(Qt.Checked if p["id"] in ticked else Qt.Unchecked)
                    self.table.setItem(i, j, item)
            self.table.setCurrentCell(keys.index(chosen) if chosen in keys else -1, 0)
        for i, p in enumerate(peers):
            for j, key in enumerate(("name", "role", "state", "label", "progress")):
                self.table.item(i, j).setText(str(p.get(key) or "")[:80])
        self._details()

    def _details(self):
        i = self.table.currentRow()
        p = self.peers[i] if 0 <= i < len(self.peers) else None
        idle = bool(p) and not self.work
        self.allow.setEnabled(idle and p["state"] == "Pending" and bool(p.get("code")))
        self.recover.setEnabled(
            idle
            and p["role"] == "client"
            and (p["state"] == "Ready" or p["id"] in self.controller.unsaved)
        )
        self.revoke.setEnabled(idle)
        if p:
            self.detail.setText(
                "   ·   ".join(
                    str(p.get(k) or "?")[:100]
                    for k in ("name", "address", "os", "engine", "interface")
                )
                + f"   ·   Clock uncertainty {p.get('uncertainty_ms') if p.get('uncertainty_ms') is not None else 'unknown'} ms\nApproval code   {p.get('code') or 'unavailable'}"
            )
        else:
            self.detail.setText("Invite a wired server and clients. Verify each approval code.")

    def _describe(self, p, joining):
        count = self.slots.value() if joining else len(self._selected())
        text = (
            f"Client settings   {p.protocol} {p.direction} to {p.host}   ·   Ports {p.port} to {p.port + max(count - 1, 0)}"
            f"   ·   {p.rate:g} Mbps per client per direction   ·   {p.streams} streams   ·   {p.duration} s plus {p.warmup} s warm-up"
        )
        if joining:
            # Each device keeps its own source and probe, so a controller never sends these.
            text += f"   ·   Bind {p.bind or 'automatic'}   ·   Probe {p.probe or 'off'}"
        else:
            total = count * p.load
            text += f"\nTick clients to include. {count} selected, {total:g} Mbps total."
            if not self.baseline.value() or total >= self.baseline.value():
                text += " Wired headroom unverified."
        return (
            text
            + " Use a finite rate and one non-sequential repetition. Stock ports accept unpaired clients."
        )

    def showEvent(self, event):
        super().showEvent(event)
        self._update()

    def _update(self):
        if not self.isVisible() and not self.controller and not self.endpoint:
            return
        joining = bool(self.mode.currentIndex())
        self.join_box.setVisible(joining)
        self.host_box.setVisible(not joining)
        self.peers_box.setVisible(not joining)
        c = self.controller
        self.status.setText(str(c.status) if c else "No local session")
        self.listen.setText("Close session" if c else "Create session")
        self.listen.setEnabled(not OFFLINE_NOTICE and not self.work)
        self.bind.setEnabled(not c)
        self.port.setEnabled(not c)
        inviting = bool(c) and not c.closed.is_set()
        self.create.setEnabled(inviting)
        left = max(0, int(self.expiry - monotonic()))
        if not left:
            self.invite.clear()
        elif c and self.invite.text() and not c.unused(self.invite.text()):
            self.invite.clear()
            self.used = True
        self.copy.setEnabled(bool(self.invite.text()))
        self.countdown.setText(
            f"Single use   ·   {left} s left. Share privately and verify matching codes."
            if self.invite.text()
            else "That invitation has been used. Create another for the next device."
            if self.used and inviting
            else "Share privately and verify matching codes."
        )
        self._participants(c.peers() if c else [])
        eligible = not OFFLINE_NOTICE and not self.owner.client.is_native
        self.start.setEnabled(bool(eligible and c and self._selected()) and not self.work)
        self.stop.setEnabled(bool(c))
        self.save_group.setVisible(bool(c and c.report))
        if c and c.report and self.previous != c.report:
            self.previous = c.report
            self.owner.saved()
            lines = ["Group results"]
            for direction, values in self.previous.get("directions", {}).items():
                rate = values.get("mbps")
                value = f"{rate:.3f} Mbps" if rate is not None else "Unavailable"
                status = "Partial" if values.get("partial") else "Complete"
                lines.append(
                    f"{direction.title()}   {value}   ·   {status}   ·   {values.get('overlap_s', 0):.3f} s overlap"
                )
                if values.get("reason"):
                    lines.append(values["reason"])
                for group, number in values.get("ap_mbps", {}).items():
                    lines.append(f"    {group}   {number:.3f} Mbps")
            lines.extend(self.previous.get("warnings", []))
            lines.append(
                json.dumps(self.previous, indent=2, ensure_ascii=False, default=str)[:20000]
            )
            self.report.setPlainText("\n".join(lines))
            self.report.show()
        ep = self.endpoint
        busy = bool(ep and ep.busy)
        if self.disconnecting and not busy and not self.job:
            self.disconnecting = False
            ep = self.endpoint = None
        if self.testing and not busy:
            self.owner.saved()
        self.testing = busy
        self.connect_button.setEnabled(eligible and not ep and not self.job)
        self.cancel.setEnabled(bool(ep) and not self.disconnecting)
        self.disconnect.setEnabled(bool(ep) and not self.disconnecting)
        for w in (
            self.address,
            self.remote_port,
            self.token,
            self.name,
            self.group,
            self.slots,
        ):
            w.setEnabled(not ep and not OFFLINE_NOTICE)
        self.identity.setText(
            "Cancelling join…"
            if self.disconnecting and self.job
            else "Stopping test and saving the result…"
            if self.disconnecting
            else self._link(ep)
            if ep
            else "Disconnected"
        )
        self.plan_info.setText(
            self.approved
            if ep and joining
            else "Select iPerf3 in Client to prepare the group plan."
            if self.owner.client.is_native
            else self._describe(self.owner.client.plan(), joining)
        )

    @staticmethod
    def _link(ep):
        if not ep.closed.is_set():
            return f"{ep.status}   ·   Approval code   {ep.code or 'pending'}"
        if not ep.busy:
            return f"{ep.status}   ·   No controller. Disconnect to join again."
        # The controller closes the wired host's ports once it has no client left to wait for.
        end = (
            "The wired host may end this test early."
            if ep.status == "Running"
            else "This test is stopping."
        )
        return (
            f"{ep.status}   ·   Controller lost. {end} What it measures is saved here. "
            "Disconnect after that to join again."
        )

    def shutdown(self):
        self.timer.stop()
        if self.endpoint:
            self.endpoint.close(wait=False)
        if self.controller:
            self.controller.close()
