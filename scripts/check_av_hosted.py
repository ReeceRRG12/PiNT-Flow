"""Supervised 10 Mbps runs and active Stops on the hosted Linux runner's isolated veth."""

import json
import os
import sys
import time
from itertools import product
from pathlib import Path
from threading import Event

HOSTS = {"avclient": "192.0.2.21", "avpeer": "192.0.2.22"}
DURATIONS = {"probe": 5, "confirm": 30}


def isolated(side):
    if (
        not __debug__
        or side not in HOSTS
        or not sys.platform.startswith("linux")
        or os.geteuid() == 0
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or (Path(__file__).resolve().parents[1] / ".local/offline-only").exists()
    ):
        raise SystemExit("Only for isolated GitHub-hosted AV checks.")
    import psutil

    from flow.network import selected_device
    from flow.safety import require_live

    require_live()
    assert set(os.listdir("/sys/class/net")) == {"lo", side}
    routes = Path("/proc/net/route").read_text().splitlines()[1:]
    assert not any(row.split()[1] == "00000000" for row in routes)
    for _ in range(50):
        if psutil.net_if_stats()[side].isup:
            break
        time.sleep(0.1)
    assert selected_device(HOSTS[side]) == side


def take_invitation(path):
    for _ in range(300):
        if path.exists():
            text = path.read_text()
            path.unlink()
            return text
        time.sleep(0.05)
    raise RuntimeError("No invitation from the hosted peer.")


def stop_after_feedback(cancel, mark, phase="probe"):
    """Only count active receiver updates from the requested trial."""
    prefix = f"{phase.title()} · 10 Mbps · "
    suffix = f"/{DURATIONS[phase]} s received"
    updates = 0

    def progress(message):
        nonlocal updates
        if message.startswith(prefix) and message.endswith(suffix):
            updates += 1
            if updates == 2:
                mark()
                cancel.set()

    return progress


def check_stop(result, requested, phase="probe"):
    trials = result["trials"]
    expected = ["probe", "confirm"] if phase == "confirm" else ["probe"]
    assert [t["phase"] for t in trials] == expected
    assert all(t["requested_mbps"] == 10 for t in trials)
    if phase == "confirm":
        probe = trials[0]
        assert probe["status"] == "clean" and probe["worst_interval"]
        assert probe["observed_s"] == probe["duration_s"] == DURATIONS["probe"]
        assert probe["receiver_mbps"] > 0 and result["highest_clean_probe_mbps"] == 10
    else:
        assert result["highest_clean_probe_mbps"] is None
    trial = trials[-1]
    assert 0 < trial["observed_s"] < trial["duration_s"] == DURATIONS[phase]
    assert trial["worst_interval"] and trial["worst_interval"]["receiver_mbps"] > 0
    # The supervisor stops iPerf3 before sending halt. Its counterpart can see
    # the helper exit first and report incomplete evidence instead of a halt.
    assert trial["status"] == result["outcome"] and trial["reason"]
    if requested:
        assert result["outcome"] == "cancelled"
    else:
        assert result["outcome"] in ("cancelled", "inconclusive")
    assert result["profile_verdict"] == "inconclusive"
    assert result["highest_clean_mbps"] is None and not result["ceiling_reached_cleanly"]
    assert result["confirmed_payload_mbps"] is result["recommended_mbps"] is None
    assert result["headroom_percent"] is None


def main(side, directory):
    isolated(side)
    import psutil

    from flow.av import Settings, live
    from flow.engine import discover

    process = psutil.Process()
    engine = discover(str(Path("build/engine/iperf3").resolve()))
    peer = side == "avpeer"
    other = "avclient" if peer else "avpeer"
    failures = []
    stops = [(None, None), *product(DURATIONS, HOSTS)]
    cases = product(stops, ("encoder", "decoder"))
    for i, ((phase, operator), location) in enumerate(cases):
        link = live.Link(HOSTS[side], HOSTS[other], 5201 + i, 5212 + i)
        opposite = "decoder" if location == "encoder" else "encoder"
        local = opposite if peer else location
        settings = Settings(profile="custom", bitrate_mbps=8, ceiling_mbps=10, local=local)
        if not operator:
            print(side, live.preview_live(settings, link, peer=peer), flush=True)
        assert settings.rates() == [10]
        case = f"{location}-{operator}-{phase}" if operator else location
        ticket = directory / case
        stamp = ticket.with_suffix(".stop")

        def mark():
            (child,) = process.children()
            assert child.is_running() and child.exe() == engine.path
            stamp.write_text(str(time.monotonic()))

        def invite(value):
            # Private runner directory, atomic hand-off. Never put a ticket in the log.
            if value:
                temporary = ticket.with_suffix(".pending")
                temporary.write_text(value)
                temporary.replace(ticket)

        cancel = Event()
        opts = dict(approved=True, cancel=cancel, progress=lambda _: None)
        if operator == side:
            opts["progress"] = stop_after_feedback(cancel, mark, phase)
        if peer:
            result = live.run_peer(settings, link, engine, invite=invite, **opts)
        else:
            result = live.run_client(settings, link, engine, take_invitation(ticket), **opts)
        receiver = "peer" if location == "encoder" else "client"
        assert result["measurement"]["supervised_by"] == receiver
        assert result["settings"]["local"] == location
        if operator:
            # A failed or borderline probe cannot silently skip a confirmation Stop.
            assert stamp.is_file(), f"{case} did not reach two {phase} receiver updates"
            # The two network namespaces share a monotonic clock.
            elapsed = time.monotonic() - float(stamp.read_text())
            assert 0 <= elapsed < 2
            assert cancel.is_set() == (operator == side)
            assert not process.children(recursive=True)
            assert not process.net_connections(kind="inet")
            check_stop(result, operator == side, phase)
            if phase == "confirm":
                probe = directory / f"{side}-{case}.probe.json"
                probe.write_text(json.dumps(result["trials"][0]))
            observed = result["trials"][-1]["observed_s"]
            print(
                side,
                case,
                result["outcome"],
                f"Stop in {elapsed:.3f} s, received {observed:.3f}/{DURATIONS[phase]} s",
                flush=True,
            )
            (directory / f"{side}-{case}.stopped").write_text(result["outcome"])
            continue
        print(side, location, result["outcome"], json.dumps(result["trials"]), flush=True)
        # A shared VM need not meet AV jitter policy. Require complete matching
        # evidence, a terminal decision and a sustained run after a clean probe.
        trials = result["trials"]
        if result["outcome"] != "completed" or not trials:
            failures.append(location)
            continue
        assert all(t["requested_mbps"] == 10 and t["worst_interval"] for t in trials)
        if trials[0]["status"] == "clean":
            assert trials[1]["phase"] == "confirm" and trials[1]["observed_s"] == 30
        if result["recommended_mbps"] is not None:
            assert result["highest_clean_mbps"] == 10 and result["recommended_mbps"] <= 8
        (directory / f"{side}-{location}.json").write_text(json.dumps(trials))
    if failures:
        raise SystemExit(f"AV evidence missing or incomplete for client at {failures}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
