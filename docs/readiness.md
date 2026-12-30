# PiNT Flow readiness

## 0.7.6 measurement modes

The [0.7.1 validation matrix](validation.md) records checks on that release. Its hosted results do not establish coverage for 0.7.6.

PiNT Flow TCP/1 is the default for a direct IP test. The standard iPerf3 engine is an explicit compatibility option. A live-capable build can also run the [offline example](../README.md#try-the-offline-example) without contacting a peer.

| Check | What it establishes | What remains uncertain |
| --- | --- | --- |
| Native doctor | Reports the local engine, default port and whether the process permits live operation | Server state, permissions and reachability |
| In-memory simulation | Exercises TLS, endpoint and limit checks, pacing, receiver totals and portable evidence without real sockets | Operating system socket behaviour and network performance |
| Start and History | Offscreen Qt tests exercise keyboard routes, review panels, visible cancellation, ordinary runs and AV v1 files in both themes. Temporary archives cover failed imports, quotas and preservation of original bytes. | Native window management, screen readers, file pickers and physical inputs need separate checks. Imported claims cannot prove live provenance. |
| Link cancellation | [Offscreen tests](../tests/test_start_screen.py) interrupt in-memory transfers, replay recorded iPerf3 intervals and close the window during a blocked History save. [Shutdown tests](../tests/test_shutdown_offline.py) use a stand-in that will not stop. They check that nothing new starts and that closing waits. [Hosted desktop tests](../tests/test_ui.py) wait for traffic in each direction. The [Windows installer check](../scripts/check_windows_stop.py) stops an upload, then stops a download in a second test. It checks that all helpers exit and History keeps both cancellations and the second test’s completed upload. | Offline tests cannot establish Windows UI Automation behaviour, real helper shutdown or Stop timing on physical links. No real iPerf3 has been made to ignore a kill. |
| [AV video path](../flow/av/v1/README.md) | Offline checks cover both placements, reverse, approval, sequencing, receiver telemetry and termination. The [hosted Linux check](../scripts/check_av_hosted.py) compares completed trials at 10 Mbps on an isolated virtual link. Each operator stops a probe and a confirmation in both placements. An interrupted confirmation must preserve the clean probe without recommending a bitrate. | Live beta. High rates, physical paths, device behaviour, Stop latency under congestion and AV pairing on Windows and macOS still need verification. |
| Guarded offline suite | Exercises selected Python paths under an audit hook that blocks socket, resolver and child process attempts | Native extensions, packaged app behaviour and physical interfaces |
| [mDNS discovery](integration/README.md#mdns-discovery) | In-memory checks decode announcements and withdrawals for the selected IPv4 address, custom port and test limits | LAN multicast, OS permissions, other mDNS responders and discovery in client apps |
| Local source preview | Checks local addresses and the chosen adapter | LAN permission, forwarding and remote listener availability |
| Loopback | A completed run exercises local connections and receiver reporting on one host | A real LAN path, adapter binding, wireless capacity and interaction with other applications |

See [native design and limits](native.md) and [headless commands](headless.md#operation). Set `PINT_FLOW_OFFLINE=1` before starting Flow to block live operation including loopback. The guarded source suite uses `python scripts/check_offline.py`.

## Desktop update checks

The [About page](../README.md#desktop-updates) reads the public PiNT Flow release metadata over HTTPS. The request needs no token, test record or device identifier. A stable tag must be `vX.Y` or `vX.Y.Z`. A missing patch number counts as zero. Each release needs one uploaded `PiNT-Flow-<version>-macOS-arm64.dmg` and one `PiNT-Flow-<version>-Windows-x64.exe` with GitHub's size and SHA-256 digest.

The guarded suite checks version selection and staged files. The desktop tests in `tests/test_update_ui.py` use simulated replies to check preference persistence, the offline hold, redirects, cancellation and retry. Before distributing a build, verify the packaged app can reach GitHub on an authorised host. Check that the saved file carries macOS quarantine or Windows Mark of the Web. The Downloads folder must support hard links and the relevant security marking. Verify that launching with fresh preferences stays passive.

## macOS and physical network checks

A connection problem on a Mac using Wi-Fi and Ethernet on the same subnet coincided with a loss of web access before measurement payload was transferred. The wider cause remains unconfirmed. The macOS route and binding safeguards in 0.6.9 have offline regression coverage. They cannot establish that the incident is resolved.

* Check **System Settings → Privacy & Security → Local Network** for the intended app. Check the selected client address, server address, port, listener lifetime and network policy. A timeout alone cannot identify which check failed.
* When two adapters share a subnet, verify that the selected device and source match the intended path. Keep the original network configuration. Stop testing if unrelated connectivity changes.
* Physical checks remain outstanding for permission approval, delay and denial, real LAN transfers, dual-interface browsing continuity, link loss, sleep and abnormal termination. Independent timing and throughput calibration also remain open.

The tables below cover older versions. Their results apply only to the builds and environments listed.

## Previous release 0.3

The Windows and Apple Silicon desktop releases included iPerf3 3.22.2. Source and Linux host installations used an external engine. Package checks covered TCP upload and download, UDP upload, and child and listener cleanup on loopback. Windows used the same EXE on hosted Server 2022 and 2025 runners. See the [release notes](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.3) for results.

Those checks did not establish physical Windows 10 or 11 performance, or explain connection failures on a real network.

## Previous release 0.2

The x64 installer accepted Windows 10 from version 1809 (build 17763) and Windows 11. The previous installer required build 22000. Windows builds used [Qt 6.12 or earlier](https://doc.qt.io/qt-6.12/windows.html). The installer check ran on Windows Server 2022, below the old build limit. See the [release notes](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.2) for package checks.

## Beta 4 development checks

These results predate native packaging.

| Scenario | Platform | Build | Engine version | Expected outcome | Actual outcome | Evidence | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Regression | macOS arm64 | 0.1.0b4 source, Python 3.14.4 | 3.22.2 | Deterministic and bounded real tests | 182 passed, no skips in 77.39 s | README commands, tests/ | Automated pass |
| Independent schema check | macOS arm64 | b4 | N/A | Validate Draft 2020-12 with second implementation | jsonschema 4.17.3 validated schema, fixtures, redacted outputs, stock import and real managed runs | tests/test_contract.py | Passed |
| Static checks | macOS arm64 | b4 | N/A | Format, lint, compile, consistent dependencies | 50 Python files clean, pip check passed | Ruff, compileall, pip check | Passed |
| Standard client and server | macOS arm64 | b4 | 3.22.2 | Stock compatibility in both directions | Loopback passed including busy port, cancellation and restart | tests/test_engine.py, test_server.py | Real local pass |
| TCP, UDP and probes | macOS arm64 | b4 | 3.22.2 | Distinct directions, receiver rates, sparse samples | Sequential, bidirectional, streamed, final-only, loopback ICMP and separate TCP service passed | tests/test_runner.py, test_metrics.py, test_latency.py | Real local pass |
| Archive and report | macOS arm64 | b4 | 3.22.2 | Save, compare, export, reopen | Real profile repeated twice, migration, rollback, quota, redaction and hostile text passed | tests/test_storage.py, test_exchange.py, test_comparison.py | Passed |
| Desktop inspection | Qt offscreen | b4 | 3.22.2 | Clear empty, error and active views | Dark 1140×810 and light 850×615, live trace, comparison and error captured. HTML inspected at 1100 and 740 px | scripts/inspect_ui.py, scripts/check_live.py, .local/shots | Offscreen only |
| Chart and process | macOS arm64 | b4 | 3.22.2 | Bounded repaint and clean relaunch | 4096 intervals and probes rendered. Source idle sample 0.6% CPU, 84.1 MiB RSS. Rebuilt bundle spot sample 0.0% CPU, 138.8 MiB, no children or TCP sockets | test_chart.py, isolated psutil samples | Local spot check |
| Pairing and recovery | macOS arm64 | b4 | 3.22.2 | Reject wrong identity, expire, revoke, stop, preserve results | TLS and managed host CLI passed. Lost control, re-pair, recover and deduplicate passed | test_control.py, test_transport.py | Real loopback pass |
| Receiver overlap | macOS arm64 | b4 | 3.22.2 | Use aligned counters only | Two uploads 8.385 Mbps. Four uploads 16.757 Mbps. Four-client download unavailable within tolerance | flow.pilot, tests/test_aggregate.py | Real local only |
| Independent arithmetic | Fixture | b4 | Simulated | 80 + 90 Mbps, overlap 5–10 s, 15% penalty | Passed including missing data and skew | test_aggregate.py, integration/examples | Simulated |
| Packaging | Apple Silicon | b4 PyInstaller and wheel | External | Independent startup | Native arm64 app launched offscreen from empty directory. Wheel installed into a separate environment without PySide6. Doctor passed. No iPerf3 in bundle | dist/PiNT Flow.app and dist/pint_flow-0.1.0b4-py3-none-any.whl | Local build pass |
| Headless stability | macOS arm64, no Qt | b4 installed wheel | 3.22.2 | Five TCP legs with independent ICMP, save and reopen, stop | 95.71 s total, five 15 s legs at 2 Mbps target with 5 s cooldowns. Receiver 2.027 Mbps per leg rounded, 75 intervals, 96 probes, no loaded timeouts. Archive reopened exactly, port released and redacted file validated | .local/stability-redacted.json | Real loopback pass |
| Debian, Ubuntu, Pi OS | x86-64 and ARM64 | b4 base | Local package required | Display-free CLI, systemd, interoperability | Unix CLI exercised on macOS only | headless.md, packaging/flow.service | Pending physical |
| Windows 11 | x64 | b4 | Named vetted build required | Native UI, import, process cleanup | Parser fixtures only. No Windows host or build | README Windows recipe | Experimental |
| WLAN-001 | Wired host and 2–4 stations | b4 | Record per device | Repeatable physical comparison | No physical AP or station evidence | wlan-001.md | Pending |

## Outstanding hardware evidence and residual risks

* Physical Pi 4B, native Linux x86-64 and Windows 10 and 11 checks remain separate from hosted package checks. Service isolation, cancellation, process cleanup and recovery after an abrupt shutdown need platform evidence.
* Wired and Wi-Fi performance depend on the endpoints and path. Line rate, MTU, CPU load, temperature, power stability and switching equipment affect interpretation. Loopback cannot establish wireless capacity.
* Mixed desktop testing, display scaling, keyboard and screen reader access, network permissions, VPNs, route changes, roaming, four-station trials and extended resource use remain independent checks.
* The earlier stock listener accepted clients independently of controller pairing. Abrupt termination of its owner could leave a helper running. Notes, raw captures and screenshots may contain private information.
* Clock estimates include observed exchange delay and uncertainty in the receiver window origin. They cannot bound all drift or operating system scheduling. Unmatched intervals do not support an aligned group result.
