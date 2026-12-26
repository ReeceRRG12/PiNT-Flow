# Run evidence for external tools

Validate the JSON document on disk. The Python loader adds an empty local `raw` collection to imported native records. This in-memory field is excluded from the exchange schema.

Use [network.run/1](run-v1.schema.json) to transfer one endpoint’s evidence as one UTF-8 JSON object. Flow can produce and inspect these files independently. Use the [offline compatibility check](README.md#check-flow-desktop-and-beacon-offline) to verify specific Desktop and Beacon readers. A successful file check cannot establish live protocol or hardware compatibility.

## Reading a record

1. Read a bounded local file. The Flow importer accepts up to 16 MiB and recognises UTF-8 with or without a BOM and UTF-16 with a BOM. Reject duplicate keys, non-finite numbers, invalid units and unsupported schema versions. Use the bundled schema locally. Never fetch a schema specified by a file.
2. Check the exact `schema` value and every required field against [the Draft 2020-12 schema](run-v1.schema.json). Apply the cross-field checks below as well. Unknown optional fields are inert, but choose their names with care. To keep credentials out of shared files, Flow drops a `raw` field at the top level. Flow refuses a file if any other field is called `raw` or `invite`, or has a name containing `credential`, `passw`, `secret`, `pairing`, `private_key`, `token`, `invitation` or `certificate`, in capitals or not. For example, it refuses `token_count`. Each item in `phases` needs a numeric `at` and one of these names: `setup`, `idle`, `warm-up`, `measured`, `recovery`, `cooldown` or `finalising`. Treat all text, settings, addresses and command arguments as untrusted evidence. Never dispatch a test, shell command or file operation from this data.
3. Deduplicate by `id`. Keep the original and flag conflicting copies. Distinguish `source` from `outcome`. A completed simulation is still simulated. An imported stock report has unverified origin.
4. Join only matching experiment, group, direction, repetition and time windows. Keep separate counts of expected, contributing, missing and failed participants. Never replace absent results with zero.

| Field | Meaning |
| --- | --- |
| `id` | Unique run UUID. One run can contain multiple repetitions and directions. |
| `experiment_id`, `group_id` | Experiment and participant group UUIDs. They can coincide for a standalone run. |
| `endpoint_id` | Participant UUID. Parallel streams on one endpoint remain one participant. Stock imports use a file-derived identity that cannot establish a physical device. |
| `profile_revision` | Snapshot UUID. Compare the actual `config` fields too. A different allocated port can produce a distinct revision. |
| `beacon_code`, `label`, `notes` | Optional operator annotations. A code can link to a survey or experiment. A manual AP label cannot prove an association. |
| `source`, `role`, `engine` | Evidence origin, recording endpoint role and engine version where known. Each metric carries its own sender or receiver role. |
| `path`, `observed`, `legs` | Predicted route, observed socket addresses and per-leg evidence when available. Missing Wi-Fi fields mean unknown. |
| `config` | Snapshot of requested settings. Duration, warm-up, idle, recovery, cooldown, interval and timeout are seconds. Rate is decimal Mbps per client per direction. Payload is bytes. DSCP −1 means unset. Imported or redacted data may omit fields. |
| `redacted` | When true, identifiers are regenerated and fields including host details, free text and raw logs are excluded. `engine` reads `redacted` unless the test used Flow's own engine. Do not use these IDs to correlate separate exports. |

All identifiers are lowercase, hyphenated UUID strings. The schema excludes raw engine captures. Stock iPerf3 JSON, line-delimited streams, CSV and printable HTML are separate export formats. A stock import can provide only a subset of the fields. The importer creates deterministic IDs from its canonicalised report. The portable envelope carries neither credentials nor pairing material. Keep secrets out of operator notes.

## Time and calculations

`started` and `ended` are ISO 8601 UTC anchors. `elapsed` uses local monotonic seconds. Clock corrections can make wall-clock differences disagree with elapsed time. Imported timestamps or durations may be null. Interval `start` and `end` are local seconds on the run timeline. Imported omitted intervals may start before zero. Require positive `seconds` and agreement with `end − start` to within 0.0011 s. Skip `omitted` intervals for measured results.

`start_utc` and `end_utc` identify both UTC boundaries or are both null. The `clock` object records method, sample count and an estimated endpoint UTC minus controller UTC offset in milliseconds. Subtract `offset_ms` from each endpoint timestamp to express it on the controller clock. Null offset or uncertainty means alignment is unverified. UTC anchoring alone cannot establish accurate synchronisation. Carry the uncertainty and the accepted tolerance with any calculation.

Live receiver intervals use the paired optional fields `timing_source` and `timing_uncertainty_ms`. A receiver window is bracketed by the local engine launch plus any warm-up, and the observed arrival of output minus the receiver's final measured interval end. The midpoint is the estimated origin, with half the width as timing uncertainty. This is `receiver-window`. A directly observed client start can tighten the upper bound for a download without warm-up, recorded as `client-start`. A remote upload receiver never borrows the client's start event. Keep individual evidence if these bounds cannot be established.

For a live group, add each endpoint's timing uncertainty to its clock uncertainty. Require both corrected boundaries to match pairwise within 25 ms including both endpoints’ combined uncertainties. Unknown timing evidence prevents that live interval from contributing. Simulated fixtures can supply exact synthetic boundaries. Check measured coverage against both the requested duration and receiver summaries. A common missing edge remains partial even if all surviving intervals match. A partial group cannot support a capacity penalty.

- `upload` runs from client to server. `download` runs from server to client. Sequential and simultaneous tests both report the directions separately.
- Check `mbps = 8 × bytes / seconds / 1,000,000`. The importer allows relative tolerance 0.000001 or absolute tolerance 0.00000001 Mbps. Only `role = receiver` establishes receiver goodput. Sender intervals and receiver summaries can coexist. Never add them together.
- For group goodput, keep intervals disjoint within each receiver. Across receivers, matched intervals must share time even after allowing for timing uncertainty. Two short intervals that merely touch or fall within the boundary tolerance do not qualify. Sum their received bytes and divide eight times that sum by the covered seconds and one million. Count elapsed seconds once. Preserve gaps and excluded time. Whole-run averages cannot establish common coverage.
- Packet loss is weighted by counts. Sum receiver `lost_packets` and divide by summed `packets` for the same coverage. Reject lost counts greater than totals. A missing or zero denominator gives no percentage. Keep TCP sender retransmissions separate from Wi-Fi retries and UDP receiver jitter.
- See [latency semantics](../latency.md) for raw sample statuses and percentile calculations. Pool comparable raw RTT samples only. Never average endpoint percentiles.

A constrained consumer can discard optional details after validation. Preserve exact integer counters, the original provenance and the participant UUIDs. Do not infer OFDMA use, channel allocation or the cause of a bottleneck from throughput.

## Offline fixtures

The following are **SIMULATED** records. No physical result or test destination is supplied for use.

| Fixture | Expected interpretation |
| --- | --- |
| [Client A](examples/simulated-client-a.json) | 20,000,000 receiver bytes in two seconds, or 80 Mbps. |
| [Client B](examples/simulated-client-b.json) | 22,500,000 receiver bytes in two seconds, or 90 Mbps. Its synthetic clock is 2 ms ahead. |
| [Sender only](examples/simulated-sender-only.json) | 70 Mbps sender estimate. Receiver bytes and clock alignment are unavailable. |

Subtracting the synthetic offsets matches two one-second windows for A and B. Their 42,500,000 bytes give 170 Mbps over two seconds. The sender-only fixture belongs to a different group.

From the project root, use `python -m pytest -q tests/test_contract.py` in the project test environment. The tests check required fields, example arithmetic, import, redaction and round trips. The test extra includes Python `jsonschema` 4.17.3 or later in the 4.x series. The independent Draft 2020-12 check is required by the suite and has no runtime dependency in the app.
