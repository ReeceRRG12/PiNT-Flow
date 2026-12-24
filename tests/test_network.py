"""Only local socket selection and synthetic adapter data."""

import json
import socket
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from flow import network as n


@pytest.mark.parametrize(
    "host",
    [
        "-J",
        "::",
        "ff02::2",
        "127.000.0.3",
        "x%",
        "192.168.0.1;echo",
        "10.0.1",
        "239.1.1.1",
        "fe80::abcd",
        "::1%bad",
        "fe80::1%3/1",
        "x\x00",
        "10" * 200,
        None,
    ],
)
def test_reject_invalid_host(host):
    with pytest.raises(ValueError):
        n.validate_host(host)


def test_validate_bind():
    assert n.validate_host("my-pc.test.") == "my-pc.test."
    assert n.validate_bind("::", allow_any=True) == "::"
    for addr in ("not-an-ip", "0.0.0.0", False, ""):
        with pytest.raises(ValueError):
            n.validate_bind(addr)
    for port in (0, 65536, True, 3.5):
        # The offline hold raises ValueError as well, so check which one this is.
        with pytest.raises(ValueError, match="Port must be"):
            n.inspect_path("localhost", port)


def test_denied_wifi(monkeypatch):
    def denied():
        raise PermissionError

    monkeypatch.setattr(n.sys, "platform", "darwin")
    monkeypatch.setattr(n, "_mac_wifi", denied)
    monkeypatch.setattr(n, "_output", lambda *_: "Hardware Port: Wi-Fi\nDevice: en0\n")
    monkeypatch.setattr(
        n.psutil,
        "net_if_stats",
        lambda: {
            "en0": SimpleNamespace(speed=99, mtu=1500, isup=True),
            "en1": SimpleNamespace(speed=0, mtu=1500, isup=False),
        },
    )
    monkeypatch.setattr(
        n.psutil,
        "net_if_addrs",
        lambda: {"en0": [SimpleNamespace(family=socket.AF_INET6, address="fe80::f")]},
    )
    monkeypatch.setattr(n.socket, "if_nametoindex", lambda name: 4)
    active, inactive = n.interfaces()
    assert active["kind"] == "Wi-Fi" and not active["wifi"] and active["speed_mbps"] is None
    assert active["addresses"] == ["fe80::f%4"] and not inactive["up"]
    assert json.loads(json.dumps(active)) == active


def test_windows_wifi(monkeypatch):
    monkeypatch.setattr(n, "_system_dir", lambda: "system")
    monkeypatch.setattr(
        n,
        "_output",
        lambda *_: (
            "Name : Wi-Fi\nSSID : office\nBSSID : aa:bb:11:22:cc:dd\nSignal : 90%\nChannel : 36\nTransmit rate (Mbps) : 144.4\n"
        ),
    )
    assert n._windows_wifi()["Wi-Fi"] == {
        "ssid": "office",
        "bssid": "aa:bb:11:22:cc:dd",
        "channel": 36,
        "phy_mbps": 144.4,
    }


def test_ambiguous_route(monkeypatch):
    monkeypatch.setattr("flow.safety.OFFLINE_NOTICE", "")
    monkeypatch.setattr(n.sys, "platform", "linux")
    probe = MagicMock()
    probe.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 32400)
    monkeypatch.setattr(
        n.socket,
        "getaddrinfo",
        lambda *_: [
            (socket.AF_INET, 1, 6, "", (ip, 5201)) for ip in ("127.0.0.1", "127.0.0.2")
        ],
    )
    monkeypatch.setattr(n.socket, "socket", lambda *_: probe)
    monkeypatch.setattr(
        n,
        "interfaces",
        lambda: [{"name": name, "addresses": ["127.0.0.1"]} for name in ("lo", "lo1")],
    )
    monkeypatch.setattr(n, "_route_interface", lambda _: None)
    result = n.inspect_path("localhost", 5201)
    assert len(result["candidates"]) == 2 and result["interface"] == "Unknown"
    assert any("ambiguous" in msg for msg in result["warnings"])
    probe.__enter__.return_value.send.assert_not_called()
    probe.__enter__.return_value.connect.side_effect = OSError("Unreachable")
    with pytest.raises(OSError, match="Unreachable"):
        n.inspect_path("localhost", 5201)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_local_route(host, live_io):
    try:
        result = n.inspect_path(host, 5201, host)
    except OSError as exc:
        if isinstance(exc.__cause__, PermissionError) or (
            host == "::1" and not socket.has_ipv6
        ):
            pytest.skip(f"Requires local socket access. {exc}")
        raise
    assert result["source"] == result["destination"] == host
    assert result["kind"] == "Loopback"
    assert any("physical network" in msg for msg in result["warnings"])
    assert any("Binding" in msg for msg in result["warnings"])
    assert not n.path_warnings(result, host, host, result)
    json.dumps(result)


def test_route_changes_and_observed_endpoints():
    before = {
        "interface": "wlan0",
        "source": "127.0.0.1",
        "destination": "127.0.0.2",
        "wifi": {"bssid": "a"},
    }
    after = {**before, "interface": "tun0", "wifi": {"bssid": "b"}}
    assert not n.path_warnings(before, "::ffff:127.0.0.1", "127.0.0.2")
    warnings = n.path_warnings(before, "127.0.0.2", "", after)
    for item in ("differs", "unknown", "interface", "roaming"):
        assert any(item in msg for msg in warnings)


def test_unknown_speed_is_not_a_route_change():
    before = {"interface": "en5", "source": "192.0.2.50", "destination": "192.0.2.51"}

    def changed(old, new):
        return n.path_warnings(
            {**before, "speed_mbps": old},
            before["source"],
            before["destination"],
            {**before, "speed_mbps": new},
        )

    assert not changed(1000, None) and not changed(None, 1000) and not changed(1000, 1000)
    assert changed(1000, 100) == ["Route changed during test (speed_mbps)."]


@pytest.mark.parametrize(
    ("name", "port", "kind"),
    [
        ("end0", "", "Ethernet"),
        ("enp3s0", "", "Ethernet"),
        ("en4", "Ethernet Adapter (en4)", "Ethernet"),
        ("en5", "USB 10/100/1000 LAN", "Ethernet"),
        ("en7", "AX88179B", "Ethernet"),
        ("en0", "Wi-Fi", "Wi-Fi"),
        ("en0", "", "Unknown"),
        ("en1", "Thunderbolt 1", "Unknown"),
        ("en9", "iPhone USB", "Unknown"),
        ("bridge0", "Thunderbolt Bridge", "Virtual / bridge"),
        ("br0", "", "Virtual / bridge"),
        ("utun4", "", "VPN / tunnel"),
    ],
)
def test_adapter_types(name, port, kind):
    assert n._kind(name, {}, {name: port} if port else {}) == kind


def test_linux_labelled_address_belongs_to_its_adapter(monkeypatch):
    def row(address):
        return SimpleNamespace(family=socket.AF_INET, address=address, netmask="255.255.255.0")

    # Linux gives an address added as eth0:1 under that label. No adapter has that name.
    rows = {"eth0": [row("192.0.2.50")], "eth0:1": [row("192.0.2.60")]}
    stat = SimpleNamespace(isup=True, speed=1000, mtu=1500)
    monkeypatch.setattr(n.sys, "platform", "linux")
    monkeypatch.setattr(n.psutil, "net_if_addrs", lambda: rows)
    monkeypatch.setattr(n.psutil, "net_if_stats", lambda: {"eth0": stat})
    monkeypatch.setattr(n, "_index", {"eth0": 2}.get)
    assert n.assigned_device("192.0.2.60") == n.assigned_device("192.0.2.50") == "eth0"
    (adapter,) = n.interfaces()
    assert adapter["name"] == "eth0" and adapter["up"]
    assert adapter["addresses"] == ["192.0.2.50", "192.0.2.60"]
    with pytest.raises(ValueError, match="this computer"):
        n._check_endpoints("192.0.2.50", "192.0.2.60")


def test_link_local_normalisation(monkeypatch):
    monkeypatch.setattr(socket, "if_indextoname", lambda _: "wlan0")
    monkeypatch.setattr(socket, "if_nametoindex", lambda _: 4)
    assert n.validate_host("fe80::1%wlan0") == "fe80::1%4"
    assert n._same("fe80::1%wlan0", "fe80::1%4")
    assert not n._same("fe80::1%wlan0", "fe80::1%5")
    assert n._scoped(("fe80::a", 5201, 0, 4)) == "fe80::a%4"


def test_windows_link_local_owner_needs_the_right_adapter(monkeypatch):
    # psutil gives Windows link-local addresses without the scope.
    def row(address):
        return SimpleNamespace(family=socket.AF_INET6, address=address, netmask=None)

    rows = {"Wi-Fi": [row("fe80::a"), row("2001:db8::a")], "Ethernet": [row("fe80::b")]}
    monkeypatch.setattr(n.psutil, "net_if_addrs", lambda: rows)
    monkeypatch.setattr(
        n.psutil, "net_if_stats", lambda: {name: SimpleNamespace(isup=True) for name in rows}
    )
    monkeypatch.setattr(n, "_index", {"Wi-Fi": 4, "Ethernet": 5}.get)
    monkeypatch.setattr(socket, "if_indextoname", lambda _: "fixture")
    assert n.assigned_device("fe80::a%4") == "Wi-Fi"
    assert n.assigned_device("2001:db8::a") == "Wi-Fi"
    assert n.assigned_device("fe80::b%5") == "Ethernet"
    with pytest.raises(ValueError, match="exactly one"):
        n.assigned_device("fe80::a%5")
    n._check_endpoints("fe80::a%4", "fe80::1%4")
    with pytest.raises(ValueError, match="this computer"):
        n._check_endpoints("fe80::a%4", "fe80::b%5")


def test_reported_link_local_address_takes_the_requested_scope(monkeypatch):
    monkeypatch.setattr(socket, "if_indextoname", lambda _: "fixture")
    path = {"source": "fe80::a%4", "destination": "fe80::1%4"}

    def warnings(source, destination):
        return n.path_warnings(
            path,
            n.restore_scope(source, path["source"]),
            n.restore_scope(destination, path["destination"]),
        )

    assert not warnings("fe80::a", "fe80::1")
    assert not warnings("fe80::a%4", "fe80::1%4")
    for source, destination in (
        ("fe80::b", "fe80::1"),
        ("fe80::a", "fe80::2"),
        ("fe80::a%5", "fe80::1"),
        ("2001:db8::a", "fe80::1"),
        ("192.0.2.1", "192.0.2.2"),
        ("", "fe80::1"),
        (None, 7),
    ):
        assert warnings(source, destination)
    assert n.restore_scope("192.0.2.1", "192.0.2.1") == "192.0.2.1"


@pytest.mark.parametrize(
    "addr", ["::ffff:0.0.0.0", "::ffff:224.0.0.1", "::ffff:255.255.255.255"]
)
def test_reject_mapped_non_unicast(addr):
    with pytest.raises(ValueError):
        n.validate_host(addr)
