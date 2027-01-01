"""Network inspection agent for LOCA.

Provides four read-only network diagnostics tools:
- check_internet: Probes internet reachability and latency via TCP and DNS.
- network_info: Enumerates active network adapters with IPv4 addresses and types.
- wifi_status: Queries current Wi-Fi connection, SSID, signal strength, and radio type.
- check_site: Checks whether a specific public hostname or website is reachable on ports 443/80.

All tools operate at Level.SAFE and require no user confirmation or elevation.
Built in Prompt 8.
"""

from typing import Any, Callable

from loca.agents.network_backend import (
    AdapterInfo,
    NetworkError,
    SiteCheckResult,
    WifiInfo,
    check_site as backend_check_site,
    get_adapters as backend_get_adapters,
    get_internet_status as backend_get_internet_status,
    get_wifi_info as backend_get_wifi_info,
)
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.safety.stop import StopFlag


class NetworkAgent(Agent):
    """Agent providing read-only network diagnostic and reachability tools."""

    def __init__(
        self,
        stop_flag: StopFlag | None = None,
        internet_status_fn: Callable[..., tuple[str, int | None]] | None = None,
        adapters_fn: Callable[..., list[AdapterInfo]] | None = None,
        wifi_info_fn: Callable[..., WifiInfo] | None = None,
        check_site_fn: Callable[..., SiteCheckResult] | None = None,
    ) -> None:
        super().__init__(
            name="network",
            description="Read-only network diagnostics, adapter enumeration, Wi-Fi status, and public site reachability.",
        )
        self._stop_flag = stop_flag
        self._internet_status_fn = internet_status_fn or backend_get_internet_status
        self._adapters_fn = adapters_fn or backend_get_adapters
        self._wifi_info_fn = wifi_info_fn or backend_get_wifi_info
        self._check_site_fn = check_site_fn or backend_check_site

    def tools(self) -> list[ToolSpec]:
        """Returns the four read-only network inspection tools."""
        return [
            ToolSpec(
                name="check_internet",
                description="Checks internet connectivity and latency using direct TCP connections and DNS.",
                level=Level.SAFE,
                handler=self._handle_check_internet,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "am i online",
                    "check internet",
                    "is the internet working",
                    "check my internet connection",
                ),
            ),
            ToolSpec(
                name="network_info",
                description="Lists active network adapters with IP addresses, connection state, and interface types.",
                level=Level.SAFE,
                handler=self._handle_network_info,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "show network adapters",
                    "network info",
                    "show my ip address",
                ),
            ),
            ToolSpec(
                name="wifi_status",
                description="Reports Wi-Fi connection details including SSID, signal strength, and radio type.",
                level=Level.SAFE,
                handler=self._handle_wifi_status,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "wifi status",
                    "which wifi am i connected to",
                    "show wifi details",
                ),
            ),
            ToolSpec(
                name="check_site",
                description="Tests reachability and latency of a public website or host on ports 443 and 80.",
                level=Level.SAFE,
                handler=self._handle_check_site,
                agent=self.name,
                params=(
                    ParamSpec(
                        name="host",
                        type="str",
                        description="Target public domain or host name to check for reachability.",
                        required=True,
                    ),
                ),
                needs_admin=False,
                phrases=(
                    "is {host} reachable",
                    "check site {host}",
                ),
            ),
        ]

    def _handle_check_internet(self, **kwargs: Any) -> Result:
        if self._stop_flag and self._stop_flag.is_set():
            return Result(ok=False, message="Operation stopped.", data={})

        try:
            status_text, latency_ms = self._internet_status_fn()
        except Exception as e:
            return Result(ok=False, message=f"Could not check internet connection: {e}", data={})

        if status_text == "Online":
            latency_str = f" ({latency_ms} ms)" if latency_ms is not None else ""
            msg = f"Online. Internet connection is working{latency_str}."
            return Result(ok=True, message=msg, data={"online": True, "latency_ms": latency_ms})

        return Result(ok=True, message=f"Offline. {status_text}.", data={"online": False, "detail": status_text})

    def _handle_network_info(self, **kwargs: Any) -> Result:
        if self._stop_flag and self._stop_flag.is_set():
            return Result(ok=False, message="Operation stopped.", data={})

        try:
            adapters = self._adapters_fn()
        except NetworkError as e:
            return Result(ok=False, message=str(e), data={})
        except Exception as e:
            return Result(ok=False, message=f"Could not query network adapters: {e}", data={})

        if not adapters:
            return Result(ok=True, message="No network adapters found.", data={"adapters": []})

        lines = ["Network adapters:"]
        for a in adapters:
            status_str = "Connected" if a.is_up else "Disconnected"

            # Tag determination (printed in brackets if certain or virtual, word virtual once)
            if a.virtual_label:
                tag_str = f" [{a.virtual_label}]"
            elif a.adapter_type:
                tag_str = f" [{a.adapter_type}]"
            else:
                tag_str = ""

            # Address formatting (169.254.x.x shown as 'no address assigned', never as IP)
            if a.ipv4:
                if a.ipv4.startswith("169.254."):
                    ip_str = ", no address assigned"
                else:
                    ip_str = f", IPv4: {a.ipv4}"
            else:
                ip_str = ""

            # Speed formatting (filtered: 0, unknown, >= 100,000 Mbps, or 4294 Mbps not shown)
            if a.speed_mbps and a.is_up and a.speed_mbps < 100000 and a.speed_mbps != 4294:
                speed_str = f" ({a.speed_mbps} Mbps)"
            else:
                speed_str = ""

            lines.append(f"- {a.name}{tag_str}: {status_str}{ip_str}{speed_str}")

        adapter_dicts = [
            {
                "name": a.name,
                "is_up": a.is_up,
                "ipv4": a.ipv4,
                "speed_mbps": a.speed_mbps,
                "is_virtual": a.is_virtual,
                "adapter_type": a.adapter_type,
                "virtual_label": a.virtual_label,
            }
            for a in adapters
        ]

        return Result(ok=True, message="\n".join(lines), data={"adapters": adapter_dicts})

    def _handle_wifi_status(self, **kwargs: Any) -> Result:
        if self._stop_flag and self._stop_flag.is_set():
            return Result(ok=False, message="Operation stopped.", data={})

        try:
            info = self._wifi_info_fn(stop_flag=self._stop_flag)
        except Exception:
            return Result(ok=False, message="Could not read Wi-Fi details.", data={"present": True})

        if not info.present or info.state == "no_adapter":
            return Result(ok=True, message="No Wi-Fi adapter found on this system.", data={"present": False})

        if info.state == "disconnected":
            return Result(ok=True, message="Wi-Fi is disconnected.", data={"present": True, "state": "disconnected"})

        if info.error or not info.ssid:
            return Result(
                ok=False,
                message=info.error or "Could not read Wi-Fi details.",
                data={"present": info.present, "error": info.error or "Unknown error"},
            )

        details: list[str] = []
        if info.signal_percent is not None:
            details.append(f"Signal: {info.signal_percent}%")
        if info.band:
            details.append(f"Band: {info.band}")
        if info.radio_type:
            details.append(f"Radio: {info.radio_type}")

        details_str = f" ({', '.join(details)})" if details else ""
        msg = f"Wi-Fi: Connected to '{info.ssid}'{details_str}."
        return Result(
            ok=True,
            message=msg,
            data={
                "present": True,
                "state": "connected",
                "ssid": info.ssid,
                "signal_percent": info.signal_percent,
                "band": info.band,
                "radio_type": info.radio_type,
            },
        )

    def _handle_check_site(self, host: str = "", **kwargs: Any) -> Result:
        if self._stop_flag and self._stop_flag.is_set():
            return Result(ok=False, message="Operation stopped.", data={})

        if not host:
            return Result(ok=False, message="Host parameter is required.", data={})

        clean_host = host.strip().strip("'\"")

        try:
            res = self._check_site_fn(clean_host)
        except NetworkError as e:
            return Result(ok=False, message=str(e), data={"host": clean_host, "error": str(e)})
        except Exception as e:
            return Result(ok=False, message=f"Could not check '{clean_host}': {e}", data={"host": clean_host})

        if res.reachable:
            msg = f"{res.host} is reachable (port {res.port} responded in {res.latency_ms} ms)."
            return Result(
                ok=True,
                message=msg,
                data={
                    "host": res.host,
                    "reachable": True,
                    "port": res.port,
                    "latency_ms": res.latency_ms,
                    "ip": res.ip,
                },
            )

        msg = res.error or f"'{res.host}' is not reachable on ports 443 or 80."
        return Result(
            ok=False,
            message=msg,
            data={"host": res.host, "reachable": False, "ip": res.ip},
        )
