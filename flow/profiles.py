from .model import Plan

# This one also measures latency, to the destination unless the user picks another target.
PROBED = "Latency Under Load"
DEFAULTS = {
    "Quick Test": Plan(direction="sequential"),
    "Maximum Throughput": Plan(duration=10, rate=0),
    PROBED: Plan(duration=120, idle=100, recovery=100, rate=20),
    "Network Stability": Plan(duration=15, repetitions=5, cooldown=5, rate=10),
    "Wi-Fi Contention": Plan(protocol="UDP", duration=30, warmup=3, rate=2, payload=256),
    "Voice": Plan(protocol="UDP", rate=0.08, payload=200, duration=15, dscp=46),
    "Audio": Plan(protocol="UDP", rate=1.536, payload=960, duration=15, dscp=34),
    "Video": Plan(protocol="UDP", rate=10, payload=1200, duration=15, dscp=34),
    "WAN Performance": Plan(duration=30, warmup=3, timeout=15, direction="sequential", rate=5),
}
