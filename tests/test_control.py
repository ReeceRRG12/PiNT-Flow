import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import replace
from uuid import uuid4

import pytest

from flow.control import Controller, Endpoint
from flow.engine import discover
from flow.pilot import LOOP, free_ports, lab, wait_for
from flow.storage import Store


@pytest.fixture
def engine(live_io):
    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    return discover(path)


def start(c, eps, p):
    c.start(p, [e.store.endpoint for e in eps[1:]], 100, "pilot", "test")


def test_policy_busy_expiry(engine):
    with lab(engine) as (c, eps, p):
        client = eps[1]
        with pytest.raises(ValueError):
            client._dispatch({"action": "shell", "args": "invalid"})
        with pytest.raises(ValueError):
            client._dispatch({"action": "prepare", "plan": {"extra": 1}, "group": str(uuid4())})
        start(c, eps, replace(p, host="127.0.0.2"))
        c.job.join(6)
        assert c.status == "Failed" and not eps[0].listeners
        with socket.socket() as busy:
            busy.bind((LOOP, p.port + 1))
            busy.listen()
            start(c, eps, p)
            c.job.join(7)
            assert c.status == "Failed" and not eps[0].listeners
        c.revoke(client.store.endpoint)
        with pytest.raises(ValueError):
            start(c, eps, p)
        wait_for(lambda: client.closed.is_set())
        c.expires = time.monotonic()
        wait_for(lambda: c.status == "Expired")


@pytest.mark.parametrize("n", [2, 4])
def test_barrier(engine, n):
    with lab(engine, n, "upload" if n == 2 else "download") as (c, eps, p):
        start(c, eps, p)
        c.job.join(16)
        assert c.status == "Completed" and len(c.records) == n, c.report
        assert not eps[0].listeners
        assert len({r["config"]["port"] for r in c.records.values()}) == n
        assert all(r["clock"]["samples"] == 5 for r in c.records.values())
        assert all(
            r["intervals"] and r["intervals"][0]["role"] == "receiver"
            for r in c.records.values()
        )
        assert len(c.store.list_runs()) == n
        c.recover(eps[1].store.endpoint)
        assert len(c.store.list_runs()) == n
        assert (
            c.report["directions"][p.direction]["mbps"]
            or c.report["directions"][p.direction]["reason"]
        )


def test_partial_reconnect(engine):
    with lab(engine, 2) as (c, eps, p):
        start(c, eps, p)
        one = eps[1]
        wait_for(lambda: one.progress == "measured", 10)
        one.channel.close()
        c.job.join(16)
        assert c.status == "Partial", c.warnings
        assert c.report["missing"] == [one.store.endpoint], c.warnings
        wait_for(lambda: len(one.store.list_runs()) == 1, 6)
        again = Endpoint(engine, one.store, "Station 1", "AP-A", p, slots=2)
        try:
            again.connect(LOOP, c.port, c.invite())
            key = one.store.endpoint
            wait_for(lambda: c.members[key].info["state"] == "Pending")
            c.approve(key)
            stored = one.store.read(one.store.list_runs()[0]["id"])
            with pytest.raises(ValueError, match="Clock"):
                c._accept(
                    c.members[key],
                    {**stored, "raw": [], "clock": {**stored["clock"], "offset_ms": 4321}},
                )
            with pytest.raises(ValueError, match="settings"):
                c._accept(
                    c.members[key],
                    {**stored, "raw": [], "config": {**stored["config"], "port": 1}},
                )
            c.recover(key)
            assert c.status == "Completed"
            assert not c.report["missing"] and len(c.records) == 2
            assert len(one.store.list_runs()) == 1
        finally:
            again.close()


def test_group_stop(engine):
    with lab(engine, 2, "upload", 5) as (c, eps, p):
        start(c, eps, p)
        wait_for(lambda: eps[1].progress == "measured", 10)
        c.cancel()
        c.job.join(8)
        assert c.status == "Stopped" and not eps[0].listeners
        for endpoint in eps[1:]:
            endpoint.thread.join(4)
            assert endpoint.result["outcome"] == "cancelled"


@pytest.mark.skipif(os.name != "posix", reason="Headless CLI targets Linux")
def test_cli_managed(engine, tmp_path):
    c = Controller(LOOP, 0, Store(tmp_path / "c"))
    instance = "flow-" + uuid4().hex[:12]
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "flow.cli",
            "--json",
            "join",
            "--controller",
            LOOP,
            "--control-port",
            str(c.port),
            "--bind",
            LOOP,
            "--port",
            str(free_ports(4)),
            "--instance",
            instance,
            "--engine",
            engine.path,
            "--ticket-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "FLOW_HOME": str(tmp_path / "host")},
    )
    try:
        invitation = c.invite()
        proc.stdin.write(invitation + "\n")
        proc.stdin.close()
        wait_for(lambda: bool(c.peers()), 8)
        p = c.peers()[0]
        c.approve(p["id"])

        def request(action):
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-m",
                        "flow.cli",
                        "--json",
                        "server",
                        action,
                        "--instance",
                        instance,
                    ]
                )
            )

        assert request("status")["state"] == "Ready"
        assert not request("stop")["running"]
        assert proc.wait(timeout=5) == 0
        assert invitation not in proc.stdout.read() + proc.stderr.read()
    finally:
        c.close()
        if proc.poll() is None:
            proc.terminate()
            proc.wait(5)
