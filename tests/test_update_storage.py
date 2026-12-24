"""Only verified, OS-marked manual downloads may leave private staging."""

# Adapted from PiNT Terminal tests/test_update_storage.py at 8ce2eb6.
# Copyright (c) 2026 ReeceRRG12. MIT licence, see LICENSE.

import hashlib
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flow import update_storage
from flow.update_storage import StagedDownload

PAYLOAD = b"synthetic update"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
FILENAME = (
    "PiNT-Flow-1.2.3-Windows-x64.exe"
    if sys.platform == "win32"
    else "PiNT-Flow-1.2.3-macOS-arm64.dmg"
)


def stage(folder):
    return StagedDownload(folder, FILENAME, len(PAYLOAD), DIGEST)


@pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="Desktop platforms only")
def test_native_download_mark_on_temporary_text(tmp_path):
    download = StagedDownload(tmp_path, "test.txt", len(PAYLOAD), DIGEST)
    download.write(PAYLOAD)
    path = download.finish()
    assert path.read_bytes() == PAYLOAD
    # The second call must recognise the existing OS metadata on the final name.
    update_storage._mark_download(path)
    assert list(tmp_path.iterdir()) == [path]


def test_streamed_update_becomes_available_only_after_verification(tmp_path, monkeypatch):
    observed = []

    def mark(path):
        assert path.read_bytes() == PAYLOAD
        assert not (tmp_path / FILENAME).exists()
        observed.append(path.stat())

    monkeypatch.setattr(update_storage, "_mark_download", mark)
    download = stage(tmp_path)
    assert download.received == 0
    download.write(PAYLOAD[:3])
    assert download.received == 3
    assert not (tmp_path / FILENAME).exists()
    download.write(PAYLOAD[3:])
    assert download.received == len(PAYLOAD)
    assert not (tmp_path / FILENAME).exists()
    target = download.finish()
    download.cancel()
    assert target == tmp_path / FILENAME
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == PAYLOAD
    assert os.path.samestat(observed[0], target.stat())


def test_leftover_temporary_folder_does_not_fail_a_saved_update(tmp_path, monkeypatch):
    monkeypatch.setattr(update_storage, "_mark_download", lambda path: None)
    download = stage(tmp_path)
    download.write(PAYLOAD)
    with monkeypatch.context() as denied:
        # Such as a Downloads folder that allows adding files but not deleting them.
        for name in ("rmdir", "unlink"):
            denied.setattr(os, name, Mock(side_effect=PermissionError("Not allowed")))
        target = download.finish()
    assert target == tmp_path / FILENAME and target.read_bytes() == PAYLOAD


def test_atomic_publication_preserves_files_arriving_during_transfer(tmp_path, monkeypatch):
    monkeypatch.setattr(update_storage, "_mark_download", lambda path: None)
    first, second = stage(tmp_path), stage(tmp_path)
    first.write(PAYLOAD)
    second.write(PAYLOAD)
    existing = tmp_path / FILENAME
    existing.write_bytes(b"already here")
    for i, download in enumerate((first, second), 1):
        target = download.finish()
        assert target == existing.with_stem(f"{existing.stem} ({i})")
        assert target.read_bytes() == PAYLOAD
    assert existing.read_bytes() == b"already here"
    assert len(list(tmp_path.iterdir())) == 3


@pytest.mark.parametrize("name", ["../bad.exe", "/bad.dmg", r"..\bad.exe", "file.exe:stream"])
def test_names_cannot_escape_downloads(tmp_path, name):
    with pytest.raises(ValueError):
        StagedDownload(tmp_path, name, len(PAYLOAD), DIGEST)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (PAYLOAD[:-1], "size"),
        (PAYLOAD + b"!", "size"),
        (PAYLOAD.upper(), "SHA-256"),
    ],
)
def test_reject_unverified_download_and_remove_partial(tmp_path, monkeypatch, data, error):
    monkeypatch.setattr(
        update_storage, "_mark_download", lambda path: pytest.fail("Unverified file")
    )
    download = stage(tmp_path)
    with pytest.raises(ValueError, match=error):
        download.write(data)
        download.finish()
    assert not list(tmp_path.iterdir())


def test_check_size_on_disk(tmp_path):
    download = stage(tmp_path)
    download.write(PAYLOAD)
    download._file.truncate(1)
    with pytest.raises(ValueError, match="size"):
        download.finish()
    assert not list(tmp_path.iterdir())


def test_same_size_disk_corruption_is_rejected(tmp_path):
    download = stage(tmp_path)
    download.write(PAYLOAD)
    download._file.seek(0)
    download._file.write(PAYLOAD.upper())
    with pytest.raises(ValueError, match="SHA-256"):
        download.finish()
    assert not list(tmp_path.iterdir())


def test_cancellation_never_publishes_even_after_all_bytes_arrive(tmp_path):
    download = stage(tmp_path)
    download.write(PAYLOAD)
    download.cancel()
    download.cancel()
    with pytest.raises(ValueError):
        download.finish()
    assert not list(tmp_path.iterdir())


def test_unsupported_platform_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(update_storage, "sys", SimpleNamespace(platform="unknown"))
    download = stage(tmp_path)
    download.write(PAYLOAD)
    with pytest.raises(OSError, match="operating system"):
        download.finish()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("size", "digest"), [(True, DIGEST), (0, DIGEST), (12, "abcd")])
def test_invalid_details_create_no_staging_directory(tmp_path, size, digest):
    with pytest.raises(ValueError):
        StagedDownload(tmp_path, FILENAME, size, digest)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["write", "mark", "link"])
def test_storage_failure_discards_partial(tmp_path, monkeypatch, failure):
    def fail(*args):
        raise OSError("unavailable")

    download = stage(tmp_path)
    monkeypatch.setattr(
        update_storage, "_mark_download", fail if failure == "mark" else lambda path: None
    )
    if failure == "write":
        monkeypatch.setattr(download._file, "write", fail)
    if failure == "link":
        monkeypatch.setattr(os, "link", fail)
    with pytest.raises(OSError, match="unavailable"):
        download.write(PAYLOAD)
        download.finish()
    assert not list(tmp_path.iterdir())


def test_replacement_during_marking_is_not_published(tmp_path, monkeypatch):
    def replace(path):
        path.rename(path.with_suffix(".old"))
        path.write_bytes(PAYLOAD.upper())

    monkeypatch.setattr(update_storage, "_mark_download", replace)
    download = stage(tmp_path)
    download.write(PAYLOAD)
    with pytest.raises(OSError, match="changed"):
        download.finish()
    assert not list(tmp_path.iterdir())


def test_mac_preserves_other_flags_and_requests_quarantine(monkeypatch):
    path = Mock()
    path.lstat.return_value.st_flags = 0b11
    flags, quarantine = Mock(), Mock()
    monkeypatch.setattr(update_storage, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(update_storage, "stat", SimpleNamespace(UF_HIDDEN=0b01))
    monkeypatch.setattr(update_storage, "os", SimpleNamespace(chflags=flags))
    monkeypatch.setattr(update_storage, "_quarantine_mac", quarantine)
    update_storage._mark_download(path)
    flags.assert_called_once_with(path, 0b10, follow_symlinks=False)
    quarantine.assert_called_once_with(path)


@pytest.mark.parametrize(
    ("existing", "same_file"), [(None, True), (4, True), (2, True), (3, False)]
)
def test_windows_requires_internet_zone_on_same_file(
    tmp_path, monkeypatch, existing, same_file
):
    # Simulate alternate streams using only plain files in the temporary fixture.
    marker = tmp_path / "zone"
    if existing is not None:
        marker.write_bytes(f"[ZoneTransfer]\r\nZoneId={existing}\r\n".encode())
    path = Mock()
    path.stat.side_effect = marker.stat if same_file else tmp_path.stat
    zone = Mock(return_value=marker)
    monkeypatch.setattr(update_storage, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(update_storage, "Path", zone)
    accepted = same_file and existing in (None, 4)
    with nullcontext() if accepted else pytest.raises(OSError, match="security zone"):
        update_storage._mark_download(path)
    zone.assert_called_once_with(f"{path}:Zone.Identifier")
    assert marker.read_bytes() == f"[ZoneTransfer]\r\nZoneId={existing or 3}\r\n".encode()
