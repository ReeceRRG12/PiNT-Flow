# PiNT Flow 0.4

PiNT Flow measures how much data reaches a receiver between two computers. Choose **IP test** for the built-in PiNT Flow TCP/1 engine. Choose **iPerf3** for a stock server, a Flow 0.3 peer, UDP or managed groups. Each end needs the same protocol. Flow never switches automatically.

[Desktop and Linux packages](https://github.com/ReeceRRG12/PiNT-Flow/releases) · [Headless setup](docs/headless.md) · [Test evidence and limits](docs/readiness.md)

| | PiNT Flow TCP/1 | iPerf3 compatibility |
| --- | --- | --- |
| Default port | TCP 5202 | TCP 5201, also UDP 5201 for UDP tests |
| Access | One IP test with the first client to connect | Any client that can reach the listener |
| First desktop test | Upload then download at 1 Mbps for 2 seconds each | Quick Test requests 20 Mbps for 3 seconds each way |
| Desktop listener | One connection within 120 seconds | Timed for 300 seconds by default |
| Engine | Built in | Included in desktop packages, separate on Linux |

The desktop packages target Windows 10 x64 from version 1809, Windows 11 x64 and Apple Silicon macOS. The Linux package works without a display. Native tests require no iPerf3 installation, account, Beacon or PiNT Hardware.

Close any running copy before upgrading. Check the package against its release checksum. On Windows, run the x64 installer. On Apple Silicon, copy PiNT Flow from the disk image into Applications. On Linux, follow the installation guide in the headless archive.

## Run a PiNT IP test

Use matching builds with **IP test** support. The original 0.4 download predates this change.

1. In Flow, open **Server → IP test**. Select the network interface by its LAN IPv4 address and choose **Start server**.
2. In Desktop, open **Diagnose → PiNT Flow → Set up test**. In Beacon, open **Lab → Test a PiNT Flow server**. Enter the server IPv4 address, check the local source and select **Start test**.
3. Read the upload and download receiver rates. The default sends up to 1 Mbps for two seconds each way. To test a higher rate, raise the server limit and choose a client cap within it, up to 100 Mbps. Reaching a cap leaves maximum link speed unknown.

Use trusted networks only. Any reachable client can take the single connection on TCP 5202. TLS encrypts the traffic without verifying the peer’s identity. The listener closes after one connection or 120 seconds by default. For more time to get ready, set **Lifetime** to up to 3600 seconds (one hour) before starting the server. This includes the test itself. Restart the server for each test.

You can also use Flow’s **Client → IP test**. Enter the server IPv4 address, choose the local source interface, check the source and start the test. A separate TCP port check can consume the one connection.

**On macOS**, check **System Settings → Privacy & Security → Local Network** if a connection fails. A timeout alone cannot identify a permissions problem. When Ethernet and Wi-Fi share a subnet, verify the intended source on the client. Stop if unrelated connections are affected. See [Mac path checks and remaining field work](docs/readiness.md#macos-and-physical-network-checks).

## Try the offline example

To keep Flow offline on macOS, Windows or Linux, set the environment variable `PINT_FLOW_OFFLINE=1` before starting it. This blocks live tests, listeners, pairing and iPerf3 execution, including loopback. History and simulation remain available.

In **Client**, select **IP test** and choose **Run simulation**. The example runs both ends in memory at 1 Mbps for two seconds each way. It ignores the selected destination, sends no network traffic and adds no History entry. A loopback test uses real local sockets and bypasses the physical network. Neither measures LAN speed.

## Use iPerf3

Select **iPerf3** separately on Client and Server. Check the approved executable under **Settings** if needed. Desktop packages include iPerf3 3.22.2. A saved custom path takes precedence until you choose **Use bundled iPerf3**. Checking a custom executable runs its version and help commands. Use only a trusted installation.

Choose **Timed** on the server for both Quick Test directions. **One test** accepts a single leg. Review the destination, source and load before starting, especially with saved profiles. Uncapped TCP can occupy the available link. Controller invitations apply only to managed control traffic. Restrict access to stock measurement ports separately.

For a stock client on Windows, use **Automatic route**. On macOS and Linux, an explicit physical source requires an iPerf3 build with device binding support. Choose native mode on both ends if you need to select an adapter on Windows.

## History and source builds

Existing records stay in the local archive under `~/.network-measurements` or the directory selected by `FLOW_HOME`. Back up the archive before removing an installation. Choose the original engine in Client before reusing settings. Start a fresh server for each native test. Files cannot start a test.

With Python 3.11 or later and the [base dependencies installed](docs/headless.md#offline-installation-from-source), these commands run without opening the desktop or contacting a peer.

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
