"""Bounded standard-mode tests. Control messages never supply argv."""

import json
import time
from dataclasses import replace
from datetime import datetime, timedelta

from .cancellation import finish_measurement
from .latency import Probe, statistics
from .metrics import Stream, parse
from .model import new_run, utc
from .network import (
    ROAMED,
    inspect_path,
    mac_lan_ipv4,
    path_warnings,
    restore_scope,
    stock_device,
    verify_device,
)
from .process import Managed, StopError, require_stopped, stop
from .safety import require_live

UDP_LIMIT = (
    "An iPerf3 server on Windows can only take one UDP stream at a time. If this server runs "
    "Windows, set Parallel streams to 1 and test one direction at a time, or use a server on "
    "macOS or Linux. If it doesn't, check that it allows UDP port {}."
)


def arguments(plan, engine, destination, direction=None, *, expected_device=None):
    from .network import validate_host

    plan.validate()
    validate_host(destination)
    direction = direction or plan.legs[0]
    if direction not in plan.legs:
        raise ValueError("Direction differs from approved plan")
    args = [engine.path]

    def add(flag, value=None):
        engine.require(flag)
        args.append(flag)
        if value is not None:
            args.append(str(value))

    add("-c", destination)
    add("-p", plan.port)
    add("-t", plan.duration)
    add("-i", f"{plan.interval:g}")
    if plan.streams > 1:
        add("-P", plan.streams)
    if plan.warmup:
        add("-O", plan.warmup)
    if plan.bind:
        add("-B", plan.bind)
        device = stock_device(plan.bind, expected_device=expected_device)
        if device:
            add("--bind-dev", device)
    if plan.protocol == "UDP":
        add("-u")
        add("-l", plan.payload)
    if plan.rate:
        add("-b", plan.per_stream)
    if direction == "download":
        add("-R")
    if direction == "bidir":
        add("--bidir")
    if plan.dscp >= 0:
        add("--dscp", plan.dscp)
    if engine.supports("--connect-timeout"):
        add("--connect-timeout", plan.timeout * 1000)
    if engine.supports("--json-stream"):
        add("--json-stream")
        if engine.supports("--forceflush"):
            add("--forceflush")
    else:
        add("-J")
    return args


def receiver_bounds(entry, intervals, warmup):
    """Bracket the actual measurement origin on the client monotonic clock.

    The engine cannot measure before launch, and the last receiver interval
    must finish before its report arrives. Only the local receiver also has
    a directly observed client start event. Keep sender estimates separate.
    """
    bounds = {}
    for side in ("upload", "download"):
        rows = [
            r
            for r in intervals
            if r["direction"] == side and r["role"] == "receiver" and not r["omitted"]
        ]
        if not rows or "output_at" not in entry:
            continue
        lower = entry["launch_at"] + warmup
        upper = entry["output_at"] - max(r["end"] for r in rows)
        method = "receiver-window"
        if (
            not warmup
            and side == "download"
            and entry.get("engine_start", float("inf")) < upper
        ):
            upper = entry["engine_start"]
            method = "client-start"
        if upper >= lower:
            bounds[side] = dict(
                origin=(upper + lower) / 2, uncertainty_ms=(upper - lower) * 500, method=method
            )
    return bounds


class Cancelled(Exception):
    pass


def unload(record):
    """Take back the load phase of any test that gave no result, because it may never have run.

    Without live output, the phase has to begin at launch, before iPerf3 has connected.
    """
    samples = record.get("latency", {}).get("samples", [])
    for leg in record["legs"]:
        measured = any(
            row["repetition"] == leg["repetition"]
            and leg["direction"] in (row["direction"], "bidir")
            for rows in (record["intervals"], record.get("summaries", ()))
            for row in rows
        )
        if measured or "end" not in leg:
            continue
        for rows, at, name in ((record["phases"], "at", "name"), (samples, "time", "phase")):
            for row in rows:
                if leg["start"] <= row[at] <= leg["end"] and row[name] in (
                    "warm-up",
                    "measured",
                ):
                    row[name] = "setup"
    if samples:
        record["latency"]["stats"] = statistics(samples)


def run(
    plan,
    engine,
    cancel,
    emit=lambda *_: None,
    *,
    approved_ip="",
    before_load=None,
    endpoint_id=None,
    managed=False,
    group_ports=range(0),
    expected_device=None,
):
    record = new_run(plan, engine)
    # A managed group's wired host never runs Windows.
    several_udp = (
        not managed
        and plan.protocol == "UDP"
        and (plan.streams > 1 or plan.direction == "bidir")
    )
    if endpoint_id:
        record["endpoint_id"] = endpoint_id
    anchor = datetime.fromisoformat(record["started"])
    start = time.monotonic()
    phase_name = "setup"
    probe = None
    active_engine = None

    def probe_phase():
        # The output reader and route checks can outlast the traffic. Check at
        # probe dispatch, even if the runner is still busy inspecting the route.
        name, process = phase_name, active_engine
        if name in ("warm-up", "measured") and (process is None or process.poll() is not None):
            return "finalising"
        return name

    def elapsed():
        return time.monotonic() - start

    def check():
        if cancel.is_set():
            raise Cancelled

    def phase(name):
        nonlocal phase_name
        phase_name = name
        entry = {"name": name, "at": elapsed(), "utc": utc()}
        record["phases"].append(entry)
        emit("phase", entry)
        check()

    def pause(name, seconds):
        if not seconds:
            return
        phase(name)
        if cancel.wait(seconds):
            raise Cancelled

    def route(expected=None):
        check()
        # Follow the address in use. Looking the name up again could fail or pick another one.
        host = expected["destination"] if expected else plan.host
        selection = {"expected_device": expected_device} if expected_device is not None else {}
        try:
            data = inspect_path(host, plan.port, plan.bind, **selection)
        except ValueError:
            if not expected:
                raise
            # One slow system command can look like a lost route, so look once more.
            check()
            data = inspect_path(host, plan.port, plan.bind, **selection)
        data = {**data, "host": plan.host}
        if approved_ip and data["destination"] != approved_ip:
            raise ValueError("Destination no longer matches local approval.")
        verify_device(data["source"], data["interface"])
        if expected:
            changes = path_warnings(expected, data["source"], data["destination"], data)
            if ROAMED in changes:
                # The adapter and address are the same, so the test can carry on.
                changes.remove(ROAMED)
                if ROAMED not in record["warnings"]:
                    record["warnings"].append(ROAMED)
            if changes:
                raise ValueError("Path changed. " + " ".join(changes))
        check()
        return data

    def leg(direction, rep, path):
        nonlocal active_engine
        args = arguments(
            launch_plan, engine, path["destination"], direction, expected_device=expected_device
        )
        if "--bind-dev" in args and args[args.index("--bind-dev") + 1] != path["interface"]:
            raise ValueError("The selected device changed before launch.")
        if managed and engine.supports("--get-server-output"):
            args.append("--get-server-output")
        first = len(record["intervals"])
        stream = "--json-stream" in args
        reader = Stream(direction)
        entry = {
            "direction": direction,
            "repetition": rep,
            "args": args[1:],
            "start": elapsed(),
            "utc": utc(),
            "path": path,
        }
        record["legs"].append(entry)
        stuck = False

        def stamp(point):
            offset = entry.get("engine_start", entry["start"]) + plan.warmup
            evidence = {}
            if point["role"] == "receiver" and not point["omitted"]:
                bound = entry.get("receiver_timing", {}).get(point["direction"])
                if bound:
                    offset = bound["origin"]
                    evidence = {
                        "timing_source": bound["method"],
                        "timing_uncertainty_ms": bound["uncertainty_ms"],
                    }
            return {
                **point,
                **evidence,
                "start": point["start"] + offset,
                "end": point["end"] + offset,
                "start_utc": (anchor + timedelta(seconds=point["start"] + offset)).isoformat(),
                "end_utc": (anchor + timedelta(seconds=point["end"] + offset)).isoformat(),
                "repetition": rep,
            }

        def verify_connections(connections):
            if not connections:
                raise ValueError("iPerf3 did not confirm the connection endpoints.")
            for peer in connections:
                if not isinstance(peer, dict) or path_warnings(
                    path,
                    restore_scope(peer.get("local_host", ""), path["source"]),
                    restore_scope(peer.get("remote_host", ""), path["destination"]),
                ):
                    raise ValueError("iPerf3 connection does not match the selected path.")

        def feed(line):
            if stuck:
                return  # The evidence is already saved.
            entry["output_at"] = elapsed()
            if stream:
                points = reader.feed(line)
                if reader.start and "engine_start" not in entry:
                    verify_connections(reader.start.get("connected"))
                    entry["engine_start"] = elapsed()
                    entry["engine_utc"] = utc()
                    phase("warm-up" if plan.warmup else "measured")
                for point in points:
                    emit("interval", stamp(point))

        phase("setup")
        require_live()
        verify_device(path["source"], path["interface"])
        entry["launch_at"] = elapsed()
        active_engine = Managed(args, feed)
        proc = active_engine.start()
        next_device = entry["start"] + 0.5
        next_path = entry["start"] + 5
        start_by = entry["start"] + plan.timeout + 4
        deadline = start_by + plan.warmup + plan.duration
        try:
            if not stream:
                # Nothing arrives until the end, so load can only be timed from launch.
                phase("warm-up" if plan.warmup else "measured")
            while proc.poll() is None:
                check()
                if proc.error:
                    raise ValueError(proc.error)
                now = elapsed()
                if (
                    phase_name == "warm-up"
                    and now >= entry.get("engine_start", entry["start"]) + plan.warmup
                ):
                    phase("measured")
                if now >= deadline:
                    raise TimeoutError("Engine exceeded its deadline")
                if several_udp and stream and now >= start_by and "engine_start" not in entry:
                    # It can no longer finish before its deadline.
                    raise TimeoutError("The test did not start in time.")
                if now >= next_device:
                    verify_device(path["source"], path["interface"])
                    next_device = now + 0.5
                if now >= next_path:
                    next_path = now + 5
                    route(path)
                cancel.wait(0.045)
        finally:
            active_engine = None
            if proc.poll() is None:
                try:
                    stop(proc)
                except StopError as exc:
                    stuck = True
                    record["warnings"].append(str(exc))
            if not stuck:  # Waiting for its exit code has no time limit.
                entry["exit"] = proc.wait()
            entry["end"] = elapsed()
            if proc.stderr:
                record["warnings"].append(proc.stderr[:2048])
            if proc.truncated:
                record["warnings"].append("Engine output exceeded the capture limit.")
            raw = proc.stdout
            if sum(len(item["text"]) for item in record["raw"]) + len(raw) <= 16 << 20:
                record["raw"].append(
                    {
                        "format": "ndjson" if stream else "json",
                        "text": raw,
                        "truncated": proc.truncated or stuck,
                    }
                )
            else:
                record["warnings"].append("Raw retention limit reached.")
            record["intervals"].extend(stamp(i) for i in reader.intervals)
        if proc.error:
            raise ValueError(proc.error)
        if proc.truncated:
            raise ValueError("Incomplete engine output")
        if not raw.strip():
            raise ValueError(proc.stderr or "No engine output")
        if stream:
            data = reader.finish()
        else:
            report = json.loads(raw)
            data = parse(report, direction)
            verify_connections(report["start"].get("connected"))
        entry["receiver_timing"] = receiver_bounds(entry, data["intervals"], plan.warmup)
        if stream:
            record["intervals"][first:] = [stamp(i) for i in data["intervals"]]
        if not stream:
            for point in data["intervals"]:
                record["intervals"].append(stamp(point))
                emit("interval", stamp(point))
        if entry["exit"] != 0:
            raise ValueError(proc.stderr or "Engine failed")
        if not data["summaries"]:
            raise ValueError("No final summary")
        entry["observed"] = record["observed"] = data["observed"]
        record["warnings"] += list(dict.fromkeys(data["warnings"]))
        for item in data["summaries"]:
            r = {**item, "repetition": rep}
            record["summaries"].append(r)
            emit("summary", r)
        # The measurement is finished, so keep it whatever this last check finds.
        route(path)

    try:
        plan.validate()
        check()
        require_live()
        require_stopped()
        for direction in plan.legs:
            arguments(plan, engine, plan.host, direction, expected_device=expected_device)
        path = record["path"] = route()
        emit("path", path)
        launch_plan = plan
        if not plan.bind and mac_lan_ipv4(path["source"]):
            # Keep checking the automatic route, but don't let the helper choose
            # another one between the last check and its control connection.
            launch_plan = replace(plan, bind=path["source"])
            arguments(
                launch_plan, engine, path["destination"], expected_device=path["interface"]
            )
        if plan.dscp >= 0:
            record["warnings"].append(
                "DSCP requested only. Reverse marking and network treatment are unverified."
            )
        if plan.protocol == "UDP" and (not path.get("mtu") or plan.payload + 48 > path["mtu"]):
            record["warnings"].append("Datagrams may fragment. End-to-end MTU is unknown.")
        if not engine.supports("--connect-timeout"):
            record["warnings"].append(
                "Engine lacks connection timeout. Overall deadline applies."
            )
        if plan.probe:
            try:
                p = Probe(
                    plan.probe,
                    plan.bind,
                    plan.probe_port,
                    listener=(path["destination"], plan.port),
                    group_ports=group_ports,
                    expected_device=path["interface"] if plan.bind else None,
                )
                p.start(start, probe_phase, lambda d: emit("sample", d))
                probe = p
                if not engine.supports("--json-stream"):
                    record["warnings"].append(
                        "This iPerf3 has no live output. Loaded latency is timed from its launch."
                    )
            except (ValueError, OSError, RuntimeError) as exc:
                record["warnings"].append(f"Latency unavailable. {exc}")
        for rep in range(1, plan.repetitions + 1):
            if rep > 1:
                pause("cooldown", plan.cooldown)
            pause("idle", plan.idle)
            for direction in plan.legs:
                path = route(record["path"])
                if before_load:
                    before_load()
                leg(direction, rep, path)
            pause("recovery", plan.recovery)
        phase("finalising")
        record["outcome"] = "completed"
    except Cancelled:
        record["outcome"] = "cancelled"
    except Exception as exc:
        record["warnings"].append(str(exc) or type(exc).__name__)
        if (
            several_udp
            and record["legs"]
            and "engine_start" not in record["legs"][-1]
            # iPerf3 itself gives up on an unanswered stream after 30 seconds.
            and (isinstance(exc, TimeoutError) or "read from stream socket" in str(exc))
        ):
            record["warnings"].append(UDP_LIMIT.format(plan.port))
        record["outcome"] = (
            "partial" if record["summaries"] or record["intervals"] else "invalid"
        )
    finally:
        if probe:
            record["latency"] = probe.stop()
            record["warnings"] += record["latency"]["warnings"]
        if not engine.supports("--json-stream"):
            unload(record)
        ended = utc()
        # The computer's clock may have been set back during the test.
        record.update(ended=ended if ended >= record["started"] else None, elapsed=elapsed())
        if finish_measurement(cancel):
            record["outcome"] = "cancelled"
    return record
