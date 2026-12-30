"""Only in-memory AV results. Live-shaped records use documentation addresses."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from flow.av import SCENARIOS, example_settings, simulate
from flow.av_history import AV_MAX_BYTES, compare_results, parse_result

EXAMPLE = Path(__file__).parents[1] / "flow/av/v1/examples/edge-result.json"


def sample(case="healthy", **settings):
    return simulate(replace(example_settings(case), **settings), case, approved=True)


def live_shape(record):
    return record | {
        "source": "live",
        "scenario": None,
        "measurement": dict(
            client_ip="192.0.2.1",
            peer_ip="192.0.2.2",
            port=5201,
            control_port=5212,
            started_utc="2026-12-01T10:00:00Z",
            supervised_by="peer" if record["iperf_direction"] == "upload" else "client",
        ),
    }


def read(record):
    return parse_result(json.dumps(record).encode())


def table(a, b=None):
    note, rows = compare_results(read(a), read(b) if b else None)
    return note, {key: (left, right, change) for key, left, right, change in rows}


@pytest.mark.parametrize("case", SCENARIOS)
def test_all_simulations_preserve_observations(case):
    record = sample(case)
    assert read(record) == record
    note, rows = table(record)
    assert "Simulations" in note
    assert all(not other and not delta for _, other, delta in rows.values())
    assert record["reason"] == rows["Reason"][0]
    assert rows["Observed load"][0].endswith(" s")
    assert len(record["trials"]) == sum(key.startswith("Trial ") for key in rows)


def test_identical_pair_separates_confirmed_delivery_and_lossy_probe():
    data = EXAMPLE.read_bytes()
    a = parse_result(data)
    b = parse_result(b"\xef\xbb\xbf" + data)
    note, rows = table(a, b)
    assert "Identical" in note and "no site measurement" in note
    assert "provisional" in rows["Highest clean 5 s probe"][0]
    assert rows["Highest clean 30 s confirmation"] == ("600 Mbps", "600 Mbps", "0 Mbps")
    assert rows["Target headroom"] == ("30%", "30%", "0 points")
    assert rows["Receiver loss"][0] == "0% · 0 packets"
    assert rows["Receiver jitter"][0] == "0.1 ms"
    assert "58 packets" in rows["Trial 7"][0]
    assert "Worst interval · 2 to 3 s" in rows["Trial 7"][0]
    assert a == b == json.loads(data)


def test_changed_result_uses_selected_baseline_and_signed_units():
    a = live_shape(parse_result(EXAMPLE.read_bytes()))
    b = deepcopy(a)
    b["measurement"]["started_utc"] = "2026-12-02T10:00:00+00:00"
    b["trials"][-1].update(sender_mbps=598, receiver_mbps=598, jitter_ms=0.3)
    b["trials"][-1]["worst_interval"].update(receiver_mbps=598, jitter_ms=0.3)
    b.update(
        confirmed_payload_mbps=598,
        recommended_mbps=484,
        fixed_range_mbps=[200, 484],
        headroom_percent=29.766,
    )
    note, rows = table(a, b)
    assert "Comparable" in note
    assert rows["Start (UTC)"][0] != rows["Start (UTC)"][1]
    assert rows["Receiver rate"][2] == rows["Payload floor"][2] == "-2 Mbps"
    assert rows["Working bitrate"][2] == "-1 Mbps"
    assert rows["Target headroom"][2] == "-0.234 points"
    assert rows["Receiver jitter"][2] == "+0.2 ms"
    _, reversed_rows = table(b, a)
    assert reversed_rows["Working bitrate"][2] == "+1 Mbps"
    assert reversed_rows["Receiver jitter"][2] == "-0.2 ms"


@pytest.mark.parametrize(
    "damage,field",
    [
        (lambda t: t[-1].update(sender_mbps=603), "sender total"),
        (lambda t: t[6].update(sender_mbps=0), "scored AV window"),
        (lambda t: t[-1]["worst_interval"].update(receiver_mbps=19000), "interval total"),
        (lambda t: t[6]["worst_interval"].update(receiver_mbps=4000), "interval total"),
        (lambda t: t[7].update(requested_mbps=0, sender_mbps=0), "AV request"),
    ],
)
def test_contradictions_cannot_reach_the_recommendation_or_comparison(damage, field):
    record = live_shape(sample("edge"))
    damage(record["trials"])
    with pytest.raises(ValueError, match=field):
        read(record)


def test_clean_clock_tolerance_and_rounded_download_tail_preserve_the_receiver_floor():
    upload = live_shape(sample("edge"))
    # Equal byte totals are possible with independent sender and receiver clocks.
    upload["trials"][-1].update(sender_mbps=601.5)
    assert read(upload) == upload
    download = live_shape(sample("edge", local="decoder"))
    # At 600 Mbps, 5 ms at the sender allows 312.5 datagrams, rounded up.
    download["trials"][-1].update(sender_mbps=(600 * 30 + 313 * 0.0096) / 30.005)
    assert read(download)["confirmed_payload_mbps"] == 600
    download["trials"][-1].update(sender_mbps=603)
    with pytest.raises(ValueError, match="sender total"):
        read(download)


@pytest.mark.parametrize("status", ["borderline", "failed"])
@pytest.mark.parametrize(
    "damage",
    [
        lambda t: t.update(sender_mbps=692.99),
        lambda t: t.update(sender_mbps=None),
        lambda t: t.update(receiver_mbps=None),
        lambda t: t.update(receiver_mbps=725),
        lambda t: t.update(observed_s=4),
        lambda t: t.update(jitter_ms=None),
        lambda t: t.update(lost_packets=None),
        lambda t: t.update(loss_percent=None),
        lambda t: t.update(lost_packets=5000),
        lambda t: t.update(worst_interval=None),
        lambda t: t["worst_interval"].update(jitter_ms=None),
        lambda t: t["worst_interval"].update(lost_packets=None),
        lambda t: t["worst_interval"].update(loss_percent=None),
        lambda t: t["worst_interval"].update(start_s=0.5, end_s=1.5),
        lambda t: t["worst_interval"].update(start_s=5, end_s=6),
    ],
)
def test_scored_steps_need_complete_evidence_before_a_lower_confirmation(status, damage):
    record = live_shape(sample("edge"))
    trial = record["trials"][6]
    if status == "failed":
        trial.update(status=status, jitter_ms=2.1)
        record["load_s"] -= record["trials"].pop(7)["observed_s"]
    assert read(record)["recommended_mbps"] == 485
    damage(trial)
    record["load_s"] = sum(t["observed_s"] for t in record["trials"])
    with pytest.raises(ValueError, match="AV"):
        read(record)


@pytest.mark.parametrize(
    "damage",
    [
        lambda t: t.update(receiver_mbps=692.99),
        lambda t: t["worst_interval"].update(receiver_mbps=664.99),
        lambda t: t["worst_interval"].update(loss_percent=0.101),
        lambda t: t.update(jitter_ms=2.01),
    ],
)
def test_a_failure_cannot_be_labelled_borderline(damage):
    record = sample("edge")
    damage(record["trials"][6])
    with pytest.raises(ValueError):
        read(record)


def test_borderline_requires_a_retained_excursion_and_accepts_jitter_alone():
    record = sample("edge")
    trial = record["trials"][6]
    for row in (trial, trial["worst_interval"]):
        row.update(lost_packets=0, loss_percent=0, jitter_ms=1)
    with pytest.raises(ValueError, match="borderline"):
        read(record)
    trial["worst_interval"]["jitter_ms"] = 2
    assert read(record) == record


def test_missing_interval_delivery_on_a_repeat_stays_unknown_and_blocks_deltas():
    record = sample("edge")
    record["trials"][7]["worst_interval"]["receiver_mbps"] = None
    note, rows = table(sample("edge"), record)
    assert "missing worst interval throughput" in note.casefold()
    assert "Unavailable received" in rows["Trial 8"][1]
    assert all(not delta for _, _, delta in rows.values())


def test_eligible_profiles_are_unordered_and_the_supplied_order_is_preserved():
    record = sample("ceiling")
    profiles = record["eligible_profiles"]
    assert len(profiles) == 2
    profiles.reverse()
    data = json.dumps(record).encode()
    assert json.dumps(parse_result(data)).encode() == data
    note, _ = table(sample("ceiling"), record)
    assert "Comparable" in note
    for invalid in (
        None,
        [],
        profiles[:1],
        profiles * 2,
        profiles[:1] * 2,
        ["variable", profiles[0]],
        [profiles[0], {}],
    ):
        with pytest.raises(ValueError, match="eligible_profiles"):
            read(record | {"eligible_profiles": invalid})


def test_ceiling_bound_and_reverse_confirmation_are_diagnostic():
    forward = sample("ceiling")
    reverse = sample("ceiling", reverse=True)
    note, rows = table(forward, reverse)
    assert "directions" in note and "diagnostic only" in note
    assert "clean, limit unknown" in rows["UDP ceiling"][0]
    assert rows["Highest clean 30 s confirmation"] == ("735 Mbps", "735 Mbps", "")
    assert rows["Working bitrate"] == ("594 Mbps", "No forward recommendation", "")
    assert rows["Target headroom"][1] == "Reverse only"
    assert all(not change for _, _, change in rows.values())
    _, rows = table(reverse, reverse)
    assert not rows["Working bitrate"][2] and not rows["Target headroom"][2]


def test_missing_receiver_is_never_zero_and_has_an_explanation():
    note, rows = table(sample(), sample("missing"))
    assert "missing clean confirmation" in note
    assert "Inconclusive" in rows["Outcome"][1]
    assert "missing" in rows["Reason"][1]
    for key in (
        "Receiver loss",
        "Receiver jitter",
        "Worst interval · final trial",
        "Payload floor",
    ):
        assert rows[key][1] == "Unavailable"
    assert all(not change for _, _, change in rows.values())


def test_partial_live_evidence_preserves_empty_intervals_and_unknown_loss():
    stopped = live_shape(sample("sustained"))
    stopped["trials"][0]["worst_interval"].update(
        receiver_mbps=0, loss_percent=None, lost_packets=None, jitter_ms=None
    )
    cancelled = live_shape(sample("cancel"))
    cancelled.update(load_s=1.999)
    cancelled["trials"][0].update(observed_s=1.999)
    note, rows = table(stopped, cancelled)
    assert "timings" in note and all(not delta for _, _, delta in rows.values())
    worst = rows["Worst interval · final trial"][0]
    assert "0 Mbps" in worst and "Loss Unavailable" in worst
    assert "1.999/5 s" in rows["Final trial"][1]
    assert "Cancelled" in rows["Outcome"][1]


def test_nullable_worst_delivery_withholds_deltas_and_short_tail_is_preserved():
    a = live_shape(sample())
    b = deepcopy(a)
    b["trials"][-1]["worst_interval"].update(receiver_mbps=None)
    note, rows = table(a, b)
    assert "missing worst interval throughput" in note.casefold()
    assert all(not change for _, _, change in rows.values())
    b["trials"][-1]["worst_interval"].update(start_s=30, end_s=30.01, receiver_mbps=300)
    _, rows = table(a, b)
    assert "30 to 30.01 s" in rows["Worst interval · final trial"][1]


@pytest.mark.parametrize(
    "edit,reason",
    [
        (dict(local="decoder"), "client locations"),
        (dict(mode="search"), "trial rates or timings"),
        (dict(profile="fixed", bitrate_mbps=400), "profiles"),
        (dict(ceiling_mbps=900), "ceilings"),
    ],
)
def test_changed_conditions_block_figures(edit, reason):
    note, rows = table(sample(), sample(**edit))
    assert "Changes withheld" in note and reason in note.casefold()
    assert all(not change for _, _, change in rows.values())


def test_distinguishes_endpoints_ports_and_claimed_origin():
    a = live_shape(sample())
    b = live_shape(sample())
    b["measurement"].update(peer_ip="192.0.2.3", control_port=5220)
    note, rows = table(a, b)
    assert "endpoints" in note and "ports" in note
    assert rows["Endpoints"][0] != rows["Endpoints"][1]
    assert all(not change for _, _, change in rows.values())
    note, rows = table(sample(), a)
    assert "simulation and live" in note.casefold()
    assert all(not change for _, _, change in rows.values())


@pytest.mark.parametrize(
    "damage",
    [
        lambda r: r.pop("headroom_percent"),
        lambda r: r["settings"].pop("local"),
        lambda r: r["trials"][-1].pop("worst_interval"),
        lambda r: r.update(schema="pint.av.result/2"),
        lambda r: r.update(consent=True),
        lambda r: r.update(source="live", scenario=None),
        lambda r: r.update(recommended_mbps=940),
        lambda r: r.update(iperf_direction="download"),
        lambda r: r.update(trials=r["trials"] * 8),
        lambda r: r.update(load_s=0),
        lambda r: r.update(reason="a" * 64 + "." + "b" * 43),
        lambda r: r["trials"][-1].update(observed_s=29),
        lambda r: r["trials"][-1].update(receiver_mbps=float("nan")),
        lambda r: r["trials"][-1].update(phase="probe"),
        lambda r: r["trials"][-1]["worst_interval"].update(jitter_ms=2),
        lambda r: r["trials"][-1]["worst_interval"].update(receiver_mbps=0),
        lambda r: r["trials"][-1]["worst_interval"].update(receiver_mbps=474),
        lambda r: r["trials"][-1]["worst_interval"].update(receiver_mbps=-1),
        lambda r: r["trials"][-1]["worst_interval"].update(start_s=1, end_s=1),
        lambda r: r["trials"][-1]["worst_interval"].update(end_s=1.2),
        lambda r: r["trials"][-1].update(sender_mbps=494),
        lambda r: r["trials"][-1].update(receiver_mbps=800),
        lambda r: r["trials"][-1].update(loss_percent=False),
    ],
)
def test_invalid_files_and_unsupported_claims_are_refused(damage):
    record = sample()
    damage(record)
    with pytest.raises(ValueError):
        read(record)


def test_rejects_corrupt_or_oversized_data_without_dispatching():
    raw = EXAMPLE.read_bytes()
    for data in (
        b"\xff",
        raw[:-3],
        raw + raw,
        b" " * (AV_MAX_BYTES + 1),
        b"[" * 25 + b"]" * 25,
        b'{"schema":"pint.av.result/1",' + raw[1:],
        raw.replace(b"edge", b"a" * 64 + b"\\u002e" + b"b" * 43),
    ):
        with pytest.raises(ValueError):
            parse_result(data)


def test_excessive_sender_rate_does_not_produce_an_improvement():
    a, b = sample(), sample()
    b["trials"][-1].update(sender_mbps=800, receiver_mbps=800)
    note, rows = table(a, b)
    assert "pacing" in note and all(not change for _, _, change in rows.values())


@pytest.mark.parametrize(
    "damage",
    [
        {"started_utc": None},
        {"started_utc": "bad"},
        {"port": True},
        {"client_ip": "host.invalid"},
        {"client_ip": 123},
        {"client_ip": {}},
        {"peer_ip": None},
        {"peer_ip": []},
        {"supervised_by": "client"},
    ],
)
def test_live_evidence_needs_consistent_metadata(damage):
    r = live_shape(sample())
    r["measurement"].update(damage)
    with pytest.raises(ValueError):
        read(r)
