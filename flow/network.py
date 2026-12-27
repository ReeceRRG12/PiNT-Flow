"""Passive interface snapshots and predicted routes. No scans or test connections."""

from __future__ import annotations

import ipaddress
import re
import socket
import struct
import subprocess
import sys
from pathlib import Path

import psutil

from .safety import require_live


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if not isinstance(text, str) or not text or len(text) > 128:
        raise ValueError("Enter a numeric IP address.")
    addr = ipaddress.ip_address(text)
    if addr.version == 6:
        zone = addr.scope_id
        if zone:
            if not addr.is_link_local or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,63}", zone):
                raise ValueError("Use an interface scope only on a link-local address.")
            try:
                if zone.isdecimal():
                    socket.if_indextoname(int(zone))
                else:
                    index = socket.if_nametoindex(zone)
                    addr = ipaddress.IPv6Address(f"{addr.compressed.split('%')[0]}%{index}")
            except (OSError, OverflowError, ValueError) as exc:
                raise ValueError("Unknown IPv6 interface scope.") from exc
        elif addr.is_link_local:
            raise ValueError("Include the link-local IPv6 interface scope, for example %3.")
    target = getattr(addr, "ipv4_mapped", None) or addr
    if target != addr and target.is_unspecified:
        raise ValueError("Use an explicit address.")
    if target.is_multicast or str(target) == "255.255.255.255":
        raise ValueError("Use a unicast address.")
    return addr


def validate_bind(address: str, *, allow_any: bool = False) -> str:
    """Check syntax here. The OS checks local assignment on bind."""
    addr = _ip(address)
    if addr.is_unspecified and not allow_any:
        raise ValueError("Select an explicit address or enable all interfaces.")
    return str(addr)


def validate_host(host: str) -> str:
    if not isinstance(host, str) or not 1 <= len(host) <= 253:
        raise ValueError("Enter an IP address or hostname.")
    if ":" in host or re.fullmatch(r"[.0-9]+", host):
        return validate_bind(host)
    labels = host.removesuffix(".").split(".")
    if not all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", s) for s in labels
    ):
        raise ValueError("Enter a hostname without a URL, options or a port.")
    return host


def _output(*args: str) -> str:
    try:
        return subprocess.run(
            args,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            check=True,
            timeout=1.5,
            text=True,
            errors="replace",
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _mac_wifi() -> dict[str, dict]:
    # Query the current association only. Do not request location access.
    import objc

    objc.loadBundle(
        "CoreWLAN",
        {},
        bundle_path="/System/Library/Frameworks/CoreWLAN.framework",
        scan_classes=False,
    )
    client = objc.lookUpClass("CWWiFiClient").sharedWiFiClient()
    data = {}
    for name in client.interfaceNames() or []:
        iface = client.interfaceWithName_(name)
        if not iface:
            continue
        ch = iface.wlanChannel()
        fields = {
            "ssid": iface.ssid(),
            "bssid": iface.bssid(),
            "rssi_dbm": iface.rssiValue() or None,
            "phy_mbps": iface.transmitRate() or None,
        }
        if ch:
            fields["channel"] = ch.channelNumber()
            fields["band"] = {1: "2.4 GHz", 2: "5 GHz", 3: "6 GHz"}.get(ch.channelBand())
        data[str(name)] = {k: v for k, v in fields.items() if v is not None}
    return data


def _windows_wifi() -> dict[str, dict]:
    # Only take recognised labels. Signal percentage cannot be used as RSSI.
    command = Path(_system_dir()) / "netsh.exe"
    data = {}
    for block in re.split(
        r"(?m)^\s*Name\s*:\s*", _output(str(command), "wlan", "show", "interfaces")
    )[1:]:
        name, _, detail = block.partition("\n")
        fields = {}
        for label, value in re.findall(r"(?m)^\s*([^:\n]+?)\s*:\s*([^\n]+)", detail):
            if label in ("SSID", "BSSID", "AP BSSID", "Band"):
                fields[label.removeprefix("AP ").lower()] = value.strip()
            elif label in (
                "Channel",
                "Rssi",
                "RSSI",
                "Transmit rate (Mbps)",
            ) and re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
                fields[
                    {"Channel": "channel", "Transmit rate (Mbps)": "phy_mbps"}.get(
                        label, "rssi_dbm"
                    )
                ] = float(value)
        data[name.strip()] = fields
    return data


def _system_dir() -> str:
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)):
        raise OSError("Cannot locate Windows system tools.")
    return buf.value


def _kind(name: str, wifi: dict, ports: dict) -> str:
    lower = name.lower()
    if re.match(r"lo\d*$|loopback", lower):
        return "Loopback"
    if name in wifi or ports.get(name) == "Wi-Fi" or re.match(r"wl|wi-?fi|wireless", lower):
        return "Wi-Fi"
    if (
        re.match(r"(?:utun|tun|tap|wg|gif|ipsec|ppp|stf|tailscale|vpn|wireguard)", lower)
        or "vpn" in lower
    ):
        return "VPN / tunnel"
    port = ports.get(name, "").lower()
    if re.match(r"eth|ethernet|en[dpoxs]", lower) or "ethernet" in port:
        return "Ethernet"
    # A Mac names a USB adapter after its chip or maker, such as AX88179B.
    if (
        port
        and lower.startswith("en")
        and not re.search("thunderbolt|iphone|ipad|bluetooth", port)
    ):
        return "Ethernet"
    if re.match(r"bridge|docker|veth|vmenet|vethernet|br-|br\d", lower):
        return "Virtual / bridge"
    return "Unknown"


def _index(name: str) -> int | None:
    try:
        return socket.if_nametoindex(name)
    except (OSError, ValueError):
        if sys.platform != "win32":
            return None
    # psutil supplies Windows friendly names rather than the internal adapter names.
    import ctypes

    helper = ctypes.windll.iphlpapi
    luid = ctypes.c_uint64()
    index = ctypes.c_uint32()
    if (
        helper.ConvertInterfaceAliasToLuid(name, ctypes.byref(luid)) == 0
        and helper.ConvertInterfaceLuidToIndex(ctypes.byref(luid), ctypes.byref(index)) == 0
    ):
        return index.value
    return None


def _addresses() -> dict[str, list]:
    """Addresses by adapter. Linux lists one added as eth0:1 under that label, not eth0."""
    found: dict[str, list] = {}
    for name, rows in psutil.net_if_addrs().items():
        if sys.platform.startswith("linux"):
            name = name.partition(":")[0]
        found.setdefault(name, []).extend(rows)
    return found


def interfaces() -> list[dict]:
    stats = psutil.net_if_stats()
    addresses = _addresses()
    ports, wifi = {}, {}
    if sys.platform == "darwin":
        listing = _output("/usr/sbin/networksetup", "-listallhardwareports")
        ports = {
            dev: kind
            for kind, dev in re.findall(r"Hardware Port: (.+)\nDevice: (\S+)", listing)
        }
    try:
        if sys.platform == "darwin":
            wifi = _mac_wifi()
        elif sys.platform == "win32":
            wifi = _windows_wifi()
    except Exception:  # noqa: BLE001 - objc.error exists only when the framework loads.
        # Optional framework, device removal and permission errors are non-fatal.
        wifi = {}

    result = []
    for name in sorted(set(stats) | set(addresses)):
        index = _index(name)
        ips, families = [], []
        for a in addresses.get(name, []):
            if a.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            addr = ipaddress.ip_address(a.address)
            zone = index or name
            if addr.version == 6 and addr.is_link_local and (index or not addr.scope_id):
                addr = ipaddress.ip_address(f"{a.address.partition('%')[0]}%{zone}")
            ips.append(str(addr))
            families.append(f"IPv{addr.version}")
        stat = stats.get(name)
        kind = _kind(name, wifi, ports)
        if ips and all(ipaddress.ip_address(ip).is_loopback for ip in ips):
            kind = "Loopback"
        association = wifi.get(name, {})
        speed = (
            stat.speed if stat and stat.isup and stat.speed > 0 and kind == "Ethernet" else None
        )
        result.append(
            {
                "name": name,
                "index": index,
                "up": stat.isup if stat else None,
                "kind": kind,
                "addresses": ips,
                "families": sorted(set(families)),
                "mtu": stat.mtu if stat else None,
                "speed_mbps": speed,
                "phy_mbps": association.get("phy_mbps"),
                "wifi": association,
            }
        )
    return result


def _assigned(name: str, address: str) -> str:
    """Windows lists link-local addresses without a scope. Add the adapter's own index."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip.is_link_local and not ip.scope_id and (index := _index(name)):
        return f"{address}%{index}"
    return address


def assigned_device(bind: str, *, expected_device: str | None = None) -> str:
    """Require one current owner. Never substitute the default interface."""
    address = _ip(validate_bind(bind))
    if getattr(address, "ipv4_mapped", None):
        raise ValueError("Use a native IPv4 or IPv6 source address.")
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    stats = psutil.net_if_stats()
    owners = [
        name
        for name, rows in _addresses().items()
        if name in stats
        and stats[name].isup
        and any(
            row.family == family and _same(_assigned(name, row.address), str(address))
            for row in rows
        )
    ]
    if len(owners) != 1:
        raise ValueError("Select a source address assigned to exactly one active interface.")
    if expected_device is not None and owners[0] != expected_device:
        raise ValueError("The selected address changed interface. Refresh and select it again.")
    return owners[0]


def selected_device(bind: str, *, expected_device: str | None = None) -> str:
    """Native transfers require an explicitly assigned IPv4 address, even on loopback."""
    if not isinstance(bind, str) or not bind or ":" in bind:
        raise ValueError("Select an explicit local IPv4 address.")
    return assigned_device(bind, expected_device=expected_device)


def stock_device(bind: str, *, expected_device: str | None = None) -> str:
    """Only request stock device binding on platforms with a known implementation."""
    if not bind or _ip(bind).is_loopback:
        return ""
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        raise ValueError(
            "iPerf3 cannot enforce this interface here. Select Automatic route or use native mode."
        )
    return assigned_device(bind, expected_device=expected_device)


def verify_device(bind: str, device: str) -> None:
    if assigned_device(bind) != device:
        raise ValueError("The selected source changed interface. Stopping the test.")


def bind_device(sock: socket.socket, device: str, bind: str) -> None:
    """Apply per-socket interface selection before the caller binds the source address."""
    verify_device(bind, device)
    ip = _ip(bind)
    if ip.is_loopback:
        return
    if sys.platform.startswith("linux"):
        sock.setsockopt(
            socket.SOL_SOCKET, getattr(socket, "SO_BINDTODEVICE", 25), device.encode() + b"\0"
        )
        return
    index = _index(device)
    if not index:
        raise ValueError("The selected interface has no usable index.")
    v6 = ip.version == 6
    level = socket.IPPROTO_IPV6 if v6 else socket.IPPROTO_IP
    if sys.platform == "darwin":
        # Darwin netinet/{in,in6}.h. Python does not always export these options.
        option = (
            getattr(socket, "IPV6_BOUND_IF", 125) if v6 else getattr(socket, "IP_BOUND_IF", 25)
        )
        sock.setsockopt(level, option, index)
    elif sys.platform == "win32":
        # Winsock expects IPv4 IP_UNICAST_IF in network order, IPv6 in host order.
        option = getattr(socket, "IPV6_UNICAST_IF" if v6 else "IP_UNICAST_IF", 31)
        sock.setsockopt(level, option, index if v6 else struct.pack("!I", index))
    else:
        raise ValueError("This platform cannot enforce the selected network interface.")


def verify_native_scope(sock: socket.socket, device: str, bind: str) -> None:
    """Read back the IPv4 interface selection on this socket."""
    verify_device(bind, device)
    if _ip(bind).is_loopback:
        return
    if sys.platform.startswith("linux"):
        selected = sock.getsockopt(
            socket.SOL_SOCKET, getattr(socket, "SO_BINDTODEVICE", 25), 256
        )
        matches = selected.rstrip(b"\0") == device.encode()
    elif sys.platform == "darwin":
        selected = sock.getsockopt(socket.IPPROTO_IP, getattr(socket, "IP_BOUND_IF", 25))
        matches = bool(selected) and selected == _index(device)
    elif sys.platform == "win32":
        raw = sock.getsockopt(socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), 4)
        index = _index(device)
        # Winsock takes network order on set but returns a host-order DWORD on get.
        matches = bool(index) and raw == struct.pack("=I", index)
    else:
        matches = False
    if not matches:
        raise ValueError("The socket did not retain the selected network interface.")


def mac_lan_ipv4(address: str) -> bool:
    """Only numeric non-loopback IPv4 targets. Never resolve a name here."""
    if sys.platform != "darwin":
        return False
    try:
        return not ipaddress.IPv4Address(address).is_loopback
    except ValueError:
        return False


def verify_mac_binding(sock: socket.socket, device: str, source: str) -> None:
    """A post-connect check alone is too late to protect the first SYN."""
    verify_native_scope(sock, device, source)
    if sock.getsockname()[0] != source:
        raise ValueError("The bound socket differs from the selected source address.")


def _check_endpoints(source: str, destination: str) -> None:
    local, peer = _ip(source), _ip(destination)
    if getattr(peer, "ipv4_mapped", None):
        peer = peer.ipv4_mapped
    if peer.version == 4 and (peer.is_reserved or peer.packed[0] == 0):
        raise ValueError("Choose a unicast IPv4 host address.")
    if local.is_loopback != peer.is_loopback:
        raise ValueError("Use loopback at both ends or select two non-loopback addresses.")
    if peer.is_loopback:
        return
    family = socket.AF_INET if peer.version == 4 else socket.AF_INET6
    for name, rows in _addresses().items():
        for row in rows:
            if row.family != family:
                continue
            if _same(_assigned(name, row.address), str(peer)):
                raise ValueError(
                    "The destination is this computer. Use loopback for a local test."
                )
            if peer.version == 4:
                if getattr(row, "broadcast", None) == str(peer):
                    raise ValueError("A broadcast address cannot be used as a destination.")
                if getattr(row, "netmask", None):
                    subnet = ipaddress.IPv4Network((row.address, row.netmask), strict=False)
                    if subnet.prefixlen < 31 and peer in (
                        subnet.network_address,
                        subnet.broadcast_address,
                    ):
                        raise ValueError(
                            "Choose a host address. Network and broadcast addresses are unavailable."
                        )


def native_path(host: str, port: int, bind: str, *, expected_device: str | None = None) -> dict:
    """Offline preview. Never open a socket or resolve a hostname to check a native path."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    if not isinstance(host, str) or ":" in host:
        raise ValueError("Enter a numeric IPv4 destination.")
    destination = validate_bind(host)
    device = selected_device(bind, expected_device=expected_device)
    _check_endpoints(bind, destination)
    stats = psutil.net_if_stats().get(device)
    if not stats or not stats.isup:
        raise ValueError("The selected interface is no longer active.")
    loopback = _ip(bind).is_loopback
    kind = "Loopback" if loopback else _kind(device, {}, {})
    warning = (
        "Loopback measures this host and bypasses the physical network."
        if loopback
        else "Local interface selected. Server reachability has not been tested."
    )
    return {
        "host": host,
        "port": port,
        "bind": bind,
        "source": bind,
        "destination": destination,
        "candidates": [destination],
        "interface": device,
        "family": "IPv4",
        "kind": kind,
        "mtu": stats.mtu,
        "speed_mbps": (stats.speed or None) if kind == "Ethernet" else None,
        "phy_mbps": None,
        "wifi": {},
        "warnings": [warning],
    }


def _route_interface(destination: str, device: str = "") -> str | None:
    if sys.platform == "darwin":
        family = "-inet6" if ":" in destination else "-inet"
        scope = ["-ifscope", device] if device else []
        line = _output("/sbin/route", "-n", "get", family, *scope, destination)
        if re.search(r"\b(REJECT|BLACKHOLE)\b", line):
            return None
        names = re.findall(r"(?m)^\s*interface:[ \t]*(\S+)", line)
        return names[0] if len(names) == 1 else None
    elif sys.platform.startswith("linux"):
        exe = next(
            (
                p
                for p in ("/usr/sbin/ip", "/sbin/ip", "/usr/bin/ip", "/bin/ip")
                if Path(p).is_file()
            ),
            None,
        )
        if not exe:
            return None
        scope = ["oif", device] if device else []
        match = re.search(r"\bdev\s+(\S+)", _output(exe, "route", "get", destination, *scope))
    else:
        return None
    return match.group(1) if match else None


def _scoped(sockaddr: tuple) -> str:
    ip = sockaddr[0]
    if len(sockaddr) == 4 and sockaddr[3] and "%" not in ip:
        ip += f"%{sockaddr[3]}"
    return validate_bind(ip)


def _same(first: str, second: str) -> bool:
    try:
        a, b = (_ip(ip) for ip in (first, second))
        return (getattr(a, "ipv4_mapped", None) or a) == (getattr(b, "ipv4_mapped", None) or b)
    except ValueError:
        return False


def restore_scope(reported: str, expected: str) -> str:
    """iPerf3 leaves the scope off link-local addresses. Use the one Flow asked it to use."""
    zone = expected.partition("%")[2]
    if zone and isinstance(reported, str) and reported and "%" not in reported:
        return f"{reported}%{zone}"
    return reported


def mac_route(destination: str, device: str) -> str:
    """Check the local routing table for a live client. No probe or permission inference."""
    require_live()
    if _ip(destination).is_loopback:
        return device
    route = _route_interface(destination, device) if device else _route_interface(destination)
    if not route or (device and route != device):
        raise ValueError("Cannot verify the route through the selected interface.")
    return route


def _mac_source(
    destination: str, bind: str, device: str, adapters: list[dict]
) -> tuple[str, str]:
    """Use the local route table and current addresses. Never connect a probe socket."""
    peer = _ip(destination)
    route = mac_route(destination, device)
    matches = []
    for adapter in adapters:
        if not adapter.get("up") or (route and adapter["name"] != route):
            continue
        if peer.version == 6 and peer.scope_id and int(peer.scope_id) != adapter.get("index"):
            continue
        for address in adapter["addresses"]:
            if (":" in address) != (peer.version == 6):
                continue
            if bind and not _same(address, bind):
                continue
            ip = _ip(address)
            if (
                ip.is_loopback == peer.is_loopback
                and ip.is_link_local == peer.is_link_local
                and not ip.is_unspecified
            ):
                matches.append((address, adapter["name"]))
    if len(matches) != 1:
        raise ValueError(
            "Cannot verify a unique source on this route. Select an active source address."
        )
    source, route = matches[0]
    verify_device(source, route)
    _check_endpoints(source, destination)
    return source, route


def _socket_source(candidates, bind, device):
    """Other platforms use a device-scoped kernel source query without a payload."""
    error = None
    for destination, (af, addr) in candidates.items():
        try:
            # UDP connect asks the kernel to choose a source. No payload or handshake.
            with socket.socket(af, socket.SOCK_DGRAM) as probe:
                if bind:
                    bind_device(probe, device, bind)
                    probe.bind((bind, 0))
                probe.connect(addr)
                source = _scoped(probe.getsockname())
                if bind and not _same(bind, source):
                    raise ValueError("The route did not use the selected source address.")
                _check_endpoints(source, destination)
            return destination, source
        except OSError as exc:
            error = exc
    raise OSError(
        f"No usable route from the selected source. {error or 'No addresses found.'}"
    ) from error


def inspect_path(
    host: str, port: int, bind: str = "", *, expected_device: str | None = None
) -> dict:
    """Choose a destination and source for the stock engine and independent probes."""
    host = validate_host(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    require_live()
    family = socket.AF_UNSPEC
    device = ""
    if bind != "":
        bind = validate_bind(bind)
        family = socket.AF_INET6 if ":" in bind else socket.AF_INET
        device = assigned_device(bind, expected_device=expected_device)

    mac = sys.platform == "darwin"
    if mac and (":" in host or re.fullmatch(r"[.0-9]+", host)):
        candidates = [host]
    else:
        resolved = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
        sockets = {_scoped(addr): (af, addr) for af, _, _, _, addr in resolved}
        candidates = list(sockets)
    warnings = []
    if len(candidates) > 1:
        warnings.append("Multiple destination addresses. The selected address is shown.")
    if mac:
        if len(candidates) != 1:
            raise ValueError("Cannot verify a unique destination. Enter a numeric IP address.")
        adapters = interfaces()
        destination = candidates[0]
        source, route = _mac_source(destination, bind, device, adapters)
    else:
        destination, source = _socket_source(sockets, bind, device)
        adapters = interfaces()
        scoped = device and not _ip(bind).is_loopback
        route = (
            _route_interface(destination, device) if scoped else _route_interface(destination)
        )

    owners = [row for row in adapters if any(_same(source, ip) for ip in row["addresses"])]
    predicted = next((row for row in adapters if row["name"] == route), None)
    if bind:
        verify_device(bind, device)
        if (
            len(owners) != 1
            or owners[0]["name"] != device
            or not owners[0]["up"]
            or (route and route != device)
        ):
            raise ValueError("Cannot verify the route through the selected interface.")
        predicted = owners[0]
        warnings.append(
            f"Binding to {source} on {device}. Server reachability has not been tested."
        )
    if route and owners and predicted not in owners:
        warnings.append("The predicted route differs from the source interface.")
    if not bind and not route and len(owners) == 1:
        predicted = owners[0]
        warnings.append("Interface inferred from source address. Route unconfirmed.")
    if not predicted:
        warnings.append("Outgoing interface unknown or ambiguous.")
    adapter = predicted or {}
    kind = adapter.get("kind", "Unknown")
    ip = ipaddress.ip_address(destination)
    if ip.is_loopback or kind == "Loopback":
        warnings.append("Loopback measures this host and bypasses the physical network.")
    if ip.is_link_local:
        warnings.append("Link-local destination. Check the interface scope.")
    if kind == "VPN / tunnel":
        warnings.append("The route may use a VPN or tunnel.")
    speed, phy = adapter.get("speed_mbps"), adapter.get("phy_mbps")
    if speed:
        warnings.append(f"Ethernet line rate {speed:g} Mbps limits available throughput.")
    if phy:
        warnings.append(f"Wi-Fi PHY {phy:g} Mbps. Application throughput may be lower.")
    return {
        "host": host,
        "port": port,
        "bind": bind,
        "source": source,
        "destination": destination,
        "candidates": candidates,
        "interface": adapter.get("name") or route or "Unknown",
        "family": f"IPv{ip.version}",
        "kind": kind,
        "mtu": adapter.get("mtu"),
        "speed_mbps": speed,
        "phy_mbps": phy,
        "wifi": adapter.get("wifi", {}),
        "warnings": warnings,
    }


ROAMED = "Wi-Fi BSSID changed during test. Possible roaming."


def path_warnings(
    expected: dict,
    observed_local: str = "",
    observed_peer: str = "",
    current: dict | None = None,
) -> list[str]:
    warnings = []
    for field, observed in (("source", observed_local), ("destination", observed_peer)):
        if not observed:
            warnings.append(f"Actual socket {field} unknown.")
        elif not _same(expected.get(field, ""), observed):
            warnings.append(f"Socket {field} differs from the predicted route.")
    if current:
        for key in ("interface", "source", "destination", "mtu", "speed_mbps"):
            if key == "speed_mbps" and None in (current.get(key), expected.get(key)):
                continue  # The system didn't say in time, which isn't a change.
            if current.get(key) != expected.get(key):
                warnings.append(f"Route changed during test ({key}).")
        before, after = (p.get("wifi", {}).get("bssid") for p in (expected, current))
        if before and after and before != after:
            warnings.append(ROAMED)
    return warnings
