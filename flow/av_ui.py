"""Separate AV simulation, live client and supervised peer with per-run consent."""

import json
import socket
import threading
from ipaddress import IPv4Address

from PySide6.QtCore import QIODevice, QSaveFile, QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import av, safety
from .av import live
from .av.plan import CATALOGUE, LIMITS
from .av.report import confirmation_line
from .client_ui import local_sources
from .exchange import reject_invitations
from .network import native_path
from .process import held
from .start_ui import HELD_NOTICE
from .widgets import InterfaceCombo, Task, button, field, label, panel, row, spin, wrap_names


def choices(options):
    box = QComboBox()
    for key, text in options.items():
        box.addItem(text, key)
    return box


def show_field(layout, visible):
    for i in range(layout.count()):
        layout.itemAt(i).widget().setVisible(visible)


def public_message(message):
    try:
        reject_invitations(message)
    except ValueError:
        return "Private invitation withheld."
    return message


def check_path(link, device):
    """Check local ownership and MTU without probing the route or looking up a name."""
    try:
        path = native_path(link.peer_ip, link.port, link.local_ip, expected_device=device)
    except (OSError, ValueError) as exc:
        if "loopback" in str(exc).lower():
            raise ValueError("Enter the IPv4 address of a separate computer.") from exc
        raise ValueError(f"{exc} Check the remote IPv4 and refresh the adapter list.") from exc
    if path["mtu"] and path["mtu"] < 1228:
        raise ValueError("Choose an adapter with an MTU of at least 1228 bytes.")


class VideoPath(QWidget):
    reveal = Signal(QWidget)

    def __init__(self, window=None):
        super().__init__()
        self.owner = window
        self.cancel = threading.Event()
        self.job = self.result = self.scan = None
        self.starting = self.copied_invite = self.testing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        setup, form = panel()
        form.setSpacing(8)
        layout.addWidget(setup)
        self.role = choices(
            {"simulation": "Simulation", "client": "Live client", "peer": "Live peer"}
        )
        self.role.setAccessibleName("AV test role")
        if safety.OFFLINE_NOTICE:
            self.role.setToolTip(safety.OFFLINE_NOTICE)
            for i in (1, 2):
                self.role.model().item(i).setEnabled(False)
        self.banner = label("", "eyebrow", True)
        form.addLayout(row(self.role, self.banner))
        self.fields = QWidget()
        fields = QVBoxLayout(self.fields)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(8)
        form.addWidget(self.fields)
        self.scenario = choices(av.SCENARIOS)
        self.example_box = field("Load example", self.scenario)
        self.mode = choices({"quick": "Quick profile check", "search": "Stepped search"})
        fields.addLayout(row(self.example_box, field("Test", self.mode)))
        self.profile = choices(av.PROFILES)
        self.bitrate = spin(1, CATALOGUE["profiles"]["custom"]["max_mbps"], 400, " Mbps")
        self.rate_box = field("Working bitrate", self.bitrate)
        fields.addLayout(
            row(field("Crestron DM-NVX-363 or custom bitrate", self.profile), self.rate_box)
        )
        self.local = choices({"encoder": "Encoder end", "decoder": "Decoder end"})
        self.ceiling = spin(LIMITS["min_mbps"], LIMITS["max_mbps"], LIMITS["max_mbps"], " Mbps")
        self.reverse = QCheckBox("Reverse only")
        self.reverse.setToolTip("Test decoder to encoder as a separate run.")
        fields.addLayout(
            row(
                field("This computer", self.local),
                field("UDP ceiling", self.ceiling),
                self.reverse,
            )
        )
        self.network = QWidget()
        connection = QVBoxLayout(self.network)
        connection.setContentsMargins(0, 0, 0, 0)
        connection.setSpacing(8)
        fields.addWidget(self.network)
        connection.addWidget(
            label(
                "Start the peer first. Match profile, bitrate, test, ceiling, reverse choice "
                "and ports. Select opposite locations. Restrict the iPerf3 TCP and UDP port "
                "to the other computer in the firewall.",
                "muted",
                True,
            )
        )
        self.local_ip = InterfaceCombo()
        self.local_ip.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.local_ip.setMinimumWidth(180)
        self.refresh_button = button("Refresh", self.refresh_sources)
        self.refresh_button.setAccessibleName("Refresh AV adapters and addresses")
        self.peer_ip = QLineEdit()
        self.route = label("", "muted", True)
        self.port = spin(1, 65535, 5201)
        self.control = spin(1, 65535, 5212)
        connection.addLayout(
            row(field("Local adapter and IPv4", self.local_ip), self.refresh_button)
        )
        connection.addLayout(
            row(
                field("Expected remote IPv4", self.peer_ip),
                field("iPerf3 TCP and UDP", self.port),
                field("Control TCP", self.control),
            )
        )
        connection.addWidget(self.route)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setPlaceholderText("Paste the private invitation from the live peer")
        self.token_box = field("Single-use invitation", self.token)
        connection.addLayout(self.token_box)
        review, plan = panel()
        plan.setSpacing(8)
        layout.addWidget(review)
        self.review = label("", "subtitle", True)
        self.preview = label("", "", True)
        plan.addWidget(self.review)
        plan.addWidget(self.preview)
        self.approve = QCheckBox("I confirm an isolated network or a maintenance window.")
        plan.addWidget(self.approve)
        self.start = button("Start simulation", self.begin, "primary")
        self.stop = button("Stop", self.halt)
        self.stop.setEnabled(False)
        self.status = label("", "muted", True)
        plan.addLayout(row(self.start, self.stop, self.status))
        self.pairing = QWidget()
        share = QVBoxLayout(self.pairing)
        share.setContentsMargins(0, 0, 0, 0)
        self.invite = QLineEdit()
        self.invite.setReadOnly(True)
        self.invite.setAccessibleName("Private single-use invitation")
        self.copy_invite = button("Copy invitation", self.copy_invitation)
        share.addLayout(row(self.invite, self.copy_invite))
        share.addWidget(
            label(
                "Share privately with the approved client. Clipboard history can keep copies.",
                "muted",
                True,
            )
        )
        self.pairing.hide()
        plan.addWidget(self.pairing)

        self.results, box = panel()
        layout.addWidget(self.results, 1)
        self.keep = button("Keep in History", self.keep_result, "primary")
        self.copy = button("Copy report", self.copy_report)
        self.save = button("Save JSON…", self.save_result)
        self.heading = label("", "subtitle", True)
        box.addWidget(self.heading)
        box.addLayout(row(self.keep, self.copy, self.save, None))
        self.highest = label("", "metric")
        self.working = label("", "metric")
        box.addLayout(
            row(
                field("Highest clean 30 s request", self.highest),
                field("Recommended bitrate", self.working),
            )
        )
        self.delivery = label("", "", True)
        box.addWidget(self.delivery)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setAccessibleName("AV commissioning report")
        self.text.setMinimumHeight(220)
        box.addWidget(self.text)
        self.saved = label("", "muted", True)
        box.addWidget(self.saved)
        self.results.hide()
        layout.addStretch()

        self.role.currentIndexChanged.connect(self.select_role)
        self.scenario.currentIndexChanged.connect(self.load_example)
        self.profile.currentIndexChanged.connect(self.select_profile)
        for box in (self.mode, self.local, self.local_ip):
            box.currentIndexChanged.connect(self.refresh)
        self.reverse.toggled.connect(self.refresh)
        for spinbox in (self.bitrate, self.ceiling, self.port, self.control):
            spinbox.valueChanged.connect(self.refresh)
        for entry in (self.peer_ip, self.token):
            entry.textChanged.connect(self.refresh)
        self.approve.toggled.connect(self.start.setEnabled)
        self.start.setEnabled(False)
        self.select_role()

    def select_role(self):
        role = self.role.currentData()
        self.token.setText("")
        show_field(self.example_box, role == "simulation")
        show_field(self.token_box, role == "client")
        self.network.setVisible(role != "simulation")
        if role == "simulation":
            self.banner.setText("OFFLINE · NO TRAFFIC")
            self.start.setText("Start simulation")
            self.load_example()
        else:
            if not safety.OFFLINE_NOTICE and not self.local_ip.count() and self.owner:
                self.fill_sources(self.owner.client.sources)
            self.banner.setText("LIVE BETA · UNVERIFIED · REAL TRAFFIC")
            self.start.setText("Start live peer" if role == "peer" else "Start live test")
            self.refresh()

    def fill_sources(self, sources):
        address, device = self.local_ip.selection()
        with QSignalBlocker(self.local_ip):
            self.local_ip.clear()
            self.local_ip.addItem("Select an active adapter")
            for name, ip in sources:
                if ":" in ip or IPv4Address(ip).is_loopback or ip == "0.0.0.0":
                    continue
                self.local_ip.add_interface(f"{name}  ·  {ip}", ip, name)
            self.local_ip.restore(address, device)

    def refresh_sources(self):
        if (
            self.scan
            or self.job
            or self.starting
            or safety.OFFLINE_NOTICE
            or self.role.currentData() == "simulation"
        ):
            return
        self.refresh_button.setEnabled(False)

        def finish(sources, error=""):
            self.scan.deleteLater()
            self.scan = None
            self.refresh_button.setEnabled(True)
            self.fill_sources(sources)
            if self.role.currentData() != "simulation":
                self.refresh()
                if error:
                    self.route.setText(f"Cannot refresh adapters. {public_message(error)}")

        self.scan = Task(self).start(
            lambda _: local_sources(), finish, lambda error: finish({}, error)
        )
        self.refresh()

    def load_example(self):
        settings = av.example_settings(self.scenario.currentData())
        self.profile.setCurrentIndex(self.profile.findData(settings.profile))
        self.mode.setCurrentIndex(self.mode.findData(settings.mode))
        self.local.setCurrentIndex(self.local.findData(settings.local))
        self.ceiling.setValue(settings.ceiling_mbps)
        self.bitrate.setValue(settings.bitrate_mbps or 400)
        self.reverse.setChecked(settings.reverse)
        self.select_profile()

    def select_profile(self):
        profile = CATALOGUE["profiles"][self.profile.currentData()]
        if "min_mbps" in profile:
            self.bitrate.setRange(profile["min_mbps"], profile["max_mbps"])
        show_field(self.rate_box, "min_mbps" in profile)
        self.refresh()

    def settings(self):
        profile = self.profile.currentData()
        return av.Settings(
            profile=profile,
            bitrate_mbps=None if self.bitrate.isHidden() else self.bitrate.value(),
            mode=self.mode.currentData(),
            ceiling_mbps=self.ceiling.value(),
            local=self.local.currentData(),
            reverse=self.reverse.isChecked(),
        )

    def plan(self):
        settings, role = self.settings(), self.role.currentData()
        if role == "simulation":
            return av.preview(settings), None, True
        if safety.OFFLINE_NOTICE:
            raise ValueError(safety.OFFLINE_NOTICE)
        if self.scan:
            raise ValueError("Refreshing adapters…")
        if self.local_ip.missing or not self.local_ip.currentData():
            raise ValueError("Select an active adapter. Refresh if the address has changed.")
        link = live.Link(
            self.local_ip.currentData(),
            self.peer_ip.text().strip(),
            self.port.value(),
            self.control.value(),
        )
        preview = live.preview_live(settings, link, peer=role == "peer")
        check_path(link, self.local_ip.selected_device())
        valid = role == "peer" or live.valid_invitation(self.token.text().strip())
        if not valid:
            preview += "\nPaste a valid single-use invitation from the live peer."
        return preview, link, valid

    def endpoints(self, link):
        # This view describes the local operator. The v1 preview and saved evidence
        # always describe the iPerf3 client, including when this computer is the peer.
        settings = self.settings()
        other = "decoder" if settings.local == "encoder" else "encoder"
        if settings.iperf_direction == "upload":
            action = f"Sends from {settings.local} to {other}"
        else:
            action = f"Receives at {settings.local} from {other}"
        if link is None:
            return f"This computer (simulated client) · In memory, no adapter or iPerf3\n{action} (simulated peer)"
        role = self.role.currentData()
        remote = "client" if role == "peer" else "peer"
        return (
            f"This computer ({role}) · {socket.gethostname()} · "
            f"{self.local_ip.selected_device()} · {link.local_ip}\n"
            f"{action} ({remote}) · {link.peer_ip}"
        )

    def refresh(self):
        self.approve.setChecked(False)
        if self.starting or self.job:
            self.halt()
            return
        self.status.clear()
        self.results.hide()
        self.result = None
        self.route.clear()
        self.local_ip.setToolTip(self.local_ip.currentText())
        try:
            preview, link, valid = self.plan()
            self.review.setText(wrap_names(self.endpoints(link)))
            if link:
                self.route.setText(
                    "Address checked locally. Use one unambiguous route. "
                    "The physical path and peer are unverified."
                )
            self.preview.setText(preview)
            self.approve.setEnabled(valid)
        except (OSError, ValueError) as exc:
            self.review.setText("Check the AV setup")
            self.route.setText(str(exc))
            self.preview.setText(str(exc))
            self.approve.setEnabled(False)

    def _require_idle(self):
        endpoint = self.owner.controller.endpoint
        if self.owner.client.testing or (endpoint and endpoint.busy):
            raise ValueError("Wait for the Client or managed test to finish.")
        if self.owner.server.task is not None:
            raise ValueError("Stop the server and wait for it to finish first.")
        if held():
            raise ValueError(HELD_NOTICE)

    def begin(self):
        approved = self.approve.isChecked() and self.approve.isEnabled()
        if self.job or self.starting or not approved:
            return
        try:
            preview, link, valid = self.plan()
        except (OSError, ValueError):
            self.refresh()
            return
        if not valid or self.preview.text() != preview:
            self.refresh()
            return
        self.starting = True
        self.cancel.clear()
        role = self.role.currentData()
        device = self.local_ip.selected_device() if link else None
        settings, scenario = self.settings(), self.scenario.currentData()
        token = self.token.text().strip()
        self.clear_token()
        self.result = None
        self.results.hide()
        self.role.setEnabled(False)
        self.fields.setEnabled(False)
        self.approve.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.setFocus()
        self.reveal.emit(self.stop)
        self.status.setText("Starting simulation…" if link is None else "Checking iPerf3…")

        def run(emit, engine):
            options = dict(
                approved=approved,
                cancel=self.cancel,
                progress=lambda message: emit("progress", message),
            )
            if link is None:
                return av.simulate(settings, scenario, tick=0.07, **options)
            safety.require_live()
            if self.cancel.is_set():
                raise ValueError("Cancelled before pairing.")
            check_path(link, device)
            options["expected_device"] = device
            if role == "peer":
                return live.run_peer(
                    settings,
                    link,
                    engine,
                    invite=lambda value: emit("invite", value),
                    **options,
                )
            return live.run_client(settings, link, engine, token, **options)

        def launch(engine):
            try:
                if link is not None:
                    if (
                        self.cancel.is_set()
                        or self.owner.closing
                        or not self.approve.isChecked()
                    ):
                        raise ValueError("Cancelled before pairing.")
                    if not engine:
                        raise ValueError("Check iPerf3 in Settings.")
                    self._require_idle()
                self.job = Task(self).start(
                    lambda emit: run(emit, engine), self.finish, self.failed, self.progress
                )
                self.starting = False
            except (RuntimeError, ValueError, OSError) as exc:
                self.failed(str(exc))

        if link is None:
            launch(None)
            return
        try:
            safety.require_live()
            if self.owner is None or self.owner.closing:
                raise ValueError("Live testing requires the Flow window.")
            # Reserve this computer through capability checks, pairing and teardown.
            self.testing = True
            self._require_idle()
            self.owner.prepare_av_engine(self.cancel, launch, self.failed)
        except (RuntimeError, ValueError, OSError) as exc:
            self.failed(str(exc))

    def progress(self, event, message):
        if self.cancel.is_set() or not self.job:
            return
        if event == "invite":
            self.set_invite(message)
        else:
            self.status.setText(public_message(message))

    def clear_token(self):
        with QSignalBlocker(self.token):
            self.token.setText("")  # Drop undo history too.

    def set_invite(self, invitation=""):
        if self.copied_invite:
            clipboard = QApplication.clipboard()
            if clipboard.text() == self.invite.text():
                clipboard.clear()
            self.copied_invite = False
        self.invite.setText(invitation)
        self.pairing.setVisible(bool(invitation))
        if invitation:
            self.reveal.emit(self.pairing)

    def copy_invitation(self):
        if self.job and self.invite.text() and not self.cancel.is_set():
            QApplication.clipboard().setText(self.invite.text())
            self.copied_invite = True
            self.status.setText("Invitation copied. Share it privately.")

    def halt(self):
        self.cancel.set()
        self.approve.setChecked(False)
        self.clear_token()
        self.set_invite()
        self.stop.setEnabled(False)
        if self.starting or self.job:
            self.status.setText("Stopping AV test…")

    def ready(self):
        self.starting = self.testing = False
        if self.job:
            self.job.deleteLater()
            self.job = None
        self.set_invite()
        self.stop.setEnabled(False)
        self.role.setEnabled(True)
        self.fields.setEnabled(True)
        self.refresh()

    def failed(self, message):
        self.ready()
        self.status.setText(f"AV test ended. {public_message(message)}")

    def finish(self, result):
        try:
            reject_invitations(json.dumps(result, allow_nan=False))
            text = av.report(result)
            delivery = confirmation_line(result)
        except (KeyError, TypeError, IndexError, ValueError):
            self.failed("Cannot display incomplete or private evidence.")
            return
        self.ready()
        self.result = result
        self.keep.setEnabled(self.owner is not None)
        outcome = result["outcome"]
        verdict = result["profile_verdict"] if outcome == "completed" else outcome
        self.source = "Live beta" if result["source"] == "live" else "Simulated"
        self.status.setText(f"{self.source} · {outcome}")
        summary = (
            f"{result['target_mbps']} Mbps fits"
            if verdict == "fits"
            else verdict.replace("_", " ")
        )
        self.heading.setText(f"{self.source} · {summary}")
        if result["source"] == "live":
            delivery += "\nReport and JSON include both IP addresses. Share privately."
        self.delivery.setText(delivery)
        for widget, key in (
            (self.highest, "highest_clean_mbps"),
            (self.working, "recommended_mbps"),
        ):
            rate = result[key]
            widget.setText(f"{rate} Mbps" if rate is not None else "None")
        self.text.setPlainText(text)
        self.saved.hide()
        self.results.show()
        if self.isVisible():
            self.reveal.emit(self.results)
            # On a short screen centring the full report can crop its verdict.
            self.reveal.emit(self.heading)

    def feedback(self, message):
        self.saved.setText(message)
        self.saved.show()
        self.reveal.emit(self.saved)

    def copy_report(self):
        QApplication.clipboard().setText(self.text.toPlainText())
        self.feedback(f"{self.source} report copied.")

    def keep_result(self):
        if not self.result or not self.owner or not self.keep.isEnabled():
            return
        result = self.result
        self.keep.setEnabled(False)

        def saved():
            if self.result is result:
                self.feedback(f"{self.source} result kept in local AV History.")

        def failed(message):
            if self.result is result:
                self.keep.setEnabled(True)
                self.feedback(f"Cannot keep this AV result. {public_message(message)}")

        try:
            self.owner.history.keep_av(result, saved, failed)
        except ValueError as exc:
            failed(str(exc))

    def save_result(self):
        source = self.result["source"]
        path, _ = QFileDialog.getSaveFileName(
            self, f"Save {source} evidence", f"{source}-av.json", "JSON (*.json)"
        )
        if not path:
            return
        data = json.dumps(self.result, ensure_ascii=False, allow_nan=False, indent=2).encode()
        target = QSaveFile(path)
        if (
            not target.open(QIODevice.WriteOnly)
            or target.write(data) != len(data)
            or not target.commit()
        ):
            self.feedback(f"Could not save the AV result. {target.errorString()}")
        else:
            self.feedback(f"{self.source} JSON saved.")
