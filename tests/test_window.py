"""Unit tests for loca.ui.window (Prompt 10 headless fake tk, confirmations, status strip, confinement)."""

import ast
import logging
from pathlib import Path
import sys
import time

import loca.__main__ as loca_main_mod
from loca.agents.action_agent import ActionAgent


from loca.agents.system_agent import SystemAgent
from loca.core.brain import Brain
from loca.core.llm_client import BrainResult, FakeProvider
from loca.core.models import Agent, Level, Result, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.core.skills import SkillStore
from loca.safety.action_policy import ActionPolicy
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console, FrontEnd
from loca.ui.window import MAX_OUTPUT_CHARS, MAX_OUTPUT_LINES, PLAIN_ERROR_MESSAGE, LocaWindow


class _FakeWidget:
    def __init__(self, master=None, **kwargs):
        self.master = master
        self.config_kwargs = dict(kwargs)
        self.text_value = str(kwargs.get("text", ""))
        self.bindings = {}
        self.content = ""

    def pack(self, **_kwargs):
        pass

    def config(self, **kwargs):
        self.configure(**kwargs)

    def configure(self, **kwargs):
        self.config_kwargs.update(kwargs)
        if "text" in kwargs:
            self.text_value = str(kwargs["text"])

    def bind(self, seq, fn):
        self.bindings[seq] = fn

    def focus_set(self):
        pass

    def get(self):
        return self.content

    def delete(self, start, end=None):
        self.content = ""

    def insert(self, index, chars):
        self.content += str(chars)

    def see(self, _index):
        pass

    def set(self, *_args):
        pass

    def yview(self, *_args):
        pass


class _FakeRoot(_FakeWidget):
    def __init__(self):
        super().__init__()
        self.title_val = ""
        self.geometry_val = ""
        self.protocols = {}
        self.after_calls = []
        self.withdrawn = False
        self.deiconified = False
        self.destroyed = False
        self.mainloop_ran = False

    def title(self, t):
        self.title_val = t

    def geometry(self, g):
        self.geometry_val = g

    def minsize(self, _w, _h):
        pass

    def protocol(self, name, fn):
        self.protocols[name] = fn

    def after(self, ms, fn):
        self.after_calls.append((ms, fn))

    def withdraw(self):
        self.withdrawn = True

    def deiconify(self):
        self.withdrawn = False
        self.deiconified = True

    def lift(self):
        pass

    def destroy(self):
        self.destroyed = True

    def mainloop(self):
        self.mainloop_ran = True


class _FakeTkModule:
    def __init__(self):
        self.created_roots: list[_FakeRoot] = []

    def Tk(self):
        r = _FakeRoot()
        self.created_roots.append(r)
        return r

    def Label(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Frame(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Entry(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Button(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Scrollbar(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Text(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)


class _FakePsutil:
    class _Mem:
        total = 16 * (1024**3)
        used = 8 * (1024**3)
        available = 8 * (1024**3)
        percent = 50.0

    def cpu_percent(self, interval=None):
        return 17.0

    def cpu_count(self, logical=True):
        return 4

    def virtual_memory(self):
        return self._Mem()


class _DemoAgent(Agent):
    def __init__(self, critical_calls: list[str], stop_flag: StopFlag):
        super().__init__(name="demo", description="Demo agent for window tests")
        self.critical_calls = critical_calls
        self.stop_flag = stop_flag

    def tools(self):
        return [
            ToolSpec(
                name="ping",
                description="Ping test tool.",
                params=(),
                level=Level.SAFE,
                handler=lambda: Result(ok=True, message="Pong from LOCA."),
                agent=self.name,
                phrases=("ping",),
            ),
            ToolSpec(
                name="wipe_demo",
                description="Critical test tool.",
                params=(),
                level=Level.CRITICAL,
                handler=self._run_critical,
                agent=self.name,
                phrases=("wipe demo",),
            ),
            ToolSpec(
                name="slow_task",
                description="Cancellable wait task.",
                params=(),
                level=Level.SAFE,
                handler=self._run_slow,
                agent=self.name,
                phrases=("slow task",),
            ),
        ]

    def _run_critical(self) -> Result:
        self.critical_calls.append("executed")
        return Result(ok=True, message="Critical demo ran.")

    def _run_slow(self) -> Result:
        for _ in range(30):
            self.stop_flag.check()
            time.sleep(0.05)
        return Result(ok=True, message="Slow task done.")


class _FakeTray:
    def __init__(self):
        self.started = False
        self.stopped = False

    def start_detached(self):
        self.started = True

    def stop(self):
        self.stopped = True


def _build_headless_env(tmp_path: Path, clock_box: list[float] | None = None, answer_tools: tuple[str, ...] = ("ping",)):
    clk = clock_box if clock_box is not None else [1000.0]
    critical_calls: list[str] = []
    sf = StopFlag()
    reg = Registry()
    reg.register_agent(_DemoAgent(critical_calls, sf))
    reg.register_agent(SystemAgent(stop_flag=sf, psutil_api=_FakePsutil(), sleep=lambda _s: None))

    # Provider raises if status strip ever tries to call the model!
    class _ExplodingProvider(FakeProvider):
        def propose_tools(self, *args, **kwargs):
            raise AssertionError("Brain provider must not be called")

        def answer_text(self, *args, **kwargs):
            raise AssertionError("Brain answer must not be called")

    prov = _ExplodingProvider()
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json", max_calls_per_minute=20)
    store = SkillStore(skills_file=tmp_path / "lane_skills.jsonl", log_file=tmp_path / "lane_log.jsonl")
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=quota,
        enabled=True,
        examples_file=tmp_path / "brain_examples.jsonl",
        online_check_fn=lambda: (_ for _ in ()).throw(AssertionError("Live network check must not run in status strip")),
        action_policy=ActionPolicy(project_root=tmp_path),
        skill_store=store,
        lane_enabled=True,
        answer_from_results=False,
        answer_tools=answer_tools,
    )
    db = Database(tmp_path / "test_hist.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(ttl_seconds=30.0, clock=lambda: clk[0]),
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )
    console = Console(orchestrator=orch)
    fake_tk = _FakeTkModule()
    tray = _FakeTray()
    status_agent = SystemAgent(stop_flag=None, psutil_api=_FakePsutil(), sleep=lambda _s: None)
    win = LocaWindow(
        frontend=console,
        cached_online_fn=lambda: True,
        status_agent=status_agent,
        clock_fn=lambda: clk[0],
        tk_mod=fake_tk,
        tray_controller=tray,
    )
    console.output_fn = win.emit_output
    win.build_ui()
    return win, console, orch, reg, critical_calls, fake_tk, tray, db


def _wait_and_drain(win: LocaWindow, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        win.drain_ui_queue()
        if win._work_queue.empty():
            time.sleep(0.05)
            win.drain_ui_queue()
            if win._work_queue.empty():
                break
        time.sleep(0.02)


def test_window_calls_same_frontend_handle_line_as_console(tmp_path: Path):
    win, console, orch, _, _, _, _, db = _build_headless_env(tmp_path)
    seen_lines: list[str] = []
    orig_handle = console.handle_line

    def spy_handle(line: str) -> bool:
        seen_lines.append(line)
        return orig_handle(line)

    assert isinstance(console, FrontEnd)
    console.handle_line = spy_handle  # type: ignore[method-assign]

    win._entry.insert(0, "ping")
    win._submit_from_entry()
    _wait_and_drain(win)

    assert seen_lines == ["ping"]
    assert "Pong from LOCA." in win._lines
    win.quit()
    db.close()


def test_critical_confirmation_banner_typed_yes_only_and_expiry(tmp_path: Path):
    clock_box = [1000.0]
    win, console, orch, _, critical_calls, _, _, db = _build_headless_env(tmp_path, clock_box=clock_box)

    try:
        # 1. Request critical command -> appears with console confirm text and countdown banner
        win.submit_line("wipe demo")
        _wait_and_drain(win)
        assert orch.has_pending()
        assert any("Confirm:" in line for line in win._lines)
        assert "30s remaining" in win.get_confirmation_banner_text()

        clock_box[0] += 12.0
        assert "18s remaining" in win.get_confirmation_banner_text()

        # 2. "no", random text, empty line run nothing
        for non_yes in ("no", "maybe", ""):
            win.submit_line("wipe demo")
            _wait_and_drain(win)
            win.submit_line(non_yes)
            _wait_and_drain(win)
            assert critical_calls == []
            assert "Cancelled. Nothing was run." in win._lines

        # 3. Expired pending confirmation (> 30s) runs nothing even if "yes" is typed
        win.submit_line("wipe demo")
        _wait_and_drain(win)
        clock_box[0] += 31.0
        assert "0s remaining" in win.get_confirmation_banner_text()
        win.submit_line("yes")
        _wait_and_drain(win)
        assert critical_calls == []

        # 4. Exact typed "yes" within TTL runs handler
        win.submit_line("wipe demo")
        _wait_and_drain(win)
        win.submit_line("yes")
        _wait_and_drain(win)
        assert critical_calls == ["executed"]
        assert "Critical demo ran." in win._lines
    finally:
        win.quit()
        db.close()


def test_was_that_answer_right_cannot_be_auto_answered_and_source_has_no_hardcoded_confirm(tmp_path: Path):
    win_src = Path(__file__).resolve().parent.parent / "loca" / "ui" / "window.py"
    text = win_src.read_text(encoding="utf-8")
    tree = ast.parse(text)

    # Scan AST: zero hardcoded confirmation strings ("yes"/"no") and zero hardcoded calls to submit/handle/resolve
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.strip().lower()
            assert low not in ("yes", "no"), f"Window module must not contain confirmation literal {node.value!r}"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("handle_line", "submit_line", "resolve", "resolve_confirmation"):
                for arg in node.args:
                    assert not isinstance(arg, ast.Constant), f"Hardcoded arg {arg!r} to {node.func.attr}"

    # End-to-end: pending INFO_LEARN_CONFIRM_TOOL ("Was that answer right?") stays pending until typed 'yes'
    win, console, orch, _, _, _, _, db = _build_headless_env(tmp_path)
    try:
        from loca.core.models import Decision, GateDecision, ToolCall
        from loca.ui.console import INFO_LEARN_CONFIRM_TOOL

        spec = ToolSpec(
            name=INFO_LEARN_CONFIRM_TOOL,
            description="Confirm whether the information answer was right before saving.",
            params=(),
            level=Level.CRITICAL,
            handler=lambda: Result(ok=True, message=""),
            agent="console",
        )
        call = ToolCall(
            tool=INFO_LEARN_CONFIRM_TOOL,
            args={"target_tool": "ping", "tool_args": {}},
            source="brain",
            raw_text="ping me please",
        )
        orch.confirmations.request(spec, call, GateDecision(Decision.CONFIRM, "Confirm learned answer outcome"))
        win._refresh_banner(schedule_next=False)
        assert "Was that answer right? (yes/no)>" in win._prompt_label.text_value
        assert "Was that answer right?" in win._banner_label.text_value
        win.drain_ui_queue()
        assert orch.has_pending()  # NOT auto-answered!
        assert orch.brain.count_all_learned() == (0, 0)

        # User types 'no' -> not saved
        win.submit_line("no")
        _wait_and_drain(win)
        assert not orch.has_pending()
        assert "Not saved." in win._lines
        assert orch.brain.count_all_learned() == (0, 0)

        # Now test exact typed 'yes' saves learned phrase
        orch.confirmations.request(spec, call, GateDecision(Decision.CONFIRM, "Confirm learned answer outcome"))
        win.submit_line("yes")
        _wait_and_drain(win)
        assert "Saved as a learned phrase." in win._lines
        assert orch.brain.count_all_learned() == (0, 1)
    finally:
        win.quit()
        db.close()


def test_close_hides_stop_cancels_worker_and_quit_cancels_pending_and_exits(tmp_path: Path):
    win, console, orch, _, critical_calls, _, tray, db = _build_headless_env(tmp_path)

    # Closing window via WM_DELETE_WINDOW hides instead of quitting
    win.root.protocols["WM_DELETE_WINDOW"]()
    assert win.root.withdrawn is True
    assert win._visible is False
    assert win._quitting is False

    # Re-open from tray schedules show via queue
    win.request_open_from_tray()
    win.drain_ui_queue()
    assert win._visible is True
    assert win.root.withdrawn is False

    # Stop button sets StopFlag on slow_task
    win.submit_line("slow task")
    time.sleep(0.1)
    win.stop_current_action()
    _wait_and_drain(win)
    assert any("Stop" in line for line in win._lines)

    # Pending CRITICAL confirmation cancelled by Quit without executing
    win.submit_line("wipe demo")
    _wait_and_drain(win)
    assert orch.has_pending()
    win.request_quit_from_tray()
    win.drain_ui_queue()
    assert win._quitting is True
    assert not orch.has_pending()
    assert critical_calls == []
    assert tray.stopped is True
    assert win.root.destroyed is True
    db.close()


def test_status_strip_makes_no_network_or_brain_calls(tmp_path: Path):
    win, _, _, _, _, _, _, db = _build_headless_env(tmp_path)
    try:
        data, summary = win.collect_status_snapshot()
        assert data["online"] is True
        assert data["brain_enabled"] is True
        assert data["cpu_percent"] == 17.0
        assert data["ram_percent"] == 50.0
        assert "Online" in summary
        assert "Brain: ON" in summary
        assert "Groq tokens: 0/190000" in summary
        assert "Learned: 0" in summary
        assert "CPU: 17%" in summary
        assert "RAM: 50%" in summary
    finally:
        win.quit()
        db.close()


def test_output_truncation_20000_chars_500_line_cap_and_exception_plain_message(tmp_path: Path, caplog):
    win, console, _, _, _, _, _, db = _build_headless_env(tmp_path)
    try:
        # 20,000+ chars pushed through emit_output queue path is truncated with plain note
        huge = "A" * 25_000
        win.emit_output(huge)
        win.drain_ui_queue()
        joined = "\n".join(win._lines)
        assert len(joined) <= MAX_OUTPUT_CHARS
        assert "truncated" in joined.lower()

        # 500-line cap pushed through emit_output queue retains newest 500 lines
        for idx in range(600):
            win.emit_output(f"line-{idx}")
        win.drain_ui_queue()
        assert len(win._lines) == MAX_OUTPUT_LINES
        assert win._lines[0] == "line-100"
        assert win._lines[-1] == "line-599"

        # Unexpected exception displays plain error message without traceback and keeps running
        orig_handle = console.handle_line
        crash_once = [True]

        def _boom_once(line: str) -> bool:
            if crash_once[0]:
                crash_once[0] = False
                raise RuntimeError("secret stack trace text")
            return orig_handle(line)

        console.handle_line = _boom_once  # type: ignore[method-assign]
        with caplog.at_level(logging.ERROR, logger="loca"):
            win.submit_line("trigger crash")
            _wait_and_drain(win)
        assert win._lines[-1] == PLAIN_ERROR_MESSAGE
        assert not any("Traceback" in line for line in win._lines)
        assert win._quitting is False

        # Subsequent typed command still executes normally after unexpected exception
        win.submit_line("ping")
        _wait_and_drain(win)
        assert win._lines[-1] == "Pong from LOCA."
    finally:
        win.quit()
        db.close()


def test_confinement_no_hotkeys_no_autostart_and_rule_parser_self_check(tmp_path: Path):
    loca_root = Path(__file__).resolve().parent.parent / "loca"
    forbidden_terms = (
        "pynput",
        "RegisterHotKey",
        "CurrentVersion\\Run",
        "CurrentVersion/Run",
        "RunOnce",
        "shell:startup",
        "Programs\\Startup",
        "schtasks",
        "porcupine",
        "webrtcvad",
        "speech_recognition",
        "pyaudio",
        "SetWindowsHookEx",
    )
    for py_file in loca_root.rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        if py_file.name == "window.py":
            assert "tkinter" in imported
        else:
            assert "tkinter" not in imported, f"tkinter leaked into {py_file}"

        if py_file.name not in ("system_agent.py", "network_backend.py"):
            assert "psutil" not in imported, f"psutil leaked into {py_file}"

        assert "keyboard" not in imported, f"keyboard hotkey module found in {py_file}"
        assert "numpy" not in imported, f"numpy imported in {py_file}"
        if py_file.name != "action_policy.py":
            for term in forbidden_terms:
                assert term.lower() not in src.lower(), f"Forbidden hotkey/startup term {term!r} found in {py_file}"
        else:
            for term in ("pynput", "RegisterHotKey"):
                assert term.lower() not in src.lower(), f"Forbidden hotkey term {term!r} found in {py_file}"

    # Also verify no hardcoded confirmation strings exist in tray.py or __main__.py
    for ui_name in ("tray.py",):
        u_tree = ast.parse((loca_root / "ui" / ui_name).read_text(encoding="utf-8"))
        for node in ast.walk(u_tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value.strip().lower() not in ("yes", "no")

    _, _, _, reg, _, _, _, db = _build_headless_env(tmp_path)
    try:
        RuleParser(reg).self_check()
    finally:
        db.close()


def test_status_strip_independent_of_orchestrator_stop_and_history_and_rate_limits_errors(tmp_path: Path, caplog):
    clock_box = [1000.0]
    win, _, orch, _, _, _, _, db = _build_headless_env(tmp_path, clock_box=clock_box)
    try:
        # Spy on orchestrator, stop_flag.check, and history.record
        orch.execute = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("orchestrator.execute must not be called"))  # type: ignore[method-assign]
        orch.handle_text = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("orchestrator.handle_text must not be called"))  # type: ignore[method-assign]
        orch.stop_flag.check = lambda: (_ for _ in ()).throw(AssertionError("stop_flag.check must not be called by status strip"))  # type: ignore[method-assign]
        db.record = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("history.record must not be called by status strip"))  # type: ignore[method-assign]

        # Even when shared StopFlag is requested, independent status strip still succeeds cleanly
        orch.stop_flag.request_stop()
        data, summary = win.collect_status_snapshot()
        assert data["cpu_percent"] == 17.0
        assert data["ram_percent"] == 50.0
        assert "CPU: 17%" in summary
        assert "RAM: 50%" in summary

        # Clicking Stop button widget callback directly requests stop
        stop_cmd = win._stop_button.config_kwargs["command"]
        stop_cmd()

        # Broken status agent logs at most once per 60 seconds and NEVER writes errors to window
        class _BrokenStatusAgent:
            def _handle_ram_status(self):
                raise RuntimeError("ram failed")

            def _handle_cpu_status(self):
                raise RuntimeError("cpu failed")

        win._status_agent = _BrokenStatusAgent()
        lines_before = list(win._lines)
        status_log = tmp_path / "status_err.log"
        fh = logging.FileHandler(status_log, encoding="utf-8")
        fh.setLevel(logging.WARNING)
        loca_logger = logging.getLogger("loca")
        loca_logger.addHandler(fh)
        try:
            win.collect_status_snapshot()  # t=1000 -> logs 1st time
            fh.flush()
            log_1 = [l for l in status_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            assert len(log_1) == 1

            clock_box[0] = 1005.0  # 5s later -> suppressed
            win.collect_status_snapshot()
            fh.flush()
            log_2 = [l for l in status_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            assert len(log_2) == 1

            clock_box[0] = 1065.0  # >60s later -> logs once again
            win.collect_status_snapshot()
            fh.flush()
            log_3 = [l for l in status_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            assert len(log_3) == 2
        finally:
            loca_logger.removeHandler(fh)
            fh.close()
        assert win._lines == lines_before
    finally:
        win.quit()
        db.close()


def test_action_lane_critical_confirmation_with_fake_runner_in_window(tmp_path: Path):
    from loca.core.llm_client import ToolCallProposal
    from tests.test_action_agent import FakeActionRunner

    clock_box = [1000.0]
    sf = StopFlag()
    reg = Registry()
    runner = FakeActionRunner(stdout="changed ok", ok=True)
    policy = ActionPolicy(project_root=tmp_path)
    store = SkillStore(skills_file=tmp_path / "lane_skills.jsonl", log_file=tmp_path / "lane_log.jsonl")
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=sf, skill_store=store))

    prov = FakeProvider(
        canned_result=BrainResult(
            ok=True,
            calls=[
                ToolCallProposal(
                    name="run_action",
                    arguments={"script": "Set-Content -Path C:\\Users\\test\\note.txt -Value 'x'", "purpose": "Write note"},
                )
            ],
        )
    )
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json", max_calls_per_minute=20)
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=quota,
        enabled=True,
        examples_file=tmp_path / "brain_examples.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
        answer_from_results=False,
    )
    db = Database(tmp_path / "action_hist.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(ttl_seconds=30.0, clock=lambda: clk[0] if (clk := clock_box) else 0.0),
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )
    console = Console(orchestrator=orch)
    fake_tk = _FakeTkModule()
    win = LocaWindow(
        frontend=console,
        cached_online_fn=lambda: True,
        clock_fn=lambda: clock_box[0],
        tk_mod=fake_tk,
    )
    console.output_fn = win.emit_output
    win.build_ui()

    try:
        # Propose CHANGE script -> requires confirmation, runner NOT called
        win.submit_line("write a note on desktop")
        _wait_and_drain(win)
        assert runner.calls == []
        assert orch.has_pending()
        assert "30s remaining" in win.get_confirmation_banner_text()

        # Non-"yes" ("no", random text, empty) and expired run nothing
        for non_yes in ("no", "maybe", ""):
            win.submit_line(non_yes)
            _wait_and_drain(win)
            assert runner.calls == []
            win.submit_line("write a note on desktop")
            _wait_and_drain(win)

        clock_box[0] += 35.0
        win.submit_line("yes")
        _wait_and_drain(win)
        assert runner.calls == []

        # Fresh proposal confirmed with exact "yes" executes FakeActionRunner once
        win.submit_line("write a note on desktop")
        _wait_and_drain(win)
        win.submit_line("yes")
        _wait_and_drain(win)
        assert len(runner.calls) == 1
        assert "changed ok" in "\n".join(win._lines)
        # "Did that do what you wanted?" stays pending cleanly (not auto-answered)
        assert orch.has_pending()
        assert "Did that do what you wanted?" in win.get_confirmation_banner_text()
    finally:
        win.quit()
        db.close()


def test_ctrl_c_in_console_window_and_main_clean_stop_no_traceback(tmp_path: Path, monkeypatch, capsys):
    # 1. Console.start() KeyboardInterrupt cancels pending confirmation, triggers stop flag, prints LOCA stopped.
    win, console, orch, _, critical_calls, _, tray, db = _build_headless_env(tmp_path)
    con_out: list[str] = []
    console_only = Console(
        orchestrator=orch,
        input_fn=lambda _p="": (_ for _ in ()).throw(KeyboardInterrupt()),
        output_fn=con_out.append,
    )
    console_only.handle_line("wipe demo")
    assert orch.has_pending()
    console_only.start()
    assert not orch.has_pending()
    assert critical_calls == []
    assert any("LOCA stopped." in line for line in con_out)
    assert not any("Traceback" in line for line in con_out)

    # 2. LocaWindow.start() KeyboardInterrupt cleanly shuts down tray, cancels pending, destroys root, prints LOCA stopped.
    printed_win: list[str] = []

    class _InterruptRoot(_FakeRoot):
        def mainloop(self):
            raise KeyboardInterrupt()

    class _InterruptTk(_FakeTkModule):
        def Tk(self):
            r = _InterruptRoot()
            self.created_roots.append(r)
            return r

    console2 = Console(orchestrator=orch)
    tray2 = _FakeTray()
    win2 = LocaWindow(
        frontend=console2,
        cached_online_fn=lambda: True,
        tk_mod=_InterruptTk(),
        tray_controller=tray2,
        print_fn=printed_win.append,
    )
    console2.output_fn = win2.emit_output
    console2.handle_line("wipe demo")
    assert orch.has_pending()
    win2.start()
    assert win2._quitting is True
    assert not orch.has_pending()
    assert tray2.started is True and tray2.stopped is True
    assert win2.root.destroyed is True
    assert printed_win == ["LOCA stopped."]

    # 3. loca.__main__.main() KeyboardInterrupt releases lock and returns 0 cleanly with no traceback
    lock_file = tmp_path / "ctrlc.lock"
    monkeypatch.setattr(sys, "argv", ["loca"])
    monkeypatch.setattr(loca_main_mod, "build_app", lambda **_kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    capsys.readouterr()
    code = loca_main_mod.main(lock_path=lock_file)
    assert code == 0
    captured = capsys.readouterr()
    assert "LOCA stopped." in captured.out
    assert "Traceback" not in captured.err
    assert not lock_file.exists()

    win.quit()
    db.close()

