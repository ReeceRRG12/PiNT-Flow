# Profiles and evidence

Select a profile on Client, open Advanced, adjust the destination and controls, then choose Duplicate to save a named variant or Save changes to update your local preset. Choose the same profile again to undo your edits. A test with edited settings is saved as Custom, because it no longer matches the profile. Adding or removing a latency probe also makes the test Custom. Changing just the probe target keeps the profile name. The exact settings have a deterministic revision ID. Start is always separate. Enter the same experiment code across repeats for a common experiment ID. Labels and notes are operator claims. For Latency Under Load, verify the separately displayed authorised target after changing the destination.

| Preset | Starting assumption |
| --- | --- |
| Quick Test | Two consecutive 3 s TCP legs at 20 Mbps each |
| Maximum Throughput | 10 s of uncapped TCP, requires confirmation |
| Latency Under Load | 100 s idle, 120 s at 20 Mbps, 100 s recovery, independent ICMP |
| Network Stability | Five 15 s runs at 10 Mbps with 5 s cooldowns |
| Wi-Fi Contention | 2 Mbps UDP, 256 B payload, 3 s omitted then 30 s measured |
| Voice | 80 kbps, 200 B UDP payload, approximately 50 datagrams/s, requested DSCP 46 |
| Audio | 1.536 Mbps, 960 B UDP payload, approximately 200 datagrams/s, requested DSCP 34 |
| Video | 10 Mbps, 1,200 B UDP payload, approximately 1,042 datagrams/s, requested DSCP 34 |
| WAN Performance | Two 30 s legs at 5 Mbps, 3 s omitted each, 15 s connection timeout when available |

Media patterns run for 15 s and exclude protocol overhead. They approximate fixed offered loads. They cannot establish codec behaviour, multicast delivery, PTP accuracy, QoS guarantees or Dante, AES67 or NVX compliance.

History stores individual runs and settings in a private SQLite archive. It shows times in this computer's time zone, and exports keep UTC. Choose a baseline and another compatible run to compare receiver or sender medians, ranges, counts and changed conditions. A zero baseline has no percentage delta. iPerf3 windows must be within 50 ms or 1% of the planned duration, whichever is larger. Native windows can run up to three seconds longer because they include draining the link. Reusing settings copies fields to Client. Always check the destination and probe. Opening or importing a record cannot start traffic. Stock imports have unverified origin. Flow marks the two supplied AV probe examples as simulated and keeps them out of comparisons with measurements. Existing History entries keep their original labels.

Export JSON for integration, summaries or intervals for spreadsheets, HTML for print and raw captures for engineering. Multiple original captures use a ZIP. Redaction removes identifying fields, notes and raw data and assigns fresh IDs. It keeps the warning that a client roamed, because that affects comparisons. Timing and performance can still identify an experiment. Review before sharing. Keep secrets out of notes. iPerf3 and managed group tests refuse to start if the notes contain a private invitation, and a record holding one cannot be exported. Settings limits retained raw runs to 0–50 with a 64 MiB ceiling. The archive permits 512 MiB of encoded results and searchable summaries, excluding raw captures and database overhead. If adding group notes or an experiment code would exceed that limit, the existing result stays unchanged. Free space in History, then use **Recover last group** to try again. Export and remove older runs to recover capacity. Permissions and backups remain the operator's responsibility.
