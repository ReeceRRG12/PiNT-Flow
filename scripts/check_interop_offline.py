"""Check trusted sibling checkouts against Flow using only files and memory."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SAMPLE = "flow-04-offline-example.json"


def check(condition, message):
    if not condition:
        raise SystemExit(message)


def check_files(beacon, desktop, tmp):
    from beacon import flow as reader
    from network import flow_exchange, flow_native

    from flow import exchange
    from flow.network import ROAMED
    from flow.simulation import simulate

    schema = (ROOT / "docs/integration/run-v1.schema.json").read_bytes()
    for path in (beacon / "ui", desktop / "network/flow_contract"):
        check((path / "run-v1.schema.json").read_bytes() == schema, "Result schema drift")
    for folder in (beacon, desktop):
        check(
            (folder / "tests/fixtures" / SAMPLE).read_bytes()
            == (FIXTURES / SAMPLE).read_bytes(),
            "Native fixture drift",
        )
    sample = exchange.load(FIXTURES / SAMPLE)
    fresh = simulate()
    check(fresh["source"] == fresh["outcome"] == "simulated", "Memory simulation failed")
    check(
        [row["direction"] for row in fresh["summaries"]] == ["upload", "download"]
        and all(0 < row["bytes"] <= 250_000 for row in fresh["summaries"]),
        "Unexpected receiver evidence",
    )
    partial = {**sample, "outcome": "partial"}
    for field in ("legs", "intervals", "summaries"):
        partial[field] = [row for row in sample[field] if row["direction"] == "upload"]
    cases = {
        "saved simulation": sample,
        "fresh simulation": fresh,
        "partial": partial,
        "cancelled": {
            **sample,
            "outcome": "cancelled",
            "legs": [],
            "intervals": [],
            "summaries": [],
        },
        "redacted": exchange.redacted({**sample, "warnings": [ROAMED]}),
        "stock": exchange.load(FIXTURES / "v1/tcp-forward.json"),
    }
    source, dest = tmp / "run.json", tmp / "desktop.json"
    for label, record in cases.items():
        exchange.export(record, source, "json")
        expected = {k: v for k, v in record.items() if k != "raw"}
        (run,) = flow_exchange.load(source)
        check(
            not run.settings and run.status == record["outcome"], f"{label} settings or status"
        )
        check(
            (run.origin == "SIMULATED") == (record["source"] == "simulated"), f"{label} origin"
        )
        flow_native.save_native(dest, run)
        check(reader.read(source) == expected == reader.read(dest), f"{label} Beacon mismatch")
        check(exchange.load(dest) == {**expected, "raw": []}, f"{label} round trip changed")
        print(f"{label} preserved through Desktop, Beacon and Flow")
    invalid = {
        "major version": {"schema": "network.run/2"},
        "mislabelled simulation": {"source": "live"},
        "mislabelled partial": {"source": "live", "outcome": "partial"},
        "private field": {"extra": [{"invite": "private"}]},
        "pasted invitation": {"notes": "PF1." + "0" * 64 + "." + "a" * 43},
        "wrong transport": {"config": {**sample["config"], "protocol": "UDP"}},
        "command": {"config": {**sample["config"], "executable": "/no/program"}},
    }
    for label, change in invalid.items():
        altered = {**sample, **change}
        altered.pop("raw", None)
        source.write_text(json.dumps(altered), encoding="utf-8")
        for read in (reader.read, flow_exchange.load, exchange.load):
            try:
                read(source)
            except ValueError:
                continue
            raise SystemExit(f"{read.__module__} accepted {label}")
    print(f"All three readers rejected {len(invalid)} invalid cases")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("desktop", "beacon"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "scripts"))
    from check_offline import install_guard

    os.environ["PINT_FLOW_OFFLINE"] = "1"
    attempts = install_guard()
    sys.path[:0] = [str(folder.resolve()) for folder in (ROOT, args.desktop, args.beacon)]
    try:
        from flow.safety import OFFLINE_NOTICE

        check(OFFLINE_NOTICE, "Flow must be offline")
        with TemporaryDirectory() as folder:
            os.environ["FLOW_HOME"] = folder
            check_files(args.beacon, args.desktop, Path(folder))
    finally:
        check(not attempts, "Offline audit blocked " + ", ".join(sorted(set(attempts))))
    print("No audited Python socket, resolver or child process attempts.")


if __name__ == "__main__":
    main()
