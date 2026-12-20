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

    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication

    from flow import update_ui, updates
    from flow.releases import parse_release

    app = QApplication(["check-updates", "-platform", "offscreen"])
    with TemporaryDirectory() as root:
        folder = Path(root) / "downloads"
        folder.mkdir()
        settings = QSettings(str(Path(root) / "preferences.ini"), QSettings.IniFormat)
        page = update_ui.AboutPage(settings)
        assert not page.automatic.isChecked() and page.client.network is None
        timer = QTimer(singleShot=True)
        timer.timeout.connect(app.quit)
        timer.start(180_000)
        page.client.failed.connect(app.quit)
        page.client.checked.connect(app.quit)
        page.client.downloaded.connect(app.quit)
        try:
            # Simulate an older installation so a candidate can exercise the public
            # download before release. Use real TLS, metadata, redirects and OS marking.
            with patch.object(
                updates, "parse_release", partial(parse_release, installed="0.0")
            ):
                page.check.click()
                app.exec()
            release = page.release
            assert release and not list(folder.iterdir()), page.status.text()
            print("Checked GitHub, offered", release.filename, release.size, flush=True)
            with patch.object(update_ui, "downloads_folder", return_value=folder):
                page.download.click()
                app.exec()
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
