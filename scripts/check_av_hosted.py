"""Two supervised 10 Mbps checks on the hosted Linux runner's isolated veth pair."""

import json
import os
import sys
import time
from pathlib import Path
from threading import Event

HOSTS = {"avclient": "192.0.2.21", "avpeer": "192.0.2.22"}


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


def main(side, directory):
    isolated(side)
    from flow.av import Settings, live
    from flow.engine import discover

    engine = discover(str(Path("build/engine/iperf3").resolve()))
    peer = side == "avpeer"
    other = "avclient" if peer else "avpeer"
    failures = []
    for i, location in enumerate(("encoder", "decoder")):
        link = live.Link(HOSTS[side], HOSTS[other], 5201 + i, 5212 + i)
        local = ("decoder" if not i else "encoder") if peer else location
        settings = Settings(profile="custom", bitrate_mbps=8, ceiling_mbps=10, local=local)
        print(side, live.preview_live(settings, link, peer=peer), flush=True)
        assert settings.rates() == [10]
        ticket = directory / location

        def invite(value):
            # Private runner directory, atomic hand-off. Never put a ticket in the log.
            if value:
                temporary = ticket.with_suffix(".pending")
                temporary.write_text(value)
                temporary.replace(ticket)

        opts = dict(approved=True, cancel=Event(), progress=lambda _: None)
        if peer:
            result = live.run_peer(settings, link, engine, invite=invite, **opts)
        else:
            result = live.run_client(settings, link, engine, take_invitation(ticket), **opts)
        print(side, location, result["outcome"], json.dumps(result["trials"]), flush=True)
        assert result["measurement"]["supervised_by"] == ("client" if i else "peer")
        assert result["settings"]["local"] == location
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
