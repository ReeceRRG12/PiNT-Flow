# PiNT Flow 0.4 | Headless Linux host

The default **PiNT Flow TCP/1** client and server use one rate-limited connection with a private invitation. Native operation needs no iPerf3 installation, GUI, system service or other PiNT application. Choose a separate trusted iPerf3 installation for stock servers and managed groups.

This archive targets Debian and Ubuntu on x86-64 and ARM64, including 64-bit Raspberry Pi OS. The Python wheel is architecture-independent. Its runtime dependencies must match the target machine. Physical hardware and LAN verification remain separate.

## Installation

Check the archive against its release checksum. Extract it, open the extracted directory and run `sha256sum -c SHA256SUMS` to verify its contents. Use Python 3.11 or later and the matching venv package. Run Flow as an unprivileged user.

The base wheel requires psutil 6 to below 8 and cryptography 44 to below 51. These commands install the wheel and obtain compatible dependencies from your configured package index.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: ./pint_flow-*.whl
python -m pip check
```

For offline installation, run `python -m pip download --only-binary=:all: --dest wheels ./pint_flow-*.whl` on a connected staging machine with the same OS, architecture and Python version. Transfer the wheels directory alongside the extracted package. Replace the install command above with `python -m pip install --no-index --find-links ./wheels ./pint_flow-*.whl`.

## Operation

The following commands check the local version, native capabilities and an in-memory example.

```sh
pint-flow-host --json version
pint-flow-host --json doctor
pint-flow-host --json simulate
```

Look for version `0.4`, engine `PiNT Flow TCP/1` and a result with both `source` and `outcome` set to `simulated`. Set `PINT_FLOW_OFFLINE=1` before launch to block live operation, including loopback. In that environment the native doctor reports `live` as `false`.

For a live test, follow the [two-terminal walkthrough](docs/headless.md#native-test-in-two-terminals). Start with TCP 5202, one private invitation, a 120-second server lifetime and 1 Mbps for two seconds each way. The native server requires a private terminal. The client accepts the invitation at a hidden prompt. Keep credentials out of arguments and logs.

See the [native protocol](docs/native.md) for limits and [stock iPerf3 setup](docs/headless.md#optional-stock-iperf3) for compatibility. The sample systemd unit targets an optional stock server. The wheel leaves it inactive.

## Removal

Stop active tests and listeners, deactivate the environment and preserve any evidence before removing a dedicated installation. The default archive location is `~/.network-measurements`. A custom `FLOW_HOME` can select another location.
