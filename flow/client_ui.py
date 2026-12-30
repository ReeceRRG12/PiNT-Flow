import socket
import sys
import time
from dataclasses import asdict, replace
from ipaddress import ip_address
from statistics import median
from uuid import NAMESPACE_URL, uuid5

from PySide6.QtCore import QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import native
from .cancellation import MeasurementStop
from .chart import Timeline
from .engine import command
from .exchange import reject_invitations
from .model import Plan
from .network import inspect_path, interfaces, native_path, validate_host
from .process import held
from .profiles import DEFAULTS, PROBED
from .runner import arguments, run
from .safety import OFFLINE_NOTICE
from .start_ui import HELD_NOTICE
from .widgets import (
    InterfaceCombo,
    Task,
    button,
    combo,
    field,
    label,
    panel,
    row,
    spin,
    wrap_names,
)


def path_text(d, sources=None):
    kind = d["kind"]
    if sources and kind == "Unknown":
        kind = sources.get((d["interface"], d["source"])) or kind
    return wrap_names(
        f"{d['interface']}  ·  {kind}  ·  {d['family']}  ·  Source {d['source']}  ·  Server {d['destination']}\n"
        + "  ".join(d["warnings"])
    )


def local_sources():
    return {
        (nic["name"], addr): nic.get("kind")
        for nic in interfaces()
        if nic["up"]
        for addr in nic["addresses"]
    }


def mac_network_target(host):
    if sys.platform != "darwin" or host.rstrip(".").casefold() == "localhost":
        return False
    try:
        address = ip_address(host)
    except ValueError:
        pass  # Keep hostnames unresolved during setup.
    else:
        if (getattr(address, "ipv4_mapped", None) or address).is_loopback:
            return False
    return True


def permission_hint(host):
    if not mac_network_target(host):
        return ""
    return "\nmacOS may require Local Network access. Check System Settings → Privacy & Security → Local Network."


def link_review(plan, computer, source, use_native, route=None):
    """Describe the edited plan without resolving the destination or inspecting a route."""
    peer = plan.host or "Enter destination"
    if route:
        if not plan.bind:
            source = f"Route preview · {route['interface']} · {route['source']}"
        if peer != route["destination"]:
            peer += f" ({route['destination']})"
    engine = native.NAME if use_native else f"iPerf3 {plan.protocol}"
    direction = {
        "upload": "Upload · send to server",
        "download": "Download · receive from server",
        "sequential": "Upload then download · send, then receive",
        "bidir": "Send and receive simultaneously",
    }[plan.direction]
    if not plan.rate and plan.protocol == "UDP":
        load = "Set a UDP rate"
    elif not plan.rate:
        load = "Full speed · no rate limit · may saturate the link"
    elif use_native:
        load = f"Rate limit {plan.rate:.6f}".rstrip("0").rstrip(".") + " Mbps"
    else:
        volume = (
            plan.load * (plan.duration + plan.warmup) * len(plan.legs) * plan.repetitions / 8
        )
        load = (
            f"{plan.streams} × {plan.per_stream / 1e6:.12g} Mbps per direction"
            f" · {plan.load:.12g} Mbps total · about {volume:g} MB"
        )
    timing = f"{plan.duration} s per direction"
    if plan.warmup:
        timing += f" + {plan.warmup} s warm-up"
    if plan.repetitions > 1:
        timing += f" · {plan.repetitions} runs"
    probe = f"\nProbe · {plan.probe} ({plan.probe_port or 'ICMP'})" if plan.probe else ""
    return wrap_names(
        f"This computer (client) · {computer} · {source}\n"
        f"Other end (server) · {peer} · Port {plan.port}\n"
        f"{engine} · {direction}\n"
        f"{load}\n{timing} · {plan.estimate} s total planned{probe}"
    )


def fmt(v):
    return "n/a" if v is None else f"{v:.2f}"


def results_text(r):
    items = []
    for direction in ("upload", "download"):
        for role in ("receiver", "sender"):
            values = [
                s["mbps"]
                for s in r["summaries"]
                if (s["direction"], s["role"]) == (direction, role) and s["mbps"] is not None
            ]
            if values:
                prefix = "Sender estimate " if role == "sender" else ""
                items.append(
                    f"{prefix}{direction.title()}  {median(values):.2f} Mbps"
                    + (" median" if len(values) > 1 else "")
                )
    return "   ·   ".join(items) or "No measurement"


def detail_text(r):
    d = r.get("observed", {})
    lines = [
        f"{d.get('source') or '?'}  →  {d.get('destination') or '?'}    ·    {r['elapsed']:.2f} s elapsed"
    ]
    for s in r["summaries"]:
        line = (
            f"{s['direction'].title()} {s['role']}   {s['bytes']:,} B in {s['seconds']:.2f} s"
        )
        for key, text in [
            ("retransmits", "TCP retransmissions"),
            ("loss_percent", "loss %"),
            ("jitter_ms", "jitter ms"),
        ]:
            if s.get(key) is not None:
                line += f"   ·   {text} {s[key]:g}"
        lines.append(line)
    lat = r.get("latency")
    if lat:
        lines.append(
            f"{lat['method']} to {lat['destination']}    ·    Loaded minus idle {fmt(lat['stats'].get('delta_ms'))} ms"
        )
        for phase in ("idle", "measured", "recovery"):
            s = lat["stats"][phase]
            lines.append(
                f"{phase.title()}   n={s['count']}   median / p95 / p99   {fmt(s['median'])} / {fmt(s['p95'])} / {fmt(s['p99'])} ms    ·    {fmt(s['timeout_rate'])}% timeouts"
                + ("   ·   Sparse" if s["sparse"] else "")
            )
    return "\n".join(lines + list(dict.fromkeys(r["warnings"])))


class Client(QWidget):
    measurement_finished = Signal(object)
    stop_changed = Signal()

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.computer = socket.gethostname()
        self.route_preview = None
        self.path_revision = 0
        self.job = self.check = self.scan = None
        self.testing = False
        self.cancel = MeasurementStop()
        self.measurement_finished.connect(self._sync_stop)
        self.layout_box = layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.host = QLineEdit()
        self.port = spin(1, 65535, native.PORT)
        self.bind = InterfaceCombo()
        self.bind.setMinimumWidth(164)
        self.bind.setSizeAdjustPolicy(
            self.bind.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.sources = local_sources()
        self.setup, self.form = panel()
        self.transport = combo(["LAN speed test", "Limited test", "iPerf3"])
        self.transport.setAccessibleName("Client test")
        self._was_native = False
        self.saved = window.store.profiles()
        self.profile = combo(list(DEFAULTS) + [k for k in self.saved if k not in DEFAULTS])
        self.profile.setMinimumWidth(110)
        self.profile.setMaximumWidth(220)
        self.profile.setPlaceholderText("Custom")
        self.profile.setAccessibleName("Test profile")
        self.start = button("Start test", self.begin, "primary")
        self.demo = button("Run simulation", self.simulate, "primary" if OFFLINE_NOTICE else "")
        self.demo.setToolTip(
            "Offline example, 1 Mbps for two seconds each way. No history entry."
        )
        self.stop = button("Stop", self._request_stop)
        self.stop.setEnabled(False)
        self.advance = button("Advanced", lambda: None)
        self.advance.setCheckable(True)
        self.header = row(self.transport, self.profile, None, self.advance)
        self.form.addLayout(self.header)
        self.choices = QWidget()
        choices = QGridLayout(self.choices)
        choices.setContentsMargins(0, 0, 0, 0)
        self.limit_choice = button("Limited test", self.choose_limited)
        self.stock_choice = button("iPerf3 settings", self.choose_stock)
        choices.addWidget(self.limit_choice, 0, 0)
        choices.addWidget(label("Set the direction, time and rate.", "muted", True), 0, 1)
        choices.addWidget(self.stock_choice, 1, 0)
        choices.addWidget(label("Use profiles, UDP, streams and probes.", "muted", True), 1, 1)
        choices.setColumnStretch(1, 1)
        self.choices.hide()
        self.form.addWidget(self.choices)
        endpoints = row(
            field("Destination", self.host),
            field("Port", self.port),
            field("Source interface", self.bind),
        )
        endpoints.setStretch(0, 4)
        endpoints.setStretch(2, 6)
        self.form.addLayout(endpoints)
        self.inspect_button = button("Check path", self.inspect)
        self.inspect_button.setMaximumWidth(125)
        self.path = label("", "muted", True)
        self.refresh_button = button("Refresh", self.refresh_sources)
        self.refresh_button.setMaximumWidth(90)
        self.refresh_button.setAccessibleName("Refresh source interfaces")
        self.refresh_button.setToolTip("Look for new or changed local adapters and addresses.")
        self.form.addLayout(row(self.path, self.refresh_button, self.inspect_button))
        self.path_action = label("", "", True)
        self.path_action.hide()
        self.form.addWidget(self.path_action)
        self.advanced = QWidget()
        grid = QGridLayout(self.advanced)
        grid.setContentsMargins(0, 4, 0, 4)
        self.advance.toggled.connect(self.show_advanced)
        self.advanced.hide()
        self.dir_map = {
            "sequential": "Upload then download",
            "upload": "Upload",
            "download": "Download",
            "bidir": "Both simultaneously",
        }
        self.native_box = QWidget()
        options = QVBoxLayout(self.native_box)
        options.setContentsMargins(0, 0, 0, 0)
        self.native_direction = combo([])
        for key in ("sequential", "upload", "download"):
            self.native_direction.addItem(self.dir_map[key], key)
        self.native_duration = spin(1, 10, 2, " s")
        self.native_rate = spin(0.1, 100.0, 1.0, " Mbps")
        self.native_rate.setDecimals(6)
        self.native_rate.setSingleStep(0.1)
        options.addLayout(
            row(
                field("Direction", self.native_direction),
                field("Time per direction", self.native_duration),
                field("Rate limit", self.native_rate),
            )
        )
        self.form.addWidget(self.native_box)
        self.native_note = label("", "muted", True)
        self.form.addWidget(self.native_note)
        self.controls = {
            "protocol": ("Protocol", combo(["TCP", "UDP"])),
            "direction": ("Client direction", combo(list(self.dir_map.values()))),
            "duration": ("Measured per leg", spin(1, 600, 3, " s")),
            "rate": ("Mbps / direction", spin(0.0, 10000, 20)),
            "streams": ("Parallel streams", spin(1, 16, 1)),
            "payload": ("UDP payload", spin(16, 65507, 1200, " B")),
            "dscp": ("DSCP request", spin(-1, 63, -1)),
            "interval": ("Report interval", spin(0.25, 10, 1, " s")),
            "timeout": ("Connect timeout", spin(1, 30, 5, " s")),
            "warmup": ("Warm-up / leg", spin(0, 60, 0, " s")),
            "idle": ("Idle", spin(0, 120, 0, " s")),
            "recovery": ("Recovery", spin(0, 120, 0, " s")),
            "repetitions": ("Repetitions", spin(1, 10, 1)),
            "cooldown": ("Cooldown", spin(0, 120, 1, " s")),
            "probe_port": ("Probe TCP port", spin(0, 65535, 0)),
            "probe": ("Authorised probe target (blank disables latency)", QLineEdit()),
        }
        for i, (key, (caption, w)) in enumerate(self.controls.items()):
            grid.addLayout(field(caption, w), i // 3, i % 3, 1, 3 if key == "probe" else 1)
            signal = (
                w.textChanged
                if key == "probe"
                else w.currentIndexChanged
                if key in ("direction", "protocol")
                else w.valueChanged
            )
            signal.connect(self.preview)
        for w in (self.native_direction, *(w for _, w in self.controls.values())):
            # In a small window with a wide font, these give way instead of making the page
            # scroll sideways.
            w.setMinimumWidth(120)
        self.probe = self.controls["probe"][1]
        self.probe_follows = False
        self.probe.textEdited.connect(self._unlink_probe)
        self.host.textChanged.connect(self._move_probe)
        self.controls["probe_port"][1].setSpecialValueText("ICMP")
        self.controls["rate"][1].setSpecialValueText("Saturate TCP")
        # A positive rate as low as 1 bit/s must never round down to uncapped TCP.
        self.controls["rate"][1].setDecimals(6)
        self.controls["dscp"][1].setSpecialValueText("Off")
        self.commands = QPlainTextEdit()
        self.commands.setReadOnly(True)
        self.commands.setMaximumHeight(80)
        self.commands.setAccessibleName("Equivalent commands")
        grid.addWidget(
            label(
                "Use a separate authorised service for TCP probes. DSCP treatment and end-to-end MTU are unverified.",
                "muted",
                True,
            ),
            6,
            0,
            1,
            3,
        )
        grid.addWidget(self.commands, 7, 0, 1, 3)
        self.copy_commands = button(
            "Copy commands",
            lambda: QApplication.clipboard().setText(self.commands.toPlainText()),
        )
        grid.addWidget(self.copy_commands, 8, 2)
        self.label_input = QLineEdit()
        self.code = QLineEdit()
        self.notes = QLineEdit()
        for w in (self.label_input, self.code, self.notes):
            w.setMaxLength(256)
        grid.addLayout(field("AP / group label", self.label_input), 9, 0)
        grid.addLayout(field("Experiment / Beacon code", self.code), 9, 1)
        grid.addLayout(field("Operator notes", self.notes), 9, 2)
        self.save = button("Save changes", lambda: self.save_profile(False))
        self.duplicate = button("Duplicate…", lambda: self.save_profile(True))
        grid.addWidget(self.save, 8, 0)
        grid.addWidget(self.duplicate, 8, 1)
        self.form.addWidget(self.advanced)
        layout.addWidget(self.setup)
        w, self.results = panel()
        self.results.addWidget(label("Link review", "eyebrow"))
        self.estimate = label("", "", True)
        self.estimate.setAccessibleName("Link review")
        self.results.addWidget(self.estimate)
        self.state = label("", "subtitle", True)
        self.result = label("", "metric", True)
        self.detail = label("", "muted", True)
        self.results.addLayout(row(self.state, self.demo, self.stop, self.start))
        self.results.addWidget(self.result)
        self.chart = Timeline()
        self.results.addWidget(self.chart)
        self.results.addWidget(self.detail)
        layout.addWidget(w)
        layout.addStretch()
        self.profile.currentTextChanged.connect(self.select_profile)
        # Choosing the same profile again brings back its settings after an edit.
        self.profile.textActivated.connect(self.select_profile)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.transport.currentIndexChanged.connect(self._switch)
        self.native_direction.currentIndexChanged.connect(self.preview)
        self.native_duration.valueChanged.connect(self.preview)
        self.native_rate.valueChanged.connect(self.preview)
        if OFFLINE_NOTICE:
            self.start.setToolTip(OFFLINE_NOTICE)
        self._switch()
        for sig in (
            self.host.textChanged,
            self.port.valueChanged,
            self.bind.currentIndexChanged,
        ):
            sig.connect(self.changed)

    @property
    def is_native(self):
        return self.transport.currentIndex() in (0, 1)

    @property
    def speed_test(self):
        return self.transport.currentIndex() == 0

    def show_advanced(self, visible):
        self.choices.setVisible(visible and self.is_native)
        self.advanced.setVisible(visible and not self.is_native)

    def choose_limited(self):
        self.advance.setChecked(False)
        self.transport.setCurrentText("Limited test")
        self.native_direction.setFocus()

    def choose_stock(self):
        self.transport.setCurrentText("iPerf3")
        self.advance.setChecked(True)
        self.profile.setFocus()

    def _switch(self):
        use_native = self.is_native
        self.chart.clear()
        self.state.setText("Offline" if OFFLINE_NOTICE else "Ready")
        self.result.setText("Awaiting first test")
        self.detail.setText(
            "Results show the speed measured by the receiver."
            if use_native
            else "Receiver rates take priority. Dashed traces show sender observations."
        )
        self.start.setText("Start speed test" if self.speed_test else "Start test")
        self.native_box.setVisible(use_native and not self.speed_test)
        self.native_note.setVisible(use_native)
        if use_native:
            note = (
                "Start a LAN speed test server on the other computer. "
                "Upload and download can slow other traffic for 10 seconds each way."
                if self.speed_test
                else "Select Limited test on the server. Stay within its rate and time limits."
            )
            self.native_note.setText(
                note + " Use a trusted network. Flow does not verify the server’s identity."
            )
        self.demo.setVisible(use_native)
        if use_native and self._was_native:
            self.changed()
            return
        self._was_native = use_native
        self.advance.setChecked(False)
        self.profile.setVisible(not use_native)
        self.inspect_button.setEnabled(use_native or not OFFLINE_NOTICE)
        self.inspect_button.setText("Check source" if use_native else "Check path")
        self.host.setPlaceholderText("Server IPv4" if use_native else "IP address or hostname")
        if use_native:
            self.host.clear()
        elif not self.host.text():
            self.host.setText("127.0.0.1")
        self._fill_sources()
        self.port.setValue(native.PORT if use_native else 5201)
        if not use_native:
            self.select_profile(self.profile.currentText())
        focus = [
            self.transport,
            self.profile,
            self.advance,
            self.limit_choice,
            self.stock_choice,
        ]
        focus.extend((self.host, self.port, self.bind))
        focus.extend((self.refresh_button, self.inspect_button))
        if use_native:
            focus.extend((self.native_direction, self.native_duration, self.native_rate))
        else:
            focus.extend(w for _, w in self.controls.values())
            focus.extend((self.commands, self.save, self.duplicate, self.copy_commands))
            focus.extend((self.label_input, self.code, self.notes))
        focus.extend((self.demo, self.start, self.stop))
        for first, second in zip(focus, focus[1:]):
            QWidget.setTabOrder(first, second)
        self.changed()

    def _fill_sources(self):
        self.bind.blockSignals(True)
        self.bind.clear()
        self.bind.addItem("Select a LAN interface" if self.is_native else "Automatic route")
        for (name, addr), kind in self.sources.items():
            if self.is_native and (
                ":" in addr or addr == "0.0.0.0" or ip_address(addr).is_loopback
            ):
                continue
            device = f"{name} ({kind})" if kind and kind not in ("Unknown", name) else name
            self.bind.add_interface(f"{device}  ·  {addr}", addr, name)
        self.bind.blockSignals(False)

    def refresh_sources(self):
        if self.scan:
            return
        self.refresh_button.setEnabled(False)

        def finish(sources, error=""):
            self.scan.deleteLater()
            self.scan = None
            self.refresh_button.setEnabled(True)
            if error:
                self.window.notice(f"Cannot refresh local addresses. {error}")
                return
            self.sources = sources
            selected = self.bind.selection()
            self._fill_sources()
            self.bind.restore(*selected)
            self.changed()

        self.scan = Task(self).start(
            lambda _: local_sources(),
            finish,
            lambda error: finish(None, error or "Unknown error."),
        )

    def _unlink_probe(self, text):
        self.probe_follows = bool(text) and text.strip() == self.host.text().strip()

    def _move_probe(self, text):
        """Keep a probe of the destination on the destination when it changes.

        Otherwise a profile chosen first goes on measuring the address that was there before,
        which is this computer to begin with.
        """
        if self.probe_follows:
            self.probe.setText(text.strip())

    def _uses(self, name, plan):
        """Whether a plan has this profile's settings.

        Addresses aren't part of a profile, but whether it measures latency is.
        """
        saved = self.saved.get(name)
        profile = saved or DEFAULTS.get(name)
        probed = bool(saved.probe) if saved else name == PROBED
        if not profile or probed != bool(plan.probe):
            return False
        addresses = {key: getattr(plan, key) for key in ("host", "port", "bind", "probe")}
        return replace(profile, **addresses) == plan

    def load(self, plan, name, *, device=None):
        """Use an earlier test's settings, without showing them as an unrelated profile."""
        self.apply(plan, device=device)
        if self.is_native:
            return
        self.profile.blockSignals(True)
        self.profile.setCurrentIndex(
            self.profile.findText(name) if self._uses(name, plan) else -1
        )
        self.profile.blockSignals(False)

    def select_profile(self, name):
        if self.is_native or not name:
            return
        if name in self.saved:
            p = self.saved[name]
        else:
            p = replace(
                DEFAULTS[name],
                host=self.host.text().strip(),
                port=self.port.value(),
                bind=self.bind.currentData() or "",
            )
            if name == PROBED:
                p = replace(p, probe=p.host)
        self.apply(p)
        if name == PROBED and name not in self.saved:
            self.probe_follows = True  # Even if there's no destination yet.
        if name in (PROBED, "Wi-Fi Contention", "WAN Performance"):
            self.advance.setChecked(True)
        self.window.notice("Review destination and probe target before starting.")

    def save_profile(self, duplicate):
        if self.is_native:
            return
        name = self.profile.currentText()
        if not name and not duplicate:
            self.window.notice(
                "These settings aren't from a profile. Use Duplicate to save them as one."
            )
            return
        if duplicate:
            name, ok = QInputDialog.getText(
                self, "Duplicate profile", "New name", text=(name or "Custom") + " copy"
            )
            if not ok:
                return
            name = name.strip()
            if name in self.saved or name in DEFAULTS:
                self.window.notice("Choose an unused name.")
                return
            if name.casefold() == "custom":
                self.window.notice(
                    "Choose another name. Flow saves tests with edited settings as Custom."
                )
                return
        try:
            p = self.plan()
            self.window.store.save_profile(name, p)
            self.saved[name] = p
            if duplicate:
                self.profile.addItem(name)
                self.profile.setCurrentText(name)
            self.window.notice("Saved locally   ·   " + name)
        except ValueError as exc:
            self.window.notice(str(exc))

    def changed(self, *_):
        self.path_revision += 1
        self.route_preview = None
        self.bind.setToolTip(self.bind.currentText())
        self.path_action.hide()
        if self.bind.missing:
            self.path.setText("Selected interface unavailable. Refresh or select a new one.")
        elif self.is_native:
            if not self.host.text().strip() or not self.bind.currentData():
                self.path.setText("Enter the server’s IPv4 address and choose a source.")
            else:
                try:
                    native.validate_plan(self.plan())
                except ValueError as exc:
                    self.path.setText(f"{exc} Check the server address and port.")
                else:
                    self.path.setText("Check the local source without contacting the server.")
        else:
            try:
                validate_host(self.host.text().strip())
            except ValueError:
                self.path.setText(
                    "Enter a valid server address or hostname with the port separate."
                )
            else:
                self.path.setText("Check the route before testing.")
        self.preview()

    def plan(self):
        if self.speed_test:
            return native.speed_plan(
                host=self.host.text().strip(),
                port=self.port.value(),
                bind=self.bind.currentData() or "",
            )
        if self.is_native:
            return Plan(
                host=self.host.text().strip(),
                port=self.port.value(),
                bind=self.bind.currentData() or "",
                direction=self.native_direction.currentData(),
                duration=self.native_duration.value(),
                rate=self.native_rate.value(),
            )
        settings = {}
        for k, (_, w) in self.controls.items():
            if k == "protocol":
                v = w.currentText()
            elif k == "direction":
                v = list(self.dir_map)[w.currentIndex()]
            elif k == "probe":
                v = w.text().strip()
            else:
                v = w.value()
            settings[k] = v
        return Plan(
            host=self.host.text().strip(),
            port=self.port.value(),
            bind=self.bind.currentData() or "",
            **settings,
        )

    def apply(self, plan, *, device=None):
        if self.is_native:
            native.validate_plan(plan)
            if plan.timeout != Plan.timeout:
                raise ValueError("The native desktop client uses a five-second timeout.")
            self.transport.setCurrentIndex(0 if plan.rate == 0 else 1)
        self.host.setText(plan.host)
        self.port.setValue(plan.port)
        if device or plan.bind != self.bind.currentData():
            self.bind.restore(plan.bind, device)
        if self.is_native and not self.speed_test:
            self.native_direction.setCurrentIndex(
                self.native_direction.findData(plan.direction)
            )
            self.native_duration.setValue(plan.duration)
            self.native_rate.setValue(plan.rate)
        elif not self.is_native:
            for k, v in asdict(plan).items():
                if k not in self.controls:
                    continue
                w = self.controls[k][1]
                if k == "direction":
                    w.setCurrentText(self.dir_map[v])
                elif k == "protocol":
                    w.setCurrentText(v)
                elif k == "probe":
                    w.setText(v)
                    self.probe_follows = bool(v) and v == plan.host
                else:
                    w.setValue(v)
        self.preview()

    def preview(self, *_):
        p = self.plan()
        summary = link_review(
            p, self.computer, self.bind.currentText(), self.is_native, self.route_preview
        )
        self.estimate.setText(summary)
        self.copy_commands.setEnabled(False)
        self.start.setEnabled(
            not OFFLINE_NOTICE and self.setup.isEnabled() and not self.bind.missing
        )
        self.controls["payload"][1].setEnabled(p.protocol == "UDP")
        if self.is_native and not (p.host and p.bind):
            self.start.setEnabled(False)
            return
        try:
            device = self.bind.selected_device()
            p.validate()
            if self.is_native:
                native.validate_plan(p)
            self.estimate.setText(summary + permission_hint(p.host))
            if self.is_native:
                return
            engine = self.window.engine
            if not p.bind and ":" not in p.host and mac_network_target(p.host):
                self.commands.setPlainText(
                    "Automatic route chooses the IPv4 source and device at start. "
                    "Select a source to preview the exact binding."
                )
                return
            self.commands.setPlainText(
                "\n".join(
                    command(arguments(p, engine, p.host, d, expected_device=device))
                    for d in p.legs
                )
                if engine
                else "Check iPerf3 in Settings to preview the commands."
            )
            self.copy_commands.setEnabled(bool(engine))
        except ValueError as e:
            self.start.setEnabled(False)
            self.estimate.setText(f"{summary}\n{e}")
            self.commands.clear()

    def inspect(self):
        if self.check and self.check.thread.is_alive():
            return
        if OFFLINE_NOTICE and not self.is_native:
            self.window.notice(OFFLINE_NOTICE)
            return
        p = self.plan()
        use_native = self.is_native
        try:
            device = self.bind.selected_device()
            if use_native:
                native.validate_plan(p)
        except ValueError as exc:
            self.path.setText(str(exc))
            return
        inspect = native_path if use_native else inspect_path
        self.route_preview = None
        self.preview()
        self.path_action.hide()
        self.path.setText("Checking local source…" if self.is_native else "Checking route…")
        revision = self.path_revision
        task = Task(self)

        def finish(result, failed=False):
            task.deleteLater()
            if self.check is not task:
                return
            self.check = None
            if self.path_revision != revision:
                return
            # A new address or mode has already replaced this text. Other settings don't matter.
            now = self.plan()
            same = (now.host, now.port, now.bind) == (p.host, p.port, p.bind)
            if (
                same
                and self.is_native == use_native
                and not self.bind.missing
                and self.bind.selected_device() == device
            ):
                if not failed:
                    self.route_preview = result
                    self.preview()
                self.path.setText(result if failed else path_text(result, sources))
                self.path_action.setText(
                    "Check the destination, refresh the adapters and select the source again."
                )
                self.path_action.setVisible(failed)

        sources = self.sources if use_native else None
        self.check = task
        task.start(
            lambda _: inspect(p.host, p.port, p.bind, expected_device=device),
            finish,
            lambda message: finish(message, failed=True),
        )

    def _prepare(self, phase, detail):
        self.cancel = MeasurementStop(self.measurement_finished.emit)
        self.start.setEnabled(False)
        self.demo.setEnabled(False)
        self.demo.hide()
        self.setup.setEnabled(False)
        self.advance.setChecked(False)
        self.stop.setEnabled(True)
        self.stop.setFocus()
        self.phase = phase
        self.state.setText(phase)
        self.result.setText("Throughput pending")
        self.detail.setText(detail)
        self.chart.clear()
        self.measured = []
        self.origin = time.monotonic()
        self.timer.start(200)
        self.stop_changed.emit()

    def _request_stop(self):
        self.cancel.set()
        self._sync_stop(self.cancel)

    @property
    def finishing_text(self):
        return "Saving result…" if self.testing else "Finishing simulation…"

    @Slot(object)
    def _sync_stop(self, cancel):
        # A click can arrive before the worker's queued notification.
        if cancel is not self.cancel or not (self.timer.isActive() or self.testing):
            return
        self.stop.setEnabled(False)
        if cancel.finished:
            self.state.setText(self.finishing_text)
        self.stop_changed.emit()

    def simulate(self):
        from .simulation import simulate

        def failed(message):
            self.fail(message)
            self.state.setText("Simulation failed")

        self._prepare("Simulating", "Offline example at 1 Mbps for two seconds each way.")
        self.estimate.setText("In-memory simulation · 1 Mbps for 2 s each way · no traffic")
        self._measure(lambda _: simulate(cancel=self.cancel), failed)

    def _measure(self, work, failed, event=None, *, save=None):
        task = self.job = Task(self)
        cancel = self.cancel

        def worker(emit):
            try:
                result = work(emit)
            finally:
                # Also cover failures and workers without an engine completion callback.
                cancel.finish()
            if save:
                save(result)
            return result

        def complete(callback, result):
            task.deleteLater()
            if self.job is task:
                self.job = None
                callback(result)

        def progress(key, data):
            if self.job is task:
                event(key, data)

        task.start(
            worker,
            lambda result: complete(self.finish, result),
            lambda message: complete(failed, message),
            progress if event else None,
        )

    def _other_test(self):
        """Two tests at once on one computer would each measure the other's traffic."""
        if self.window.video.testing:
            self.window.notice("Wait for the AV video path test to finish or stop it first.")
            return True
        endpoint = self.window.controller.endpoint
        if endpoint and endpoint.busy:
            self.window.notice(
                "This computer is in a managed test. Wait for it to finish, or stop it in Controller."
            )
            return True
        if held():
            self.window.notice(HELD_NOTICE)
            return True
        return False

    def begin(self):
        if OFFLINE_NOTICE:
            self.window.notice(OFFLINE_NOTICE)
            return
        if sys.platform == "darwin" and self.check and self.check.thread.is_alive():
            self.window.notice("Wait for the current path check to finish before starting.")
            return
        if self._other_test():
            return
        use_native = self.is_native
        engine = None if use_native else self.window.stock_engine()
        if self.window.closing:
            return
        if not use_native and not engine:
            self.chart.clear()
            self.fail("Select a trusted iPerf3 executable in Settings.")
            return
        p = self.plan()
        try:
            p.validate()
            device = self.bind.selected_device()
            if use_native:
                native.validate_plan(p)
            else:
                reject_invitations(self.label_input.text(), self.notes.text(), self.code.text())
                for d in p.legs:
                    arguments(p, engine, p.host, d, expected_device=device)
        except ValueError as e:
            self.chart.clear()
            self.fail(str(e))
            return
        if not self.speed_test and (not p.rate or p.load > 100 or p.estimate > 60):
            if (
                QMessageBox.question(
                    self,
                    "Confirm load",
                    "Review the load\n"
                    + self.estimate.text()
                    + "\nRun on this authorised path?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        # Flow may have begun to close, or another test to run, during the question above.
        if self.window.closing or self._other_test():
            return
        self._prepare(
            "Preparing",
            "Waiting for engine results."
            if use_native or engine.supports("--json-stream")
            else "Final JSON only. Throughput pending until the leg ends.",
        )
        profile = native.NAME if use_native else self.profile.currentText()
        if not use_native and not self._uses(profile, p):
            profile = "Custom"
        metadata = dict(
            profile=profile,
            label="" if use_native else self.label_input.text(),
            notes="" if use_native else self.notes.text(),
            beacon_code="" if use_native else self.code.text().strip(),
        )
        store = self.window.store

        def measure(emit):
            if use_native:
                return native.run_ip(
                    p, self.cancel, emit, endpoint_id=store.endpoint, expected_device=device
                )
            return run(
                p,
                engine,
                self.cancel,
                emit,
                endpoint_id=store.endpoint,
                expected_device=device,
            )

        def save(record):
            record.update(metadata)
            if metadata["beacon_code"]:
                record["experiment_id"] = str(
                    uuid5(NAMESPACE_URL, "network.experiment/1/" + metadata["beacon_code"])
                )
            try:
                store.save(record)
            except (ValueError, OSError) as exc:
                record["warnings"].append(f"Could not save locally. {exc}")

        self.testing = True
        self._measure(measure, self.fail, self.event_data, save=save)

    def tick(self):
        if self.cancel.finished:
            return
        elapsed = time.monotonic() - self.origin
        self.chart.elapsed(elapsed)
        self.state.setText(f"{self.phase}   ·   {elapsed:.1f} s")

    def event_data(self, key, data):
        if key == "path":
            self.path_revision += 1
            self.route_preview = data
            self.path_action.hide()
            self.path.setText(path_text(data, self.sources if self.is_native else None))
            self.preview()
        elif key == "phase":
            self.phase = data["name"].title()
            self.chart.phase(data["name"], data["at"])
        elif key == "interval":
            self.chart.point(data)
            if not data.get("omitted"):
                self.detail.setText(
                    f"{data['direction'].title()}   ·   {data['role'].title()} interval   ·   {data['mbps']:.2f} Mbps"
                )
        elif key == "sample":
            self.chart.sample(data)
        elif key == "summary":
            self.measured.append(data)
            self.result.setText(results_text({"summaries": self.measured}))

    def unlock(self):
        self.testing = False
        self.timer.stop()
        self.demo.setEnabled(True)
        self.demo.setVisible(self.is_native)
        self.stop.setEnabled(False)
        self.setup.setEnabled(True)
        self.preview()
        self.stop_changed.emit()

    def fail(self, msg):
        self.unlock()
        self.state.setText("Unavailable")
        self.result.setText("No measurement")
        self.detail.setText(msg)

    def finish(self, r):
        self.unlock()
        self.last = r
        self.chart.elapsed(r["elapsed"])
        self.state.setText(r["outcome"].title())
        self.result.setText(results_text(r))
        if r["source"] == "simulated":
            for point in r["intervals"]:
                self.chart.point(point)
            outcome = r["outcome"]
            if outcome != "simulated":
                self.state.setText(
                    "Simulation stopped" if outcome == "cancelled" else f"Simulation {outcome}"
                )
            self.detail.setText(
                "Fixed offline example. No network traffic or history entry.\n" + detail_text(r)
            )
            return
        self.detail.setText(detail_text(r))
        self.window.saved()
