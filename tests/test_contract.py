"""Independent file-contract checks. These fixtures never launch a test."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from flow import exchange, pilot
from flow.model import Plan, revision

ROOT = Path(__file__).resolve().parents[1] / "docs" / "integration"
SCHEMA = json.loads((ROOT / "run-v1.schema.json").read_text(encoding="utf-8"))
FILES = sorted((ROOT / "examples").glob("*.json"))


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_schema_and_model_agree():
    assert len(FILES) == 3
    assert set(SCHEMA["required"]) <= SCHEMA["properties"].keys()
    assert SCHEMA["properties"]["raw"] is False
    assert set(SCHEMA["$defs"]["config"]["properties"]) == set(Plan.__dataclass_fields__)
    # Resolve every reference locally. Imported evidence never chooses a schema URL.
    for key in re.findall(r'"\$ref": "([^"]+)"', json.dumps(SCHEMA)):
        assert key.startswith("#/$defs/") and key.removeprefix("#/$defs/") in SCHEMA["$defs"]


def test_guide_names_what_an_importer_refuses(tmp_path):
    guide = (ROOT / "results.md").read_text(encoding="utf-8")
    assert "Flow drops a `raw` field at the top level. Flow refuses" in guide
    example = json.loads((ROOT / "examples/simulated-client-a.json").read_text())
    file = tmp_path / "run.json"
    file.write_text(json.dumps({**example, "raw": [{"token": "x"}]}))
    assert not exchange.load(file)["raw"]
    example["config"]["raw"] = []
    file.write_text(json.dumps(example))
    with pytest.raises(ValueError, match="field name"):
        exchange.load(file)
    refused = guide[
        guide.index("Flow refuses a file if") : guide.index("Each item in `phases`")
    ]
    names = re.findall(r"`(\w+)`", refused)
    assert "token_count" in names and len(names) == 11
    for name in names:
        for spelling in (name, name.upper()):
            with pytest.raises(ValueError, match="field name"):
                exchange._tree({spelling: 1})
    # Every reserved word in the code is in the guide.
    words = re.findall(r"[a-z_]+", exchange._SENSITIVE.pattern)
    assert set(words) <= set(names)
    phases = guide[guide.index("Each item in `phases`") : guide.index("Treat all text")]
    listed = re.findall(r"`([\w-]+)`", phases[phases.index("these names") :])
    assert sorted(listed) == sorted(exchange._PHASES)


def test_documented_pilot_command_has_every_option(monkeypatch):
    guide = (ROOT / "README.md").read_text(encoding="utf-8")
    command = re.search(r"`python -m (flow\.pilot [^`]+)`", guide)[1]
    monkeypatch.setattr("sys.argv", command.split())
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "Held by this test.")
    # A missing option exits earlier with code 2.
    with pytest.raises(ValueError, match="Held by this test"):
        pilot.main()


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_examples_are_portable(path, tmp_path):
    record = _read(path)
    exchange.validate(record)
    assert set(SCHEMA["required"]) <= record.keys() <= SCHEMA["properties"].keys()
    assert "raw" not in record
    assert record["source"] == "simulated"
    assert record["profile_revision"] == revision(Plan(**record["config"]))
    for key in ("schema", "units"):
        assert record[key] == SCHEMA["properties"][key]["const"]
    for key in ("role", "outcome", "source"):
        assert record[key] in SCHEMA["properties"][key]["enum"]
    defs = SCHEMA["$defs"]
    for key in ("id", "experiment_id", "group_id", "profile_revision", "endpoint_id"):
        assert re.fullmatch(defs["id"]["pattern"], record[key])
    for row in record["summaries"] + record["intervals"]:
        assert set(defs["metric"]["required"]) <= row.keys()
        assert row["mbps"] == 8 * row["bytes"] / row["seconds"] / 1_000_000
    for interval in record["intervals"]:
        assert set(defs["interval"]["required"]) <= interval.keys()
        for key in ("start_utc", "end_utc"):
            if interval[key] is not None:
                assert re.fullmatch(defs["utc"]["pattern"], interval[key])
    copy = tmp_path / "copy.json"
    exchange.export(exchange.load(path), copy, "json")
    assert _read(copy) == record
    exchange.export(record, copy, "json", redact=True)
    portable = _read(copy)
    assert portable["redacted"] and portable["source"] == "simulated"
    assert "raw" not in portable and "host" not in portable["config"]
    assert portable["endpoint_id"] != record["endpoint_id"]
    exchange.validate(portable)


def test_aligned_receiver_fixture():
    records = [_read(p) for p in FILES if p.stem.startswith("simulated-client-")]
    assert len(records) == 2 and records[0]["group_id"] == records[1]["group_id"]
    assert len({r["endpoint_id"] for r in records}) == 2
    corrected = []
    for record in records:
        shift = timedelta(milliseconds=record["clock"]["offset_ms"])
        corrected.append(
            {
                tuple(
                    datetime.fromisoformat(i[k]) - shift for k in ("start_utc", "end_utc")
                ): i["bytes"]
                for i in record["intervals"]
                if i["role"] == "receiver" and not i["omitted"] and i["direction"] == "upload"
            }
        )
    matched = corrected[0].keys() & corrected[1].keys()
    assert len(matched) == 2
    duration = sum((end - begin).total_seconds() for begin, end in matched)
    total = sum(row[window] for window in matched for row in corrected)
    assert duration == 2 and total == 42_500_000
    assert 8 * total / duration / 1e6 == 170


def test_sender_fixture_has_no_receiver_coverage():
    record = _read(ROOT / "examples" / "simulated-sender-only.json")
    assert record["clock"]["uncertainty_ms"] is None
    assert all(m["role"] == "sender" for m in record["summaries"] + record["intervals"])
    assert all(i["start_utc"] is None and i["end_utc"] is None for i in record["intervals"])


@pytest.mark.parametrize("field", SCHEMA["required"])
def test_missing_required_fields_rejected(field):
    record = _read(FILES[0])
    del record[field]
    with pytest.raises(ValueError):
        exchange.validate(record)


def test_draft_2020_12_validation(tmp_path):
    from jsonschema import Draft202012Validator as validator

    validator.check_schema(SCHEMA)
    check = validator(SCHEMA, format_checker=validator.FORMAT_CHECKER)
    for path in [*FILES, Path("tests/fixtures/v1/tcp-forward.json")]:
        record = exchange.load(path)
        output = tmp_path / path.name
        exchange.export(record, output, "json")
        check.validate(_read(output))
        check.validate(exchange.redacted(record))
        assert not check.is_valid({**_read(output), "raw": []})
