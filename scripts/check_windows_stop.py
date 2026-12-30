"""Exercise Stop in the installed Windows desktop, only on disposable hosted runners."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import psutil

from flow.brand import VERSION
from flow.model import Plan
from flow.safety import require_live

PLAN = Plan(direction="sequential", duration=10)


def history(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        # One cancellation per run. Read one extra row to catch unexpected retries.
        rows = db.execute("SELECT body FROM runs ORDER BY rowid LIMIT 3")
        return [json.loads(body) for (body,) in rows]


def check_cancelled(record, version, stop_leg):
    assert stop_leg in PLAN.legs
    assert record["app"] == VERSION and record["source"] == "live"
    assert record["engine"] == version and record["config"] == asdict(PLAN)
    assert record["outcome"] == "cancelled", record["outcome"]
    directions = PLAN.legs[: PLAN.legs.index(stop_leg) + 1]
    assert tuple(leg["direction"] for leg in record["legs"]) == directions
    if stop_leg == "upload":
        assert not record["summaries"]
    else:
        assert record["legs"][0]["exit"] == 0, "Upload must finish successfully"
        assert len(record["summaries"]) == 1, "Keep only the completed upload"
        upload = record["summaries"][0]
        assert upload["direction"] == "upload" and upload["role"] == "receiver"
        assert upload["bytes"] > 0 and upload["mbps"] > 0
    assert any(
        point["direction"] == stop_leg
        and (stop_leg == "upload" or point["role"] == "receiver")
        and not point["omitted"]
        and point["bytes"] > 0
        for point in record["intervals"]
    ), f"Stop must follow measured {stop_leg} traffic"


def check_history(rows, version):
    assert len(rows) == 2, "Expected two separate cancellations in History"
    assert rows[0]["id"] != rows[1]["id"]
    for record, leg in zip(rows, PLAN.legs, strict=True):
        check_cancelled(record, version, leg)


def exercise(desktop, helper, root):
    # Run UI Automation out of process so a hung accessibility provider has a deadline.
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = [
        str(shell),
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(Path(__file__).with_name("windows_stop.ps1")),
        "-AppId",
        str(desktop.pid),
    ]
    stopped, checked = root / "upload.stopped", root / "upload.checked"
    assert not stopped.exists() and not checked.exists()
    clients = {}
    upload_checked = False
    deadline = time.monotonic() + 50
    with subprocess.Popen(command) as driver:
        try:
            while driver.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Installed desktop Stop timed out")
                if not upload_checked and stopped.is_file():
                    assert list(clients.values()) == ["upload"], "Unexpected installed client"
                    assert not next(iter(clients)).is_running(), "Upload client survived Stop"
                    assert desktop.is_running() and not desktop.children(recursive=True)
                    upload_checked = True
                    checked.touch(exist_ok=False)
                for child in desktop.children(recursive=True):
                    try:
                        args = child.cmdline()
                        if args[1:5] == ["-c", PLAN.host, "-p", str(PLAN.port)]:
                            assert helper.samefile(child.exe())
                            clients[child] = "download" if "-R" in args else "upload"
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        # Exiting probes may disappear mid-read. Still require a
                        # positive identification of the actual transfer below.
                        continue
                time.sleep(0.05)
            assert driver.returncode == 0, "Windows UI Automation failed"
            assert upload_checked, "Missing installed upload Stop"
            # The second test completes its upload before launching the reverse client.
            assert list(clients.values()) == ["upload", "upload", "download"], (
                "Unexpected installed iPerf3 clients",
                list(clients.values()),
            )
            assert not any(child.is_running() for child in clients), "Client survived Stop"
            assert desktop.is_running() and not desktop.children(recursive=True)
        finally:
            if driver.poll() is None:
                driver.kill()


def check(pid, binary):
    if (
        not __debug__
        or sys.platform != "win32"
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or (Path(__file__).resolve().parents[1] / ".local/offline-only").exists()
    ):
        raise SystemExit("Only for the GitHub-hosted Windows installer check.")
    require_live()
    from flow.engine import discover
    from flow.server import Server

    desktop = psutil.Process(pid)
    root = binary.resolve(strict=True).parents[1]
    assert root.parent.samefile(os.environ["RUNNER_TEMP"])
    assert binary == root / "PiNT Flow/PiNT Flow.exe" and binary.samefile(desktop.exe())
    home = root / "State"
    assert home.samefile(os.environ["FLOW_HOME"])
    archive = home / "measurements.sqlite3"
    assert not history(archive), "Expected a fresh installation"
    helper = binary.parent / "_internal/engine/iperf3.exe"
    engine = discover(str(helper))
    assert helper.samefile(engine.path)
    server = Server(engine, bind=PLAN.host, port=PLAN.port, mode="timed", seconds=60)
    try:
        server.start()
        exercise(desktop, helper, root)
        check_history(history(archive), engine.version)
    finally:
        server.stop()
    assert server.status()["state"] == "Stopped" and not psutil.Process().children(
        recursive=True
    )
    print("Installed desktop stopped a measured upload, saved Cancelled and released iPerf3.")
    print("Installed desktop stopped a measured download, kept the upload and released iPerf3.")


if __name__ == "__main__":
    check(int(sys.argv[1]), Path(sys.argv[2]))
