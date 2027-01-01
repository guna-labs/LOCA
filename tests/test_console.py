"""Unit tests for interactive console interface and startup --check flag."""

from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import sys
import pytest

from loca.__main__ import build_app, main as loca_main
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.storage.db import Database, HistoryEntry
from loca.ui.console import Console, parse_run_command
from loca.utils.config import BrainConfig, NetworkConfig, Settings


class PathTestAgent(Agent):
    def __init__(self):
        super().__init__(name="path_agent", description="Path test agent")
        self.received_path = None

    def _handle_path(self, path: str) -> Result:
        self.received_path = path
        return Result(ok=True, message=f"Path received: {path}")

    def tools(self):
        return [
            ToolSpec(
                name="open_file",
                description="Open path",
                params=(ParamSpec(name="path", type="str", description="Path"),),
                level=Level.SAFE,
                handler=self._handle_path,
                agent=self.name,
            )
        ]


class MonitoredAgent(Agent):
    def __init__(self):
        super().__init__(name="monitored", description="Monitored agent")
        self.call_count = 0

    def _handle_test(self) -> Result:
        self.call_count += 1
        return Result(ok=True, message="monitored action executed")

    def tools(self):
        return [
            ToolSpec(
                name="mon_tool",
                description="Monitored tool",
                params=(),
                level=Level.SAFE,
                handler=self._handle_test,
                agent=self.name,
            )
        ]


def run_session(inputs: list[str], extra_agent=None, db=None) -> tuple[list[str], CoreAgent, Agent | None, Orchestrator]:
    outputs = []
    input_iter = iter(inputs)

    def mock_input(prompt: str) -> str:
        try:
            return next(input_iter)
        except StopIteration:
            raise EOFError()

    def mock_output(msg: str):
        outputs.append(msg)

    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    database = db or Database(":memory:")
    orch, core, console, flag = build_app(settings=settings, db=database)
    if extra_agent:
        orch.registry.register_agent(extra_agent)

    console.input_fn = mock_input
    console.output_fn = mock_output
    console.start()
    return outputs, core, extra_agent, orch


def test_console_help_and_tools():
    outputs, _, _, _ = run_session(["help", "tools", "exit"])
    full_text = "\n".join(outputs)
    assert "Name" in full_text
    assert "Level" in full_text
    assert "Description" in full_text
    assert "ping" in full_text
    assert "about" in full_text
    assert "wait" in full_text
    assert "critical_demo" in full_text
    assert "forget last" in full_text
    assert "forget <exact sentence>" in full_text
    assert "details" in full_text
    assert "Goodbye!" in outputs[-1]


def test_console_run_ping_and_about():
    outputs, _, _, _ = run_session(["run ping", "run about", "exit"])
    assert "pong" in outputs
    about_text = "\n".join(outputs)
    assert "App Name: LOCA" in about_text
    assert "Registered Tools: 65" in about_text


def test_console_bad_arguments():
    outputs, _, _, _ = run_session(["run ping extra=1", "exit"])
    assert any("Cannot run ping: Unknown argument 'extra'" in line for line in outputs)


def test_console_unknown_tool_with_suggestion():
    outputs, _, _, _ = run_session(["run pin", "exit"])
    assert any("Unknown tool 'pin'." in line and "Did you mean: ping?" in line for line in outputs)


def test_console_unrecognized_text():
    outputs, _, _, _ = run_session(["what is the weather", "exit"])
    assert any("I did not understand that. Type 'help' to see commands." in line for line in outputs)


def test_console_windows_path_with_spaces_and_backslashes():
    agent = PathTestAgent()
    path_arg = r'C:\Users\test user\Documents\My Project\file.txt'
    command = f'run open_file path="{path_arg}"'
    outputs, _, _, _ = run_session([command, "exit"], extra_agent=agent)
    assert agent.received_path == path_arg
    assert any(f"Path received: {path_arg}" in line for line in outputs)


def test_console_confirmation_case_insensitive_yes():
    # Test YES and "  yes  "
    for yes_str in ["YES", "  yes  "]:
        outputs, _, _, _ = run_session(["run critical_demo", yes_str, "exit"])
        full_text = "\n".join(outputs)
        assert "Confirm: critical_demo (critical)" in full_text
        assert "critical_demo ran" in full_text


def test_console_confirmation_cancelling_inputs_and_handlers_never_called():
    cancelling_inputs = ["ping", "help", "history", "stop", "run ping", "no", "y", "", "run mon_tool"]
    for cancel_input in cancelling_inputs:
        agent = MonitoredAgent()
        database = Database(":memory:")
        outputs, _, _, orch = run_session(
            ["run critical_demo", cancel_input, "exit"],
            extra_agent=agent,
            db=database,
        )
        full_text = "\n".join(outputs)
        assert "Confirm: critical_demo (critical)" in full_text
        assert "Cancelled. Nothing was run." in full_text
        # Handler was never called
        assert agent.call_count == 0
        assert "pong" not in outputs
        # History verification: critical_demo was recorded as cancelled with confirmed=0, and NO row exists for cancel_input
        entries = database.get_recent(limit=10)
        assert len(entries) == 1
        assert entries[0].tool == "critical_demo"
        assert entries[0].status == "cancelled"
        assert entries[0].confirmed == 0


def test_console_history_columns_and_local_time():
    database = Database(":memory:")
    # Insert known UTC timestamp: 2026-11-15 04:00:00 UTC
    utc_str = "2026-11-15T04:00:00+00:00"
    long_msg = "A" * 70
    entry = HistoryEntry(
        tool="critical_demo",
        level="critical",
        args={},
        confirmed=1,
        ok=1,
        status="success",
        duration_ms=5.0,
        decision="confirm",
        timestamp=utc_str,
        message=long_msg,
    )
    database.record(entry)

    outputs, _, _, _ = run_session(["history", "exit"], db=database)
    full_text = "\n".join(outputs)

    # Verify column headers
    assert "Time" in full_text
    assert "Tool" in full_text
    assert "Level" in full_text
    assert "Asked" in full_text
    assert "Result" in full_text
    assert "Message" in full_text
    assert "Duration" not in full_text

    # Verify local time conversion
    dt_utc = datetime.fromisoformat(utc_str)
    expected_local = dt_utc.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    assert expected_local in full_text

    # Verify columns in row
    assert "critical_demo" in full_text
    assert "critical" in full_text
    assert "yes" in full_text  # Asked
    assert "ok" in full_text   # Result

    # Verify message cut to 50 characters
    expected_cut = "A" * 50
    assert expected_cut in full_text
    assert "A" * 51 not in full_text


def test_console_history_multiline_message_flattened():
    database = Database(":memory:")
    multiline_msg = "Line one\nLine two\r\nLine three is long and multiline"
    entry = HistoryEntry(
        tool="about",
        level="safe",
        args={},
        confirmed=0,
        ok=1,
        status="success",
        duration_ms=1.2,
        decision="allow",
        timestamp="2026-11-15T05:00:00+00:00",
        message=multiline_msg,
    )
    database.record(entry)

    outputs, _, _, _ = run_session(["history", "exit"], db=database)
    # The printed history table lines
    history_lines = [line for line in outputs if "about" in line]
    assert len(history_lines) == 1
    # Verify whitespace/newlines were flattened to spaces and not embedded
    assert "\n" not in history_lines[0]
    assert "\r" not in history_lines[0]
    assert "Line one Line two Line three" in history_lines[0]


def test_console_history_empty():
    database = Database(":memory:")
    outputs, _, _, _ = run_session(["history", "exit"], db=database)
    full_text = "\n".join(outputs)
    assert "No history yet." in full_text


def test_console_history_invalid_argument():
    outputs, _, _, _ = run_session(["history abc", "exit"])
    full_text = "\n".join(outputs)
    assert "Usage: history [N] (N must be a positive integer)" in full_text


def test_console_stop_when_idle():
    outputs, _, _, _ = run_session(["stop", "exit"])
    assert "Nothing is running." in outputs or any("stop" in line.lower() for line in outputs)


def test_console_eof_handling():
    outputs, _, _, _ = run_session([])
    assert any("Goodbye!" in line for line in outputs)


def test_main_check_flag(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["loca", "--check"])
    code = loca_main()
    assert code == 0
    captured = capsys.readouterr()
    assert "LOCA - Local Operating & Computer Assistant" in captured.out
    assert "Python Version" in captured.out
    assert "Configuration Summary:" in captured.out


def test_parse_run_command_all_14_cases():
    # 1. run ping name=hello.c
    t1, a1 = parse_run_command("run ping name=hello.c")
    assert t1 == "ping" and a1["name"] == "hello.c"

    # 2. run ping name=my-file.txt
    t2, a2 = parse_run_command("run ping name=my-file.txt")
    assert t2 == "ping" and a2["name"] == "my-file.txt"

    # 3. run ping name=C:\Users\x\file.txt
    t3, a3 = parse_run_command(r"run ping name=C:\Users\x\file.txt")
    assert t3 == "ping" and a3["name"] == r"C:\Users\x\file.txt"

    # 4. run ping name="C:\My Folder\a b.txt"
    t4, a4 = parse_run_command(r'run ping name="C:\My Folder\a b.txt"')
    assert t4 == "ping" and a4["name"] == r"C:\My Folder\a b.txt"

    # 5. run ping name='single quoted value'
    t5, a5 = parse_run_command("run ping name='single quoted value'")
    assert t5 == "ping" and a5["name"] == "single quoted value"

    # 6. run ping n=60
    t6, a6 = parse_run_command("run ping n=60")
    assert t6 == "ping" and a6["n"] == "60"

    # 7. run ping flag=true
    t7, a7 = parse_run_command("run ping flag=true")
    assert t7 == "ping" and a7["flag"] == "true"

    # 8. run ping path="a=b"
    t8, a8 = parse_run_command('run ping path="a=b"')
    assert t8 == "ping" and a8["path"] == "a=b"

    # 9. run ping a=1 b=2
    t9, a9 = parse_run_command("run ping a=1 b=2")
    assert t9 == "ping" and a9 == {"a": "1", "b": "2"}

    # 10. run ping name= -> empty value error
    with pytest.raises(ValueError) as exc10:
        parse_run_command("run ping name=")
    assert "empty value" in str(exc10.value).lower()

    # 11. run ping name=x name=y -> duplicate argument error
    with pytest.raises(ValueError) as exc11:
        parse_run_command("run ping name=x name=y")
    assert "duplicate argument" in str(exc11.value).lower()

    # 12. run ping justword -> token with no "=" error naming token
    with pytest.raises(ValueError) as exc12:
        parse_run_command("run ping justword")
    assert "justword" in str(exc12.value)

    # 13. run ping name="abc -> unterminated quote error, no traceback
    with pytest.raises(ValueError) as exc13:
        parse_run_command('run ping name="abc')
    assert "command parse error" in str(exc13.value).lower()

    # 14. run PING -> normalized to lowercase
    t14, a14 = parse_run_command("run PING")
    assert t14 == "ping" and a14 == {}


def test_console_free_text_ping_answers_pong():
    outputs, _, _, _ = run_session(["ping", "are you there", "exit"])
    pong_count = sum(1 for line in outputs if line == "pong")
    assert pong_count == 2


def test_console_builtins_never_shadowed():
    orch, core, console, flag = build_app()
    forbidden = {"exit", "quit", "help", "tools", "run", "history", "stop", "brain", "forget", "details"}
    for phrase, tool_name in orch.registry.all_phrases():
        first_word = phrase.split()[0].lower()
        assert first_word not in forbidden, f"Phrase '{phrase}' of '{tool_name}' shadows console command '{first_word}'"


def test_console_brain_command():
    outputs, _, _, _ = run_session(["brain", "exit"])
    full_text = "\n".join(outputs)
    assert "Brain: groq (key: not set, model: not set)" in full_text
    brain_lines = [line for line in outputs if line.startswith("Brain:")]
    assert brain_lines == ["Brain: groq (key: not set, model: not set)"]
    assert "Next call possible: now" in full_text


def _build_lane_console(tmp_path: Path, provider, runner, clock_now: list[float]):
    from loca.core.brain import Brain
    from loca.core.llm_client import BrainResult
    from loca.core.parser import RuleParser
    from loca.core.quota import QuotaGuard
    from loca.core.skills import SkillStore
    from loca.safety.action_policy import ActionPolicy
    from loca.safety.confirmation import ConfirmationManager
    from loca.safety.permissions import PermissionPolicy
    from loca.safety.stop import StopFlag
    from loca.agents.action_agent import ActionAgent
    from loca.core.registry import Registry

    reg = Registry()
    sf = StopFlag()
    policy = ActionPolicy(project_root=tmp_path / "proj")
    store = SkillStore(skills_file=tmp_path / "lane_skills.jsonl", log_file=tmp_path / "lane_log.jsonl")
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True), network=NetworkConfig(offline_ok=True))
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=sf, skill_store=store))
    brain = Brain(
        registry=reg,
        provider=provider,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "brain_examples.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
    )
    confirmations = ConfirmationManager(clock=lambda: clock_now[0])
    db = Database(":memory:")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        confirmations=confirmations,
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )
    return orch, brain, store, db


def test_console_change_confirm_to_save_prompt_yes_no_other_empty_expiry(tmp_path: Path):
    from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
    from tests.test_action_agent import FakeActionRunner

    def run_console_inputs(inputs: list[str], clock_now: list[float], runner_ok: bool = True, exit_code: int = 0, expire_on_second: bool = False):
        provider = FakeProvider(responses=[
            BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "test change"})], tokens_used=100)
        ])
        runner = FakeActionRunner(stdout="out", ok=runner_ok, exit_code=exit_code)
        orch, brain, store, db = _build_lane_console(tmp_path, provider, runner, clock_now)
        prompts: list[str] = []
        outputs: list[str] = []
        it = iter(inputs)

        def in_fn(prompt: str) -> str:
            prompts.append(prompt)
            if expire_on_second and prompt.startswith("Did that do what you wanted?"):
                clock_now[0] += 35.0
            try:
                return next(it)
            except StopIteration:
                raise EOFError()

        con = Console(orch, input_fn=in_fn, output_fn=outputs.append)
        con.start()
        return prompts, outputs, store, db

    # 1. Exact "yes" after exit 0 asks exact prompt and saves
    p1, out1, st1, db1 = run_console_inputs(["custom change", "yes", "yes", "exit"], [1000.0])
    assert "Did that do what you wanted? (yes/no)> " in p1
    assert any("Saved as a learned action." in line for line in out1)
    assert st1.lookup_skill("custom change") is not None
    db1.close()

    # Fresh tmp subdir for no / maybe / empty / expired cases
    for idx, ans in enumerate(["no", "maybe", "y", ""]):
        sub = tmp_path / f"sub_{idx}"
        sub.mkdir()
        prov = FakeProvider(responses=[BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "p"})], tokens_used=50)])
        runr = FakeActionRunner(stdout="out", ok=True, exit_code=0)
        orch, brain, store, db = _build_lane_console(sub, prov, runr, [1000.0])
        prompts: list[str] = []
        outputs: list[str] = []
        it = iter(["apply change cmd", "yes", ans, "exit"])

        def _in(pr: str) -> str:
            prompts.append(pr)
            return next(it)

        Console(orch, input_fn=_in, output_fn=outputs.append).start()
        assert "Did that do what you wanted? (yes/no)> " in prompts
        assert store.lookup_skill("apply change cmd") is None
        db.close()

    # 3. Expired TTL before answering "yes" does NOT save
    sub_exp = tmp_path / "sub_exp"
    sub_exp.mkdir()
    clock_box = [1000.0]
    prov = FakeProvider(responses=[BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "p"})], tokens_used=50)])
    orch, brain, store, db = _build_lane_console(sub_exp, prov, FakeActionRunner(stdout="out"), clock_box)
    prompts_e: list[str] = []
    outputs_e: list[str] = []
    it_e = iter(["exp change", "yes", "yes", "exit"])

    def _in_exp(pr: str) -> str:
        prompts_e.append(pr)
        if pr.startswith("Did that do what you wanted?"):
            clock_box[0] += 35.0
        return next(it_e)

    Console(orch, input_fn=_in_exp, output_fn=outputs_e.append).start()
    assert any("Timed out, not saved." == line for line in outputs_e)
    assert store.lookup_skill("exp change") is None
    db.close()

    # 3b. Answering "no" AFTER >30s prints "Not saved." (NOT "Confirmation expired") for both change and info prompts
    for kind_idx, (prompt_prefix, cmd_text, tool_prop, runner_out) in enumerate([
        ("Did that do what you wanted?", "late no change", ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "p"}), "out"),
        ("Was that answer right?", "late no info", ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "time"}), "today"),
    ]):
        sub_late = tmp_path / f"sub_late_no_{kind_idx}"
        sub_late.mkdir()
        clk_late = [1000.0]
        prov_late = FakeProvider(responses=[BrainResult(ok=True, calls=[tool_prop], tokens_used=50)])
        orch_l, _, store_l, db_l = _build_lane_console(sub_late, prov_late, FakeActionRunner(stdout=runner_out), clk_late)
        out_late: list[str] = []
        seq = [cmd_text, "yes", "no", "exit"] if prompt_prefix.startswith("Did that") else [cmd_text, "no", "exit"]
        it_late = iter(seq)

        def _in_late(pr: str) -> str:
            if pr.startswith(prompt_prefix):
                clk_late[0] += 45.0
            return next(it_late)

        Console(orch_l, input_fn=_in_late, output_fn=out_late.append).start()
        assert "Not saved." in out_late
        assert not any("expired" in line.lower() or "timed out" in line.lower() for line in out_late)
        assert store_l.lookup_skill(cmd_text) is None
        db_l.close()

    # 3c. Expired TTL before answering "yes" to "Was that answer right?" prints "Timed out, not saved."
    sub_exp_info = tmp_path / "sub_exp_info"
    sub_exp_info.mkdir()
    clk_ei = [1000.0]
    prov_ei = FakeProvider(responses=[BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "time"})], tokens_used=50)])
    orch_ei, _, store_ei, db_ei = _build_lane_console(sub_exp_info, prov_ei, FakeActionRunner(stdout="today"), clk_ei)
    out_ei: list[str] = []
    it_ei = iter(["exp info", "yes", "exit"])

    def _in_ei(pr: str) -> str:
        if pr.startswith("Was that answer right?"):
            clk_ei[0] += 35.0
        return next(it_ei)

    Console(orch_ei, input_fn=_in_ei, output_fn=out_ei.append).start()
    assert "Timed out, not saved." in out_ei
    assert store_ei.lookup_skill("exp info") is None
    db_ei.close()

    # 4. Non-zero exit code does NOT ask to save
    sub_fail = tmp_path / "sub_fail"
    sub_fail.mkdir()
    prov_f = FakeProvider(responses=[BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "p"})], tokens_used=50)])
    orch_f, _, store_f, db_f = _build_lane_console(sub_fail, prov_f, FakeActionRunner(stdout="", ok=False, exit_code=1), [1000.0])
    prompts_f: list[str] = []
    it_f = iter(["failing change", "yes", "exit"])
    Console(orch_f, input_fn=lambda pr: (prompts_f.append(pr) or next(it_f)), output_fn=lambda _: None).start()
    assert "Did that do what you wanted? (yes/no)> " not in prompts_f
    assert store_f.lookup_skill("failing change") is None
    db_f.close()


def test_console_forget_last_and_forget_exact_sentence(tmp_path: Path):
    import json
    from loca.core.llm_client import FakeProvider
    from tests.test_action_agent import FakeActionRunner

    orch, brain, store, db = _build_lane_console(tmp_path, FakeProvider(), FakeActionRunner(), [1000.0])

    # Seed two brain_examples lines (including a kept line) and two lane_skills lines (plus one kept corrupt line)
    brain.examples_file.write_text(
        json.dumps({"timestamp": "2026-12-02T10:00:00+00:00", "sentence": "first phrase", "tool": "ping", "args": {}, "outcome": "ok"}) + "\n"
        + json.dumps({"timestamp": "2026-12-02T12:00:00+00:00", "sentence": "newer phrase", "tool": "about", "args": {}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    store.skills_file.write_text(
        "CORRUPT LINE KEEP ME\n"
        + json.dumps({"timestamp": "2026-12-02T11:00:00+00:00", "sentence": "first action", "script": "Get-Date", "class": "READ", "purpose": "time"}) + "\n"
        + json.dumps({"timestamp": "2026-12-02T13:00:00+00:00", "sentence": "latest action", "script": "hostname", "class": "READ", "purpose": "host"}) + "\n",
        encoding="utf-8",
    )

    outputs: list[str] = []
    it = iter([
        "forget last",               # removes latest action (13:00 > 12:00)
        "forget last",               # now removes newer phrase (12:00 > 11:00)
        "forget first phrase",       # removes from brain_examples.jsonl
        "forget first action",       # removes from lane_skills.jsonl
        "forget nonexistent text",   # 0 removed
        "forget last",               # empty -> 0 removed
        "exit",
    ])
    Console(orch, input_fn=lambda _: next(it), output_fn=outputs.append).start()

    assert any("Removed 1 learned action ('latest action')" in line for line in outputs)
    assert any("Removed 1 learned phrase ('newer phrase')" in line for line in outputs)
    assert any("Removed 1 learned entry (0 from lane_skills.jsonl, 1 from brain_examples.jsonl)" in line for line in outputs)
    assert any("Removed 1 learned entry (1 from lane_skills.jsonl, 0 from brain_examples.jsonl)" in line for line in outputs)
    assert any("No learned entry for that sentence." in line for line in outputs)
    assert any("Removed 0 entries" in line for line in outputs)

    # Corrupt line untouched in lane_skills.jsonl; no matching phrases left
    assert store.skills_file.read_text(encoding="utf-8") == "CORRUPT LINE KEEP ME\n"
    assert brain.examples_file.read_text(encoding="utf-8") == ""

    # Exact sentence present in BOTH files -> removes both and keeps untouched lines intact
    brain.examples_file.write_text(
        json.dumps({"timestamp": "2026-12-02T10:00:00+00:00", "sentence": "keep phrase", "tool": "ping", "args": {}, "outcome": "ok"}) + "\n"
        + json.dumps({"timestamp": "2026-12-02T11:00:00+00:00", "sentence": "shared sentence", "tool": "ping", "args": {}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    store.skills_file.write_text(
        json.dumps({"timestamp": "2026-12-02T10:00:00+00:00", "sentence": "keep action", "script": "Get-Date", "class": "READ", "purpose": "t"}) + "\n"
        + json.dumps({"timestamp": "2026-12-02T12:00:00+00:00", "sentence": "shared sentence", "script": "hostname", "class": "READ", "purpose": "h"}) + "\n",
        encoding="utf-8",
    )
    out2: list[str] = []
    it2 = iter(["forget shared sentence", "exit"])
    Console(orch, input_fn=lambda _: next(it2), output_fn=out2.append).start()
    assert any("Removed 2 learned entries (1 from lane_skills.jsonl, 1 from brain_examples.jsonl)" in line for line in out2)
    assert "keep phrase" in brain.examples_file.read_text(encoding="utf-8")
    assert "shared sentence" not in brain.examples_file.read_text(encoding="utf-8")
    assert "keep action" in store.skills_file.read_text(encoding="utf-8")
    assert "shared sentence" not in store.skills_file.read_text(encoding="utf-8")
    db.close()


def test_console_details_command_and_short_vs_long_answer_display(tmp_path: Path):
    from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
    from loca.core.models import Level, Result, ToolSpec, Agent
    from tests.test_action_agent import FakeActionRunner

    class _DetailsMockAgent(Agent):
        def __init__(self, msg: str):
            super().__init__(name="det", description="Mock")
            self.msg = msg

        def tools(self):
            return [ToolSpec("cpu_status", "CPU info.", (), Level.SAFE, lambda: Result(ok=True, message=self.msg), self.name)]

    # 0. details when nothing ran yet
    outputs_empty, _, _, _ = run_session(["details", "exit"])
    assert "No previous result details available." in outputs_empty

    # 1. Long result (> 10 lines): only "(AI answer)" prints on main line; "details" prints raw result capped
    long_raw = "\n".join(f"Line {i:02d}: proc_{i}.exe 1%" for i in range(1, 16))
    prov1 = FakeProvider(responses=[
        BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=100),
        BrainResult(ok=True, text="No, Edge is not in those 15 lines.", tokens_used=50),
    ])
    orch1, brain1, _, db1 = _build_lane_console(tmp_path / "d1", prov1, FakeActionRunner(), [1000.0])
    orch1.registry.register_agent(_DetailsMockAgent(long_raw))
    brain1.answer_from_results = True
    brain1.answer_max_output_chars = 120

    out1: list[str] = []
    it1 = iter(["is edge running", "details", "exit"])
    Console(orch1, input_fn=lambda _: next(it1), output_fn=out1.append).start()
    assert out1[0] == "(AI answer) No, Edge is not in those 15 lines."
    assert "Line 01:" not in out1[0]
    assert out1[1] == "(model calls used: 2)"
    assert "Line 01:" in out1[2]
    assert "[truncated]" in out1[2]
    assert len(out1[2]) <= 120
    db1.close()

    # 2. Short result (<= 10 lines): raw result is ALSO printed right under "(AI answer)"
    short_raw = "Top 3 by CPU:\n1. chrome.exe\n2. Code.exe"
    prov2 = FakeProvider(responses=[
        BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=100),
        BrainResult(ok=True, text="No, only chrome.exe and Code.exe appear.", tokens_used=50),
    ])
    orch2, brain2, _, db2 = _build_lane_console(tmp_path / "d2", prov2, FakeActionRunner(), [1000.0])
    orch2.registry.register_agent(_DetailsMockAgent(short_raw))
    brain2.answer_from_results = True

    out2: list[str] = []
    it2 = iter(["is edge running", "exit"])
    Console(orch2, input_fn=lambda _: next(it2), output_fn=out2.append).start()
    assert out2[0].startswith("(AI answer) No, only chrome.exe and Code.exe appear.\nTop 3 by CPU:")
    db2.close()
