"""Check a built Mac application on a disposable Apple Silicon runner only."""

import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil


def check():
    if (
        sys.platform != "darwin"
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise SystemExit("This launch check requires a GitHub-hosted Mac.")
    binary = Path("dist/PiNT Flow.app/Contents/MacOS/PiNT Flow").resolve(strict=True)
    with TemporaryDirectory() as root:
        env = dict(os.environ, FLOW_HOME=root, QT_QPA_PLATFORM="cocoa")
        process = subprocess.Popen([binary], cwd=root, env=env)
        try:
            app = psutil.Process(process.pid)
            for _ in range(32):
                time.sleep(0.25)
                if process.poll() is not None:
                    raise RuntimeError(f"Application exited early ({process.returncode})")
                if any("iperf" in p.name().lower() for p in app.children(recursive=True)):
                    raise RuntimeError("Unexpected measurement helper at startup")
                try:
                    if app.net_connections(kind="tcp"):
                        raise RuntimeError("Unexpected TCP activity at startup")
                except psutil.AccessDenied:
                    result = subprocess.run(
                        ["/usr/sbin/lsof", "-nP", "-a", "-p", str(process.pid), "-iTCP"],
                        capture_output=True,
                        timeout=3,
                    )
                    if result.returncode != 1 or result.stdout or result.stderr:
                        raise RuntimeError("Could not confirm a passive startup")
            if not (Path(root) / "measurements.sqlite3").stat().st_size:
                raise RuntimeError("History did not initialise")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)
                    raise
    print(
        "Packaged Cocoa app initialised History. No TCP activity or iPerf3 observed at startup."
    )


if __name__ == "__main__":
    check()
