# PiNT Flow 0.4

PiNT Flow measures how much data reaches a receiver between two computers. Choose **PiNT Flow TCP/1** for a private, rate-limited test between two Flow 0.4 endpoints. Choose **iPerf3** for a stock server, a Flow 0.3 peer, UDP or managed groups. Each end needs the same protocol. Flow never switches automatically.

[Desktop and Linux packages](https://github.com/ReeceRRG12/PiNT-Flow/releases) · [Headless setup](docs/headless.md) · [Test evidence and limits](docs/readiness.md)

| | PiNT Flow TCP/1 | iPerf3 compatibility |
| --- | --- | --- |
| Default port | TCP 5202 | TCP 5201, also UDP 5201 for UDP tests |
| Access | One private invitation per session | Any client that can reach the listener |
| First desktop test | Upload then download at 1 Mbps for 2 seconds each | Quick Test requests 20 Mbps for 3 seconds each way |
| Desktop listener | One connection within 120 seconds | Timed for 300 seconds by default |
| Engine | Built in | Included in desktop packages, separate on Linux |

The desktop packages target Windows 10 x64 from version 1809, Windows 11 x64 and Apple Silicon macOS. The Linux package works without a display. Native tests require no iPerf3 installation, account, Beacon or PiNT Hardware.

Close any running copy before upgrading. Check the package against its release checksum. On Windows, run the x64 installer. On Apple Silicon, copy PiNT Flow from the disk image into Applications. On Linux, follow the installation guide in the headless archive.

## Test two computers

Use an authorised network with enough spare capacity for the test. Start with the defaults.

1. **On the server**, open **Server** and leave **PiNT Flow TCP/1** selected. Choose the server’s assigned LAN IPv4 address under **Bind address**. The initial `127.0.0.1` works only on that computer. Keep port `5202` and select **Start server**.
2. When the server shows **Ready**, use **Copy invitation**. Share the invitation privately with the intended client. Keep it out of notes, screenshots and logs.
3. **On the client**, open **Client** and select **PiNT Flow TCP/1**. Enter the server’s IPv4 address as **Destination** and match its port. Select the client’s own IPv4 address under **Source interface**. Choose **Check source** to review the local adapter. This check does not contact the server.
4. Select a direction and stay within the server’s rate and duration limits. Paste the invitation into **Private invitation** after choosing the path. Select **Start test**. The default runs upload and download over the same connection.
5. Check the receiver figures, addresses and warnings. Open **History** to review or export the client record. The server closes after the session. Use **Stop** or **Stop server** to end a test early.

The first accepted connection uses the invitation even if pairing fails. Check the address, port, selected engine and server state before starting a fresh session. A separate TCP port check can consume the listener.

**On macOS**, check **System Settings → Privacy & Security → Local Network** if a connection fails. A timeout alone cannot identify a permissions problem. When Ethernet and Wi-Fi share a subnet, verify the intended source on the client. Stop if unrelated connections are affected. See [Mac path checks and remaining field work](docs/readiness.md#macos-and-physical-network-checks).

## Try the offline example

To keep Flow offline on macOS, Windows or Linux, set the environment variable `PINT_FLOW_OFFLINE=1` before starting it. This blocks live tests, listeners, pairing and iPerf3 execution, including loopback. History and simulation remain available.

In **Client**, select **PiNT Flow TCP/1** and choose **Run simulation**. The example runs both ends in memory at 1 Mbps for two seconds each way. It ignores the selected destination, sends no network traffic and adds no History entry. A loopback test uses real local sockets and bypasses the physical network. Neither measures LAN speed.

## Use iPerf3

Select **iPerf3** separately on Client and Server. Check the approved executable under **Settings** if needed. Desktop packages include iPerf3 3.22.2. A saved custom path takes precedence until you choose **Use bundled iPerf3**. Checking a custom executable runs its version and help commands. Use only a trusted installation.

Choose **Timed** on the server for both Quick Test directions. **One test** accepts a single leg. Review the destination, source and load before starting, especially with saved profiles. Uncapped TCP can occupy the available link. Controller invitations apply only to managed control traffic. Restrict access to stock measurement ports separately.

For a stock client on Windows, use **Automatic route**. On macOS and Linux, an explicit physical source requires an iPerf3 build with device binding support. Choose native mode on both ends if you need to select an adapter on Windows.

## History and source builds

Existing records stay in the local archive under `~/.network-measurements` or the directory selected by `FLOW_HOME`. Back up the archive before removing an installation. Choose the original engine in Client before reusing settings. A new native session needs a fresh invitation. Files cannot start a test.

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
