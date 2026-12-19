"""Desktop controls for a deliberately started stock iPerf3 listener."""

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

from .engine import command
from .network import interfaces
from .server import Server
from .widgets import button, label, panel, spin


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
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.task = self.scan = self.server = None
        self.cancel = Event()
        self.addresses = []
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
        self.bind = QComboBox()
        self.bind.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.bind.addItem("127.0.0.1   ·   Loopback", "127.0.0.1")
        self.port = spin(1, 65535, 5201)
        self.mode = QComboBox()
        for title, mode in [
            ("One test", "once"),
            ("Timed", "timed"),
            ("Persistent", "persistent"),
        ]:
            self.mode.addItem(title, mode)
        self.mode.setCurrentIndex(1)  # Quick Test uses two consecutive client connections.
        self.lifetime = spin(1, 86400, 300, " s")
        setup.addLayout(
            _fields(
                ("Bind address", self.bind, 4),
                ("Port", self.port, 1),
                ("Listen for", self.mode, 2),
                ("Lifetime", self.lifetime, 1),
            )
        )
        row = QHBoxLayout()
        self.advanced = QCheckBox("Server limits")
        self.refresh = button("Refresh addresses", self._refresh)
        row.addWidget(self.advanced)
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
        self.exposure = _label()
        setup.addWidget(self.exposure)
        self.start = button("Start server", self._start, "primary")
        setup.addWidget(self.start, 0, Qt.AlignRight)

        example_panel, example = panel()
        root.addWidget(example_panel)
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
        self._preview()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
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
        self.capability.setText(
            "This engine does not support " + " or ".join(missing) + "."
            if missing
            else "The rate threshold ends excessive tests. It does not shape traffic."
        )

    def _refresh(self):
        self.refresh.setEnabled(False)
        self.scan = self.pool.submit(interfaces)
        self.timer.start(200)

    def _populate(self, adapters):
        selected = self.bind.currentData()
        self.bind.blockSignals(True)
        self.bind.clear()
        entries = {"127.0.0.1": "Loopback", "::1": "Loopback"}
        for adapter in adapters:
            if adapter["up"]:
                for address in adapter["addresses"]:
                    entries.setdefault(address, adapter["name"])
        self.addresses = list(entries)
        for address, name in entries.items():
            self.bind.addItem(f"{address}   ·   {name}", address)
        self.bind.addItem("All IPv4 interfaces", "0.0.0.0")
        self.bind.addItem("All IPv6 interfaces", "::")
        self.bind.setCurrentIndex(max(0, self.bind.findData(selected)))
        self.bind.blockSignals(False)
        self._preview()

    def _preview(self):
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
        persistent = self.mode.currentData() == "persistent"
        self.lifetime.setEnabled(not persistent)
        expiry = (
            "Runs until stopped."
            if persistent
            else f"Closes after {self.lifetime.value()} s, even during a test."
        )
        self.exposure.setText(
            f"{exposure} Any reachable iPerf3 client can test without pairing. {expiry}"
        )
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
        self.firewall.setText(
            f"Allow TCP {port} for control and TCP tests. UDP tests also need UDP {port}.{extra}"
        )

    def _copy(self):
        QApplication.clipboard().setText(self.example.text())
        self.copy.setText("Copied")
        QTimer.singleShot(1200, self.copy, lambda: self.copy.setText("Copy command"))

    def _start(self):
        engine = self.owner.engine
        if not engine:
            self.owner.notice("Select a trusted local iPerf3 executable in Settings first.")
            return
        options = {
            "bind": self.bind.currentData(),
            "port": self.port.value(),
            "mode": self.mode.currentData(),
            "seconds": self.lifetime.value(),
        }
        if self.advanced.isChecked():
            options.update(max_duration=self.duration.value(), max_rate_mbps=self.rate.value())
        self.setup.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.setFocus()
        self.state.setText("Starting")
        self.elapsed.setText("Elapsed  00:00")
        self.detail.hide()
        self.cancel.clear()
        self.task = self.pool.submit(self._launch, engine, options)
        self.timer.start(200)

    def _launch(self, engine, options):
        self.server = Server(engine, **options)
        if not self.cancel.is_set():
            self.server.start()

    def _stop(self):
        self.stop.setEnabled(False)
        self.state.setText("Stopping")
        self.cancel.set()
        if self.server:
            self.pool.submit(self.server.stop)

    def _poll(self):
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
        if not self.task.done():
            return
        status = self.server.status() if self.server else {}
        state = status.get("state", "Failed")
        active = status.get("running", False)
        if self.cancel.is_set():
            state = "Stopping" if active else "Stopped"
        self.state.setText(state)
        minutes, seconds = divmod(int(status.get("elapsed", 0)), 60)
        self.elapsed.setText(f"Elapsed  {minutes:02d}:{seconds:02d}")
        client = status.get("client")
        self.client.setText(f"Current client   {client}" if client else "No client connected")
        error = status.get("error") or str(self.task.exception() or "")
        if active:
            self._examples(status["addresses"])
            details = "   ·   ".join(status["limits"]) or "Persistent, no test limits set"
            self.detail.setText(f"{status['engine']}   ·   {details}")
            self.detail.show()
        else:
            self.task = self.server = None
            self.stop.setEnabled(False)
            self.setup.setEnabled(True)
            self.detail.hide()
            if error and not self.cancel.is_set():
                self.detail.setText(error)
                self.detail.show()
                self.owner.notice(error)

    def shutdown(self):
        self.timer.stop()
        self.cancel.set()
        if self.server:
            self.server.stop()
        self.pool.shutdown(wait=True, cancel_futures=True)
