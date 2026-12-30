"""Plain-text commissioning report for simulated and supervised AV evidence."""

from .plan import PROFILES, SCENARIOS


def _value(number, unit=" Mbps"):
    if number is None:
        return "unavailable"
    return f"{number:.6f}".rstrip("0").rstrip(".") + unit


def confirmation_line(result):
    if result["highest_clean_mbps"] is None:
        return result["reason"]
    trial = result["trials"][-1]
    bound = " · Ceiling passed, limit unknown" if result["ceiling_reached_cleanly"] else ""
    return (
        f"30 s · {_value(trial['sender_mbps'])} sent · {_value(trial['receiver_mbps'])} received"
        f" · {_value(trial['loss_percent'], '%')} loss · {_value(trial['jitter_ms'], ' ms')} jitter{bound}"
    )


def report(result):
    settings = result["settings"]
    direction = result["direction"].replace("_to_", " → ")
    ceiling = settings["ceiling_mbps"]
    if result["source"] == "live":
        data = result["measurement"]
        lines = [
            "AV video path | Live commissioning report · v1",
            f"{data['started_utc']} · client {data['client_ip']} · peer {data['peer_ip']}",
            f"iPerf3 TCP/UDP {data['port']} · control TCP {data['control_port']} · receiver at {data['supervised_by']}",
        ]
        load = "observed"
    else:
        lines = [
            "AV video path | Simulated commissioning report · v1",
            f"Offline example · {SCENARIOS[result['scenario']]} · No network measurement",
        ]
        load = "simulated"
    lines.extend(
        [
            f"{direction} · client at {settings['local']} · iPerf3 {result['iperf_direction']}",
            f"{settings['mode'].title()} · {ceiling} Mbps ceiling · {result['load_s']} s {load} load",
            f"{PROFILES[settings['profile']]} · target {result['target_mbps']} Mbps",
            f"{result['outcome'].title()} · {confirmation_line(result)}",
            "",
            f"Highest clean 5 s probe    {_value(result['highest_clean_probe_mbps'])}",
            f"Highest clean 30 s request    {_value(result['highest_clean_mbps'])}",
            f"Confirmed payload floor    {_value(result['confirmed_payload_mbps'])}",
            f"Recommended working bitrate    {_value(result['recommended_mbps'])}",
            f"Headroom at target    {_value(result['headroom_percent'], '%')}",
        ]
    )
    lines.append(
        {
            "fits": "The selected bitrate fits with the required headroom.",
            "failed": "No clean confirmed rate. Do not recommend this setting.",
            "insufficient_headroom": "Insufficient headroom for the selected bitrate.",
            "reverse_only": "Reverse evidence only. No forward recommendation.",
            "inconclusive": "Inconclusive. No recommendation.",
        }[result["profile_verdict"]]
    )
    if result["ceiling_reached_cleanly"]:
        lines.append("Ceiling passed. The path limit was not established.")
    if settings["profile"] != "custom":
        lines.append(
            "DM-NVX-363 pair · Pixel Perfect Processing · decoder follows incoming stream."
        )
        if fixed := result["fixed_range_mbps"]:
            lines.append(f"Fixed budget    {fixed[0]} to {fixed[1]} Mbps")
        elif result["profile_verdict"] == "insufficient_headroom":
            lines.append("The budget is below the 200 Mbps minimum for fixed mode.")
        if result["eligible_profiles"]:
            lines.append("Within budget")
            lines.extend(f"  {PROFILES[p]}" for p in result["eligible_profiles"])
        lines.extend(
            [
                "4K60 fixed minimum 350 Mbps. Below this the picture may go black.",
                "Adaptive selects a fixed rate by input resolution.",
                "Variable follows content and input, from below 150 Mbps up to a 750 Mbps peak.",
                "Sources · Crestron 9496, DM-NVX-363 specifications and features, and 8879D p. 23.",
                "Crestron specifies non-blocking design and a full gigabit per endpoint.",
            ]
        )
    lines.extend(
        ["", "Trials · requested / sender / receiver (Mbps) · lost packets · loss · jitter"]
    )
    for t in result["trials"]:
        lines.append(
            f"{t['phase'].title()} {t['observed_s']}/{t['duration_s']} s · {t['status']} · "
            f"{_value(t['requested_mbps'])} / {_value(t['sender_mbps'])} / {_value(t['receiver_mbps'])} · "
            f"{_value(t['lost_packets'], ' packets')} · {_value(t['loss_percent'], '%')} · "
            f"{_value(t['jitter_ms'], ' ms')}"
        )
        if row := t["worst_interval"]:
            lines.append(
                f"  Worst {row['start_s']:g} to {row['end_s']:g} s · {_value(row['receiver_mbps'])} · "
                f"{_value(row['lost_packets'], ' packets')} · {_value(row['loss_percent'], '%')} · "
                f"{_value(row['jitter_ms'], ' ms')}"
            )
            if row["receiver_mbps"] == 0 and row["loss_percent"] is None:
                lines.append("  No delivery. This interval takes priority over measured loss.")
        else:
            lines.append("  Receiver intervals unavailable.")
        if t["status"] != "clean" or t["reason"] != "All receiver checks passed.":
            lines.append(f"  {t['reason']}")
    lines.extend(
        [
            "",
            "One paced UDP stream, 1,200 B payload. Estimate 70 B extra on tagged IPv4 Ethernet.",
            "Pass requires ≥99% sent and received, ≥95% received per interval, zero loss and ≤1 ms jitter.",
            "A final fragment under 50 ms is included in the last second for throughput. Loss and jitter are always checked separately.",
            "Budget uses the lowest requested, sent or received rate across clean trials at the confirmed rate.",
            "Reserve 15% and allow 5% extra for AV. Round the payload floor × 0.85 / 1.05 down to whole Mbps.",
            "Headroom = 100 × (1 − target × 1.05 / payload floor). Worst interval ranks loss, jitter, then low throughput.",
            "Unicast cannot certify multicast forwarding, codec performance or switch queue behaviour.",
            "Throughput alone cannot establish picture quality or resolution.",
        ]
    )
    return "\n".join(lines)
