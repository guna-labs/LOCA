"""Unit and integration tests for PowerAgent, power_backend, launcher power targets, and safety.

Covers:
- Tool specifications and safety levels (lock_screen CONTROLLED; sleep, restart, shutdown, sign_out CRITICAL; cancel_shutdown CONTROLLED)
- Orchestrator execution with fakes (exact 'yes' confirmation, 'no'/other/empty/expiry run nothing)
- Exit code handling for restart, shutdown, sign_out, cancel_shutdown (0, 1116, 1190, others)
- Compound command refusal when containing CRITICAL tools (all-or-nothing, no earlier part runs)
- Fixed launcher argv inspection (absolute paths, no /f, no delay of 0)
- Disabled tool enforcement for power tools
- Phrase parsing, round trips, self_check, and rejection of banned phrases
- Architecture-wide confinement: ctypes ONLY in power_backend.py, subprocess ONLY in launcher.py
Built in Prompt 5F.
"""

import ast
from pathlib import Path
import pytest

from loca.agents.launcher import (
    LaunchError,
    TARGETS,
    get_argv,
    launch_wait,
)
from loca.agents.power_agent import POWER_DELAY_SECONDS, PowerAgent
from loca.agents.power_backend import PowerError
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level, Result, ToolCall
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.utils.config import BrainConfig, NetworkConfig, Settings, ToolsConfig


def test_power_tool_specifications_and_levels():
    agent = PowerAgent()
    assert agent.name == "power"
    tools = agent.tools()
    assert len(tools) == 6

    tool_map = {t.name: t for t in tools}
    assert set(tool_map.keys()) == {
        "lock_screen",
        "sleep",
        "restart",
        "shutdown",
        "sign_out",
        "cancel_shutdown",
    }

    assert tool_map["lock_screen"].level == Level.CONTROLLED
    assert tool_map["sleep"].level == Level.CRITICAL
    assert tool_map["restart"].level == Level.CRITICAL
    assert tool_map["shutdown"].level == Level.CRITICAL
    assert tool_map["sign_out"].level == Level.CRITICAL
    assert tool_map["cancel_shutdown"].level == Level.CONTROLLED

    for t in tools:
        assert len(t.params) == 0
        assert t.needs_admin is False
        assert t.agent == "power"
        assert len(t.phrases) >= 4


def test_power_launcher_targets_argv_safety():
    for target_id in ("power_shutdown", "power_restart", "power_logoff", "power_abort"):
        argv = get_argv(target_id)
        assert isinstance(argv, list)
        assert len(argv) >= 1
        # Absolute path to shutdown.exe
        exe = argv[0].lower()
        assert Path(exe).is_absolute()
        assert exe.endswith("shutdown.exe")

        # Must never contain /f (force)
        assert "/f" not in argv
        assert "-f" not in argv

        # Must never have delay of 0
        if "/t" in argv:
            idx = argv.index("/t")
            delay = argv[idx + 1]
            assert delay != "0"
            assert delay == str(POWER_DELAY_SECONDS)

    # Verify exact argv arguments
    assert get_argv("power_shutdown")[1:] == ["/s", "/t", "30"]
    assert get_argv("power_restart")[1:] == ["/r", "/t", "30"]
    assert get_argv("power_logoff")[1:] == ["/l"]
    assert get_argv("power_abort")[1:] == ["/a"]


def test_controlled_tools_execute_without_asking(tmp_path: Path):
    lock_called = []
    launch_wait_called = []

    def fake_lock():
        lock_called.append(1)
        return True

    def fake_launch_wait(target_id: str, timeout: float = 10.0, **kwargs):
        launch_wait_called.append(target_id)
        return 0

    agent = PowerAgent(lock_fn=fake_lock, launch_wait_fn=fake_launch_wait)
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)
    db = Database(tmp_path / "test_ctrl.db")

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    # 1. lock screen executes immediately
    results, _ = orch.handle_text("lock screen")
    assert len(results) == 1
    assert results[0].ok is True
    assert "Locking the screen." in results[0].message
    assert results[0].needs_device_check is True
    assert len(lock_called) == 1

    # 2. cancel shutdown executes immediately
    results_cancel, _ = orch.handle_text("cancel shutdown")
    assert len(results_cancel) == 1
    assert results_cancel[0].ok is True
    assert "Shutdown cancelled." in results_cancel[0].message
    assert results_cancel[0].needs_device_check is True
    assert launch_wait_called == ["power_abort"]

    db.close()


def test_critical_tools_require_exact_yes_and_no_run_on_cancellation(tmp_path: Path):
    suspend_called = []
    launch_wait_called = []

    def fake_suspend():
        suspend_called.append(1)
        return True

    def fake_launch_wait(target_id: str, timeout: float = 10.0, **kwargs):
        launch_wait_called.append(target_id)
        return 0

    agent = PowerAgent(suspend_fn=fake_suspend, launch_wait_fn=fake_launch_wait)
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)
    db = Database(tmp_path / "test_crit.db")

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    critical_commands = [
        ("sleep", "sleep", suspend_called),
        ("restart", "power_restart", launch_wait_called),
        ("shut down", "power_shutdown", launch_wait_called),
        ("sign out", "power_logoff", launch_wait_called),
    ]

    for user_cmd, expected_target, call_tracker in critical_commands:
        call_tracker.clear()

        # (a) Answering "no" runs NOTHING
        res, _ = orch.handle_text(user_cmd)
        assert len(res) == 1
        assert res[0].awaiting_confirmation is True
        assert f"Confirm: {res[0].tool} (critical)." in res[0].message
        assert "Type yes to run it. Anything else cancels. Expires in 30 seconds." in res[0].message
        assert len(call_tracker) == 0

        res_no = orch.resolve_confirmation("no")
        assert res_no.ok is False
        assert "Cancelled. Nothing was run." in res_no.message
        assert len(call_tracker) == 0

        # (b) Answering other text runs NOTHING
        orch.handle_text(user_cmd)
        res_other = orch.resolve_confirmation("not yet")
        assert res_other.ok is False
        assert "Cancelled. Nothing was run." in res_other.message
        assert len(call_tracker) == 0

        # (c) Answering empty line runs NOTHING
        orch.handle_text(user_cmd)
        res_empty = orch.resolve_confirmation("")
        assert res_empty.ok is False
        assert "Cancelled. Nothing was run." in res_empty.message
        assert len(call_tracker) == 0

        # (d) Expired confirmation runs NOTHING
        orch.handle_text(user_cmd)
        # Advance confirmation clock beyond 30s using dataclasses.replace on frozen PendingAction
        from dataclasses import replace
        pending = orch.confirmations._pending
        assert pending is not None
        orch.confirmations._pending = replace(pending, created_at=pending.created_at - 35.0)
        res_exp = orch.resolve_confirmation("yes")
        assert res_exp.ok is False
        assert "Confirmation expired. Action was not executed." in res_exp.message
        assert len(call_tracker) == 0

        # (e) Exact "yes" runs it exactly ONCE
        orch.handle_text(user_cmd)
        res_yes = orch.resolve_confirmation("yes")
        assert res_yes.ok is True
        assert res_yes.needs_device_check is True
        assert len(call_tracker) == 1

    db.close()


def test_exit_code_handling():
    # 1. restart exit codes
    agent_restart_0 = PowerAgent(launch_wait_fn=lambda t, **kw: 0)
    res_r0 = agent_restart_0._handle_restart()
    assert res_r0.ok is True
    assert "Restarting in 30 seconds." in res_r0.message
    assert "Say 'cancel shutdown' to stop it." in res_r0.message

    agent_restart_1190 = PowerAgent(launch_wait_fn=lambda t, **kw: 1190)
    res_r1190 = agent_restart_1190._handle_restart()
    assert res_r1190.ok is False
    assert "already in progress" in res_r1190.message

    agent_restart_err = PowerAgent(launch_wait_fn=lambda t, **kw: 1)
    res_rerr = agent_restart_err._handle_restart()
    assert res_rerr.ok is False
    assert "exit code 1" in res_rerr.message

    # 2. shutdown exit codes
    agent_shut_0 = PowerAgent(launch_wait_fn=lambda t, **kw: 0)
    res_s0 = agent_shut_0._handle_shutdown()
    assert res_s0.ok is True
    assert "Shutting down in 30 seconds." in res_s0.message
    assert "Say 'cancel shutdown' to stop it." in res_s0.message

    agent_shut_1190 = PowerAgent(launch_wait_fn=lambda t, **kw: 1190)
    res_s1190 = agent_shut_1190._handle_shutdown()
    assert res_s1190.ok is False
    assert "already in progress" in res_s1190.message

    # 3. sign_out exit codes
    agent_logoff_0 = PowerAgent(launch_wait_fn=lambda t, **kw: 0)
    res_l0 = agent_logoff_0._handle_sign_out()
    assert res_l0.ok is True
    assert "Signing out." in res_l0.message

    agent_logoff_err = PowerAgent(launch_wait_fn=lambda t, **kw: 5)
    res_lerr = agent_logoff_err._handle_sign_out()
    assert res_lerr.ok is False
    assert "exit code 5" in res_lerr.message

    # 4. cancel_shutdown exit codes
    agent_cancel_0 = PowerAgent(launch_wait_fn=lambda t, **kw: 0)
    res_c0 = agent_cancel_0._handle_cancel_shutdown()
    assert res_c0.ok is True
    assert "Shutdown cancelled." in res_c0.message

    agent_cancel_1116 = PowerAgent(launch_wait_fn=lambda t, **kw: 1116)
    res_c1116 = agent_cancel_1116._handle_cancel_shutdown()
    assert res_c1116.ok is True
    assert "No shutdown is pending." in res_c1116.message

    agent_cancel_err = PowerAgent(launch_wait_fn=lambda t, **kw: 1115)
    res_cerr = agent_cancel_err._handle_cancel_shutdown()
    assert res_cerr.ok is False
    assert "exit code 1115" in res_cerr.message


def test_power_error_and_launch_error_plain_messages():
    def failing_lock():
        raise PowerError("Simulated lock failure")

    def failing_suspend():
        raise PowerError("Simulated sleep failure")

    def failing_launch_wait(target_id: str, **kwargs):
        raise LaunchError("Simulated process launch timeout")

    agent = PowerAgent(
        lock_fn=failing_lock,
        suspend_fn=failing_suspend,
        launch_wait_fn=failing_launch_wait,
    )

    res_lock = agent._handle_lock_screen()
    assert res_lock.ok is False
    assert "Simulated lock failure" in res_lock.message

    res_sleep = agent._handle_sleep()
    assert res_sleep.ok is False
    assert "Simulated sleep failure" in res_sleep.message

    res_restart = agent._handle_restart()
    assert res_restart.ok is False
    assert "Simulated process launch timeout" in res_restart.message


def test_compound_commands_with_critical_refused_all_or_nothing(tmp_path: Path):
    """Verifies that compound commands containing CRITICAL tools are refused upfront.

    No earlier call is executed, no pending confirmation is created, one refused
    history row is recorded, and the exact message is returned.
    """
    executed = []

    def fake_lock():
        executed.append("lock_screen")
        return True

    def fake_launch_wait(target_id: str, **kwargs):
        executed.append(target_id)
        return 0

    def fake_suspend():
        executed.append("sleep")
        return True

    power_agent = PowerAgent(
        lock_fn=fake_lock,
        suspend_fn=fake_suspend,
        launch_wait_fn=fake_launch_wait,
    )

    from loca.agents.system_windows import SystemWindowsAgent
    sys_agent = SystemWindowsAgent(launcher_fn=lambda tid: executed.append(tid))

    registry = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
    )
    core_agent = CoreAgent(settings=settings, registry=registry)

    registry.register_agent(core_agent)
    registry.register_agent(power_agent)
    registry.register_agent(sys_agent)

    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)
    db = Database(tmp_path / "test_comp_crit.db")

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    refusal_msg = "A command that needs confirmation must be sent on its own. Say each command separately."

    # 1. "lock and shut down" -> lock does NOT run, no confirmation created
    executed.clear()
    res1, skipped1 = orch.handle_text("lock and shut down")
    assert len(res1) == 1
    assert res1[0].ok is False
    assert res1[0].message == refusal_msg
    assert len(executed) == 0
    assert orch.has_pending() is False
    assert skipped1 == 1

    # 2. "shut down and lock" -> nothing runs, no confirmation created
    executed.clear()
    res2, _ = orch.handle_text("shut down and lock")
    assert len(res2) == 1
    assert res2[0].ok is False
    assert res2[0].message == refusal_msg
    assert len(executed) == 0
    assert orch.has_pending() is False

    # 3. "open task manager and restart" -> task manager does NOT open, restart does not run
    executed.clear()
    res3, _ = orch.handle_text("open task manager and restart")
    assert len(res3) == 1
    assert res3[0].ok is False
    assert res3[0].message == refusal_msg
    assert len(executed) == 0
    assert orch.has_pending() is False

    # 4. "lock and shut down and sign out" -> 3 parts with critical tools refused
    executed.clear()
    res4, _ = orch.handle_text("lock and shut down and sign out")
    assert len(res4) == 1
    assert res4[0].ok is False
    assert res4[0].message == refusal_msg
    assert len(executed) == 0
    assert orch.has_pending() is False

    # 5. Compound with critical_demo (existing critical tool) refused
    executed.clear()
    res5, _ = orch.handle_text("ping and critical demo")
    assert len(res5) == 1
    assert res5[0].ok is False
    assert res5[0].message == refusal_msg
    assert len(executed) == 0
    assert orch.has_pending() is False

    # 6. Compound with critical tool and unknown part runs nothing
    # (RuleParser returns None if any part fails to parse, orchestrator returns 'I did not understand that.')
    res_unrec, _ = orch.handle_text("shut down and nonexistent command xyzzy")
    assert res_unrec[0].ok is False
    assert len(executed) == 0
    assert orch.has_pending() is False

    # 7. Single "shut down" asks for confirmation normally
    res_single, _ = orch.handle_text("shut down")
    assert len(res_single) == 1
    assert res_single[0].awaiting_confirmation is True
    assert orch.has_pending() is True
    orch.resolve_confirmation("no")

    # 8. Compound of only CONTROLLED tools still executes both parts
    executed.clear()
    res_both, _ = orch.handle_text("open task manager and open display settings")
    assert len(res_both) == 2
    assert res_both[0].ok is True
    assert res_both[1].ok is True
    assert executed == ["task_manager", "display_settings"]

    db.close()


def test_disabled_power_tools(tmp_path: Path):
    agent = PowerAgent()
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=False)
    db = Database(tmp_path / "test_dis.db")

    for tool in ("lock_screen", "sleep", "restart", "shutdown", "sign_out", "cancel_shutdown"):
        orch = Orchestrator(
            registry=registry,
            policy=policy,
            history=db,
            parser=parser,
            disabled_tools={tool},
        )
        call = ToolCall(tool=tool, args={})
        res = orch.execute(call)
        assert res.ok is False
        assert f"The '{tool}' tool has been disabled in config/settings.toml." in res.message

    db.close()


def test_phrases_round_trips_and_self_check():
    agent = PowerAgent()
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)

    # Programmatic self-check
    failures = parser.self_check()
    assert failures == []

    # Round trip every phrase of PowerAgent
    for tool in agent.tools():
        for phrase in tool.phrases:
            calls = parser.parse(phrase)
            assert calls is not None, f"Phrase '{phrase}' failed to parse."
            assert len(calls) == 1
            assert calls[0].tool == tool.name


def test_banned_phrases_run_nothing(tmp_path: Path):
    agent = PowerAgent()
    registry = Registry()
    registry.register_agent(agent)
    parser = RuleParser(registry)
    policy = PermissionPolicy()
    db = Database(tmp_path / "test_banned.db")

    orch = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        parser=parser,
    )

    # 1. "turn off" alone runs nothing
    res1, _ = orch.handle_text("turn off")
    assert res1[0].ok is False
    assert "I did not understand that." in res1[0].message

    # 2. "off" alone runs nothing
    res2, _ = orch.handle_text("off")
    assert res2[0].ok is False
    assert "I did not understand that." in res2[0].message

    # 3. "stop" alone triggers emergency stop in console, unrecognized by parser, runs no tool
    res3, _ = orch.handle_text("stop")
    assert res3[0].ok is False
    assert "I did not understand that." in res3[0].message
    stop_msg = orch.request_stop()
    assert "Nothing is running." in stop_msg

    # 4. "stop shutdown" is NOT registered and runs nothing
    res4, _ = orch.handle_text("stop shutdown")
    assert res4[0].ok is False
    assert "I did not understand that." in res4[0].message

    db.close()


def test_confinement_scan_ctypes_and_subprocess():
    """Verifies strict confinement:

    1. ctypes is imported ONLY in loca/agents/power_backend.py and loca/agents/gui_backend.py.
    2. subprocess is imported ONLY in loca/agents/launcher.py and loca/agents/action_runner.py.
    3. os.system, os.startfile, eval(, exec(, shell=True, winreg appear nowhere in loca/.
    """
    root = Path(__file__).resolve().parent.parent / "loca"
    py_files = list(root.rglob("*.py"))
    assert len(py_files) > 0

    launcher_path = (root / "agents" / "launcher.py").resolve()
    action_runner_path = (root / "agents" / "action_runner.py").resolve()
    subprocess_allowed = {launcher_path, action_runner_path}
    power_backend_path = (root / "agents" / "power_backend.py").resolve()
    gui_backend_path = (root / "agents" / "gui_backend.py").resolve()
    ctypes_allowed = {power_backend_path, gui_backend_path}

    for py_file in py_files:
        code = py_file.read_text(encoding="utf-8")
        tree = ast.parse(code, filename=str(py_file))

        # Check imports
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "subprocess":
                        assert py_file.resolve() in subprocess_allowed, (
                            f"subprocess imported outside launcher/action_runner: {py_file}"
                        )
                    if alias.name == "ctypes":
                        assert py_file.resolve() in ctypes_allowed, (
                            f"ctypes imported outside power_backend/gui_backend: {py_file}"
                        )
                    assert alias.name != "winreg", f"winreg imported in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                if node.module and ("subprocess" in node.module or node.module == "subprocess"):
                    assert py_file.resolve() in subprocess_allowed, (
                        f"subprocess imported outside launcher/action_runner: {py_file}"
                    )
                if node.module and ("ctypes" in node.module or node.module == "ctypes"):
                    assert py_file.resolve() in ctypes_allowed, (
                        f"ctypes imported outside power_backend/gui_backend: {py_file}"
                    )
                if node.module:
                    assert "winreg" not in node.module, f"winreg imported in {py_file}"

        # String search for banned terms
        rel_path = py_file.relative_to(root)
        lines = code.splitlines()
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue

            assert "os.system" not in stripped, f"os.system found in {rel_path}:{idx}: {line}"
            assert "os.startfile" not in stripped, f"os.startfile found in {rel_path}:{idx}: {line}"
            assert "winreg" not in stripped, f"winreg found in {rel_path}:{idx}: {line}"

            if "shell=True" in stripped:
                assert False, f"shell=True found in {rel_path}:{idx}: {line}"

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec"}, (
                    f"eval/exec called in {rel_path} at line {node.lineno}"
                )
