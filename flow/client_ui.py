import threading
import time
from dataclasses import asdict, replace
from statistics import median
from uuid import NAMESPACE_URL, uuid5

from PySide6.QtCore import QTimer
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

from .chart import Timeline
from .engine import command
from .model import Plan
from .network import inspect_path, interfaces
from .profiles import DEFAULTS
from .runner import arguments, run
from .widgets import Task, button, combo, field, label, panel, row, spin


def path_text(d):
    return (
        f"{d['interface']}  ·  {d['kind']}  ·  {d['family']}     {d['source']}  →  {d['destination']}\n"
        + "  ".join(d["warnings"])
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
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.job = self.check = None
        self.cancel = threading.Event()
        self.layout_box = layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.host = QLineEdit("127.0.0.1")
        self.port = spin(1, 65535, 5201)
        self.bind = combo(["Automatic route"])
        self.bind.setMinimumWidth(164)
        self.bind.setSizeAdjustPolicy(
            self.bind.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for nic in interfaces():
            if nic["up"]:
                for addr in nic["addresses"]:
                    self.bind.addItem(f"{nic['name']}  ·  {addr}", addr)
        self.setup, self.form = panel()
        self.saved = window.store.profiles()
        self.profile = combo(list(DEFAULTS) + [k for k in self.saved if k not in DEFAULTS])
        self.profile.setMaximumWidth(220)
        self.profile.setAccessibleName("Test profile")
        self.start = button("Start test", self.begin, "primary")
        self.stop = button("Stop", self.cancel.set)
        self.stop.setEnabled(False)
        self.advance = button("Advanced", lambda: None)
        self.advance.setCheckable(True)
        self.header = row(label("Test setup", "subtitle"), None, self.profile, self.advance)
        self.form.addLayout(self.header)
        self.form.addLayout(
            row(
                field("Destination", self.host),
                field("Port", self.port),
                field("Source interface", self.bind),
            )
        )
        self.inspect_button = button("Check path", self.inspect)
        self.inspect_button.setMaximumWidth(125)
        self.path = label("Check the route to preview this path.", "muted", True)
        self.form.addLayout(row(self.path, self.inspect_button))
        self.advanced = QWidget()
        grid = QGridLayout(self.advanced)
        grid.setContentsMargins(0, 4, 0, 4)
        self.advance.toggled.connect(self.advanced.setVisible)
        self.advanced.hide()
        self.dir_map = {
            "sequential": "Upload then download",
            "upload": "Upload",
            "download": "Download",
            "bidir": "Both simultaneously",
        }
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
        self.controls["probe_port"][1].setSpecialValueText("ICMP")
        self.controls["rate"][1].setSpecialValueText("Saturate TCP")
        self.controls["rate"][1].setDecimals(3)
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
        grid.addWidget(
            button(
                "Copy commands",
                lambda: QApplication.clipboard().setText(self.commands.toPlainText()),
            ),
            8,
            2,
        )
        self.label_input = QLineEdit()
        self.code = QLineEdit()
        self.notes = QLineEdit()
        for w in (self.label_input, self.code, self.notes):
            w.setMaxLength(256)
        grid.addLayout(field("AP / group label", self.label_input), 9, 0)
        grid.addLayout(field("Experiment / Beacon code", self.code), 9, 1)
        grid.addLayout(field("Operator notes", self.notes), 9, 2)
        grid.addWidget(button("Save changes", lambda: self.save_profile(False)), 8, 0)
        grid.addWidget(button("Duplicate…", lambda: self.save_profile(True)), 8, 1)
        self.form.addWidget(self.advanced)
        self.estimate = label("", "muted", True)
        self.form.addWidget(self.estimate)
        layout.addWidget(self.setup)
        w, self.results = panel()
        self.state = label("Ready", "subtitle")
        self.result = label("Awaiting first test", "metric", True)
        self.detail = label(
            "Final results favour receiver goodput. Dashed traces are sender observations.",
            "muted",
            True,
        )
        self.results.addLayout(row(self.state, None, self.stop, self.start))
        self.results.addWidget(self.result)
        self.chart = Timeline()
        self.results.addWidget(self.chart)
        self.results.addWidget(self.detail)
        layout.addWidget(w)
        layout.addStretch()
        self.profile.currentTextChanged.connect(self.select_profile)
        self.select_profile(self.profile.currentText())
        self.inspect()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        for sig in (
            self.host.textChanged,
            self.port.valueChanged,
            self.bind.currentIndexChanged,
        ):
            sig.connect(self.changed)
        self.preview()

    def select_profile(self, name):
        if name in self.saved:
            p = self.saved[name]
        else:
            p = replace(
                DEFAULTS[name],
                host=self.host.text().strip(),
                port=self.port.value(),
                bind=self.bind.currentData() or "",
            )
            if name == "Latency Under Load":
                p = replace(p, probe=p.host)
        self.apply(p)
        if name in ("Latency Under Load", "Wi-Fi Contention", "WAN Performance"):
            self.advance.setChecked(True)
        self.window.notice("Review destination and probe target before starting.")

    def save_profile(self, duplicate):
        name = self.profile.currentText()
        if duplicate:
            name, ok = QInputDialog.getText(
                self, "Duplicate profile", "New name", text=name + " copy"
            )
            if not ok:
                return
            name = name.strip()
            if name in self.saved or name in DEFAULTS:
                self.window.notice("Choose an unused name.")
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
        self.path.setText("Path changed. Check the route before testing.")
        self.preview()

    def plan(self):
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

    def apply(self, plan):
        self.host.setText(plan.host)
        self.port.setValue(plan.port)
        index = self.bind.findData(plan.bind) if plan.bind else 0
        self.bind.setCurrentIndex(max(index, 0))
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
            else:
                w.setValue(v)
        if index < 0:
            self.path.setText(
                "Saved interface unavailable. Select an assigned address before starting."
            )
            self.bind.addItem(f"Unavailable · {plan.bind}", plan.bind)
            self.bind.setCurrentIndex(self.bind.count() - 1)
        self.preview()

    def preview(self, *_):
        p = self.plan()
        self.controls["payload"][1].setEnabled(p.protocol == "UDP")
        try:
            p.validate()
            timing = f"{p.estimate} s estimated  ·  1 client  ·  {p.protocol}  ·  {self.dir_map[p.direction]}"
            load = (
                f"{p.per_stream / 1e6:g} Mbps per stream  ·  {p.load:g} Mbps total  ·  ~{p.load * (p.duration + p.warmup) * len(p.legs) * p.repetitions / 8:g} MB"
                if p.rate
                else "Uncapped TCP may saturate this path."
            )
            probe = f"  ·  Probe {p.probe} ({p.probe_port or 'ICMP'})" if p.probe else ""
            self.estimate.setText(f"{timing}\n{load}{probe}")
            engine = self.window.engine
            self.commands.setPlainText(
                "\n".join(command(arguments(p, engine, p.host, d)) for d in p.legs)
                if engine
                else "Select iPerf3 in Settings."
            )
        except ValueError as e:
            self.estimate.setText(str(e))
            self.commands.clear()

    def inspect(self):
        if self.check and self.check.thread.is_alive():
            return
        p = self.plan()
        self.path.setText("Checking route…")

        def finish(text):
            if self.plan() == p:
                self.path.setText(text)

        self.check = Task(self).start(
            lambda _: path_text(inspect_path(p.host, p.port, p.bind)), finish, finish
        )

    def begin(self):
        engine = self.window.engine
        if not engine:
            self.fail("Select a trusted iPerf3 executable in Settings.")
            return
        p = self.plan()
        try:
            p.validate()
            if self.bind.currentText().startswith("Unavailable"):
                raise ValueError("Select an available interface")
            for d in p.legs:
                arguments(p, engine, p.host, d)
        except ValueError as e:
            self.fail(str(e))
            return
        if not p.rate or p.load > 100 or p.estimate > 60:
            if (
                QMessageBox.question(
                    self,
                    "Confirm load",
                    self.estimate.text() + "\nRun on this authorised path?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        self.cancel.clear()
        self.start.setEnabled(False)
        self.setup.setEnabled(False)
        self.advance.setChecked(False)
        self.stop.setEnabled(True)
        self.phase = "Preparing"
        self.state.setText(self.phase)
        self.result.setText("Throughput pending")
        self.detail.setText(
            "Waiting for engine results."
            if engine.supports("--json-stream")
            else "Final JSON only. Throughput pending until the leg ends."
        )
        self.chart.clear()
        self.origin = time.monotonic()
        self.timer.start(200)
        metadata = dict(
            profile=self.profile.currentText(),
            label=self.label_input.text(),
            notes=self.notes.text(),
            beacon_code=self.code.text().strip(),
        )
        store = self.window.store

        def measure(emit):
            record = run(p, engine, self.cancel, emit, endpoint_id=store.endpoint)
            record.update(metadata)
            if metadata["beacon_code"]:
                record["experiment_id"] = str(
                    uuid5(NAMESPACE_URL, "network.experiment/1/" + metadata["beacon_code"])
                )
            try:
                store.save(record)
            except (ValueError, OSError) as exc:
                record["warnings"].append(f"Could not save locally. {exc}")
            return record

        self.job = Task(self).start(
            measure,
            self.finish,
            self.fail,
            self.event_data,
        )

    def tick(self):
        elapsed = time.monotonic() - self.origin
        self.chart.elapsed(elapsed)
        self.state.setText(f"{self.phase}   ·   {elapsed:.1f} s")

    def event_data(self, key, data):
        if key == "path":
            self.path.setText(path_text(data))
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
            self.result.setText(results_text({"summaries": [data]}))

    def unlock(self):
        self.timer.stop()
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
        self.setup.setEnabled(True)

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
        self.detail.setText(detail_text(r))
