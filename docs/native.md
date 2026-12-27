# PiNT Flow TCP/1

The default desktop mode is **LAN speed test**. Start a server on the chosen LAN interface, then enter its IPv4 address in Desktop, Beacon or Flow. One TCP stream measures upload followed by download. Full-speed traffic can slow other applications. Choose **Stop** to interrupt it. Use a trusted LAN because any reachable client can take the test slot.

**Limited test** retains the paced protocol for diagnostics and the [headless client](headless.md#operation). Select the same mode at both ends. iPerf3 remains separate.

The native server advertises [`_pint-flow._tcp.local.`](integration/README.md#mdns-discovery) while it waits on a LAN address. Clear **Advertise via mDNS**, pass `--no-mdns` to `server start` or set `NativeServer(..., advertise=False)` to disable it. Discovery uses IPv4 multicast on UDP 5353. The TCP listener still works by IP if multicast is blocked. A browser should resolve the service without connecting because even a TCP probe takes the single slot.

## What the example does

Choose **Run simulation** in the native client or run `pint-flow-host --json simulate`. The example uses a fixed 1 Mbps rate for two seconds each way. Set `PINT_FLOW_OFFLINE=1` before starting Flow to restrict the process to offline operation, including on macOS, Windows and Linux. In that mode live tests, loopback transfers, listeners, pairing and iPerf3 execution are blocked.

The simulation pairs two TLS endpoints using memory buffers and a private queue in each direction. It runs the same handshake, limit checks, payload pacing, receiver accounting and completion logic as the native protocol. Both endpoint addresses are placeholders. TLS identity creation briefly uses a temporary certificate and key file in a private directory. The simulation ignores saved destinations, needs no iPerf3 executable and leaves History untouched.

A successful simulation produces a `network.run/1` record with `source` and `outcome` both set to `simulated`. It demonstrates calculation and protocol behaviour. It cannot measure network performance. A failed, interrupted or cancelled example retains its simulated origin.

## Native session

| Setting | Starting value | Enforced bounds |
| --- | --- | --- |
| Transport | TCP 5202, TLS 1.3 | One stream, numeric IPv4 at each end, explicit source. TCP 5201 is reserved for stock peers. |
| Server | One connection, 120 seconds | 1 to 3,600 seconds (one hour) including setup and any transfer. The first accepted connection consumes the listener even if negotiation fails. |
| LAN speed test | Upload then download | TCP sends at the available rate for 10 seconds in each direction. The receiver reports achieved application throughput. |
| Limited test | 1 Mbps, two seconds each way | 0.1 to 100 Mbps and 1 to 10 seconds per direction in Flow. Desktop and Beacon use 1 to 100 Mbps for two seconds each way. |

Limited mode has a payload budget of floor(rate in bits per second × duration ÷ 8) bytes per direction. A result near that limit cannot establish maximum speed. In both modes the receiver excludes TCP and TLS overhead and includes the time to drain outstanding data. Endpoints, Wi-Fi conditions and other traffic can all affect results.

The connection layer uses the selected source address and interface. It checks the actual socket addresses, server port and retained interface selection. Loopback is accepted only at both ends. A local LAN address cannot be its own destination. Endpoint translation or a different peer address fails approval. A source preview only inspects local state. It cannot prove reachability, macOS permission or which physical path a packet took.

On macOS, **Check source** stays local. Starting a native LAN test reads the scoped route with `/sbin/route -n get` before opening TCP. If that lookup fails or disagrees with the selected device, Flow stops. It also reads back the bound source and interface before connecting and checks them again after connection. No extra connection is made to test permission. Wait for an active path check to finish before pressing Start.

### Wire sequence

The IP test uses fixed-size binary control records in network byte order.

1. The server creates a temporary TLS identity. The client connects over TLS 1.3. The stream is encrypted and the peer identity is unverified.
2. The client sends `PNTI`, a version byte, both IPv4 addresses, port, direction, duration, rate and byte budget. The server checks the addresses and the requested mode against its own settings. Both sides confirm the terms before sending data. Version 1 identifies a limited test. Version 2 identifies a speed test with ten seconds each way and zero rate and byte budget fields, meaning no requested cap. A mismatch stops before payload. The server closes the connection without sending a reason, so the client asks the user to check the mode at both ends, then the server's limits and remaining time.
3. Each receiver announces readiness. The sender marks the start. Four bytes give the payload length and zero length ends the direction. A speed test reuses a 16,380-byte payload and lets TCP control the rate. Only that exact size is accepted. The sender checks time before each new write. Limited mode permits one frame per 10 ms slot, skips missed slots and enforces byte, frame and burst limits. If the start marker arrives late, the receiver uses the frame count and elapsed time to account for queued data, even when the last frames also arrive late.

4. The receiver reports monotonic elapsed microseconds and observed payload bytes in one-second windows. Each completed frame belongs to its arrival window. The final window includes any tail until the end marker. Each window has a 64-bit byte counter in a speed test and a 32-bit counter in a limited test. The sender rejects inconsistent totals or implausible timing. A finish and acknowledgement close the session. The in-process listener and stream are scoped to the owner. No native helper, daemon, retry or automatic downgrade is involved.

The client computes receiver Mbps as eight times observed application bytes divided by measured seconds and one million. Upload timing uses a bracket around the remote receiver’s start, with half the bracket width recorded as uncertainty. Download timing is local. Intervals are emitted after a verified leg. An incomplete leg supplies no fabricated average. The remote endpoint supplies the upload report. Independent calibration is outstanding.

The session has a hard lifetime and shorter connection, handshake, transfer and completion deadlines. The sender stops starting payload frames at the end of the requested duration. Data already sent then has up to three seconds to arrive, subject to the hard lifetime. That covers a short stall and the queue on a slow link. The receiver includes that time in its measurement and warns if it passes one second. If the start marker is held up, the receiver counts that wait as well, so a late start lowers the rate like any other pause. A slow finish can hide a late start. Flow then warns how far the rate could read high. After a late start or a pause, a limited receiver lets up to half a second of data catch up. It stops a peer that sends faster than the agreed rate. Non-blocking I/O checks cancellation at each step and polls at most 100 ms at a time. A separate check closes the connection within a second if a peer keeps TLS too busy to return. Address ownership is sampled at least every 250 ms during normal execution. The guard stops on a missing or moved source and on a large disagreement between wall and monotonic elapsed time. Short link changes between samples can escape detection.

## Compatibility and host safeguards

* Native tests run inside Flow without invoking iPerf3. The optional iPerf3 mode uses standard unauthenticated listeners, supports UDP and parallel streams, and retains its own pacing behaviour.
* On macOS, check **System Settings → Privacy & Security → Local Network** if authorisation is unclear. The first connection may fail while the prompt is open. A timeout can also follow a route or listener failure. Native preview uses local information without a UDP probe. The stock preview checks the route table and rejects ambiguous sources. Stock clients require device binding support for an explicit physical source and for Automatic route on non-loopback IPv4. Neither preview opens a test connection to the server. Resolving a hostname may still use the network.
* No test changes service order, routes, DNS, proxy, VPN or firewall settings. A listener bound to a fixed address stops if the address disappears. A deliberately wildcard stock listener has no single selected interface.
* Native evidence preserves the [v1 result schema](integration/run-v1.schema.json). Comparisons suppress deltas across native and stock engines. Simulated and redacted records cannot supply live settings. A shared evidence format does not establish native network compatibility with another application.

## Verification boundaries

From a source checkout with the test dependencies installed, `python scripts/check_offline.py` runs selected tests with a temporary archive. Its Python audit hook rejects socket construction, network address lookups and child process creation. An attempted operation fails verification even if a caller catches the exception. The hook covers reviewed Python paths. It cannot certify the operating system, native extensions or an installed application.

Loopback tests exercise real sockets on one host. They bypass physical adapter binding and cannot establish LAN permissions or wireless performance. A live test between two computers starts transferring after the handshake. For a low-traffic check select Limited test at both ends. Stop if other connections are affected.

Physical verification of macOS permission prompts, concurrent Wi-Fi and Ethernet on one subnet, link changes, sleep and interrupted sessions remains separate. A successful simulation cannot explain a loss of web access or establish that the problem has been resolved.
