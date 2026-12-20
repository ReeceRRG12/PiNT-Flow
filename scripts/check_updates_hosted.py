"""Verify the desktop updater against an actual stable release on a disposable runner."""

import hashlib
import os
import sys
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def main():
    if (
        not __debug__
        or sys.platform not in ("darwin", "win32")
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.getenv("PINT_FLOW_OFFLINE") == "1"
        or (Path(__file__).resolve().parents[1] / ".local/offline-only").exists()
    ):
        raise SystemExit("Use a GitHub-hosted desktop runner for this check.")

    from PySide6.QtCore import QEventLoop, QSettings, QTimer
    from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
    from PySide6.QtWidgets import QApplication

    from flow import update_ui, updates
    from flow.releases import LATEST, parse_release

    class RunnerNetwork(QNetworkAccessManager):
        """Only retry quota-limited metadata with the runner's read-only grant."""

        def get(self, request):
            assert request.url().toString() == LATEST
            assert request.attribute(QNetworkRequest.RedirectPolicyAttribute) == (
                QNetworkRequest.ManualRedirectPolicy
            )
            request.setRawHeader(b"Authorization", b"Bearer " + os.environ["GH_TOKEN"].encode())
            return super().get(request)

    app = QApplication(["check-updates", "-platform", "offscreen"])
    with TemporaryDirectory() as root:
        folder = Path(root) / "downloads"
        folder.mkdir()
        settings = QSettings(str(Path(root) / "preferences.ini"), QSettings.IniFormat)
        page = update_ui.AboutPage(settings)
        assert not page.automatic.isChecked() and page.client.network is None
        loop = QEventLoop(app)
        timer = QTimer(singleShot=True)
        timer.timeout.connect(loop.quit)
        timer.start(180_000)
        page.client.failed.connect(loop.quit)
        page.client.checked.connect(loop.quit)
        page.client.downloaded.connect(loop.quit)
        try:
            # Simulate an older installation so a candidate can exercise the public
            # download before release. Use real TLS, metadata, redirects and OS marking.
            with patch.object(
                updates, "parse_release", partial(parse_release, installed="0.0")
            ):
                page.check.click()
                reply = page.client.reply
                response = {}

                def record_quota():
                    response["status"] = reply.attribute(
                        QNetworkRequest.HttpStatusCodeAttribute
                    )
                    response["remaining"] = bytes(reply.rawHeader("X-RateLimit-Remaining"))

                reply.finished.connect(record_quota)
                loop.exec()
                print("Public GitHub API", response, flush=True)
                if response.get("status") == 429 or (
                    response.get("status") == 403 and response.get("remaining") == b"0"
                ):
                    print("Shared runner API quota exhausted. Retrying metadata with Actions.")
                    public = page.client.network
                    page.client.network = RunnerNetwork(page.client)
                    page.check.click()
                    loop.exec()
                    page.client.network = public
            release = page.release
            assert release and not list(folder.iterdir()), page.status.text()
            print("Checked GitHub, offered", release.filename, release.size, flush=True)
            with patch.object(update_ui, "downloads_folder", return_value=folder):
                page.download.click()
                loop.exec()
            target = folder / release.filename
            assert page.saved == target, page.status.text()
            assert list(folder.iterdir()) == [target] and target.stat().st_size == release.size
            with target.open("rb") as stream:
                assert hashlib.file_digest(stream, "sha256").hexdigest() == release.sha256
            print(
                "Verified download and OS marking without opening the package", release.sha256
            )
        finally:
            page.shutdown()
            timer.stop()


if __name__ == "__main__":
    main()
