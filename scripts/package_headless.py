"""Build the Linux archive from the current universal wheel, with no network access."""

import gzip
import hashlib
import io
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def package():
    version = tomllib.loads((ROOT / "flow/brand.py").read_text())["VERSION"]
    name = f"PiNT-Flow-{version}-Linux-headless"
    wheel = ROOT / "dist" / f"pint_flow-{version}-py3-none-any.whl"
    files = {wheel.name: wheel.read_bytes()}
    kit = ROOT / "flow/av/v1"
    for pattern in ("*.json", "README.md", "examples/*.json", "examples/*.txt"):
        for path in kit.glob(pattern):
            files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(files[wheel.name])) as archive:
        if (
            archive.testzip()
            or any(
                archive.read(p.relative_to(ROOT).as_posix()) != p.read_bytes()
                for p in (ROOT / "flow").rglob("*.py")
            )
            or any(
                archive.read(name) != data
                for name, data in files.items()
                if name.startswith("flow/")
            )
        ):
            raise ValueError("Rebuild the wheel before packaging.")
        entries = archive.read(f"pint_flow-{version}.dist-info/entry_points.txt")
        if b"pint-flow-host = flow.cli:main" not in entries:
            raise ValueError("Missing headless command.")

    for path in (
        "LICENSE",
        "THIRD_PARTY.md",
        "packaging/flow.service",
        "docs/native.md",
        "docs/managed.md",
        "docs/wlan-001.md",
        "docs/latency.md",
        "docs/integration/README.md",
        "docs/integration/results.md",
        "docs/integration/run-v1.schema.json",
    ):
        files[path] = (ROOT / path).read_bytes()
    for path in (ROOT / "docs/integration/examples").glob("*.json"):
        files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    files["README.md"] = (ROOT / "packaging/HEADLESS.md").read_bytes()
    guide = (ROOT / "docs/headless.md").read_text()
    files["docs/headless.md"] = (
        "# Headless host\n\nSee [installation](../README.md) first.\n\n"
        + guide[guide.index("## Operation") :]
    ).encode()
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(payload).hexdigest()}  {path}\n"
        for path, payload in sorted(files.items())
    ).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, payload in sorted(files.items()):
            info = tarfile.TarInfo(f"{name}/{path}")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    target = wheel.parent / f"{name}.tar.gz"
    target.write_bytes(gzip.compress(buf.getvalue(), mtime=0))
    print(target)


if __name__ == "__main__":
    package()
