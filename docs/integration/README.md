# External integration v1 | Beacon v0.5 and PiNT Hardware

This is the handover point for work in **other** repositories. Both clients can operate offline. No Beacon installation, shared database, working tree dependency, API key or background service is required. This repository implements the producer and controller. It does not claim that either consumer has shipped support.

## Choose the boundary

* For Beacon, begin with a read-only importer for [network.run/1](run-v1.schema.json). Read [the field guide](results.md) and [three independent fixtures](examples/). Validate with a local Draft 2020-12 validator plus the semantic checks in `flow.exchange.validate`. Never resolve schema links over the network. Run `python -m pytest tests/test_contract.py tests/test_exchange.py tests/test_aggregate.py` here. Retain the original record and unknown non-executable fields. Reject an unknown major version. No file grants permission to start a test.
* For a Raspberry Pi 4B, use a 64-bit OS with Python 3.11+ and the [headless installation](../headless.md). The base package has no GUI requirement. Use the CLI as an unprivileged child process, or the authenticated participant described below. Pass paths only from trusted local operator configuration. Do not install a daemon automatically. Test physical thermal, CPU, link and storage limits.
* For a standard peer just use iPerf3. The engine speaks its normal protocol with no custom headers or credentials. A managed host still opens stock ports. Control authentication never restricts those ports.

### Local process contract

Use `python -m flow.cli --json` as the command prefix or the installed `pint-flow-host --json`. Read UTF-8 JSON objects, one per line on stdout. Keep stderr separate. Do not interpolate shell commands. Foreground commands remain alive until stopped or expired. Wait for Ready and verify status before testing. Use a unique local instance name per service. The status socket is private to the Unix account. It never accepts network connections or acts on a saved PID.

```sh
python -m flow.cli --json version
python -m flow.cli --json doctor --engine /usr/bin/iperf3
python -m flow.cli --json interfaces
python -m flow.cli --json server start --instance bench --engine /usr/bin/iperf3 --bind 127.0.0.1 --port 5201 --mode timed --seconds 120
# Second shell on the same machine
python -m flow.cli --json server status --instance bench
python -m flow.cli --json server stop --instance bench
```

Version advertises the supported contracts. Doctor reports `network.capabilities/1`, application version, engine path and version, discovered flags, control protocol and maximum client count. Gate features on actual flags. Missing engine or invalid arguments must leave offline evidence readable. Exit 0 means success, 1 execution error, 2 CLI syntax error and 3 inactive instance. Standard `network.server/1` status contains state, running, bind, port, mode, elapsed and remaining_s in seconds, client, error, example, addresses, limits and engine. Inactive has just state and running plus schema. Persistent has null remaining_s. A timed or one-off host stops even mid-test at expiry. An engine error can end in Failed. An expired or terminated process will subsequently be Inactive. Preserve its final event.

```json
{"schema":"network.server/1","state":"Inactive","running":false}
```

For multiple endpoints start one managed host via [the two-client walkthrough](../managed.md). Its status includes endpoint_id, state, running, remaining_s, engine, bind, first port, slots and an array of per-listener status objects. Wait for operator approval. One distinct port and process per selected client, maximum four. `--ticket-stdin` reads one invitation line from a private pipe instead of prompting. Do not pass it in argv, persist it or capture it in logs. Show the short comparison code from stderr to the operator only. The same status and stop commands apply using the join instance name. Sessions normally last an hour. The host rejects a job that would exceed its remaining lifetime.

## Authenticated control

Preferred integration uses the installed Python library. Build a local `flow.storage.Store` with a dedicated private directory for each physical endpoint. Its endpoint UUID persists across launches. Never copy a populated archive to other devices. Construct `flow.control.Controller(bind, port, store)` on an explicit operator request. Use `invite()` once per peer. Use `peers()`, compare codes out of band and call `approve(id)` only after a visible match. `revoke(id)` stops the peer and closes its channel. Use `start(plan, client_ids, baseline_mbps, experiment, notes)`, poll status and report, call `cancel()` to stop the group and `close()` in a finally block. The call starts a worker. Wait for `job.join()` or the final report before reading group evidence. One endpoint UUID counts once. Never treat streams as stations.

An endpoint uses `flow.control.Endpoint(engine, store, name, label, plan, slots, server=False, ttl=3600)` with an explicitly approved local Plan and engine from `flow.engine.discover`. Call `connect(controller_ip, port, invitation)`, display code and status, and provide cancel and close controls. The controller cannot choose an executable, source bind or probe. The endpoint pins a literal destination at preparation and checks it again at execution. Select only a finite authorised rate. A controller can also explicitly join once as a client. This is a trusted lab control surface. Use it only with intended peers and an authorised path.

The wire identifier is **network.control/1**. Use the library for framing, certificate checks and precise message definitions. The controller generates an ephemeral certificate. The invitation combines its SHA-256 fingerprint with a random one-time bearer ticket. The recipient must obtain it privately from the intended controller. TLS 1.3 certificate pin verification precedes ticket transfer. Ticket expiry is 120 seconds by default. No trust persists after disconnect. Do not implement an insecure fallback. After pinning, frames are a four-byte big-endian length followed by a UTF-8 JSON object, maximum 8 MiB. Duplicate keys and non-finite numbers are rejected. The endpoint sends ticket, receives paired, then sends protocol, endpoint features and comparison code. Pending accepts heartbeat and approval only. Commands are serial request/response objects with an action field. Errors return an error field.

1. Five ping exchanges estimate endpoint UTC minus controller UTC from the minimum monotonic round trip. Half that round trip estimates uncertainty, excluding clock drift and engine reporting jitter.
2. Prepare assigns group and experiment UUIDs, clock evidence, slot count and bounded settings. The server confirms the exact port pool before the clients receive their assignments. No readiness connection consumes a stock listener.
3. Arm specifies a future controller Unix timestamp in seconds. Every client acknowledges before go. Local monotonic scheduling is approximate. Poll returns phase, rate and eventual record. Cancel releases reservations. There is no remote shell, generic file operation, AP configuration or remote install.
4. An interrupted committed client keeps a finite local job and archive. Issue a fresh invitation, verify the same endpoint ID and approve. Recover requests the last group only. The original clock estimate, assigned test settings, AP label and planned start must match on recovery. Duplicate IDs do not add a second measurement. There is no automatic traffic replay. Local Stop overrides continued collection.

## Correlation and gaps

Use `experiment_id` for matched scenarios, `group_id` for a single coordinated start, `id` for deduplication and `endpoint_id` for a device. Profile revisions snapshot settings. Match the experiment code verbatim across controllers. UTC bounds derive from a UTC anchor and monotonic intervals. The managed leg records the observed engine start event when available. This is a process observation, not a hardware timestamp. Null clock quality precludes cross-host aggregation. For live receiver intervals also require [engine timing bounds](results.md). Respect source, outcome, sender/receiver role and omissions independently. Never assume a stock file is live. Never merge simulated data into physical experiments.

Controller **Save group JSON** writes an unredacted `network.group/1` document. Join clients to separately exported run files by run_id. The report carries planned_controller_utc_s, server_id, server_clock, settings, expected and missing endpoint arrays, actual starts, per-client summaries, latency and clock quality, tolerance_ms and directions. Each direction includes mbps, ap_mbps, contributors, excluded, overlap_s, excluded_s, partial, loss_percent and reason. Missing rates are null. Read [the numerical method](../wlan-001.md). Clock tolerance does not correct missing data. Manual AP labels do not verify association. A native consumer should present warnings, allow review of reduced membership, and keep configuration, observed BSSID and independent OFDMA evidence distinct.

Test two and four loopback participants with `python -m flow.pilot --clients 2` and `--clients 4`, adding an absolute `--engine` path as necessary. These use genuine local traffic, never physical Wi-Fi. For completely offline simulated arithmetic use the examples and `tests/test_aggregate.py`. Validate a Pi 4B and at least two real wireless stations before accepting field behaviour.
