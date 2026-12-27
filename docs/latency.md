# Latency under load

Leave **Authorised probe target** blank for throughput alone. The Latency Under Load profile fills in the destination, and keeps the two the same until you enter another target. Enter a host you have permission to measure to enable the independent probe. Use the same endpoint and method throughout a comparison. A different target from the throughput listener may follow a different path.

- Select **ICMP** for one echo per second using the installed system ping. A filtered target can time out even while throughput works.
- For **TCP connect**, select a separately approved, listening service on a different port. Every attempt establishes and immediately closes a connection without sending application data. The service may log connections. Never select an iPerf3 listener. Connection time includes local scheduling and TCP processing, so compare it only with other TCP connect observations.
- If a probe is unavailable, throughput continues with a warning. No fallback service is contacted. [Windows ping](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/ping) supports explicit source selection for IPv6 only. For Windows IPv4 ICMP select automatic routing. Linux uses [iputils ping](https://man7.org/linux/man-pages/man8/ping.8.html) if installed and permitted. No elevated privileges are requested.

## What the record means

The probe resolves its own address once and records the expected source and interface. Each sample records the phase at dispatch, monotonic seconds since run start and actual seconds since the previous attempt. The first interval is null. The probe allows 900 ms per attempt including tool startup, with an 800 ms Windows echo timeout. It never overlaps attempts. Address binding alone cannot prove the physical route.

On macOS, non-loopback IPv4 probes request the source and device from the probe's own route, including with Automatic route. TCP probes check both on the bound socket before connecting. A probe can trigger Local Network permission before iPerf3 starts.

Idle, measured and recovery statistics use raw observations for the selected endpoint within one run. Warm-up, setup, cooldown and finalisation samples remain on the timeline and are excluded from these summaries. Engines older than iPerf3 3.17 report only at the end, so their loaded samples are timed from launch and the record carries a warning. A final summary counts as evidence of load even without interval reports. If the engine provides neither, the samples count as setup. Samples dispatched after the engine exits are excluded from loaded latency, even while Flow is reading the output or checking the route. Repeated measured windows share one loaded summary. Use a single direction per run for direction-specific comparisons.

- Median is the midpoint of sorted numeric RTTs in milliseconds, averaging the two middle values for even counts. The p95 and p99 use nearest rank, taking the value at one-based position `ceil(p × count)`.
- `count` includes only numeric responses. `timeout_rate` is 100 times timeouts divided by attempts. No attempts means unavailable. A timeout has no RTT. An answer that the target is unreachable counts as a timeout too. An error or a reply below timer resolution also has no numeric RTT and stays distinct from timeout. Excluding unresolved fast replies can bias numeric statistics upwards.
- `delta_ms` is the measured median minus the idle median. A missing median makes the difference unavailable. The latency probe is independent of UDP jitter, UDP loss and TCP retransmissions.

Fewer than 100 numeric responses in a phase are marked sparse. A short run is a connectivity check. For tail latency, allow at least 120 seconds each for idle, load and recovery, then repeat under comparable conditions. Even 100 responses leave p99 sensitive to individual delays.

## Local verification

With the project virtual environment active, run `python -m pytest -q tests/test_latency.py`. Set `FLOW_TEST_ENGINE` to an absolute path to a trusted iPerf3 executable to include the combined test. It uses a temporary one-off IPv4 loopback listener, a 1 Mbps target, two idle seconds, one warm-up second, two measured seconds and two recovery seconds. No wireless path is exercised.
