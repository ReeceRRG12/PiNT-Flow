import csv
import json
import os
import zipfile
from pathlib import Path

import pytest

from flow.exchange import export, load, redacted, validate
from flow.storage import Store

FIX = Path(__file__).parent / "fixtures" / "v1" / "tcp-forward.json"


def test_stock_duplicate_and_round_trip(tmp_path):
    record = load(FIX)
    assert record["source"] == "imported" and record["started"] is None
    assert record["intervals"][0]["start_utc"] is None
    assert record["clock"]["uncertainty_ms"] is None
    assert "host" not in record["config"] and record["summaries"][0]["mbps"] == 100
    store = Store(tmp_path)
    store.save(record)
    path = tmp_path / "windows.json"
    blob = FIX.read_text().replace("\n", "\r\n").encode("utf-16")
    path.write_bytes(blob)
    windows = load(path)
    with pytest.raises(ValueError, match="already"):
        store.save(windows)
    raw = tmp_path / "raw.json"
    export(windows, raw, "raw")
    assert raw.read_bytes() == blob
    native = tmp_path / "export.json"
    export(record, native, "json")
    assert "raw" not in json.loads(native.read_text())
    assert load(native) == {**record, "raw": []}
    if os.name != "nt":
        assert not native.stat().st_mode & 0o077


@pytest.mark.parametrize("redact", [False, True])
def test_live_file_claim_is_qualified_without_rewriting_exported_data(tmp_path, redact):
    # A portable file can claim a live run even without a verifiable origin.
    start = "2026-10-25T01:30:00Z"
    run = dict(load(FIX), source="live", started=start, warnings=[], raw=[])
    path = tmp_path / "claim.json"
    export(run, path, "json")
    store = Store(tmp_path)
    store.save(load(path))
    saved = Store(tmp_path).read(run["id"])
    assert saved == run
    report = tmp_path / "run.html"
    export(saved, report, "html", redact=redact)
    html = report.read_text()
    assert "LIVE AS RECORDED" in html and "cannot verify its origin" in html
    assert ("REDACTED" in html) == redact and start in html
    export(saved, path, "json", redact=redact)
    data = json.loads(path.read_text())
    assert data["source"] == "live" and data["started"] == start
    if not redact:
        assert load(path) == run
    for kind in ("summary", "intervals"):
        csv_path = tmp_path / f"{kind}.csv"
        export(saved, csv_path, kind, redact=redact)
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            row = next(csv.DictReader(f))
        assert row["source"] == "live" and row["started"] == start


@pytest.mark.parametrize("source", ["simulated", "imported", "unknown"])
def test_other_html_sources_keep_their_own_warnings(tmp_path, source):
    path = tmp_path / "run.html"
    export(dict(load(FIX), source=source, warnings=[]), path, "html")
    html = path.read_text()
    assert source.upper() in html and "LIVE AS RECORDED" not in html
    assert ("Origin unverified" in html) == (source != "simulated")


def test_raw_leg_formats(tmp_path):
    record = load(FIX)
    line = '{"event":"start","data":{}}\r\n'
    single = tmp_path / "single.ndjson"
    ndjson = {"format": "ndjson", "text": line, "truncated": False}
    export({**record, "raw": [ndjson]}, single, "raw")
    assert single.read_bytes() == line.encode()
    record["raw"].append(ndjson)
    path = tmp_path / "legs.zip"
    export(record, path, "raw")
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == ["leg-01.json", "leg-02.ndjson"]
        assert archive.read("leg-01.json") == FIX.read_bytes()
        assert archive.read("leg-02.ndjson") == line.encode()
    with pytest.raises(ValueError, match="redacted"):
        export(record, path, "raw", redact=True)
    ndjson["truncated"] = True
    with pytest.raises(ValueError, match="complete raw"):
        export(record, path, "raw")


def test_malicious_native_attachments_and_inert_text(tmp_path, monkeypatch):
    record = load(FIX)
    malicious = '<script src="https://example.invalid/"></script>'
    record.update(
        source="simulated",
        notes=malicious,
        label="  =1+2",
        profile="\t@bad",
        engine="+cmd",
        legs=[{"args": ["-s", "--daemon"]}],
    )
    path = tmp_path / "input.json"
    path.write_text(json.dumps(record))
    # Loading metadata must never dispatch any job.
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("Unexpected process"))
    loaded = load(path)
    assert loaded["raw"] == [] and loaded["source"] == "simulated"
    with pytest.raises(ValueError):
        export(loaded, tmp_path / "untrusted.json", "raw")
    export(loaded, tmp_path / "report.html", "html")
    report = (tmp_path / "report.html").read_text()
    assert "SIMULATED" in report and "<script" not in report and "&lt;script" in report
    assert "@media print" in report and "default-src 'none'" in report
    export(loaded, tmp_path / "summary.csv", "summary")
    with (tmp_path / "summary.csv").open(encoding="utf-8-sig", newline="") as source:
        row = next(csv.DictReader(source))
    for key in ("label", "profile", "engine"):
        assert row[key].startswith("'")
    assert row["notes"] == malicious and row["role"] == "receiver"
    export(loaded, tmp_path / "samples.csv", "intervals")
    with (tmp_path / "samples.csv").open(encoding="utf-8-sig", newline="") as source:
        row = next(csv.DictReader(source))
    assert row["role"] == "sender" and row["omitted"] == "False"


def test_no_redaction_leaks(tmp_path):
    record = load(FIX)
    text = "PRIVATE_WIFI_10:55:11:22:33:44"
    record.update(
        host=text,
        profile=text,
        engine=text,
        os=text,
        notes=text,
        label=text,
        beacon_code=text,
        warnings=[text],
        path={"wifi": {"ssid": text, "bssid": text}},
        legs=[{"args": [text]}],
    )
    record["config"]["host"] = text
    record["intervals"][0]["unknown"] = text
    record["clock"]["method"] = text
    record["latency"] = {
        "method": "ICMP",
        "samples": [
            {"time": 1, "rtt_ms": None, "phase": "idle", "status": "timeout", "metadata": text},
            {"time": 2, "rtt_ms": 4, "phase": "measured", "status": "ok"},
        ],
        "host": text,
    }
    result = redacted(record)
    validate(result)
    assert result["latency"]["stats"]["measured"]["median"] == 4
    assert "raw" not in result and "notes" not in result
    for kind in ("json", "html", "intervals", "summary"):
        file = tmp_path / kind
        export(record, file, kind, redact=True)
        body = file.read_text(encoding="utf-8-sig")
        for secret in (text, record["id"], record["endpoint_id"], "192.0.2."):
            assert secret not in body
    assert load(tmp_path / "json")["redacted"] is True


def test_redacted_native_result_cannot_be_compared_with_iperf3(tmp_path):
    from flow.comparison import compare
    from flow.simulation import simulate

    native = simulate()
    iperf3 = {**native, "engine": "iperf 3.22.2"}
    shared = redacted(native)
    assert shared["engine"] == native["engine"] == "PiNT Flow TCP/1"
    file = tmp_path / "native.json"
    export(native, file, "json", redact=True)
    assert load(file)["engine"] == "PiNT Flow TCP/1"

    def refused(a, b):
        return any("engines" in reason for reason in compare(a, b)["reasons"])

    assert refused(shared, redacted(iperf3)) and refused(shared, iperf3)
    assert not refused(shared, native) and not refused(redacted(iperf3), iperf3)
    # Any other text might say something about the computer it came from.
    for name in (
        "iperf 3.22.2",
        "PiNT Flow TCP/1 on Lab-PC",
        "PiNT Flow TCP/",
        "x\nPiNT Flow TCP/1",
    ):
        assert redacted({**native, "engine": name})["engine"] == "redacted"


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "network.run/2"},
        {"units": {"rate": "Kbps"}},
        {"id": "abc"},
        {"clock": {}},
        {"started": "2026-12-19"},
        {"role": "admin"},
        {"source": "official"},
        {"elapsed": -10},
        {"summaries": []},
        {"pairing_key": "never"},
        {"config": {"engine_path": "evil"}},
    ],
)
def test_bad_native(change):
    with pytest.raises(ValueError):
        validate({**load(FIX), **change})


def test_invalid_geometry_and_scaling():
    r = load(FIX)
    r["intervals"][0]["end"] = 50
    with pytest.raises(ValueError, match="duration"):
        validate(r)
    r = load(FIX)
    r["summaries"][0]["mbps"] *= 1000
    with pytest.raises(ValueError, match="conversion"):
        validate(r)


def test_duplicate_keys_and_size(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"start":{}, "start":{}}')
    with pytest.raises(ValueError, match="duplicate"):
        load(path)
    with path.open("wb") as sink:
        sink.truncate((16 << 20) + 1)
    with pytest.raises(ValueError, match="size"):
        load(path)


@pytest.mark.parametrize(
    ("name", "opens"),
    [
        # iPerf3 before 3.14 writes these once per connection.
        ("sock_bufsize", True),
        ("sndbuf_actual", True),
        ("rcvbuf_actual", True),
        # Every version writes this twice in a server's report.
        ("target_bitrate", True),
        ("cookie", False),
        ("test_start", False),
    ],
)
def test_names_iperf3_repeats_itself(tmp_path, name, opens):
    path = tmp_path / "report.json"
    extra = f'"{name}": 1, "{name}": 2, '
    path.write_text(FIX.read_text().replace('"version"', extra + '"version"', 1))
    if opens:
        assert load(path)["summaries"] == load(FIX)["summaries"]
    else:
        with pytest.raises(ValueError, match="duplicate"):
            load(path)


def test_interrupted_export(tmp_path, monkeypatch):
    dest = tmp_path / "old"
    dest.write_text("keep")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr("flow.exchange.os.replace", fail)
    with pytest.raises(OSError):
        export(load(FIX), dest, "json")
    assert dest.read_text() == "keep" and list(tmp_path.iterdir()) == [dest]


def test_simulated_and_invalid_nested_data(tmp_path):
    stock = json.loads(FIX.read_bytes())
    stock["simulated"] = True
    path = tmp_path / "example.json"
    path.write_text(json.dumps(stock))
    data = load(path)
    assert data["source"] == "simulated"
    for change in (
        {"phases": [{"at": 0}]},
        {"config": {"dscp": 65}},
        {"legs": [{"raw": "attachment"}]},
        {
            "latency": {
                "samples": [{"phase": "idle", "status": "timeout", "rtt_ms": 0, "time": 1}]
            }
        },
    ):
        with pytest.raises(ValueError):
            validate({**data, **change})


def test_native_simulation_is_portable_and_inert(tmp_path):
    example = FIX.parents[1] / "flow-04-offline-example.json"
    record = load(example)
    assert record["engine"] == "PiNT Flow TCP/1"
    assert record["source"] == record["outcome"] == "simulated"
    assert [row["bytes"] for row in record["summaries"]] == [250_000, 248_750]
    dest = tmp_path / "run.json"
    export(record, dest, "json")
    assert json.loads(dest.read_bytes()) == json.loads(example.read_bytes())
    for status in ("cancelled", "partial", "failed"):
        export({**record, "outcome": status}, dest, "json")
        assert load(dest)["source"] == "simulated"


@pytest.mark.parametrize("prefix", ["", "PF1."])
def test_reject_private_invitations_and_contradictory_origin(tmp_path, prefix):
    record = load(FIX.parents[1] / "flow-04-offline-example.json")
    invitation = prefix + "0" * 64 + "." + "z" * 43
    dest = tmp_path / "run.json"
    for change in (
        {"notes": "Do not export " + invitation},
        {"extension": {invitation: 1}},
        {"extension": [{"invite": "private"}]},
        {"source": "live"},
        {"source": "live", "outcome": "partial"},
        {"source": "live", "outcome": "failed", "os": "unknown"},
        {"source": "live", "outcome": "cancelled", "path": {}},
        {"config": {**record["config"], "protocol": "UDP"}},
    ):
        altered = {**record, **change}
        dest.write_text("unmodified")
        with pytest.raises(ValueError):
            export(altered, dest, "json")
        assert dest.read_text() == "unmodified"
        dest.write_text(json.dumps(altered))
        with pytest.raises(ValueError):
            load(dest)


def test_generated_invitation_is_refused_before_a_group_starts():
    import threading
    from types import SimpleNamespace

    from flow.control import Controller
    from flow.model import Plan
    from flow.transport import Gate

    gate = SimpleNamespace(
        _lock=threading.Lock(), _tickets={}, _closed=False, _pin="0123456789abcdef" * 4
    )
    invitation = Gate.invite(gate)
    session = SimpleNamespace(closed=threading.Event(), job=None)
    with pytest.raises(ValueError, match="private invitations"):
        Controller.start(session, Plan(), ["client"], notes="Joined with " + invitation)
    record = load(FIX.parents[1] / "flow-04-offline-example.json")
    validate({**record, "notes": "SHA-256 " + "0" * 64 + ". Checked."})


@pytest.mark.parametrize("sample", ["burst-probe.json", "ceiling-probe.json"])
def test_av_examples_remain_simulated_on_stock_import(tmp_path, sample):
    from flow.comparison import compare

    example = Path(__file__).parents[1] / "flow" / "av" / "v1" / "examples" / sample
    renamed = tmp_path / "capture.json"
    renamed.write_bytes(example.read_bytes())
    record = load(renamed)
    assert record["source"] == "simulated"
    for redact in (False, True):
        saved = tmp_path / "saved.json"
        export(record, saved, "json", redact=redact)
        shared = load(saved)
        assert shared["source"] == "simulated"
        comparison = compare(shared, dict(record, source="live"))
        assert comparison["rows"][0]["delta"] is None
        assert any("Simulation" in reason for reason in comparison["reasons"])

    # A recording with similar settings and a different test identity is still unverified.
    data = json.loads(renamed.read_text())
    data["start"]["cookie"] = "unrelated"
    if "server_output_json" in data:
        data["server_output_json"]["start"]["cookie"] = "unrelated"
    renamed.write_text(json.dumps(data))
    assert load(renamed)["source"] == "imported"
