"""Network inspection backend for LOCA.

Provides read-only network diagnostics:
- Internet connectivity probing with 10-second TTL caching
- DNS reachability checking
- Network adapter enumeration via psutil (loopback hidden, virtual marked)
- Wi-Fi status inspection via launcher.run_wlan_interfaces
- SSRF-safe public site reachability checking (ports 443 and 80 only)

Confinement:
- socket is imported exclusively in this module across loca/
- psutil is confined to system_agent.py and this module
- process launching is never done here; launcher is used exclusively

Built in Prompt 8.
"""

from dataclasses import dataclass
import ipaddress
import re
import socket
import time
from typing import Any, Callable

import psutil

from loca.agents import launcher
from loca.safety.stop import StopFlag


class NetworkError(Exception):
    """Raised for any network inspection failure or security refusal."""
    pass


@dataclass(frozen=True)
class AdapterInfo:
    name: str
    is_up: bool
    ipv4: str | None
    speed_mbps: int | None
    is_virtual: bool
    adapter_type: str | None = None  # "Wi-Fi", "Ethernet", "Virtual", or None if uncertain
    virtual_label: str | None = None  # e.g. "virtual (probably VirtualBox host-only)"


@dataclass(frozen=True)
class WifiInfo:
    present: bool
    state: str  # "connected", "disconnected", "no_adapter", "unknown"
    ssid: str | None = None
    signal_percent: int | None = None
    band: str | None = None
    radio_type: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class SiteCheckResult:
    host: str
    reachable: bool
    port: int | None
    latency_ms: int | None
    ip: str | None
    error: str | None = None


# Fixed public endpoints for TCP connect checks (no DNS required)
_PING_ENDPOINTS: tuple[tuple[str, int], ...] = (
    ("1.1.1.1", 443),
    ("8.8.8.8", 443),
    ("9.9.9.9", 443),
)

_CACHE_TTL_SECONDS: float = 10.0
_cached_online: bool | None = None
_cached_timestamp: float = -100.0


def clear_cache() -> None:
    """Clears the internal is_online cache (for testing)."""
    global _cached_online, _cached_timestamp
    _cached_online = None
    _cached_timestamp = -100.0


def is_online(
    timeout: float = 3.0,
    now_fn: Callable[[], float] = time.monotonic,
    socket_fn: Callable[..., Any] = socket.socket,
) -> bool:
    """Checks whether the laptop has active internet connectivity via direct TCP connections.

    Tries TCP connects to fixed IP:port endpoints (1.1.1.1:443, 8.8.8.8:443, 9.9.9.9:443).
    Caches the boolean result for 10 seconds.
    """
    global _cached_online, _cached_timestamp

    now = now_fn()
    if _cached_online is not None and (now - _cached_timestamp) < _CACHE_TTL_SECONDS:
        return _cached_online

    timeout_sec = max(0.5, min(float(timeout), 3.0))

    online = False
    for ip, port in _PING_ENDPOINTS:
        sock = None
        try:
            sock = socket_fn(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_sec)
            sock.connect((ip, port))
            online = True
            break
        except Exception:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    _cached_online = online
    _cached_timestamp = now
    return online


def dns_works(
    host: str = "example.com",
    timeout: float = 3.0,
    getaddrinfo_fn: Callable[..., Any] = socket.getaddrinfo,
) -> bool:
    """Checks whether DNS name resolution functions by resolving a fixed public hostname."""
    try:
        res = getaddrinfo_fn(host, 80)
        return bool(res)
    except Exception:
        return False


def get_internet_status(
    timeout: float = 3.0,
    now_fn: Callable[[], float] = time.monotonic,
    socket_fn: Callable[..., Any] = socket.socket,
    getaddrinfo_fn: Callable[..., Any] = socket.getaddrinfo,
    psutil_module: Any = psutil,
) -> tuple[str, int | None]:
    """Evaluates comprehensive network state returning status message and latency in ms.

    Returns:
        (message, latency_ms)
    """
    # 1. Check if any non-loopback adapter is physically up
    ad_list = get_adapters(psutil_module=psutil_module)
    any_up = any(a.is_up for a in ad_list)
    if not any_up:
        return ("No network connection", None)

    # 2. Check if internet reaches out via direct TCP
    timeout_sec = max(0.5, min(float(timeout), 3.0))
    t0 = now_fn()
    online = is_online(timeout=timeout_sec, now_fn=now_fn, socket_fn=socket_fn)
    elapsed_ms = round((now_fn() - t0) * 1000)

    if online:
        return ("Online", elapsed_ms)

    # 3. If offline, test DNS resolution to report precise condition
    dns_ok = dns_works(timeout=timeout_sec, getaddrinfo_fn=getaddrinfo_fn)
    if dns_ok:
        return ("Connected to a network but no internet reaches out (the DNS works)", None)
    return ("Connected to a network but no internet reaches out (the DNS does not work)", None)


_VIRTUAL_NAME_PATTERNS: tuple[str, ...] = (
    "virtualbox",
    "virtual",
    "vbox",
    "vmware",
    "hyper-v",
    "vethernet",
    "wsl",
    "bluetooth",
    "tailscale",
    "tap",
    "npcap",
    "loopback",
    "local area connection*",
)


def get_adapters(psutil_module: Any = psutil) -> list[AdapterInfo]:
    """Enumerates network interfaces using psutil, hiding loopback and marking virtual adapters."""
    try:
        addrs = psutil_module.net_if_addrs()
        stats = psutil_module.net_if_stats()
    except Exception as e:
        raise NetworkError(f"Failed to query network adapters: {e}") from None

    result: list[AdapterInfo] = []

    for name, addr_list in addrs.items():
        name_lower = name.lower()

        # Hide loopback adapter
        if "loopback" in name_lower:
            continue

        # Extract first IPv4 address
        ipv4_addr: str | None = None
        for addr in addr_list:
            if getattr(addr, "family", None) == socket.AF_INET:
                ip_str = getattr(addr, "address", "")
                if ip_str.startswith("127."):
                    continue
                ipv4_addr = ip_str
                break

        # Check adapter statistics & filter speeds (0, unknown, >= 100,000 Mbps, or 4294 Mbps)
        stat = stats.get(name)
        is_up = getattr(stat, "isup", False) if stat else False
        raw_speed = getattr(stat, "speed", 0) if stat else 0
        if raw_speed <= 0 or raw_speed >= 100000 or raw_speed == 4294:
            speed_mbps = None
        else:
            speed_mbps = raw_speed

        # Check if virtual by name keyword
        is_virtual_by_name = any(pat in name_lower for pat in _VIRTUAL_NAME_PATTERNS)

        # Check VirtualBox host-only heuristic by IP range 192.168.56.0/24
        is_vbox_host_only = False
        if ipv4_addr and ipv4_addr.startswith("192.168.56."):
            try:
                is_vbox_host_only = ipaddress.ip_address(ipv4_addr) in ipaddress.ip_network("192.168.56.0/24")
            except ValueError:
                is_vbox_host_only = False

        is_virtual = is_virtual_by_name or is_vbox_host_only
        virtual_label: str | None = None
        if is_vbox_host_only:
            virtual_label = "virtual (probably VirtualBox host-only)"
            adapter_type = virtual_label
        elif is_virtual:
            virtual_label = "Virtual"
            adapter_type = "Virtual"
        elif "wi-fi" in name_lower or "wlan" in name_lower or "wireless" in name_lower:
            adapter_type = "Wi-Fi"
        elif "ethernet" in name_lower or "eth" in name_lower:
            adapter_type = "Ethernet"
        else:
            adapter_type = None

        result.append(
            AdapterInfo(
                name=name,
                is_up=is_up,
                ipv4=ipv4_addr,
                speed_mbps=speed_mbps,
                is_virtual=is_virtual,
                adapter_type=adapter_type,
                virtual_label=virtual_label,
            )
        )

    # Sort stably: real Wi-Fi and Ethernet first, then virtual/other
    result.sort(key=lambda a: (a.is_virtual, not a.is_up, a.name.lower()))
    return result


def get_wifi_info(
    launcher_fn: Callable[..., str] = launcher.run_wlan_interfaces,
    popen_fn: Callable[..., Any] | None = None,
    stop_flag: Any = None,
) -> WifiInfo:
    """Queries and parses active Wi-Fi interface details using netsh wlan show interfaces."""
    try:
        raw_text = launcher_fn(timeout=5.0, popen_fn=popen_fn, stop_flag=stop_flag)
    except Exception:
        return WifiInfo(present=False, state="unknown", error="Could not read Wi-Fi details")

    if not raw_text or not raw_text.strip():
        return WifiInfo(present=False, state="unknown", error="Could not read Wi-Fi details")

    lower_text = raw_text.lower()

    if "location permission" in lower_text or "wlanqueryinterface returns error 5" in lower_text:
        return WifiInfo(
            present=True,
            state="unknown",
            error="Windows blocks Wi-Fi details for apps unless Location is on: Settings > Privacy & security > Location. (needs verification on your device)",
        )

    if "no wireless interface" in lower_text or "there is 0 interface" in lower_text or "no interface" in lower_text:
        return WifiInfo(present=False, state="no_adapter")

    # Parse state
    state = "unknown"
    state_match = re.search(r"^[ \t]*State[ \t]*:[ \t]*([^\r\n]+)", raw_text, re.MULTILINE | re.IGNORECASE)
    if state_match:
        raw_state = state_match.group(1).strip().lower()
        if "disconnected" in raw_state:
            state = "disconnected"
        elif "connected" in raw_state:
            state = "connected"

    # If disconnected or no connection
    if state == "disconnected":
        return WifiInfo(present=True, state="disconnected")

    # Parse exact SSID (must match key 'SSID' exactly, never AP BSSID or BSSID)
    ssid: str | None = None
    for line in raw_text.splitlines():
        parts = line.split(":", 1)
        if len(parts) == 2 and parts[0].strip() == "SSID":
            cand = parts[1].strip()
            if cand and not cand.lower().startswith("bssid"):
                ssid = cand
                break

    # Parse Signal percent
    signal: int | None = None
    signal_match = re.search(r"^[ \t]*Signal[ \t]*:[ \t]*(\d+)%", raw_text, re.MULTILINE | re.IGNORECASE)
    if signal_match:
        try:
            signal = int(signal_match.group(1).strip())
        except ValueError:
            pass

    # Parse Band
    band: str | None = None
    band_match = re.search(r"^[ \t]*Band[ \t]*:[ \t]*([^\r\n]+)", raw_text, re.MULTILINE | re.IGNORECASE)
    if band_match:
        band = band_match.group(1).strip()

    # Parse Radio type
    radio_type: str | None = None
    radio_match = re.search(r"^[ \t]*Radio type[ \t]*:[ \t]*([^\r\n]+)", raw_text, re.MULTILINE | re.IGNORECASE)
    if radio_match:
        radio_type = radio_match.group(1).strip()

    # If state is connected or interface exists, but neither SSID nor signal could be parsed
    if not ssid and signal is None:
        return WifiInfo(present=True, state=state, error="Could not read Wi-Fi details")

    return WifiInfo(
        present=True,
        state=state,
        ssid=ssid,
        signal_percent=signal,
        band=band,
        radio_type=radio_type,
    )


def check_site(
    host: str,
    timeout: float = 3.0,
    socket_fn: Callable[..., Any] = socket.socket,
    getaddrinfo_fn: Callable[..., Any] = socket.getaddrinfo,
) -> SiteCheckResult:
    """Verifies public website reachability on port 443 or 80 with strict SSRF protections."""
    if not host or not isinstance(host, str):
        raise NetworkError("Host must be a non-empty string.")

    trimmed = host.strip()
    if not (1 <= len(trimmed) <= 253):
        raise NetworkError(f"Invalid host length ({len(trimmed)}). Must be between 1 and 253 characters.")

    if not re.match(r"^[a-zA-Z0-9.-]+$", trimmed):
        raise NetworkError(f"Host contains invalid characters: '{trimmed}'. Only letters, digits, dots, and hyphens are allowed.")

    if ".." in trimmed or trimmed.startswith(".") or trimmed.endswith(".") or trimmed.startswith("-") or trimmed.endswith("-"):
        raise NetworkError(f"Invalid host format: '{trimmed}'.")

    lowered = trimmed.lower()
    if lowered == "localhost" or lowered.endswith(".local") or lowered.endswith(".internal"):
        raise NetworkError(f"Access to local hosts is not allowed: '{trimmed}'.")

    # Resolve host name to IP addresses
    try:
        addr_info = getaddrinfo_fn(trimmed, None)
    except Exception:
        raise NetworkError(f"Could not resolve host: '{trimmed}'.") from None

    if not addr_info:
        raise NetworkError(f"Could not resolve host: '{trimmed}'.")

    resolved_ips: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in addr_info:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            raise NetworkError(f"Invalid resolved IP address: '{ip_str}'.")

        if ip_obj.is_loopback:
            raise NetworkError(f"Loopback addresses are not allowed: '{trimmed}' resolves to {ip_str}.")
        if ip_obj.is_link_local:
            raise NetworkError(f"Link-local addresses are not allowed: '{trimmed}' resolves to {ip_str}.")
        if ip_obj.is_multicast:
            raise NetworkError(f"Multicast addresses are not allowed: '{trimmed}' resolves to {ip_str}.")
        if ip_obj.is_reserved or ip_obj.is_unspecified:
            raise NetworkError(f"Reserved addresses are not allowed: '{trimmed}' resolves to {ip_str}.")
        if ip_obj.is_private:
            raise NetworkError(f"Private network addresses are not allowed: '{trimmed}' resolves to {ip_str}.")

        resolved_ips.append(ip_str)

    target_ip = resolved_ips[0]
    timeout_sec = max(0.5, min(float(timeout), 3.0))

    # Try port 443 first, then fallback to port 80
    for port in (443, 80):
        sock = None
        t0 = time.monotonic()
        try:
            sock = socket_fn(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_sec)
            sock.connect((target_ip, port))
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            return SiteCheckResult(
                host=trimmed,
                reachable=True,
                port=port,
                latency_ms=elapsed_ms,
                ip=target_ip,
            )
        except Exception:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    return SiteCheckResult(
        host=trimmed,
        reachable=False,
        port=None,
        latency_ms=None,
        ip=target_ip,
        error=f"'{trimmed}' ({target_ip}) is not reachable on ports 443 or 80.",
    )
