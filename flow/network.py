"""Passive interface snapshots and predicted routes. No scans or test connections."""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys
from pathlib import Path

import psutil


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
    if re.match(r"eth|ethernet|en[poxs]", lower) or "ethernet" in ports.get(name, "").lower():
        return "Ethernet"
    if re.match(r"bridge|docker|veth|vmenet|vethernet|br-", lower):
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


def interfaces() -> list[dict]:
    stats = psutil.net_if_stats()
    addresses = psutil.net_if_addrs()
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


def _route_interface(destination: str) -> str | None:
    if sys.platform == "darwin":
        family = "-inet6" if ":" in destination else "-inet"
        line = _output("/sbin/route", "-n", "get", family, destination)
        match = re.search(r"interface:\s*(\S+)", line)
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
        match = re.search(r"\bdev\s+(\S+)", _output(exe, "route", "get", destination))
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


def inspect_path(host: str, port: int, bind: str = "") -> dict:
    """Choose the first routable DNS candidate and return it for pinning in the engine."""
    host = validate_host(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    family = socket.AF_UNSPEC
    if bind != "":
        bind = validate_bind(bind)
        family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    resolved = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
    candidates = {_scoped(addr): (af, addr) for af, _, _, _, addr in resolved}
    warnings = []
    if len(candidates) > 1:
        warnings.append("Multiple destination addresses. The selected address is shown.")
    error = None
    for destination, (af, addr) in candidates.items():
        try:
            # UDP connect asks the kernel to choose a source. No payload or handshake.
            with socket.socket(af, socket.SOCK_DGRAM) as probe:
                if bind:
                    probe.bind((bind, 0))
                probe.connect(addr)
                source = _scoped(probe.getsockname())
            break
        except OSError as exc:
            error = exc
    else:
        raise OSError(
            f"No usable route from the selected source. {error or 'No addresses found.'}"
        ) from error

    adapters = interfaces()
    owners = [row for row in adapters if any(_same(source, ip) for ip in row["addresses"])]
    route = _route_interface(destination)
    predicted = next((row for row in adapters if row["name"] == route), None)
    if bind:
        warnings.append("Binding a source address cannot guarantee a physical path.")
    if route and owners and predicted not in owners:
        warnings.append("The predicted route differs from the source interface.")
    if not route and len(owners) == 1:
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
        "candidates": list(candidates),
        "interface": adapter.get("name") or route or "Unknown",
        "family": f"IPv{ip.version}",
        "kind": kind,
        "mtu": adapter.get("mtu"),
        "speed_mbps": speed,
        "phy_mbps": phy,
        "wifi": adapter.get("wifi", {}),
        "warnings": warnings,
    }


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
            if current.get(key) != expected.get(key):
                warnings.append(f"Route changed during test ({key}).")
        before, after = (p.get("wifi", {}).get("bssid") for p in (expected, current))
        if before and after and before != after:
            warnings.append("Wi-Fi BSSID changed during test. Possible roaming.")
    return warnings
