"""Asynchronous release checks and explicit downloads for the Flow desktop."""

# Adapted from PiNT Terminal pint_terminal/updates.py.
# Copyright (c) 2026 ReeceRRG12. MIT licence, see LICENSE.

import sys
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QObject, QSysInfo, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import safety
from .releases import LATEST, MAX_METADATA, Release, parse_release
from .update_storage import StagedDownload

_STATUS = QNetworkRequest.Attribute.HttpStatusCodeAttribute


def _asset_redirect(target):
    # GitHub signs a temporary asset URL containing the numeric PiNT-Flow repo ID.
    return (
        isinstance(target, QUrl)
        and target.isValid()
        and target.scheme() == "https"
        and target.authority() == "release-assets.githubusercontent.com"
        and target.path().startswith("/github-production-release-asset/1503358247/")
        and not target.hasFragment()
    )


class UpdateClient(QObject):
    checked = Signal(object)  # Release or None
    progress = Signal(int)
    downloaded = Signal(object)  # verified Path
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        # No network manager until a permitted check actually starts.
        self.network = None
        self.reply = None
        self.staged = None
        self.metadata = bytearray()
        self.deadline = QTimer(self, singleShot=True)
        self.deadline.timeout.connect(self._timeout)

    def check(self):
        self.cancel()
        self.deadline.start(15000)
        self._request(QUrl(LATEST))

    def download(self, release: Release, directory: Path):
        self.cancel()
        try:
            safety.require_live()
            self.staged = StagedDownload(
                directory, release.filename, release.size, release.sha256
            )
        except (ValueError, OSError) as exc:
            self._fail(str(exc))
            return
        self.deadline.start(10 * 60 * 1000)
        self._request(QUrl(release.url))

    def _request(self, url):
        if safety.OFFLINE_NOTICE:
            self._fail("Updates are unavailable in offline mode.")
            return
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        request = QNetworkRequest(url)
        request.setTransferTimeout(30000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setRawHeader(b"User-Agent", b"PiNT-Flow")
        request.setRawHeader(b"Accept-Encoding", b"identity")
        request.setRawHeader(
            b"Accept",
            b"application/octet-stream" if self.staged else b"application/vnd.github+json",
        )
        self.reply = self.network.get(request)
        self.reply.setReadBufferSize(256 * 1024)
        self.reply.readyRead.connect(self._read)
        self.reply.finished.connect(self._finished)

    def cancel(self):
        self.deadline.stop()
        self.metadata.clear()
        reply, self.reply = self.reply, None
        if reply is not None:
            # abort() can emit finished synchronously.
            if not reply.isFinished():
                reply.abort()
            reply.deleteLater()
        staged, self.staged = self.staged, None
        if staged is not None:
            with suppress(OSError):
                staged.cancel()

    def _fail(self, reason):
        self.cancel()
        self.failed.emit(reason)

    def _timeout(self):
        self._fail("The GitHub request timed out. Try again later.")

    def _read(self):
        reply = self.reply
        if reply is None or self.sender() != reply:
            return
        data = bytes(reply.readAll())
        if reply.attribute(_STATUS) != 200:
            return  # Discard redirect and error bodies.
        if self.staged is None:
            if len(self.metadata) + len(data) > MAX_METADATA:
                self._fail("The GitHub release response is too large.")
                return
            self.metadata.extend(data)
        else:
            try:
                self.staged.write(data)
            except (ValueError, OSError) as exc:
                self._fail(str(exc))
                return
            self.progress.emit(self.staged.received)

    def _finished(self):
        reply = self.reply
        if reply is None or self.sender() != reply:
            return
        status = reply.attribute(_STATUS)
        if status in (403, 429):
            self._fail("GitHub denied or limited the request. Try again later.")
            return
        # Qt also reports an error for every HTTP status from 400. GitHub did answer then.
        if reply.error() != QNetworkReply.NetworkError.NoError and (status or 0) < 400:
            self._fail("Could not reach GitHub securely. Check your connection and try again.")
            return
        if status in (301, 302, 303, 307, 308):
            target = reply.attribute(QNetworkRequest.Attribute.RedirectionTargetAttribute)
            if (
                self.staged is None
                or reply.url().host() != "github.com"
                or not _asset_redirect(target)
            ):
                self._fail("GitHub returned an unexpected redirect. The request was stopped.")
                return
            reply.deleteLater()
            self._request(target)
            return
        if status != 200:
            self._fail("GitHub did not return the requested release. Try again later.")
            return
        if reply.bytesAvailable():
            self._read()
            if self.reply is not reply:
                return
        self.reply = None
        reply.deleteLater()
        self.deadline.stop()
        try:
            if self.staged is None:
                # Use the running build's CPU, including x64 emulation on Windows.
                release = parse_release(
                    self.metadata, sys.platform, QSysInfo.buildCpuArchitecture()
                )
                self.metadata.clear()
                self.checked.emit(release)
            else:
                path = self.staged.finish()
                self.staged = None
                self.downloaded.emit(path)
        except (ValueError, OSError) as exc:
            self._fail(str(exc))
