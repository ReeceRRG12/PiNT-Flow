import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from flow.aggregate import aggregate, matrix, penalty


def simulated(n=2):
    paths = sorted(
        (Path(__file__).parents[1] / "docs/integration/examples").glob(
            "simulated-client-*.json"
        )
    )
    rows = []
    for i in range(n):
        r = json.loads(paths[i % 2].read_text())
        r.update(id=str(uuid4()), endpoint_id=str(uuid4()))
        rows.append(r)
    return rows, [r["endpoint_id"] for r in rows]


def test_simulated_four():
    rows, ids = simulated(4)
    rows[0]["outcome"] = "failed"
    result = aggregate(rows[1:] + [rows[1]], ids)
    assert result["missing"] == ids[:1]
    group = result["directions"]["upload"]
    assert group["mbps"] == 260 and group["partial"]
    assert group["ap_mbps"] == {"SIMULATED AP-A": 80, "SIMULATED AP-B": 180}
    assert aggregate(rows, ids)["directions"]["upload"]["excluded"] == ids[:1]
    rows[0]["outcome"] = "completed"
    assert aggregate(rows, ids)["directions"]["upload"]["mbps"] == 340


def test_late_client_and_gap():
    rows, ids = simulated()
    for r, offset in zip(rows, (0, 5)):
        start = datetime.fromisoformat(r["started"])
        metric = r["summaries"][0]
        metric.update(seconds=10, bytes=metric["bytes"] * 5)
        row = r["intervals"][0]
        r["intervals"] = [
            dict(
                row,
                start=t,
                end=t + 1,
                start_utc=(start + timedelta(seconds=t)).isoformat(),
                end_utc=(start + timedelta(seconds=t + 1)).isoformat(),
            )
            for t in range(offset, offset + 10)
        ]

    def group():
        return aggregate(rows, ids)["directions"]["upload"]

    assert group()["overlap_s"] == 5 and group()["mbps"] == 170
    rows[0]["intervals"][6]["omitted"] = True
    assert group()["overlap_s"] == 4 and group()["excluded_s"] == 11
    for r in rows:
        r["intervals"] = []
    assert group()["mbps"] is None


def test_skew_and_weighted_loss():
    rows, ids = simulated()
    for i, r in enumerate(rows):
        r["config"]["protocol"] = "UDP"
        for row in r["intervals"]:
            row.update(packets=100 * (1 + i), lost_packets=3 * i)

    def group():
        return aggregate(rows, ids)["directions"]["upload"]

    assert group()["loss_percent"] == 1
    rows[1]["clock"]["offset_ms"] = 100
    assert group()["mbps"] is None
    rows[1]["clock"]["uncertainty_ms"] = None
    assert group()["mbps"] is None
    rows[1]["source"] = "live"
    with pytest.raises(ValueError):
        group()


def test_no_sender_sum_and_no_duplicates():
    rows, ids = simulated()
    for row in rows[0]["intervals"]:
        row["role"] = "sender"
    assert aggregate(rows, ids)["directions"]["upload"]["mbps"] is None
    rows[1]["intervals"] *= 2
    with pytest.raises(ValueError):
        aggregate(rows, ids)


def test_worksheet():
    assert penalty(170, 200) == pytest.approx(15)
    assert penalty(1, 0) is None and penalty(None, 200) is None
    tests = matrix()
    assert len(tests) == 100 and tests[4]["channels"] == [36, 44]
    assert tests[5]["channels"] == [36, 44] and tests[54]["channels"] == [1, 11]


def test_groups():
    from flow.aggregate import compare_groups

    r = dict(
        schema="network.group/1",
        source="simulated",
        expected=["a", "b"],
        missing=[],
        settings={},
        server_id="s",
        experiment_id="e",
        group_id="one",
        directions={"upload": {"partial": False, "mbps": 170}},
    )
    b = {**r, "group_id": "two", "directions": {"upload": {"partial": False, "mbps": 200}}}
    assert round(compare_groups(r, b)["penalty_percent"]["upload"]) == 15
    b["directions"]["upload"]["partial"] = True
    assert compare_groups(r, b)["penalty_percent"]["upload"] is None


@pytest.mark.parametrize("cut", [0, 1])
def test_shared_missing_edge_is_partial(cut):
    rows, ids = simulated()
    for record in rows:
        record["intervals"].pop(cut)
    group = aggregate(rows, ids)["directions"]["upload"]
    assert group["partial"] and group["overlap_s"] == 1 and group["excluded_s"] == 1
    assert group["mbps"] == 170


def test_engine_bracket_and_clock_both_count():
    from flow.runner import receiver_bounds

    rows, ids = simulated()
    entry = {"launch_at": 0, "engine_start": 0.002, "output_at": 2.08}
    bounds = receiver_bounds(entry, rows[0]["intervals"], 0)
    assert bounds["upload"]["uncertainty_ms"] == pytest.approx(40)
    assert bounds["upload"]["origin"] == pytest.approx(0.04)
    for r in rows:
        # Exercise the live-data policy on synthetic, in-memory copies only.
        r["source"] = "live"

    def result():
        return aggregate(rows, ids)["directions"]["upload"]["mbps"]

    assert result() is None
    for uncertainty in (1, 15):
        for r in rows:
            for i in r["intervals"]:
                i.update(timing_source="receiver-window", timing_uncertainty_ms=uncertainty)
        assert result() == (170 if uncertainty == 1 else None)
