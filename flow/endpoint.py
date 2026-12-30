"""Session participant. A controller may only request a subset of local authority."""

import platform
import secrets
import threading
import time
from dataclasses import replace
from ipaddress import ip_address
from uuid import UUID

from .brand import VERSION
from .network import inspect_path, interfaces, mac_lan_ipv4, validate_host
from .process import require_stopped
from .runner import arguments, run
from .server import Server
from .transport import join

PROTOCOL = "network.control/1"
# The controller calls each device in turn and can wait several seconds for every silent one.
SILENCE = 30
FIELDS = (
    "host",
    "port",
    "protocol",
    "direction",
    "streams",
    "duration",
    "warmup",
    "rate",
    "interval",
    "idle",
    "recovery",
    "payload",
    "dscp",
)


def uid(x):
    if not isinstance(x, str) or str(UUID(x)) != x:
        raise ValueError("Invalid identifier")
    return x


def _check_probe(p, ports):
    if p.probe and validate_host(p.probe) == p.host and p.probe_port in ports:
        raise ValueError("The latency probe's port belongs to this group. Choose another port.")


def limits(p, slots, *, ceiling=False):
    """Return the settings with their address in its standard form, or refuse them."""
    p.validate(ceiling=ceiling)
    p = replace(p, host=validate_host(p.host))
    ip = ip_address(p.host)
    if (
        ip.is_unspecified
        or ip.is_multicast
        or type(slots) is not int
        or not 1 <= slots <= 4
        or not 1024 <= p.port <= 65536 - slots
    ):
        raise ValueError("Select one unicast IP and 1 to 4 available high ports.")
    if not p.rate or p.direction == "sequential" or p.repetitions != 1:
        raise ValueError(
            "Managed sessions need a finite rate, one repetition and upload, download or simultaneous mode."
        )
    _check_probe(p, range(p.port, p.port + slots))
    return p


def stopped(listener):
    try:
        listener.stop()
    except RuntimeError:
        return False
    return True


class Endpoint:
    def __init__(
        self,
        engine,
        store,
        name,
        label,
        plan,
        slots=4,
        *,
        server=False,
        ttl=3600,
        other_test=lambda: False,
        expected_device=None,
    ):
        # This is the most a controller may ask for. Each request is checked in full.
        plan = limits(plan, slots, ceiling=True)
        if not engine or not name.strip() or not 1 <= ttl <= 86400:
            raise ValueError("Check engine, endpoint name and expiry.")
        if plan.direction == "bidir":
            # The host's own results are needed too, so its version matters as much.
            engine.require("--bidir")
        self.engine, self.store, self.name, self.label = engine, store, name[:64], label[:64]
        self.allowed, self.slots, self.server = plan, slots, server
        self.expires = time.monotonic() + ttl
        self.channel = None
        self.closed = threading.Event()
        self.cancelled = threading.Event()
        self.listeners = []
        self.thread = None
        self.status = "Disconnected"
        self.code = ""
        self.group = ""
        self.progress = ""
        self.result = None
        self.spent = set()
        self.lock = threading.RLock()
        self.approved = False
        self.other_test = other_test
        self.expected_device = expected_device

    @property
    def busy(self):
        # A run can go on for a few seconds after the status says that the controller has gone.
        return self.status in ("Prepared", "Armed", "Running", "Stopping") or bool(
            self.thread and self.thread.is_alive()
        )

    def _alone(self):
        if self.other_test():
            raise ValueError("This computer is running its own test. Let it finish or stop it.")
        require_stopped()

    def _client_path(self, plan):
        return inspect_path(
            plan.host, plan.port, plan.bind, expected_device=self.expected_device
        )

    def _info(self):
        p = self.allowed
        if self.server:
            nic = next((i for i in interfaces() if p.host in i["addresses"]), {})
            if not nic:
                raise ValueError("Choose an assigned server IP.")
            interface = nic["name"]
        else:
            nic = self._client_path(p)
            interface = nic["interface"]
        return dict(
            protocol=PROTOCOL,
            id=self.store.endpoint,
            name=self.name,
            role="server" if self.server else "client",
            label=self.label,
            os=platform.system(),
            engine=self.engine.version,
            interface=interface,
            kind=nic.get("kind", "unknown"),
            speed_mbps=nic.get("speed_mbps"),
            version=VERSION,
            slots=self.slots,
            code=self.code,
            features=sorted(self.engine.flags),
        )

    def connect(self, host, port, invite):
        if self.channel or self.closed.is_set():
            raise ValueError("Create a fresh endpoint to join.")
        self.code = f"{secrets.randbelow(1000000):06d}"
        info = self._info()
        if self.closed.is_set():
            return
        ch = join(host, port, invite, cancel=self.closed)
        self.channel = ch
        if self.closed.is_set():
            ch.close()
            return
        self.status = "Pending"
        ch.send(info)
        self.worker = threading.Thread(target=self._listen, daemon=True)
        self.worker.start()

    def _listen(self):
        try:
            while not self.closed.is_set():
                left = self.expires - time.monotonic()
                if left <= 0:
                    break
                try:
                    msg = self.channel.receive(timeout=min(left, SILENCE))
                except TimeoutError:
                    break
                try:
                    reply = self._dispatch(msg)
                except (ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
                    reply = {"error": str(exc)[:300]}
                self.channel.send(reply)
        except (OSError, ValueError):
            pass
        finally:
            self.channel.close()
            if self.expires <= time.monotonic():
                self.cancel()
                self.status = "Expired"
            elif self.server or self.status != "Running":
                self.cancel()
                self.status = "Disconnected"
            # A committed, finite client run retains its own deadline and saves locally.
            self.closed.set()

    def _dispatch(self, m):
        action = m["action"]
        if action == "ping":
            return {"wall": time.time(), "state": self.status, "progress": self.progress}
        if action == "approve" and not self.approved:
            self.approved = True
            self.status = "Ready"
            return {"ok": True}
        if not self.approved:
            raise ValueError("Peer approval required")
        if action == "cancel":
            self.cancel()
            return {"ok": True}
        if action == "prepare":
            with self.lock:
                return self._prepare(m)
        if action == "recover" and not self.server:
            group = uid(m["group"])
            if self.result and self.result["group_id"] == group:
                return {"record": self.result}
            # Only the endpoint's own most recent managed result can be requested.
            item = next(
                (
                    x
                    for x in self.store.list_runs()
                    if x["endpoint_id"] == self.store.endpoint and x["profile"] == "Managed"
                ),
                None,
            )
            if not item or item["group_id"] != group:
                raise ValueError("No matching recent result")
            return {"record": self._public(self.store.read(item["id"]))}
        if m.get("group") != self.group or not self.group:
            raise ValueError("Invalid group")
        if action == "poll":
            return {"state": self.status, "progress": self.progress, "record": self.result}
        # Closing the window must not miss a worker that is just about to start.
        with self.lock:
            if self.closed.is_set():
                raise ValueError("Session closed")
            if action == "arm" and self.status == "Prepared":
                delay = m["at"] + self.clock["offset_ms"] / 1000 - time.time()
                if not self.plan.idle + 0.1 <= delay <= self.plan.idle + 15:
                    raise ValueError("Start deadline missed")
                self.start_at = time.monotonic() + delay
                self.planned = m["at"]
                self.status = "Armed"
                return {"ok": True}
            if action == "go" and self.status == "Armed" and not self.server:
                if self.start_at - time.monotonic() <= self.plan.idle:
                    raise ValueError("Barrier deadline missed")
                self._alone()
                self.thread = threading.Thread(target=self._measure, daemon=True)
                self.status = "Running"
                self.thread.start()
                return {"ok": True}
        raise ValueError("Unknown or out-of-order test action")

    def _prepare(self, m):
        if (
            self.closed.is_set()
            or self.status not in ("Ready", "Completed", "Stopped", "Failed")
            or (self.thread and self.thread.is_alive())
            or self.listeners
        ):
            raise ValueError("Endpoint busy")
        self._alone()
        if uid(m["group"]) in self.spent:
            raise ValueError("Group already requested")
        cfg = m["plan"]
        if set(cfg) != set(FIELDS):
            raise ValueError("Unexpected configuration")
        a = self.allowed
        p = replace(a, **cfg)
        p.validate()
        if (
            p.host != a.host
            or not a.port <= p.port < a.port + self.slots
            or p.protocol != a.protocol
            or p.direction != a.direction
            or p.rate <= 0
            or p.dscp != a.dscp
            or p.interval < a.interval
            or (p.protocol == "UDP" and p.payload != a.payload)
            or any(
                getattr(p, k) > getattr(a, k)
                for k in ("rate", "streams", "duration", "warmup", "idle", "recovery")
            )
        ):
            raise ValueError("Requested test exceeds local approval")
        if not self.server:
            # A client's own slot can fit even if it approved the wrong base port.
            count = m["count"]
            limits(a, count, ceiling=True)
            base = m.get("base_port", a.port)
            if type(base) is not int or base != a.port:
                raise ValueError("Use the same base port on every device in the group.")
            self.group_ports = range(base, base + count)
            if p.port not in self.group_ports:
                raise ValueError("Assigned port is outside the group.")
            if "base_port" not in m:
                # Older controllers only send the assigned port and count. Protect
                # every possible pool containing that port, including late DNS matches.
                self.group_ports = range(
                    max(1024, p.port - count + 1), min(65536, p.port + count)
                )
                _check_probe(a, self.group_ports)
        if self.expires - time.monotonic() < p.estimate + 25:
            raise ValueError("Session expires too soon")
        self.clock = m["clock"]
        if (
            set(self.clock) != {"method", "samples", "offset_ms", "uncertainty_ms"}
            or self.clock["method"] != "minimum-rtt"
            or self.clock["samples"] != 5
            or not 0 <= self.clock["uncertainty_ms"] <= 500
            or not abs(self.clock["offset_ms"]) < 86400000
        ):
            raise ValueError("Invalid clock estimate")
        self.experiment = uid(m["experiment"])
        self.group = m["group"]
        self.spent.add(self.group)
        self.plan = p
        self.cancelled.clear()
        self.result = None
        self.progress = ""
        if self.server:
            count = m["count"]
            if type(count) is not int or not 1 <= count <= self.slots or p.port != a.port:
                raise ValueError("Port pool exhausted")
            try:
                for i in range(count):
                    s = Server(
                        self.engine,
                        p.host,
                        p.port + i,
                        "once",
                        p.estimate + 25,
                        json_output=True,
                        max_duration=(p.duration + p.warmup + 1)
                        if self.engine.supports("--server-max-duration")
                        else 0,
                    )
                    self.listeners.append(s)
                    s.start()
            except Exception:
                self.cancel()
                raise
        else:
            arguments(p, self.engine, p.host, expected_device=self.expected_device)
            if not p.bind and mac_lan_ipv4(p.host):
                self.engine.require("-B", "--bind-dev")
            if self._client_path(p)["destination"] != p.host:
                raise ValueError("Unapproved destination")
        self.status = "Prepared"
        return {"ready": True, "ports": [s.port for s in self.listeners]}

    @staticmethod
    def _public(r):
        return {k: v for k, v in r.items() if k not in ("raw", "notes", "beacon_code")}

    def _measure(self):
        try:

            def barrier():
                wait = self.start_at - time.monotonic()
                if wait < -0.5:
                    raise ValueError("Start window missed")
                self.cancelled.wait(max(0, wait))

            def update(k, v):
                if k == "phase":
                    self.progress = v["name"]
                if k == "interval":
                    self.progress = f"{v['direction']} {v['mbps']:.2f} Mbps"

            self.cancelled.wait(
                max(0, self.start_at - self.plan.idle - time.monotonic() - 0.85)
            )
            r = run(
                self.plan,
                self.engine,
                self.cancelled,
                update,
                approved_ip=self.plan.host,
                before_load=barrier,
                endpoint_id=self.store.endpoint,
                managed=True,
                group_ports=self.group_ports,
                expected_device=self.expected_device,
            )
            r.update(
                group_id=self.group,
                experiment_id=self.experiment,
                profile="Managed",
                clock=self.clock,
                label=self.label,
                planned_controller_utc_s=self.planned,
            )
            result = self._public(r)
            try:
                self.store.save(r)
            except (ValueError, OSError) as exc:
                result["warnings"].append(f"Local archive unavailable. {exc}")
            # The controller can take this at any moment, so it has to be complete.
            self.result = result
            self._finish(
                {"completed": "Completed", "cancelled": "Stopped"}.get(r["outcome"], "Failed")
            )
        except Exception as exc:
            self.progress = str(exc)[:200]
            self._finish("Failed")

    def _finish(self, status):
        with self.lock:
            if self.status in ("Running", "Stopping"):
                self.status = status

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            # One listener that won't stop must not leave the others open. The next call retries it.
            self.listeners = [s for s in self.listeners if not stopped(s)]
            if self.status in ("Armed", "Prepared"):
                self.status = "Stopped"
            elif self.status == "Running":
                # The controller keeps asking until the run has handed over its partial result.
                self.status = "Stopping"

    def close(self, *, wait=True):
        """Desktop callers keep the endpoint until it is no longer busy."""
        self.closed.set()
        self.cancel()
        if self.channel:
            self.channel.close()
        if wait and self.thread:
            self.thread.join(3)
