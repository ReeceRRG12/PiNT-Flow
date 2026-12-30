"""Exercise both supervisors with memory queues and recorded-style iPerf3 events only."""

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator

from flow import process, safety
from flow.av import Settings, live, report
from flow.av.evidence import assess
from flow.av.fixtures import ENGINE, capture
from flow.av.iperf import Iperf, command
from flow.av.live import Link, preview_live
from flow.av.plan import FIXTURES
from flow.av.supervision import Supervisor
from flow.storage import Store
from scripts.check_av_hosted import check_stop, stop_after_feedback

LINK = Link("192.0.2.1", "192.0.2.2")
SCHEMA = Draft202012Validator(
    json.loads(
        (Path(__file__).parents[1] / "flow/av/v1/result.schema.json").read_text(
            encoding="utf-8"
        )
    )
)
HELPER = replace(
    ENGINE,
    flags=ENGINE.flags
    | {
        "-s",
        "-B",
        "--bind-dev",
        "--one-off",
        "--server-max-duration",
        "--server-bitrate-limit",
    },
)


class MemoryChannel:
    def __init__(self, address, incoming, outgoing):
        self.address, self.incoming, self.outgoing = address, incoming, outgoing

    def send(self, frame, *, timeout):
        assert 0 < timeout <= 0.25
        self.outgoing.put_nowait(json.dumps(frame, allow_nan=False))

    def receive(self, timeout, *, limit):
        try:
            raw = self.incoming.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if raw is None:
            raise ConnectionError("Disconnected")
        assert len(raw) < limit
        return json.loads(raw)


def events(settings, peer, rate, duration, case):
    data = capture(settings, rate, duration, FIXTURES["cases"][case])
    path = LINK.opposite() if peer else LINK
    start = data["start"] | {
        "connected": [
            dict(
                local_host=path.local_ip,
                remote_host=path.peer_ip,
                local_port=LINK.port if peer else 50123,
                remote_port=50123 if peer else LINK.port,
            )
        ]
    }
    if peer:
        start["accepted_connection"] = {"host": LINK.local_ip}
    if peer == (settings.iperf_direction == "upload"):
        rows = data.get("server_output_json", data)["intervals"]
    else:
        rows = capture(
            replace(settings, local="encoder", reverse=False),
            rate,
            duration,
            FIXTURES["cases"][case],
        )["intervals"]
    return [
        dict(event="start", data=start),
        *(dict(event="interval", data=row) for row in rows),
        dict(event="end", data=data["end"]),
    ]


class MemoryEngine:
    def __init__(self, settings, peer, case, fault):
        self.settings, self.peer, self.case, self.fault = settings, peer, case, fault
        self.starts = []
        self.stops = 0
        self.active = False

    def check(self):
        if self.fault == "move" and self.active:
            raise ValueError("Address moved.")

    def start(self, rate, duration):
        assert not self.active
        self.starts.append((rate, duration))
        self.active = True
        self.data = events(self.settings, self.peer, rate, duration, self.case)
        start = self.data[0]["data"]
        if self.fault == "final-send" and duration == 5:
            # Reproduce 5,209 datagrams in the full local receiver window
            # and the reverse sender's last write during TEST_END.
            last = self.data[-2]["data"]["sum"]
            last.update(packets=last["packets"] + 1, bytes=last["bytes"] + 1200)
            end = self.data[-1]["data"]
            end["sum_sent"].update(seconds=5.000709, packets=5210, bytes=5210 * 1200)
            end["sum_received"].update(seconds=5.000647, packets=5209, bytes=5209 * 1200)
        elif self.fault == "cookie":
            start["cookie"] = "other-run"
        elif self.fault == "address":
            start["connected"][0]["remote_host"] = "192.0.2.3"
        elif self.fault == "port":
            start["connected"][0]["remote_port"] += 1
        elif self.fault == "short-count":
            self.data[1]["data"]["sum"]["bytes"] -= 1200 * (duration + 1)
        elif self.fault == "boundary":
            self.data[-2]["data"]["sum"]["bytes"] -= 1200
        elif self.fault == "counter":
            self.data[-1]["data"]["sum_sent"]["bytes"] -= 1200
        elif self.fault == "overrun":
            self.data[1]["data"]["sum"]["bytes"] *= 2
        elif self.fault == "early-end":
            self.data[1:-1] = []
        elif self.fault == "rate":
            start["test_start"]["target_bitrate"] += 1
        elif self.fault == "direction":
            start["test_start"]["reverse"] = 1
        elif self.fault == "no-end":
            self.data.pop()
        elif self.fault == "legacy":
            self.data[-1]["data"].pop("sum_received")
        elif self.fault == "missing-row":
            self.data.pop(2)

    def ready(self):
        assert self.peer and self.active
        if self.fault == "bind" or (self.fault == "confirm-bind" and self.starts[-1][1] == 30):
            raise ValueError("Port unavailable.")
        return True

    def poll(self):
        if self.fault == "disconnect":
            raise ConnectionError
        if self.fault == "trickle":
            return [self.data.pop(0)], not self.data
        data, self.data = self.data, []
        return data, True

    def stop(self):
        if self.active:
            self.stops += 1
        self.active = False


def pair(
    settings,
    case="healthy",
    client_fault="",
    peer_fault="",
    stop_at=None,
    other=None,
    during=False,
    stop_phase=None,
    client=MemoryEngine,
):
    """Execute the actual plan comparison, two trial loops, guards and independent scoring."""
    queues = [queue.Queue(maxsize=256), queue.Queue(maxsize=256)]
    ends = [
        client(settings, False, case, client_fault),
        MemoryEngine(settings, True, case, peer_fault),
    ]

    def side(peer):
        stop = threading.Event()
        link = LINK.opposite() if peer else LINK
        plan = (
            settings
            if not peer
            else live._client_settings(
                other
                or replace(
                    settings, local="encoder" if settings.local == "decoder" else "decoder"
                ),
                True,
            )
        )
        ch = MemoryChannel(link.peer_ip, queues[peer], queues[not peer])

        def progress(message):
            if stop_at == peer and ("received" if during else "preparing") in message:
                stop.set()

        def mark():
            assert ends[peer].active

        if stop_at == peer and stop_phase:
            progress = stop_after_feedback(stop, mark, stop_phase)

        try:
            return live._paired(plan, link, ch, ends[peer], peer, stop, progress)
        finally:
            ch.outgoing.put_nowait(None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(side, peer) for peer in (False, True)]
        results = [job.result(timeout=6) for job in jobs]
    for end, result in zip(ends, results):
        assert not end.active and end.stops == len(end.starts)
        SCHEMA.validate(result)
    return results, ends


@pytest.mark.parametrize(
    "local,reverse,receiver",
    [
        ("encoder", False, "peer"),
        ("decoder", False, "client"),
        ("encoder", True, "client"),
        ("decoder", True, "peer"),
    ],
)
def test_two_supervisors_agree_on_clean_measurement(local, reverse, receiver):
    settings = Settings(local=local, reverse=reverse)
    results, ends = pair(settings)
    assert ends[0].starts == ends[1].starts == [(500, 5), (500, 30)]
    assert results[0]["trials"] == results[1]["trials"]
    for result in results:
        assert result["source"] == "live" and result["scenario"] is None
        assert result["measurement"]["supervised_by"] == receiver
        assert result["highest_clean_mbps"] == 500
        assert result["recommended_mbps"] == (None if reverse else 404)
        text = report(result)
        assert "Live commissioning" in text and "simulated" not in text.lower()
        assert LINK.local_ip in text and LINK.peer_ip in text
        assert "cookie" not in json.dumps(result)


@pytest.mark.parametrize("local", ["encoder", "decoder"])
@pytest.mark.parametrize("case", ["sustained", "sender", "burst", "edge", "ceiling"])
def test_local_and_remote_feedback(local, case):
    settings = Settings(
        **(
            FIXTURES["defaults"]
            | FIXTURES["cases"][case].get("settings", {})
            | {"local": local}
        )
    )
    results, ends = pair(settings, case)
    for result in results:
        expected = FIXTURES["cases"][case]["expected"]
        assert {k: result[k] for k in expected} == expected
        if case == "sustained":
            assert result["load_s"] == 2
            assert result["trials"][0]["worst_interval"]["loss_percent"] >= 1
            assert len(ends[0].starts) == len(ends[1].starts) == 1
        elif case == "edge":
            assert ends[0].starts[-3:] == [(700, 5), (700, 5), (600, 30)]


@pytest.mark.parametrize(
    "fault",
    [
        "cookie",
        "address",
        "port",
        "early-end",
        "rate",
        "direction",
        "no-end",
        "missing-row",
        "move",
        "disconnect",
        "bind",
        "legacy",
    ],
)
def test_no_retry_or_recommendation_on_peer_or_engine_failure(fault):
    results, ends = pair(
        Settings(),
        client_fault="legacy" if fault == "legacy" else "",
        peer_fault=fault if fault != "legacy" else "",
    )
    for result, end in zip(results, ends):
        assert result["outcome"] == "inconclusive" and result["recommended_mbps"] is None
        assert len(end.starts) <= 1
    if fault == "bind":
        assert not ends[0].starts


@pytest.mark.parametrize("peer", [False, True])
def test_stop_from_either_operator(peer):
    results, ends = pair(Settings(), stop_at=peer)
    assert results[peer]["outcome"] == "cancelled" and not ends[peer].starts
    assert all(not result["recommended_mbps"] for result in results)


def test_exact_plan_agreement_before_arming():
    with pytest.raises(ValueError, match="plans differ"):
        pair(Settings(), other=Settings(local="decoder", ceiling_mbps=800))
    with pytest.raises(ValueError, match="plans differ"):
        pair(Settings(), other=Settings(local="encoder"))
    with pytest.raises(ValueError, match="different address"):
        live._paired(
            Settings(), LINK, Mock(address="192.0.2.3"), Mock(), False, threading.Event(), print
        )


@pytest.mark.parametrize(
    "link",
    [
        Link("192.0.2.1", "192.0.2.1"),
        Link("0.0.0.0", LINK.peer_ip),
        Link("localhost", LINK.peer_ip),
        Link("224.0.0.1", LINK.peer_ip),
        Link("127.0.0.1", LINK.peer_ip),
        replace(LINK, control_port=5201),
        replace(LINK, port=0),
        replace(LINK, port=True),
    ],
)
def test_reject_ambiguous_path(link):
    with pytest.raises(ValueError):
        preview_live(Settings(), link, peer=False)


@pytest.mark.parametrize("selection", [{}, {"expected_device": "Link A"}])
def test_mac_hold_blocks_both_public_entry_points_before_io(monkeypatch, selection):
    monkeypatch.setattr(safety, "OFFLINE_NOTICE", safety.NOTICE)
    prepare = Mock(wraps=live._prepare)
    monkeypatch.setattr(live, "_prepare", prepare)
    blocked = Mock(side_effect=AssertionError("unexpected I/O"))
    for name in ("Gate", "join", "Iperf"):
        monkeypatch.setattr(live, name, blocked)
    options = dict(approved=True, cancel=threading.Event(), progress=blocked, **selection)
    with pytest.raises(ValueError, match="Offline"):
        live.run_client(Settings(), LINK, HELPER, "a" * 64 + "." + "b" * 43, **options)
    with pytest.raises(ValueError, match="Offline"):
        live.run_peer(Settings(), LINK, HELPER, invite=blocked, **options)
    assert [call.kwargs["expected_device"] for call in prepare.call_args_list] == [
        selection.get("expected_device")
    ] * 2
    blocked.assert_not_called()


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_approved_arguments_and_local_caps(platform, monkeypatch):
    from flow.av import iperf

    monkeypatch.setattr(iperf, "sys", Mock(platform=platform))
    settings = Settings(local="decoder")
    client = command(HELPER, settings, LINK, False, "nic", 500, 5)
    server = command(HELPER, settings, LINK.opposite(), True, "nic", 500, 5)
    for args, local in [(client, LINK.local_ip), (server, LINK.peer_ip)]:
        assert args[args.index("-B") + 1] == local
        assert ("--bind-dev" in args) == (platform == "linux")
        assert {"--json-stream", "--forceflush", "-4"} <= set(args)
    assert {"-1", "-s"} <= set(server)
    assert server[server.index("--server-max-duration") + 1] == "5"
    assert server[server.index("--server-bitrate-limit") + 1] == "500000000/6"
    assert (
        {"-R", "-u"} <= set(client)
        and "--get-server-output" not in client
        and "-P" not in client
    )
    for rate, duration in [(501, 5), (500, 31)]:
        with pytest.raises(ValueError):
            command(HELPER, settings, LINK, True, "nic", rate, duration)
    with pytest.raises(ValueError, match="server-max-duration"):
        command(
            replace(HELPER, flags=HELPER.flags - {"--server-max-duration"}),
            settings,
            LINK,
            True,
            "nic",
            500,
            5,
        )


def test_feedback_timer_is_independent_of_heartbeats():
    owner = MemoryEngine(Settings(), False, "healthy", "")
    # Fake monotonic time, no test process, no actual wait.
    clock = [time.monotonic()]

    def receive(*args, **kwargs):
        clock[0] += 0.2
        return next(frames, {"step": 1, "type": "pulse", "data": None})

    frames = iter(
        [
            {"step": 1, "type": "ready", "data": ["probe", 500, 5]},
            {
                "step": 1,
                "type": "event",
                "data": events(Settings(), True, 500, 5, "healthy")[0],
            },
        ]
    )
    supervisor = Supervisor(
        Mock(receive=receive),
        owner,
        Settings(),
        LINK,
        False,
        threading.Event(),
        lambda *_: None,
        lambda: clock[0],
    )
    result = supervisor.measure("probe", 500, 5, clock[0] + 50)
    assert result["status"] == "inconclusive" and "feedback" in result["reason"]
    assert not owner.active and len(owner.starts) == 1


@pytest.mark.parametrize("local", ["encoder", "decoder"])
@pytest.mark.parametrize("peer", [False, True])
def test_stop_in_progress_from_either_end(local, peer):
    results, engines = pair(
        Settings(local=local),
        client_fault="trickle",
        peer_fault="trickle",
        stop_at=peer,
        during=True,
    )
    assert results[peer]["outcome"] == "cancelled"
    assert all(len(e.starts) == e.stops == 1 for e in engines)
    assert all(result["recommended_mbps"] is None for result in results)


@pytest.mark.parametrize("phase,seconds", [("probe", 5), ("confirm", 30)])
def test_hosted_stop_waits_for_active_receiver_and_marks_once(phase, seconds):
    cancel = threading.Event()
    mark = Mock()
    progress = stop_after_feedback(cancel, mark, phase)
    if phase == "confirm":
        for second in range(1, 6):
            progress(f"Probe · 10 Mbps · {second}.0/5 s received")
        progress("Repeat · 10 Mbps · 1.0/30 s received")
    progress(f"{phase.title()} · preparing 10 Mbps for {seconds} s")
    progress(f"{phase.title()} · 10 Mbps · 1.0/{seconds} s received")
    assert not cancel.is_set()
    mark.assert_not_called()
    progress(f"{phase.title()} · 10 Mbps · 2.0/{seconds} s received")
    assert cancel.is_set()
    progress(f"{phase.title()} · 10 Mbps · 3.0/{seconds} s received")
    mark.assert_called_once_with()


@pytest.mark.parametrize("local", ["encoder", "decoder"])
@pytest.mark.parametrize("peer", [False, True])
def test_hosted_confirmation_stop_from_either_operator(local, peer, tmp_path):
    results, engines = pair(
        Settings(local=local, profile="custom", bitrate_mbps=8, ceiling_mbps=10),
        client_fault="trickle",
        peer_fault="trickle",
        stop_at=peer,
        stop_phase="confirm",
    )
    assert all(engine.starts == [(10, 5), (10, 30)] for engine in engines)
    assert results[0]["trials"][0] == results[1]["trials"][0]
    assert results[peer]["trials"][1]["observed_s"] == 2
    store = Store(tmp_path)
    for side, result in enumerate(results):
        check_stop(result, requested=side == peer, phase="confirm")
        data = json.dumps(result).encode()
        assert store.read_av(store.save_av(data)) == data


@pytest.mark.parametrize("stop_at", [False, None])
def test_result_survives_an_iperf3_that_will_not_stop(
    monkeypatch, lingering, tmp_path, stop_at
):
    class Unstoppable(MemoryEngine):
        """Its confirmation helper stays. The real owner decides what happens to it."""

        process = None

        def start(self, rate, duration):
            super().start(rate, duration)
            self.process = lingering if duration == 30 else None

        def stop(self):
            super().stop()
            Iperf.stop(self)

    results, engines = pair(
        Settings(profile="custom", bitrate_mbps=8, ceiling_mbps=10),
        client_fault="trickle",
        peer_fault="trickle",
        stop_at=stop_at,
        stop_phase="confirm",
        client=Unstoppable,
    )
    result, owner = results[0], engines[0]
    probe, confirm = result["trials"]
    assert probe["status"] == "clean" and result["highest_clean_probe_mbps"] == 10
    assert result["recommended_mbps"] is result["highest_clean_mbps"] is None
    assert confirm["reason"].endswith(process.NOT_STOPPED)
    if stop_at is None:
        assert result["outcome"] == confirm["status"] == "inconclusive"
    else:
        assert result["outcome"] == confirm["status"] == "cancelled"
        assert confirm["reason"].startswith("Stopped by operator. ")
        assert confirm["observed_s"] == 2
        # The other end hears about it.
        assert results[1]["outcome"] == "cancelled"
        assert "other operator" in results[1]["reason"]
    data = json.dumps(result).encode()
    store = Store(tmp_path)
    assert store.read_av(store.save_av(data)) == data

    assert owner.process is lingering and process.held()
    with pytest.raises(process.StopError):
        Iperf.stop(owner)
    monkeypatch.setattr("flow.av.iperf.require_live", lambda: None)
    with pytest.raises(ValueError, match=process.STILL_RUNNING):
        Iperf(owner.settings, LINK, HELPER, False)  # Refused before anyone is invited.
    lingering.poll.return_value = -9
    Iperf.stop(owner)
    assert owner.process is None and not process.held()


def test_unready_confirmation_is_not_an_active_stop():
    results, engines = pair(
        Settings(profile="custom", bitrate_mbps=8, ceiling_mbps=10),
        peer_fault="confirm-bind",
        stop_at=False,
        stop_phase="confirm",
    )
    assert engines[0].starts == [(10, 5)]
    assert engines[1].starts == [(10, 5), (10, 30)]
    for result in results:
        assert result["outcome"] == "inconclusive" and result["highest_clean_probe_mbps"] == 10
        assert result["trials"][1]["observed_s"] == 0
        with pytest.raises(AssertionError):
            check_stop(result, requested=False, phase="confirm")


@pytest.mark.parametrize("phase", ["probe", "confirm"])
def test_hosted_stop_requires_partial_receiver_evidence_and_no_recommendation(phase):
    results, _ = pair(
        Settings(profile="custom", bitrate_mbps=8, ceiling_mbps=10),
        client_fault="trickle",
        peer_fault="trickle",
        stop_at=False,
        stop_phase=phase,
    )
    result = results[0]
    check_stop(result, requested=True, phase=phase)
    *prior, trial = result["trials"]
    interrupted = result | dict(
        outcome="inconclusive",
        trials=[*prior, trial | dict(status="inconclusive", reason="Receiver ended early.")],
    )
    check_stop(interrupted, requested=False, phase=phase)
    with pytest.raises(AssertionError):
        check_stop(interrupted, requested=True, phase=phase)
    for change in (
        dict(recommended_mbps=8),
        dict(highest_clean_mbps=10),
        dict(confirmed_payload_mbps=10),
        dict(ceiling_reached_cleanly=True),
        dict(headroom_percent=0),
        dict(trials=prior),
        dict(trials=[*prior, trial | dict(worst_interval=None)]),
        dict(trials=[*prior, trial | dict(observed_s=trial["duration_s"])]),
    ):
        with pytest.raises(AssertionError):
            check_stop(result | change, requested=True, phase=phase)
    if phase == "confirm":
        for change in (
            dict(highest_clean_probe_mbps=None),
            dict(trials=[trial]),
            dict(trials=[prior[0] | dict(status="failed"), trial]),
        ):
            with pytest.raises(AssertionError):
                check_stop(result | change, requested=True, phase=phase)


@pytest.mark.parametrize("local", ["encoder", "decoder"])
def test_measured_sender_overrun_aborts_both(local):
    sender = local == "encoder"
    results, engines = pair(
        Settings(local=local),
        client_fault="overrun" if sender else "",
        peer_fault="" if sender else "overrun",
    )
    assert all(result["outcome"] == "stopped" for result in results)
    assert all(len(e.starts) == 1 for e in engines)


@pytest.mark.parametrize(
    "delta, extra, clean",
    [(0.002, 101, True), (0.002, 106, False), (0.006, 1, False), (0, 1, False)],
)
def test_reverse_sender_shutdown_requires_full_clean_receiver_coverage(delta, extra, clean):
    raw = capture(Settings(local="decoder"), 500, 5, {})
    sender = raw["end"]["sum_sent"]
    sender["packets"] += extra
    sender["bytes"] += extra * 1200
    sender["seconds"] += delta
    result = assess(raw, "download", "probe", 500, 5)
    assert result["status"] == ("clean" if clean else "inconclusive")
    if clean:
        assert "101 extra sender packets" in result["reason"]
    raw["intervals"][2]["sum"].update(lost_packets=1)
    del raw["intervals"][2]["sum"]["lost_percent"]
    assert assess(raw, "download", "probe", 500, 5)["status"] != "clean"


def test_denied_or_revoked_approval_cannot_open_a_session():
    for approved in (1, False, None, True):
        stop = threading.Event()
        if approved is True:
            stop.set()
        with pytest.raises(ValueError, match="maintenance"):
            live._prepare(Settings(), LINK, HELPER, True, approved, stop)


@pytest.mark.parametrize("stage", ["connect", "tls"])
def test_cancellable_pairing_uses_one_attempt(monkeypatch, stage):
    import errno
    import ssl

    from flow import transport

    cancel = threading.Event()
    sock = Mock()
    sock.connect_ex.return_value = errno.EINPROGRESS
    sock.do_handshake.side_effect = ssl.SSLWantReadError()

    def wait(read, write, errors, timeout):
        assert timeout <= 0.025 and errors == [sock]
        cancel.set()
        return [], [], []

    monkeypatch.setattr(transport, "select", Mock(select=wait))
    with pytest.raises(ValueError, match="cancelled"):
        if stage == "connect":
            transport._bound_connect(
                sock,
                LINK.local_ip,
                (LINK.peer_ip, LINK.control_port),
                cancel,
                time.monotonic() + 1,
            )
        else:
            transport._handshake(sock, cancel, time.monotonic() + 1)
    if stage == "connect":
        sock.bind.assert_called_once_with((LINK.local_ip, 0))
        sock.connect_ex.assert_called_once()
    else:
        sock.do_handshake.assert_called_once()


def test_passive_listener_readiness_and_bounded_output(monkeypatch):
    from flow.av import iperf

    owner = object.__new__(iperf.Iperf)
    owner.link = LINK
    owner.process = Mock(pid=123, error="", truncated=False)
    owner.process.poll.return_value = None
    owner.events = queue.Queue(maxsize=1)
    address = Mock(ip=LINK.local_ip, port=LINK.port)
    proc = Mock()
    proc.net_connections.return_value = [Mock(status=iperf.psutil.CONN_LISTEN, laddr=address)]
    factory = Mock(return_value=proc)
    monkeypatch.setattr(iperf.psutil, "Process", factory)
    assert owner.ready()
    factory.assert_called_once_with(123)
    proc.net_connections.assert_called_once_with(kind="tcp")
    address.port += 1
    assert not owner.ready()
    owner._line('{"event":"start"}')
    with pytest.raises(ValueError, match="Overflow"):
        owner._line('{"event":"end"}')
    assert owner.poll() == ([{"event": "start"}], False)
    owner._line("invalid")
    with pytest.raises(ValueError, match="Invalid"):
        owner.poll()


def test_last_fraction_of_a_second_retains_loss_and_jitter():
    raw = capture(Settings(), 500, 5, {})
    rows = raw["server_output_json"]["intervals"]
    tail = rows[-1]["sum"] | dict(start=5, end=5.001, seconds=0.001, packets=1, bytes=1200)
    rows.append({"sum": tail})
    for end in raw["end"].values():
        end["bytes"] += 1200
        end["packets"] += 1
        end["seconds"] += 0.001
    assert assess(raw, "upload", "probe", 500, 5)["status"] == "clean"
    tail["jitter_ms"] = 1.1
    assert assess(raw, "upload", "probe", 500, 5)["status"] == "borderline"
    tail.update(lost_percent=100, lost_packets=1, bytes=0)
    raw["end"]["sum_received"]["bytes"] -= 1200
    assert assess(raw, "upload", "probe", 500, 5)["status"] == "failed"


def test_sender_totals_must_match_and_missing_receiver_keeps_sender_evidence():
    results, _ = pair(Settings(), client_fault="short-count")
    for result in results:
        assert result["outcome"] == "inconclusive" and "totals disagree" in result["reason"]
    results, _ = pair(Settings(), client_fault="legacy")
    for result in results:
        trial = result["trials"][0]
        assert trial["status"] == "inconclusive" and trial["sender_mbps"] > 499
        assert trial["receiver_mbps"] is None and trial["worst_interval"]


def test_download_sender_last_write_between_interval_snapshot_and_exchange():
    settings = Settings(local="decoder", profile="custom", bitrate_mbps=8, ceiling_mbps=10)
    results, _ = pair(settings, client_fault="final-send", peer_fault="final-send")
    for result in results:
        probe = result["trials"][0]
        assert probe["status"] == "clean" and "0.062 ms longer" in probe["reason"]
        assert probe["receiver_mbps"] == pytest.approx(9.999986)
        assert result["highest_clean_mbps"] == 10 and result["recommended_mbps"] == 8
    # More than one whole datagram per boundary remains unexplained.
    results, _ = pair(settings, peer_fault="short-count")
    assert all(r["outcome"] == "inconclusive" and not r["recommended_mbps"] for r in results)


def test_sender_interval_snapshot_during_write_requires_verified_final_counters():
    settings = Settings(local="decoder", profile="custom", bitrate_mbps=8, ceiling_mbps=10)
    results, _ = pair(settings, peer_fault="boundary")
    for result in results:
        probe = result["trials"][0]
        assert probe["sender_mbps"] == probe["receiver_mbps"]
        assert "1200 B less" in report(result)
        assert result["highest_clean_mbps"] == 10
    for fault in ("counter", "missing-row"):
        results, _ = pair(settings, peer_fault=fault)
        assert all(
            r["outcome"] == "inconclusive" and not r["recommended_mbps"] for r in results
        )


@pytest.mark.parametrize("local", ["encoder", "decoder"])
def test_receiver_interval_reset_stays_inconclusive_with_exact_counts(local):
    settings = Settings(local=local, profile="custom", bitrate_mbps=8, ceiling_mbps=10)
    fault = "peer_fault" if local == "encoder" else "client_fault"
    results, ends = pair(settings, **{fault: "boundary"})
    for result, engine in zip(results, ends, strict=True):
        assert engine.starts == [(10, 5)]
        assert result["outcome"] == "inconclusive"
        assert result["recommended_mbps"] is None
        assert result["trials"][0]["lost_packets"] == 0
        assert result["reason"] == (
            "Receiver byte totals disagree. Intervals 6248400 B, final 6249600 B. "
            "Receiver packets 5208 in intervals, 5208 final."
        )
