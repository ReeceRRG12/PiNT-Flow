# PiNT Flow TCP/1

PiNT Flow 0.4 defaults to a single TCP connection between two explicitly selected IPv4 endpoints. The server issues a private invitation. The client can upload, download or do both in sequence. A successful pairing starts the requested measurement automatically. Choose iPerf3 explicitly for stock peers or managed groups.

For a first test, open **Server**, choose the server’s LAN address and select **Start server**. On **Client**, enter that address and port, choose the client’s local address and check the source. Paste the private invitation last. Review the load before selecting **Start test**. For a terminal walkthrough see [headless operation](headless.md#operation).

## What the example does

Choose **Run simulation** in the native client or run `pint-flow-host --json simulate`. The example uses a fixed 1 Mbps rate for two seconds each way. Set `PINT_FLOW_OFFLINE=1` before starting Flow to restrict the process to offline operation, including on macOS, Windows and Linux. In that mode live tests, loopback transfers, listeners, pairing and iPerf3 execution are blocked.

The simulation pairs two TLS endpoints using memory buffers and a private queue in each direction. It runs the same handshake, authorisation, payload pacing, receiver accounting and completion logic as the native protocol. Both endpoint addresses are placeholders. TLS identity creation briefly uses a temporary certificate and key file in a private directory. The simulation ignores saved destinations, needs no iPerf3 executable and leaves History untouched.

A successful simulation produces a `network.run/1` record with `source` and `outcome` both set to `simulated`. It demonstrates calculation and protocol behaviour. It cannot measure network performance. A failed, interrupted or cancelled example retains its simulated origin.

## Native session

| Setting | Starting value | Enforced bounds |
| --- | --- | --- |
| Transport | TCP 5202, TLS 1.3 | One stream, numeric IPv4 at each end, explicit source. TCP 5201 is reserved for stock peers. |
| Server | One invitation, 120 seconds | 1 to 300 seconds including setup and any transfer. The first accepted connection consumes the listener even if pairing fails. |
| Direction | Upload then download | Upload, download or sequential. Only one direction sends measurement payload at a time. |
| Rate | 1 Mbps | 0.1 to 100 Mbps. Each endpoint enforces its limits. No uncapped native mode. |
| Duration | 2 seconds per direction | 1 to 10 seconds per direction. |
| Payload | 250,000 bytes per direction | Floor of rate in bits per second times duration divided by eight. At most 125,000,000 bytes in one direction at the highest settings. |

These limits apply to application payload. TLS, TCP and other overhead also use capacity. Even a capped test may interfere with a slow or busy link. A capped result describes delivery at the chosen load. It cannot establish maximum capacity.

The connection layer uses the selected source address and interface. It checks the actual socket addresses, server port and retained interface selection. Loopback is accepted only at both ends. A local LAN address cannot be its own destination. Endpoint translation or a different peer address fails approval. A source preview only inspects local state. It cannot prove reachability, macOS permission or which physical path a packet took.

### Wire sequence

The protocol uses fixed-size binary control records in network byte order.

1. The server creates a temporary TLS identity and a fresh 32-byte secret. The invitation carries the PF1 prefix, the certificate fingerprint and a URL-safe token. Anyone with the invitation can use it within its lifetime. Transfer it privately. The client verifies the pinned certificate before sending the secret. The invitation never belongs in a run, log, command argument or public status event.
2. The client sends the protocol version, token, client and server IPv4 addresses, server port, direction, seconds, integer bits per second and byte limit. The server checks these against the accepted connection and its own caps. It rejects unsupported requests. Both sides confirm the same terms before any measurement payload.
3. For each direction the receiver announces readiness and the sender marks the start. The sender allows one frame per 10 ms slot, skipping missed slots. A four-byte frame length precedes each payload. Zero length ends the transfer. The receiver bounds the frame size before reading it, total byte count, frame count, time and accumulated burst allowance. The five-frame allowance accommodates short delays. A longer stall followed by bunched deliveries can still end a run.
4. The receiver reports monotonic elapsed microseconds and observed payload bytes in one-second windows. Each completed frame belongs to its arrival window. The final window includes any tail until the end marker. The sender rejects inconsistent totals or implausible timing. A finish and acknowledgement close the session. The in-process listener and stream are scoped to the owner. No native helper, daemon, retry or automatic downgrade is involved.

The client computes receiver Mbps as eight times observed application bytes divided by measured seconds and one million. Upload timing uses a bracket around the remote receiver’s start, with half the bracket width recorded as uncertainty. Download timing is local. Intervals are emitted after a verified leg. An incomplete leg supplies no fabricated average. The peer’s report remains a claim by the invited endpoint. Independent calibration is outstanding.

The session has a hard lifetime and shorter connection, handshake, transfer and completion deadlines. Non-blocking I/O checks cancellation at each step and polls at most 100 ms at a time. Address ownership is sampled at least every 250 ms during normal execution. The guard stops on a missing or moved source and on a large disagreement between wall and monotonic elapsed time. Short link changes between samples can escape detection.

## Compatibility and host safeguards

* Native tests run inside Flow without invoking iPerf3. The optional iPerf3 mode uses standard unauthenticated listeners, supports UDP and parallel streams, and retains its own pacing behaviour.
* On macOS, check **System Settings → Privacy & Security → Local Network** if authorisation is unclear. A timeout can also follow a route or listener failure. Native preview uses local information without a UDP probe. The macOS stock preview checks the route table and rejects ambiguous sources. A stock client with an explicit physical source also requires device binding support. Neither preview opens a test connection to the server.
* No test changes service order, routes, DNS, proxy, VPN or firewall settings. A listener bound to a fixed address stops if the address disappears. A deliberately wildcard stock listener has no single selected interface.
* Native evidence preserves the [v1 result schema](integration/run-v1.schema.json). Comparisons suppress deltas across native and stock engines. Simulated and redacted records cannot supply live settings. A shared evidence format does not establish native network compatibility with another application.

## Verification boundaries

From a source checkout with the test dependencies installed, `python scripts/check_offline.py` runs selected tests with a temporary archive. Its Python audit hook rejects socket construction, network address lookups and child process creation. An attempted operation fails verification even if a caller catches the exception. The hook covers reviewed Python paths. It cannot certify the operating system, native extensions or an installed application.

Loopback tests exercise real sockets on one host. They bypass physical adapter binding and cannot establish LAN permissions or wireless performance. A live test between two computers starts transferring after the handshake. Check spare capacity and start at the default cap. Stop if other connections are affected.

Physical verification of macOS permission prompts, concurrent Wi-Fi and Ethernet on one subnet, link changes, sleep and interrupted sessions remains separate. A successful simulation cannot explain a loss of web access or establish that the problem has been resolved.
