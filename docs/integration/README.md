# External integration v1 | PiNT Flow

This guide covers the Flow producer, controller and portable result contracts. Flow works without a Beacon installation, shared database, working tree dependency, API key or background service. Check each consumer’s own capabilities before choosing a live protocol.

## AV video path

The separate [AV v1 kit](../../flow/av/v1/README.md) contains the catalogue, test sequence, supervision protocol, result schema and portable fixtures. Desktop and Beacon can each bundle the wheel or implement the contracts independently. Neither needs an installed copy of standalone Flow. Simulation is the default. The live beta requires an AV-capable operator at both ends, even when the receiver is the client. Keep the AV invitation and results separate from native discovery, Controller and `network.run/1`.

## mDNS discovery

Browse **`_pint-flow._tcp.local.`** on the client's selected LAN interface. For APIs that take the domain separately use `_pint-flow._tcp` and `local.`. Flow 0.7.6 advertises a native server while it is waiting for its one connection. Discovery leaves the final Flow 0.4 TCP handshakes unchanged.

**Do not probe the TCP port.** A successful connection takes the only test slot, even if the handshake fails. Resolve the DNS-SD instance, display the result for selection and connect only when the operator starts a test.

For example, a LAN speed test server on `192.0.2.51` publishes these records.

| Record | Example value |
| --- | --- |
| PTR for `_pint-flow._tcp.local.` | `PiNT Flow 192-0-2-51 (5202)._pint-flow._tcp.local.` |
| SRV for that instance | `0 0 5202 pint-flow-192-0-2-51-5202.local.` |
| A for the SRV target | `192.0.2.51` |
| TXT for that instance | `txtvers=1` `version=0.7.6` `mode=speed` `wire=2` `seconds=10` |

For a default **Limited test**, including the headless server, TXT contains `txtvers=1` `version=0.7.6` `mode=limited` `wire=1` `seconds=2` `max_bps=1000000`. Each key and value is a separate `key=value` string.

* Use `txtvers` for the discovery format. `version` identifies the application build. Match `mode` and `wire` to the native PNTI handshake. Ignore unknown keys. Skip unsupported formats or conflicting modes.
* `seconds` is the duration per direction for speed tests and the maximum per direction for limited tests. Limited tests also give the maximum rate in bits per second. A client requesting two seconds at 1 Mbps needs at least `seconds=2` and `max_bps=1000000`.
* Use the resolved IPv4 address and SRV port, including custom ports. The instance label can change on a name conflict. Never parse an endpoint from a label. Keep the client's source interface explicit and retain manual IP entry.
* Treat discovery as unverified input. Validate the endpoint as for a manual test and present the selected mode before starting. The TLS session does not verify peer identity.
* Remove a result on withdrawal or TTL expiry. Flow requests withdrawal on first accept, stop, listener failure or expiry. Records have a 30-second TTL in case the link disappears. A cached result cannot guarantee a free slot.

The optional desktop checkbox **Advertise via mDNS** defaults to on. The CLI equivalent for opting out is `server start --no-mdns`. Clients, offline operation, loopback, iPerf3 and managed sessions do not advertise.

## Flow 0.7.6 engine choice

[PiNT Flow TCP/1](../native.md) is the default for one native client and one native server. Desktop and Beacon use `flow.native.run_ip` with a numeric IPv4 address and TCP 5202 by default. The default desktop **LAN speed test** uses `flow.native.speed_plan` and requires `NativeServer(..., speed_test=True)`. The client and listener must agree on **LAN speed test** or **Limited test**. Standalone Flow clients use the same test. It runs independently of `network.control/1`. Existing managed groups and stock peers use iPerf3. No engine fallback takes place.

Native and stock results use [network.run/1](run-v1.schema.json). Identify the native engine by `engine` equal to `PiNT Flow TCP/1`. Keep `config.protocol` as `TCP`. Check the record source and outcome independently. Both a successful native simulation and an interrupted one have `source` equal to `simulated`. A live native run can be partial if only one direction completed. Keep results from different engines separate.

The CLI defaults to native capabilities. The [headless guide](../headless.md#operation) covers IP tests, limits and status. Use `PINT_FLOW_OFFLINE=1` before starting the process for offline verification and review. An importer must never use a file to select an executable, supply an invitation or start a connection.

## Check Flow, Desktop and Beacon offline

From a Flow source checkout with the test dependencies installed, use trusted local copies of the matching Beacon and Desktop integration changes. The check imports the two file readers directly. It never runs an installed application or starts a listener.

```sh
python -I -B scripts/check_interop_offline.py \
  --beacon /path/to/PiNT-Beacon \
  --desktop /path/to/PiNT-Desktop
```

The script enables the offline hold and installs Flow’s Python audit guard before loading any product modules. It compares the schemas and saved simulation, runs a fresh simulation in memory, exports records through Desktop, then checks the original and returned JSON in Beacon and Flow. The cases also cover partial, cancelled, redacted and stock evidence. The readers must reject conflicting origins, private invitations, unsupported versions and invalid configuration. Imported settings must stay inert.

## Choose the boundary

* For a new consumer, begin with a read-only importer for [network.run/1](run-v1.schema.json). Read [the field guide](results.md) and [three independent fixtures](examples/). Validate with a local Draft 2020-12 validator plus the semantic checks in `flow.exchange.validate`. Never resolve schema links over the network. Run `python -m pytest tests/test_contract.py tests/test_exchange.py tests/test_aggregate.py` here. Retain the original record and unknown non-executable fields. Reject an unknown major version. No file grants permission to start a test.
* For a Raspberry Pi 4B, use a 64-bit OS with Python 3.11+ and the [headless installation](../headless.md). The base package has no GUI requirement. Use the CLI as an unprivileged child process, or the authenticated participant described below. Pass paths only from trusted local operator configuration. Do not install a daemon automatically. Test physical thermal, CPU, link and storage limits.
* For a standard peer just use iPerf3. The engine speaks its normal protocol with no custom headers or credentials. A managed host still opens stock ports. Control authentication never restricts those ports.

### Local process contract

Use `python -m flow.cli --json` as the command prefix or the installed `pint-flow-host --json`. Read UTF-8 JSON objects, one per line on stdout. Keep stderr separate. Do not interpolate shell commands. Foreground servers stay active until completion, cancellation, expiry or failure. Wait for Ready and verify status before testing. A test connection can consume a one-use listener. Use a unique local instance name per service. The status socket is private to the Unix account. It never accepts network connections or acts on a saved PID.

The following commands report contracts and native capabilities, then demonstrate an explicitly selected stock server on loopback. Substitute an absolute path to a trusted iPerf3 executable.

```sh
python -m flow.cli --json version
python -m flow.cli --json doctor
python -m flow.cli --json doctor --engine /usr/bin/iperf3
python -m flow.cli --json interfaces
python -m flow.cli --json server start --instance bench --engine /usr/bin/iperf3 --bind 127.0.0.1 --port 5201 --mode timed --seconds 120
# Second shell on the same machine
python -m flow.cli --json server status --instance bench
python -m flow.cli --json server stop --instance bench
```

Version lists the contracts for results, servers, managed control and groups. Both doctor responses use `network.capabilities/1`. The native response includes application version, engine name, port, supported operations, one-client limit, live availability and a notice. With `--engine`, the response describes the stock engine path, version, discovered flags, control protocol and maximum managed client count. Gate features on actual flags. Missing engines and invalid arguments must leave offline evidence readable.

Exit 0 means success, 1 execution error, 2 CLI syntax error and 3 inactive instance. Standard `network.server/1` status contains state, running, bind, port, mode, elapsed and remaining_s in seconds, client, error, example, addresses, limits and engine. Inactive has just state and running plus schema. A persistent stock listener has null remaining_s. A timed or one-off host stops even mid-test at expiry. Preserve the final event because the next status query can report Inactive.

```json
{"schema":"network.server/1","state":"Inactive","running":false}
```

For multiple endpoints, select iPerf3 in Client on the controller and participating desktops. Use a trusted iPerf3 path on the managed host and follow [the two-client walkthrough](../managed.md). Its status includes endpoint_id, state, running, remaining_s, engine, bind, first port, slots and an array of per-listener status objects. Wait for operator approval. One distinct port and process per selected client, maximum four. `--ticket-stdin` reads one invitation line from a private pipe instead of prompting. Do not pass it in argv, persist it or capture it in logs. Show the short comparison code from stderr to the operator only. The same status and stop commands apply using the join instance name. Sessions normally last an hour. The host rejects a job that would exceed its remaining lifetime.

## Authenticated control

This section applies only to managed iPerf3 sessions. Controller invitations do not apply to native IP tests.

Keep the stock port pool separate from any native listener on the same host. For example, two managed clients starting at TCP 5201 also use TCP 5202, the default native port.

Preferred integration uses the installed Python library. Build a local `flow.storage.Store` with a dedicated private directory for each physical endpoint. Its endpoint UUID persists across launches. Never copy a populated archive to other devices. Construct `flow.control.Controller(bind, port, store)` on an explicit operator request. Use `invite()` once per peer. Use `peers()`, compare codes out of band and call `approve(id)` only after a visible match. `revoke(id)` stops the peer and closes its channel. Use `start(plan, client_ids, baseline_mbps, experiment, notes)`, poll status and report, call `cancel()` to stop the group and `close()` in a finally block. The call starts a worker. Wait for `job.join()` or the final report before reading group evidence. One endpoint UUID counts once. Never treat streams as stations.

An endpoint uses `flow.control.Endpoint(engine, store, name, label, plan, slots, server=False, ttl=3600)` with an explicitly approved local Plan and engine from `flow.engine.discover`. Call `connect(controller_ip, port, invitation)`, display code and status, and provide cancel and close controls. The controller cannot choose an executable, source bind or probe. The endpoint pins a literal destination at preparation and checks it again at execution. Select only a finite authorised rate. A controller can also explicitly join once as a client. This is a trusted lab control surface. Use it only with intended peers and an authorised path.

The wire identifier is **network.control/1**. Use the library for framing, certificate checks and precise message definitions. The controller generates an ephemeral certificate. The invitation combines its SHA-256 fingerprint with a random one-time bearer ticket. The recipient must obtain it privately from the intended controller. TLS 1.3 certificate pin verification precedes ticket transfer. Ticket expiry is 120 seconds by default. No trust persists after disconnect. Do not implement an insecure fallback. After pinning, frames are a four-byte big-endian length followed by a UTF-8 JSON object, maximum 8 MiB. Duplicate keys and non-finite numbers are rejected. The endpoint sends ticket, receives paired, then sends protocol, endpoint features and comparison code. Pending accepts heartbeat and approval only. Commands are serial request/response objects with an action field. Errors return an error field.

1. Five ping exchanges estimate endpoint UTC minus controller UTC from the minimum monotonic round trip. Half that round trip estimates uncertainty, excluding clock drift and engine reporting jitter.
2. Prepare assigns group and experiment UUIDs, clock evidence, slot count and bounded settings. The server confirms the exact port pool before the clients receive their assignments. From Flow 0.6.6, Prepare includes the group’s first port as a top-level `base_port` field. Clients check it against their local approval. When an older controller omits it, clients protect every possible group port around their assigned slot from TCP latency probes. No readiness connection consumes a stock listener.
3. Arm specifies a future controller Unix timestamp in seconds. Every client acknowledges before go. Local monotonic scheduling is approximate. Poll returns phase, rate and eventual record. Cancel releases reservations. There is no remote shell, generic file operation, AP configuration or remote install.
4. An interrupted committed client keeps a finite local job and archive. Issue a fresh invitation, verify the same endpoint ID and approve. Recover applies to the last group only. If the controller already validated the result but could not save it, Recover retries the local save without contacting a client. The original clock estimate, assigned test settings, AP label and planned start must match on recovery. Duplicate IDs do not add a second measurement. There is no automatic traffic replay. Local Stop overrides continued collection.

## Correlation and gaps

Use `experiment_id` for matched scenarios, `group_id` for a single coordinated start, `id` for deduplication and `endpoint_id` for a device. Profile revisions snapshot settings. Match the experiment code verbatim across controllers. UTC bounds derive from a UTC anchor and monotonic intervals. The managed leg records the observed engine start event when available. This is a process observation, not a hardware timestamp. Null clock quality precludes cross-host aggregation. For live receiver intervals also require [engine timing bounds](results.md). Respect source, outcome, sender/receiver role and omissions independently. Never assume a stock file is live. Never merge simulated data into physical experiments.

Controller **Save group JSON** writes an unredacted `network.group/1` document. Join clients to separately exported run files by run_id. The report carries planned_controller_utc_s, server_id, server_clock, settings, expected and missing endpoint arrays, actual starts, per-client summaries, latency and clock quality, tolerance_ms and directions. Each direction includes mbps, ap_mbps, contributors, excluded, overlap_s, excluded_s, partial, loss_percent and reason. Missing rates are null. Read [the numerical method](../wlan-001.md). Clock tolerance does not correct missing data. Manual AP labels do not verify association. A consumer should present warnings, allow review of reduced membership, and keep configuration, observed BSSID and independent OFDMA evidence distinct.

Test two and four loopback participants with `python -m flow.pilot --engine /usr/bin/iperf3 --clients 2` and `--clients 4`. The path to a trusted iPerf3 is required. These use genuine local traffic, never physical Wi-Fi. For completely offline simulated arithmetic use the examples and `tests/test_aggregate.py`. Validate a Pi 4B and at least two real wireless stations before accepting field behaviour.
