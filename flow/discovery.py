"""DNS-SD for one waiting native listener. No browsing or test connections."""

from __future__ import annotations

import asyncio
import threading
from contextlib import suppress
from ipaddress import IPv4Address

from .brand import NAME, VERSION
from .native_protocol import Terms
from .safety import require_live

SERVICE_TYPE = "_pint-flow._tcp.local."
# Limit stale results if an interface disappears before we can send goodbyes.
TTL = 30


def service_info(bind: str, port: int, limits: Terms):
    from zeroconf import ServiceInfo

    # Avoid the computer's personal name and give simultaneous listeners distinct
    # SRV targets so a goodbye cannot flush another listener's address record.
    address = IPv4Address(bind)
    label = str(address).replace(".", "-")
    properties = {
        "txtvers": "1",
        "version": VERSION,
        "mode": "speed" if limits.speed_test else "limited",
        "wire": str(limits.magic[-1]),
        "seconds": str(limits.duration),
    }
    if not limits.speed_test:
        properties["max_bps"] = str(limits.bps)
    return ServiceInfo(
        SERVICE_TYPE,
        f"{NAME} {label} ({port}).{SERVICE_TYPE}",
        addresses=[address.packed],
        port=port,
        properties=properties,
        server=f"pint-flow-{label}-{port}.local.",
        host_ttl=TTL,
        other_ttl=TTL,
    )


class Advertisement:
    """Keep mDNS probes and goodbye packets off the TCP handshake and timing path."""

    def __init__(self, bind: str, port: int, limits: Terms, *, enabled: bool):
        self.bind, self.port, self.limits = bind, port, limits
        self.enabled = enabled and not IPv4Address(bind).is_loopback
        self._thread = None
        self._closed = threading.Event()
        self._wake = None
        self._status = {"state": "pending" if self.enabled else "off"}

    def status(self):
        return {"state": "off"} if self._closed.is_set() else self._status.copy()

    def start(self):
        if not self.enabled:
            return
        require_live()
        try:
            thread = threading.Thread(target=self._run, name="PiNT Flow mDNS", daemon=True)
            thread.start()
            self._thread = thread
        except RuntimeError:
            self._status = {"state": "unavailable"}

    def _run(self):
        if self._closed.is_set():
            return
        try:
            asyncio.run(self._publish())
        except Exception:
            # Missing dependencies, denied multicast and name conflicts must
            # leave the already bound IPv4 listener usable.
            self._status = {"state": "unavailable"}

    async def _publish(self):
        from zeroconf import IPVersion
        from zeroconf.asyncio import AsyncZeroconf

        info = service_info(self.bind, self.port, self.limits)
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        self._wake = lambda: loop.call_soon_threadsafe(done.set)
        if self._closed.is_set():
            return
        async with AsyncZeroconf(interfaces=[self.bind], ip_version=IPVersion.V4Only) as mdns:
            async with asyncio.TaskGroup() as tasks:
                pending = tasks.create_task(self._register(mdns, info))
                await done.wait()
                # Cancel probes and any outstanding repeat announcements before
                # AsyncZeroconf exits, unregisters the service and closes sockets.
                pending.cancel()

    async def _register(self, mdns, info):
        async with asyncio.timeout(5):
            await mdns.zeroconf.async_wait_for_start()
            # zeroconf can silently skip an interface that cannot join multicast.
            if not mdns.zeroconf.engine.senders:
                raise OSError("No mDNS sender on the selected interface.")
            announcements = await mdns.async_register_service(info, allow_name_change=True)
            await announcements
        self._status = {
            "state": "advertising",
            "instance": info.name.removesuffix("." + SERVICE_TYPE),
            "host": info.server,
            "type": SERVICE_TYPE,
        }

    def withdraw(self):
        self._closed.set()
        if self._wake:
            # A failed registration may have already closed the event loop.
            with suppress(RuntimeError):
                self._wake()

    def join(self):
        if self._thread:
            self._thread.join()
