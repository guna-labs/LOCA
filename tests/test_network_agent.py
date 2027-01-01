"""Unit tests for loca/agents/network_agent.py.

Verifies:
- All four network tools are Level.SAFE and execute without confirmation.
- RuleParser parses all registered phrases without ambiguity or collisions.
- Settings-based tool disabling blocks network tools properly.
- Descriptions for tools and parameters meet length requirements (>= 20 chars).
- Output messages adhere to formatting specifications with no leaked secrets or raw exceptions.
All operations are 100% mocked; no real sockets or network calls are made.
Built in Prompt 8.
"""

import pytest

from loca.agents.network_agent import NetworkAgent
from loca.agents.network_backend import AdapterInfo, NetworkError, SiteCheckResult, WifiInfo
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level, ToolCall
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.utils.config import BrainConfig, NetworkConfig, Settings, ToolsConfig


def _make_test_agent(
    stop_flag: StopFlag | None = None,
    internet_status: tuple[str, int | None] = ("Online", 25),
    adapters: list[AdapterInfo] | None = None,
    wifi_info: WifiInfo | None = None,
    site_result: SiteCheckResult | None = None,
) -> NetworkAgent:
    default_adapters = adapters if adapters is not None else [
        AdapterInfo("Wi-Fi", True, "192.168.1.50", 866, False, "Wi-Fi"),
        AdapterInfo("Ethernet", False, None, None, False, "Ethernet"),
        AdapterInfo("vEthernet (Default Switch)", True, "172.28.16.1", None, True, "Virtual"),
    ]
    default_wifi = wifi_info if wifi_info is not None else WifiInfo(
        present=True,
        state="connected",
        ssid="HomeNet_5G",
        signal_percent=88,
        band="2.4 GHz",
        radio_type="802.11ax",
    )
    default_site = site_result if site_result is not None else SiteCheckResult(
        host="example.com",
        reachable=True,
        port=443,
        latency_ms=35,
        ip="93.184.216.34",
    )

    return NetworkAgent(
        stop_flag=stop_flag,
        internet_status_fn=lambda: internet_status,
        adapters_fn=lambda: default_adapters,
        wifi_info_fn=lambda **kw: default_wifi,
        check_site_fn=lambda host: default_site,
    )


def test_tool_and_param_descriptions_length():
    """All network tools and parameters have descriptions >= 20 characters."""
    agent = _make_test_agent()
    tools = agent.tools()
    assert len(tools) == 4

    for t in tools:
        assert len(t.description) >= 20, f"Tool '{t.name}' description too short: {len(t.description)}"
        assert t.level == Level.SAFE
        assert t.needs_admin is False
        for p in t.params:
            assert len(p.description) >= 20, f"Param '{p.name}' in tool '{t.name}' description too short: {len(p.description)}"


def test_network_tools_run_without_confirmation():
    """Network tools are SAFE and execute directly without confirmation prompt through orchestrator."""
    reg = Registry()
    agent = _make_test_agent()
    reg.register_agent(agent)
    policy = PermissionPolicy(confirm_controlled=True)
    orch = Orchestrator(registry=reg, policy=policy)

    for tool_name, args in [
        ("check_internet", {}),
        ("network_info", {}),
        ("wifi_status", {}),
        ("check_site", {"host": "example.com"}),
    ]:
        res = orch.execute(ToolCall(tool=tool_name, args=args))
        assert res.ok is True, f"Tool '{tool_name}' failed: {res.message}"
        assert orch.has_pending() is False
        assert res.message != ""


def test_parser_and_phrases_self_check():
    """RuleParser matches all defined phrases for network tools with zero registry conflicts."""
    reg = Registry()
    agent = _make_test_agent()
    reg.register_agent(agent)
    parser = RuleParser(reg)

    conflicts = parser.self_check()
    assert conflicts == []

    # Test phrase parsing
    test_cases = [
        ("am i online", "check_internet", {}),
        ("check internet", "check_internet", {}),
        ("is the internet working", "check_internet", {}),
        ("check my internet connection", "check_internet", {}),
        ("show network adapters", "network_info", {}),
        ("network info", "network_info", {}),
        ("show my ip address", "network_info", {}),
        ("wifi status", "wifi_status", {}),
        ("which wifi am i connected to", "wifi_status", {}),
        ("show wifi details", "wifi_status", {}),
        ("is example.com reachable", "check_site", {"host": "example.com"}),
        ("check site python.org", "check_site", {"host": "python.org"}),
    ]

    for phrase, expected_tool, expected_args in test_cases:
        calls = parser.parse(phrase)
        assert len(calls) == 1, f"Failed to parse phrase: '{phrase}'"
        assert calls[0].tool == expected_tool
        assert calls[0].args == expected_args


def test_check_internet_online_and_offline():
    """check_internet reports plain text for both online and offline states."""
    agent_online = _make_test_agent(internet_status=("Online", 42))
    res_online = agent_online._handle_check_internet()
    assert res_online.ok is True
    assert "Online. Internet connection is working (42 ms)." in res_online.message

    agent_offline = _make_test_agent(internet_status=("No network connection", None))
    res_offline = agent_offline._handle_check_internet()
    assert res_offline.ok is True
    assert "Offline. No network connection." in res_offline.message


def test_network_info_output_formatting():
    """network_info presents clean adapter list without MAC addresses, marking virtual interfaces."""
    fixtures = [
        AdapterInfo("Ethernet 2", True, "192.168.56.1", 1000, True, "virtual (probably VirtualBox host-only)", "virtual (probably VirtualBox host-only)"),
        AdapterInfo("Wi-Fi", True, "10.17.38.226", 60, False, "Wi-Fi"),
        AdapterInfo("Ethernet", False, "169.254.86.14", None, False, "Ethernet"),
        AdapterInfo("Local Area Connection* 10", False, "169.254.148.109", None, True, "Virtual", "Virtual"),
        AdapterInfo("Tailscale", True, "169.254.83.107", None, True, "Virtual", "Virtual"),
        AdapterInfo("UnknownCard", False, None, None, False, None),
    ]
    agent = _make_test_agent(adapters=fixtures)
    res = agent._handle_network_info()
    assert res.ok is True
    msg = res.message

    # (a) Ethernet 2 marked virtual (probably VirtualBox host-only)
    assert "- Ethernet 2 [virtual (probably VirtualBox host-only)]: Connected, IPv4: 192.168.56.1 (1000 Mbps)" in msg

    # (b) Real Wi-Fi stays physical
    assert "- Wi-Fi [Wi-Fi]: Connected, IPv4: 10.17.38.226 (60 Mbps)" in msg

    # (c) 169.254.x.x address shown as 'no address assigned', never as an IP
    assert "- Ethernet [Ethernet]: Disconnected, no address assigned" in msg
    assert "- Local Area Connection* 10 [Virtual]: Disconnected, no address assigned" in msg
    assert "- Tailscale [Virtual]: Connected, no address assigned" in msg
    assert "169.254" not in msg

    # (d) Type tag comes from name only when certain, otherwise no tag
    assert "- UnknownCard: Disconnected" in msg

    # (e) Word virtual appears once, never duplicated
    assert "[Virtual] (Virtual)" not in msg
    import re
    for line in msg.splitlines():
        virtual_words = re.findall(r"\bvirtual\b", line, re.IGNORECASE)
        assert len(virtual_words) <= 1, f"Duplicate 'virtual' in line: {line}"


def test_wifi_status_states():
    """wifi_status handles connected, disconnected, no adapter, and location blocked states plainly."""
    # 1. Connected with Band and Radio
    agent_conn = _make_test_agent(wifi_info=WifiInfo(True, "connected", "MyOffice", 92, "2.4 GHz", "802.11ax"))
    res_conn = agent_conn._handle_wifi_status()
    assert res_conn.ok is True
    assert res_conn.message == "Wi-Fi: Connected to 'MyOffice' (Signal: 92%, Band: 2.4 GHz, Radio: 802.11ax)."

    # 2. Location permission blocked (Fixture A)
    loc_err = (
        "Windows blocks Wi-Fi details for apps unless Location is on: "
        "Settings > Privacy & security > Location. (needs verification on your device)"
    )
    agent_loc = _make_test_agent(wifi_info=WifiInfo(True, "unknown", error=loc_err))
    res_loc = agent_loc._handle_wifi_status()
    assert res_loc.ok is False
    assert res_loc.message == loc_err

    # 3. Disconnected
    agent_disc = _make_test_agent(wifi_info=WifiInfo(True, "disconnected"))
    res_disc = agent_disc._handle_wifi_status()
    assert res_disc.ok is True
    assert res_disc.message == "Wi-Fi is disconnected."

    # 4. No adapter
    agent_no = _make_test_agent(wifi_info=WifiInfo(False, "no_adapter"))
    res_no = agent_no._handle_wifi_status()
    assert res_no.ok is True
    assert res_no.message == "No Wi-Fi adapter found on this system."

    # 5. Generic unreadable error
    agent_err = _make_test_agent(wifi_info=WifiInfo(True, "unknown", error="Could not read Wi-Fi details"))
    res_err = agent_err._handle_wifi_status()
    assert res_err.ok is False
    assert res_err.message == "Could not read Wi-Fi details"


def test_check_site_results():
    """check_site formats reachable and unreachable sites cleanly without raw socket exceptions."""
    # 1. Reachable
    agent_ok = _make_test_agent(site_result=SiteCheckResult("example.com", True, 443, 38, "93.184.216.34"))
    res_ok = agent_ok._handle_check_site("example.com")
    assert res_ok.ok is True
    assert res_ok.message == "example.com is reachable (port 443 responded in 38 ms)."

    # 2. Unreachable
    agent_unreach = _make_test_agent(
        site_result=SiteCheckResult("bad.example.com", False, None, None, "1.2.3.4", "'bad.example.com' is not reachable on ports 443 or 80.")
    )
    res_unreach = agent_unreach._handle_check_site("bad.example.com")
    assert res_unreach.ok is False
    assert res_unreach.message == "'bad.example.com' is not reachable on ports 443 or 80."

    # 3. Security refusal from backend
    def raise_security_refusal(h):
        raise NetworkError("Access to local hosts is not allowed: 'localhost'.")

    agent_refusal = NetworkAgent(check_site_fn=raise_security_refusal)
    res_refusal = agent_refusal._handle_check_site("localhost")
    assert res_refusal.ok is False
    assert res_refusal.message == "Access to local hosts is not allowed: 'localhost'."


def test_disabled_network_tools_blocked():
    """Disabled network tools in settings are refused by the orchestrator."""
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
        tools=ToolsConfig(disabled=["check_internet", "wifi_status"]),
    )
    reg = Registry()
    agent = _make_test_agent()
    reg.register_agent(agent)
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        disabled_tools=set(settings.tools.disabled),
    )

    res1 = orch.execute(ToolCall(tool="check_internet", args={}))
    assert res1.ok is False
    assert "disabled" in res1.message.lower()

    res2 = orch.execute(ToolCall(tool="wifi_status", args={}))
    assert res2.ok is False
    assert "disabled" in res2.message.lower()

    # Enabled tool still works
    res3 = orch.execute(ToolCall(tool="network_info", args={}))
    assert res3.ok is True


def test_stop_flag_honored_by_network_agent():
    """Network agent tools return stopped result when stop_flag is set."""
    stop_flag = StopFlag()
    stop_flag.set()
    agent = _make_test_agent(stop_flag=stop_flag)

    for handler, kwargs in [
        (agent._handle_check_internet, {}),
        (agent._handle_network_info, {}),
        (agent._handle_wifi_status, {}),
        (agent._handle_check_site, {"host": "example.com"}),
    ]:
        res = handler(**kwargs)
        assert res.ok is False
        assert "stopped" in res.message.lower()


def test_security_constraints_and_clean_registry():
    """Verifies banned functions/libraries and clean registry self_check."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    loca_dir = root / "loca"

    banned_terms = [
        "os.system",
        "os.startfile",
        "eval(",
        "exec(",
        "shell=True",
        "winreg",
        "shutil.rmtree",
    ]

    for py_file in loca_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for term in banned_terms:
            assert term not in text, f"Banned term '{term}' found in {py_file}"

    reg = Registry()
    reg.register_agent(_make_test_agent())
    parser = RuleParser(reg)
    assert parser.self_check() == []
