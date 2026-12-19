"""Only local, explicitly trusted binaries or known system installations."""

import os
import re
import shlex
import subprocess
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

    def require(self, *flags):
        missing = [f for f in flags if not self.supports(f)]
        if missing:
            raise ValueError(
                f"{self.version} does not advertise {', '.join(missing)}. Change settings or select a compatible iPerf3."
            )


def command(args):
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def probe(path, flag):
    p = Managed([path, flag])
    try:
        p.start()
        if p.wait(3) != 0 or p.truncated:
            raise ValueError("Failed iPerf3 capability check")
    except (OSError, subprocess.TimeoutExpired) as exc:
        p.stop()
        raise ValueError(f"Cannot validate iPerf3 ({exc})") from exc
    return p.stdout + "\n" + p.stderr


def discover(path: str = "") -> Engine:
    if path:
        paths = [Path(path)]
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
        exe = str(item.resolve())
        version = probe(exe, "--version").partition("\n")[0].strip()
        if not re.match(r"^iperf(?:3)?\s+3\.\d+", version, re.IGNORECASE):
            raise ValueError("Incompatible engine. Select iPerf3, not iPerf2.")
        help_text = probe(exe, "--help")
        flags = frozenset(re.findall(r"(?<!\S)--?[a-zA-Z0-9][\w-]*", help_text))
        engine = Engine(exe, version, flags)
        engine.require("-c", "-s", "-J", "-p", "-t")
        return engine
    raise ValueError("iPerf3 unavailable. Select a trusted local executable in Settings.")
