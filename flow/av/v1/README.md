# AV video path v1 for Flow, Desktop and Beacon

Copy this folder as data, or bundle the Python wheel and its package data inside each app. Each app owns its controls, consent, engine and test lifecycle. No installed Flow, service, shared storage, discovery or cross-app command is needed. These files are inert. Reject unknown versions. Never execute a field from a result. The native TCP handshake and network.run/1 stay separate.

1. Load [catalogue.json](catalogue.json) and [sequence.json](sequence.json). Units are decimal Mbps, seconds, percentages and milliseconds. Require the same version throughout one test.
2. Overlay each [fixture](fixtures.json) case's settings on defaults. Show the direction, peak load, ceiling and duration. Require fresh approval for an isolated network or maintenance window after any edit. Exercise the stop control even offline.
3. Compare the fields in each case's expected object with your result. Validate the whole object against [result.schema.json](result.schema.json) locally. Keep `source=simulated` with its scenario separate from `source=live` with a null scenario and mandatory measurement metadata. Never use a replay as a site measurement or to authorise a run.

## Peers

Use one paced iPerf3 UDP stream over IPv4 per trial. With the client at the encoder end, forward uses upload. At the decoder end, forward uses download (`-R`). Reverse is a separate opt-in run and swaps those flags. Never combine directions. Use one approved local interface and peer throughout.

| Client location | Forward sender | Forward receiver and supervisor | iPerf3 |
| --- | --- | --- | --- |
| Encoder | Client | Peer | Upload |
| Decoder | Peer | Client | Download with `-R` |

**Live beta.** Offline fixtures cover scoring and safety. A GitHub-hosted Linux check exercises the pinned engine at 10 Mbps on an isolated virtual link. This cannot establish field performance or validate other operating systems. Require both operators to review identical loads and opposite locations before pairing. Require directly addressed unicast IPv4 hosts, no address or port translation, MTU of at least 1228, TCP 5212 for control and TCP plus UDP 5201 for iPerf3 by default. Use the same two distinct ports throughout. Limit firewall access to the approved pair. The stock measurement port has no invitation check. Bind each helper to its local IPv4 address, monitor address ownership and stop on change. Linux also requires `--bind-dev`. Address binding on macOS and Windows cannot establish the physical route through a multihomed host.

Use a compatible iPerf3 at both ends. The reference targets 3.22.2 with `--json-stream --forceflush -4 -i 1`, distinct UDP sender and receiver summaries, client connect timeout and pacing, plus reverse support for download. The peer must run a new bounded `-s -1` for **each** step, with `--server-max-duration` equal to the step duration and `--server-bitrate-limit bitsPerSecond/(duration+1)` (for example `500000000/6`). This retains the exact admission cap. The rolling window exceeds the trial because the engine divides by nominal seconds and can trip on packet rounding. Both supervisors check measured pacing against actual interval length. A persistent stock server, a single one-off server or a final `--get-server-output` dump cannot provide live supervision. See [ESnet iPerf3 options](https://software.es.net/iperf/invoking.html).

### Integrating the supervisor

With the wheel bundled, use `flow.av.live.Link(local_ip, peer_ip, port=5201, control_port=5212)` and `live.preview_live(settings, link, peer=is_peer)`. Settings describe **this** computer. After fresh local approval, use a trusted, capability-checked `flow.engine.Engine` and a fresh cancellation event on a worker.

```python
from flow.av import live

options = dict(approved=consent, cancel=stop_event, progress=show_progress)
if is_peer:
    result = live.run_peer(settings, link, engine, invite=show_private_invitation, **options)
else:
    result = live.run_client(settings, link, engine, invitation, **options)
```

Marshal callbacks to the UI thread. Clear the invitation when the callback supplies an empty string. Set the stop event on Stop and close, wait for teardown and require another explicit approval before restarting. Pairing and setup errors can raise exceptions before any measurement exists. Once measuring, display the outcome even when incomplete. Both reports use the **client's** location in `settings.local`, with their own UTC start times and the receiving role in `measurement.supervised_by`. Reports contain both IP addresses. Keep them private. Never save a ticket or engine cookie in a result.

### Independent control implementation

* Reuse Flow's invitation transport with a fresh TLS 1.3 session, pinned peer certificate and a single-use 120-second ticket. The invitation is the lowercase SHA-256 certificate fingerprint, a dot and the unpadded URL-safe token. Use a four-byte big-endian length followed by UTF-8 JSON objects. Client sends `{"ticket":"…"}` once and requires `{"paired":true}`. Check the other IP locally. Limit subsequent AV frames to 16 KiB. Keep this separate from Controller.
* Every subsequent frame has `step`, `type`, `data`. At step zero both send and exactly compare a `plan` object with `protocol=pint.av.control/1`, client-relative `settings`, `link` (local_ip, peer_ip, port, control_port from the client), ordered `rates`, `sequence` and `catalogue` schema identifiers and `target_mbps`. Refuse differences before starting either helper.
* Increment the step once per trial. The client sends `arm` with `[phase, Mbps, seconds]`. The peer independently checks the next allowed step and echoes that array as `ready` only after observing its own listener. Never connect just to check readiness. Only then launch the client. Allow 5 s for plan or arm exchange, 3 s for readiness and 3 s for both starts.
* Send `event` with the iPerf3 event name and data, e.g. `{"step":1,"type":"event","data":{"event":"interval","data":{"sum":{…}}}}`. Relay start metadata (cookie, approved test_start fields, connected host and port pairs, accepted_connection host for the peer), interval sums and the client end sums. The peer sends only its local end summary, `sum_received` for upload or `sum_sent` for download. Check that the final bytes, packets and role agree with the summary exchanged with the client. Verify the matched cookie and both UDP endpoints. Require both successful exits and a `done` frame with null data from each end before scoring. Both sides send and compare a `verdict` frame containing the trial status within two seconds. Each derives the next step from the same observations.
* Until done, send `pulse` with null data every 250 ms. Refuse stale steps, missing starts, malformed events, broken channels or two seconds without a heartbeat or other activity. Independently stop after two seconds without receiver or sender intervals. Bound writes to 250 ms. Allow two seconds after the scheduled measurement for completion. Stop the owned helper on every exit. If you cannot confirm that it has gone, say so in the trial's reason, never score that trial as clean and start nothing else until it has. Send `halt` with `stopped`, `cancelled` or `inconclusive` where possible. No control message may supply an executable or start an unapproved trial.

## Device evidence

The catalogue is for a **DM-NVX-363 at both ends**, using Pixel Perfect Processing. Crestron lists up to 4096 × 2160p60 and describes the decoder rate as following its incoming stream. It gives no separate numeric decoder ceiling for this pair. Check the source, display, firmware, stream type and colour format separately. [DM-NVX-363 specifications, 9496, Encoding/Decoding, Resolutions and note 3](https://docs.crestron.com/en-us/9496/Content/Topics/Specifications/Specifications-363.htm)

| Encoder selection | Evidence used |
| --- | --- |
| Fixed | Operator chooses 200 to 950 Mbps. For 4K60, Crestron warns that below 350 Mbps the screen may go black. Clearing that minimum cannot predict picture quality. |
| Adaptive | The encoder picks a fixed rate from the input format. It does not track network congestion. The catalogue includes 1080p60 at 400, UHD30 at 516.666667, UHD60 at 750 and DCI 4K60 at 781.111111 Mbps. Round up to whole Mbps for budgeting. |
| Variable | Depends on content and resolution. It can drop below 150 Mbps. Budget the 750 Mbps peak. |
| Custom | Generic 1 to 950 Mbps target. No device or format recommendation. |

The [model features](https://docs.crestron.com/en-us/9496/Content/Topics/Overview/Features-363.htm) describe the modes. The [DM-NVX-36x(C) manual, 8879D, printed page 23](https://www.crestron.com/getmedia/8142cddd-b441-4751-b6e7-e2d7518a6c8f/mg_pm_dm_nvx_36x%28c%29#page=29) supplies the adaptive rates. Only the intersection of that table and the model's supported formats can appear in the result. A fitting entry means its documented load is within budget. Never infer resolution or picture quality.

## Reproducing the decisions

These thresholds are Flow policy. They do not come from Crestron. Plan one direction with `-u -l 1200 -b <bits/s> -i 1 --pacing-timer 1000`, one stream, no warm-up or burst. Use 1 to 940 Mbps of UDP payload. Tagged IPv4 Ethernet is estimated at payload × 1270/1200, including 8 B UDP, 20 B IP and 42 B Ethernet, VLAN, preamble and gap. At the cap this is about 995 Mbps. Bursts, tunnels and competing traffic can change the load.

* Quick checks request the whole-Mbps rate needed for the selected budget at 99% delivery, capped at the approved ceiling. Search uses 100 Mbps steps plus the exact ceiling. Start each probe at five seconds. Stop increasing on the first non-clean result. Repeat a borderline result once at the same rate and duration. A clean repeat cannot erase a prior excursion.
* Confirm the best clean request for 30 seconds. If it fails or is borderline, try the previous clean candidate once, subject to the same repeat rule. Allow at most 15 trials, 175 seconds of load and 240 seconds wall time. An operator stop cancels immediately. Abort on two consecutive receiver seconds with at least 1% loss or zero delivery. Two seconds without feedback are inconclusive. Never continue after cancellation, a safety stop or inconclusive evidence.
* Use the client's separate `end.sum_sent` and `end.sum_received` bytes × 8 / seconds / 1,000,000. Ignore the mixed UDP `sum`. Verify the plan, role, direction, matched cookie, contiguous receiver windows and packet counts. The final loss percentage uses the sender packet count in iPerf3 3.22.2, while intervals use their own counts. Missing or contradictory evidence, a sender below 99% of the request or a duration error over 50 ms is inconclusive. Expect 1 s intervals within 50 ms, allowing a short final bucket and 1 ms boundary tolerance.
* Stop if any full sender interval exceeds its elapsed-time payload budget by more than 0.5% plus one datagram. This allowance covers pacing and packet rounding only. Never raise the requested or negotiated rate. For download only, iPerf3 can keep sending until it sees the stop signal. If both receiver summaries and intervals cover the full scheduled time with zero loss and matching counters, allow at most 5 ms extra sender time and at most the corresponding whole datagrams rounded up. Disclose the unmatched count and duration. Do not credit those packets to the receiver. Other unexplained differences are inconclusive.
* The sender worker may complete a write between sampling and resetting its interval counter. If the interval sum is lower than the verified cumulative sender counter, disclose the difference. Allow up to one whole datagram per interval in aggregate only when the samples still cover 99% of scheduled bytes. Greater differences, partial datagrams or samples exceeding the final sender count are inconclusive. Keep receiver byte and packet checks exact.
* Require at least 99% received overall and 95% per full interval, zero lost packets and jitter at most 1 ms both overall and in every receiver interval. For a final fragment shorter than 50 ms starting within 50 ms of the end, check the last full interval both with and without that fragment. Keep its separate loss and jitter observations. If throughput passes, nonzero loss up to 0.1% or jitter above 1 through 2 ms is borderline unless a worse limit is breached. Jitter is iPerf3's estimate. Rank worst interval by greatest loss percentage, then greatest jitter, then lowest throughput. Do not round before scoring.
* `highest_clean_probe_mbps` is provisional. `highest_clean_mbps` is the highest request with both clean probe and clean confirmation. A clean ceiling establishes only a lower bound. `confirmed_payload_mbps` is the minimum of those requests, actual send rates and receiver rates. Keep these fields distinct. Missing values are null.
* Reserve 15% of that payload and budget another 5% of the target for AV traffic beyond the stream. The 5% is a planning allowance separate from Ethernet overhead. Working Mbps = floor(confirmed payload × 0.85 / 1.05). Target headroom = 100 × (1 − target × 1.05 / confirmed payload). A negative value is a deficit. Suppress NVX recommendations below 200 Mbps. Reverse evidence never yields forward recommendations. A configured rate can be valid on the device but too high to prove under this test cap.

Unicast cannot certify multicast forwarding, IGMP, switch queue behaviour or codec performance. Keep Crestron's [non-blocking design and full gigabit per endpoint](https://docs.crestron.com/en-us/9496/Content/Topics/AV-over-IP_Network-Design.htm). Budget other streams and USB separately.

## Offline parity

[Upload burst](examples/burst-probe.json) and [download at the ceiling](examples/ceiling-probe.json) are synthetic iPerf3-shaped inputs. For each second, floor cumulative bits offered × sender percent / 100 / 9600 to whole datagrams and difference successive counts. Round the specified loss percentage of that interval's packets to nearest, ties to even, minimum one for positive loss. Jitter is 0.1 ms, or 0.15 ms for a lossy interval. The summary uses 0.1 ms. Apply `from_mbps` inclusively. Aborted trials have no final summaries.

A Python app bundling this wheel can call `flow.av.example_settings("edge")`, show `flow.av.preview(settings)`, then call `flow.av.simulate(settings, "edge", approved=consent, cancel=stop_event)` on its worker. Use a fresh event per run. The fixture clock advances immediately unless `tick` specifies seconds per replayed second. Compare the [complete result](examples/edge-result.json) and [commissioning report](examples/commissioning.txt). Keep simulations separate from live History.
