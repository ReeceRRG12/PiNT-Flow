"""Only synchronised receiver counters contribute to group goodput."""

from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from .exchange import validate
from .network import ROAMED

USABLE = ("completed", "partial")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


def _seconds(utc):
    # Floating-point epoch seconds can move an exact 25 ms gap over the limit.
    # Keep UTC microseconds and clock offsets exact while matching intervals.
    return Decimal((datetime.fromisoformat(utc) - _EPOCH) // _MICROSECOND) / 1_000_000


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
    if r["outcome"] not in USABLE or r["source"] not in ("live", "simulated"):
        return []
    if uncertainty is None or clock["offset_ms"] is None or not clock["samples"]:
        return []
    offset = Decimal(str(clock["offset_ms"])) / 1000
    uncertainty = Decimal(str(uncertainty))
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
        combined = uncertainty + Decimal(str(timing or 0))
        if combined > tolerance:
            continue
        a, b = (_seconds(row[k]) - offset for k in ("start_utc", "end_utc"))
        if b <= a or abs(float(b - a) - row["seconds"]) > 0.0011:
            raise ValueError("Inconsistent UTC duration.")
        rows.append((a, b, combined / 1000, row))
    rows.sort(key=lambda x: x[0])
    if any(left[1] - right[0] > Decimal("0.00001") for left, right in zip(rows, rows[1:])):
        raise ValueError("Overlapping receiver counters.")
    return rows


def _timing(records, direction, tolerance, names):
    """Say how much of the limit each client's clock and engine timing takes up."""
    parts = []
    for k, r in records.items():
        if r["outcome"] not in USABLE:
            continue
        clock = r["clock"]["uncertainty_ms"]
        engine = [
            0 if r["source"] == "simulated" else row.get("timing_uncertainty_ms")
            for row in r["intervals"]
            if row["direction"] == direction
            and row["role"] == "receiver"
            and not row["omitted"]
        ]
        known = clock is not None and engine and None not in engine
        value = f"{clock + max(engine):.1f} ms" if known else "unknown"
        parts.append(f"{names[k]} {value}")
    if not parts:
        return ""
    return (
        f" Timing uncertainty: {', '.join(parts)}. For any two clients, both figures plus the "
        f"gap between their starts must fit in {tolerance:g} ms."
    )


def _direction(records, expected, direction, tolerance, names):
    tolerance = Decimal(str(tolerance))
    queues = {
        k: deque(rows) for k, r in records.items() if (rows := _rows(r, direction, tolerance))
    }
    excluded = sorted(set(expected) - queues.keys())
    ended = "".join(
        f" {names[k]}'s run ended as {r['outcome']}."
        for k, r in records.items()
        if r["outcome"] not in USABLE
    )
    timing = _timing(records, direction, tolerance, names)
    # Timing is only to blame if a run that finished was left out.
    late = any(k in records and records[k]["outcome"] in USABLE for k in excluded)
    why = ended + (timing if late else "")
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
        reason="Need at least two clients with clocked receiver intervals." + why,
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
    span = max(span, Decimal(str(expected_seconds)))
    limit = tolerance / 1000
    totals = defaultdict(int)
    elapsed = packets = lost = matched = 0
    counts = True
    while all(queues.values()):
        heads = [q[0] for q in queues.values()]
        # Include both endpoints' clock error in the pairwise budget.
        if max(a for a, _, _, _ in heads) - min(a for a, _, _, _ in heads) > limit:
            earliest = min(queues.values(), key=lambda q: q[0][0])
            earliest.popleft()
            continue
        # A short final interval can fit the tolerance without overlapping
        # another client's interval. Require overlap even at the clock limits,
        # rounding to UTC timestamp precision so touching edges stay separate.
        aligned = all(
            abs(a - c) + u + v <= limit
            and abs(b - d) + u + v <= limit
            and round(min(d - a, b - c) - u - v, 6) > 0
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
    excluded_seconds = max(0, span - elapsed)
    result["excluded_s"] = float(excluded_seconds)
    if not matched:
        result["reason"] = (
            "No receiver readings line up closely enough to combine." + ended + timing
        )
        return result
    elapsed = float(elapsed)
    rates = {k: 8 * n / elapsed / 1e6 for k, n in totals.items()}
    groups = defaultdict(float)
    for k, rate in rates.items():
        groups[records[k].get("label") or "Unassigned"] += rate
    partial = bool(
        excluded
        or excluded_seconds > limit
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
        reason="Subset or partial coverage. Check exclusions." + why if partial else "",
    )
    return result


def aggregate(
    records: list[dict],
    expected: list[str],
    tolerance_ms: float = 25,
    names: dict[str, str] | None = None,
) -> dict:
    """Combine receiver goodput. Optional names by participant ID make the reasons readable."""
    if (
        len(set(expected)) != len(expected)
        or type(tolerance_ms) not in (int, float)
        or not 0 <= tolerance_ms <= 100
    ):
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
    names = {k: (names or {}).get(k) or k[:8] for k in expected}
    return dict(
        expected=expected,
        missing=sorted(set(expected) - unique.keys()),
        tolerance_ms=tolerance_ms,
        latency={k: r.get("latency", {}).get("stats") for k, r in unique.items()},
        directions={
            d: _direction(unique, expected, d, tolerance_ms, names) for d in sorted(directions)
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
        # A client that roamed may have left the channel this pair is meant to compare.
        warnings = [
            f"Repeat the {name} group. {note}"
            for name, g in (("shared", shared), ("separate", separate))
            for note in g.get("warnings") or []
            if ROAMED in note
        ]
        result = {}
        for key, a in shared["directions"].items():
            if key not in ("upload", "download"):
                raise ValueError("Invalid direction")
            b = separate["directions"].get(key, {})
            result[key] = (
                None
                if warnings or a.get("partial", True) or b.get("partial", True)
                else penalty(a.get("mbps"), b.get("mbps"))
            )
        return {
            "schema": "network.penalty/1",
            "source": shared["source"],
            "penalty_percent": result,
            "warnings": warnings,
        }
    except (AttributeError, TypeError, KeyError) as e:
        raise ValueError("Malformed group evidence.") from e
