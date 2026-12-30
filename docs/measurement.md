# How to read a test

Read the **engine**, **source**, **outcome** and **direction** together. A receiver rate in Mbps equals eight times the application bytes received divided by the measured seconds and one million. The sender and receiver observe different points in the transfer. Never add their figures for the same direction.

## Describing a result

* Record the Flow version on each computer if known. An engine version or a file format such as `network.run/1` cannot identify the Flow build that made the recording.
* Say whether the result came from a simulation, hosted runner or physical link. **Live as recorded** means the record describes a live test. A file cannot verify which computers or path were used. This label also covers older records where History cannot tell how the run was added.
* **Runs** shows when the test started. The saved **AV results** list shows when you kept the result. Both use this computer’s local time with the UTC offset at that instant. Keep the offset when quoting a time, particularly when clocks go back. For example, `01:30:00+01:00` is an hour before `01:30:00+00:00` on the same day. Use **Start (UTC)** in AV details for the measurement time, when available.
* Separate the requested rate from sender and receiver measurements in Mbps. Report elapsed time in seconds, loss in packets and per cent, and jitter in milliseconds. Mark missing values as unavailable. Keep possible causes separate from observations.

Review [exports](profiles.md) before sharing. Redacted ordinary results can still contain exact times. Both live AV JSON and the plain-text report contain endpoint IP addresses. Share a sanitised excerpt and keep the original private.

## PiNT Flow TCP/1

A native test uses one TCP connection and TLS 1.3. **LAN speed test** measures the payload rate the receiver achieves over ten seconds of upload followed by ten seconds of download. It has no target Mbps. It can occupy the available path. The result depends on the current LAN, both machines and this single TCP stream.

**Limited test** starts at 1 Mbps for two seconds each way. A result near the cap only shows that the chosen load was delivered. The sender skips missed pacing slots. The receiver allows for pauses of up to about 0.4 seconds. A longer pause, or a peer sending too fast, can stop a limited test.

* Both tests exclude TCP and TLS overhead.

* The receiver records application bytes in one-second windows using a monotonic clock. The final window includes the tail of the transfer, which can add up to three seconds on a slow link. Flow displays the intervals after the leg is verified. Upload timing uses the remote receiver’s report with an estimated start uncertainty. Download timing is local.
* A partial result can contain a completed direction. Check the warnings and leave missing directions unavailable. A cancelled or failed run cannot establish a successful transfer.

**Run simulation** uses fixed settings and in-memory endpoints. Check for `source` set to `simulated` even when the example is interrupted. A loopback run uses real sockets on the same host. Neither measures the physical network. See the [native protocol and limits](native.md).

## iPerf3 compatibility

Select **iPerf3** to use the [stock profiles](profiles.md). The original Quick Test requests 20 Mbps for three measured seconds of TCP upload and three seconds of download. Check the actual settings because saved profiles can override these defaults. Use a timed listener for both connections. The desktop stock listener defaults to five minutes. Choose a single direction for a one-off listener.

The requested rate applies to one client in each direction. Flow divides integer bits per second by the number of parallel streams and rounds down per stream. Four streams at 20 Mbps request 5 Mbps each. Simultaneous testing requests double the configured rate across both directions. UDP requires a positive finite rate. Parallel or simultaneous UDP streams need a server on macOS or Linux, because iPerf3 on Windows can serve only one UDP stream at a time. Uncapped TCP can saturate the path and requires confirmation.

Stock rates are pacing requests. At short durations the TCP write size can noticeably affect the measured average. DSCP treatment, reverse marking and fragmentation require separate evidence. TCP retransmissions and wireless retries are distinct. A UDP packet that arrives late or twice can make iPerf3 report a negative loss for an interval. Flow leaves loss out for that interval, and group loss is then unavailable.

The local monotonic clock sets elapsed time and phase boundaries. UTC anchors allow later correlation. A leg has a connection deadline, optional omitted warm-up and a measured window. A repetition includes any idle and recovery probes. Cooldown separates repetitions. The estimate excludes connection and scheduling overhead.

Use one direction’s SUM once. The engine’s receiver summary takes priority. Sender-only reports are labelled. Upload intervals normally describe the client sender. A final average cannot reconstruct missing intervals. Flow counts an identical repeated interval once. If two intervals for the same direction and time window disagree, Flow reports a conflict. Streaming JSON provides observations during a test. Final-only engines report when the process exits. Capture sizes are bounded. See [probe methods and statistics](latency.md).

## Comparing results

Keep native, iPerf3 and simulated measurements separate. Check that the endpoints, settings and path match before interpreting a difference. A source preview does not establish end-to-end reachability. An iPerf3 test stops if its adapter, address or route changes. A Wi-Fi roam only adds a warning, where the system reports the access point. Sampled interface checks can miss a brief change or roam. Missing Wi-Fi information stays unknown. An interval with no measurement stays blank.
