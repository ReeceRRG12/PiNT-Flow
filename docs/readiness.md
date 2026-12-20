# Local readiness review | 19 December 2026

## PiNT Flow 0.3

The Windows and Apple Silicon desktop releases include iPerf3 3.22.2. Source and Linux host installations still use an external engine. The package checks run Flow’s server, sequential TCP uploads and downloads and a UDP upload over loopback with the private engine, then check process and listener cleanup. Windows uses the same EXE on hosted Server 2022 and 2025 runners. See [release notes](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.3) for results.

Physical Windows 10 and 11 checks remain open. Record the Windows build and architecture. Install on a clean PC without iPerf3, open Flow and confirm it shows 0.3 and **Bundled**. Run the [first desktop test](../README.md#first-desktop-test), check both results in History and confirm Stop releases the listener. Repeat against an authorised second machine in each direction.

## PiNT Flow 0.2

The x64 installer now accepts Windows 10 from version 1809 (build 17763) and Windows 11. The previous installer required build 22000. Windows builds use [Qt 6.12 or earlier](https://doc.qt.io/qt-6.12/windows.html). The installer check runs on Windows Server 2022, below the old build limit. See the [release notes](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.2) for package checks.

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

## Hardware checks and residual risks

* On a physical Pi 4B with 64-bit Raspberry Pi OS, install the base wheel and trusted host dependencies. Check version, doctor, JSON status, timeout, Ctrl+C and stock traffic in both directions. Repeat on native Linux x86-64. Verify a restricted service account and process-group cleanup before using systemd.
* Check a wired pair first. Record direction, line rate, MTU, CPU load, temperature, wired ceiling and power stability. Verify lower rate and saturation separately. Do not infer wireless capacity from loopback.
* Add mixed Mac and Windows clients after validating a named Windows build, Stop and process-tree cleanup. Check physical display scales, keyboard and screen reader, real Wi-Fi permissions, VPN path mismatch, route change and roaming. Repeat with a real switch and four stations. Run a longer disk and CPU soak. These are outstanding checks.
* Ordinary startup, browsing and importing cannot start a listener. A stock port is accessible independently of pairing. Keep hosts on approved networks. Controller credentials are short-lived and excluded from records. Manually entered notes and screenshots may still be sensitive. Raw retention is limited independently of the archive. Abruptly killing an owner outside service supervision can leave an orphan. Check the exact owner and port before recovery as described in the headless guide.
* Clock estimates include observed exchange delay. Live alignment also accounts for uncertainty in the receiver window origin. These estimates cannot bound all drift or OS scheduling. Intervals use client process timing and receiver counters when available. Reject unmatched intervals. Managed groups are bounded and operator-triggered. Full unattended orchestration, native Beacon controls and protocol emulation remain outside scope.
