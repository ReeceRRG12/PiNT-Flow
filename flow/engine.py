"""Use the bundled iPerf3, an explicit override or a known system installation."""

import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .process import Managed


@dataclass(frozen=True)
class Engine:
    path: str
    version: str
    flags: frozenset[str]

    def supports(self, flag: str) -> bool:
        return flag in self.flags

    def refusal(self, *flags) -> str:
        """Say why Flow won't use these options with this iPerf3, or return nothing."""
        missing = [f for f in flags if not self.supports(f)]
        if missing:
            return f"{self.version} does not advertise {', '.join(missing)}. Change settings or select a compatible iPerf3."
        minor = re.search(r"\b3\.(\d+)", self.version)
        if "--bidir" in flags and minor and int(minor[1]) < 11:
            # These versions give both directions one name in their results, so one is lost.
            return (
                f"{self.version} can't report both directions at once. "
                "Use iPerf3 3.11 or later, or test one direction at a time."
            )
        return ""

    def require(self, *flags):
        if reason := self.refusal(*flags):
            raise ValueError(reason)


def command(args):
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def probe(path, flag, *, cancel=None):
    if cancel is not None and cancel.is_set():
        raise ValueError("Cancelled before pairing.")
    p = Managed([path, flag])
    try:
        p.start()
        deadline = time.monotonic() + 3
        if cancel is not None:
            while p.poll() is None and time.monotonic() < deadline:
                if cancel.wait(0.025):
                    p.stop()
                    raise ValueError("Cancelled before pairing.")
        if p.wait(max(0, deadline - time.monotonic())) != 0 or p.truncated:
            raise ValueError("Failed iPerf3 capability check")
    except (OSError, subprocess.TimeoutExpired) as exc:
        p.stop()
        raise ValueError(f"Cannot validate iPerf3 ({exc})") from exc
    return p.stdout + "\n" + p.stderr


def bundled_path() -> Path | None:
    """Return the expected PyInstaller helper path even if the file is missing."""
    if not getattr(sys, "frozen", False) or sys.platform not in ("darwin", "win32"):
        return None
    binary = "iperf3.exe" if sys.platform == "win32" else "iperf3"
    return Path(sys._MEIPASS) / "engine" / binary


def discover(path: str = "", *, cancel=None) -> Engine:
    bundled = None if path else bundled_path()
    if path:
        paths = [Path(path)]
    elif bundled:
        paths = [bundled]
    elif os.name == "nt":
        paths = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "iperf3" / "iperf3.exe"
        ]
    else:
        paths = [
            Path(root) / "iperf3"
            for root in (
                "/opt/homebrew/bin",
                "/usr/local/bin",
                "/usr/bin",
                "/opt/local/bin",
                "/bin",
            )
        ]
    for item in paths:
        if not item.is_absolute() or not item.is_file() or not os.access(item, os.X_OK):
            continue
        if os.name == "nt" and item.suffix.lower() != ".exe":
            raise ValueError("Choose a trusted local .exe")
        resolved = item.resolve()
        if bundled and not resolved.is_relative_to(Path(sys._MEIPASS).resolve()):
            raise ValueError("Bundled iPerf3 points outside the application. Reinstall Flow.")
        exe = str(resolved)
        version = probe(exe, "--version", cancel=cancel).partition("\n")[0].strip()
        if not re.match(r"^iperf(?:3)?\s+3\.\d+", version, re.IGNORECASE):
            raise ValueError("Incompatible engine. Select iPerf3, not iPerf2.")
        help_text = probe(exe, "--help", cancel=cancel)
        flags = frozenset(re.findall(r"(?<!\S)--?[a-zA-Z0-9][\w-]*", help_text))
        engine = Engine(exe, version, flags)
        engine.require("-c", "-s", "-J", "-p", "-t")
        return engine
    if bundled:
        raise ValueError("Bundled iPerf3 unavailable. Reinstall Flow or select a trusted copy.")
    raise ValueError("iPerf3 unavailable. Select a trusted local executable in Settings.")
