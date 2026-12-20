# How to read a test

Read the **engine**, **source**, **outcome** and **direction** together. A receiver rate in Mbps equals eight times the application bytes received divided by the measured seconds and one million. The sender and receiver observe different points in the transfer. Never add their figures for the same direction.

## PiNT Flow TCP/1

A native test uses one TCP connection and TLS 1.3. The default is a two-second upload followed by a two-second download at 1 Mbps per direction. The sender can send at most 250,000 payload bytes each way at those settings. A near-1 Mbps result indicates delivery near that requested load. It cannot establish the link’s top speed.

* Choose upload, download or both in sequence. Each direction can last 1 to 10 seconds at 0.1 to 100 Mbps. A request above the server’s limits is rejected.
* Payload excludes TCP, TLS and other overhead. The sender skips missed pacing slots. An underfilled window can reflect scheduling or network conditions. A delay followed by a large burst can stop a test.
* The receiver records application bytes in one-second windows using a monotonic clock. The final window includes the tail of the transfer. Flow displays the intervals after the leg is verified. Upload timing uses the remote receiver’s report with an estimated start uncertainty. Download timing is local.
* A partial result can contain a completed direction. Check the warnings and leave missing directions unavailable. A cancelled or failed run cannot establish a successful transfer.

**Run simulation** uses fixed settings and in-memory endpoints. Check for `source` set to `simulated` even when the example is interrupted. A loopback run uses real sockets on the same host. Neither measures the physical network. See the [native protocol and limits](native.md).

## iPerf3 compatibility

Select **iPerf3** to use the [stock profiles](profiles.md). The original Quick Test requests 20 Mbps for three measured seconds of TCP upload and three seconds of download. Check the actual settings because saved profiles can override these defaults. Use a timed listener for both connections. The desktop stock listener defaults to five minutes. Choose a single direction for a one-off listener.

The requested rate applies to one client in each direction. Flow divides integer bits per second by the number of parallel streams and rounds down per stream. Four streams at 20 Mbps request 5 Mbps each. Simultaneous testing requests double the configured rate across both directions. UDP requires a positive finite rate. Uncapped TCP can saturate the path and requires confirmation.

Stock rates are pacing requests. At short durations the TCP write size can noticeably affect the measured average. DSCP treatment, reverse marking and fragmentation require separate evidence. TCP retransmissions and wireless retries are distinct.

The local monotonic clock sets elapsed time and phase boundaries. UTC anchors allow later correlation. A leg has a connection deadline, optional omitted warm-up and a measured window. A repetition includes any idle and recovery probes. Cooldown separates repetitions. The estimate excludes connection and scheduling overhead.

Use one direction’s SUM once. The engine’s receiver summary takes priority. Sender-only reports are labelled. Upload intervals normally describe the client sender. A final average cannot reconstruct missing intervals. Streaming JSON provides observations during a test. Final-only engines report when the process exits. Capture sizes are bounded. See [probe methods and statistics](latency.md).

## Comparing results

Keep native, iPerf3 and simulated measurements separate. Check that the endpoints, settings and path match before interpreting a difference. A source preview does not establish end-to-end reachability. Sampled interface checks can miss a brief change or roam. Missing Wi-Fi information stays unknown. An interval with no measurement stays blank.
