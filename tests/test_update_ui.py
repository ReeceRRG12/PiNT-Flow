"""Isolated About widget with an in-memory stand-in for every GitHub request."""

# Reply fixture adapted from PiNT Terminal tests/test_updates.py.
# Copyright (c) 2026 ReeceRRG12. MIT licence, see LICENSE.

import hashlib
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, QSettings, Qt, QUrl, Signal
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget, QWidget

from flow import safety, update_storage, update_ui, updates
from flow.brand import VERSION
from flow.desktop import scroll_page
from flow.releases import LATEST, MAX_METADATA, parse_release
from flow.update_ui import LAUNCH_KEY, AboutPage
from flow.widgets import theme

DATA = b"synthetic inert bytes"
FILENAME = "PiNT-Flow-99.0-macOS-arm64.dmg"
URL = f"https://github.com/ReeceRRG12/PiNT-Flow/releases/download/v99.0/{FILENAME}"
ASSET = "https://release-assets.githubusercontent.com/github-production-release-asset/1503358247/data?sig=test"
NOTES = "### Notes\n<img src='file:///private/example'>\n[link](https://example.org)"
METADATA = json.dumps(
    {
        "tag_name": "v99.0",
        "draft": False,
        "prerelease": False,
        "body": NOTES,
        "assets": [
            {
                "name": FILENAME,
                "size": len(DATA),
                "state": "uploaded",
                "browser_download_url": URL,
                "digest": "sha256:" + hashlib.sha256(DATA).hexdigest(),
            }
        ],
    }
).encode()


class Reply(QObject):
    """Emit the same readyRead/finished sequence as a Qt network reply."""

    readyRead = Signal()
    finished = Signal()

    def __init__(self, request, parent):
        super().__init__(parent)
        self.request = request
        self.status = 200
        self.target = None
        self.failure = QNetworkReply.NetworkError.NoError
        self.body = b""
        self.done = self.aborted = False

    def url(self):
        return self.request.url()

    def attribute(self, key):
        return (
            self.status
            if key == QNetworkRequest.Attribute.HttpStatusCodeAttribute
            else self.target
        )

    def error(self):
        return self.failure

    def setReadBufferSize(self, size):
        assert 0 < size <= 1024 * 1024

    def readAll(self):
        body, self.body = self.body, b""
        return body

    def bytesAvailable(self):
        return len(self.body)

    def send(self, data):
        self.body = data
        self.readyRead.emit()

    def isFinished(self):
        return self.done

    def finish(self, body=b"", *, target=None, offline=False):
        self.body = body
        if target is not None:
            self.status, self.target = 302, QUrl(target)
        if offline:
            self.failure = QNetworkReply.NetworkError.HostNotFoundError
        self.done = True
        self.finished.emit()

    def abort(self):
        self.aborted = True
        self.finish(offline=True)


@pytest.fixture
def ui(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    replies = []
    pages = []
    notices = []
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    class Network(QObject):
        def get(self, request):
            assert request.url().scheme() == "https"
            policy = request.attribute(QNetworkRequest.Attribute.RedirectPolicyAttribute)
            assert policy == QNetworkRequest.RedirectPolicy.ManualRedirectPolicy
            assert 0 < request.transferTimeout() <= 30000
            reply = Reply(request, self)
            replies.append(reply)
            return reply

    def make_page():
        config = QSettings(str(tmp_path / "preferences.ini"), QSettings.IniFormat)
        page = AboutPage(config)
        page.available.connect(notices.append)
        pages.append(page)
        return page

    monkeypatch.setattr(updates, "QNetworkAccessManager", Network)
    monkeypatch.setattr(updates, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        updates, "QSysInfo", SimpleNamespace(buildCpuArchitecture=lambda: "arm64")
    )
    monkeypatch.setattr(update_ui, "downloads_folder", lambda: downloads)
    monkeypatch.setattr(update_storage, "_mark_download", lambda path: None)
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", "")
    yield SimpleNamespace(
        app=app, replies=replies, pages=pages, notices=notices, folder=downloads, new=make_page
    )
    for page in pages:
        page.shutdown()
        page.deleteLater()
    app.processEvents()


def test_settings_opt_in_and_relaunch(ui):
    page = ui.new()
    assert any(f"Version {VERSION}" in label.text() for label in page.findChildren(QLabel))
    assert not page.automatic.isChecked() and not page.settings.contains(LAUNCH_KEY)
    page.settings.setValue("engine", "other setting")
    page.automatic.click()
    ui.app.processEvents()
    assert not ui.replies and page.client.network is None
    reopened = ui.new()
    assert reopened.automatic.isChecked() and not ui.replies
    ui.app.processEvents()
    assert len(ui.replies) == 1 and ui.replies[0].url() == QUrl(LATEST)
    ui.replies[0].finish(METADATA)
    assert ui.notices[-1] == "99.0" and not reopened.isVisible()
    reopened.show()
    assert ui.notices[-1] == "" and reopened.download.isVisible()
    reopened.dismiss.click()
    assert reopened.release is None and not reopened.download.isVisible()
    reopened.automatic.click()
    fresh = ui.new()
    ui.app.processEvents()
    assert not fresh.automatic.isChecked() and fresh.client.network is None
    assert fresh.settings.value("engine") == "other setting" and len(ui.replies) == 1


@pytest.mark.parametrize(("width", "height", "light"), [(546, 390, True), (880, 694, False)])
def test_about_tab_grows_without_clipping_release_notes(ui, width, height, light):
    tabs = QTabWidget()
    tabs.setStyleSheet(theme(light))
    tabs.addTab(QWidget(), "General")
    page = ui.new()
    scroll = scroll_page(page)
    tabs.addTab(scroll, "About")
    tabs.setCurrentWidget(scroll)
    tabs.resize(width, height)
    tabs.show()
    try:
        page.check.click()
        ui.replies[0].finish(METADATA)
        ui.app.processEvents()
        assert not scroll.horizontalScrollBar().maximum(), [
            page.layout().itemAt(i).minimumSize() for i in range(page.layout().count())
        ]
        assert page.notes.height() >= 160
        assert page.download.geometry().bottom() < page.height()
        if width == 546:
            assert scroll.verticalScrollBar().maximum() > 0
    finally:
        page.setParent(None)
        tabs.close()


def test_malformed_preference_never_opts_in(ui):
    ui.new().settings.setValue(LAUNCH_KEY, "invalid")
    page = ui.new()
    ui.app.processEvents()
    assert not page.automatic.isChecked() and not ui.replies


def test_preference_write_failure(ui, monkeypatch):
    page = ui.new()
    path = page.settings.fileName()
    failing = [True]

    class Settings(QSettings):
        def status(self):
            return QSettings.AccessError if failing else super().status()

    monkeypatch.setattr(update_ui, "QSettings", Settings)
    page.automatic.click()
    assert not page.automatic.isChecked() and "Could not save" in page.status.text()
    # Qt keeps an object's first error. Later saves must not fail because of it.
    failing.clear()
    monkeypatch.setattr(page.settings, "status", lambda: QSettings.AccessError)
    for wanted in (True, False):
        page.automatic.click()
        assert page.automatic.isChecked() == wanted
        saved = QSettings(path, QSettings.IniFormat).value(LAUNCH_KEY, type=str)
        assert saved == str(wanted).lower() == page.settings.value(LAUNCH_KEY, type=str)


def test_double_click_on_check_does_not_cancel_it(ui):
    page = ui.new()
    page.resize(700, 500)
    page.show()
    ui.app.processEvents()
    before = page.check.geometry()
    page.check.click()
    ui.app.processEvents()
    # The second click of a double click lands in the same place.
    assert page.check.geometry() == before and not page.check.isEnabled()
    assert page.cancel.isVisible() and not page.cancel.geometry().intersects(before)
    page.cancel.click()
    ui.app.processEvents()
    assert page.check.geometry() == before and page.check.isEnabled()
    assert not page.cancel.isVisible() and "cancelled" in page.status.text()


def test_second_press_of_space_changes_nothing(ui):
    page = ui.new()
    page.show()
    page.activateWindow()
    ui.app.processEvents()
    page.check.setFocus()

    def press_twice():
        for _ in range(2):
            QTest.keyClick(ui.app.focusWidget(), Qt.Key_Space)
        assert not page.automatic.isChecked()

    press_twice()
    assert len(ui.replies) == 1 and page.cancel.isVisible()
    ui.replies[0].finish(METADATA.replace(b"v99.0", b"v0.1"))
    assert page.check.hasFocus() and "up to date" in page.status.text()
    page.check.click()
    page.cancel.setFocus()
    press_twice()
    assert len(ui.replies) == 2 and "cancelled" in page.status.text()
    page.check.click()
    ui.replies[2].finish(METADATA)
    page.dismiss.setFocus()
    press_twice()
    assert len(ui.replies) == 3 and page.release is None


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (404, "did not return"),
        (500, "did not return"),
        (503, "did not return"),
        (403, "denied or limited"),
        (None, "Check your connection"),
        (200, "Check your connection"),
    ],
)
def test_server_errors_are_not_blamed_on_the_connection(ui, status, text):
    page = ui.new()
    page.check.click()
    ui.replies[0].status = status
    ui.replies[0].finish(offline=True)  # Qt sets an error for every status from 400.
    assert text in page.status.text() and page.check.isEnabled()


def test_offline_supersedes_preference_and_blocks_client(ui, monkeypatch):
    ui.new().automatic.click()
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    page = ui.new()
    ui.app.processEvents()
    assert page.automatic.isChecked() and not page.automatic.isEnabled()
    assert not page.check.isEnabled() and "Offline mode" in page.status.text()
    page.client.check()
    page.client.download(parse_release(METADATA, "darwin", "arm64"), ui.folder)
    assert page.client.network is None and not page.client.deadline.isActive()
    assert not ui.replies and not list(ui.folder.iterdir())


@pytest.mark.parametrize("result", ["current", "offline", "timeout", "invalid", "limited"])
def test_launch_checks_are_quiet_unless_newer(ui, result):
    ui.new().automatic.click()
    page = ui.new()
    ui.app.processEvents()
    (reply,) = ui.replies
    if result == "timeout":
        page.client.deadline.timeout.emit()
        assert reply.aborted
    elif result == "limited":
        reply.status = 429
        reply.finish()
    elif result == "invalid":
        reply.finish(b"<html>")
    else:
        reply.finish(METADATA.replace(b"v99.0", b"v0.1"), offline=result == "offline")
    assert not any(ui.notices) and not page.isVisible() and page.release is None
    assert not page.client.deadline.isActive()
    assert ("up to date" in page.status.text()) == (result == "current")


def test_manual_check_download_and_show_folder(ui, monkeypatch):
    reveal = Mock(return_value=True)
    monkeypatch.setattr(update_ui, "QDesktopServices", SimpleNamespace(openUrl=reveal))
    page = ui.new()
    page.show()
    page.check.click()
    ui.replies[0].finish(offline=True)
    assert "connection" in page.status.text() and page.check.isVisible()
    page.check.click()
    ui.replies[1].send(METADATA[:14])
    ui.replies[1].finish(METADATA[14:])
    assert page.notes.isReadOnly() and page.notes.isVisible()
    assert "Notes" in page.notes.toPlainText() and "<img" in page.notes.toPlainText()
    assert not page.notes.loadResource(2, QUrl("file:///private/example"))
    assert "href=" not in page.notes.document().toHtml()
    assert not page.notes.textInteractionFlags() & (
        Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard
    )
    assert "99.0" in page.status.text() and len(ui.replies) == 2
    assert not page.automatic.isChecked() and not any(ui.notices)
    page.download.click()
    assert ui.replies[2].url().toString() == URL
    ui.replies[2].finish(b"redirect", target=ASSET)
    assert ui.replies[3].url().toString() == ASSET
    ui.replies[3].send(DATA[:3])
    assert page.progress.value() == 3 and page.cancel.isVisible()
    assert not (ui.folder / FILENAME).exists()
    ui.replies[3].finish(DATA[3:])
    assert page.saved == ui.folder / FILENAME and page.saved.read_bytes() == DATA
    assert "verified" in page.status.text() and "manually" in page.status.text()
    assert not reveal.called and page.open_folder.isVisible()
    page.open_folder.click()
    reveal.assert_called_once_with(QUrl.fromLocalFile(str(ui.folder)))


@pytest.mark.parametrize("stop", ["cancel", "shutdown", "timeout", "oversize", "wrong_digest"])
def test_interrupted_or_failed_download(ui, stop):
    page = ui.new()
    page.check.click()
    ui.replies[0].finish(METADATA)
    page.download.click()
    reply = ui.replies[1]
    reply.send(DATA[:3])
    if stop == "cancel":
        page.cancel.click()
    elif stop == "shutdown":
        page.shutdown()
    elif stop == "timeout":
        page.client.deadline.timeout.emit()
    elif stop == "oversize":
        reply.send(DATA)
    else:
        reply.finish(DATA[3:].upper())
    assert reply.aborted or stop == "wrong_digest"
    assert page.saved is None and not list(ui.folder.iterdir())
    assert not page.client.deadline.isActive() and page.client.staged is None
    if stop != "shutdown":
        assert not page.download.isHidden() and page.cancel.isHidden()


@pytest.mark.parametrize(
    "target",
    [
        ASSET.replace("https:", "http:"),
        ASSET.replace("1503358247", "42"),
        ASSET.replace("githubusercontent.com", "githubusercontent.com.example.org"),
        ASSET.replace("://", "://bad@"),
        ASSET + "#fragment",
    ],
)
def test_reject_unexpected_redirects(ui, target):
    page = ui.new()
    page.check.click()
    ui.replies[0].finish(METADATA)
    page.download.click()
    ui.replies[1].finish(target=target)
    assert "redirect" in page.status.text() and len(ui.replies) == 2
    assert not list(ui.folder.iterdir())


def test_no_redirect_for_metadata_no_repeat_redirect_for_download(ui):
    page = ui.new()
    page.check.click()
    ui.replies[0].finish(target=ASSET)
    assert "redirect" in page.status.text() and len(ui.replies) == 1
    page.check.click()
    ui.replies[1].finish(METADATA)
    page.download.click()
    ui.replies[2].finish(target=ASSET)
    ui.replies[3].finish(target=ASSET)
    assert "redirect" in page.status.text() and len(ui.replies) == 4
    assert not list(ui.folder.iterdir())


def test_stop_on_excessive_metadata(ui):
    page = ui.new()
    page.check.click()
    ui.replies[0].send(b" " * MAX_METADATA)
    ui.replies[0].send(b"!")
    assert ui.replies[0].aborted and "too large" in page.status.text()
    assert not page.client.metadata and not page.client.deadline.isActive()
