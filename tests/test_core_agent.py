"""Unit tests for the CoreAgent built-in tools (help, ping, about, wait, critical_demo)."""

from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level
from loca.core.registry import Registry
from loca.safety.stop import StopFlag
from loca.utils.config import BrainConfig, NetworkConfig, Settings


def test_core_agent_tools_execution():
    fake_key = "gsk_" + "FakeKeyForTesting1234567890"
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
        provider_keys={"groq": fake_key},
    )
    reg = Registry()
    stop_flag = StopFlag()
    agent = CoreAgent(settings=settings, registry=reg, stop_flag=stop_flag)
    reg.register_agent(agent)

    # 1. Ping test
    res_ping = agent._handle_ping()
    assert res_ping.ok is True
    assert res_ping.message == "pong"
    assert res_ping.verified is True
    assert res_ping.needs_device_check is False

    # 2. Help test
    res_help = agent._handle_help()
    assert res_help.ok is True
    assert "Available tools:" in res_help.message
    assert "ping:" in res_help.message
    assert "about:" in res_help.message
    assert "help:" in res_help.message
    assert "wait:" in res_help.message
    assert "critical_demo:" in res_help.message

    # 3. About test
    res_about = agent._handle_about()
    assert res_about.ok is True
    assert "App Name: LOCA" in res_about.message
    assert "Registered Tools: 5" in res_about.message
    assert "Brain: groq (key: set, model: not set)" in res_about.message

    # Crucial security check: fake key must NEVER appear in message or data
    assert fake_key not in res_about.message
    assert fake_key not in str(res_about.data)

    # 4. Critical demo test
    res_crit = agent._handle_critical_demo()
    assert res_crit.ok is True
    assert "critical_demo ran" in res_crit.message

    # 5. Wait test
    res_wait = agent._handle_wait(seconds=1)
    assert res_wait.ok is True
    assert "Waited 1 seconds" in res_wait.message

    # Wait bounds validation
    res_wait_low = agent._handle_wait(seconds=0)
    assert res_wait_low.ok is False
    assert "between 1 and 30" in res_wait_low.message

    res_wait_high = agent._handle_wait(seconds=35)
    assert res_wait_high.ok is False
    assert "between 1 and 30" in res_wait_high.message


def test_core_agent_tool_specifications():
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    reg = Registry()
    agent = CoreAgent(settings=settings, registry=reg)
    tools = agent.tools()
    assert len(tools) == 5
    tool_map = {t.name: t for t in tools}
    assert set(tool_map.keys()) == {"help", "ping", "about", "wait", "critical_demo"}

    assert tool_map["ping"].level == Level.SAFE
    assert tool_map["about"].level == Level.SAFE
    assert tool_map["help"].level == Level.SAFE
    assert tool_map["wait"].level == Level.SAFE
    assert tool_map["critical_demo"].level == Level.CRITICAL

    for t in tools:
        assert t.agent == "core"
        assert t.needs_admin is False


def test_core_agent_phrases_exist():
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    reg = Registry()
    agent = CoreAgent(settings=settings, registry=reg)
    tool_map = {t.name: t for t in agent.tools()}

    assert tool_map["help"].phrases == ("what can you do", "list commands")
    assert tool_map["ping"].phrases == ("ping", "are you there", "are you alive")
    assert tool_map["about"].phrases == ("about", "about loca", "who are you", "what are you")
    assert tool_map["wait"].phrases == (
        "wait {seconds} seconds",
        "wait {seconds} second",
        "wait for {seconds} seconds",
        "wait for {seconds} second",
        "wait {seconds}",
    )
    assert tool_map["critical_demo"].phrases == ("critical demo", "do the critical demo")
