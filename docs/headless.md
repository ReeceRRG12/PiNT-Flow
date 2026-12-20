# Headless host

PiNT Flow 0.4 provides a native TCP client and single-session server. Use the base Python package on a Unix host with Python 3.11 or later. Native mode needs neither Qt nor an external measurement engine. The desktop provides server controls on Windows.

## Offline installation from source

Use a dedicated virtual environment and trusted wheels for the target platform. Include setuptools 77 or later and the build and runtime dependencies listed in `pyproject.toml`. From the checkout, substitute your local wheel directory.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links /path/to/wheels .
python -m pip check
```

With dependencies already available, the checkout supports `python -m flow.cli` in place of `pint-flow-host`.

## Operation

Run as an unprivileged user. Place `--json` before the command to get one JSON object per line. Use these checks before choosing a live test.

```sh
pint-flow-host --json version
pint-flow-host --json doctor
pint-flow-host --json simulate
```

* `version` reports the application version and supported contracts.
* `doctor` reports `PiNT Flow TCP/1`, port `5202` and one client. The normal build reports `live` as `true`. This describes local capability and does not contact a peer.
* `simulate` runs a fixed example in memory. Success gives `source` and `outcome` both set to `simulated`. History stays unchanged.
* `interfaces` lists local addresses and adapters. Keep identifying details private.

Set `PINT_FLOW_OFFLINE=1` before launching Flow to block live sessions, loopback tests, pairing and iPerf3 execution. The same setting applies to desktop and CLI processes on macOS, Windows and Linux. Check that `doctor` reports `live` as `false` in that environment.

Source checkouts can also have a local offline restriction. Check the native doctor’s `notice` field before attempting live operation.

## Native test in two terminals

The following commands use real loopback sockets on one machine. They exercise the two endpoints without measuring a physical link. For a LAN test, use two authorised computers. Replace the first bind and the client host with the server’s assigned IPv4 address. Replace the client bind with the client’s own IPv4 address. Choose the same TCP port on both sides.

In a private, unrecorded terminal start the server in the foreground.

```sh
pint-flow-host --json server start --instance bench --bind 127.0.0.1 --port 5202
```

Wait for **Ready**. The one-use invitation appears only on the controlling terminal. A native server requires access to a private `/dev/tty`. The public JSON and local status socket omit the invitation. Transfer it privately and keep it out of command arguments, environment variables, shell history and logs.

In the second terminal start the client. Paste the invitation at the hidden prompt.

```sh
pint-flow-host --json client --host 127.0.0.1 --bind 127.0.0.1 --port 5202
```

The client accepts a single invitation line from a private input pipe when standard input is non-interactive. Check the resulting `network.run/1` record for `outcome`, observed endpoints, receiver figures and warnings. The CLI writes the record to standard output. Preserve it privately if needed.

| Setting | Default | Options |
| --- | --- | --- |
| Direction | `sequential` | Client `--direction upload`, `download` or `sequential` |
| Seconds per direction | 2 | Client `--duration` and server `--max-duration` from 1 to 10 |
| Mbps per direction | 1 | Client `--rate` and server `--max-rate-mbps` from 0.1 to 100 |
| Listener lifetime | 120 seconds | Server `--seconds` from 1 to 300, including active transfers |

The server accepts one connection and enforces both limits. A failed pairing, expiry or separate TCP connection check can consume the session. Start a fresh listener for another attempt. See [native operation and evidence](native.md).

## Status and stop

Use Ctrl+C in the foreground terminal or these commands in another shell under the same account on the server.

```sh
pint-flow-host --json server status --instance bench
pint-flow-host --json server stop --instance bench
```

Use the original instance name and runtime directory. The standard instance name is `default`. Control uses a private Unix socket under `XDG_RUNTIME_DIR` or a per-user directory in `/tmp`. An inactive result means the local endpoint did not answer. Check process ownership before acting on a remaining helper after abnormal exit.

Exit codes are 0 for success, 1 for an operational error, 2 for syntax errors and 3 for an inactive instance. Inspect the final server event and client outcome separately. A listener can expire without a client measurement.

## Optional stock iPerf3

Use a trusted, separately installed iPerf3 executable. Supply its absolute path explicitly. The following commands check it and open a local timed stock listener.

```sh
pint-flow-host --json doctor --engine /usr/bin/iperf3
pint-flow-host --json server start --instance stock --engine /usr/bin/iperf3 --bind 127.0.0.1 --port 5201 --mode timed --seconds 120
```

Connect with a standard iPerf3 client or select **iPerf3** in the Flow desktop client. The headless `client` command speaks only the native protocol. A stock CLI listener defaults to `once` with a 300-second lifetime. Use `timed` for repeated tests or both Quick Test directions. A `persistent` listener runs until stopped. Any reachable stock client can test without pairing.

For a [managed group](managed.md), choose iPerf3 in Client before opening Advanced or Controller. The wired host uses `join` with an explicit engine. Keep the controller port and test ports separate. Protect stock ports independently.

The optional [systemd example](../packaging/flow.service) runs a persistent stock server on loopback. It requires the specified account, paths and iPerf3 installation. Review those settings and the listener exposure before using it. Installation of the wheel does not install or enable the service. The native invitation requires an interactive server terminal.
