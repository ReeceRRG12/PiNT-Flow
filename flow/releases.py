"""Validate public PiNT Flow release metadata without making any requests."""

import json
import re
from dataclasses import dataclass

from .brand import VERSION

REPOSITORY = "ReeceRRG12/PiNT-Flow"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
MAX_METADATA = 1024 * 1024
MAX_PACKAGE = 512 * 1024 * 1024
_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}(?:\.{_NUMBER})?")
_PACKAGES = {
    ("darwin", "arm64"): "macOS-arm64.dmg",
    ("win32", "x86_64"): "Windows-x64.exe",
}


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    filename: str
    size: int
    sha256: str

    @property
    def url(self):
        return (
            f"https://github.com/{REPOSITORY}/releases/download/v{self.version}/{self.filename}"
        )


def _parts(version):
    if not _VERSION.fullmatch(version):
        raise ValueError("Could not compare PiNT Flow versions.")
    # Flow uses both two-part releases and three-part fixes. 0.6 and 0.6.0 tie.
    major, minor, *patch = map(int, version.split("."))
    return major, minor, patch[0] if patch else 0


def parse_release(payload, system, cpu, installed=VERSION) -> Release | None:
    if len(payload) > MAX_METADATA:
        raise ValueError("The GitHub release response is too large.")
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Could not read the GitHub release details.") from exc
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("tag_name"), str)
        or not isinstance(data.get("draft"), bool)
        or not isinstance(data.get("prerelease"), bool)
    ):
        raise ValueError("GitHub returned incomplete release details.")
    if data["draft"] or data["prerelease"]:
        return None
    tag = data["tag_name"]
    if not tag.startswith("v"):
        raise ValueError("Unrecognised PiNT Flow release tag.")
    version = tag[1:]
    if _parts(version) <= _parts(installed):
        return None

    suffix = _PACKAGES.get((system, cpu))
    if not suffix:
        raise ValueError(f"PiNT Flow {version} has no desktop package for this platform.")
    filename = f"PiNT-Flow-{version}-{suffix}"
    assets = data.get("assets")
    if not isinstance(assets, list) or not all(isinstance(a, dict) for a in assets):
        raise ValueError("GitHub returned an invalid download list.")
    matches = [a for a in assets if a.get("name") == filename]
    if len(matches) != 1 or matches[0].get("state") != "uploaded":
        raise ValueError("Could not identify a complete PiNT Flow download for this build.")
    asset = matches[0]
    size, digest = asset.get("size"), asset.get("digest")
    if type(size) is not int or not 0 < size <= MAX_PACKAGE:
        raise ValueError("The update has an invalid file size.")
    if not isinstance(digest, str) or not re.fullmatch("sha256:[a-fA-F0-9]{64}", digest):
        raise ValueError("The update has no valid SHA-256 checksum.")
    notes = data.get("body")
    if notes is not None and not isinstance(notes, str):
        raise ValueError("Could not read the release notes.")
    release = Release(
        version, notes or "No release notes provided.", filename, size, digest[7:].lower()
    )
    if asset.get("browser_download_url") != release.url:
        raise ValueError("The download address does not match the PiNT Flow release.")
    return release
