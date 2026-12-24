"""Settings → About and user-controlled desktop updates."""

from pathlib import Path

from PySide6.QtCore import QByteArray, QSettings, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QDesktopServices,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QProgressBar,
    QTextEdit,
    QVBoxLayout,
)

from . import safety
from .brand import NAME, VERSION
from .updates import UpdateClient
from .widgets import button, label, mark, row

LAUNCH_KEY = "updates/checkOnLaunch"


class ReleaseNotes(QTextEdit):
    """Read-only Markdown without HTML, navigation or local or remote resources."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Release notes")
        self.setReadOnly(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        # Keep the general text-field stylesheet from shrinking the notes.
        self.setStyleSheet("QTextEdit { min-height: 160px; }")

    def loadResource(self, kind, url):
        return QByteArray()

    def display(self, notes):
        features = QTextDocument.MarkdownFeature
        self.document().setMarkdown(
            notes, features.MarkdownDialectGitHub | features.MarkdownNoHTML
        )
        # Keep headings and lists, but don't present inactive links as actions.
        cursor = self.textCursor()
        cursor.select(QTextCursor.Document)
        style = QTextCharFormat()
        style.setAnchor(False)
        style.setAnchorHref("")
        style.setFontUnderline(False)
        style.setForeground(QBrush())
        cursor.mergeCharFormat(style)
        block = QTextBlockFormat()
        block.setBottomMargin(6)
        cursor.mergeBlockFormat(block)
        self.moveCursor(QTextCursor.Start)


def downloads_folder():
    folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    if not folder or not Path(folder).is_dir():
        raise OSError("Your Downloads folder is unavailable.")
    return Path(folder)


class AboutPage(QFrame):
    available = Signal(str)  # Version for the status bar, or empty to clear it.

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.release = None
        self.saved = None
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(12)
        icon = label()
        icon.setPixmap(mark(60))
        identity = QVBoxLayout()
        identity.addWidget(label(NAME, "heading"))
        identity.addWidget(label(f"Version {VERSION}   ·   MIT licence", "muted"))
        layout.addLayout(row(icon, identity, None))
        layout.addWidget(
            label("Measure LAN speed between devices with PiNT Flow or iPerf3.", "", True)
        )
        layout.addSpacing(12)

        self.check = button("Check for updates", self.start_check, "primary")
        self.cancel = button("Cancel", self.stop)
        self.cancel.hide()
        # Allow the heading to wrap before the check button pushes off the page
        # with wider system fonts in the minimum-width Windows layout. Cancel goes on the
        # left so the second half of a double click on Check can't reach it.
        layout.addLayout(
            row(label("Software updates", "subtitle", True), None, self.cancel, self.check)
        )
        self.automatic = QCheckBox("Check for updates on launch")
        self.automatic.setChecked(settings.value(LAUNCH_KEY, "false", type=str) == "true")
        self.automatic.toggled.connect(self._save_preference)
        layout.addWidget(self.automatic)
        layout.addWidget(
            label(
                "Flow checks GitHub for stable releases. You choose when to download and install.",
                "muted",
                True,
            )
        )
        self.status = label("", "", True)
        layout.addWidget(self.status)
        self.notes = ReleaseNotes()
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Update download")
        self.progress.setTextVisible(False)
        self.dismiss = button("Not now", self._dismiss)
        self.download = button("Download update", self._download, "primary")
        self.open_folder = button("Open Downloads", self._open_folder)
        for widget in (
            self.notes,
            self.progress,
            self.dismiss,
            self.download,
            self.open_folder,
        ):
            widget.hide()
        layout.addWidget(self.notes, 1)
        layout.addWidget(self.progress)
        layout.addLayout(row(None, self.dismiss, self.download, self.open_folder))
        layout.addStretch()

        self.client = UpdateClient(self)
        self.client.checked.connect(self._checked)
        self.client.failed.connect(self._failed)
        self.client.progress.connect(self._progress)
        self.client.downloaded.connect(self._downloaded)
        self.launch = QTimer(self, singleShot=True)
        self.launch.timeout.connect(self.start_check)
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        if safety.OFFLINE_NOTICE:
            self.check.setEnabled(False)
            self.automatic.setEnabled(False)
            self.status.setText("Offline mode blocks update checks and downloads.")
        elif self.automatic.isChecked():
            self.launch.start(0)

    def _save_preference(self, enabled):
        if not enabled:
            self.launch.stop()
        # Qt keeps an object's first error for good, so an old one would undo every later save.
        settings = QSettings(self.settings.fileName(), self.settings.format())
        settings.setValue(LAUNCH_KEY, enabled)
        settings.sync()
        if settings.status() != QSettings.NoError:
            settings.setValue(LAUNCH_KEY, not enabled)
            self.automatic.blockSignals(True)
            self.automatic.setChecked(not enabled)
            self.automatic.blockSignals(False)
            self.status.setText(
                "Could not save the launch preference. Check folder permissions."
            )

    def showEvent(self, event):
        super().showEvent(event)
        self.available.emit("")

    def shutdown(self):
        self.launch.stop()
        self.client.cancel()

    def _busy(self, active):
        before = QApplication.focusWidget()
        buttons = (self.check, self.cancel, self.dismiss, self.download)
        self.check.setEnabled(not active and not safety.OFFLINE_NOTICE)
        self.cancel.setVisible(active)
        self.progress.setVisible(active and self.release is not None)
        self.dismiss.setVisible(not active and self.release is not None)
        self.download.setVisible(not active and self.release is not None)
        if before in buttons and not before.hasFocus():
            # Qt passes the focus on when a button goes, for example to the launch tick box.
            # A second press of Space would change that.
            self.status.setFocus()
        elif not active and self.status.hasFocus():
            self.check.setFocus()

    def _dismiss(self):
        self.available.emit("")
        self.release = self.saved = None
        self.notes.hide()
        self.open_folder.hide()
        self._busy(False)
        self.status.clear()

    def start_check(self):
        self.launch.stop()
        self._dismiss()
        self._busy(True)
        self.status.setText("Checking GitHub for a newer stable release…")
        self.client.check()

    def stop(self):
        self.client.cancel()
        self._busy(False)
        self.status.setText(
            "Download cancelled." if self.release else "Update check cancelled."
        )

    def _failed(self, message):
        self._busy(False)
        self.status.setText(message)

    def _checked(self, release):
        self.release = release
        self._busy(False)
        if release is None:
            self.status.setText(
                "PiNT Flow is up to date. No newer stable release is available."
            )
            return
        self.status.setText(
            f"PiNT Flow {release.version} is available   ·   {release.size / 1024**2:.1f} MiB\n"
            "Save to Downloads and install manually."
        )
        self.notes.display(release.notes)
        self.notes.show()
        if not self.isVisible():
            self.available.emit(release.version)

    def _download(self):
        try:
            folder = downloads_folder()
        except OSError as exc:
            self._failed(str(exc))
            return
        self._busy(True)
        self.progress.setRange(0, self.release.size)
        self._progress(0)
        self.client.download(self.release, folder)

    def _progress(self, received):
        self.progress.setValue(received)
        self.status.setText(
            f"Downloading PiNT Flow {self.release.version}   ·   "
            f"{100 * received // self.release.size}%"
        )

    def _downloaded(self, path):
        self._dismiss()
        self.saved = path
        self.status.setText(
            f"Download verified. Size and SHA-256 match the GitHub release.\n{path}\n\n"
            "Finish any active tests and quit PiNT Flow before installing manually."
        )
        self.open_folder.show()

    def _open_folder(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.saved.parent))):
            self.status.setText(
                f"Could not open Downloads. Find the verified file at\n{self.saved}"
            )
