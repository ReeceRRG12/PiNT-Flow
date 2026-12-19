# PiNT Flow | Headless Linux host

This Beta 4 archive targets Debian and Ubuntu on x86-64 and ARM64, including 64-bit Raspberry Pi OS. The Python wheel is architecture-independent. Its runtime dependencies must match the target machine. Native hardware acceptance is pending.

## Installation

Check the archive against the release checksum, then extract it and open the extracted directory. Run `sha256sum -c SHA256SUMS` there to check its contents. Use Python 3.11 or later, its matching venv package and an independently installed, trusted iPerf3 executable. Debian-family package names include `python3-venv` and `iperf3`. No GUI, system service, elevated runtime permissions or other PiNT application is required.

The base wheel requires psutil 6 to below 8 and cryptography 44 to below 51. From the extracted directory, install into a dedicated environment. The following command obtains compatible dependencies from the configured package index.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: ./pint_flow-*.whl
python -m pip check
```

For an offline installation, first run `python -m pip download --only-binary=:all: --dest wheels ./pint_flow-*.whl` on a connected staging machine matching the target OS, architecture and Python version. Transfer that wheels directory alongside the extracted package. Replace the install command above with `python -m pip install --no-index --find-links ./wheels ./pint_flow-*.whl`. Provision iPerf3 separately. No network access is needed for installation once these files are local.

## First test

```sh
iperf3 --version
pint-flow-host --json version
pint-flow-host --json doctor --engine /usr/bin/iperf3
pint-flow-host --json server start --engine /usr/bin/iperf3 --bind 127.0.0.1 --port 5201 --mode timed --seconds 90
```

Wait for Ready. In another terminal in the same directory run the following.

```sh
. .venv/bin/activate
pint-flow-host --json server status
iperf3 -c 127.0.0.1 -p 5201 -t 3 -b 10M -J
pint-flow-host --json server stop
```

Loopback tests the host only. An exposed stock test listener accepts unpaired clients. Review authorisation, route and existing access policy before selecting another address. See [managed sessions](docs/managed.md) and [integration v1](docs/integration/README.md). Source checkout testing commands in the integration guide require the development repository.

## Optional service and removal

[Service instructions](docs/headless.md) cover the inactive systemd example. Only enable it deliberately after provisioning the account and installation path. For removal, stop every foreground and managed instance, then stop and disable any service you explicitly installed. Remove that unit and reload systemd. Deactivate the environment and remove the dedicated directory after saving any evidence you need. The private archive in `~/.network-measurements` or FLOW_HOME can be removed separately after review. Keep shared dependencies and other applications intact.
