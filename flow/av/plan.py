"""Bounded AV plans. Build iPerf3 arguments without discovery, DNS or execution."""

import json
import math
from dataclasses import dataclass
from importlib.resources import files

from ..model import Plan
from ..runner import arguments


def _data(name):
    return json.loads((files(__package__) / "v1" / name).read_text(encoding="utf-8"))


CATALOGUE = _data("catalogue.json")
SEQUENCE = _data("sequence.json")
FIXTURES = _data("fixtures.json")
PROFILES = {key: p["label"] for key, p in CATALOGUE["profiles"].items()}
SCENARIOS = {key: p["label"] for key, p in FIXTURES["cases"].items()}
LIMITS = SEQUENCE["limits"]
TRANSPORT = SEQUENCE["transport"]
SUPERVISION = SEQUENCE["supervision"]
CRITERIA = SEQUENCE["criteria"]
USABLE = 100 - SEQUENCE["budget"]["reserve_percent"]
COST = 100 + SEQUENCE["budget"]["extra_percent"]


@dataclass(frozen=True)
class Settings:
    profile: str = "adaptive-1080p60"
    bitrate_mbps: int | None = None
    mode: str = "quick"
    ceiling_mbps: int = 940
    local: str = "encoder"
    reverse: bool = False

    @property
    def target(self):
        if type(self.profile) is not str or self.profile not in PROFILES:
            raise ValueError("Choose a listed AV profile.")
        profile = CATALOGUE["profiles"][self.profile]
        if "mbps" in profile:
            if self.bitrate_mbps is not None:
                raise ValueError("The selected profile has a documented rate.")
            return math.ceil(profile["mbps"])
        low, high = profile["min_mbps"], profile["max_mbps"]
        if type(self.bitrate_mbps) is not int or not low <= self.bitrate_mbps <= high:
            raise ValueError(f"Enter a whole bitrate from {low} to {high} Mbps.")
        return self.bitrate_mbps

    @property
    def direction(self):
        return "decoder_to_encoder" if self.reverse else "encoder_to_decoder"

    @property
    def iperf_direction(self):
        return "download" if (self.local == "decoder") != self.reverse else "upload"

    def rates(self):
        if self.local not in ("encoder", "decoder") or type(self.reverse) is not bool:
            raise ValueError("Choose a local end and a single direction.")
        ceiling = self.ceiling_mbps
        if type(ceiling) is not int or not LIMITS["min_mbps"] <= ceiling <= LIMITS["max_mbps"]:
            raise ValueError("Set the UDP ceiling from 1 to 940 Mbps.")
        target = self.target
        if self.mode == "quick":
            need = math.ceil(target * COST * 100 / (USABLE * CRITERIA["min_receiver_percent"]))
            return [min(ceiling, need)]
        if self.mode == "search":
            return [*range(SEQUENCE["step_mbps"], ceiling, SEQUENCE["step_mbps"]), ceiling]
        raise ValueError("Choose a quick check or stepped search.")


def example_settings(scenario):
    if type(scenario) is not str or scenario not in SCENARIOS:
        raise ValueError("Choose an offline example.")
    return Settings(**(FIXTURES["defaults"] | FIXTURES["cases"][scenario].get("settings", {})))


def preview(settings, *, live=False):
    rates = settings.rates()
    peak = rates[-1]
    first = f"{rates[0]} to " if len(rates) > 1 else ""
    wire = peak * (1 + TRANSPORT["ipv4_tagged_overhead_bytes"] / TRANSPORT["payload_bytes"])
    probes = len(rates) * SEQUENCE["probe_s"]
    confirmations = min(len(rates), SEQUENCE["max_confirmations"]) * SEQUENCE["confirm_s"]
    # A borderline probe ends the search, so just one probe can be repeated.
    maximum = (
        probes + confirmations + SEQUENCE["max_repeats"] * (SEQUENCE["probe_s"] + confirmations)
    )
    direction = settings.direction.replace("_to_", " → ")
    detail = "download, -R" if settings.iperf_direction == "download" else "upload"
    return (
        f"{'Live' if live else 'Simulated'} {direction} · client at {settings.local} ({detail})\n"
        f"One paced UDP stream · {first}{peak} Mbps · up to {wire:.1f} Mbps on wire "
        f"· {settings.ceiling_mbps} Mbps ceiling\n"
        f"{len(rates)} × 5 s + 30 s confirmation · up to {maximum} s load including "
        f"rechecks · {LIMITS['max_wall_s']} s hard deadline\n"
        f"Target {settings.target} Mbps · allow 5% extra and keep 15% free. "
        "Stop on two seconds of ≥1% loss or missing feedback."
    )


def trial_arguments(settings, rate, duration, engine, host, port=5201, *, supervised=False):
    """For an AV-capable peer. This function only constructs a stock client command."""
    if type(rate) is not int or rate not in settings.rates():
        raise ValueError("Rate outside the AV plan.")
    if type(duration) is not int or duration not in (
        SEQUENCE["probe_s"],
        SEQUENCE["confirm_s"],
    ):
        raise ValueError("Duration outside the AV plan.")
    plan = Plan(
        host=host,
        port=port,
        protocol="UDP",
        streams=1,
        rate=rate,
        payload=TRANSPORT["payload_bytes"],
        duration=duration,
        interval=1,
        direction=settings.iperf_direction,
    )
    engine.require("--pacing-timer", "--json-stream", "--forceflush", "--version4")
    args = arguments(plan, engine, host)
    args.extend(["-4", "--pacing-timer", str(TRANSPORT["pacing_timer_us"])])
    if plan.direction == "upload" and not supervised:
        engine.require("--get-server-output")
        args.append("--get-server-output")
    return args
