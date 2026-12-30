"""Desktop shell. Nothing listens until the operator explicitly starts a role."""

import re
import socket
import sys

from PySide6.QtCore import QEvent, QEventLoop, QObject, QSettings, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .av_ui import VideoPath
from .brand import NAME, VERSION
from .client_ui import Client
from .controller_ui import ControllerPage
from .engine import bundled_path, discover
from .history_ui import History
from .model import Plan
from .native import NAME as NATIVE_NAME
from .network import interfaces
from .process import held
from .safety import OFFLINE_NOTICE
from .server_ui import ServerPage
from .start_ui import Activity, Start
from .storage import Store, home
from .update_ui import AboutPage
from .widgets import Task, button, label, mark, panel, row, spin, theme


class _PageScroll(QObject):
    """Scrolling moves the page. It never changes a setting that is under the pointer."""

    def eventFilter(self, _, event):
        if event.type() != QEvent.Wheel:
            return False
        # Ignored but handled, so Qt offers the same movement to the page behind.
        event.ignore()
        return True


def scroll_page(widget):
    page = QScrollArea()
    page.setWidgetResizable(True)
    page.setWidget(widget)
    scroll = _PageScroll(page)
    for kind in (QComboBox, QAbstractSpinBox):
        for box in widget.findChildren(kind):
            box.installEventFilter(scroll)
    return page


class Window(QMainWindow):
    def __init__(self, engine_path="", store=None):
        super().__init__()
        self.setWindowTitle(NAME)
        self.setWindowIcon(QIcon(mark(256)))
        self.resize(1140, 810)
        self.setMinimumSize(800, 540)
        self.store = store or Store()
        self.config = QSettings(str(home() / "preferences.ini"), QSettings.IniFormat)
        self.engine = None
        self.av_lookup = None
        self.closing = False
        self.pages = QStackedWidget()
        self.group = QButtonGroup(self)
        self.group.idClicked.connect(self.navigate)
        base = QWidget()
        base.setObjectName("base")
        self.setCentralWidget(base)
        outer = QHBoxLayout(base)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        side = QFrame()
        side.setFixedWidth(188)
        side.setObjectName("side")
        self.nav = nav = QVBoxLayout(side)
        nav.setContentsMargins(12, 16, 12, 12)
        nav.setSpacing(4)
        icon = label()
        icon.setPixmap(mark(44))
        nav.addLayout(row(icon, label(NAME, "brand"), None))
        nav.addSpacing(12)
        nav.addWidget(label("WORKSPACE", "eyebrow"))
        nav.addSpacing(4)
        outer.addWidget(side)
        body = QVBoxLayout()
        body.setContentsMargins(20, 16, 20, 10)
        body.setSpacing(12)
        self.title = label("Start", "heading")
        self.health = label("Offline" if OFFLINE_NOTICE else "iPerf3 optional", "muted")
        self.health.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        body.addLayout(row(self.title, None, self.health))
        if OFFLINE_NOTICE:
            body.addWidget(label(OFFLINE_NOTICE, "muted", True))
        body.addWidget(self.pages)
        outer.addLayout(body, 1)
        self.client = Client(self)
        self.server = ServerPage(self)
        self.client_button = self.add("Client", self.client)
        self.server_button = self.add("Server", self.server)
        self.controller = ControllerPage(self)
        self.controller_button = self.add("Controller", self.controller)
        self.history = History(self)
        history_page = scroll_page(self.history)
        self.history.av.watch_viewport(history_page.viewport())
        self.history_button = self.add("History", history_page, scroll=False)
        self.history.av.review_requested.connect(self.reveal_comparison, Qt.QueuedConnection)
        self.video = VideoPath(self)
        video_page = scroll_page(self.video)
        self.video.reveal.connect(video_page.ensureWidgetVisible, Qt.QueuedConnection)
        self.video_button = self.add("AV video path", video_page, scroll=False)
        nav.addStretch()
        nav.addWidget(label("SYSTEM", "eyebrow"))
        self.add("Interfaces", self.adapters())
        self.settings_tabs = QTabWidget()
        self.settings_tabs.addTab(scroll_page(self.settings(engine_path)), "General")
        self.about = AboutPage(self.config)
        self.about_page = scroll_page(self.about)
        self.settings_tabs.addTab(self.about_page, "About")
        self.settings_button = self.add("Settings", self.settings_tabs, scroll=False)
        self.start = Start(self)
        self.start_button = self.add("Start", self.start)
        nav.insertWidget(nav.indexOf(self.client_button), self.start_button)
        self.activity = Activity(self)
        body.insertWidget(body.indexOf(self.pages), self.activity)
        self.start_button.click()
        self.start.link.setFocus()
        self.home_key = QShortcut(QKeySequence("Alt+Home"), self)
        self.home_key.activated.connect(self.show_start)
        self.start_button.setToolTip("Start (Alt+Home)")
        self.update_notice = button("", self.show_update)
        self.update_notice.hide()
        self.statusBar().addPermanentWidget(self.update_notice)
        self.about.available.connect(self.update_available)
        self.statusBar().addPermanentWidget(label(f"{NAME}  {VERSION}   ", "muted"))
        self.notice(f"Local host   {socket.gethostname()}")

    def add(self, name, widget, *, scroll=True):
        b = button(name, lambda: None, "nav")
        b.setCheckable(True)
        self.nav.addWidget(b)
        self.group.addButton(b, self.pages.addWidget(scroll_page(widget) if scroll else widget))
        return b

    def update_available(self, version):
        self.update_notice.setText(f"View update   ·   {version}")
        self.update_notice.setVisible(bool(version))

    def show_update(self):
        self.settings_button.click()
        self.settings_tabs.setCurrentWidget(self.about_page)
        self.about_page.verticalScrollBar().setValue(0)

    def show_start(self):
        self.start_button.click()
        self.start.link.setFocus()

    def reveal_comparison(self):
        av = self.history.av
        if av.details.hasFocus() and av.isVisible():
            # A table's input cursor may cover just one cell on a compact screen.
            # Reveal the assessment before its figures, even after a two-file open.
            anchor = av.baseline_name if av.baseline else av.summary
            bar = self.pages.currentWidget().verticalScrollBar()
            bar.setValue(av.y() + anchor.y())

    def navigate(self, i):
        self.pages.setCurrentIndex(i)
        self.title.setText(self.group.button(i).text())
        self.activity.sync()
        if self.group.button(i) is not self.history_button:
            self.history.playback.stop()

        if self.group.button(i) is self.history_button:
            self.history.refresh()

    def saved(self):
        """A test has added a result. Show it if the user is looking at History."""
        if self.group.button(self.pages.currentIndex()) is self.history_button:
            self.history.catch_up()

    def reuse(self, r):
        if not self.client.setup.isEnabled():
            self.notice("Finish the active test before loading settings.")
            return
        try:
            if set(r["config"]) != set(Plan.__dataclass_fields__):
                raise ValueError("Incomplete settings. Review this report without replay.")
            p = Plan(**r["config"])
            p.validate()
            if r.get("source") == "simulated" or r.get("redacted"):
                raise ValueError("Simulated and redacted runs are for review only.")
            engine = r.get("engine") or ""
            use_native = engine == NATIVE_NAME
            # Standalone iPerf3 records retain its version line. Desktop 1.8
            # records only the numeric version of its stock engine.
            if not (
                use_native
                or re.match(r"^iperf3?\s+3\.\d+", engine, re.IGNORECASE)
                or (
                    r.get("app") == "PiNT Desktop" and re.fullmatch(r"3\.\d+(?:\.\d+)?", engine)
                )
            ):
                raise ValueError("Unknown measurement engine. Review this run without replay.")
            if use_native != self.client.is_native:
                name = (
                    ("LAN speed test" if p.rate == 0 else "Limited test")
                    if use_native
                    else "iPerf3"
                )
                raise ValueError(f"Select {name} in Client before reusing these settings.")
            self.client_button.click()
            device = r.get("path", {}).get("interface") if p.bind else None
            self.client.load(p, r.get("profile"), device=device)
            if not use_native:
                self.client.advance.setChecked(True)
                self.client.code.setText(r.get("beacon_code", ""))
                self.client.label_input.setText(r.get("label", ""))
                self.client.notes.clear()
            self.notice("Settings copied. Check the authorised destination before Start.")
        except (ValueError, TypeError) as exc:
            self.notice(str(exc))

    def notice(self, text):
        self.statusBar().showMessage(text)

    def adapters(self):
        w, layout = panel()
        info = QPlainTextEdit()
        info.setReadOnly(True)

        def refresh():
            lines = []
            for i in interfaces():
                lines.append(
                    f"{i['name']}  ·  {i['kind']}  ·  {'Up' if i['up'] else 'Down'}  ·  Index {i['index']}  ·  MTU {i['mtu'] or 'unknown'}"
                )
                lines.append("    " + (", ".join(i["addresses"]) or "No assigned address"))
                if i.get("speed_mbps"):
                    lines.append(f"    Ethernet line rate {i['speed_mbps']} Mbps")
                if i.get("phy_mbps"):
                    lines.append(f"    Wi-Fi PHY {i['phy_mbps']} Mbps")
                if i.get("wifi"):
                    lines.append(
                        "    " + "  ·  ".join(f"{k} {v}" for k, v in i["wifi"].items())
                    )
                lines.append("")
            info.setPlainText("\n".join(lines))

        name = label(socket.gethostname(), "subtitle")
        # A very long name is cut short here so that it can't widen the page. The status bar
        # shows all of it.
        name.setMinimumWidth(1)
        layout.addLayout(row(name, None, button("Refresh", refresh)))
        layout.addWidget(
            label(
                "Line and PHY rates are distinct from measured goodput. Wi-Fi details depend on permissions.",
                "muted",
                True,
            )
        )
        layout.addWidget(info)
        refresh()
        return w

    def settings(self, path):
        w, layout = panel()
        self.engine_note = label(
            OFFLINE_NOTICE or "iPerf3 has not been checked.", "muted", True
        )
        self.file = QLineEdit(path or self.config.value("engine", ""))
        self.file.setAccessibleName("Custom iPerf3 executable")
        self.file.textChanged.connect(self._revoke_av)

        def browse():
            f, _ = QFileDialog.getOpenFileName(self, "Choose trusted local iPerf3")
            if f:
                self.file.setText(f)
                self.load_engine(True)

        def use_bundled():
            self.file.clear()
            self.load_engine(True)

        heading = label("Optional iPerf3 engine", "subtitle")
        if bundled_path():
            bundled = button("Use bundled iPerf3", use_bundled)
            bundled.setEnabled(not OFFLINE_NOTICE)
            layout.addLayout(row(heading, None, bundled))
            self.file.setPlaceholderText("Bundled iPerf3")
            hint = "Flow includes iPerf3. Leave this field blank to use it."
        else:
            layout.addWidget(heading)
            hint = "Leave this field blank to check system locations."
        layout.addWidget(
            label(
                f"{NATIVE_NAME} works independently. {hint} Only select an executable you trust. "
                "Checking it or starting iPerf3 runs its version and help commands.",
                "muted",
                True,
            )
        )
        browse_button = button("Browse…", browse)
        check = button("Check and use", lambda: self.load_engine(True), "primary")
        for widget in (self.file, browse_button, check):
            widget.setEnabled(not OFFLINE_NOTICE)
        layout.addLayout(row(self.file, browse_button, check))
        layout.addWidget(self.engine_note)
        light = QCheckBox("Light appearance")
        light.setChecked(self.config.value("light", False, type=bool))

        def apply(value):
            self.setStyleSheet(theme(value))
            self.client.chart.set_light(value)
            self.history.chart.set_light(value)
            self.config.setValue("light", value)

        light.toggled.connect(apply)
        self.setStyleSheet(theme(light.isChecked()))
        self.client.chart.set_light(light.isChecked())
        self.history.chart.set_light(light.isChecked())
        layout.addWidget(light)
        layout.addWidget(
            label(
                "Motion is reduced by default. Windows engine execution is experimental.",
                "muted",
                True,
            )
        )
        layout.addWidget(label("Local evidence", "subtitle"))
        retain = spin(0, 50, self.store.retention(), " runs")

        def prune():
            count = retain.value()
            try:
                if (
                    count < self.store.retention()
                    and QMessageBox.question(
                        self,
                        "Reduce raw retention",
                        "Permanently discard older raw captures? Summaries will remain.",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    != QMessageBox.Yes
                ):
                    return
                self.store.retention(count)
            except ValueError as exc:
                self.notice(f"Raw capture limit not changed. {exc}")
                return
            self.notice("Raw capture limit saved.")

        layout.addLayout(
            row(label("Keep raw output for the latest"), retain, button("Apply", prune), None)
        )
        layout.addWidget(
            label(
                f"Raw limit 64 MiB. Use zero to disable and purge raw captures. Local archive   {self.store.path}",
                "muted",
                True,
            )
        )
        layout.addStretch()
        self.settings_box = layout
        return w

    def _revoke_av(self):
        if self.video.role.currentData() == "simulation":
            return
        if self.video.starting:
            self.video.halt()
        elif not self.video.testing:
            self.video.approve.setChecked(False)

    def prepare_av_engine(self, cancel, ready, failed):
        """Keep Stop and navigation responsive while checking a new engine."""
        if OFFLINE_NOTICE:
            failed(OFFLINE_NOTICE)
            return
        if self.engine is not None:
            ready(self.engine)
            return
        self._lookup_av_engine(cancel, ready, failed)

    def _lookup_av_engine(self, cancel, ready, failed):
        path = self.file.text().strip()

        def finish(engine, error=""):
            self.av_lookup.deleteLater()
            self.av_lookup = None
            if self.closing or cancel.is_set() or path != self.file.text().strip():
                failed("Cancelled before pairing.")
            elif error or engine is None:
                failed(error or "Check iPerf3 in Settings.")
            else:
                self._show_engine(engine, path)
                ready(engine)

        self.av_lookup = Task(self).start(
            lambda _: discover(path, cancel=cancel), finish, lambda error: finish(None, error)
        )

    def stock_engine(self):
        if OFFLINE_NOTICE:
            return None
        if self.engine is None:
            self.load_engine()
        return self.engine

    def _discover(self, path):
        """Keep drawing the window while iPerf3 answers. A broken file can take seconds."""
        answer = []
        waiting = QEventLoop()

        def finish(engine, error=""):
            answer.extend((engine, error))
            waiting.quit()

        before, checking = self.statusBar().currentMessage(), "Checking iPerf3…"
        self.notice(checking)
        task = Task(self).start(
            lambda _: discover(path), finish, lambda error: finish(None, error or "No answer.")
        )
        waiting.exec(QEventLoop.ExcludeUserInputEvents)
        task.deleteLater()
        if self.statusBar().currentMessage() == checking:
            self.notice(before)
        engine, error = answer or (None, "The iPerf3 check was interrupted.")
        if error:
            raise ValueError(error)
        return engine

    def load_engine(self, save=False):
        if save:
            self._revoke_av()
        if OFFLINE_NOTICE:
            self.notice(OFFLINE_NOTICE)
            return
        path = self.file.text().strip()
        try:
            self._show_engine(self._discover(path), path)
            if save:
                self.config.setValue("engine", path)
        except ValueError as e:
            self.engine = None
            self.health.setText("iPerf3 unavailable  ·  Open Settings")
            self.engine_note.setText(str(e))
            self.client.preview()

    def _show_engine(self, engine, path):
        self.engine = engine
        source = "Custom" if path else "Bundled" if bundled_path() else "System"
        version = engine.version.split(" (")[0]
        self.health.setText(f"{version}  ·  {source}  ·  Ready")
        self.engine_note.setText(
            engine.path + "\n" + engine.version + "\n" + "  ".join(sorted(engine.flags))
        )
        self.client.preview()

    def closeEvent(self, event):
        if not self.closing:
            self.closing = True
            if self.server.task is not None:
                # Keep shutdown errors and the server retry action reachable.
                self.server_button.click()
                self.home_key.setEnabled(False)
                self.update_notice.setEnabled(False)
                self.activity.hide()
                for navigation_button in self.group.buttons():
                    navigation_button.setEnabled(False)
                self.server.stop.setFocus()
            else:
                self.setEnabled(False)
            self.about.shutdown()
            self.client.cancel.set()
            self.video.halt()
            self.server.shutdown()
            self.controller.shutdown()
        if self.server.task is not None:
            # The server requests close again once teardown is confirmed.
            event.ignore()
            return
        endpoint = self.controller.endpoint
        testing = (endpoint and endpoint.busy) or any(
            job and job.thread.is_alive()
            for job in (self.client.job, self.video.job, self.controller.job)
        )
        history = self.history.job or self.history.av.busy
        if testing or history or self.av_lookup:
            self.notice(
                "Stopping the AV test…"
                if self.video.job
                else "Waiting for History to finish…"
                if history and not testing
                else "Waiting for the test to finish saving…"
            )
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        if held():
            # iPerf3 would outlive Flow and could keep sending.
            self.activity.retry()
            self.notice("iPerf3 has not stopped yet. Flow will close when it does.")
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        event.accept()


def main():
    import argparse

    parser = argparse.ArgumentParser(prog=NAME)
    parser.add_argument("--engine", default="", help="Absolute path to a trusted local iPerf3")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    folder = ""
    try:
        folder = home()
        store = Store(folder)
    except (OSError, RuntimeError, ValueError) as exc:
        QMessageBox.critical(
            None,
            NAME,
            f"PiNT Flow couldn't open your test history.\n\n{exc}\n\nFolder: {folder}\n\n"
            "Nothing was deleted. Check that you can write to the folder and that no other "
            "program is using it. If the history file is damaged, move it somewhere else and "
            "open Flow again to start a new one.",
        )
        return 1
    window = Window(args.engine, store)
    window.show()
    return app.exec()
