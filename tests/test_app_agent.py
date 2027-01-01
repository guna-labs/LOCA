"""Unit and integration tests for AppAgent, tool execution, safety gates, and phrases.

Covers AppAgent tools registration, lazy caching, open_app resolution paths,
open_protected_app confirmation flow, find_app, refresh_apps, phrase routing specificity,
compound all-or-nothing commands, and disabled tools enforcement.
Built in Prompt 6.
"""

import json
from pathlib import Path
import pytest

from loca.agents.app_agent import AppAgent
from loca.agents.launcher import LaunchError
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level, Result
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.utils.config import AppsConfig, BrainConfig, ConfigError, NetworkConfig, Settings, ToolsConfig


FAKE_START_APPS_JSON = json.dumps([
    {"Name": "Google Chrome", "AppID": "Chrome.AUMID"},
    {"Name": "Firefox", "AppID": "Firefox.AUMID"},
    {"Name": "Notepad", "AppID": "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe"},
    {"Name": "Calculator", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
    {"Name": "Settings", "AppID": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"},
    {"Name": "Command Prompt", "AppID": "C:\\Windows\\System32\\cmd.exe"},
    {"Name": "Windows PowerShell", "AppID": "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\powershell.exe"},
    {"Name": "Visual Studio Code", "AppID": "Microsoft.VSCode"},
    {"Name": "Visual Studio 2022", "AppID": "Microsoft.VS2022"},
])


def test_app_agent_tools_specification():
    agent = AppAgent()
    assert agent.name == "apps"
    tools = agent.tools()
    assert len(tools) == 4

    tool_map = {t.name: t for t in tools}
    assert set(tool_map.keys()) == {"open_app", "open_protected_app", "find_app", "refresh_apps"}

    assert tool_map["open_app"].level == Level.CONTROLLED
    assert tool_map["open_protected_app"].level == Level.CRITICAL
    assert tool_map["find_app"].level == Level.SAFE
    assert tool_map["refresh_apps"].level == Level.SAFE

    # Check sensitive=False on app parameters
    assert tool_map["open_app"].params[0].sensitive is False
    assert tool_map["open_protected_app"].params[0].sensitive is False
    assert tool_map["find_app"].params[0].sensitive is False
    assert len(tool_map["refresh_apps"].params) == 0


def test_app_agent_lazy_index_caching():
    list_calls = []

    def fake_lister(stop_flag=None):
        list_calls.append(1)
        return FAKE_START_APPS_JSON

    agent = AppAgent(list_apps_fn=fake_lister)
    assert agent._index is None

    # First call builds index
    idx1 = agent.get_index()
    assert len(idx1) == 9
    assert len(list_calls) == 1

    # Second call uses cache
    idx2 = agent.get_index()
    assert len(list_calls) == 1
    assert idx1 is idx2

    # Force rebuild
    idx3 = agent.get_index(force=True)
    assert len(list_calls) == 2


def test_app_agent_failed_index_build_not_cached():
    attempts = []

    def failing_lister(stop_flag=None):
        attempts.append(1)
        raise LaunchError("PowerShell timeout")

    agent = AppAgent(list_apps_fn=failing_lister)
    with pytest.raises(LaunchError):
        agent.get_index()
    assert agent._index is None
    assert len(attempts) == 1


def test_open_app_resolution_paths():
    launched = []

    def fake_launcher(app_id: str):
        launched.append(app_id)

    def fake_lister(stop_flag=None):
        return FAKE_START_APPS_JSON

    agent = AppAgent(launcher_fn=fake_launcher, list_apps_fn=fake_lister)
    tools = {t.name: t for t in agent.tools()}
    open_tool = tools["open_app"]

    # 1. Match -> launches
    res_chrome = open_tool.handler(app="Google Chrome")
    assert res_chrome.ok is True
    assert res_chrome.needs_device_check is True
    assert "Opening Google Chrome" in res_chrome.message
    assert launched == ["Chrome.AUMID"]

    # 2. Protected query -> refused without launch
    res_cmd = open_tool.handler(app="cmd")
    assert res_cmd.ok is False
    assert "protected tool" in res_cmd.message
    assert "open protected cmd" in res_cmd.message
    assert len(launched) == 1  # Nothing launched

    # 3. Protected matched entry -> refused without launch
    res_cp = open_tool.handler(app="command prompt")
    assert res_cp.ok is False
    assert "protected tool" in res_cp.message
    assert len(launched) == 1

    # 4. Ambiguous -> refused with candidates
    res_vs = open_tool.handler(app="Visual Studio")
    assert res_vs.ok is False
    assert "I found several matches" in res_vs.message
    assert "Visual Studio Code" in res_vs.message or "Visual Studio 2022" in res_vs.message
    assert len(launched) == 1

    # 5. NotFound -> refused with not found message
    res_xyz = open_tool.handler(app="xyzzy")
    assert res_xyz.ok is False
    assert "could not find an app named 'xyzzy'" in res_xyz.message
    assert len(launched) == 1


def test_open_protected_app_confirmation_and_exact_match(tmp_path: Path):
    launched = []

    def fake_launcher(app_id: str):
        launched.append(app_id)

    def fake_lister(stop_flag=None):
        return FAKE_START_APPS_JSON

    db_path = tmp_path / "test_prot.db"
    db = Database(db_path)

    agent = AppAgent(launcher_fn=fake_launcher, list_apps_fn=fake_lister)
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy()

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    # 1. Trigger open_protected_app -> requires confirmation
    results, skipped = orch.handle_text("open protected command prompt")
    assert len(results) == 1
    res = results[0]
    assert res.ok is False
    assert res.awaiting_confirmation is True
    # Verify confirmation text shows typed parameter value
    assert "Confirm: open_protected_app (critical) with arguments {'app': 'command prompt'}." in res.message
    assert "Type yes to run it." in res.message
    assert len(launched) == 0

    # 2. Answering 'no' -> cancelled, nothing launched
    res_no = orch.resolve_confirmation("no")
    assert res_no.ok is False
    assert "Cancelled. Nothing was run." in res_no.message
    assert len(launched) == 0

    # 3. Request again and answer 'yes' -> launches once
    orch.handle_text("open protected command prompt")
    res_yes = orch.resolve_confirmation("yes")
    assert res_yes.ok is True
    assert "Opening Command Prompt" in res_yes.message
    assert launched == ["C:\\Windows\\System32\\cmd.exe"]

    # 4. Request with non-exact name and answer 'yes' -> refused, nothing launched
    orch.handle_text("open protected cmd")
    res_fuzzy_yes = orch.resolve_confirmation("yes")
    assert res_fuzzy_yes.ok is False
    assert "could not find an exact match" in res_fuzzy_yes.message or "Protected apps require an exact name match" in res_fuzzy_yes.message
    assert len(launched) == 1  # Not launched again!

    db.close()


def test_find_app_and_refresh_apps():
    launched = []

    def fake_launcher(app_id: str):
        launched.append(app_id)

    def fake_lister(stop_flag=None):
        return FAKE_START_APPS_JSON

    agent = AppAgent(launcher_fn=fake_launcher, list_apps_fn=fake_lister)
    tools = {t.name: t for t in agent.tools()}

    # find_app
    res_find = tools["find_app"].handler(app="note")
    assert res_find.ok is True
    assert "Notepad" in res_find.message
    assert len(launched) == 0  # Starts nothing

    # Protected apps marked with (protected)
    res_find_ps = tools["find_app"].handler(app="powershell")
    assert res_find_ps.ok is True
    assert "(protected)" in res_find_ps.message
    assert len(launched) == 0

    # refresh_apps
    res_ref = tools["refresh_apps"].handler()
    assert res_ref.ok is True
    assert "Found 9 apps." in res_ref.message
    assert len(launched) == 0


def test_rule_parser_specificity_and_self_check():
    registry = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
    )
    registry.register_agent(CoreAgent(settings=settings, registry=registry))

    from loca.agents.system_windows import SystemWindowsAgent
    registry.register_agent(SystemWindowsAgent())

    agent = AppAgent(list_apps_fn=lambda *a, **kw: FAKE_START_APPS_JSON)
    registry.register_agent(agent)

    parser = RuleParser(registry)
    collisions = parser.self_check()
    assert collisions == []

    # "open task manager" routes to open_task_manager, NOT open_app
    calls_tm = parser.parse("open task manager")
    assert calls_tm is not None and len(calls_tm) == 1
    assert calls_tm[0].tool == "open_task_manager"

    # "open cmd" routes to open_app with app="cmd"
    calls_cmd = parser.parse("open cmd")
    assert calls_cmd is not None and len(calls_cmd) == 1
    assert calls_cmd[0].tool == "open_app"
    assert calls_cmd[0].args == {"app": "cmd"}

    # "open protected cmd" routes to open_protected_app with app="cmd"
    calls_pcmd = parser.parse("open protected cmd")
    assert calls_pcmd is not None and len(calls_pcmd) == 1
    assert calls_pcmd[0].tool == "open_protected_app"
    assert calls_pcmd[0].args == {"app": "cmd"}


def test_app_compounds_refusal_and_fixed_compounds_unchanged(tmp_path: Path):
    launched_apps = []
    launched_system = []

    def fake_app_launcher(app_id: str):
        launched_apps.append(app_id)

    def fake_sys_launcher(target_id: str):
        launched_system.append(target_id)

    apps_data = json.dumps([
        {"Name": "Google Chrome", "AppID": "Chrome.AUMID"},
        {"Name": "Notepad", "AppID": "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe"},
        {"Name": "Tom and Jerry", "AppID": "TomAndJerry.AUMID"},
    ])

    db_path = tmp_path / "test_comp.db"
    db = Database(db_path)

    app_agent = AppAgent(launcher_fn=fake_app_launcher, list_apps_fn=lambda *a, **kw: apps_data)
    from loca.agents.system_windows import SystemWindowsAgent
    sys_agent = SystemWindowsAgent(launcher_fn=fake_sys_launcher)

    registry = Registry()
    registry.register_agent(app_agent)
    registry.register_agent(sys_agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    # (a) "open chrome and open notepad" launches nothing and gives the one-app message
    res_a, _ = orch.handle_text("open chrome and open notepad")
    assert len(res_a) == 1
    assert res_a[0].ok is False
    assert res_a[0].message == "I open one app at a time. Say: open <app>."
    assert len(launched_apps) == 0

    # (b) "open chrome and format the disk" launches nothing and gives the one-app message
    res_b, _ = orch.handle_text("open chrome and format the disk")
    assert len(res_b) == 1
    assert res_b[0].ok is False
    assert res_b[0].message == "I open one app at a time. Say: open <app>."
    assert len(launched_apps) == 0

    # (c) Existing compound behavior with fixed phrases is unchanged
    sys_reg = Registry()
    sys_reg.register_agent(sys_agent)
    sys_parser = RuleParser(sys_reg)
    orch_sys = Orchestrator(
        registry=sys_reg,
        policy=policy,
        history=db,
        parser=sys_parser,
    )
    res_c, _ = orch_sys.handle_text("open task manager and open display settings")
    assert len(res_c) == 2
    assert res_c[0].ok is True
    assert res_c[1].ok is True
    assert launched_system == ["task_manager", "display_settings"]

    # Compound with disabled fixed tool runs nothing (all-or-nothing)
    launched_system.clear()
    orch_dis = Orchestrator(
        registry=sys_reg,
        policy=policy,
        history=db,
        parser=sys_parser,
        disabled_tools={"open_task_manager"},
    )
    res_dis_comp, _ = orch_dis.handle_text("open task manager and open display settings")
    assert len(res_dis_comp) == 1
    assert res_dis_comp[0].ok is False
    assert "The 'open_task_manager' tool has been disabled in config/settings.toml." in res_dis_comp[0].message
    assert len(launched_system) == 0

    # (d) An exact app name containing "and" is still opened
    res_d, _ = orch.handle_text("open tom and jerry")
    assert len(res_d) == 1
    assert res_d[0].ok is True
    assert launched_apps == ["TomAndJerry.AUMID"]

    # Test disabling open_app
    orch_dis_app = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
        disabled_tools={"open_app"},
    )
    res_dis_app, _ = orch_dis_app.handle_text("open chrome")
    assert res_dis_app[0].ok is False
    assert "The 'open_app' tool has been disabled in config/settings.toml." in res_dis_app[0].message

    db.close()


def test_ambiguous_suggested_commands_resolve_to_match_and_duplicates():
    launched = []

    def fake_launcher(app_id: str):
        launched.append(app_id)

    fake_index_json = json.dumps([
        {"Name": "Notepad", "AppID": "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe"},
        {"Name": "Notepad++", "AppID": "NotepadPlusPlus.exe"},
        {"Name": "Visual Studio Code", "AppID": "Microsoft.VSCode"},
        {"Name": "Visual Studio 2022", "AppID": "Microsoft.VS2022"},
        {"Name": "Calendar", "AppID": "Calendar.AUMID.1"},
        {"Name": "Calendar", "AppID": "Microsoft.WindowsCommunicationsApps_8wekyb3d8bbwe!microsoft.windowslive.calendar"},
        {"Name": "Word", "AppID": "Word.AUMID"},
        {"Name": "WordPad", "AppID": "WordPad.AUMID"},
    ])

    agent = AppAgent(launcher_fn=fake_launcher, list_apps_fn=lambda *a, **kw: fake_index_json)
    open_tool = next(t for t in agent.tools() if t.name == "open_app")

    # 1. "notepad" and "Notepad" open Notepad directly without ambiguity dead end
    res_np = open_tool.handler(app="notepad")
    assert res_np.ok is True
    assert "Opening Notepad" in res_np.message
    assert launched[-1] == "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe"

    res_np_caps = open_tool.handler(app="Notepad")
    assert res_np_caps.ok is True
    assert "Opening Notepad" in res_np_caps.message

    res_npp = open_tool.handler(app="notepad++")
    assert res_npp.ok is True
    assert "Opening Notepad++" in res_npp.message
    assert launched[-1] == "NotepadPlusPlus.exe"

    # 2. Duplicate exact names (Calendar): opens first in stable order with note
    res_cal = open_tool.handler(app="calendar")
    assert res_cal.ok is True
    assert "Opening Calendar" in res_cal.message
    assert "(2 entries are named Calendar; opened the first)" in res_cal.message
    assert launched[-1] == "Microsoft.WindowsCommunicationsApps_8wekyb3d8bbwe!microsoft.windowslive.calendar"

    # 3. For every Ambiguous result, every candidate suggested in the message resolves to a Match
    # Query: "visual studio" -> Ambiguous
    res_amb = open_tool.handler(app="visual studio")
    assert res_amb.ok is False
    assert "I found several matches:" in res_amb.message
    prefix = "I found several matches: "
    cands_part = res_amb.message[len(prefix):].split(". Say the exact name")[0]
    candidates = [c.strip() for c in cands_part.split(",")]
    assert len(candidates) >= 2
    for cand in candidates:
        res_cand = open_tool.handler(app=cand)
        assert res_cand.ok is True, f"Suggested candidate '{cand}' did not open! Result: {res_cand}"
        assert f"Opening {cand}" in res_cand.message

    # Query: "word" -> "Word" is exact match, opens Word directly
    res_word = open_tool.handler(app="word")
    assert res_word.ok is True
    assert "Opening Word" in res_word.message


def test_open_protected_app_duplicate_exact_names():
    launched = []

    def fake_launcher(app_id: str):
        launched.append(app_id)

    fake_index_json = json.dumps([
        {"Name": "Command Prompt", "AppID": "C:\\Windows\\System32\\cmd.exe"},
        {"Name": "Command Prompt", "AppID": "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"},
    ])

    agent = AppAgent(launcher_fn=fake_launcher, list_apps_fn=lambda *a, **kw: fake_index_json)
    prot_tool = next(t for t in agent.tools() if t.name == "open_protected_app")

    res = prot_tool.handler(app="command prompt")
    assert res.ok is True
    assert "Opening Command Prompt" in res.message
    assert "(2 entries are named Command Prompt; opened the first)" in res.message
    assert launched == ["Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"]

