"""Public GitHub metadata for the two Flow desktop release formats."""

import json

import pytest

from flow.brand import VERSION
from flow.releases import MAX_METADATA, MAX_PACKAGE, parse_release


def metadata(version="0.10"):
    def package(suffix):
        name = f"PiNT-Flow-{version}-{suffix}"
        return {
            "name": name,
            "state": "uploaded",
            "browser_download_url": f"https://github.com/ReeceRRG12/PiNT-Flow/releases/download/v{version}/{name}",
            "digest": "sha256:" + "D3" * 32,
            "size": 36_562_024,
        }

    return {
        "tag_name": "v" + version,
        "draft": False,
        "prerelease": False,
        "body": "## Changes",
        "assets": [
            package("Windows-x64.exe"),
            package("macOS-arm64.dmg"),
            package("Linux-headless.tar.gz"),
            {"name": "SHA256SUMS.txt"},
        ],
    }


def parse(data, installed=VERSION, target=("win32", "x86_64")):
    return parse_release(json.dumps(data).encode(), *target, installed)


@pytest.mark.parametrize(
    ("system", "cpu", "index"), [("win32", "x86_64", 0), ("darwin", "arm64", 1)]
)
def test_stable_release_for_running_build(system, cpu, index):
    data = metadata()
    release = parse(data, target=(system, cpu))
    asset = data["assets"][index]
    assert release.version == "0.10"
    assert release.notes == data["body"]
    assert release.filename == asset["name"]
    assert release.url == asset["browser_download_url"]
    assert release.sha256 == "d3" * 32
    assert release.size == asset["size"]


@pytest.mark.parametrize(
    "version",
    [
        "0.5.99",
        "0.6",
        "0.6.0",
        "0.6.1",
        "0.6.2",
        "0.6.3",
        "0.6.4",
        "0.6.5",
        "0.6.6",
        "0.6.7",
        "0.6.8",
        "0.6.9",
        "0.7",
        "0.7.0",
        "0.7.1",
        "0.7.2",
        "0.7.3",
        "0.7.4",
        "0.7.5",
        "0.7.6",
        "0.7.7",
        VERSION,
    ],
)
def test_do_not_offer_repeat_or_downgrade(version):
    assert parse(metadata(version)) is None


@pytest.mark.parametrize("version", ["0.6.10", "0.6.11", "0.7", "0.10", "1.0.0"])
def test_numeric_version_comparison(version):
    assert parse(metadata(version), installed="0.6.9").version == version


def test_two_part_release_is_offered_its_fix_but_not_its_equal():
    assert parse(metadata(VERSION), installed="0.7.5").version == VERSION
    assert parse(metadata(VERSION), installed="0.7.4").version == VERSION
    assert parse(metadata(VERSION), installed="0.7.3").version == VERSION
    assert parse(metadata(VERSION), installed="0.7.2").version == VERSION
    assert parse(metadata(VERSION), installed="0.7.1").version == VERSION
    assert parse(metadata(VERSION), installed="0.7.0").version == VERSION
    assert parse(metadata(VERSION), installed="0.6.9").version == VERSION
    assert parse(metadata("0.6.0"), installed="0.6") is None


@pytest.mark.parametrize("flag", ["draft", "prerelease"])
def test_no_previews_or_drafts(flag):
    data = metadata()
    data[flag] = True
    data["tag_name"] += "-beta.1"
    assert parse(data) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"tag_name": "1.0"},
        {"tag_name": "v1.0-beta.1"},
        {"tag_name": "v01.0"},
        {"tag_name": "v1.0/../../bad"},
        {"tag_name": "v1.0.0.0"},
        {"tag_name": "v1.2" + "9" * 5000},
        {"prerelease": 0},
        {"draft": None},
        {"body": []},
        {"assets": []},
        {"assets": [None]},
    ],
)
def test_invalid_release_metadata(overrides):
    with pytest.raises(ValueError):
        parse(metadata() | overrides)


@pytest.mark.parametrize(
    "override",
    [
        {"state": "new"},
        {"name": "PiNT-Flow-0.9-Windows-x64.exe"},
        {"browser_download_url": "https://example.org/update.exe"},
        {"size": True},
        {"size": 0},
        {"size": MAX_PACKAGE + 1},
        {"digest": "sha256:" + "f" * 63},
        {"digest": None},
    ],
)
def test_never_offer_unverifiable_package(override):
    data = metadata()
    data["assets"][0].update(override)
    with pytest.raises(ValueError):
        parse(data)


def test_reject_duplicate_packages():
    data = metadata()
    data["assets"].append(data["assets"][0])
    with pytest.raises(ValueError):
        parse(data)


def test_no_headless_or_incompatible_fallback():
    for target in (("linux", "x86_64"), ("darwin", "x86_64"), ("win32", "arm64")):
        with pytest.raises(ValueError, match="no desktop package"):
            parse(metadata(), target=target)


@pytest.mark.parametrize("payload", [b"[]", b"<html>", b"[" * 9999, b" " * (MAX_METADATA + 1)])
def test_unreadable_response(payload):
    with pytest.raises(ValueError):
        parse_release(payload, "darwin", "arm64")
