"""Read-only AV v1 evidence. Nothing here grants approval or replays a plan."""

import json
from math import ceil, isclose

from .av.evidence import blank
from .av.live import Link
from .av.plan import (
    CRITERIA,
    LIMITS,
    PROFILES,
    SCENARIOS,
    SEQUENCE,
    SUPERVISION,
    TRANSPORT,
    Settings,
)
from .av.session import _result
from .exchange import _check, _num, _timestamp, _tree

AV_MAX_BYTES = 256 * 1024
_INTERRUPTED = ("cancelled", "stopped", "inconclusive")
_INTERVAL = {"start_s", "end_s", "receiver_mbps", "lost_packets", "loss_percent", "jitter_ms"}
_TRIAL = set(blank("", 0, 0))


def _unique(items):
    obj = dict(items)
    _check(len(items) == len(obj), "duplicate JSON key")
    return obj


def _text(value, limit):
    _check(isinstance(value, str) and len(value) <= limit and value.isprintable(), "AV text")


def _origin(record, settings):
    source, scenario = record.get("source"), record.get("scenario")
    origin = dict(source=source, scenario=scenario)
    if source == "simulated":
        _text(scenario, 128)
        _check(scenario.strip(), "simulation scenario")
        return origin

    _check(source == "live" and scenario is None, "AV source")
    m = record.get("measurement")
    keys = {"client_ip", "peer_ip", "port", "control_port", "started_utc", "supervised_by"}
    _check(isinstance(m, dict) and m.keys() == keys, "live AV measurement")
    _check(all(isinstance(m[k], str) for k in ("client_ip", "peer_ip")), "IPv4 addresses")
    Link(m["client_ip"], m["peer_ip"], m["port"], m["control_port"]).validate()
    _check(_timestamp(m["started_utc"]), "live AV start time")
    supervisor = "peer" if settings.iperf_direction == "upload" else "client"
    _check(m["supervised_by"] == supervisor, "AV receiver")
    return origin | {"measurement": m}


def _trial(t):
    _check(isinstance(t, dict) and t.keys() == _TRIAL, "AV trial fields")
    _text(t["reason"], 2048)
    _num(t["requested_mbps"], "AV request", minimum=1, count=True)
    _num(t["duration_s"], "AV duration", minimum=1, count=True)
    _num(t["observed_s"], "AV observation", maximum=t["duration_s"])
    _check(t["status"] in (*_INTERRUPTED, "clean", "borderline", "failed"), "AV status")
    worst = t["worst_interval"]
    if worst is not None:
        _check(isinstance(worst, dict) and worst.keys() == _INTERVAL, "worst interval fields")
        _num(worst["start_s"], "interval start")
        _num(worst["end_s"], "interval end")
        _check(worst["start_s"] < worst["end_s"], "interval timing")

    for row in (t, worst):
        if row is None:
            continue
        for key in ("receiver_mbps", "lost_packets", "loss_percent", "jitter_ms"):
            if row[key] is not None:
                _num(row[key], key, count=key == "lost_packets")
        if row["loss_percent"] is not None:
            _check(row["loss_percent"] <= 100, "receiver loss")
    if t["sender_mbps"] is not None:
        _num(t["sender_mbps"], "sender rate")
    if t["status"] not in _INTERRUPTED:
        _scored_trial(t, worst)


def _scored_trial(t, worst):
    """Check what survives v1 scoring before a trial can advance the sequence."""
    rate, duration = t["requested_mbps"], t["duration_s"]
    sender, receiver = t["sender_mbps"], t["receiver_mbps"]
    _check(
        worst is not None
        and t["observed_s"] == duration
        and sender is not None
        and sender >= rate * CRITERIA["min_sender_percent"] / 100
        and receiver is not None,
        "scored AV window",
    )
    for row in (t, worst):
        _check(
            row["lost_packets"] is not None
            and row["loss_percent"] is not None
            and row["jitter_ms"] is not None
            and (row["lost_packets"] or row["loss_percent"] <= 0.00001),
            "scored AV receiver diagnostics",
        )

    # v1 stores rates, not the two clocks or byte counts. Check only contradictions
    # that hold across the entire 50 ms tolerance on each clock.
    low, high = duration - 0.05, duration + 0.05
    _check(receiver * low <= sender * high + 1e-8, "AV receiver total")
    # The final loss denominator is sender packets. Interval packet counts are
    # unavailable. Match the writer's 0.00001 percentage point tolerance.
    lost_mbit = t["lost_packets"] * TRANSPORT["payload_bytes"] * 8 / 1_000_000
    _check(
        100 * lost_mbit / (sender * high) - 0.00001
        <= t["loss_percent"]
        <= 100 * lost_mbit / (sender * low) + 0.00001,
        "AV packet loss",
    )

    _interval_bounds(t, worst)
    # A failed trial may have missed the throughput floor in a different
    # interval. v1 retains only the interval ranked worst by loss then jitter.
    if t["status"] == "failed":
        return
    _check(
        receiver >= rate * CRITERIA["min_receiver_percent"] / 100,
        "AV receiver throughput",
    )
    loss = max(t["loss_percent"], worst["loss_percent"])
    jitter = max(t["jitter_ms"], worst["jitter_ms"])
    lost = max(t["lost_packets"], worst["lost_packets"])
    if t["status"] == "clean":
        _check(
            loss == lost == 0 and jitter <= CRITERIA["max_jitter_ms"],
            "clean AV receiver evidence",
        )
        # The 5 ms download overrun plus one rounded datagram fits inside this
        # bound even at 1 Mbps. Never count those packets towards delivery.
        _check(sender * low <= receiver * high + 1e-8, "clean AV sender total")
    else:
        _check(
            loss <= CRITERIA["repeat_below_or_equal_loss_percent"]
            and jitter <= CRITERIA["repeat_up_to_jitter_ms"]
            and (lost > CRITERIA["max_lost_packets"] or jitter > CRITERIA["max_jitter_ms"]),
            "borderline AV receiver evidence",
        )


def _interval_bounds(t, worst):
    # The boundary span can differ from measured length by 1 ms. Each
    # preceding full interval allows another 1 ms between observations.
    duration = t["duration_s"]
    start, end = worst["start_s"], worst["end_s"]
    span = end - start
    preceding = ceil((start - 0.001) / 1.052)
    _check(
        preceding * 0.948 <= start + 0.001
        and end <= duration + 0.05
        and span <= 1.051
        and (span >= 0.949 or end >= duration - 0.05),
        "AV interval timing",
    )
    received = worst["receiver_mbps"]
    if received is None:
        return
    max_total = min(t["receiver_mbps"], t["sender_mbps"]) * (duration + 0.05)
    _check(received * (span - 0.001) <= max_total + 1e-8, "AV interval total")
    if t["status"] != "failed":
        tail = start >= duration - 0.05 and span < 0.051
        minimum = t["requested_mbps"] * CRITERIA["min_interval_percent"] / 100
        _check(received > 0 and (tail or received >= minimum), "AV interval throughput")


def _steps(rates, clean):
    """Expected v1 evidence order. Only original clean probes qualify for confirmation."""
    for rate in rates:
        status = yield "probe", rate, SEQUENCE["probe_s"]
        if status == "borderline":
            yield "repeat", rate, SEQUENCE["probe_s"]
        if status != "clean":
            break
        clean.append(rate)
    for rate in reversed(clean[-SEQUENCE["max_confirmations"] :]):
        status = yield "confirm", rate, SEQUENCE["confirm_s"]
        if status == "clean":
            break
        if status == "borderline":
            yield "repeat", rate, SEQUENCE["confirm_s"]
    yield None


def _validate(record):
    _check(
        isinstance(record, dict) and record.get("schema") == "pint.av.result/1", "AV v1 result"
    )
    config = record.get("settings")
    _check(
        isinstance(config, dict) and config.keys() == Settings.__dataclass_fields__.keys(),
        "AV settings",
    )
    settings = Settings(**config)
    rates = settings.rates()
    origin = _origin(record, settings)
    outcome = record.get("outcome")
    _check(outcome in (*_INTERRUPTED, "completed"), "AV outcome")
    _text(record.get("reason"), 2048)
    trials = record.get("trials")
    _check(isinstance(trials, list) and len(trials) <= 15, "AV trials")
    clean = []
    steps = _steps(rates, clean)
    expected = next(steps)
    confirmed = None
    for t in trials:
        _trial(t)
        step = (t["phase"], t["requested_mbps"], t["duration_s"])
        _check(step == expected, "AV trial order, duration or requested rate")
        if t["status"] in _INTERRUPTED:
            _check(outcome in (t["status"], "cancelled"), "interrupted AV outcome")
            expected = None
        else:
            expected = steps.send(t["status"])
            if t["phase"] == "confirm" and t["status"] == "clean" and outcome == "completed":
                confirmed = t["requested_mbps"]
    _check(outcome != "completed" or expected is None, "complete AV sequence")
    _num(record.get("load_s"), "AV load", maximum=LIMITS["max_load_s"])

    # Use the same pure budget calculation as the writer. Do not run the session,
    # fill in gaps, or replace any recorded observation with a computed value.
    summary = _result(settings, origin, trials, clean, confirmed, outcome, record["reason"])
    _check(record.keys() == summary.keys(), "AV result fields")
    for key, value in summary.items():
        actual = record[key]
        if key == "eligible_profiles":
            # v1 requires unique members, independent of catalogue order.
            ok = (
                isinstance(actual, list)
                and len(actual) == len(value)
                and all(isinstance(profile, str) for profile in actual)
                and set(actual) == set(value)
            )
        elif (
            key in ("confirmed_payload_mbps", "headroom_percent", "load_s")
            and value is not None
        ):
            tolerance = 0.0005 if key == "headroom_percent" else 1e-8
            ok = type(actual) in (float, int) and isclose(actual, value, abs_tol=tolerance)
        else:
            ok = type(value) is type(actual) and actual == value
        _check(ok, "AV " + key)


def parse_result(data: bytes) -> dict:
    """Validate bounded standalone v1 JSON, including escaped invitations and duplicate keys."""
    _check(
        isinstance(data, bytes) and 0 < len(data) <= AV_MAX_BYTES,
        "AV file size (limit 256 KiB)",
    )
    try:
        record = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
        _tree(record)
        _validate(record)
        return record
    except (UnicodeError, json.JSONDecodeError, OverflowError, RecursionError) as exc:
        raise ValueError("Invalid UTF-8 AV JSON, nesting or numeric range.") from exc


def _differences(a, b):
    if a["source"] != b["source"]:
        yield "simulation and live evidence"
    elif a["scenario"] != b["scenario"]:
        yield "different simulation scenarios"
    elif a["source"] == "live":
        left, right = a["measurement"], b["measurement"]
        if any(left[key] != right[key] for key in ("client_ip", "peer_ip")):
            yield "different endpoints"
        if any(left[key] != right[key] for key in ("port", "control_port")):
            yield "different ports"
    for key, label in (
        ("reverse", "directions"),
        ("local", "client locations"),
        ("profile", "profiles"),
        ("bitrate_mbps", "target bitrates"),
        ("mode", "test modes"),
        ("ceiling_mbps", "ceilings"),
    ):
        if a["settings"][key] != b["settings"][key]:
            yield "different " + label
    if any(r["highest_clean_mbps"] is None for r in (a, b)):
        yield "missing clean confirmation"
    # Only full intervals are subject to the pacing rule. v1 does not retain
    # the sender intervals. Keep unusual totals visible without claiming a gain.
    scored = [t for r in (a, b) for t in r["trials"] if t["status"] not in _INTERRUPTED]
    if any(_outside_pacing(t) for t in scored):
        yield "sender rate outside the expected pacing range"
    if any(t["worst_interval"]["receiver_mbps"] is None for t in scored):
        yield "missing worst interval throughput"
    left, right = a["trials"], b["trials"]
    if len(left) != len(right) or any(
        x[k] != y[k]
        for x, y in zip(left, right)
        for k in ("phase", "requested_mbps", "duration_s", "observed_s")
    ):
        yield "different trial rates or timings"


def _outside_pacing(trial):
    duration = trial["duration_s"]
    paced = trial["requested_mbps"] * (1 + SUPERVISION["sender_tolerance_percent"] / 100)
    # Allow one packet of rounding plus one unsampled packet per interval.
    packets = (duration + 1) * 2 * TRANSPORT["payload_bytes"] * 8 / 1_000_000
    return trial["sender_mbps"] * (duration - 0.05) > paced * (duration + 0.05) + packets


def _value(value, unit=" Mbps", signed=False):
    if value is None:
        return "Unavailable"
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value:.9g}{unit}"


def _loss(t):
    if t.get("loss_percent") is None and t.get("lost_packets") is None:
        return "Unavailable"
    return f"{_value(t.get('loss_percent'), '%')} · {_value(t.get('lost_packets'), ' packets')}"


def _interval(t):
    w = t.get("worst_interval")
    if not w:
        return "Unavailable"
    return (
        f"{w['start_s']:g} to {w['end_s']:g} s · {_value(w['receiver_mbps'])} received\n"
        f"Loss {_loss(w)} · jitter {_value(w['jitter_ms'], ' ms')}"
    )


def _trial_text(t):
    return (
        f"{t['phase'].title()} · {t['requested_mbps']} Mbps · "
        f"{t['observed_s']:g}/{t['duration_s']} s · {t['status']}"
    )


def _facts(r):
    s, m = r["settings"], r.get("measurement")
    last = r["trials"][-1] if r["trials"] else {}
    reverse = s["reverse"]
    facts = {
        "Evidence": "Live · as recorded"
        if m
        else "Simulated · " + SCENARIOS.get(r["scenario"], r["scenario"]),
        "Outcome": r["outcome"].title() + " · " + r["profile_verdict"].replace("_", " "),
        "Reason": r["reason"] or last.get("reason") or "Reason unavailable",
        "Direction": ("Reverse diagnostic\n" if reverse else "Forward\n")
        + r["direction"].replace("_to_", " → "),
        "Profile": PROFILES[s["profile"]],
        "Target": _value(r["target_mbps"]),
        "UDP ceiling": _value(s["ceiling_mbps"])
        + (" · clean, limit unknown" if r["ceiling_reached_cleanly"] else ""),
        "Highest clean 5 s probe": _value(r["highest_clean_probe_mbps"]) + " · provisional"
        if r["highest_clean_probe_mbps"]
        else "Unavailable",
        "Highest clean 30 s confirmation": _value(r["highest_clean_mbps"]),
        "Payload floor": _value(r["confirmed_payload_mbps"]),
        "Working bitrate": "No forward recommendation"
        if reverse
        else _value(r["recommended_mbps"]),
        "Target headroom": "Reverse only" if reverse else _value(r["headroom_percent"], "%"),
        "Final trial": _trial_text(last) if last else "No trials",
        "Receiver rate": _value(last.get("receiver_mbps")),
        "Receiver loss": _loss(last),
        "Receiver jitter": _value(last.get("jitter_ms"), " ms"),
        "Worst interval · final trial": _interval(last),
        "Test": f"{s['mode'].title()} · one paced UDP stream · 1,200 B payload",
        "Client": f"At {s['local']} · iPerf3 {r['iperf_direction']}",
        "Endpoints": f"Client {m['client_ip']}\nPeer {m['peer_ip']}"
        if m
        else "No live endpoints",
        "Ports": f"iPerf3 {m['port']} · control {m['control_port']}" if m else "No live ports",
        "Start (UTC)": m["started_utc"] if m else "No live timestamp",
        "Observed load": _value(r["load_s"], " s"),
    }
    for i, trial in enumerate(r["trials"], 1):
        facts[f"Trial {i}"] = (
            f"{_trial_text(trial)}\n"
            f"Sent {_value(trial['sender_mbps'])} · received {_value(trial['receiver_mbps'])}\n"
            f"Loss {_loss(trial)} · jitter {_value(trial['jitter_ms'], ' ms')}\n"
            f"Worst interval · {_interval(trial)}\n{trial['reason']}"
        )
    return facts


def _changes(a, b):
    changes = {}
    for label, key, unit in (
        ("Highest clean 30 s confirmation", "highest_clean_mbps", " Mbps"),
        ("Payload floor", "confirmed_payload_mbps", " Mbps"),
        ("Working bitrate", "recommended_mbps", " Mbps"),
        ("Target headroom", "headroom_percent", " points"),
    ):
        if a[key] is not None and b[key] is not None:
            changes[label] = _value(b[key] - a[key], unit, signed=True)
    x, y = a["trials"][-1], b["trials"][-1]
    changes["Receiver rate"] = _value(y["receiver_mbps"] - x["receiver_mbps"], signed=True)
    changes["Receiver jitter"] = _value(y["jitter_ms"] - x["jitter_ms"], " ms", signed=True)
    return changes


def compare_results(
    baseline: dict, other: dict | None = None
) -> tuple[str, list[tuple[str, str, str, str]]]:
    """Return a plain-text assessment and table for one or two validated records."""
    changes = {}
    if other is None:
        note = "Single record. Choose another result to compare."
    elif reasons := list(_differences(baseline, other)):
        note = "Changes withheld. " + ", ".join(reasons).capitalize() + "."
    else:
        changes = _changes(baseline, other)
        note = (
            "Identical evidence." if baseline == other else "Comparable recorded conditions."
        ) + " Changes are relative to the baseline."
    if any(r and r["source"] == "simulated" for r in (baseline, other)):
        note += " Simulations provide no site measurement."
    if any(r and r["settings"]["reverse"] for r in (baseline, other)):
        note += " Reverse results are diagnostic only."
    a = _facts(baseline)
    b = _facts(other) if other else {}
    rows = [
        (
            key,
            a.get(key, "No trial"),
            b.get(key, "No trial" if other else ""),
            changes.get(key, ""),
        )
        for key in a | b
    ]
    return note, rows
