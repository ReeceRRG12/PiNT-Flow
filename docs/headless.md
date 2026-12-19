# Headless host

The CLI and desktop use the same stock iPerf3 listener. The CLI needs Python 3.11 or later on Debian, Ubuntu or 64-bit Raspberry Pi OS, on x86-64 or ARM64. Install the base package without the desktop extra. A trusted local iPerf3 executable is separate. An administrator can provision the distribution packages `python3-venv` and `iperf3` using the host's normal change procedure. No desktop, account with a cloud service or elevated runtime privileges are needed for port 5201.

From this checkout, with a local wheel directory containing the build and runtime dependencies for the target CPU and Python version, run the following commands. On a connected build host, omit `--no-index --find-links /path/to/wheels` if you intend to use the default package index.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links /path/to/wheels .
iperf3 --version
iperf3 --help
pint-flow-host version
pint-flow-host --json doctor --engine /usr/bin/iperf3
pint-flow-host interfaces
pint-flow-host server start --bind 127.0.0.1 --port 5201
```

Use `python -m flow.cli` in place of `pint-flow-host` when working from source with dependencies already present. The default one-off server accepts a single client and exits after at most 300 seconds including test time. From another terminal on the same host, wait for Ready and run the stock client.

```sh
iperf3 -c 127.0.0.1 -p 5201 -t 3 -b 10M -J
```

Loopback measures the host. For two sequential tests, use `--mode timed --seconds 90`. For an authorised LAN test, select the actual local wired IP from `interfaces`, then substitute it on both sides. An explicit `0.0.0.0` or `::` exposes all interfaces in that family. Listed addresses are candidates. Actual reachability depends on routing and local policy. Any reachable stock iPerf3 client can connect regardless of controller pairing. TCP is needed on the chosen port for control and TCP data. UDP tests also need UDP on the same port. Review existing rules without changing them here.

## Operation

```sh
pint-flow-host --json server start --instance lab --bind 127.0.0.1 --mode timed --seconds 90
# In a second terminal with the same account and runtime directory
pint-flow-host --json server status --instance lab
pint-flow-host --json server stop --instance lab
```

The first terminal reports changes of state. The second shows the current peer if observed, engine version, lifetime, configured limits, command example and errors. Use Ctrl+C, SIGTERM or Stop for normal cleanup. `--mode persistent` deliberately removes the local deadline. `--max-duration 30` requests an engine limit including omitted seconds. `--max-rate-mbps 50` requests the engine's averaged abort threshold, which permits bursts. Both default to disabled. Unsupported limits prevent startup. Check [ESnet's server options](https://software.es.net/iperf/invoking.html) and the selected binary's help.

Use global `--json` before the subcommand for one JSON object per event. Exit codes are 0 for normal exit or expiry, 1 for operational errors, 2 for command syntax errors and 3 for an inactive instance. The default instance is `default`. A private Unix socket under `$XDG_RUNTIME_DIR/pint-perf-UID` (fallback `/tmp/pint-perf-UID`) accepts only local Status and Stop. Use a short runtime path and a short instance name. A lock prevents two owners of the same name. No stored PID is signalled. Stale sockets are replaced on the next start. After a forced kill, a surviving external process may still occupy the port. Verify its ownership before stopping it manually. Never kill an unknown listener.

## Optional systemd example

[The unit](../packaging/flow.service) is an inactive example for a dedicated unprivileged `pint-perf` account and group with no interactive login. Inspect the paths, loopback bind and persistent mode before use. Provision a read-only installation at `/opt/pint-flow` with the virtual environment above. If the administrator elects to install the unit as `/etc/systemd/system/flow.service`, reload the units with `systemctl daemon-reload` and start manually with `systemctl start flow`. Inspect with `systemctl status flow` and `journalctl -u flow`. Journal entries can include local and peer addresses. Use `systemctl stop flow` to stop the managed group. Boot activation is optional and outside this walkthrough.

For removal, stop each instance, disable the unit if enabled, remove any installed unit and reload systemd. Remove only the dedicated virtual environment and its now-unused runtime directory. Keep any shared system iPerf3 installation. No network settings need to be undone.
