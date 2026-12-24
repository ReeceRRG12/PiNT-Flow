# One wired Linux host and two clients

Use a trusted lab. The example assumes an authorised dedicated server at 192.0.2.10 and a controller at 192.0.2.20. Substitute assigned addresses. Keep control TCP 5210 separate from iPerf3 TCP 5201–5202 and, for UDP workloads, UDP on those same test ports. Each additionally selected client needs another port. Pairing protects control only. Review access before enabling a listener.

1. In Controller's Client page choose Advanced, TCP, upload, 20 Mbps, 1 stream, 10 s, no warm-up or probes, 1 repetition, server IP and port 5201. Use a common experiment code and record the scenario in notes. Check that a known wired baseline and host resources support 40 Mbps plus overhead.
2. Open Controller. Set the local control IP and port 5210. Create session. Create one invitation for the wired host and transfer it privately. Each expires after two minutes and works once.
3. On the headless host run the following. Paste the invitation at the private prompt. Compare the displayed six digits with the selected controller row. Only then approve the match.

```sh
python -m flow.cli --json join --controller 192.0.2.20 --bind 192.0.2.10 --engine /usr/bin/iperf3 --instance lab --slots 2 --duration 10 --rate 20 --seconds 1800
```

4. On each client configure the same destination, base port, settings and approved maxima. Choose a local source if required. Any probe target must be approved on that client. In Controller choose Join client, enter controller IP, port, client name, pool size 2, manual AP label and a new private invitation. Connect and compare codes. Approve one device at a time. The controller machine can also join via its own address if explicitly selected.
5. Tick the approved clients, enter the wired baseline and start the group. If one is missing, cancel or explicitly select and confirm a reduced set. Check each client's actual route, clock uncertainty and result. Save group JSON and export individual runs from History. Missing aligned receiver intervals mean no combined figure. The result then gives each client's timing uncertainty. Over Wi-Fi, the clock check and iPerf3's start-up can use up the 25 ms limit by themselves. Each client's own result still stands. For interruption recovery issue a new invitation to the same endpoint, approve again and use Recover last group. If a warning says that a result was not saved, select that client and use the same button. There is no automatic retry.
6. A controller session lasts one hour. A group is refused if too little of it remains, so create a new session part-way through a long series. Closing the session cancels a running test. If the controller crashes or stays silent for 30 seconds, the wired host stops its listeners and running tests end as partial.
7. Stop the group, disconnect clients and close the session. The headless host also accepts Ctrl+C or `python -m flow.cli --json server stop --instance lab`. Check with `server status --instance lab`. Never kill an unrelated listener to make a port free.

For four stations use four slots, four invitations and ports 5201–5204. For small packets change all local plans and host arguments together, for example `--protocol UDP --payload 256 --rate 2 --duration 120 --warmup 10`. Managed jobs require an explicit finite rate and one repetition per Start. For capacity testing raise the approved ceiling deliberately and record it. An uncapped test is available in standard TCP mode only. See [WLAN-001](wlan-001.md) and [integration v1](integration/README.md).
