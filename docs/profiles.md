# Profiles and evidence

## Test setup

Choose **Test a link → Advanced** to find rate limits or iPerf3 controls. **Host a test** opens the matching server setup. The link review uses this computer's perspective. Upload sends from the client to the host. Download sends from the host to the client. The client chooses the direction in Limited test. Check the listening time and per-direction limits separately. If an adapter disappears, refresh the list and select the intended address again.

Use **Stop** on Client or **Stop link test** from any page while the test is running. Both controls switch off when you request a stop or measurement finishes. During **Saving result…**, the outcome is already decided. Wait for the result before starting another test. If saving fails, the result stays on screen with a warning. The offline example never adds a History entry.

If you stop an upload-then-download test during the download, look for **Cancelled** in History. The completed upload can still have a receiver result. Any iPerf3 intervals from the interrupted download describe only that part of the transfer. Closing the window while Flow saves a finished test lets the save finish without changing its outcome. A History export, import or removal also finishes before Flow closes.

## iPerf3 profiles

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

## Compare results offline

These examples need only the supplied JSON files. **Compare results** opens History. Use the left and right arrows on the tabs, then Tab to move to the controls. The two lists keep separate baselines.

1. In **Runs**, import [simulated client A](integration/examples/simulated-client-a.json) and [simulated client B](integration/examples/simulated-client-b.json) separately. Select AP-A, choose **Set baseline**, then select AP-B. The simulated receiver rates are 80 and 90 Mbps. Review the changed conditions, including the port. **Replay** draws the saved timeline locally.
2. In **AV results**, choose **Open AV JSON…**. Select the [edge result](../flow/av/v1/examples/edge-result.json) and a copy, or open them one at a time. Expect identical simulated evidence and zero changes. The 700 Mbps probe loses packets. The 600 Mbps request passes confirmation, giving a 485 Mbps working bitrate with 30% target headroom. Choose **Set baseline** on the selected file to reverse the comparison. **Clear baseline** returns to one result.
3. To keep another example, choose **Check an AV path → Simulation → Clean to the ceiling**. Review the simulation, confirm and start it. When it finishes, choose **Keep in History**. Compare this result with the edge example. The 735 Mbps ceiling passed. The actual path limit remains unknown. The settings differ, so Flow withholds changes.

### Reading AV evidence

Each temporary file has a number so two exports with the same name can be told apart. A saved result has its own archive number. Choose **Set baseline** to swap the two sides even when the other result is on a different page.

History checks whether the recorded rates, receiver diagnostics and interval totals could support the reported outcome. It refuses contradictory files before saving them. The order of eligible profiles can differ between writers. Export preserves the supplied order.

The assessment comes first. Compare the recorded source, simulation scenario or live addresses and ports, client location, direction, profile, target, mode, ceiling and trial timings. **Start (UTC)** shows the recorded live test start. The list shows when you kept the file, in local time with its UTC offset. A different start date alone can still describe a comparable run. File claims cannot establish the actual physical route or authenticate the operator.

Changes use selected minus baseline. Headroom changes are percentage points. Flow withholds deltas for incompatible conditions, missing confirmation, incomplete clean interval evidence or unexpected pacing. Inspect both columns even when there is no delta. **Unavailable** means the value was absent or inapplicable. Zero delivery can coexist with unknown loss. Check the reason and individual trials for missing receiver feedback, a stop or a failed confirmation.

The five-second probe is provisional. Look for the highest clean 30-second request, the payload sustained across probe and confirmation, then the lower working budget. A negative headroom value is a deficit. Receiver loss, jitter and the worst interval at the top refer to the final trial. The text report gives each trial’s requested, sender and receiver rates in Mbps. For example, `10 Mbps / 9.75 Mbps / unavailable` means the sender reported 9.75 Mbps and the receiver rate is unknown. Reverse tests diagnose decoder-to-encoder traffic and supply no forward recommendation.

If you press **Stop** during the first 30-second confirmation, the clean probe remains visible. There is no confirmed rate, working bitrate or headroom. The other end may show **Inconclusive** if its helper exits before the Stop message arrives.

### Retention and privacy

You can still navigate and stop other active tests while History reads or saves AV results. Wait for confirmation that a result has been kept. If an archive summary is damaged, History uses the original evidence where possible. If the evidence itself is unreadable, check the saved number before using **Remove…**. Other records remain available.

Open AV files are temporary. **Keep** stores the selected original bytes. **Close file** drops that temporary view. **Remove…** asks before deleting a local copy. **Export JSON…** writes the original AV evidence, including both live IP addresses. Share it privately. There is no AV settings reuse, approval or invitation restore. Ordinary run exports retain their own options.

Use complete UTF-8 `pint.av.result/1` files up to 256 KiB each. Flow validates both files before replacing the view. A required field must be present even when its value is `null`. Damaged files, unknown versions, contradictory summaries and private invitations are refused. AV copies share the 512 MiB archive allowance with ordinary records. Raw run retention does not prune them.

## Ordinary runs and exports

History stores individual runs and settings in a private SQLite archive. **Started (local)** includes the UTC offset at the start of the run. Missing starts show **Unknown time**. JSON and CSV exports keep the recorded source and UTC timestamps.

**Live as recorded** in History and printed HTML describes the source stated by the run. An imported file cannot verify its origin or endpoints. Stock imports have unverified origin. Flow marks the two supplied AV probe examples as simulated and keeps them out of comparisons with measurements. Existing History entries keep their original labels.

Choose a baseline and another compatible run to compare receiver or sender medians, ranges, counts and changed conditions. A zero baseline has no percentage delta. iPerf3 windows must be within 50 ms or 1% of the planned duration, whichever is larger. Native windows can run up to three seconds longer because they include draining the link. Reusing settings copies fields to Client. Always check the destination and probe. Opening or importing a record cannot start traffic.

Export JSON for integration, summaries or intervals for spreadsheets, HTML for print and raw captures for engineering. Multiple original captures use a ZIP. Redaction removes identifying fields, notes and raw data and assigns fresh IDs. It keeps the warning that a client roamed, because that affects comparisons. Timing and performance can still identify an experiment. Review before sharing. Keep secrets out of notes. iPerf3 and managed group tests refuse to start if the notes contain a private invitation, and a record holding one cannot be exported. Settings limits retained raw runs to 0–50 with a 64 MiB ceiling. The archive permits 512 MiB of encoded results and searchable summaries, excluding raw captures and database overhead. If adding group notes or an experiment code would exceed that limit, the existing result stays unchanged. Free space in History, then use **Recover last group** to try again. Export and remove older runs to recover capacity. Permissions and backups remain the operator's responsibility.
