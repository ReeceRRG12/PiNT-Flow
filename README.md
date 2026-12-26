# PiNT Flow 0.6.6

PiNT Flow measures how much data reaches a receiver between two computers. Choose **LAN speed test** for automatic upload and download measurements with PiNT Flow TCP/1. Choose **iPerf3** for a stock server, a Flow 0.3 peer, UDP or managed groups. Each end needs the same protocol. Flow never switches automatically.

[Desktop and Linux packages](https://github.com/ReeceRRG12/PiNT-Flow/releases) · [Headless setup](docs/headless.md) · [Test evidence and limits](docs/readiness.md)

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

1. In Flow, open **Server → LAN speed test**. Select the interface by its LAN IPv4 address and choose **Start server**.
2. In Desktop, open **Speed & AV → PiNT Flow → Speed test**. In Beacon, open **Lab → Test a PiNT Flow server**. Enter the server IPv4 address, select the local interface and choose **Start speed test**. Flow's own **Client** tab works too. If you connect an adapter or change its address while Flow is open, choose **Refresh** on that tab to update the source list. If the address moves to another adapter, select the new adapter explicitly before starting.
3. Check the measured upload and download in Mbps. Each direction runs for 10 seconds. **Stop** ends the test early.

**Advertise via mDNS** is on by default. While a native LAN server waits for a client, it publishes its name, selected IPv4 address, TCP port and test settings on that interface. Clients with discovery support can browse [`_pint-flow._tcp.local.`](docs/integration/README.md#mdns-discovery) and select the server. You can still enter its IPv4 address if discovery is unavailable. Clear the checkbox before starting to keep the server out of discovery.

Any reachable client can use the one test slot on TCP 5202. TLS encrypts the traffic without verifying the peer's identity. The server accepts one connection and closes after the test. The default lifetime is 120 seconds including the transfer. You can set **Lifetime** from 21 to 3600 seconds (one hour). Restart the server for each test.

For a light connectivity check, choose **Limited test** on both ends. It defaults to 1 Mbps for two seconds each way. The server and client must agree on the mode. If they differ, the client reports that the server closed the connection and asks you to check both ends.

**On macOS**, check **System Settings → Privacy & Security → Local Network** if a connection fails. A timeout alone cannot identify a permissions problem. When Ethernet and Wi-Fi share a subnet, verify the intended source on the client. Stop if unrelated connections are affected. See [Mac path checks and remaining field work](docs/readiness.md#macos-and-physical-network-checks).

## Try the offline example

To keep Flow offline on macOS, Windows or Linux, set the environment variable `PINT_FLOW_OFFLINE=1` before starting it. This blocks live tests, listeners, pairing and iPerf3 execution, including loopback. It also blocks update checks and downloads, even if launch checks were enabled. History and simulation remain available.

In **Client**, choose **Run simulation**. The example runs both ends in memory at 1 Mbps for two seconds each way. It ignores the selected destination, sends no network traffic and adds no History entry. A loopback test uses real local sockets and bypasses the physical network. Neither measures LAN speed.

## Use iPerf3

Select **iPerf3** separately on Client and Server. Check the approved executable under **Settings** if needed. Desktop packages include iPerf3 3.22.2. A saved custom path takes precedence until you choose **Use bundled iPerf3**. Checking a custom executable runs its version and help commands. Use only a trusted installation.

Choose **Timed** on the server for both Quick Test directions. **One test** accepts a single leg. Review the destination, source and load before starting, especially with saved profiles. Uncapped TCP can occupy the available link. Controller invitations apply only to managed control traffic. Restrict access to stock measurement ports separately.

For a stock client on Windows, use **Automatic route**. On macOS and Linux, an explicit physical source requires an iPerf3 build with device binding support. Choose native mode on both ends if you need to select an adapter on Windows.

An iPerf3 server on Windows can take only one UDP stream at a time. Use one parallel stream and test one direction at a time, or run the server on macOS or Linux. TCP tests are not affected.

## History and source builds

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
