"""No discovery, sockets, timers that sleep or processes. V1 examples are portable."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator

from flow.av import SCENARIOS, Settings, example_settings, preview, report, session, simulate
from flow.av.evidence import assess
from flow.av.fixtures import ENGINE, capture
from flow.av.plan import CATALOGUE, FIXTURES, LIMITS, trial_arguments
from flow.model import Plan
from flow.runner import arguments

KIT = Path(__file__).parents[1] / "flow" / "av" / "v1"
SCHEMA = json.loads((KIT / "result.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)


def play(key="healthy", **changes):
    settings = replace(example_settings(key), **changes)
    result = simulate(settings, key, approved=True)
    VALIDATOR.validate(json.loads(json.dumps(result, allow_nan=False)))
    return result


@pytest.mark.parametrize("key", SCENARIOS)
def test_portable_outcomes(key):
    result = play(key)
    expected = FIXTURES["cases"][key]["expected"]
    assert {k: result[k] for k in expected} == expected
    assert result["load_s"] == sum(t["observed_s"] for t in result["trials"])
    text = report(result)
    for word in ("Simulated", "multicast", "codec", "queue", "picture quality"):
        assert word in text
    if result["highest_clean_mbps"]:
        last = result["trials"][-1]
        assert last["phase"] == "confirm" and last["status"] == "clean"
        assert last["duration_s"] == last["observed_s"] == 30
        assert result["confirmed_payload_mbps"] <= result["highest_clean_mbps"]
    else:
        assert not result["eligible_profiles"] and result["fixed_range_mbps"] is None


def test_search_stops_at_first_bad_rate_and_confirms_best():
    result = play("edge")
    trials = result["trials"]
    assert [t["requested_mbps"] for t in trials] == [
        100,
        200,
        300,
        400,
        500,
        600,
        700,
        700,
        600,
    ]
    assert [t["phase"] for t in trials[-3:]] == ["probe", "repeat", "confirm"]
    assert result["fixed_range_mbps"] == [200, 485]
    assert result["eligible_profiles"] == ["adaptive-1080p60"]
    assert result["headroom_percent"] == 30
    assert not result["ceiling_reached_cleanly"]


def test_exact_ceiling_is_a_lower_bound():
    result = play("ceiling")
    assert result["highest_clean_mbps"] == 735 and result["ceiling_reached_cleanly"]
    assert "path limit was not established" in report(result)
    # Whole datagrams deliver just under 735 Mbps. Never round up the budget.
    assert result["confirmed_payload_mbps"] == pytest.approx(734.99904, abs=0.000001)
    assert result["recommended_mbps"] == 594
    assert Settings(mode="search", ceiling_mbps=40).rates() == [40]
    assert Settings(mode="search", ceiling_mbps=200).rates() == [100, 200]


def test_short_loss_does_not_disappear():
    trial, repeat = play("burst")["trials"]
    assert trial["status"] == repeat["status"] == "borderline"
    assert trial["loss_percent"] > 0 and round(trial["loss_percent"], 2) == 0
    assert trial["worst_interval"]["start_s"] == 2
    assert round(trial["worst_interval"]["loss_percent"], 2) == 0.01
    assert trial["lost_packets"] == trial["worst_interval"]["lost_packets"] == 5
    assert trial["receiver_mbps"] < trial["sender_mbps"] < trial["requested_mbps"]


@pytest.mark.parametrize("local", ["encoder", "decoder"])
def test_receiver_guard_and_missing_data_end_early(local):
    for example, outcome in [
        ("sustained", "stopped"),
        ("missing", "inconclusive"),
        ("cancel", "cancelled"),
    ]:
        result = play(example, local=local, mode="search")
        assert result["outcome"] == outcome and result["load_s"] == 2
        (trial,) = result["trials"]
        assert trial["receiver_mbps"] is None and trial["loss_percent"] is None
        if example == "sustained":
            assert trial["worst_interval"]["loss_percent"] >= 1
        assert result["recommended_mbps"] is None


@pytest.mark.parametrize(
    "sender,shown", [(None, "unavailable"), (0, "0 Mbps"), (9.75, "9.75 Mbps")]
)
def test_trial_rates_keep_units_without_receiver_data(sender, shown):
    result = play("missing")
    (trial,) = result["trials"]
    trial["sender_mbps"] = sender
    assert trial["receiver_mbps"] is None
    text = report(result)
    assert "requested / sender / receiver (Mbps)" in text
    assert f"{trial['requested_mbps']} Mbps / {shown} / unavailable" in text
    assert "unavailable Mbps" not in text


def test_sender_shortfall_is_not_a_path_failure():
    (trial,) = play("sender")["trials"]
    assert trial["status"] == "inconclusive" and "Sender" in trial["reason"]
    assert trial["sender_mbps"] == pytest.approx(425, abs=0.002)
    assert trial["receiver_mbps"] == trial["sender_mbps"]


def test_documented_and_custom_settings_are_distinct():
    assert CATALOGUE["pair"]["fixed_4k60_min_mbps"] == 350
    assert Settings(profile="adaptive-uhd30").target == 517
    assert Settings(profile="adaptive-dci60").target == 782
    assert Settings(profile="variable").target == 750
    result = play(profile="adaptive-uhd60")
    assert result["highest_clean_mbps"] == 936
    assert result["eligible_profiles"] == [
        "adaptive-1080p60",
        "adaptive-uhd30",
        "adaptive-uhd60",
        "variable",
    ]
    assert result["profile_verdict"] == "fits"
    result = play(profile="fixed", bitrate_mbps=950)
    assert result["profile_verdict"] == "insufficient_headroom"
    assert result["highest_clean_mbps"] == 940 and result["recommended_mbps"] < 950
    result = play(profile="fixed", bitrate_mbps=200, ceiling_mbps=100)
    assert result["recommended_mbps"] is None and result["fixed_range_mbps"] is None
    assert "below the 200" in report(result)
    result = play(profile="custom", bitrate_mbps=750)
    assert not result["eligible_profiles"] and result["fixed_range_mbps"] is None
    assert "NVX" not in report(result) and "1080" not in report(result)


@pytest.mark.parametrize(
    "local,reverse,download",
    [
        ("encoder", False, False),
        ("decoder", False, True),
        ("encoder", True, True),
        ("decoder", True, False),
    ],
)
def test_single_stream_command_and_direction(local, reverse, download):
    settings = Settings(local=local, reverse=reverse)
    args = trial_arguments(settings, 500, 5, ENGINE, "192.0.2.2")
    assert ("-R" in args) == download and ("--get-server-output" in args) != download
    assert {"-4", "-u", "--json-stream", "--forceflush"} <= set(args)
    assert not {"-P", "--bidir", "-O"} & set(args)
    for flag, value in {
        "-t": "5",
        "-b": "500000000",
        "-l": "1200",
        "-i": "1",
        "--pacing-timer": "1000",
    }.items():
        assert args[args.index(flag) + 1] == value
    result = play(local=local, reverse=reverse)
    assert result["iperf_direction"] == ("download" if download else "upload")
    assert result["direction"] == ("decoder_to_encoder" if reverse else "encoder_to_decoder")
    if reverse:
        assert result["profile_verdict"] == "reverse_only"
        assert result["recommended_mbps"] is None and not result["eligible_profiles"]
    else:
        assert result["recommended_mbps"] == 404


def test_ordinary_tcp_is_unchanged():
    args = arguments(Plan(host="192.0.2.2"), ENGINE, "192.0.2.2")
    assert args == [
        "iperf3",
        "-c",
        "192.0.2.2",
        "-p",
        "5201",
        "-t",
        "3",
        "-i",
        "1",
        "-b",
        "20000000",
        "--connect-timeout",
        "5000",
        "--json-stream",
        "--forceflush",
    ]


@pytest.mark.parametrize(
    "settings",
    [
        Settings(profile="fixed", bitrate_mbps=199),
        Settings(profile="fixed", bitrate_mbps=951),
        Settings(profile="fixed"),
        Settings(profile="custom", bitrate_mbps=0),
        Settings(profile="custom", bitrate_mbps=True),
        Settings(bitrate_mbps=400),
        Settings(profile="estimate"),
        Settings(mode="unlimited"),
        Settings(ceiling_mbps=941),
        Settings(ceiling_mbps=0),
        Settings(ceiling_mbps=1.5),
        Settings(reverse=1),
        Settings(local="either"),
    ],
)
def test_refuse_unsafe_settings(settings):
    with pytest.raises(ValueError):
        simulate(settings, approved=True)


def test_preview_and_approval():
    settings = Settings(mode="search", local="decoder")
    for word in ("encoder → decoder", "-R", "100 to 940 Mbps", "994.8 Mbps", "175 s", "240 s"):
        assert word in preview(settings)
    for approval in (False, 1, "yes", None):
        with pytest.raises(ValueError, match="maintenance"):
            simulate(settings, approved=approval)
    for rate, seconds in ((941, 5), (101, 5), (0, 5), (940, 31)):
        with pytest.raises(ValueError):
            trial_arguments(settings, rate, seconds, ENGINE, "192.0.2.1")
    with pytest.raises(ValueError, match="--pacing-timer"):
        trial_arguments(
            settings,
            940,
            30,
            replace(ENGINE, flags=ENGINE.flags - {"--pacing-timer"}),
            "192.0.2.1",
        )


def test_cancel_prevents_confirmation_and_further_probes():
    stop = Event()

    def progress(message):
        if "200 Mbps" in message:
            stop.set()

    result = simulate(Settings(mode="search"), approved=True, cancel=stop, progress=progress)
    assert result["outcome"] == "cancelled" and result["highest_clean_probe_mbps"] == 100
    assert result["load_s"] == 5 and result["highest_clean_mbps"] is None
    assert result["recommended_mbps"] is None
    assert not simulate(Settings(), approved=True, cancel=stop)["trials"]


def test_deadlines_are_hard_limits(monkeypatch):
    monkeypatch.setitem(LIMITS, "max_load_s", 34)
    result = play()
    assert result["outcome"] == "stopped" and result["load_s"] == 5
    clock = Mock(monotonic=Mock(side_effect=[10, 11, 251, 251]))
    monkeypatch.setattr(session, "time", clock)
    result = play()
    assert result["outcome"] == "stopped" and not result["load_s"]


@pytest.mark.parametrize(
    "fault",
    [
        "peer",
        "id",
        "sender",
        "receiver",
        "legacy",
        "role",
        "jitter",
        "gap",
        "negative",
        "wrong_plan",
        "bytes",
        "packets",
        "time",
    ],
)
def test_incomplete_or_contradictory_evidence(fault):
    data = capture(Settings(), 500, 5, {})
    peer = data["server_output_json"]
    end = data["end"]
    first = peer["intervals"][0]["sum"]
    if fault == "peer":
        data["intervals"] = data.pop("server_output_json")["intervals"]
    elif fault == "id":
        peer["start"]["cookie"] = "foreign-test"
    elif fault == "sender":
        del end["sum_sent"]
    elif fault == "receiver":
        del end["sum_received"]
    elif fault == "legacy":
        end["sum"] = end.pop("sum_received")
    elif fault == "role":
        end["sum_received"]["sender"] = True
    elif fault == "jitter":
        del first["jitter_ms"]
    elif fault == "gap":
        peer["intervals"].pop(2)
    elif fault == "negative":
        first["lost_packets"] = -1
    elif fault == "wrong_plan":
        data["start"]["test_start"]["num_streams"] = 2
    elif fault == "bytes":
        end["sum_received"]["bytes"] += 1200
    elif fault == "packets":
        end["sum_sent"]["packets"] += 1
    elif fault == "time":
        end["sum_sent"]["seconds"] = 4
    trial = assess(data, "upload", "probe", 500, 5)
    assert trial["status"] == "inconclusive"


def test_jitter_and_interval_floor():
    data = capture(Settings(), 500, 5, {})
    rows = data["server_output_json"]["intervals"]
    rows[2]["sum"]["jitter_ms"] = 1.5
    trial = assess(data, "upload", "probe", 500, 5)
    assert trial["status"] == "borderline" and trial["worst_interval"]["start_s"] == 2
    rows[2]["sum"]["jitter_ms"] = 2.1
    assert assess(data, "upload", "probe", 500, 5)["status"] == "failed"
    rows[2]["sum"]["jitter_ms"] = 0.1
    rows[1]["sum"]["bytes"] -= 5_000_000
    rows[3]["sum"]["bytes"] += 5_000_000
    assert assess(data, "upload", "probe", 500, 5)["status"] == "failed"


def test_a_clean_repeat_cannot_erase_a_bad_confirmation(monkeypatch):
    def intermittent(settings, rate, duration, case):
        if rate == 300 and duration == 30 and not seen:
            seen.append(rate)
            case = {"loss_by_second": {"20": 0.08}}
        return capture(settings, rate, duration, case)

    seen = []
    monkeypatch.setattr(session, "capture", intermittent)
    result = play(mode="search", ceiling_mbps=300)
    assert result["highest_clean_probe_mbps"] == 300
    assert result["highest_clean_mbps"] == 200
    assert [(t["phase"], t["status"], t["duration_s"]) for t in result["trials"][-3:]] == [
        ("confirm", "borderline", 30),
        ("repeat", "clean", 30),
        ("confirm", "clean", 30),
    ]


def test_stored_examples_and_schema_match_the_implementation():
    Draft202012Validator.check_schema(SCHEMA)
    folder = KIT / "examples"
    for key, rate in [("burst", 500), ("ceiling", 735)]:
        data = json.loads((folder / f"{key}-probe.json").read_text(encoding="utf-8"))
        settings = example_settings(key)
        assert data == capture(settings, rate, 5, FIXTURES["cases"][key])
        trial = assess(data, settings.iperf_direction, "probe", rate, 5)
        assert trial == next(t for t in play(key)["trials"] if t["requested_mbps"] == rate)
    result = play("edge")
    assert result == json.loads((folder / "edge-result.json").read_text(encoding="utf-8"))
    assert report(result) + "\n" == (folder / "commissioning.txt").read_text(encoding="utf-8")
    assert not VALIDATOR.is_valid(result | {"source": "live"})
    assert not VALIDATOR.is_valid(result | {"direction": "decoder_to_encoder"})


@pytest.mark.parametrize("consent", ["no", "SIMULATE"])
def test_terminal_example_previews_before_start(monkeypatch, capsys, consent):
    from flow.av import __main__

    monkeypatch.setattr("sys.argv", ["flow.av", "edge"])

    def approve(prompt):
        text = capsys.readouterr().out
        assert "940 Mbps" in text and "30 s" in text and "encoder → decoder" in text
        assert "maintenance window" in prompt
        return consent

    monkeypatch.setattr("builtins.input", approve)
    monkeypatch.setattr(
        __main__, "simulate", lambda *a, **kw: simulate(*a, **(kw | {"tick": 0}))
    )
    __main__.main()
    text = capsys.readouterr().out
    if consent == "SIMULATE":
        assert report(play("edge")) in text
    else:
        assert "No simulation started." in text


def test_feedback_break_preserves_observed_intervals(monkeypatch):
    def interrupted(settings, rate, duration, case):
        data = capture(settings, rate, duration, case)
        del data["server_output_json"]["intervals"][2]["sum"]["lost_packets"]
        return data

    monkeypatch.setattr(session, "capture", interrupted)
    result = play()
    assert result["outcome"] == "inconclusive" and result["load_s"] == 3
    (trial,) = result["trials"]
    assert trial["worst_interval"]["end_s"] <= 2
    assert trial["sender_mbps"] is None and result["recommended_mbps"] is None


def test_v1_rejects_unsupported_settings_and_false_clean_claims():
    result = play()
    profile_enum = SCHEMA["properties"]["settings"]["properties"]["profile"]["enum"]
    assert set(profile_enum) == set(CATALOGUE["profiles"])
    for fields in [
        {"reverse": True},
        {"profile": "fixed", "bitrate_mbps": 150},
        {"profile": "unknown"},
    ]:
        assert not VALIDATOR.is_valid(result | {"settings": result["settings"] | fields})
    assert not VALIDATOR.is_valid(result | {"trials": result["trials"][:-1]})
    result["trials"][-1]["loss_percent"] = 1
    assert not VALIDATOR.is_valid(result)


@pytest.mark.parametrize("local", ["encoder", "decoder"])
def test_no_delivery_is_not_hidden_by_an_earlier_clean_interval(monkeypatch, local):
    def stopped(*args):
        data = capture(*args)
        receiver = data.get("server_output_json", data)
        for interval in receiver["intervals"][1:3]:
            interval["sum"].update(
                bytes=0, packets=0, lost_packets=0, lost_percent=0, jitter_ms=0
            )
        return data

    monkeypatch.setattr(session, "capture", stopped)
    result = play(local=local)
    assert result["outcome"] == "stopped" and result["load_s"] == 3
    (trial,) = result["trials"]
    worst = trial["worst_interval"]
    assert worst["start_s"] == 1 and worst["receiver_mbps"] == 0
    assert worst["loss_percent"] is None
    assert "Worst 1 to 2 s · 0 Mbps" in report(result)
    assert "No delivery." in report(result)
    assert result["recommended_mbps"] is None
