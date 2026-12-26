import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from flow.aggregate import aggregate, matrix, penalty
from flow.network import ROAMED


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


@pytest.mark.parametrize(
    "offset_ms,uncertainty_ms,overlap",
    [(18, 0.5, False), (10, 0, False), (8, 1, False), (8, 1.5, False), (4, 0.5, True)],
)
def test_short_receiver_intervals_need_common_time(offset_ms, uncertainty_ms, overlap):
    rows, ids = simulated()
    origin = datetime.fromisoformat(rows[0]["started"])
    for r, offset in zip(rows, (0, offset_ms)):
        # Each final interval lasts only 10 ms. Even disjoint windows can have
        # both boundaries within the usual 25 ms tolerance.
        r["clock"].update(offset_ms=0, uncertainty_ms=uncertainty_ms)
        start = origin + timedelta(seconds=1, milliseconds=offset)
        r["intervals"] = [
            dict(
                r["intervals"][0],
                seconds=0.01,
                bytes=100_000,
                mbps=80,
                start=1 + offset / 1000,
                end=1.01 + offset / 1000,
                start_utc=start.isoformat(),
                end_utc=(start + timedelta(milliseconds=10)).isoformat(),
            )
        ]
    group = aggregate(rows, ids)["directions"]["upload"]
    if overlap:
        assert group["mbps"] == pytest.approx(160, rel=0.0001)
    else:
        assert group["mbps"] is None and group["overlap_s"] == 0
        assert not group["contributors"]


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


def test_stopped_run_is_named_instead_of_blaming_timing():
    rows, ids = simulated(3)
    names = dict(zip(ids, ("Laptop", "Tablet", "Phone")))
    rows[2]["outcome"] = "cancelled"
    for kept, start in (
        (ids, "Subset or partial coverage. Check exclusions."),
        ([ids[0], ids[2]], "Need at least two clients with clocked receiver intervals."),
    ):
        group = aggregate([r for r in rows if r["endpoint_id"] in kept], kept, names=names)
        reason = group["directions"]["upload"]["reason"]
        assert reason == f"{start} Phone's run ended as cancelled."


def test_unavailable_rate_says_whose_timing_used_the_limit():
    rows, ids = simulated()

    def upload(*timing):
        for r, uncertainty in zip(rows, timing):
            r["source"] = "live"
            r["clock"]["uncertainty_ms"] = 2
            for i in r["intervals"]:
                i.pop("timing_source", None), i.pop("timing_uncertainty_ms", None)
                if uncertainty is not None:
                    i.update(timing_source="receiver-window", timing_uncertainty_ms=uncertainty)
        names = dict(zip(ids, ("Laptop", "Tablet")))
        return aggregate(rows, ids, names=names)["directions"]["upload"]

    # Neither client is over 25 ms, but the two together are.
    result = upload(12, 11.5)
    assert result["mbps"] is None and not result["excluded"]
    assert "Laptop 14.0 ms, Tablet 13.5 ms" in result["reason"]
    assert "must fit in 25 ms" in result["reason"]
    result = upload(12, 30)
    assert result["mbps"] is None and result["excluded"] == [ids[1]]
    assert "Laptop 14.0 ms, Tablet 32.0 ms" in result["reason"]
    assert "Laptop 14.0 ms, Tablet unknown" in upload(12, None)["reason"]
    result = upload(1, 1)
    assert result["mbps"] == 170 and result["reason"] == ""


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
    # A roam leaves the group complete, but the pair no longer compares two channels.
    b["warnings"] = ["Wired headroom uncertain.", f"Laptop B: {ROAMED}"]
    result = compare_groups(r, b)
    assert result["penalty_percent"]["upload"] is None
    assert result["warnings"] == [f"Repeat the separate group. Laptop B: {ROAMED}"]
    b["warnings"].pop()
    assert compare_groups(r, b)["warnings"] == []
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


@pytest.mark.parametrize("gap_ms", [21, 23, 24, 25])
def test_group_at_timing_limit_is_independent_of_start_time(gap_ms):
    rows, ids = simulated()
    origin = datetime.fromisoformat(rows[0]["started"])
    # The gap plus the two clock uncertainties is exactly the default 25 ms.
    for phase_ms in range(4):
        for extra_us in (0, 1):
            for index, record in enumerate(rows):
                record["clock"].update(offset_ms=0, uncertainty_ms=(25 - gap_ms) / 2)
                start = origin + timedelta(
                    milliseconds=phase_ms + index * gap_ms, microseconds=index * extra_us
                )
                for interval in record["intervals"]:
                    for key in ("start", "end"):
                        boundary = start + timedelta(seconds=interval[key])
                        interval[key + "_utc"] = boundary.isoformat()
            group = aggregate(rows, ids)["directions"]["upload"]
            if extra_us:
                assert group["mbps"] is None
            else:
                assert group["mbps"] == 170
                assert not group["partial"]
                assert group["excluded_s"] == pytest.approx(gap_ms / 1000, abs=1e-9)


def test_group_preserves_fractional_clock_bounds_and_serialises():
    rows, ids = simulated()
    rows[0]["clock"]["uncertainty_ms"] = 0.1
    rows[1]["clock"]["uncertainty_ms"] = 0
    group = aggregate(rows, ids, tolerance_ms=0.1)
    assert json.loads(json.dumps(group))["directions"]["upload"]["mbps"] == 170
    rows[1]["clock"]["offset_ms"] += 0.0001
    assert aggregate(rows, ids, tolerance_ms=0.1)["directions"]["upload"]["mbps"] is None
