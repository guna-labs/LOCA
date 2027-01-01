"""Unit tests for the central orchestrator, safety gating, worker thread, and execution."""

import _thread
import logging
from pathlib import Path
import threading
import time
import pytest

from loca.core.models import Agent, Decision, Level, ParamSpec, Result, ToolCall, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.registry import Registry
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.__main__ import build_app


class FakeAgent(Agent):
    def __init__(self, stop_flag=None):
        super().__init__(name="fake", description="Fake test agent")
        self.stop_flag = stop_flag or StopFlag()
        self.recorded_calls = []
        self.recorded_threads = []

    def _make_handler(self, name):
        def handler(**kwargs):
            self.recorded_calls.append((name, kwargs))
            self.recorded_threads.append(threading.current_thread().name)
            return Result(ok=True, message=f"{name} executed successfully", data=kwargs)
        return handler

    def _wait_handler(self, seconds=1):
        for _ in range(int(seconds * 50)):
            self.stop_flag.check()
            time.sleep(0.02)
        return Result(ok=True, message=f"Waited {seconds}s")

    def _failing_handler(self, **kwargs):
        raise RuntimeError("Simulated crash in handler")

    def _invalid_return_handler(self, **kwargs):
        return "not a Result object"

    def tools(self):
        p_sensitive = ParamSpec(name="password", type="str", description="Secret", sensitive=True)
        p_normal = ParamSpec(name="count", type="int", description="Number", required=False, default=1)
        p_seconds = ParamSpec(name="seconds", type="int", description="Seconds", required=False, default=1)

        return [
            ToolSpec("safe_tool", "Safe tool", (p_normal,), Level.SAFE, self._make_handler("safe_tool"), self.name),
            ToolSpec("controlled_tool", "Controlled tool", (), Level.CONTROLLED, self._make_handler("controlled_tool"), self.name),
            ToolSpec("critical_tool", "Critical tool", (), Level.CRITICAL, self._make_handler("critical_tool"), self.name),
            ToolSpec("blocked_tool", "Blocked tool", (), Level.BLOCKED, self._make_handler("blocked_tool"), self.name),
            ToolSpec("wait_tool", "Wait tool", (p_seconds,), Level.SAFE, self._wait_handler, self.name),
            ToolSpec("failing_tool", "Failing tool", (), Level.SAFE, self._failing_handler, self.name),
            ToolSpec("invalid_ret_tool", "Invalid return tool", (), Level.SAFE, self._invalid_return_handler, self.name),
            ToolSpec("sensitive_tool", "Sensitive tool", (p_sensitive,), Level.SAFE, self._make_handler("sensitive_tool"), self.name),
        ]


def test_safe_run_and_worker_thread():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    res_safe = orch.execute(ToolCall("safe_tool", {"count": 5}))
    assert res_safe.ok is True
    assert res_safe.duration_ms is not None
    assert ("safe_tool", {"count": 5}) in agent.recorded_calls
    # Verify handler executed in worker thread, not main thread
    assert len(agent.recorded_threads) == 1
    assert "Worker" in agent.recorded_threads[0] or agent.recorded_threads[0] != threading.current_thread().name


def test_controlled_and_critical_require_confirmation():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)

    # Default policy: CONTROLLED is allowed without confirmation
    orch_default = Orchestrator(registry=reg)
    res_ctrl_default = orch_default.execute(ToolCall("controlled_tool", {}))
    assert res_ctrl_default.ok is True
    assert ("controlled_tool", {}) in agent.recorded_calls
    agent.recorded_calls.clear()

    # With confirm_controlled=True: CONTROLLED requires confirmation
    policy_confirm = PermissionPolicy(confirm_controlled=True)
    orch = Orchestrator(registry=reg, policy=policy_confirm)

    res_ctrl = orch.execute(ToolCall("controlled_tool", {}))
    assert res_ctrl.ok is False
    assert res_ctrl.awaiting_confirmation is True
    assert "controlled_tool" not in [name for name, _ in agent.recorded_calls]

    # Confirm with yes
    res_confirmed = orch.resolve_confirmation("yes")
    assert res_confirmed.ok is True
    assert ("controlled_tool", {}) in agent.recorded_calls

    # Critical tool
    res_crit = orch.execute(ToolCall("critical_tool", {}))
    assert res_crit.ok is False
    assert res_crit.awaiting_confirmation is True

    # Deny with no
    res_denied = orch.resolve_confirmation("no")
    assert res_denied.ok is False
    assert "critical_tool" not in [name for name, _ in agent.recorded_calls]


def test_blocked_refused_handler_never_called():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    res_block = orch.execute(ToolCall("blocked_tool", {}))
    assert res_block.ok is False
    assert "Refused" in res_block.message or "blocked" in res_block.message.lower()
    assert "blocked_tool" not in [name for name, _ in agent.recorded_calls]


def test_cooperative_cancellation():
    flag = StopFlag()
    agent = FakeAgent(stop_flag=flag)
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg, stop_flag=flag, poll_seconds=0.01)

    # Launch request_stop after 0.05s
    def stop_trigger():
        time.sleep(0.05)
        orch.request_stop()

    threading.Thread(target=stop_trigger, daemon=True).start()
    t0 = time.perf_counter()
    res = orch.execute(ToolCall("wait_tool", {"seconds": 5}))
    duration = time.perf_counter() - t0

    assert res.ok is False
    assert "stop" in res.message.lower() or "cancel" in res.message.lower()
    assert duration < 1.0


def test_history_recording(tmp_path: Path):
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    db = Database(tmp_path / "test.db")
    orch = Orchestrator(registry=reg, db=db)

    orch.execute(ToolCall("safe_tool", {"count": 3}))
    assert db.count() == 1
    recent = db.get_recent(limit=1)[0]
    assert recent.tool == "safe_tool"
    assert recent.args == {"count": 3}
    assert recent.status == "success"
    assert recent.decision == "allow"


def test_invalid_args_never_reach_handler():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    res = orch.execute(ToolCall("safe_tool", {"count": "invalid"}))
    assert res.ok is False
    assert "Cannot run safe_tool" in res.message
    assert len(agent.recorded_calls) == 0


def test_handler_exception_no_traceback_in_message(caplog):
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    with caplog.at_level(logging.ERROR):
        res = orch.execute(ToolCall("failing_tool", {}))

    assert res.ok is False
    assert "Traceback" not in res.message
    assert "failing_tool failed unexpectedly. Details are in the log." in res.message
    assert "Traceback" in caplog.text
    assert "Simulated crash" in caplog.text


def test_invalid_handler_return_handled_gracefully():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    res = orch.execute(ToolCall("invalid_ret_tool", {}))
    assert res.ok is False
    assert "invalid_ret_tool failed unexpectedly" in res.message


def test_sensitive_params_masked_in_log(caplog):
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    with caplog.at_level(logging.INFO):
        res = orch.execute(ToolCall("sensitive_tool", {"password": "SuperSecretPassword123"}))

    assert res.ok is True
    assert "SuperSecretPassword123" not in caplog.text
    assert "***" in caplog.text


def test_run_calls_stops_on_confirmation_and_reports_skipped():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg)

    calls = [
        ToolCall("safe_tool", {"count": 1}),
        ToolCall("critical_tool", {}),  # Needs confirmation
        ToolCall("safe_tool", {"count": 2}),
    ]

    # In Prompt 5F, compound containing CRITICAL tool is refused upfront: nothing runs, no confirmation created
    results, skipped = orch.run_calls(calls)
    assert len(results) == 1
    assert results[0].ok is False
    assert "A command that needs confirmation must be sent on its own. Say each command separately." in results[0].message
    assert skipped == 2
    # No tool was executed
    assert len(agent.recorded_calls) == 0

    # Single critical tool pauses for confirmation as normal
    single_res, single_skip = orch.run_calls([ToolCall("critical_tool", {})])
    assert len(single_res) == 1
    assert single_res[0].awaiting_confirmation is True
    assert single_skip == 0


def test_handle_text():
    agent = FakeAgent()
    reg = Registry()
    reg.register_agent(agent)

    # 1. No parser
    orch_no_parser = Orchestrator(registry=reg)
    res_list, skipped = orch_no_parser.handle_text("help me")
    assert res_list[0].ok is False
    assert "I did not understand that" in res_list[0].message
    assert skipped == 0

    # 2. Parser returning None
    orch_parser_none = Orchestrator(registry=reg, parser=lambda text: None)
    res_list2, skipped2 = orch_parser_none.handle_text("something")
    assert res_list2[0].ok is False
    assert "I did not understand that" in res_list2[0].message

    # 3. Parser returning calls
    orch_parser_ok = Orchestrator(
        registry=reg,
        parser=lambda text: [ToolCall("safe_tool", {"count": 2})] if text == "test" else None,
    )
    res_list3, skipped3 = orch_parser_ok.handle_text("test")
    assert len(res_list3) == 1
    assert res_list3[0].ok is True
    assert skipped3 == 0


def test_builder_stop_wait_within_2s():
    orch, core, console, flag = build_app(poll_seconds=0.01)

    def stopper():
        while orch._active_thread is None or not orch._active_thread.is_alive():
            time.sleep(0.001)
        orch.request_stop()

    threading.Thread(target=stopper, daemon=True).start()
    t0 = time.perf_counter()
    res = orch.execute(ToolCall("wait", {"seconds": 10}))
    duration = time.perf_counter() - t0

    assert res.ok is False
    assert res.message == "Stopped by user."
    assert duration < 2.0


def test_builder_ignoring_handler_grace_and_busy(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    orch, core, console, flag = build_app(
        db=db,
        stop_grace_seconds=0.1,
        poll_seconds=0.01,
    )

    finish_event = threading.Event()
    late_results = []

    def ignoring_handler():
        finish_event.wait(timeout=2.0)
        res = Result(ok=True, message="late result")
        late_results.append(res)
        return res

    class IgnoringAgent(Agent):
        def __init__(self):
            super().__init__(name="ignoring_agent", description="Test agent")

        def tools(self):
            return [
                ToolSpec("ignoring_tool", "Ignores stop flag", (), Level.SAFE, ignoring_handler, self.name)
            ]

    orch.registry.register_agent(IgnoringAgent())

    def stopper():
        while orch._active_thread is None or not orch._active_thread.is_alive():
            time.sleep(0.001)
        orch.request_stop()

    threading.Thread(target=stopper, daemon=True).start()
    res_grace = orch.execute(ToolCall("ignoring_tool", {}))

    assert res_grace.ok is False
    assert res_grace.message == "Stop requested, but ignoring_tool did not stop in time. It may still be running."

    # While thread is alive, new call is refused as busy
    assert orch._active_thread is not None and orch._active_thread.is_alive()
    res_busy = orch.execute(ToolCall("ping", {}))
    assert res_busy.ok is False
    assert "Still waiting for ignoring_tool to finish" in res_busy.message

    # Allow ignoring handler to finish
    finish_event.set()
    orch._active_thread.join(timeout=2.0)

    # After handler finishes, new call works
    res_ping = orch.execute(ToolCall("ping", {}))
    assert res_ping.ok is True
    assert res_ping.message == "pong"

    # Verify history: only records the grace expiry error, NOT the late result
    history_entries = db.get_recent(limit=10)
    ignoring_entries = [e for e in history_entries if e.tool == "ignoring_tool"]
    assert len(ignoring_entries) == 1
    assert ignoring_entries[0].ok == 0
    assert "did not stop in time" in ignoring_entries[0].message


def test_builder_keyboard_interrupt_path():
    orch, core, console, flag = build_app(poll_seconds=0.01)

    interrupted = False

    def interrupt_poll(thread, timeout):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt()
        thread.join(timeout=timeout)

    orch._poll_thread = interrupt_poll
    res = orch.execute(ToolCall("wait", {"seconds": 10}))
    assert res.ok is False
    assert res.message == "Stopped by user."


def test_builder_shared_stop_flag():
    flag = StopFlag()
    orch, core, console, ret_flag = build_app(stop_flag=flag)
    assert orch.stop_flag is flag
    assert orch.stop is flag
    assert core.stop is flag
    assert core.stop_flag is flag
    assert ret_flag is flag

    # Default construction also shares single flag
    orch2, core2, console2, flag2 = build_app()
    assert orch2.stop_flag is core2.stop
    assert orch2.stop is core2.stop_flag
    assert orch2.stop_flag is flag2


# ============================================================================
# INTERRUPT AND STOP CONTROL TESTS (Prompt 3C, Tasks 7, 8, 11)
# ============================================================================

@pytest.mark.parametrize("delay", [0.05, 0.2, 0.5, 1.0])
def test_interrupt_orchestrator_delays(delay, caplog):
    orch, core, console, flag = build_app()
    interrupt_time = [0.0]

    def interrupter():
        while orch._active_thread is None or not orch._active_thread.is_alive():
            time.sleep(0.001)
        time.sleep(delay)
        interrupt_time[0] = time.perf_counter()
        _thread.interrupt_main()

    t = threading.Thread(target=interrupter, daemon=True)
    t.start()

    leaked = False
    with caplog.at_level(logging.WARNING):
        try:
            res = orch.execute(ToolCall("wait", {"seconds": 10}))
            return_time = time.perf_counter()
        except KeyboardInterrupt:
            leaked = True
            res = None
            return_time = time.perf_counter()

    elapsed = return_time - interrupt_time[0] if interrupt_time[0] > 0 else 0.0
    warn_err_logs = [r.message for r in caplog.records if r.levelno >= logging.WARNING]

    assert leaked is False
    assert res is not None
    assert res.ok is False
    assert res.message == "Stopped by user."
    assert elapsed < 1.5
    assert len(warn_err_logs) == 0


def test_interrupt_console_variant(caplog):
    orch, core, console, flag = build_app()
    outputs = []
    console.output_fn = outputs.append
    inputs = iter(["run wait seconds=10", "exit"])
    console.input_fn = lambda prompt: next(inputs)

    def interrupter():
        while orch._active_thread is None or not orch._active_thread.is_alive():
            time.sleep(0.001)
        time.sleep(0.1)
        _thread.interrupt_main()

    threading.Thread(target=interrupter, daemon=True).start()
    leaked = False
    with caplog.at_level(logging.WARNING):
        try:
            console.start()
        except KeyboardInterrupt:
            leaked = True

    warn_err_logs = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert leaked is False
    assert "Stopped by user." in outputs
    assert len(warn_err_logs) == 0


# ============================================================================
# RULE PARSER AND SUGGESTER ORCHESTRATOR TESTS (Prompt 4, Task 22)
# ============================================================================

def test_orchestrator_handle_text_single_and_compound(tmp_path):
    db_path = tmp_path / "test_parser.db"
    db = Database(db_path)
    orch, core, console, flag = build_app(db=db)

    # Single command
    results, skipped = orch.handle_text("ping")
    assert skipped == 0
    assert len(results) == 1
    assert results[0].ok is True
    assert results[0].message == "pong"

    # Compound command
    results, skipped = orch.handle_text("ping and about")
    assert skipped == 0
    assert len(results) == 2
    assert results[0].ok is True
    assert results[0].message == "pong"
    assert results[1].ok is True
    assert "App Name: LOCA" in results[1].message

    # Verify history database rows
    rows = db._conn.execute("SELECT id, tool, ok, source, raw_text, confirmed FROM history ORDER BY id DESC").fetchall()
    # Most recent first: about, ping, ping
    parser_rows = [r for r in rows if r["source"] == "parser"]
    assert len(parser_rows) == 3
    assert parser_rows[0]["tool"] == "about"
    assert parser_rows[0]["raw_text"] == "ping and about"
    assert parser_rows[1]["tool"] == "ping"
    assert parser_rows[1]["raw_text"] == "ping and about"
    assert parser_rows[2]["tool"] == "ping"
    assert parser_rows[2]["raw_text"] == "ping"
    db.close()


def test_orchestrator_handle_text_not_understood_with_and_without_suggestion(tmp_path):
    db_path = tmp_path / "test_unrec.db"
    db = Database(db_path)
    orch, core, console, flag = build_app(db=db)

    # 1. Near miss: with suggestion
    results, skipped = orch.handle_text("pingg")
    assert skipped == 0
    assert len(results) == 1
    assert results[0].ok is False
    expected_msg = "I did not understand that. Type 'help' to see commands.\nDid you mean: \"ping\"?"
    assert results[0].message == expected_msg

    # 2. Unrelated text: without suggestion
    results2, skipped2 = orch.handle_text("completely unrelated random gibberish")
    assert skipped2 == 0
    assert len(results2) == 1
    assert results2[0].ok is False
    assert results2[0].message == "I did not understand that. Type 'help' to see commands."

    # Nothing was executed; history table is empty
    rows = db._conn.execute("SELECT id FROM history").fetchall()
    assert len(rows) == 0
    db.close()


def test_orchestrator_handle_text_critical_chain_stop_and_confirmation(tmp_path):
    db_path = tmp_path / "test_crit.db"
    db = Database(db_path)
    orch, core, console, flag = build_app(db=db)

    # In Prompt 5F: compound command with critical tool is refused upfront
    results, skipped = orch.handle_text("critical demo and about")
    assert len(results) == 1
    assert results[0].ok is False
    assert "A command that needs confirmation must be sent on its own. Say each command separately." in results[0].message
    assert skipped == 1
    assert orch.has_pending() is False

    # Single critical command asks confirmation normally
    res_crit, skip_crit = orch.handle_text("critical demo")
    assert len(res_crit) == 1
    assert res_crit[0].awaiting_confirmation is True
    assert skip_crit == 0
    assert orch.has_pending() is True

    # Confirm action
    res_conf = orch.handle_text("yes")[0][0]
    assert res_conf.ok is True
    assert "critical_demo ran" in res_conf.message

    # Verify history rows: 1 refused compound, 1 confirmed execution
    rows = db._conn.execute("SELECT id, tool, ok, source, raw_text, confirmed FROM history ORDER BY id ASC").fetchall()
    assert len(rows) == 2
    # Row 1: compound refusal
    assert rows[0]["tool"] == "critical_demo"
    assert rows[0]["ok"] == 0
    assert rows[0]["confirmed"] is None
    # Row 2: confirmed single command
    assert rows[1]["tool"] == "critical_demo"
    assert rows[1]["ok"] == 1
    assert rows[1]["source"] == "parser"
    assert rows[1]["raw_text"] == "critical demo"
    assert rows[1]["confirmed"] == 1
    db.close()


def test_orchestrator_handle_text_validation_refusal(tmp_path):
    db_path = tmp_path / "test_val.db"
    db = Database(db_path)
    orch, core, console, flag = build_app(db=db)

    results, skipped = orch.handle_text("wait 99 seconds")
    assert skipped == 0
    assert len(results) == 1
    assert results[0].ok is False
    assert "Cannot run wait:" in results[0].message
    assert "exceeds maximum" in results[0].message

    # History recorded validation failure
    rows = db._conn.execute("SELECT id, tool, ok, source, raw_text, confirmed FROM history ORDER BY id DESC").fetchall()
    assert len(rows) == 1
    assert rows[0]["tool"] == "wait"
    assert rows[0]["source"] == "parser"
    assert rows[0]["raw_text"] == "wait 99 seconds"
    assert rows[0]["ok"] == 0
    db.close()



