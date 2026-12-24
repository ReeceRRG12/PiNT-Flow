"""Like-for-like run comparisons. All changes are relative to the baseline."""

from math import isclose, isfinite
from statistics import median

from .native_protocol import window_fits
from .network import ROAMED


def _number(value):
    return type(value) in (float, int) and 0 <= value <= 1e15 and isfinite(value)


def _native(record):
    return str(record.get("engine", "")).startswith("PiNT Flow TCP/")


def _window(seconds, record):
    config = record["config"]
    if not _number(seconds) or seconds <= 0:
        return False
    if _native(record):
        # This range includes draining the link after the last write.
        return window_fits(seconds, config["duration"])
    return isclose(config["duration"], seconds, abs_tol=0.05, rel_tol=0.01)


def summarise(record: dict) -> dict:
    """Return separate medians and ranges for each direction and measurement role."""
    rows = {}
    summaries = record.get("summaries") or []
    for direction in ("upload", "download"):
        for role in ("receiver", "sender"):
            group = [
                s
                for s in summaries
                if s.get("direction") == direction and s.get("role") == role
            ]
            if not group:
                continue
            rates = [s["mbps"] for s in group if _number(s.get("mbps"))]
            rows[direction, role] = {
                "count": len(rates),
                "missing": len(group) - len(rates),
                "median": median(rates) if rates else None,
                "low": min(rates, default=None),
                "high": max(rates, default=None),
                "seconds": [s.get("seconds") for s in group],
            }
    return rows


def _reasons(a, b):
    if any(r.get("outcome") != "completed" for r in (a, b)):
        yield "Only completed tests can be compared."
    if (a.get("source") == "simulated") != (b.get("source") == "simulated"):
        yield "Simulation and measured data cannot be compared."
    if a.get("engine") != b.get("engine") and any(_native(r) for r in (a, b)):
        yield "The native measurement engines or protocols differ."
    left, right = a.get("config") or {}, b.get("config") or {}
    for key in ("protocol", "direction", "duration", "warmup"):
        if left.get(key) is None or right.get(key) is None:
            yield f"Unknown {key}."
        elif left[key] != right[key]:
            yield f"Different {key}."


def _conditions(r):
    fields = {**(r.get("config") or {})}
    for key in (
        "engine",
        "os",
        "endpoint_id",
        "profile_revision",
        "label",
        "source",
        "group_id",
        "experiment_id",
    ):
        fields[key] = r.get(key)
    for key in ("interface", "kind", "source", "destination", "speed_mbps", "wifi"):
        fields["path " + key] = (r.get("path") or {}).get(key)
    for key in ("source", "destination"):
        fields["observed " + key] = (r.get("observed") or {}).get(key)
    fields["Wi-Fi roam"] = ROAMED in (r.get("warnings") or [])
    # Waiting for the last data lowers a native rate, although the settings are the same.
    planned = fields.get("duration")
    fields["late finish"] = _native(r) and any(
        _number(s.get("seconds")) and _number(planned) and s["seconds"] > planned + 1
        for s in r.get("summaries") or []
    )
    return fields


def compare(baseline: dict, selected: dict) -> dict:
    """Allow iPerf3 timer jitter of 50 ms or 1% against the same planned window.

    Never pool the two records, opposite directions, or sender and receiver values.
    """
    a, b = _conditions(baseline), _conditions(selected)
    changes = {
        k: (a.get(k), b.get(k)) for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)
    }
    # Not knowing isn't a change. Flow tests on a Mac didn't save either of these before 0.6.3.
    for key, unknown in (("path kind", "Unknown"), ("path speed_mbps", None)):
        if unknown in changes.get(key, ()):
            del changes[key]
    reasons = list(_reasons(baseline, selected))
    left, right = summarise(baseline), summarise(selected)
    rows = []
    for key in sorted(left.keys() | right.keys()):
        old, new = left.get(key), right.get(key)
        delta = percent = None
        reason = ""
        if not old or not new or old["missing"] or new["missing"]:
            reason = "Missing measurement"
        elif not reasons:
            duration = a.get("duration")
            runs = ((baseline, old), (selected, new))
            if (
                not _number(duration)
                or duration == 0
                or not all(_window(s, run) for run, row in runs for s in row["seconds"])
            ):
                reason = "Incompatible measured windows"
            else:
                delta = new["median"] - old["median"]
                if old["median"]:
                    percent = 100 * delta / old["median"]
                else:
                    reason = "Zero baseline"
        rows.append(
            {
                "direction": key[0],
                "role": key[1],
                "baseline": old,
                "selected": new,
                "delta": delta,
                "percent": percent,
                "reason": reason,
            }
        )
    if not rows:
        reasons.append("No measured throughput summaries.")
    return {"rows": rows, "changes": changes, "reasons": reasons}
