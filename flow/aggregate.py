"""Only synchronised receiver counters contribute to group goodput."""

from collections import defaultdict, deque
from datetime import datetime

from .exchange import validate


def penalty(shared, separate) -> float | None:
    if (
        not all(type(v) in (int, float) and 0 <= v <= 1e20 for v in (shared, separate))
        or separate == 0
    ):
        return None
    return 100 * (1 - shared / separate)


def matrix(warmup=10, duration=120, repetitions=5) -> list[dict]:
    result = []
    for band, a, b in (("5 GHz", 36, 44), ("2.4 GHz", 1, 11)):
        for workload in ("TCP capacity", "UDP small packets"):
            for rep in range(1, repetitions + 1):
                scenarios = [
                    ("A only", [a, None]),
                    ("B only", [None, a]),
                    ("B idle", [a, a]),
                    ("shared", [a, a]),
                    ("separate", [a, b]),
                ]
                for case, channels in scenarios[:: 1 if rep % 2 else -1]:
                    result.append(
                        dict(
                            band=band,
                            width_mhz=20,
                            channels=channels,
                            scenario=case,
                            workload=workload,
                            repetition=rep,
                            warmup=warmup,
                            duration=duration,
                        )
                    )
    return result


def _rows(r, direction, tolerance):
    clock = r["clock"]
    uncertainty = clock["uncertainty_ms"]
    if r["outcome"] not in ("completed", "partial") or r["source"] not in ("live", "simulated"):
        return []
    if (
        uncertainty is None
        or uncertainty > tolerance
        or clock["offset_ms"] is None
        or not clock["samples"]
    ):
        return []
    rows = []
    for row in r["intervals"]:
        if (
            row["omitted"]
            or row["direction"] != direction
            or row["role"] != "receiver"
            or not row["start_utc"]
        ):
            continue
        # A successful clock exchange alone says nothing about engine setup time.
        timing = row.get("timing_uncertainty_ms")
        if r["source"] == "live" and (
            timing is None
            or row.get("timing_source") not in ("client-start", "receiver-window")
        ):
            continue
        combined = uncertainty + (timing or 0)
        if combined > tolerance:
            continue
        a, b = (
            datetime.fromisoformat(row[k]).timestamp() - clock["offset_ms"] / 1000
            for k in ("start_utc", "end_utc")
        )
        if b <= a or abs(b - a - row["seconds"]) > 0.0011:
            raise ValueError("Inconsistent UTC duration.")
        rows.append((a, b, combined / 1000, row))
    rows.sort(key=lambda x: x[0])
    if any(left[1] - right[0] > 0.00001 for left, right in zip(rows, rows[1:])):
        raise ValueError("Overlapping receiver counters.")
    return rows


def _direction(records, expected, direction, tolerance):
    queues = {
        k: deque(rows) for k, r in records.items() if (rows := _rows(r, direction, tolerance))
    }
    excluded = sorted(set(expected) - queues.keys())
    result = dict(
        mbps=None,
        ap_mbps={},
        client_mbps={},
        contributors=[],
        excluded=excluded,
        partial=True,
        overlap_s=0,
        excluded_s=None,
        loss_percent=None,
        reason="Need at least two clients with clocked receiver intervals.",
    )
    if len(queues) < 2:
        return result
    span = max(q[-1][1] for q in queues.values()) - min(q[0][0] for q in queues.values())
    # Identical leading/trailing gaps across all stations are invisible in the
    # surviving span. Compare against both the plan and receiver summaries.
    expected_seconds = max(
        max(
            records[k]["config"].get("duration", 0)
            * records[k]["config"].get("repetitions", 1),
            sum(
                s["seconds"]
                for s in records[k]["summaries"]
                if s["direction"] == direction and s["role"] == "receiver"
            ),
        )
        for k in queues
    )
    span = max(span, expected_seconds)
    totals = defaultdict(int)
    elapsed = packets = lost = matched = 0
    counts = True
    while all(queues.values()):
        heads = [q[0] for q in queues.values()]
        # Include both endpoints' clock error in the pairwise budget.
        if max(a for a, _, _, _ in heads) - min(a for a, _, _, _ in heads) > tolerance / 1000:
            earliest = min(queues.values(), key=lambda q: q[0][0])
            earliest.popleft()
            continue
        aligned = all(
            abs(a - c) + u + v <= tolerance / 1000
            and abs(b - d) + u + v <= tolerance / 1000
            and row.get("repetition", 1) == other.get("repetition", 1)
            for i, (a, b, u, row) in enumerate(heads)
            for c, d, v, other in heads[:i]
        )
        if not aligned:
            min(queues.values(), key=lambda q: q[0][1]).popleft()
            continue
        elapsed += sum(b - a for a, b, _, _ in heads) / len(heads)
        matched += 1
        for key, queue in queues.items():
            row = queue.popleft()[3]
            totals[key] += row["bytes"]
            if row.get("packets") is None or row.get("lost_packets") is None:
                counts = False
            else:
                packets += row["packets"]
                lost += row["lost_packets"]
    result["excluded_s"] = max(0, span - elapsed)
    if not matched:
        result["reason"] = "No matching receiver boundaries within clock tolerance."
        return result
    rates = {k: 8 * n / elapsed / 1e6 for k, n in totals.items()}
    groups = defaultdict(float)
    for k, rate in rates.items():
        groups[records[k].get("label") or "Unassigned"] += rate
    partial = bool(
        excluded
        or result["excluded_s"] > tolerance / 1000
        or any(r["outcome"] != "completed" for r in records.values())
    )
    result.update(
        mbps=8 * sum(totals.values()) / elapsed / 1e6,
        ap_mbps=dict(groups),
        client_mbps=rates,
        contributors=list(totals),
        partial=partial,
        overlap_s=elapsed,
        matched=matched,
        loss_percent=100 * lost / packets if counts and packets else None,
        reason="Subset or partial coverage. Check exclusions." if partial else "",
    )
    return result


def aggregate(records: list[dict], expected: list[str], tolerance_ms: float = 25) -> dict:
    if len(set(expected)) != len(expected) or not 0 <= tolerance_ms <= 100:
        raise ValueError("Check participant IDs and clock tolerance (0 to 100 ms).")
    unique = {}
    groups = set()
    directions = set()
    run_ids = set()
    for r in records:
        validate(r)
        k = r["endpoint_id"]
        if unique.get(k) == r:
            continue
        if k not in expected or k in unique or r["id"] in run_ids:
            raise ValueError("Unexpected participant or conflicting run.")
        unique[k] = r
        run_ids.add(r["id"])
        groups.add(
            (r["source"], r["group_id"], r["experiment_id"], r["config"].get("protocol"))
        )
        directions.update(i["direction"] for i in r["summaries"] + r["intervals"])
    if len(groups) > 1:
        raise ValueError("Mixed provenance, experiment, group or protocol.")
    return dict(
        expected=expected,
        missing=sorted(set(expected) - unique.keys()),
        tolerance_ms=tolerance_ms,
        latency={k: r.get("latency", {}).get("stats") for k, r in unique.items()},
        directions={
            d: _direction(unique, expected, d, tolerance_ms) for d in sorted(directions)
        },
    )


def compare_groups(shared, separate):
    """The operator selects a matched pair. Never infer the RF configuration."""
    try:
        if any(g["schema"] != "network.group/1" or g["missing"] for g in (shared, separate)):
            raise ValueError("Group unavailable or incomplete.")
        if (
            any(
                shared[k] != separate[k]
                for k in ("experiment_id", "source", "settings", "server_id")
            )
            or set(shared["expected"]) != set(separate["expected"])
            or shared["group_id"] == separate["group_id"]
        ):
            raise ValueError("Different conditions or duplicate evidence.")
        result = {}
        for key, a in shared["directions"].items():
            if key not in ("upload", "download"):
                raise ValueError("Invalid direction")
            b = separate["directions"].get(key, {})
            result[key] = (
                None
                if a.get("partial", True) or b.get("partial", True)
                else penalty(a.get("mbps"), b.get("mbps"))
            )
        return {
            "schema": "network.penalty/1",
            "source": shared["source"],
            "penalty_percent": result,
        }
    except (AttributeError, TypeError, KeyError) as e:
        raise ValueError("Malformed group evidence.") from e
