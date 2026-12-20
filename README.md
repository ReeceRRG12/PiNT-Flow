# PiNT Flow

PiNT Flow 0.2 runs on Windows 10 x64 (version 1809 or later), Windows 11 x64 and Apple Silicon macOS. A separate Linux package runs without a display. One desktop app contains Client, Server, Controller and History. It operates independently of Beacon and PiNT Hardware. No account, discovery, internet service or custom throughput protocol is required.

[Download the Windows x64 installer](https://github.com/ReeceRRG12/PiNT-Flow/releases/download/v0.2/PiNT-Flow-0.2-Windows-x64.exe) · [All packages and checksums](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.2)

If the previous installer rejected Windows 10, download the new installer above. Press **Windows + R**, enter `winver` and check for build 17763 or later. Close any running copy of Flow before installing. The installer is per user and unsigned.

Physical Windows 10 testing is pending. Live iPerf3 on Windows remains experimental. See [readiness and gaps](docs/readiness.md). Test only on authorised networks. The application does not download or bundle iPerf3.

## First desktop test

Use a trusted, separately installed iPerf3. Select its executable under Settings if needed. On Apple Silicon, copy the app from the DMG to Applications. The macOS app is ad hoc signed without notarisation. Follow your organisation's software installation policy. Linux users can start with [headless setup](packaging/HEADLESS.md).

Open Server. Keep loopback, port 5201 and Timed. Select **Start server**, wait for Ready, return to Client and select **Start test**. Quick Test runs two short rate-limited TCP legs. Check the upload and download receiver figures, then return to Server and select **Stop server**. This measures the host only. Inspect History for the saved record.

The app is independent of other PiNT software. History, imports, settings and the controller are accessible without a local engine.

## Five-minute stock interoperability check

With the app's listener stopped, start a stock server on the same machine. Run these commands from a source checkout with its virtual environment configured as below. Set IPERF to your trusted installed binary. The example uses Homebrew on Apple Silicon.

```sh
IPERF=/opt/homebrew/bin/iperf3
"$IPERF" --version
"$IPERF" --help
"$IPERF" -s -B 127.0.0.1 -p 5201
```

Run Quick Test from Flow. Stop that stock server with Ctrl+C. For the reverse arrangement start Flow's Server with the same explicit bind, or run the foreground CLI in the first terminal.

```sh
.venv/bin/python -m flow.cli --json server start --engine "$IPERF" --bind 127.0.0.1 --port 5201 --mode timed --seconds 90
```

In a second terminal from this checkout run a bounded stock client, then check and stop the CLI instance.

```sh
/opt/homebrew/bin/iperf3 -c 127.0.0.1 -p 5201 -t 3 -b 10M -J
.venv/bin/python -m flow.cli --json server status
.venv/bin/python -m flow.cli --json server stop
```

For two authorised laptops, bind to the server's assigned LAN IP and enter it in Client. Check path, confirm interface, select a short test and verify the actual endpoints. Any reachable stock client can use an exposed listener. Allow for TCP control and traffic plus UDP for UDP measurements. A controller invitation does not protect stock ports.

## Build and operation

Use Python 3.11 or newer, preferably 3.14 on this Mac. For a fresh environment provision trusted packages on the target platform. The following commands use a local wheel directory. Include setuptools 77 or newer and all target dependencies. Use `python -m pip install '.[desktop,test,build]'` instead only if you intend to use the configured index.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links /path/to/wheels '.[desktop,test,build]'
python -m flow
python scripts/build_desktop.py
```

On Windows 10 (1809+) or Windows 11, use PowerShell and Python x64. The release build uses Python 3.13 and limits Qt to [the last branch supporting Windows 10](https://doc.qt.io/qt-6.12/windows.html).

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --no-index --find-links C:\wheels ".[desktop,test,build]"
.venv\Scripts\python.exe -m flow
.venv\Scripts\python.exe scripts\build_desktop.py
```

Both launch shortcuts use the local virtual environment. The native build produces a Mac app in dist or a Windows directory containing PiNT Flow.exe. Use a fresh build directory for a repeat build. For a DMG, run `sh scripts/build_dmg.sh` after the Mac build. For an x64 installer start in a clean Windows checkout with Inno Setup 6 and run `./scripts/build_windows.ps1` instead of the desktop build command. The script builds the application and installer together. For Linux provision the base package and run `sh scripts/build_linux.sh` on x86-64 or ARM64, then `python scripts/package_headless.py` for the portable archive. [Headless setup and optional service](docs/headless.md) explains installation and lifecycle. The sample service is disabled. Do not use a root account for normal tests.

ESnet documents [installation and platform support](https://software.es.net/iperf/obtaining.html), [usage](https://software.es.net/iperf/invoking.html) and [source checksums](https://software.es.net/iperf/news.html). An authorised operator can install iPerf3 via Homebrew on macOS or the distribution's iperf3 package on Linux. For Windows select a vetted compatible .exe and check its exact version. See [ESnet's Windows guidance](https://software.es.net/iperf/faq.html). Flow never installs an engine. For connection errors verify server state, address family, selected local IP, port, permissions and existing firewall policy. A busy one-off server needs a fresh listener. Never stop another application's process.

## Evidence and engineering

* [Test definitions and units](docs/measurement.md), [latency](docs/latency.md), [profiles and exports](docs/profiles.md)
* [Two-client setup](docs/managed.md), [four-client worksheet](docs/wlan-001.md), [external integration v1](docs/integration/README.md)
* [Readiness matrix](docs/readiness.md), [licences](THIRD_PARTY.md)

```sh
. .venv/bin/activate
export FLOW_TEST_ENGINE=/opt/homebrew/bin/iperf3
QT_QPA_PLATFORM=offscreen python -m pytest -q
ruff check flow tests scripts run.py
ruff format --check flow tests scripts run.py
python -m flow.pilot --clients 2 --engine "$FLOW_TEST_ENGINE"
python -m flow.pilot --clients 4 --engine "$FLOW_TEST_ENGINE"
```

The pilots run real bounded loopback traffic with temporary archives. The separate statistical examples are simulated. On removal stop sessions, close the app and archive any evidence you need first. Remove only this application's bundle or environment and, if desired, its private data folder `~/.network-measurements` or your explicitly chosen FLOW_HOME. The independently installed engine is separate. No service, firewall rule or network configuration was installed by this project.
