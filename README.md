# PiNT Flow 0.7.7

PiNT Flow measures how much data reaches a receiver between two computers. Choose **LAN speed test** for automatic upload and download measurements with PiNT Flow TCP/1. Choose **iPerf3** for a stock server, a Flow 0.3 peer, UDP or managed groups. Each end needs the same protocol. Flow never switches automatically.

[Desktop and Linux packages](https://github.com/ReeceRRG12/PiNT-Flow/releases) · [Headless setup](docs/headless.md) · [Test evidence and limits](docs/readiness.md)

## Start on site

| Choose | What opens |
| --- | --- |
| **Test a link** | Client setup. Enter the other computer's address and choose the local adapter. |
| **Host a test** | Server setup. Choose the address to share, listening time and limits. |
| **Check an AV path** | AV video path. Review the two locations, UDP load and approval, or try an offline simulation. |
| **Compare results** | History. Choose **Runs** or **AV results** and set a baseline. |

Use **Tab** and **Space** to choose a task. **Alt+Home** returns to Start. The sidebar keeps Controller, Interfaces, Settings and the individual tools available. **Advanced** opens the current client options. Choose **Limited test** or **iPerf3 settings** explicitly to change mode. Opening a page preserves the chosen engine and starts no test. Stop controls stay visible above the page while a test runs.

Read the review beside Start before proceeding. Check the adapter and address, other endpoint, traffic direction, engine, load and duration. The host learns the other address when a client connects. Its listening lifetime is separate from any per-test limit. A server rate threshold stops excessive traffic without pacing the sender. **Automatic route** is selected at start. An explicit **Check path** gives a preview only.

When a test reports a newer route, the review follows that route. Check it before repeating a high-load test. **Stop AV** works while the engine is being checked. In Controller, **Disconnect** leaves a pending join visible until cancellation finishes. An invitation already sent may have been used.

If Flow cannot confirm a server has stopped, keep the window open and choose **Retry stop** on Server or **Retry server stop** above the current page. Closing Flow waits for confirmation. Treat the port as potentially active until shutdown succeeds.

iPerf3 can also outlive a Client, AV or managed test. Flow keeps what it measured and says that iPerf3 may still be running. Choose **Retry iPerf3 stop** above the current page. No other test or server starts until iPerf3 has gone. If you close Flow first, it keeps trying and closes once iPerf3 has stopped.

| | PiNT Flow TCP/1 | iPerf3 compatibility |
| --- | --- | --- |
| Default port | TCP 5202 | TCP 5201, also UDP 5201 for UDP tests |
| Access | One IP test with the first client to connect | Any client that can reach the listener |
| First desktop test | Upload then download at the available TCP speed for 10 seconds each | Quick Test requests 20 Mbps for 3 seconds each way |
| Desktop listener | One connection within 120 seconds | Timed for 300 seconds by default |
| Engine | Built in | Included in desktop packages, separate on Linux |

The desktop packages target Windows 10 x64 from version 1809, Windows 11 x64 and Apple Silicon Macs with macOS 15.4 or later. The Linux package works without a display. Native tests require no iPerf3 installation, account, Beacon or PiNT Hardware.

Close any running copy before upgrading. Check the package against its release checksum. On Windows, run the x64 installer. On Apple Silicon, copy PiNT Flow from the disk image into Applications. On Linux, follow the installation guide in the headless archive.

## Desktop updates

If you use Flow 0.5 or earlier, install [Flow 0.6 or later](https://github.com/ReeceRRG12/PiNT-Flow/releases) manually to get these controls.

In **Settings → About**, choose **Check for updates** to compare the installed version with the latest stable GitHub release. **Check for updates on launch** is off by default. Turn it on to check once when the desktop starts. If a newer package is available, choose **View update** in the status bar to see the release notes. You can still check manually with launch checks turned off.

Choose **Download update** to save the Windows x64 installer or Apple Silicon disk image to Downloads. You can cancel during transfer. Flow checks the size and SHA-256 against GitHub's release metadata and applies the operating system's download marking before making the file available. Existing files are preserved. The checksum verifies the file against GitHub's copy and does not independently verify the publisher.

Choose **Open Downloads**, finish any tests and quit Flow before installing. Flow never runs the installer. The headless host has no automatic update checks.

## Run a PiNT IP test

Use matching builds of Flow and the client with **LAN speed test**. The older **IP test** build supports limited transfers only. Use a trusted LAN. A full-speed test can briefly slow other traffic.

1. In Flow, choose **Host a test → LAN speed test**. Select the interface by its LAN IPv4 address and choose **Start server**.
2. In Desktop, open **Speed & AV → PiNT Flow → Speed test**. In Beacon, open **Lab → Test a PiNT Flow server**. Enter the server IPv4 address, select the local interface and choose **Start speed test**. Flow's own **Client** tab works too. If you connect an adapter or change its address while Flow is open, choose **Refresh** on that tab to update the source list. If the address moves to another adapter, select the new adapter explicitly before starting.
3. Check the measured upload and download in Mbps. Each direction runs for 10 seconds. **Stop** ends the test early.

**Advertise via mDNS** is on by default. While a native LAN server waits for a client, it publishes its name, selected IPv4 address, TCP port and test settings on that interface. Clients with discovery support can browse [`_pint-flow._tcp.local.`](docs/integration/README.md#mdns-discovery) and select the server. You can still enter its IPv4 address if discovery is unavailable. Clear the checkbox before starting to keep the server out of discovery.

Any reachable client can use the one test slot on TCP 5202. TLS encrypts the traffic without verifying the peer's identity. The server accepts one connection and closes after the test. The default lifetime is 120 seconds including the transfer. You can set **Lifetime** from 21 to 3600 seconds (one hour). Restart the server for each test.

For a light connectivity check, choose **Limited test** on both ends. It defaults to 1 Mbps for two seconds each way. The server and client must agree on the mode. If they differ, the client reports that the server closed the connection and asks you to check both ends.

**On macOS**, check **System Settings → Privacy & Security → Local Network** if a connection fails. A timeout alone cannot identify a permissions problem. When Ethernet and Wi-Fi share a subnet, verify the intended source on the client. Stop if unrelated connections are affected. See [Mac path checks and remaining field work](docs/readiness.md#macos-and-physical-network-checks).

## Try the offline example

To keep Flow offline on macOS, Windows or Linux, set the environment variable `PINT_FLOW_OFFLINE=1` before starting it. This blocks live tests, listeners, pairing and iPerf3 execution, including loopback. It also blocks update checks and downloads, even if launch checks were enabled. History and simulation remain available.

In **Client**, choose **Run simulation**. The example runs both ends in memory at 1 Mbps for two seconds each way. It ignores the selected destination, sends no network traffic and adds no History entry. A loopback test uses real local sockets and bypasses the physical network. Neither measures LAN speed.

## AV video path

### Simulation

Open **AV video path**, leave **Simulation** selected and load **Loss from 700 Mbps** to see a stepped search. Or choose **Quick profile check** and select a DM-NVX-363 setting or custom bitrate. Set the UDP ceiling and choose which end runs the client. **Reverse only** checks decoder to encoder separately.

Review the projected load, direction and duration. Confirm an isolated network or maintenance window, then choose **Start simulation**. **Stop** interrupts the replay. Copy the report, save its JSON or choose **Keep in History** to retain a labelled simulation locally. The simulator runs in memory without a listener or iPerf3 process. It cannot measure a real network.

With the base dependencies, run `python -m flow.av edge` for the same example without a GUI. In the [simulated commissioning report](flow/av/v1/examples/commissioning.txt), 700 Mbps loses packets, 600 Mbps stays clean for 30 seconds, and the working budget is 485 Mbps after allowances. See the [v1 kit](flow/av/v1/README.md) for the model sources, pass criteria, peer requirements and portable data.

### Supervised test on two computers

**Live beta.** Checks use offline fixtures and a 10 Mbps virtual link on a GitHub-hosted Linux runner. Physical AV paths still need field verification. Use two computers running compatible AV supervisors on an isolated network or in an authorised maintenance window. A regular iPerf3 server cannot supervise this test. Finish other tests and stop the Server listener in this Flow window before starting a live AV run. Flow keeps Client, Server and local managed measurements on hold until the AV run finishes. Restrict both ports to the approved pair. The invitation protects the control session. The separate iPerf3 listener accepts ordinary iPerf3 connections.

1. Choose **Live peer** on one computer and **Live client** on the other. On each, select **Local adapter and IPv4** and enter **Expected remote IPv4**. Use **Refresh** if an address changes. Select the new adapter explicitly if an address moves. The default ports are TCP 5212 for control and TCP plus UDP 5201 for iPerf3. Use one unambiguous route at each end.
2. Set **This computer** to its actual location on each machine. Choose the same profile, test, ceiling and direction on both. Forward always sends from the encoder location to the decoder location. The client can sit at either end. **Reverse only** starts a separate diagnostic and cannot recommend a forward setting.
3. Check the address arrow, load and duration on **both** computers. Confirm the isolation or maintenance window on the peer and choose **Start live peer**. Pass the private invitation to the client operator within two minutes. On the client paste it, review the plan, confirm the window and choose **Start live test**. Each approval covers just this sequence, including its displayed rechecks. A mismatch ends the session before load.
4. Either operator can press **Stop**. The receiving computer checks every second. Two consecutive seconds of at least 1% loss or no delivery stop the run. Missing feedback, a broken control channel or a changed address also end the test. There is no automatic reconnect.
5. Compare the highest clean 30-second request with the recommended working bitrate. A clean ceiling leaves the path limit unknown. **Keep in History** saves a local copy under **AV results**. Copy the report or save JSON privately, as both include endpoint addresses. Each finished result needs an explicit save.

A unicast measurement cannot certify multicast forwarding, switch queues, codec performance, picture quality or resolution. Check the actual AV system separately. See [supervision and scoring](flow/av/v1/README.md#peers) for limits, engine requirements and the Desktop and Beacon contract.

## Use iPerf3

Select **iPerf3** separately on Client and Server. Check the approved executable under **Settings** if needed. Desktop packages include iPerf3 3.22.2 with a fix for UDP datagrams arriving while the helper records an interval. A saved custom path takes precedence until you choose **Use bundled iPerf3**. Checking a custom executable runs its version and help commands. Use only a trusted installation.

Linux and source installations use an external helper. An unpatched helper can miss bytes in the interval samples even when the receiver reports no loss. Flow keeps inconsistent AV results inconclusive and reports the interval and final counts. To build the same corrected helper on Linux, use a clean source checkout with Python, a C11 compiler, Make and the usual build tools. From the repository root run the following, then select `build/iperf-3.22.2/src/iperf3` under **Settings** on each endpoint.

```sh
mkdir -p build
python3 -c 'from scripts.build_iperf import prepare_source; prepare_source("build")'
(cd build/iperf-3.22.2 && ./configure --disable-shared --without-openssl && make -C src iperf3)
```

Choose **Timed** on the server for both Quick Test directions. **One test** accepts a single leg. Review the destination, source and load before starting, especially with saved profiles. Uncapped TCP can occupy the available link. Controller invitations apply only to managed control traffic. Restrict access to stock measurement ports separately.

For a stock client on Windows, use **Automatic route**. On macOS and Linux, an explicit physical source requires an iPerf3 build with device binding support. Choose native mode on both ends if you need to select an adapter on Windows.

On macOS, **Automatic route** also requires `-B` and `--bind-dev` for non-loopback IPv4 tests. Flow asks iPerf3 to use the address and device selected at start. It stops if it cannot request both. Select a source to preview the binding before starting. A route check cannot establish Local Network permission or prove which physical link a packet will take.

An iPerf3 server on Windows can take only one UDP stream at a time. Use one parallel stream and test one direction at a time, or run the server on macOS or Linux. TCP tests are not affected.

## History and source builds

In **Compare results → AV results**, open one or two AV v1 JSON files. The first of a pair becomes the baseline. Choose **Set baseline** on the other file to swap sides. Flow explains differences before showing changes. **Keep** retains the selected file. See the [offline walkthrough and comparison rules](docs/profiles.md#compare-results-offline).

Existing records stay in the local archive under `~/.network-measurements` or the directory selected by `FLOW_HOME`. Back up the archive before removing an installation. Choose the original engine in Client before reusing settings. Start a fresh server for each native test. Files cannot start a test.

With Python 3.11 or later and the [base dependencies installed](docs/headless.md#offline-installation-from-source), these commands run without opening the desktop or contacting a peer. On Windows, use Python 3.13 or later. Earlier versions have a coarse clock that can make native tests fail or read low.

```sh
python -m flow.cli --json version
python -m flow.cli --json doctor
python -m flow.cli --json simulate
```

For the desktop from source, install the `desktop` extra in the same environment and run `python -m flow`. For guarded offline verification, install the `test` extra and run `python scripts/check_offline.py`.

* [Native protocol, limits and simulation](docs/native.md)
* [Reading measurements](docs/measurement.md)
* [iPerf3 profiles, History and exports](docs/profiles.md)
* [Portable results and managed control](docs/integration/README.md)
* [Third-party notices](THIRD_PARTY.md)

## Help improve PiNT Flow

PiNT is an actively developed, open-source toolkit for network engineers. Your field reports help us improve Flow’s reliability on real networks.

Use the [PiNT Flow issue tracker](https://github.com/ReeceRRG12/PiNT-Flow/issues) to report bugs, share sanitised field-test results or suggest improvements.

* **Found a bug?** Include the Flow version, operating system, device model, steps to reproduce, expected behaviour and actual result.
* **Tested a new device?** Describe the test, what worked and what failed. Label simulated results clearly.

Issues are public. Omit client and network identifiers, credentials, other secrets, raw captures and sensitive logs.

### Security vulnerabilities

[Report a suspected vulnerability privately on GitHub](https://github.com/ReeceRRG12/PiNT-Flow/security/advisories/new). Keep the details out of public issues.

[Buy me a PiNT](https://ko-fi.com/pinetworktools)
