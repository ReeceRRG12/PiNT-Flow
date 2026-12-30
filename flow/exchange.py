"""Versioned, file-only evidence exchange. Imported settings never start a job."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import unicodedata
import zipfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from .brand import NAME
from .latency import statistics
from .metrics import parse
from .model import Plan
from .network import ROAMED

_LIMIT = 16 << 20
_IDS = ("id", "experiment_id", "endpoint_id", "profile_revision", "group_id")
_UNITS = {"rate": "Mbps", "time": "s", "rtt": "ms", "transfer": "bytes"}
_COUNT = ("bytes", "packets", "lost_packets", "retransmits", "repetition")
_FIELDS = (
    "repetition",
    "direction",
    "role",
    "seconds",
    "bytes",
    "mbps",
    "retransmits",
    "packets",
    "lost_packets",
    "loss_percent",
    "jitter_ms",
)
_BOUNDARIES = (
    "start",
    "end",
    "start_utc",
    "end_utc",
    "omitted",
    "timing_source",
    "timing_uncertainty_ms",
)
_PHASES = ("idle", "measured", "warm-up", "cooldown", "recovery", "finalising", "setup")
_CONFIG = tuple(Plan.__dataclass_fields__)
_SENSITIVE = re.compile(
    r"(?:credential|passw|secret|pairing|private_key|token|invitation|^invite$|certificate)",
    re.I,
)
# Current invitations have no prefix. Early 0.4 builds used PF1.
_INVITATION = re.compile(r"(?:PF1\.)?[a-f0-9]{64}\.[A-Za-z0-9_-]{43}")


def _check(ok, field: str) -> None:
    if not ok:
        raise ValueError(f"Invalid or missing {field} in performance evidence.")


def _num(value, field, *, minimum=0, maximum=2**63 - 1, count=False):
    _check(
        type(value) in (int, float)
        and minimum <= value <= maximum
        and (not count or type(value) is int),
        field,
    )


def _timestamp(value):
    if value is None:
        return None
    _check(
        isinstance(value, str)
        and len(value) <= 40
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]+)?(?:Z|[+]00:00)",
            value,
        ),
        "UTC timestamp",
    )
    stamp = datetime.fromisoformat(value)
    _check(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0, "UTC timestamp")
    return stamp


def reject_invitations(*texts: str) -> None:
    if any(_INVITATION.search(text) for text in texts):
        raise ValueError("Remove private invitations from performance evidence.")


def _tree(value, depth=0):
    _check(depth <= 20, "nesting depth")
    if isinstance(value, dict):
        for key, child in value.items():
            _check(
                isinstance(key, str)
                and len(key) <= 128
                and not _SENSITIVE.search(key)
                and not _INVITATION.search(key)
                and key.casefold() != "raw",
                "field name",
            )
            key.encode("utf-8")
            _tree(child, depth + 1)
    elif isinstance(value, list):
        _check(len(value) <= 60000, "row count")
        for child in value:
            _tree(child, depth + 1)
    elif isinstance(value, str):
        _check(len(value) <= 65536 and "\x00" not in value, "text")
        reject_invitations(value)
        value.encode("utf-8")
    elif type(value) in (int, float):
        _check(-1e20 <= value <= 1e20, "finite number")
    else:
        _check(value is None or isinstance(value, bool), "JSON value")


def _metric(row: dict, interval: bool) -> None:
    _check(
        isinstance(row, dict) and row.get("direction") in ("upload", "download"), "direction"
    )
    _check(row.get("role") in ("receiver", "sender"), "metric role")
    for field in _COUNT + ("mbps", "seconds", "loss_percent", "jitter_ms"):
        if field in ("bytes", "seconds", "mbps") or row.get(field) is not None:
            _num(row.get(field), field, count=field in _COUNT)
    _check(
        row["seconds"] > 0
        and math.isclose(
            row["mbps"], 8 * row["bytes"] / 1e6 / row["seconds"], rel_tol=1e-6, abs_tol=1e-8
        ),
        "Mbps conversion",
    )
    if row.get("loss_percent") is not None:
        _check(row["loss_percent"] <= 100, "loss percentage")
    if row.get("lost_packets") is not None and row.get("packets") is not None:
        _check(row["lost_packets"] <= row["packets"], "lost packets")
    if interval:
        _check(isinstance(row.get("omitted"), bool), "omitted flag")
        _num(row.get("start"), "start", minimum=-86400)
        _num(row.get("end"), "end", minimum=-86400)
        _check(
            row["end"] > row["start"]
            and abs(row["end"] - row["start"] - row["seconds"]) <= 0.0011,
            "interval duration",
        )
        if "timing_source" in row or "timing_uncertainty_ms" in row:
            _check(
                row.get("timing_source") in ("client-start", "receiver-window"), "timing source"
            )
            _num(row.get("timing_uncertainty_ms"), "timing uncertainty")
        _check("start_utc" in row and "end_utc" in row, "interval anchors")
        a, b = _timestamp(row["start_utc"]), _timestamp(row["end_utc"])
        _check(
            (a is None and b is None)
            or (
                a is not None
                and b is not None
                and a < b
                and abs((b - a).total_seconds() - row["seconds"]) <= 0.0011
            ),
            "interval UTC order",
        )


def _config(cfg):
    _check(isinstance(cfg, dict) and set(cfg) <= set(_CONFIG), "configuration")
    for key, value in cfg.items():
        if key in ("host", "bind", "probe"):
            _check(isinstance(value, str) and len(value) <= 255, key)
        elif key == "protocol":
            _check(value in ("TCP", "UDP"), key)
        elif key == "direction":
            _check(value in ("upload", "download", "bidir", "sequential"), key)
        else:
            _num(
                value,
                key,
                minimum=-1 if key == "dscp" else 0,
                maximum=63 if key == "dscp" else 2**63 - 1,
                count=key not in ("rate", "interval"),
            )
    if set(cfg) == set(_CONFIG):
        # Imported scope names belong to their original host. A replay must
        # separately validate all addresses against the current machine.
        Plan(
            **{
                **cfg,
                "host": "127.0.0.1",
                "bind": "",
                "probe": "127.0.0.1" if cfg["probe"] else "",
            }
        ).validate()


def _latency(data):
    _check(isinstance(data, dict) and isinstance(data.get("samples", []), list), "latency")
    _check(
        isinstance(data.get("method", ""), str) and isinstance(data.get("stats", {}), dict),
        "probe metadata",
    )
    for key in ("source", "destination"):
        _check(data.get(key) is None or isinstance(data[key], str), key)
    if "interval_s" in data:
        _num(data["interval_s"], "probe interval")
    for sample in data.get("samples", []):
        _check(isinstance(sample, dict) and sample.get("phase") in _PHASES, "probe phase")
        _check(
            sample.get("status") in ("ok", "timeout", "below_resolution", "error"),
            "probe status",
        )
        _num(sample.get("time"), "probe time")
        if sample.get("interval_s") is not None:
            _num(sample["interval_s"], "probe interval")
        _check("rtt_ms" in sample, "RTT")
        _check((sample["status"] == "ok") == (sample["rtt_ms"] is not None), "probe response")
        if sample["rtt_ms"] is not None:
            _num(sample["rtt_ms"], "RTT")


def validate(r: dict) -> None:
    """Check the portable record. Raw attachments are separate local evidence."""
    _check(isinstance(r, dict) and r.get("schema") == "network.run/1", "schema")
    _tree({k: v for k, v in r.items() if k != "raw"})
    for key in _IDS:
        value = r.get(key)
        _check(isinstance(value, str) and str(UUID(value)) == value, key)
    _check(r.get("units") == _UNITS, "units")
    _check(r.get("role") in ("client", "server", "controller", "unknown"), "role")
    _check(r.get("source") in ("live", "simulated", "imported", "unknown"), "source")
    _check(
        r.get("outcome")
        in (
            "completed",
            "partial",
            "cancelled",
            "invalid",
            "failed",
            "stopped",
            "missing",
            "simulated",
        ),
        "outcome",
    )
    _check(isinstance(r.get("engine"), str), "engine version")
    _check(
        r["outcome"] != "simulated" or r["source"] == "simulated",
        "simulated source",
    )
    _check(isinstance(r.get("redacted", False), bool), "redaction flag")
    for key in ("app", "profile", "label", "notes", "host", "os", "beacon_code"):
        _check(key not in r or isinstance(r[key], str), key)
    _check(all(key in r for key in ("started", "ended", "elapsed")), "timing")
    start, end = _timestamp(r["started"]), _timestamp(r["ended"])
    if start and end:
        _check(start <= end, "time order")
    if r["elapsed"] is not None:
        _num(r["elapsed"], "elapsed")
    clock = r.get("clock")
    _check(
        isinstance(clock, dict)
        and isinstance(clock.get("method"), str)
        and {"offset_ms", "uncertainty_ms"} <= clock.keys(),
        "clock",
    )
    _num(clock.get("samples"), "clock sample count", count=True)
    if clock["offset_ms"] is not None:
        _num(clock["offset_ms"], "offset", minimum=-1e15)
    if clock["uncertainty_ms"] is not None:
        _num(clock["uncertainty_ms"], "uncertainty")
    _config(r.get("config"))
    for key in ("summaries", "intervals"):
        _check(isinstance(r.get(key), list), key)
        for row in r[key]:
            _metric(row, key == "intervals")
    _check(
        len(r["summaries"]) <= 100 and (r["outcome"] != "completed" or r["summaries"]),
        "summaries",
    )
    for key in ("path", "observed"):
        _check(key not in r or isinstance(r[key], dict), key)
    if r["engine"] == "PiNT Flow TCP/1":
        _check(r["config"].get("protocol") != "UDP", "native TCP protocol")
        # Failed and interrupted simulations have ordinary failure outcomes.
        if r.get("os") == "In memory" or r.get("path", {}).get("kind") == "Simulation":
            _check(r["source"] == "simulated", "simulated source")
    for key in ("legs", "phases", "warnings"):
        _check(
            isinstance(r.get(key, []), list)
            and all(isinstance(i, str if key == "warnings" else dict) for i in r.get(key, [])),
            key,
        )
    for item in r.get("phases", []):
        _check(item.get("name") in _PHASES, "phase name")
        _num(item.get("at"), "phase time")
    if "latency" in r:
        _latency(r["latency"])


# iPerf3 before 3.14 writes the first three once per connection. Every version writes the last
# one twice in a server's own report. Flow doesn't use them.
_REPEATED = {"sock_bufsize", "sndbuf_actual", "rcvbuf_actual", "target_bitrate"}


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        _check(key not in obj or key in _REPEATED, "duplicate JSON key")
        obj[key] = value
    return obj


def _stock(data, text, encoding):
    parsed = parse(data)
    start = data["start"]
    test = start["test_start"]
    digest = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    ids = {
        key: str(uuid5(NAMESPACE_URL, f"network.run/1/stock/{key}/{digest}")) for key in _IDS
    }
    clock = {"method": "unknown", "offset_ms": None, "uncertainty_ms": None, "samples": 0}
    timestamp = start.get("timestamp", {})
    _check(isinstance(timestamp, dict), "timestamp object")
    when = None
    for field, factor in (("timemillisecs", 1000), ("timesecs", 1)):
        if field in timestamp:
            _num(timestamp[field], field, maximum=253402300799 * factor)
            when = datetime.fromtimestamp(timestamp[field] / factor, UTC).isoformat()
            break
    cfg = {"protocol": parsed["protocol"], "direction": parsed["direction"]}
    for key, source in (
        ("duration", "duration"),
        ("streams", "num_streams"),
        ("warmup", "omit"),
        ("interval", "interval"),
    ):
        if source in test:
            cfg[key] = test[source]
    if cfg["protocol"] == "UDP" and "blksize" in test:
        cfg["payload"] = test["blksize"]
    for row in parsed["intervals"]:
        row.update(start_utc=None, end_utc=None)
    return {
        "schema": "network.run/1",
        **ids,
        # The AV v1 probe files predate an explicit source field. Their fixed
        # simulation marker survives a rename or a change of text encoding.
        "source": "simulated"
        if (
            data.get("simulated") is True
            or data.get("source") == "simulated"
            or start.get("cookie") == "simulated-session"
        )
        else "imported",
        "clock": clock,
        "role": "server" if "accepted_connection" in start else "client",
        "engine": start.get("version", "unknown"),
        "config": cfg,
        "units": _UNITS.copy(),
        "started": when,
        "ended": None,
        "elapsed": None,
        "summaries": parsed["summaries"],
        "intervals": parsed["intervals"],
        "observed": parsed["observed"],
        "outcome": "completed",
        "warnings": [
            *parsed["warnings"],
            "Stock iPerf3 import. Origin unverified. IDs refer to this file only.",
        ],
        "raw": [{"format": "json", "text": text, "encoding": encoding, "truncated": False}],
    }


def load(path: Path) -> dict:
    """Read a single bounded stock or application JSON document. Never dispatch imports."""
    path = Path(path)
    _check(path.is_file() and 0 < path.stat().st_size <= _LIMIT, "file size (limit 16 MiB)")
    with path.open("rb") as source:
        raw = source.read(_LIMIT + 1)
    _check(len(raw) <= _LIMIT, "file size")
    encoding = (
        "utf-16-le"
        if raw.startswith(b"\xff\xfe")
        else "utf-16-be"
        if raw.startswith(b"\xfe\xff")
        else "utf-8"
    )
    text = raw.decode(encoding)
    try:
        data = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_unique)
        _check(isinstance(data, dict), "report")
        if "schema" in data:
            data.pop("raw", None)
            validate(data)
            data["raw"] = []
        else:
            _tree(data)
            data = _stock(data, text, encoding)
            validate(data)
        return data
    except (RecursionError, OverflowError) as exc:
        raise ValueError("Invalid JSON nesting or numeric range.") from exc


def _select(obj, keys):
    return {key: obj[key] for key in keys if key in obj}


def _own_engine(name):
    return isinstance(name, str) and re.fullmatch(r"PiNT Flow TCP/[0-9]{1,3}", name)


def redacted(r: dict) -> dict:
    """A positive list only. No inherited text fields, host IDs, route details or raw logs."""
    validate(r)
    result = _select(r, ("schema", "source", "role", "outcome", "elapsed", "started", "ended"))
    result.update({key: str(uuid4()) for key in _IDS})
    result.update(
        redacted=True,
        # Flow's own engine identifies nobody, and it can't be compared with iPerf3.
        engine=r["engine"] if _own_engine(r.get("engine")) else "redacted",
        units=_UNITS.copy(),
        config={k: v for k, v in r["config"].items() if k not in ("host", "bind", "probe")},
        clock={
            "method": "redacted",
            **_select(r["clock"], ("samples", "offset_ms", "uncertainty_ms")),
        },
        summaries=[_select(row, _FIELDS) for row in r["summaries"]],
        intervals=[_select(row, _FIELDS + _BOUNDARIES) for row in r["intervals"]],
    )
    if ROAMED in r.get("warnings", []):
        # Fixed text. Without it, a comparison could not show that the client had roamed.
        result["warnings"] = [ROAMED]
    if "latency" in r:
        samples = [
            _select(item, ("phase", "rtt_ms", "time", "interval_s", "status"))
            for item in r["latency"].get("samples", [])
        ]
        method = r["latency"].get("method")
        result["latency"] = {
            "method": method if method in ("ICMP", "TCP connect") else "unknown",
            "samples": samples,
            "stats": statistics(samples),
        }
    return result


def _cell(value):
    if isinstance(value, str):
        probe = unicodedata.normalize("NFKC", value).lstrip(" \n\r\t\v\f\ufeff")
        if probe.startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\n", "\r")):
            return "'" + value
    return value


def _csv(r, intervals):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    common = ("id", "source", "outcome", "started") + (
        () if intervals else ("profile", "label", "notes", "engine")
    )
    fields = _FIELDS + (_BOUNDARIES if intervals else ())
    writer.writerow((*common, "protocol", *fields))
    prefix = [_cell(r.get(k)) for k in common] + [r["config"].get("protocol")]
    for row in r["intervals" if intervals else "summaries"]:
        writer.writerow(prefix + [_cell(row.get(k)) for k in fields])
    return out.getvalue().encode("utf-8-sig")


def _show(value):
    if value is None or value == "":
        return "Unknown"
    if isinstance(value, float):
        return f"{value:,.3f}"
    return escape(str(value))


def _table(headers, rows):
    heading = "".join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_show(v)}</td>" for v in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table>"


LIVE_NOTICE = "The record reports a live test. A file cannot verify its origin or endpoints."


def source_label(source):
    """Saved records carry a source claim, not proof of where the test ran."""
    return "Live as recorded" if source == "live" else (source or "unknown").title()


def _html(r):
    title = escape(NAME) + " | Network performance"
    cfg = r["config"]
    source = source_label(r["source"]).upper()
    tag = " · REDACTED" if r.get("redacted") else ""
    report = [
        f"""<!doctype html><html lang="en-GB"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>
*{{box-sizing:border-box}}
body{{font:15px/1.45 system-ui,sans-serif;color:#13243c;max-width:940px;padding:28px;margin:auto;overflow-wrap:anywhere}}
header{{border-top:4px solid #1762d1;padding-top:14px}}
h1{{font-size:1.65em;line-height:1.2;margin:.25em 0}}
h2{{font-size:1.15em;margin:1.35em 0 .5em;break-after:avoid}}
b{{color:#134d9b}}
table{{width:100%;border-collapse:collapse;font-size:.89em;font-variant-numeric:tabular-nums}}
th,td{{padding:7px;text-align:right;border-bottom:1px solid #b3c3d7}}
th{{background:#e6f1ff;color:#142f50}}
th:first-child,td:first-child{{text-align:left}}
tr,p{{break-inside:avoid}}
p{{margin:.6em 0;white-space:pre-wrap}}
small{{color:#475a70}}
@media(max-width:620px){{body{{padding:12px;font-size:13px}}th,td{{padding:3px}}}}
@page{{size:auto;margin:15mm}}
@media print{{body{{padding:0;font-size:10pt}}th,td{{padding:4pt}}}}
</style></head><body><header><b>{source}{tag} · {_show(r["outcome"]).upper()}</b>
<h1>{title}</h1><small>{_show(r["started"])} · {_show(r["id"])}</small></header>"""
    ]
    if r.get("profile") or r.get("label"):
        report.append(
            "<h2>" + " · ".join(_show(r[k]) for k in ("profile", "label") if r.get(k)) + "</h2>"
        )
    report.append(
        f"<p>{_show(cfg.get('protocol'))} · {_show(r['role'])} · {_show(r['engine'])}</p>"
    )
    if r["source"] == "live":
        report.append(f"<p>{LIVE_NOTICE}</p>")
    elif r["source"] in ("imported", "unknown"):
        report.append("<p>Origin unverified. This record may be simulated.</p>")
    if r.get("observed"):
        path = r["observed"]
        report.append(
            f"<p>Local {_show(path.get('source'))} · Peer {_show(path.get('destination'))}</p>"
        )
    report.append("<h2>Throughput by client direction</h2>")
    if r["summaries"]:
        tcp = cfg.get("protocol") == "TCP"
        report.append(
            _table(
                ("Direction", "Run", "Role", "Seconds", "Bytes", "Mbps")
                + (("TCP retransmits",) if tcp else ()),
                [
                    (
                        s["direction"],
                        s.get("repetition", 1),
                        s["role"],
                        s["seconds"],
                        s["bytes"],
                        s["mbps"],
                    )
                    + ((s.get("retransmits"),) if tcp else ())
                    for s in r["summaries"]
                ],
            )
        )
        report.append(
            "<p><small>Receiver rates use measured bytes. Sender rates are estimates. TCP retransmissions are sender counters.</small></p>"
        )
    else:
        report.append("<p>No summary available.</p>")
    if cfg.get("protocol") == "UDP":
        report.append("<h2>UDP receiver observations</h2>")
        rows = [
            (
                s["direction"],
                s.get("repetition", 1),
                s.get("packets"),
                s.get("lost_packets"),
                s.get("loss_percent"),
                s.get("jitter_ms"),
            )
            for s in r["summaries"]
            if s["role"] == "receiver"
        ]
        report.append(
            _table(("Direction", "Run", "Packets", "Lost", "Loss (%)", "Jitter (ms)"), rows)
            if rows
            else "<p>No receiver counters.</p>"
        )
    if r.get("latency", {}).get("samples"):
        latency = r["latency"]
        stats = statistics(latency["samples"])
        report.append(f"<h2>Round-trip time · {_show(latency.get('method'))}</h2>")
        report.append(
            _table(
                ("Phase", "Replies", "Median (ms)", "p95 (ms)", "p99 (ms)", "Timeouts (%)"),
                [
                    (
                        phase,
                        stats[phase]["count"],
                        stats[phase]["median"],
                        stats[phase]["p95"],
                        stats[phase]["p99"],
                        stats[phase]["timeout_rate"],
                    )
                    for phase in ("idle", "measured", "recovery")
                ],
            )
        )
        report.append(f"<p>Loaded minus idle median (ms) · {_show(stats['delta_ms'])}</p>")
        if any(stats[p]["sparse"] for p in ("idle", "measured", "recovery")):
            report.append(
                "<p>Fewer than 100 replies in one or more phases. Interpret tail percentiles with care.</p>"
            )
    settings = {
        "duration": "Measured seconds",
        "warmup": "Warm-up seconds",
        "streams": "Parallel streams",
        "rate": "Target Mbps per direction",
        "repetitions": "Repetitions",
        "interval": "Reporting seconds",
    }
    if cfg.get("protocol") == "UDP":
        settings["payload"] = "Payload bytes"
    if cfg.get("dscp", -1) >= 0:
        settings["dscp"] = "Requested DSCP"
    details = []
    for key, label in settings.items():
        if key not in cfg:
            continue
        if key == "rate" and cfg[key] == 0 and cfg.get("protocol") == "TCP":
            details.append("Uncapped TCP")
        else:
            details.append(f"{label} {_show(cfg[key])}")
    report.append("<h2>Test conditions</h2><p>" + (" · ".join(details) or "Unknown") + "</p>")
    for title, values in (
        ("Operator notes", [r.get("notes")]),
        ("Warnings", r.get("warnings", [])),
    ):
        if any(values):
            report.append(f"<h2>{title}</h2>" + "".join(f"<p>{_show(s)}</p>" for s in values))
    return ("".join(report) + "</body></html>").encode()


def _capture(raw):
    _check(isinstance(raw, list) and 0 < len(raw) <= 20, "raw capture")
    files = []
    for i, item in enumerate(raw, 1):
        _check(
            isinstance(item, dict)
            and item.get("format") in ("json", "ndjson")
            and item.get("truncated") is False
            and isinstance(item.get("text"), str)
            and item["text"].strip(),
            "complete raw capture",
        )
        encoding = item.get("encoding", "utf-8")
        _check(encoding in ("utf-8", "utf-16-le", "utf-16-be"), "raw encoding")
        text = item["text"].removeprefix("\ufeff")
        if item["format"] == "json":
            obj = json.loads(text)
            _check(
                isinstance(obj, dict) and ("start" in obj or "error" in obj), "raw iPerf3 JSON"
            )
        else:
            for line in text.splitlines():
                if line.strip():
                    event = json.loads(line)
                    _check(isinstance(event, dict) and "event" in event, "raw iPerf3 NDJSON")
        files.append((f"leg-{i:02d}.{item['format']}", item["text"].encode(encoding)))
    if len(files) == 1:
        return files[0][1]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files:
            archive.writestr(name, payload)
    return out.getvalue()


def export(r: dict, path: Path, kind: str, redact: bool = False) -> None:
    """Replace the selected file atomically, preserving any previous contents on failure."""
    if redact and kind == "raw":
        raise ValueError("Raw data cannot be redacted. Choose a report instead.")
    if redact:
        r = redacted(r)
    else:
        validate(r)
    if kind == "json":
        body = {k: v for k, v in r.items() if k != "raw"}
        payload = json.dumps(
            body, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        _check(len(payload) <= _LIMIT, "export size (limit 16 MiB)")
    elif kind in ("summary", "intervals"):
        payload = _csv(r, kind == "intervals")
    elif kind == "html":
        payload = _html(r)
    elif kind == "raw":
        payload = _capture(r.get("raw"))
    else:
        raise ValueError("Unknown export format.")
    path = Path(path)
    target = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with target:
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        os.replace(target.name, path)
    finally:
        Path(target.name).unlink(missing_ok=True)
