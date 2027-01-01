"""Unit tests for loca/agents/network_backend.py.

Tests connectivity probing, 10-second TTL caching, adapter enumeration via psutil,
Wi-Fi parsing via launcher, and SSRF-safe public site reachability.
All network operations are 100% mocked; no real sockets or network calls are made.
Built in Prompt 8.
"""

from collections import namedtuple
import socket
import pytest

from loca.agents import launcher
from loca.agents.network_backend import (
    AdapterInfo,
    NetworkError,
    SiteCheckResult,
    WifiInfo,
    check_site,
    clear_cache,
    dns_works,
    get_adapters,
    get_internet_status,
    get_wifi_info,
    is_online,
)


# Mock psutil structures
snicaddr = namedtuple("snicaddr", ["family", "address", "netmask", "broadcast", "ptp"])
snicstats = namedtuple("snicstats", ["isup", "duplex", "speed", "mtu", "flags"])


class FakeSocket:
    """Mock socket for connection tests."""

    def __init__(self, should_fail: bool = False, fail_ports: tuple[int, ...] = ()):
        self.should_fail = should_fail
        self.fail_ports = fail_ports
        self.connected_endpoints: list[tuple[str, int]] = []
        self.closed = False
        self.timeout: float | None = None

    def settimeout(self, t: float) -> None:
        self.timeout = t

    def connect(self, endpoint: tuple[str, int]) -> None:
        self.connected_endpoints.append(endpoint)
        if self.should_fail or endpoint[1] in self.fail_ports:
            raise OSError("Connection refused or timed out.")

    def close(self) -> None:
        self.closed = True


def test_is_online_success_and_caching(monkeypatch):
    """is_online returns True on first success and caches the result for 10 seconds."""
    # Ensure real socket is not accidentally called
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("Real socket touched!"))

    clear_cache()
    current_time = 100.0

    def fake_now():
        return current_time

    created_sockets: list[FakeSocket] = []

    def mock_socket_fn(*args, **kwargs):
        sock = FakeSocket()
        created_sockets.append(sock)
        return sock

    # First call: not cached, connects to 1.1.1.1:443
    res1 = is_online(timeout=2.0, now_fn=fake_now, socket_fn=mock_socket_fn)
    assert res1 is True
    assert len(created_sockets) == 1
    assert created_sockets[0].connected_endpoints == [("1.1.1.1", 443)]
    assert created_sockets[0].closed is True

    # Second call at +5 seconds: must hit cache and create no new sockets
    current_time = 105.0
    res2 = is_online(timeout=2.0, now_fn=fake_now, socket_fn=mock_socket_fn)
    assert res2 is True
    assert len(created_sockets) == 1

    # Third call at +11 seconds: cache expired (11 > 10s TTL), new probe
    current_time = 111.0
    res3 = is_online(timeout=2.0, now_fn=fake_now, socket_fn=mock_socket_fn)
    assert res3 is True
    assert len(created_sockets) == 2


def test_is_online_all_endpoints_fail(monkeypatch):
    """is_online returns False when all probed endpoints fail."""
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("Real socket touched!"))

    clear_cache()
    created_sockets: list[FakeSocket] = []

    def mock_socket_fn(*args, **kwargs):
        sock = FakeSocket(should_fail=True)
        created_sockets.append(sock)
        return sock

    res = is_online(timeout=1.0, now_fn=lambda: 200.0, socket_fn=mock_socket_fn)
    assert res is False
    # All 3 endpoints should have been tried
    assert len(created_sockets) == 3


def test_dns_works():
    """dns_works verifies name resolution using injected resolver."""
    assert dns_works(getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("93.184.216.34", 80))]) is True

    def fail_resolver(h, p):
        raise socket.gaierror(-2, "Name or service not known")

    assert dns_works(getaddrinfo_fn=fail_resolver) is False


def test_get_internet_status_online():
    """get_internet_status returns Online and latency when online."""
    clear_cache()
    class FakePsutil:
        @staticmethod
        def net_if_addrs():
            return {"Wi-Fi": [snicaddr(socket.AF_INET, "192.168.1.10", None, None, None)]}

        @staticmethod
        def net_if_stats():
            return {"Wi-Fi": snicstats(True, 0, 866, 1500, "")}

    def mock_socket(*args, **kwargs):
        return FakeSocket()

    msg, latency = get_internet_status(
        now_fn=lambda: 100.0,
        socket_fn=mock_socket,
        psutil_module=FakePsutil,
    )
    assert msg == "Online"
    assert latency is not None


def test_get_internet_status_offline_no_adapters():
    """get_internet_status reports no network connection when no adapters are up."""
    class FakePsutil:
        @staticmethod
        def net_if_addrs():
            return {"Ethernet": [snicaddr(socket.AF_INET, "10.0.0.5", None, None, None)]}

        @staticmethod
        def net_if_stats():
            return {"Ethernet": snicstats(False, 0, 0, 1500, "")}

    msg, latency = get_internet_status(psutil_module=FakePsutil)
    assert msg == "No network connection"
    assert latency is None


def test_get_internet_status_offline_with_dns_info():
    """get_internet_status reports adapter up but no internet, stating DNS status."""
    class FakePsutil:
        @staticmethod
        def net_if_addrs():
            return {"Wi-Fi": [snicaddr(socket.AF_INET, "192.168.1.5", None, None, None)]}

        @staticmethod
        def net_if_stats():
            return {"Wi-Fi": snicstats(True, 0, 100, 1500, "")}

    clear_cache()

    # Case A: TCP fails, DNS works
    msg, _ = get_internet_status(
        now_fn=lambda: 300.0,
        socket_fn=lambda *a, **k: FakeSocket(should_fail=True),
        getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("93.184.216.34", 80))],
        psutil_module=FakePsutil,
    )
    assert "no internet reaches out (the DNS works)" in msg

    clear_cache()
    # Case B: TCP fails, DNS fails
    def fail_dns(h, p):
        raise socket.gaierror(-2, "Failed")

    msg2, _ = get_internet_status(
        now_fn=lambda: 400.0,
        socket_fn=lambda *a, **k: FakeSocket(should_fail=True),
        getaddrinfo_fn=fail_dns,
        psutil_module=FakePsutil,
    )
    assert "no internet reaches out (the DNS does not work)" in msg2


def test_get_adapters_filtering_and_classification():
    """get_adapters hides loopback, marks virtual interfaces, and classifies adapter types."""
    class FakePsutil:
        @staticmethod
        def net_if_addrs():
            return {
                "Loopback Pseudo-Interface 1": [snicaddr(socket.AF_INET, "127.0.0.1", None, None, None)],
                "Wi-Fi": [
                    snicaddr(socket.AF_INET, "10.17.38.226", None, None, None),
                    snicaddr(socket.AF_LINK, "00-11-22-33-44-55", None, None, None),
                ],
                "Ethernet 2": [
                    snicaddr(socket.AF_INET, "192.168.56.1", None, None, None),
                ],
                "Local Area Connection* 10": [
                    snicaddr(socket.AF_INET, "169.254.148.109", None, None, None),
                ],
                "Tailscale": [
                    snicaddr(socket.AF_INET, "169.254.83.107", None, None, None),
                ],
                "SuperFast0": [
                    snicaddr(socket.AF_INET, "10.0.0.9", None, None, None),
                ],
            }

        @staticmethod
        def net_if_stats():
            return {
                "Loopback Pseudo-Interface 1": snicstats(True, 0, 0, 1500, ""),
                "Wi-Fi": snicstats(True, 0, 60, 1500, ""),
                "Ethernet 2": snicstats(True, 0, 1000, 1500, ""),
                "Local Area Connection* 10": snicstats(False, 0, 0, 1500, ""),
                "Tailscale": snicstats(True, 0, 4294, 1500, ""),
                "SuperFast0": snicstats(True, 0, 100000, 1500, ""),
            }

    adapters = get_adapters(psutil_module=FakePsutil)
    names = [a.name for a in adapters]

    # 1. Loopback must be hidden
    assert "Loopback Pseudo-Interface 1" not in names

    # 2. Check Wi-Fi (stays physical)
    wifi = next(a for a in adapters if a.name == "Wi-Fi")
    assert wifi.is_up is True
    assert wifi.ipv4 == "10.17.38.226"
    assert wifi.speed_mbps == 60
    assert wifi.is_virtual is False
    assert wifi.adapter_type == "Wi-Fi"
    assert wifi.virtual_label is None

    # 3. Check Ethernet 2 (virtual by 192.168.56.0/24 VirtualBox heuristic)
    eth2 = next(a for a in adapters if a.name == "Ethernet 2")
    assert eth2.is_up is True
    assert eth2.ipv4 == "192.168.56.1"
    assert eth2.is_virtual is True
    assert eth2.virtual_label == "virtual (probably VirtualBox host-only)"
    assert eth2.speed_mbps == 1000

    # 4. Check Local Area Connection* 10 (virtual Wi-Fi Direct, not Ethernet)
    lac = next(a for a in adapters if a.name == "Local Area Connection* 10")
    assert lac.is_virtual is True
    assert lac.virtual_label == "Virtual"
    assert lac.adapter_type == "Virtual"

    # 5. Check Tailscale (speed 4294 filtered out)
    ts = next(a for a in adapters if a.name == "Tailscale")
    assert ts.is_virtual is True
    assert ts.virtual_label == "Virtual"
    assert ts.speed_mbps is None  # 4294 filtered out

    # 6. Check SuperFast0 (speed >= 100,000 Mbps filtered out)
    sf = next(a for a in adapters if a.name == "SuperFast0")
    assert sf.speed_mbps is None  # 100,000 filtered out

    # 7. Verify no MAC address is present on AdapterInfo
    for a in adapters:
        assert not hasattr(a, "mac")
        assert "00-11-22-33-44-55" not in str(a)


def test_get_wifi_info_connected():
    """get_wifi_info parses connected SSID (ignoring AP BSSID), band, signal, and radio type."""
    sample_output = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wireless-AC 9560
    GUID                   : abebf418-aeb1-457e-b5a6-077eab903847
    Physical address       : 58:6c:25:e4:97:4c
    Interface type         : Primary
    State                  : connected
    SSID                   : Office_5G
    AP BSSID               : 00:42:68:cc:ee:10
    Band                   : 2.4 GHz
    Channel                : 6
    Connected Akm-cipher   : [ akm = 00-0f-ac:02, cipher =  00-0f-ac:04 ]
    Network type           : Infrastructure
    Radio type             : 802.11n
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Profile
    Receive rate (Mbps)    : 60
    Transmit rate (Mbps)   : 60
    Signal                 : 67%
    Rssi                   : -70
    Profile                : Office_5G
"""
    wifi = get_wifi_info(launcher_fn=lambda **kw: sample_output)
    assert wifi.present is True
    assert wifi.state == "connected"
    assert wifi.ssid == "Office_5G"
    assert wifi.band == "2.4 GHz"
    assert wifi.signal_percent == 67
    assert wifi.radio_type == "802.11n"
    assert wifi.error is None
    # Verify MAC is not stored in wifi object
    assert "00:42:68:cc:ee:10" not in str(wifi)
    assert "58:6c:25:e4:97:4c" not in str(wifi)


def test_get_wifi_info_location_permission_notice():
    """get_wifi_info detects Windows location permission error and returns exact diagnostic message."""
    fixture_a = (
        "Network shell commands need location permission to access WLAN information.\n"
        "Function WlanQueryInterface returns error 5: The requested operation requires elevation."
    )
    wifi = get_wifi_info(launcher_fn=lambda **kw: fixture_a)
    assert wifi.present is True
    assert wifi.state == "unknown"
    assert wifi.error == (
        "Windows blocks Wi-Fi details for apps unless Location is on: "
        "Settings > Privacy & security > Location. (needs verification on your device)"
    )
    assert wifi.ssid is None
    assert wifi.signal_percent is None


def test_get_wifi_info_disconnected():
    """get_wifi_info identifies disconnected Wi-Fi interface."""
    sample_output = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel Wi-Fi
    State                  : disconnected
    Radio status           : Hardware On, Software On
"""
    wifi = get_wifi_info(launcher_fn=lambda **kw: sample_output)
    assert wifi.present is True
    assert wifi.state == "disconnected"
    assert wifi.ssid is None


def test_get_wifi_info_no_adapter():
    """get_wifi_info identifies systems with 0 wireless interfaces."""
    sample_output = "There is 0 interface on the system."
    wifi = get_wifi_info(launcher_fn=lambda **kw: sample_output)
    assert wifi.present is False
    assert wifi.state == "no_adapter"


def test_get_wifi_info_garbled_output():
    """get_wifi_info safely handles unparseable output without inventing."""
    garbled_output = "Some totally unknown text with no valid interface keys."
    wifi = get_wifi_info(launcher_fn=lambda **kw: garbled_output)
    assert wifi.present is True
    assert wifi.state == "unknown"
    assert wifi.error == "Could not read Wi-Fi details"
    assert wifi.ssid is None
    assert wifi.signal_percent is None


def test_check_site_valid_public_host():
    """check_site succeeds on public host and reports port and latency."""
    created_socks: list[FakeSocket] = []

    def mock_socket(*args, **kwargs):
        s = FakeSocket()
        created_socks.append(s)
        return s

    def mock_dns(host, port):
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    res = check_site("example.com", socket_fn=mock_socket, getaddrinfo_fn=mock_dns)
    assert res.reachable is True
    assert res.host == "example.com"
    assert res.port == 443
    assert res.ip == "93.184.216.34"
    assert res.latency_ms is not None
    assert len(created_socks) == 1
    assert created_socks[0].connected_endpoints == [("93.184.216.34", 443)]


def test_check_site_fallback_to_port_80():
    """check_site tries port 443 first and falls back to port 80 if 443 fails."""
    created_socks: list[FakeSocket] = []

    def mock_socket(*args, **kwargs):
        # Fail port 443, succeed port 80
        s = FakeSocket(fail_ports=(443,))
        created_socks.append(s)
        return s

    def mock_dns(host, port):
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    res = check_site("http-only.example.com", socket_fn=mock_socket, getaddrinfo_fn=mock_dns)
    assert res.reachable is True
    assert res.port == 80
    assert len(created_socks) == 2


def test_check_site_refuses_ssrf_and_local_addresses():
    """check_site strictly refuses loopback, private, link-local, multicast, and reserved addresses."""
    # 1. Localhost string (refused before DNS)
    with pytest.raises(NetworkError, match="Access to local hosts is not allowed"):
        check_site("localhost")

    with pytest.raises(NetworkError, match="Access to local hosts is not allowed"):
        check_site("myserver.local")

    with pytest.raises(NetworkError, match="Access to local hosts is not allowed"):
        check_site("router.internal")

    # 2. Loopback IPv4
    with pytest.raises(NetworkError, match="Loopback addresses are not allowed"):
        check_site("127.0.0.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("127.0.0.1", 0))])

    # 3. Private IPv4 (192.168.x.x, 10.x.x.x, 172.16.x.x)
    with pytest.raises(NetworkError, match="Private network addresses are not allowed"):
        check_site("192.168.1.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("192.168.1.1", 0))])

    with pytest.raises(NetworkError, match="Private network addresses are not allowed"):
        check_site("10.0.0.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("10.0.0.1", 0))])

    # 4. Link-local (169.254.x.x)
    with pytest.raises(NetworkError, match="Link-local addresses are not allowed"):
        check_site("169.254.1.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("169.254.1.1", 0))])

    # 5. Multicast (224.0.0.1)
    with pytest.raises(NetworkError, match="Multicast addresses are not allowed"):
        check_site("224.0.0.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("224.0.0.1", 0))])

    # 6. Reserved (240.0.0.1)
    with pytest.raises(NetworkError, match="Reserved addresses are not allowed"):
        check_site("240.0.0.1", getaddrinfo_fn=lambda h, p: [(2, 1, 6, "", ("240.0.0.1", 0))])


def test_check_site_invalid_hostnames_refused_before_socket():
    """check_site refuses invalid characters, bad lengths, and IPv6 colons before any network call."""
    # Invalid characters (colon in IPv6 ::1, spaces, semicolons)
    with pytest.raises(NetworkError, match="Host contains invalid characters"):
        check_site("::1")

    with pytest.raises(NetworkError, match="Host contains invalid characters"):
        check_site("example .com")

    with pytest.raises(NetworkError, match="Host contains invalid characters"):
        check_site("example.com; rm -rf")

    # Length > 253 characters
    long_host = "a" * 254 + ".com"
    with pytest.raises(NetworkError, match="Invalid host length"):
        check_site(long_host)

    # Empty string
    with pytest.raises(NetworkError, match="Host must be a non-empty string"):
        check_site("")


def test_check_site_unreachable_times_out_gracefully():
    """check_site returns non-reachable SiteCheckResult without raw socket exceptions."""
    def mock_socket(*args, **kwargs):
        return FakeSocket(should_fail=True)

    def mock_dns(host, port):
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    res = check_site("offline-site.example.com", socket_fn=mock_socket, getaddrinfo_fn=mock_dns)
    assert res.reachable is False
    assert res.port is None
    assert "not reachable on ports 443 or 80" in res.error


def test_launcher_read_only_commands_configuration():
    """Verifies that READ_ONLY_COMMANDS in launcher.py has exactly 1 entry for netsh wlan show interfaces."""
    assert hasattr(launcher, "READ_ONLY_COMMANDS")
    ro_cmds = launcher.READ_ONLY_COMMANDS
    assert len(ro_cmds) == 1
    entry = ro_cmds[0]
    assert entry.id == "wifi_interfaces"
    assert entry.rel_path == "System32/netsh.exe"
    assert entry.args == ("wlan", "show", "interfaces")
