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
        return [json.loads(body) for (body,) in db.execute("SELECT body FROM runs LIMIT 2")]


def check_cancelled(rows, version):
    (record,) = rows
    assert record["app"] == VERSION and record["source"] == "live"
    assert record["engine"] == version and record["config"] == asdict(PLAN)
    assert record["outcome"] == "cancelled", record["outcome"]
    assert [leg["direction"] for leg in record["legs"]] == ["upload"]
    assert not record["summaries"]
    assert any(
        point["direction"] == "upload" and not point["omitted"] and point["bytes"] > 0
        for point in record["intervals"]
    ), "Stop must follow measured upload traffic"


def exercise(desktop, helper):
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
    clients = set()
    deadline = time.monotonic() + 35
    with subprocess.Popen(command) as driver:
        try:
            while driver.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Installed desktop Stop timed out")
                for child in desktop.children(recursive=True):
                    try:
                        if child.cmdline()[1:5] == ["-c", PLAN.host, "-p", str(PLAN.port)]:
                            assert helper.samefile(child.exe())
                            clients.add(child)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        # Exiting probes may disappear mid-read. Still require a
                        # positive identification of the actual transfer below.
                        continue
                time.sleep(0.05)
            assert driver.returncode == 0, "Windows UI Automation failed"
            assert len(clients) == 1, "Expected one installed iPerf3 client"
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
    server = Server(engine, bind=PLAN.host, port=PLAN.port, mode="timed", seconds=45)
    try:
        server.start()
        exercise(desktop, helper)
        check_cancelled(history(archive), engine.version)
    finally:
        server.stop()
    assert server.status()["state"] == "Stopped" and not psutil.Process().children(
        recursive=True
    )
    print("Installed desktop stopped a measured upload, saved Cancelled and released iPerf3.")


if __name__ == "__main__":
    check(int(sys.argv[1]), Path(sys.argv[2]))
