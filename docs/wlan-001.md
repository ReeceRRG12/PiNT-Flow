# WLAN-001 physical worksheet

Run `python -m pytest -q tests/test_aggregate.py` for SIMULATED two- and four-client arithmetic. The following experiment requires physical equipment. No results are assumed.

1. Establish a wired baseline above the aggregate target. Record server CPU, NIC, switch uplink and actual negotiated rate. Rule out a host limit before attributing a plateau to Wi-Fi.
2. Place one client on each AP for a pilot, then two per AP. Verify BSSID and band before and after every test. Flag roaming, VPN or Ethernet routing. If Flow sees a client roam, it adds a warning to that run and to the group report, and `penalty` gives no figure. Repeat that group. Use the same Flow version on every device, because a controller on 0.6.1 or earlier does not report a roam. Hold firmware, power, locations, width, client assignments and offered loads constant within pairs.
3. Use `flow.aggregate.matrix()` for the editable order. At 20 MHz where permitted, compare 5 GHz 36/36 with 36/44, then separately 2.4 GHz 1/1 with 1/11. Include AP-A alone, AP-B alone and AP-A loaded with AP-B idle. Reverse order each repetition. The operator handles AP settings independently.
4. Run five repetitions per condition, 10 s warm-up and 120 s measured. Separate explicitly authorised TCP saturation from fixed UDP, for example 2 Mbps per client with 256-byte payloads. Include idle and recovery windows with the same authorised latency target. Record all changes.

| Client | AP label | BSSID before / after | Receiver Mbps | Idle / loaded median ms | p95 / p99 ms | Loss counts |
|---|---|---|---|---|---|---|
| 1 | A | | | | | |
| 2 | B | | | | | |
| 3 | A | | | | | |
| 4 | B | | | | | |

Record experiment, group, repetition, band, channels, workload, direction, AP totals, combined Mbps, missing clients, clock uncertainty, overlap and excluded seconds. Record configured OFDMA and independently observed scheduling separately with evidence. Unknown stays unknown. Traffic counters and broad Wi-Fi mode changes cannot isolate scheduling.

Use receiver intervals only. Correct UTC offsets and require both boundaries to match within 25 ms including both clients’ clock and receiver timing uncertainties. The intervals must still overlap after allowing for those uncertainties. Missing starts, tails and interior gaps must remain visible. Divide total bits by summed matched window durations, using mean endpoint duration per window. Excluded seconds cover the unused span including gaps. Report subsets separately. Keep individual latency distributions and weight loss by packet counts.

Report median and range over matched repeats. Capacity penalty is 100 × (1 − shared / separate) percent. Leave unavailable for missing, partial, roamed, unmatched or zero-baseline comparisons.

Generate the 100-row counterbalanced worksheet with `python -m flow.cli --json matrix > wlan-001.json`. Override `--warmup 10 --duration 120 --repetitions 5` to edit the matrix. Each row is an operator-triggered group. Keep the experiment code, server, offered ceiling and clients fixed for each pair. Managed TCP capacity tests use a finite, deliberately approved ceiling above expected capacity. A ceiling plateau is inconclusive. Save both unredacted group files and run `python -m flow.cli --json penalty shared.json separate.json`. Only use pairs checked against the worksheet, including RF conditions and actual associations. The command checks identifiers, settings and coverage, but cannot confirm channels.
