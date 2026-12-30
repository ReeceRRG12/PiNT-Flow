"""Explicit one-session PiNT Flow or standard iPerf3 listeners."""

import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_address
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from . import native
from .engine import command
from .network import interfaces
from .process import held
from .safety import OFFLINE_NOTICE
from .server import Server
from .start_ui import HELD_NOTICE
from .widgets import InterfaceCombo, button, combo, label, panel, spin, wrap_names


def _label(text="", kind="muted"):
    return label(text, kind, wrap=True)


def _fields(*fields):
    grid = QGridLayout()
    grid.setHorizontalSpacing(12)
    for col, (caption, field, stretch) in enumerate(fields):
        field.setAccessibleName(caption)
        grid.addWidget(_label(caption), 0, col)
        grid.addWidget(field, 1, col)
        grid.setColumnStretch(col, stretch)
    return grid


class ServerPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.computer = socket.gethostname()
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.task = self.scan = self.server = self.ending = None
        self.cancel = Event()
        self.retry_stop = self.closing = False
        self.addresses = []
        self.adapters = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        summary_panel, summary = panel()
        root.addWidget(summary_panel)
        row = QHBoxLayout()
        self.state = _label("Stopped", "metric")
        self.elapsed = _label("Elapsed  00:00")
        self.stop = button("Stop server", self._stop)
        self.stop.setEnabled(False)
        row.addWidget(self.state, 1)
        row.addWidget(self.elapsed, 1)
        row.addWidget(self.stop)
        summary.addLayout(row)
        self.client = _label("No client connected")
        self.detail = _label()
        self.detail.hide()
        summary.addWidget(self.client)
        summary.addWidget(self.detail)

        self.setup, setup = panel()
        root.addWidget(self.setup)
        self.transport = combo(["LAN speed test", "Limited test", "iPerf3"])
        self.transport.setAccessibleName("Server test")
        self._was_native = False
        self.bind = InterfaceCombo()
        self.bind.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.port = spin(1, 65535, native.PORT)
        self.mode = QComboBox()
        self.lifetime = spin(1, native.MAX_LIFETIME, native.DEFAULT_LIFETIME, " s")
        setup.addLayout(
            _fields(
                ("Server test", self.transport, 3),
                ("Listen for", self.mode, 2),
                ("Lifetime", self.lifetime, 1),
            )
        )
        setup.addLayout(_fields(("Bind address", self.bind, 4), ("Port", self.port, 1)))
        QWidget.setTabOrder(self.transport, self.mode)
        QWidget.setTabOrder(self.mode, self.lifetime)
        QWidget.setTabOrder(self.lifetime, self.bind)
        QWidget.setTabOrder(self.bind, self.port)
        self.exposure = _label()
        setup.addWidget(self.exposure)
        row = QHBoxLayout()
        self.advanced = QCheckBox("Server limits")
        self.advertise = QCheckBox("Advertise via mDNS")
        self.advertise.setChecked(True)
        self.advertise.setToolTip(
            "Show this server on the selected LAN while it waits for a client. "
            "You can always enter the IP address manually."
        )
        self.refresh = button("Refresh addresses", self._refresh)
        row.addWidget(self.advanced)
        row.addWidget(self.advertise)
        row.addStretch()
        row.addWidget(self.refresh)
        setup.addLayout(row)
        self.limits = QWidget()
        self.duration = spin(0, 86400, 0, " s")
        self.rate = spin(0, 1000000, 0, " Mbps")
        self.duration.setSpecialValueText("Off")
        self.rate.setSpecialValueText("Off")
        fields = _fields(
            ("Maximum test including warm-up", self.duration, 1),
            ("Abort threshold in Mbps", self.rate, 1),
        )
        fields.setContentsMargins(0, 0, 0, 0)
        self.limits.setLayout(fields)
        self.limits.hide()
        setup.addWidget(self.limits)
        self.capability = _label()
        self.capability.hide()
        setup.addWidget(self.capability)
        self.advanced.toggled.connect(self.limits.setVisible)
        self.advanced.toggled.connect(self.capability.setVisible)
        self.native_limits = QWidget()
        self.native_duration = spin(1, 10, 2, " s")
        self.native_rate = spin(0.1, 100.0, 1.0, " Mbps")
        self.native_rate.setDecimals(6)
        self.native_rate.setSingleStep(0.1)
        limits = _fields(
            ("Maximum per direction", self.native_duration, 1),
            ("Maximum rate", self.native_rate, 1),
        )
        limits.setContentsMargins(0, 0, 0, 0)
        self.native_limits.setLayout(limits)
        setup.addWidget(self.native_limits)
        setup.addWidget(_label("Host review", "eyebrow"))
        self.review = _label("", "")
        self.review.setAccessibleName("Host review")
        setup.addWidget(self.review)
        self.start = button("Start server", self._start, "primary")
        self.start.setEnabled(not OFFLINE_NOTICE)
        if OFFLINE_NOTICE:
            self.start.setToolTip(OFFLINE_NOTICE)
        setup.addWidget(self.start, 0, Qt.AlignRight)

        self.example_panel, example = panel()
        root.addWidget(self.example_panel)
        example.addWidget(_label("Connect with stock iPerf3", "subtitle"))
        self.targets = _label()
        self.targets.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
        )
        example.addWidget(self.targets)
        row = QHBoxLayout()
        self.example = QLineEdit()
        self.example.setReadOnly(True)
        self.example.setAccessibleName("Stock client command")
        self.copy = button("Copy command", self._copy)
        row.addWidget(self.example, 1)
        row.addWidget(self.copy)
        example.addLayout(row)
        self.firewall = _label()
        example.addWidget(self.firewall)
        root.addStretch()
        self.bind.currentIndexChanged.connect(self._preview)
        self.mode.currentIndexChanged.connect(self._preview)
        self.port.valueChanged.connect(self._preview)
        self.lifetime.valueChanged.connect(self._preview)
        for box in (self.duration, self.rate, self.native_duration, self.native_rate):
            box.valueChanged.connect(self._preview)
        self.advanced.toggled.connect(self._preview)
        self.advertise.toggled.connect(self._preview)
        self.transport.currentIndexChanged.connect(self._switch)
        self._switch()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self._refresh()

    @property
    def is_native(self):
        return self.transport.currentIndex() in (0, 1)

    @property
    def speed_test(self):
        return self.transport.currentIndex() == 0

    def _switch(self):
        use_native = self.is_native
        self.native_limits.setVisible(use_native and not self.speed_test)
        self.lifetime.setMinimum(native.MIN_SPEED_LIFETIME if self.speed_test else 1)
        if use_native and self._was_native:
            self._preview()
            return
        self._was_native = use_native
        self.bind.setCurrentIndex(-1)
        self.example_panel.setVisible(not use_native)
        self.advanced.setChecked(False)
        self.advanced.setVisible(not use_native)
        self.advertise.setVisible(use_native)
        self.mode.blockSignals(True)
        self.mode.clear()
        if use_native:
            self.mode.addItem("One session", "session")
        else:
            self.mode.addItem("One test", "once")
            self.mode.addItem("Timed", "timed")
            self.mode.addItem("Persistent", "persistent")
            self.mode.setCurrentIndex(1)
        self.mode.blockSignals(False)
        self.mode.setEnabled(not use_native)
        self.port.setValue(native.PORT if use_native else 5201)
        self.lifetime.setMaximum(native.MAX_LIFETIME if use_native else 86400)
        self.lifetime.setValue(native.DEFAULT_LIFETIME if use_native else 300)
        self.lifetime.setToolTip(
            f"Up to {native.MAX_LIFETIME} seconds (1 hour). The first connection uses the test slot."
            if use_native
            else ""
        )
        self._populate(self.adapters)
        self._capabilities()

    def showEvent(self, event):
        super().showEvent(event)
        self._capabilities()

    def _capabilities(self):
        engine = self.owner.engine
        missing = []
        for field, flag in [
            (self.duration, "--server-max-duration"),
            (self.rate, "--server-bitrate-limit"),
        ]:
            enabled = bool(engine and engine.supports(flag))
            field.setEnabled(enabled)
            if not enabled:
                missing.append(flag)
        if not engine:
            self.capability.setText(OFFLINE_NOTICE or "Check iPerf3 in Settings to use limits.")
        elif missing:
            self.capability.setText(
                "This engine does not support " + " or ".join(missing) + "."
            )
        else:
            self.capability.setText(
                "The rate threshold ends excessive tests. It does not shape traffic."
            )

    def _refresh(self):
        self.refresh.setEnabled(False)
        self.scan = self.pool.submit(interfaces)
        self.timer.start(200)

    def _populate(self, adapters):
        self.adapters = adapters
        selected = self.bind.selection()
        self.bind.blockSignals(True)
        self.bind.clear()
        entries = {"127.0.0.1": ("Loopback", None), "::1": ("Loopback", None)}
        for adapter in adapters:
            if adapter["up"]:
                name, kind = adapter["name"], adapter.get("kind")
                if kind and kind not in ("Unknown", name):
                    name = f"{name} ({kind})"
                for address in adapter["addresses"]:
                    entries.setdefault(address, (name, adapter["name"]))
        self.addresses = list(entries)
        if self.is_native:
            self.bind.addItem("Select a LAN interface")
        for address, (name, device) in entries.items():
            if self.is_native and (
                ":" in address or address == "0.0.0.0" or ip_address(address).is_loopback
            ):
                continue
            self.bind.add_interface(f"{address}   ·   {name}", address, device)
        if not self.is_native:
            self.bind.addItem("All IPv4 interfaces", "0.0.0.0")
            self.bind.addItem("All IPv6 interfaces", "::")
        self.bind.restore(*selected)
        self.bind.blockSignals(False)
        self._preview()

    def _host_review(self, client=None):
        if self.speed_test:
            test = (
                f"{native.NAME} · receive the upload, then send the download\n"
                "Full speed · no rate limit · 10 s each way · 20 s total planned"
            )
        elif self.is_native:
            rate = f"{self.native_rate.value():.6f}".rstrip("0").rstrip(".")
            test = (
                f"{native.NAME} · client chooses upload, download or both in turn\n"
                f"Receive uploads and send downloads · up to {rate} Mbps"
                f" · maximum {self.native_duration.value()} s per direction"
            )
        else:
            duration = self.duration.value() if self.advanced.isChecked() else 0
            rate = self.rate.value() if self.advanced.isChecked() else 0
            timing = (
                f"{duration} s maximum including warm-up"
                if duration
                else "No per-test time limit"
            )
            threshold = f"Abort above {rate} Mbps" if rate else "No rate threshold"
            test = (
                "iPerf3 · client chooses protocol, load and direction\n"
                "Receive uploads, send downloads or both together\n"
                f"{timing} · {threshold} · no traffic shaping"
            )
        expiry = (
            "until stopped"
            if self.mode.currentData() == "persistent"
            else f"up to {self.lifetime.value()} s"
        )
        listener = f"{self.mode.currentText()} · listen on port {self.port.value()} · {expiry}"
        if self.is_native:
            listener += " · mDNS on" if self.advertise.isChecked() else " · mDNS off"
        return wrap_names(
            f"This computer (server) · {self.computer} · {self.bind.currentText()}\n"
            f"Other end (client) · {client or 'unknown until connection'}\n{test}\n{listener}"
        )

    def _preview(self):
        persistent = self.mode.currentData() == "persistent"
        self.lifetime.setEnabled(not persistent)
        self.bind.setToolTip(self.bind.currentText())
        self.review.setText(self._host_review())
        reserved = self.is_native and self.port.value() == 5201
        self.start.setEnabled(not OFFLINE_NOTICE and not reserved)
        if reserved:
            self.exposure.setText(
                f"Port 5201 is reserved for iPerf3. Use TCP {native.PORT} for PiNT Flow."
            )
            return
        notice = (
            " Upload and download can slow other traffic for 10 seconds each way."
            if self.speed_test
            else ""
        )
        if self.bind.currentData() is None:
            self.start.setEnabled(False)
            self.exposure.setText("Choose the LAN interface for this server." + notice)
            return
        if self.bind.missing:
            self.start.setEnabled(False)
            self.exposure.setText(
                "Selected interface unavailable. Refresh or select a new one."
            )
            self._examples([])
            return
        address = ip_address(self.bind.currentData())
        if address.is_unspecified:
            exposure = f"All IPv{address.version} interfaces, including new ones."
            targets = [a for a in self.addresses if ip_address(a).version == address.version]
            targets.sort(key=lambda a: ip_address(a).is_loopback)
        else:
            exposure = (
                "Loopback only. Traffic stays on this computer."
                if address.is_loopback
                else f"Bound to {address}."
            )
            targets = [str(address)]
        expiry = (
            "Runs until stopped."
            if persistent
            else f"Closes after {self.lifetime.value()} s, even during a test."
        )
        if self.is_native:
            self.exposure.setText(
                f"Select {self.transport.currentText()} on the client. Server address {address} "
                f"(TCP {self.port.value()}). Any reachable client can take the one test slot. "
                f"{expiry}{notice}"
            )
            return
        self.exposure.setText(f"{exposure} Any reachable iPerf3 client can test. {expiry}")
        self._examples(targets)

    def _examples(self, targets):
        port = str(self.port.value())
        self.targets.setText(
            "Local addresses   " + ",  ".join(targets)
            if targets
            else "No active address available"
        )
        text = (
            command(["iperf3", "-c", targets[0], "-p", port, "-t", "3", "-J"])
            if targets
            else ""
        )
        if self.example.text() != text:
            self.example.setText(text)
            self.example.setCursorPosition(0)
        self.copy.setEnabled(bool(targets))
        extra = (
            " For link-local IPv6, use the client's interface scope."
            if any("%" in a for a in targets)
            else ""
        )
        if sys.platform == "win32":
            extra += (
                " On Windows, iPerf3 can only take one UDP stream at a time, "
                "so test one direction at a time."
            )
        self.firewall.setText(
            f"Allow TCP {port} for control and TCP tests. UDP tests also need UDP {port}.{extra}"
        )

    def _copy(self):
        QApplication.clipboard().setText(self.example.text())
        self.copy.setText("Copied")
        QTimer.singleShot(1200, self.copy, lambda: self.copy.setText("Copy command"))

    def _start(self):
        if OFFLINE_NOTICE:
            self.owner.notice(OFFLINE_NOTICE)
            return
        if self.closing or not self.start.isEnabled():
            return
        if self.owner.video.testing:
            self.owner.notice("Wait for the AV video path test to finish or stop it first.")
            return
        if held():
            self.owner.notice(HELD_NOTICE)
            return
        engine = None if self.is_native else self.owner.stock_engine()
        if not self.is_native and not engine:
            self.owner.notice("Select a trusted local iPerf3 executable in Settings first.")
            return
        # The engine check can process a pending address refresh or window close.
        if self.closing or self.bind.missing or self.owner.video.testing:
            return
        device = self.bind.selected_device()
        self._capabilities()
        options = {
            "bind": self.bind.currentData(),
            "port": self.port.value(),
            "seconds": self.lifetime.value(),
        }
        if self.is_native:
            options["advertise"] = self.advertise.isChecked()
        if self.speed_test:
            options["speed_test"] = True
        elif self.is_native:
            options.update(
                max_duration=self.native_duration.value(),
                max_rate_mbps=self.native_rate.value(),
            )
        else:
            options["mode"] = self.mode.currentData()
            if self.advanced.isChecked():
                options.update(
                    max_duration=self.duration.value(), max_rate_mbps=self.rate.value()
                )
        self.setup.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.setFocus()
        self.state.setText("Starting")
        self.elapsed.setText("Elapsed  00:00")
        self.detail.hide()
        self.cancel.clear()
        self.task = self.pool.submit(self._launch, engine, options, device)
        self.timer.start(200)

    def _launch(self, engine, options, device):
        self.server = (
            native.NativeServer(**options) if engine is None else Server(engine, **options)
        )
        if not self.cancel.is_set():
            self.server.start(expected_device=device)

    def _stop(self):
        if self.ending is not None:
            return
        self.retry_stop = False
        self.stop.setEnabled(False)
        self.state.setText("Stopping")
        self.cancel.set()
        if self.server:
            self.ending = self.pool.submit(self.server.stop)
        self.timer.start(200)

    def _unconfirmed(self, error):
        # Keep the listener, its disabled setup and the global Stop action until
        # an operator retries. Do not continually reissue a failed stop.
        self.timer.stop()
        self.retry_stop = True
        self.setup.setEnabled(False)
        self.stop.setText("Retry stop")
        self.stop.setEnabled(True)
        message = f"The server may still be running. {error} Choose Retry stop."
        self.detail.setText(message)
        self.detail.show()
        self.owner.notice(message)
        if self.isVisible():
            self.stop.setFocus()
            self.owner.pages.currentWidget().ensureWidgetVisible(self.stop)

    def _poll(self):
        if self.retry_stop:
            return
        if self.scan and self.scan.done() and not self.task:
            scan, self.scan = self.scan, None
            self.refresh.setEnabled(True)
            if scan.exception():
                self.owner.notice(f"Cannot refresh local addresses. {scan.exception()}")
            else:
                self._populate(scan.result())
        if not self.task:
            if not self.scan:
                self.timer.stop()
            return
        # A status snapshot can precede the stop worker's final exception.
        # Wait for its result before releasing the server or looking up status.
        if self.ending is not None:
            if not self.ending.done():
                return
            failure = self.ending.exception()
            self.ending = None
            if failure:
                self._unconfirmed(str(failure))
                return
        if not self.task.done():
            return
        status = self.server.status() if self.server else {}
        state = status.get("state", "Failed")
        active = status.get("running", False)
        if self.cancel.is_set() and state != "Failed":
            state = "Stopping" if active else "Stopped"
        self.state.setText(state)
        minutes, seconds = divmod(int(status.get("elapsed", 0)), 60)
        self.elapsed.setText(f"Elapsed  {minutes:02d}:{seconds:02d}")
        client = status.get("client") if active else None
        self.client.setText(f"Current client   {client}" if client else "No client connected")
        self.review.setText(self._host_review(client))
        error = status.get("error") or str(self.task.exception() or "")
        if active and state == "Failed":
            # The watcher can also fail to stop an expired or aborted listener.
            self._unconfirmed(error)
            return
        if active:
            if not self.is_native:
                self._examples(status["addresses"])
            details = "   ·   ".join(status["limits"]) or "Persistent, no test limits set"
            mdns = status.get("mdns", {})
            if mdns.get("state") == "advertising":
                details += f"\nmDNS   {mdns['instance']}   ·   {mdns['host'].rstrip('.')}"
            elif mdns.get("state") == "pending":
                details += "\nStarting mDNS advertisement…"
            elif mdns.get("state") == "unavailable":
                details += f"\nmDNS unavailable. Enter {status['bind']} on the client."
            self.detail.setText(f"{status['engine']}   ·   {details}")
            self.detail.show()
        else:
            self.task = self.server = self.ending = None
            self.stop.setEnabled(False)
            self.stop.setText("Stop server")
            self.setup.setEnabled(not self.closing)
            self.detail.hide()
            if error and state == "Failed":
                self.detail.setText(error)
                self.detail.show()
                self.owner.notice(error)
            if self.closing:
                self.shutdown()
                QTimer.singleShot(0, self.owner, self.owner.close)

    def shutdown(self):
        self.closing = True
        if self.task is not None:
            if self.retry_stop:
                self.stop.setFocus()
                self.owner.pages.currentWidget().ensureWidgetVisible(self.stop)
            elif not self.cancel.is_set():
                self._stop()
            return
        self.timer.stop()
        self.cancel.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
