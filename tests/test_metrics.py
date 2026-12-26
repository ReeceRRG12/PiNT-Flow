"""Synthetic, hand-calculated reference records and optional stock measurements."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from flow.engine import discover
from flow.exchange import load
from flow.metrics import Stream, parse
from flow.process import Managed

FIXTURES = Path(__file__).parent / "fixtures" / "v1"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def test_sum_only_once():
    result = parse(fixture("tcp-forward"))
    (summary,) = result["summaries"]
    assert result["protocol"] == "TCP" and result["direction"] == "upload"
    assert summary == {
        "direction": "upload",
        "mbps": 100,
        "seconds": 10,
        "bytes": 125_000_000,
        "role": "receiver",
        "retransmits": 3,
    }
    assert result["observed"] == {"source": "192.0.2.1", "destination": "192.0.2.2"}
    (point,) = result["intervals"]
    assert point["role"] == "sender" and point["bytes"] == 126_000_000


def test_server_evidence_overrides_sender_intervals():
    data = fixture("tcp-forward")
    peer = data["server_output_json"] = fixture("tcp-forward")
    peer["start"]["accepted_connection"] = {"host": "192.0.2.1"}
    peer["intervals"][0]["sum"].update(sender=False, bytes=125_000_000)
    (row,) = parse(data)["intervals"]
    assert row["role"] == "receiver" and row["mbps"] == 100
    peer["start"]["cookie"] = "unrelated"
    with pytest.raises(ValueError, match="different test"):
        parse(data)


def test_final_only_reverse():
    data = fixture("tcp-reverse-final")
    result = parse(data)
    assert result["intervals"] == []
    assert result["summaries"][0]["mbps"] == 20
    assert result["direction"] == "download"
    assert "retransmits" not in result["summaries"][0]
    with pytest.raises(ValueError, match="direction"):
        parse(data, "upload")


def test_stream_bidir_with_fragmented_reads(live_io):
    stream = Stream("bidir")
    updates = []
    script = """from pathlib import Path
import sys, time
data = Path(sys.argv[1]).read_bytes()
sys.stdout.buffer.write(data[:45])
sys.stdout.flush()
time.sleep(0.05)
sys.stdout.buffer.write(data[45:])"""
    process = Managed(
        [sys.executable, "-c", script, str(FIXTURES / "bidir.ndjson")],
        lambda line: updates.extend(stream.feed(line)),
    ).start()
    try:
        assert process.wait(5) == 0 and not process.error
    finally:
        process.stop()
    result = stream.finish()
    assert result["intervals"] == updates
    assert [p["omitted"] for p in updates] == [True, True, False, False]
    assert [p["start"] for p in updates] == [-1, -1, 0, 0]
    assert [(s["direction"], s["mbps"]) for s in result["summaries"]] == [
        ("upload", 80),
        ("download", 90),
    ]
    assert [p["role"] for p in updates[2:]] == ["sender", "receiver"]


def test_repeated_last_interval_keeps_iperf3s_own_reason():
    stream = Stream("upload")
    data = fixture("tcp-forward")

    def feed(event, value):
        return stream.feed(json.dumps({"event": event, "data": value}))

    feed("start", data["start"])
    last = {"sum": {"start": 0, "end": 1, "seconds": 1, "bytes": 1_000_000, "sender": True}}
    assert len(feed("interval", last)) == 1
    # iPerf3 prints it again when the server stops, just before it says why.
    assert feed("interval", last) == []
    with pytest.raises(ValueError, match="server has terminated"):
        feed("error", "the server has terminated")
    assert len(stream.intervals) == 1
    for start, end in ((0, 2), (0.5, 1), (0.5, 1.5)):
        stream = Stream("upload")
        feed("start", data["start"])
        feed("interval", last)
        changed = {"sum": {**last["sum"], "start": start, "end": end, "seconds": end - start}}
        with pytest.raises(ValueError, match="Overlapping"):
            feed("interval", changed)


@pytest.mark.parametrize(
    "change",
    [{"bytes": 120_000_000}, {"sender": False}, {"retransmits": 1}, {"bits_per_second": 0}],
)
def test_conflicting_interval_import(tmp_path, change):
    data = fixture("tcp-forward")
    (first,) = data["intervals"]
    other = {**first, "sum": {**first["sum"], **change}}
    path = tmp_path / "stock.json"
    for rows in ([first, other], [other, first]):
        path.write_text(json.dumps({**data, "intervals": rows}))
        with pytest.raises(ValueError, match="Conflicting iPerf3 intervals"):
            load(path)


@pytest.mark.parametrize(
    "loss,error", [(2, "Conflicting iPerf3 intervals"), (True, "Invalid iPerf3 lost packets")]
)
def test_repeated_udp_interval(loss, error):
    stream = Stream("bidir")
    data = fixture("udp")
    data["start"]["test_start"]["bidir"] = 1
    interval = data["intervals"][0]
    reverse = {**interval["sum"], "sender": False, "lost_packets": 1}
    interval["sum_bidir_reverse"] = reverse

    def feed(event, value):
        return stream.feed(json.dumps({"event": event, "data": value}))

    feed("start", data["start"])
    assert len(feed("interval", interval)) == 2
    assert feed("interval", interval) == []
    # True compares equal to 1, but is not a valid packet count.
    reverse["lost_packets"] = loss
    with pytest.raises(ValueError, match=error):
        feed("interval", interval)
    assert len(stream.intervals) == 2
    with pytest.raises(ValueError, match=error):
        stream.finish()


def test_two_way_file_without_iperf3s_flag():
    """iPerf3 3.11 and 3.12 name the second direction but don't say the test was two-way."""
    events = [json.loads(s) for s in (FIXTURES / "bidir.ndjson").read_text().splitlines()]
    data = {
        "start": events[0]["data"],
        "intervals": [e["data"] for e in events[1:-1]],
        "end": events[-1]["data"],
    }
    del data["start"]["test_start"]["bidir"]
    result = parse(data)
    assert result["direction"] == "bidir"
    assert [(s["direction"], s["mbps"]) for s in result["summaries"]] == [
        ("upload", 80),
        ("download", 90),
    ]


def test_two_way_udp_file_with_combined_totals_keeps_both_directions():
    data = fixture("udp")
    total = data["end"]["sum"]
    for part in (*data["intervals"], data["end"]):
        part["sum_bidir_reverse"] = {**part["sum"], "sender": False}
    data["end"] = {"sum": total, "sum_bidir_reverse": data["end"]["sum_bidir_reverse"]}
    result = parse(data)
    assert [s["direction"] for s in result["summaries"]] == ["upload", "download"]
    assert "Download has sender data only" in " ".join(result["warnings"])


def test_mixed_boundary_stays_a_gap():
    data = fixture("tcp-forward")
    data["start"]["test_start"]["omit"] = 1
    data["intervals"][0]["sum"].update(start=0.504, end=0.501, seconds=1.005)
    result = parse(data)
    assert not result["intervals"] and "warm-up" in result["warnings"][0]


def test_udp_loss_receiver_only():
    data = fixture("udp")
    result = parse(data)
    (summary,) = result["summaries"]
    assert summary["role"] == "receiver" and summary["mbps"] == 7.84
    assert summary["packets"] == 1000 and summary["lost_packets"] == 20
    assert summary["loss_percent"] == 2 and summary["jitter_ms"] == 0.115
    assert "lost_packets" not in result["intervals"][0]
    del data["end"]["sum_received"]
    result = parse(data)
    (summary,) = result["summaries"]
    assert summary["role"] == "sender" and summary["mbps"] == 8
    assert "lost_packets" not in summary and "jitter_ms" not in summary
    assert result["warnings"]
    del data["end"]["sum_sent"]
    assert parse(data)["summaries"][0]["role"] == "sender"


def test_late_packet_leaves_loss_unavailable():
    # A packet overtaken at a report boundary gives losses of 1 and then -1. None was lost.
    data = fixture("udp")
    data["start"]["test_start"]["reverse"] = 1
    row = data["intervals"][0]["sum"]
    row.update(sender=False, packets=100, jitter_ms=0.1)
    late = {**row, "start": row["end"], "end": row["end"] + row["seconds"]}
    row.update(lost_packets=1, lost_percent=1)
    late.update(lost_packets=-1, lost_percent=-1)
    data["intervals"].append({"sum": late})
    first, second = parse(data)["intervals"]
    assert first["lost_packets"] == 1 and first["loss_percent"] == 1
    assert "lost_packets" not in second and "loss_percent" not in second
    assert second["packets"] == 100 and second["jitter_ms"] == 0.1
    assert parse(data)["summaries"][0]["lost_packets"] == 20
    # After a warm-up, even the total can come out below zero.
    data["end"]["sum_received"].update(lost_packets=-1, lost_percent=-0.1)
    result = parse(data)
    assert "lost_packets" not in result["summaries"][0]
    assert result["summaries"][0]["mbps"] == 7.84
    assert any("loss is unavailable" in w for w in result["warnings"])


def test_partial_and_error():
    events = (FIXTURES / "truncated.ndjson").read_text().splitlines()
    for last in ("", events[-1], '{"event":"error","data":"connection lost"}'):
        stream = Stream()
        for line in events[:-1]:
            stream.feed(line)
        if last:
            with pytest.raises(ValueError):
                stream.feed(last)
        assert stream.intervals[0]["bytes"] == 512
        with pytest.raises(ValueError):
            stream.finish()
    with pytest.raises(ValueError):
        parse(fixture("malformed"))
    with pytest.raises(ValueError, match="busy"):
        parse({"error": "server busy"})


@pytest.mark.parametrize(
    "key,value",
    [
        ("bytes", "100"),
        ("bytes", True),
        ("bytes", 1.2),
        ("bytes", None),
        ("seconds", 0),
        ("seconds", float("nan")),
        ("bits_per_second", float("inf")),
        ("lost_percent", 120),
        ("jitter_ms", -1),
        ("lost_packets", 1001),
        ("lost_packets", "-1"),
        ("lost_packets", float("-inf")),
        ("packets", -1),
    ],
)
def test_invalid_metric(key, value):
    data = fixture("udp")
    data["end"]["sum_received"][key] = value
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize(
    "flags,expected",
    [
        (["-u", "-l", "800", "-R"], ["download"]),
        (["--bidir", "-P", "2", "-O", "1"], ["upload", "download"]),
        (["-u", "-l", "800", "--bidir"], ["upload", "download"]),
    ],
)
def test_live_stream(flags, expected, loopback_server):
    path = os.environ.get("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Real loopback requires FLOW_TEST_ENGINE")
    engine = discover(path)
    if (
        not engine.supports("--json-stream")
        or "--bidir" in flags
        and not engine.supports("--bidir")
    ):
        pytest.skip("This engine lacks the requested flags")
    if os.name == "nt" and {"-u", "--bidir"} <= set(flags):
        pytest.skip("iPerf3 on Windows can only serve one UDP stream at a time")
    with loopback_server(engine) as port:
        client = subprocess.run(
            [
                path,
                "-c",
                "127.0.0.1",
                "-p",
                str(port),
                "-t",
                "1",
                "-i",
                "0.5",
                "-b",
                "2M",
                "--json-stream",
                *flags,
            ],
            text=True,
            capture_output=True,
            timeout=7,
        )
        assert client.returncode == 0, (
            f"iPerf3 on port {port} exited {client.returncode}. "
            f"stdout: {client.stdout[-2048:]} stderr: {client.stderr[-2048:]}"
        )
    stream = Stream()
    for line in client.stdout.splitlines():
        stream.feed(line)
    result = stream.finish()
    assert [r["direction"] for r in result["summaries"]] == expected
    for row in result["summaries"]:
        assert row["role"] == "receiver" and row["mbps"] > 0
        if "-u" in flags:
            assert row["packets"] > 0 and row["jitter_ms"] >= 0
