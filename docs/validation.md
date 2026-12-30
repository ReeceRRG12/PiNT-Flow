# PiNT Flow validation matrix

This snapshot covers [Flow 0.7.1](https://github.com/ReeceRRG12/PiNT-Flow/releases/tag/v0.7.1), commit `447e88c`. Dates are UTC. A pass applies only to the build, environment and scope shown.

**Physical user-confirmed** requires a dated result from someone who used the named build on the stated equipment. No such result is recorded here for 0.7.1. Results from earlier versions stay with those versions.

## Recorded checks

| Version | Date | Platform and device | Protocol and scope | Status | Evidence |
| --- | --- | --- | --- | --- | --- |
| 0.7.1 | 30 Dec 2026 | Windows Server 2022 and 2025, hosted x64 | Same installer on both runners. Startup, bundled iPerf3 TCP and UDP over loopback, cleanup and uninstall passed. | Hosted package test | [Installer jobs][packages] |
| 0.7.1 | 30 Dec 2026 | macOS 26 and 15, hosted Apple Silicon | Disk image built on 26 and opened on 15. Packaged startup and bundled iPerf3 checks passed. | Hosted package test | [Mac jobs][mac] |
| 0.7.1 | 30 Dec 2026 | Ubuntu 24.04, hosted x86-64 and ARM64 | Same headless archive. Installed wheel, PiNT Flow TCP/1 loopback and mDNS announcement and withdrawal on an isolated link passed. | Hosted package test | [Headless jobs][packages] |
| 0.7.1 | 30 Dec 2026 | macOS 26, hosted Apple Silicon | 966 guarded source tests passed, including in-memory TCP/1, AV evidence and History. | Synthetic/offline | [Guarded suite][mac] |
| 0.7.1 | 30 Dec 2026 | Windows Server 2022 and 2025, hosted x64 | Six Start and History layout cases passed with native fonts on each runner. No physical keyboard or display assessment. | Synthetic/offline | [Desktop checks][suite] |

**Separate hosted source check.** On 30 December 2026 the [Ubuntu job][av] ran supervised AV over an isolated virtual link using iPerf3 UDP. Both client placements produced matching records at 10 Mbps with zero recorded loss in each five-second probe and 30-second confirmation. This used real traffic on the runner. It establishes neither a physical path limit nor AV performance on Windows or macOS.

## Gaps and limits

| Version | Platform and device | Protocol and scope | Status | Basis |
| --- | --- | --- | --- | --- |
| 0.7.1 | Windows 10 or 11 x64, Apple Silicon Mac | Physical TCP/1 and iPerf3 paths, adapter selection, local network permissions and cancellation | Expected/untested | [Desktop targets and limits][readiness] |
| 0.7.1 | Linux x86-64 host or Raspberry Pi 4B | Headless TCP/1, service recovery and mDNS across a physical LAN | Expected/untested | [Hardware gaps][readiness] |
| 0.7.1 | Two physical AV endpoints | Supervised UDP, higher rates, reverse diagnostics and stop behaviour under congestion | Expected/untested | [Live beta limits](https://github.com/ReeceRRG12/PiNT-Flow/blob/v0.7.1/docs/readiness.md#071-measurement-modes) |
| 0.7.1 | All platforms | IPv6 peers for PiNT Flow TCP/1 and supervised AV. Both require IPv4. | Unsupported | [Native address checks](../flow/native_io.py) and [AV address checks](../flow/av/live.py) |
| 0.7.1 | Windows iPerf3 server | Parallel or simultaneous UDP streams. The server accepts one UDP stream at a time. | Unsupported | [iPerf3 limits](measurement.md#iperf3-compatibility) |

No test date applies to the gaps above. For a field result, record the actual test date and time zone, Flow version at each end, OS and device models, link type, engine, direction, settings, observed outcome and a sanitised evidence reference. Record failures and inconclusive results as well as successes. See [how to describe a result](measurement.md#describing-a-result).

[packages]: https://github.com/ReeceRRG12/PiNT-Flow/actions/runs/52695859731
[mac]: https://github.com/ReeceRRG12/PiNT-Flow/actions/runs/52695859665
[suite]: https://github.com/ReeceRRG12/PiNT-Flow/actions/runs/52695859675
[av]: https://github.com/ReeceRRG12/PiNT-Flow/actions/runs/52695859675/job/163083362366
[readiness]: readiness.md#outstanding-hardware-evidence-and-residual-risks
