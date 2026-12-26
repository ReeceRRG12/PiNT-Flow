"""Version 1 control plane. No discovery, command strings or remote paths."""

import threading
import time
from dataclasses import replace
from uuid import NAMESPACE_URL, uuid4, uuid5

import psutil

from .aggregate import aggregate
from .endpoint import FIELDS, PROTOCOL, limits, uid
from .endpoint import Endpoint as Endpoint
from .exchange import reject_invitations, validate
from .network import ROAMED
from .transport import Gate

# Seconds between arming the clients and their shared start.
LEAD = 2
# Seconds that a stopped client gets to hand over its result. It may have to wait for a route
# command, iPerf3, a latency probe and a busy archive, one after another.
STOPPING = 8
STATES = {"completed": "Completed", "cancelled": "Stopped"}


class Peer:
    def __init__(self, ch):
        self.ch = ch
        self.lock = threading.Lock()
        info = ch.receive(5, limit=8192)
        self.id = uid(info["id"])
        if info["protocol"] != PROTOCOL or info["role"] not in ("client", "server"):
            raise ValueError("Unsupported peer")
        for k in (
            "code",
            "name",
            "label",
            "role",
            "os",
            "interface",
            "kind",
            "engine",
            "version",
        ):
            if not isinstance(info[k], str) or len(info[k]) > 256:
                raise ValueError("Invalid metadata")
        if not info["code"].isdigit() or len(info["code"]) != 6:
            raise ValueError("Missing verification code")
        self.info = {
            **info,
            "state": "Pending",
            "address": ch.address,
            "uncertainty_ms": None,
            "progress": "",
        }
        self.expires = time.monotonic() + 120
        self.approved = False

    def call(self, action, **kw):
        with self.lock:
            try:
                self.ch.send(dict(action=action, **kw))
                answer = self.ch.receive(8 if action == "prepare" else 4)
            except (OSError, ValueError):
                self.info["state"] = "Missing"
                self.ch.close()
                raise ConnectionError(f"{self.info['name']} disconnected") from None
            if "error" in answer:
                raise ValueError(f"{self.info['name']} declined. {answer['error']}")
            return answer

    def sync(self):
        samples = []
        for _ in range(5):
            wall = time.time()
            start = time.monotonic()
            remote = self.call("ping")["wall"]
            rtt = time.monotonic() - start
            samples.append((rtt * 500, (remote - wall - rtt / 2) * 1000))
        uncertainty, offset = min(samples)
        self.info["uncertainty_ms"] = uncertainty
        self.clock = dict(
            method="minimum-rtt", samples=5, offset_ms=offset, uncertainty_ms=uncertainty
        )
        if uncertainty > 500:
            raise ValueError("Excess clock uncertainty")
        if abs(offset) >= 86_400_000:
            raise ValueError(
                f"The clocks on {self.info['name']} and this computer are more than a day apart. "
                "Check the date and time on both."
            )


class Controller:
    def __init__(self, bind, port, store, ttl=3600):
        self.store = store
        self.members = {}
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.stop = threading.Event()
        self.records = {}
        self.unsaved = {}
        self.expires = time.monotonic() + ttl
        self.status = "Listening"
        self.report = {}
        self.job = None
        self.active = []
        self.gate = Gate(bind, port, self._register)
        self.port = self.gate.port
        threading.Thread(target=self._monitor, daemon=True).start()

    def invite(self):
        return self.gate.invite()

    def _register(self, ch):
        p = Peer(ch)
        with self.lock:
            old = self.members.get(p.id)
            if self.closed.is_set() or (old and old.info["state"] != "Missing"):
                raise ValueError("Duplicate endpoint")
            self.members[p.id] = p

    def peers(self):
        with self.lock:
            return [dict(p.info) for p in self.members.values()]

    def unused(self, invitation):
        return self.gate.unused(invitation)

    def approve(self, id, code=""):
        p = self.members[id]
        if code and p.info["code"] != code:
            raise ValueError("This device has joined again. Check its new approval code.")
        if p.info["state"] != "Pending" or time.monotonic() > p.expires:
            raise ValueError("Approval expired")
        p.call("approve")
        p.approved = True
        p.info.update(state="Ready", code="")

    def revoke(self, id):
        with self.lock:
            p = self.members.pop(id)
        try:
            if p.approved:
                p.call("cancel")
        except (ValueError, OSError):
            pass
        finally:
            p.ch.close()

    def _monitor(self):
        while not self.closed.wait(2):
            if time.monotonic() >= self.expires:
                self.close()
                self.status = "Expired"
                return
            with self.lock:
                peers = list(self.members.values())
            for p in peers:
                if p.info["state"] == "Missing":
                    continue
                if not p.approved and time.monotonic() > p.expires:
                    p.ch.close()
                    p.info["state"] = "Missing"
                    continue
                try:
                    p.call("ping")
                except (OSError, ValueError):
                    pass

    def start(self, plan, client_ids, baseline_mbps=0, experiment="", notes=""):
        if self.closed.is_set() or (self.job and self.job.is_alive()):
            raise ValueError("Session closed or busy")
        if len(client_ids) != len(set(client_ids)):
            raise ValueError("Duplicate participant")
        # Each device keeps its own probe and is never sent this one, so it can't be in the way.
        plan = limits(replace(plan, probe="", probe_port=0), len(client_ids))
        experiment = experiment.strip()
        # Every client record carries these and would be refused after the test.
        reject_invitations(notes, experiment)
        left, needed = self.expires - time.monotonic(), plan.estimate + 25
        if left < needed:
            raise ValueError(
                f"This session ends in {max(0, int(left))} s and the test needs about {needed:g} s. "
                "Close the session and create a new one."
            )
        with self.lock:
            servers = [
                p
                for p in self.members.values()
                if p.info["role"] == "server" and p.approved and p.info["state"] != "Missing"
            ]
            clients = [self.members.get(k) for k in client_ids]
        if len(servers) != 1:
            raise ValueError("Approve exactly one available wired server")
        if any(
            not p
            or not p.approved
            or p.info["role"] != "client"
            or p.info["state"] == "Missing"
            for p in clients
        ):
            raise ValueError("Missing client. Cancel or explicitly choose a smaller set.")
        self.server = servers[0]
        self.active = [self.server, *clients]
        self.clients = clients
        # Preparation can fail at the server before we hear from any client.
        self.server_clock = None
        for p in self.active:
            if p.info["state"] != "Missing":
                p.info.update(state="Ready", progress="", uncertainty_ms=None)
        self.group = str(uuid4())
        self.experiment = (
            str(uuid5(NAMESPACE_URL, "network.experiment/1/" + experiment))
            if experiment
            else self.group
        )
        self.notes = notes[:256]
        self.code = experiment[:256]
        self.records = {}
        self.unsaved = {}
        self.report = {}
        self.stop.clear()
        self.status = "Preparing"
        self.planned = None
        self.plan = plan
        self.assignments = {}
        self.warnings = []
        self.baseline = baseline_mbps
        self.load = plan.load * len(clients)
        speed = self.server.info.get("speed_mbps")
        if (
            not baseline_mbps
            or self.load >= baseline_mbps * 0.85
            or (isinstance(speed, (float, int)) and self.load >= speed * 0.85)
        ):
            self.warnings.append(
                "Wired headroom uncertain. Check link and host capacity before attributing a plateau to Wi-Fi."
            )
        if self.server.info["kind"] != "Ethernet":
            self.warnings.append("Wired server connection unconfirmed.")
        for p in clients:
            if p.info["kind"] != "Wi-Fi":
                self.warnings.append(
                    f"{p.info['name']} uses {p.info['kind']}. Verify association."
                )
        self.job = threading.Thread(target=self._coordinate, args=(plan,), daemon=True)
        self.job.start()

    def _check(self):
        if self.stop.is_set():
            raise InterruptedError("Group stopped")

    def _settle(self, status):
        # A session that has already ended keeps saying so.
        if not self.closed.is_set():
            self.status = status

    def _outcome(self):
        """Judge the group by the results it holds. A finished client may have left since."""
        held = [self.records.get(p.id, {}).get("outcome") for p in self.clients]
        return "Completed" if all(x == "completed" for x in held) else "Partial"

    def _coordinate(self, plan):
        try:
            # Without an interval this gives the average since the last group, not the load now.
            if psutil.virtual_memory().percent > 90 or psutil.cpu_percent(0.2) > 90:
                self.warnings.append("Controller resources under pressure.")
            settings = {k: getattr(plan, k) for k in FIELDS}
            for index, p in enumerate(self.active):
                self._check()
                p.sync()
                if not index:
                    self.server_clock = p.clock
                config = {**settings, "port": plan.port + max(0, index - 1)}
                reply = p.call(
                    "prepare",
                    plan=config,
                    group=self.group,
                    experiment=self.experiment,
                    count=len(self.clients),
                    base_port=plan.port,
                    clock=p.clock,
                )
                if not reply.get("ready"):
                    raise ValueError("Readiness barrier failed")
                if index:
                    self.assignments[p.id] = (dict(p.clock), dict(config), p.info["label"])
                if not index and reply["ports"] != list(
                    range(plan.port, plan.port + len(self.clients))
                ):
                    raise ValueError("Listener reservation mismatch")
                p.info.update(state="Ready", progress="Prepared")
            at = time.time() + LEAD + plan.idle
            self.planned = at
            for p in self.clients:
                self._check()
                if not p.call("arm", at=at, group=self.group).get("ok"):
                    raise ValueError("Missing acknowledgement")
            for p in self.clients:
                self._check()
                if not p.call("go", group=self.group).get("ok"):
                    raise ValueError("Start refused")
                p.info["state"] = "Running"
            self.status = "Running"
            end = time.monotonic() + plan.estimate + 15
            pending = list(self.clients)
            while pending and time.monotonic() < end:
                if self.stop.is_set():
                    for p in pending:
                        try:
                            p.call("cancel")
                        except (OSError, ValueError):
                            pass
                    end = min(end, time.monotonic() + STOPPING)
                for p in pending[:]:
                    try:
                        reply = p.call("poll", group=self.group)
                        p.info["progress"] = str(reply["progress"])[:128]
                        if reply.get("record"):
                            self._accept(p, reply["record"])
                        elif reply["state"] not in ("Failed", "Stopped"):
                            continue
                        else:
                            p.info["state"] = reply["state"]
                    except (ValueError, KeyError, TypeError, OSError) as e:
                        self.warnings.append(str(e))
                        p.info["state"] = "Missing"
                    pending.remove(p)
                time.sleep(0.15)
            for p in pending:
                if self.stop.is_set():
                    # It still answers, so it hasn't gone. Its test is taking longer to end.
                    self._note(
                        p,
                        f"{p.info['name']} was still stopping, so its result is not included. "
                        "Select it and use Recover last group.",
                    )
                else:
                    p.info["state"] = "Missing"
            self._settle("Stopped" if self.stop.is_set() else self._outcome())
        except Exception as exc:
            self._settle("Stopped" if self.stop.is_set() else "Failed")
            self.warnings.append(str(exc))
        finally:
            for p in self.active:
                try:
                    p.call("cancel")
                except (OSError, ValueError):
                    pass
                if p.info["state"] == "Running":
                    p.info["state"] = "Stopped"
            self._report()

    def _accept(self, p, r):
        validate(r)
        if (
            r["source"] != "live"
            or r["group_id"] != self.group
            or r["endpoint_id"] != p.id
            or r["experiment_id"] != self.experiment
            or r.get("raw")
        ):
            raise ValueError("Unexpected result identity")
        if p.id not in self.assignments:
            raise ValueError("No approved assignment for this group")
        clock, settings, label = self.assignments[p.id]
        if r["clock"] != clock or r["role"] != "client":
            raise ValueError("Clock or role mismatch")
        if (
            any(r["config"].get(k) != v for k, v in settings.items())
            or r.get("label") != label
            or r["config"].get("repetitions") != 1
            or r.get("planned_controller_utc_s") != self.planned
        ):
            raise ValueError("Result differs from the approved group settings")
        if p.id in self.records:
            if self.records[p.id]["id"] != r["id"]:
                raise ValueError("Conflicting run")
            if p.id in self.unsaved:
                self._save(p, self.records[p.id])
        else:
            if any(other["id"] == r["id"] for other in self.records.values()):
                raise ValueError("Conflicting run")
            r.update(notes=self.notes, beacon_code=self.code)
            self._save(p, r)
            if ROAMED in r.get("warnings", []):
                # Its access point label no longer covers the whole test.
                self.warnings.append(f"{p.info['name']}: {ROAMED}")
            self.records[p.id] = r
        p.info["state"] = STATES.get(r["outcome"], "Failed")

    def _note(self, p, text):
        """Warn that Recover is needed for a client. The next save takes the warning away."""
        self.unsaved[p.id] = text
        self.warnings.append(text)

    def _save(self, p, r):
        """Store a sound result. A failure keeps it in the group, and Recover tries again."""
        lost = any(w.startswith("Local archive unavailable") for w in r.get("warnings", []))
        note = self.unsaved.pop(p.id, None)
        if note in self.warnings:
            self.warnings.remove(note)
        # This computer can also be a client. Its result is then here already, without the code
        # and notes, because the controller never sends those.
        own = p.id == self.store.endpoint and not lost
        try:
            if not own:
                self.store.save(r)
            elif self.code or self.notes:
                self.store.annotate(r["id"], beacon_code=self.code, notes=self.notes)
        except (ValueError, OSError) as exc:
            problem = (
                f"The experiment code and notes were not added to the result from {p.info['name']}."
                if own
                else f"The result from {p.info['name']} was not saved in this History"
                f"{' or on that client' if lost else ''}."
            )
            self._note(p, f"{problem} Select it and use Recover last group to try again. {exc}")

    def _report(self):
        ids = [p.id for p in self.clients]
        try:
            names = {p.id: p.info["name"] for p in self.clients}
            result = aggregate(list(self.records.values()), ids, names=names)
        except ValueError as exc:
            self.warnings.append(f"Cannot align group. {exc}")
            result = {
                "expected": ids,
                "missing": [i for i in ids if i not in self.records],
                "directions": {},
            }
        clients = {}
        for p in self.clients:
            r = self.records.get(p.id, {})
            clients[p.id] = dict(
                name=p.info["name"],
                run_id=r.get("id"),
                state=STATES.get(r["outcome"], "Failed") if r else p.info["state"],
                summaries=r.get("summaries", []),
                actual=[leg.get("engine_utc", leg.get("utc")) for leg in r.get("legs", [])],
                clock=r.get("clock"),
                label=r.get("label", p.info["label"]),
            )
        self.report = dict(
            schema="network.group/1",
            source="live",
            notes=self.notes,
            settings={k: getattr(self.plan, k) for k in FIELDS},
            server_id=self.server.id,
            server_clock=self.server_clock,
            group_id=self.group,
            experiment_id=self.experiment,
            planned_controller_utc_s=getattr(self, "planned", None),
            target_mbps=self.load,
            baseline_mbps=self.baseline,
            warnings=self.warnings[:],
            clients=clients,
            **result,
        )

    def recover(self, id):
        if not self.report or id not in self.report["expected"]:
            raise ValueError("Select a participant from the last group.")
        if id in self.records:
            # The original client may have gone away. This copy passed every check
            # when it arrived and needs no further contact or new approval.
            p = next(old for old in self.clients if old.id == id)
            if id in self.unsaved:
                self._save(p, self.records[id])
            if p.info["state"] == "Ready":
                p.info["state"] = STATES.get(self.records[id]["outcome"], "Failed")
        else:
            p = self.members.get(id)
            if not p or not p.approved or p.info["role"] != "client":
                raise ValueError("Approve the new connection first")
            r = p.call("recover", group=self.group)["record"]
            self._accept(p, r)
            self.clients = [p if old.id == id else old for old in self.clients]
        if self._outcome() == "Completed":
            self._settle("Completed")
        self._report()

    def cancel(self):
        self.stop.set()

    def close(self):
        self.closed.set()
        self.cancel()
        if self.job and self.job.is_alive():
            self.job.join(4)
        self.gate.close()
        self.status = "Closed"
