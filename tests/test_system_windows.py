"""Unit and integration tests for SystemWindowsAgent and tool disabling.

Covers tool registration, phrase recognition, safety against arbitrary launches,
permission gate bypass checks (CONTROLLED level), disabled tools enforcement,
compound all-or-nothing behavior, and configuration validation.
Built in Prompt 5C.
"""

from pathlib import Path
import pytest

from loca.agents.launcher import LaunchError, TARGETS
from loca.agents.system_windows import SystemWindowsAgent, TARGET_PHRASES
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level, Result, ToolCall
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.utils.config import (
    BrainConfig,
    ConfigError,
    NetworkConfig,
    Settings,
    ToolsConfig,
    validate_tools_config,
)


def make_test_settings(tools_cfg: ToolsConfig) -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
        tools=tools_cfg,
    )


def test_system_windows_agent_specs():
    agent = SystemWindowsAgent()
    assert agent.name == "system_windows"
    assert "Windows" in agent.description

    tools = agent.tools()
    assert len(tools) == 14

    expected_tool_names = {f"open_{t.id}" for t in TARGETS} | {"open_settings_page", "ai_usage"}
    registered_names = {t.name for t in tools}
    assert registered_names == expected_tool_names

    for tool in tools:
        assert tool.needs_admin is False
        assert tool.agent == "system_windows"
        if tool.name == "open_settings_page":
            assert tool.level == Level.SAFE
            assert len(tool.params) == 1
        elif tool.name == "ai_usage":
            assert tool.level == Level.SAFE
            assert len(tool.params) == 0
        else:
            assert tool.level == Level.CONTROLLED
            assert len(tool.params) == 0
            assert len(tool.phrases) >= 2


def test_system_windows_tools_execution_success():
    launched: list[str] = []

    def fake_launcher(target_id: str):
        launched.append(target_id)

    agent = SystemWindowsAgent(launcher_fn=fake_launcher)
    tools = {t.name: t for t in agent.tools()}

    for target in TARGETS:
        tname = f"open_{target.id}"
        spec = tools[tname]
        res = spec.handler()
        assert isinstance(res, Result)
        assert res.ok is True
        assert res.needs_device_check is True
        assert res.tool == tname
        assert target.display_name in res.message
        assert "needs verification on your device" in res.message
        if target.id in ("device_manager", "services"):
            assert res.message == f"Opening {target.display_name}. Windows may ask for your permission. (needs verification on your device)."
        else:
            assert res.message == f"Opening {target.display_name} (needs verification on your device)."

    assert launched == [t.id for t in TARGETS]


def test_system_windows_tools_execution_failure():
    def failing_launcher(target_id: str):
        raise LaunchError(f"Failed to start {target_id}")

    agent = SystemWindowsAgent(launcher_fn=failing_launcher)
    tools = {t.name: t for t in agent.tools()}

    res = tools["open_task_manager"].handler()
    assert isinstance(res, Result)
    assert res.ok is False
    assert "Failed to start task_manager" in res.message


def test_system_windows_elevation_error_and_controlled_level():
    """Prompt 5H: Tests elevation error handling and confirms tools remain CONTROLLED without confirmation."""
    def fake_launcher_740(target_id: str):
        raise LaunchError("Device Manager needs administrator permission and LOCA never elevates. Open it from the Start menu.")

    agent = SystemWindowsAgent(launcher_fn=fake_launcher_740)
    tools = {t.name: t for t in agent.tools()}

    # Both tools remain Level.CONTROLLED, needs_admin=False
    assert tools["open_device_manager"].level == Level.CONTROLLED
    assert tools["open_device_manager"].needs_admin is False
    assert tools["open_services"].level == Level.CONTROLLED
    assert tools["open_services"].needs_admin is False

    # Execution returns plain error message without raw WinError or traceback
    res_dev = tools["open_device_manager"].handler()
    assert res_dev.ok is False
    assert res_dev.message == "Device Manager needs administrator permission and LOCA never elevates. Open it from the Start menu."

    # When run through permission policy with default settings, executes without confirmation prompt
    policy = PermissionPolicy(confirm_controlled=False)
    gate_decision = policy.check(tools["open_device_manager"])
    assert gate_decision.is_allowed is True
    assert gate_decision.needs_confirm is False


def test_rule_parser_phrase_recognition_and_self_check():
    registry = Registry()
    agent = SystemWindowsAgent()
    registry.register_agent(agent)

    parser = RuleParser(registry)
    collisions = parser.self_check()
    assert len(collisions) == 0, f"Collisions found in parser: {collisions}"

    for target_id, phrases in TARGET_PHRASES.items():
        expected_tool = f"open_{target_id}"
        for phrase in phrases:
            calls = parser.parse(phrase)
            assert calls is not None, f"Failed to parse phrase: '{phrase}'"
            assert len(calls) == 1, f"Expected 1 call for '{phrase}', got {len(calls)}"
            assert calls[0].tool == expected_tool


def test_unmapped_and_malicious_commands_do_not_match():
    registry = Registry()
    registry.register_agent(SystemWindowsAgent())
    parser = RuleParser(registry)

    # These must NOT match any tool
    unmapped = [
        "open registry editor",
        "open cmd",
        "open command prompt",
        "open notepad",
        "open powershell",
        "open calc",
        "format the disk",
    ]
    for text in unmapped:
        calls = parser.parse(text)
        assert calls is None or len(calls) == 0, f"Unmapped text unexpectedly matched: '{text}'"

    # Compound injection attempt: "open task manager and format the disk"
    calls = parser.parse("open task manager and format the disk")
    if calls is not None:
        assert len(calls) == 1
        assert calls[0].tool == "open_task_manager"


def test_orchestrator_controlled_level_no_prompt():
    launched: list[str] = []

    def fake_launcher(target_id: str):
        launched.append(target_id)

    registry = Registry()
    agent = SystemWindowsAgent(launcher_fn=fake_launcher)
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        parser=parser,
    )

    # Test all 12 tools through orchestrator
    for target in TARGETS:
        phrase = TARGET_PHRASES[target.id][0]
        results, skipped = orch.handle_text(phrase)
        assert len(results) == 1
        assert results[0].ok is True
        assert results[0].needs_device_check is True
        assert target.display_name in results[0].message

    assert len(launched) == 12


def test_disabled_tool_enforcement_and_history(tmp_path: Path):
    launched: list[str] = []

    def fake_launcher(target_id: str):
        launched.append(target_id)

    db_path = tmp_path / "test_hist.db"
    db = Database(db_path)

    registry = Registry()
    agent = SystemWindowsAgent(launcher_fn=fake_launcher)
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
        disabled_tools={"open_task_manager"},
    )

    # 1. Calling disabled tool
    results, skipped = orch.handle_text("open task manager")
    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].message == "The 'open_task_manager' tool has been disabled in config/settings.toml."
    assert len(launched) == 0  # Not launched!

    # Verify history entry
    entries = db.get_recent(limit=5)
    assert len(entries) == 1
    row = entries[0]
    assert row.tool == "open_task_manager"
    assert row.decision == "refuse"
    assert row.status == "refused"
    assert "disabled in config/settings.toml" in row.message

    # 2. Calling non-disabled tool succeeds
    results2, skipped2 = orch.handle_text("open display settings")
    assert len(results2) == 1
    assert results2[0].ok is True
    assert len(launched) == 1
    assert launched[0] == "display_settings"

    db.close()


def test_disabled_tool_compound_all_or_nothing(tmp_path: Path):
    launched: list[str] = []

    def fake_launcher(target_id: str):
        launched.append(target_id)

    db_path = tmp_path / "test_hist2.db"
    db = Database(db_path)

    registry = Registry()
    agent = SystemWindowsAgent(launcher_fn=fake_launcher)
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
        disabled_tools={"open_task_manager"},
    )

    # Compound command: one disabled, one enabled
    calls = [
        ToolCall(tool="open_display_settings", args={}),
        ToolCall(tool="open_task_manager", args={}),
    ]
    results, skipped = orch.run_calls(calls)
    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].message == "The 'open_task_manager' tool has been disabled in config/settings.toml."
    assert skipped == 1

    # Neither tool should have been launched!
    assert len(launched) == 0

    # History should have refused record
    entries = db.get_recent(limit=5)
    assert len(entries) == 1
    assert entries[0].tool == "open_task_manager"
    assert entries[0].decision == "refuse"
    assert entries[0].status == "refused"

    db.close()


def test_tools_config_validation():
    registered = {"ping", "open_task_manager", "open_display_settings"}

    # Valid config
    s1 = make_test_settings(ToolsConfig(disabled=["open_task_manager"]))
    validate_tools_config(s1, registered)  # Does not raise

    # Empty list
    s2 = make_test_settings(ToolsConfig(disabled=[]))
    validate_tools_config(s2, registered)  # Does not raise

    # Disabled is not a list
    s3 = make_test_settings(ToolsConfig(disabled="open_task_manager"))  # type: ignore
    with pytest.raises(ConfigError) as exc:
        validate_tools_config(s3, registered)
    assert "must be a list" in str(exc.value)

    # Non-string element
    s4 = make_test_settings(ToolsConfig(disabled=[123]))  # type: ignore
    with pytest.raises(ConfigError) as exc:
        validate_tools_config(s4, registered)
    assert "must be a string" in str(exc.value)

    # Unknown tool name
    s5 = make_test_settings(ToolsConfig(disabled=["nonexistent_tool"]))
    with pytest.raises(ConfigError) as exc:
        validate_tools_config(s5, registered)
    assert "unknown tool 'nonexistent_tool'" in str(exc.value)
