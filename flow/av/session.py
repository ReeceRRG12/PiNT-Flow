"""One bounded decision sequence shared by replay and supervised measurement."""

import json
import math
import threading
import time
from dataclasses import asdict

from ..metrics import Stream
from .evidence import LossGuard, assess, blank
from .fixtures import capture
from .plan import (
    CATALOGUE,
    COST,
    FIXTURES,
    LIMITS,
    SEQUENCE,
    USABLE,
    Settings,
    example_settings,
)


def _replay(raw, direction, phase, rate, duration, case, cancel, deadline, progress, tick):
    trial = blank(phase, rate, duration)
    guard = LossGuard()
    # On upload the peer observes its own receiver stream. Final server JSON
    # alone arrives too late to provide this guard in a real implementation.
    receiver = raw.get("server_output_json") if direction == "upload" else raw
    stream = Stream(direction)

    def interrupt(status, reason):
        return trial | dict(status=status, reason=reason, worst_interval=guard.worst)

    try:
        if receiver:
            stream.feed(json.dumps({"event": "start", "data": receiver["start"]}))
        intervals = receiver.get("intervals", []) if receiver else []
    except (KeyError, ValueError, TypeError) as exc:
        return interrupt("inconclusive", f"Invalid receiver start. {exc}")

    missing = 0
    for second in range(1, duration + 1):
        progress(f"{phase.title()} · {rate} Mbps · {second}/{duration} s")
        remaining = deadline - time.monotonic()
        if cancel.wait(min(tick, max(remaining, 0))):
            return interrupt("cancelled", "Stopped by operator.")
        if time.monotonic() >= deadline:
            return interrupt("stopped", "Hard time limit reached.")
        trial["observed_s"] = second
        missing += 1
        if second <= len(intervals):
            event = {"event": "interval", "data": intervals[second - 1]}
            try:
                for row in stream.feed(json.dumps(event)):
                    missing = 0
                    if guard.observe(row):
                        return interrupt("stopped", "Sustained receiver loss or no delivery.")
            except ValueError as exc:
                return interrupt("inconclusive", f"Invalid receiver interval. {exc}")
        if missing >= SEQUENCE["criteria"]["feedback_timeout_s"]:
            return interrupt("inconclusive", "Receiver feedback missing for two seconds.")
        if case.get("cancel_after_s") == second:
            return interrupt("cancelled", "Simulated operator stop.")
    return assess(raw, direction, phase, rate, duration)


def _result(settings, origin, trials, clean, confirmed, outcome, reason):
    payload = working = headroom = fixed = None
    eligible = []
    verdict = "inconclusive" if outcome != "completed" else "failed"
    if confirmed is not None:
        payload = min(
            min(t["requested_mbps"], t["sender_mbps"], t["receiver_mbps"])
            for t in trials
            if t["requested_mbps"] == confirmed
        )
        if settings.reverse:
            verdict = "reverse_only"
        else:
            headroom = round(100 - settings.target * COST / payload, 3)
            working = math.floor(payload * USABLE / COST) or None
            if (
                settings.profile != "custom"
                and (working or 0) < CATALOGUE["profiles"]["fixed"]["min_mbps"]
            ):
                working = None
            verdict = (
                "fits" if working and working >= settings.target else "insufficient_headroom"
            )
            if settings.profile != "custom" and working:
                profiles = CATALOGUE["profiles"]
                limits = profiles["fixed"]
                if working >= limits["min_mbps"]:
                    fixed = [limits["min_mbps"], min(working, limits["max_mbps"])]
                eligible = [
                    key
                    for key, p in profiles.items()
                    if "mbps" in p and math.ceil(p["mbps"]) <= working
                ]
    return dict(
        schema="pint.av.result/1",
        catalogue=CATALOGUE["schema"],
        sequence=SEQUENCE["schema"],
        **origin,
        settings=asdict(settings),
        direction=settings.direction,
        iperf_direction=settings.iperf_direction,
        target_mbps=settings.target,
        outcome=outcome,
        reason=reason,
        trials=trials,
        load_s=sum(t["observed_s"] for t in trials),
        highest_clean_probe_mbps=max(clean, default=None),
        highest_clean_mbps=confirmed,
        confirmed_payload_mbps=payload,
        recommended_mbps=working,
        headroom_percent=headroom,
        ceiling_reached_cleanly=confirmed == settings.ceiling_mbps,
        profile_verdict=verdict,
        fixed_range_mbps=fixed,
        eligible_profiles=eligible,
    )


def simulate(
    settings: Settings,
    scenario="healthy",
    *,
    approved=False,
    cancel=None,
    progress=lambda message: None,
    tick=0.0,
):
    if approved is not True:
        raise ValueError("Confirm an isolated network or a maintenance window first.")
    if type(tick) not in (int, float) or not 0 <= tick <= 1:
        raise ValueError("Choose a replay speed between zero and one second.")
    example_settings(scenario)
    case = FIXTURES["cases"][scenario]
    cancel = cancel if cancel is not None else threading.Event()

    def replay(phase, rate, duration, deadline):
        raw = capture(settings, rate, duration, case)
        return _replay(
            raw,
            settings.iperf_direction,
            phase,
            rate,
            duration,
            case,
            cancel,
            deadline,
            progress,
            tick,
        )

    return sequence(settings, {"source": "simulated", "scenario": scenario}, cancel, replay)


def sequence(settings, origin, cancel, measure):
    """Each endpoint derives the next allowed trial from its own evidence."""
    rates = settings.rates()
    deadline = time.monotonic() + LIMITS["max_wall_s"]
    trials, clean = [], []

    def finish(outcome, reason, confirmed=None):
        if cancel.is_set():
            outcome, reason, confirmed = "cancelled", "Stopped by operator.", None
        return _result(settings, origin, trials, clean, confirmed, outcome, reason)

    def run(phase, rate, duration):
        if cancel.is_set():
            return finish("cancelled", "Stopped by operator.")
        if (
            time.monotonic() >= deadline
            or sum(t["duration_s"] for t in trials) + duration > LIMITS["max_load_s"]
        ):
            return finish("stopped", "Hard time limit reached.")
        trial = measure(phase, rate, duration, deadline)
        trials.append(trial)
        if trial["status"] in ("inconclusive", "cancelled", "stopped"):
            return finish(trial["status"], trial["reason"])
        return None

    for rate in rates:
        if early := run("probe", rate, SEQUENCE["probe_s"]):
            return early
        status = trials[-1]["status"]
        if status == "borderline":
            if early := run("repeat", rate, SEQUENCE["probe_s"]):
                return early
        if status != "clean":
            break
        clean.append(rate)

    for rate in reversed(clean[-SEQUENCE["max_confirmations"] :]):
        if early := run("confirm", rate, SEQUENCE["confirm_s"]):
            return early
        if trials[-1]["status"] == "clean":
            return finish("completed", "Sustained confirmation passed.", rate)
        if trials[-1]["status"] == "borderline":
            if early := run("repeat", rate, SEQUENCE["confirm_s"]):
                return early
    return finish("completed", "No candidate passed sustained confirmation.")
