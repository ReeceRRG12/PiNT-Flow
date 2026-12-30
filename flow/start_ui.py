"""Task shortcuts and the controls that stay in reach while changing pages."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from .process import NOT_STOPPED, held, stop_held
from .widgets import Task, button, label, row

HELD_NOTICE = "iPerf3 from an earlier test may still be running. Choose Retry iPerf3 stop."


class _Symbol(QLabel):
    def __init__(self, lines):
        super().__init__()
        self.lines = lines
        self.setObjectName("eyebrow")
        self.setFixedSize(30, 28)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(self.palette().windowText(), 2)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        for line in self.lines:
            for start, end in zip(line, line[1:]):
                painter.drawLine(*start, *end)
        painter.end()


_LINK = [
    [(3, 8), (26, 8), (21, 3)],
    [(26, 8), (21, 13)],
    [(26, 20), (3, 20), (8, 15)],
    [(3, 20), (8, 25)],
]
_HOST = [
    [(3, 4), (26, 4), (26, 17), (3, 17), (3, 4)],
    [(8, 10), (11, 10)],
    [(15, 17), (15, 24)],
    [(5, 24), (24, 24)],
]
_AV = [[(2, 4), (27, 4), (27, 24), (2, 24), (2, 4)], [(11, 9), (19, 14), (11, 19), (11, 9)]]
_COMPARE = [
    [(3, 3), (3, 24), (27, 24)],
    [(9, 18), (9, 12)],
    [(16, 18), (16, 5)],
    [(23, 18), (23, 9)],
]


def _route(title, detail, lines, action):
    tile = button("", action, "route")
    tile.setAccessibleName(title)
    tile.setAccessibleDescription(detail)
    tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    box = QVBoxLayout(tile)
    box.setContentsMargins(17, 14, 17, 14)
    box.setSpacing(5)
    box.addLayout(row(_Symbol(lines), None, label("→", "subtitle")))
    box.addStretch()
    box.addWidget(label(title, "routeTitle"))
    box.addWidget(label(detail, "muted", True))
    for child in tile.findChildren(QLabel):
        child.setAttribute(Qt.WA_TransparentForMouseEvents)
        child.setTextInteractionFlags(Qt.NoTextInteraction)
    return tile


class Start(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.link = _route(
            "Test a link",
            "Measure upload and download.",
            _LINK,
            lambda: self.go(window.client_button, window.client.transport),
        )
        self.host = _route(
            "Host a test",
            "Accept a test from another device.",
            _HOST,
            lambda: self.go(window.server_button, window.server.transport),
        )
        self.av = _route(
            "Check an AV path",
            "Check video bitrate and headroom.",
            _AV,
            lambda: self.go(window.video_button, window.video.role),
        )
        self.compare = _route(
            "Compare results",
            "Review saved runs and AV files.",
            _COMPARE,
            lambda: self.go(window.history_button, window.history.tabs),
        )
        for i, tile in enumerate((self.link, self.host, self.av, self.compare)):
            layout.addWidget(tile, i // 2, i % 2)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)
        layout.setRowStretch(0, 2)
        layout.setRowStretch(1, 2)
        self.advanced = button("Advanced", self._advanced)
        layout.addLayout(
            row(
                self.advanced,
                label("Set a rate limit or choose iPerf3 profiles and options.", "muted", True),
            ),
            2,
            0,
            1,
            2,
        )
        layout.setRowStretch(3, 1)

    def go(self, destination, focus):
        destination.click()
        if focus.isEnabled():
            focus.setFocus()
            self.window.pages.currentWidget().ensureWidgetVisible(focus)

    def _advanced(self):
        client = self.window.client
        if client.setup.isEnabled():
            client.advance.setChecked(True)
        self.go(self.window.client_button, client.advance)


class Activity(QWidget):
    """Mirror the existing Stop actions, including while their page is scrolled away."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.link = button("Stop link test", window.client.stop.click)
        self.host = button("Stop server", window.server.stop.click)
        self.av = button("Stop AV", window.video.stop.click)
        self.group = button("Stop group", self._group)
        self.joined = button("Stop joined test", self._joined)
        self.update_stop = button("Cancel update", window.about.cancel.click)
        self.path = button("Checking path…", window.client_button.click)
        self.helper = button("Retry iPerf3 stop", self.retry)
        self.retrying = None
        for i, control in enumerate(
            (
                self.link,
                self.host,
                self.av,
                self.group,
                self.joined,
                self.update_stop,
                self.path,
                self.helper,
            )
        ):
            grid.addWidget(control, i // 3, i % 3)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sync)
        window.client.stop_changed.connect(self.sync)
        self.timer.start(200)
        self.sync()

    def _group(self):
        page = self.window.controller
        if page.controller:
            if self._running(page.controller) and self.group.text() == "Stop group":
                page.stop.click()
            else:
                self.window.controller_button.click()
                page.mode.setCurrentIndex(0)
                page.listen.setFocus()

    def retry(self):
        """Try again to stop an iPerf3 that outlived its test."""
        if self.retrying:
            return

        def finish(stopped):
            self.retrying.deleteLater()
            self.retrying = None
            if not self.window.closing:
                self.window.notice("iPerf3 has stopped." if stopped else NOT_STOPPED)
            self.sync()

        self.retrying = Task(self).start(
            lambda _: stop_held(), finish, lambda error: finish(False)
        )
        self.sync()

    def _joined(self):
        page = self.window.controller
        if page.endpoint:
            if page.endpoint.busy and self.joined.text() == "Stop joined test":
                page.cancel.click()
            else:
                self.window.controller_button.click()
                page.mode.setCurrentIndex(1)
                page.disconnect.setFocus()

    @staticmethod
    def _running(controller):
        job = getattr(controller, "job", None)
        return bool(job and job.is_alive())

    def sync(self):
        window = self.window
        if window.closing:
            return
        client, host, video = window.client, window.server, window.video
        page = window.controller
        active = client.timer.isActive() or client.testing
        av = bool(video.starting or video.job)
        server = host.task is not None
        update = not window.about.cancel.isHidden()
        checking = bool(client.check and client.check.thread.is_alive())
        self.path.setVisible(checking)
        self.link.setVisible(active)
        finished = client.cancel.finished
        if finished:
            self.link.setText(client.finishing_text)
        else:
            self.link.setText("Stopping link…" if client.cancel.is_set() else "Stop link test")
        self.link.setEnabled(
            client.stop.isEnabled() and not finished and not client.cancel.is_set()
        )
        self.host.setVisible(server)
        self.host.setEnabled(host.stop.isEnabled())
        self.host.setText(
            "Stopping server…"
            if not host.stop.isEnabled()
            else "Retry server stop"
            if host.retry_stop
            else "Stop server"
        )
        self.av.setVisible(av)
        self.av.setEnabled(video.stop.isEnabled())
        self.av.setText("Stop AV" if video.stop.isEnabled() else "Stopping AV…")
        self.group.setVisible(bool(page.controller))
        self.group.setText("Stop group" if self._running(page.controller) else "View session")
        self.joined.setVisible(bool(page.endpoint))
        self.joined.setText(
            "Cancelling join…"
            if page.disconnecting and page.job
            else "Stop joined test"
            if page.endpoint and page.endpoint.busy
            else "View join"
        )
        self.update_stop.setVisible(update)
        stuck = bool(self.retrying) or held()
        self.helper.setVisible(stuck)
        self.helper.setEnabled(not self.retrying)
        self.helper.setText("Stopping iPerf3…" if self.retrying else "Retry iPerf3 stop")
        self.setVisible(
            bool(
                active
                or server
                or av
                or page.controller
                or page.endpoint
                or update
                or checking
                or stuck
            )
        )
