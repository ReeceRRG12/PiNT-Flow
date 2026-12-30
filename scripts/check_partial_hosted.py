"""Repeat the dropped-client group test and explain any lost result. For a disposable GitHub runner only."""

import json
import os
import select
import ssl
import sys
import threading
import time
import traceback
from collections import Counter, deque
from pathlib import Path

from flow import control, transport
from flow.engine import discover
from flow.pilot import lab, wait_for

BEGAN = time.monotonic()
LOG = deque(maxlen=400)


def note(kind, **details):
    LOG.append(
        {
            "at": round(time.monotonic() - BEGAN, 4),
            "thread": threading.current_thread().name,
            "kind": kind,
            **details,
        }
    )


def where():
    return [f"{f.name}:{f.lineno}" for f in traceback.extract_stack(limit=9)[:-2]]


def transfer(self, deadline, send=None):
    """Channel._transfer with the reason that it normally hides."""
    action = "recv" if send is None else "send"
    while True:
        if time.monotonic() >= deadline:
            note("timeout", channel=id(self), action=action, where=where())
            raise TimeoutError("Control channel timed out")
        try:
            with self._io:
                return self._sock.recv(65536) if send is None else self._sock.send(send)
        except ssl.SSLWantReadError:
            read = True
        except ssl.SSLWantWriteError:
            read = False
        except OSError as exc:
            note(
                "broken", channel=id(self), action=action, error=repr(exc)[:300], where=where()
            )
            raise ConnectionError("Control channel closed") from None
        try:
            select.select(
                [self._sock] if read else [],
                [] if read else [self._sock],
                [],
                max(0, deadline - time.monotonic()),
            )
        except (ValueError, OSError) as exc:
            note(
                "select", channel=id(self), action=action, error=repr(exc)[:300], where=where()
            )
            raise ConnectionError("Control channel closed") from None


def watch():
    transport.Channel._transfer = transfer
    close, accept = transport.Channel.close, control.Controller._accept

    def closing(self):
        note("close", channel=id(self), where=where())
        close(self)

    def accepting(self, p, r):
        try:
            accept(self, p, r)
        except Exception as exc:
            note(
                "refused",
                client=p.info["name"],
                error=repr(exc)[:300],
                outcome=r.get("outcome"),
            )
            raise

    transport.Channel.close, control.Controller._accept = closing, accepting


def attempt(engine):
    LOG.clear()
    began = time.monotonic()
    with lab(engine, 2) as (c, eps, plan):
        c.start(plan, [e.store.endpoint for e in eps[1:]], 100, "pilot", "test")
        one, two = eps[1:]
        wait_for(lambda: one.progress == "measured", 10)
        measured = time.monotonic()
        note("drop", channel=id(one.channel))
        one.channel.close()
        c.job.join(16)
        ended = time.monotonic()
        missing = c.report.get("missing", [])
        if c.status == "Partial" and missing == [one.store.endpoint]:
            return "expected"
        held = two.result or {}
        # Give a late result the chance to show itself before the lab closes.
        two.thread.join(6)
        late = two.result or {}
        report = {
            "status": c.status,
            "missing": len(missing),
            "setup_s": round(measured - began, 2),
            "job_after_drop_s": round(ended - measured, 2),
            "warnings": c.warnings[:],
            "members": [
                {k: p.info.get(k) for k in ("name", "state", "progress")} for p in c.active
            ],
            "endpoints": [
                {
                    "name": e.name,
                    "status": e.status,
                    "progress": e.progress,
                    "channel": id(e.channel),
                }
                for e in eps
            ],
            "second_had_result_then": held.get("outcome"),
            "second_result_later": late.get("outcome"),
            "second_warnings": late.get("warnings"),
            "phases": late.get("phases"),
            "events": list(LOG)[-60:],
        }
        print("FAILED " + json.dumps(report, default=str), flush=True)
        return "lost"


def main():
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("GitHub-hosted runner only")
    engine = discover(str(Path(sys.argv[1]).resolve()))
    end = time.monotonic() + float(sys.argv[2])
    watch()
    tally, slowest = Counter(), 0.0
    while time.monotonic() < end:
        began = time.monotonic()
        try:
            tally[attempt(engine)] += 1
        except Exception as exc:
            tally[f"error: {type(exc).__name__}"] += 1
            print("ERROR " + repr(exc)[:400], flush=True)
            traceback.print_exc()
        slowest = max(slowest, time.monotonic() - began)
    print("TALLY " + json.dumps({"counts": tally, "slowest_s": round(slowest, 2)}), flush=True)


if __name__ == "__main__":
    main()
