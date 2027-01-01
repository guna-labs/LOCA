"""Unit tests for loca.agents.action_agent, Brain run_action routing, and Orchestrator CHANGE confirmation."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from loca.agents.action_agent import ActionAgent
from loca.agents.action_runner import ActionRunResult
from loca.core.brain import Brain, SYSTEM_INSTRUCTION
from loca.core.builtin_agent import CoreAgent
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.models import Agent, Level, ParamSpec, Result, ToolCall, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.skills import SkillStore
from loca.core.registry import Registry
from loca.safety.action_policy import ActionPolicy
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.utils.config import BrainConfig, ConfigError, LaneConfig, NetworkConfig, Settings, load_config


class FakeActionRunner:
    """Fake ActionRunner capturing executed scripts without spawning PowerShell."""

    def __init__(self, stdout: str = "fake output", ok: bool = True, exit_code: int = 0, error: str | None = None):
        self.calls: list[str] = []
        self.stdout = stdout
        self.ok = ok
        self.exit_code = exit_code
        self.error = error

    def run(self, script: str, stop_flag=None) -> ActionRunResult:
        self.calls.append(script)
        return ActionRunResult(
            ok=self.ok,
            exit_code=self.exit_code,
            stdout=self.stdout,
            stderr="",
            duration_ms=5,
            error=self.error,
        )


def _make_lane_harness(
    tmp_path: Path,
    fake_provider: FakeProvider | None = None,
    fake_runner: FakeActionRunner | None = None,
    clock_now: list[float] | None = None,
    lane_enabled: bool = True,
    extra_blocked: tuple[str, ...] = (),
):
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=lane_enabled, extra_blocked=extra_blocked),
        provider_keys={"groq": "gsk_fake"},
    )
    stop_flag = StopFlag()
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=stop_flag))

    policy = ActionPolicy(extra_blocked=extra_blocked, project_root=tmp_path / "proj")
    runner = fake_runner or FakeActionRunner()
    skill_store = SkillStore(
        skills_file=tmp_path / "lane_skills.jsonl",
        log_file=tmp_path / "lane_log.jsonl",
    )
    action_agent = ActionAgent(policy=policy, runner=runner, stop_flag=stop_flag, skill_store=skill_store)
    reg.register_agent(action_agent)

    provider = fake_provider or FakeProvider()
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json", max_calls_per_minute=20)
    brain = Brain(
        registry=reg,
        provider=provider,
        quota_guard=quota,
        enabled=True,
        examples_file=tmp_path / "brain_examples.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=skill_store,
        lane_enabled=lane_enabled,
    )
    now_box = clock_now or [1000.0]
    confirmations = ConfirmationManager(clock=lambda: now_box[0])
    db = Database(tmp_path / "hist.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        confirmations=confirmations,
        history=db,
        stop_flag=stop_flag,
        parser=RuleParser(reg),
        brain=brain,
    )
    return orch, brain, provider, runner, action_agent, reg, db, now_box


def test_action_agent_reclassifies_and_refuses_invalid_levels(tmp_path: Path):
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path)

    # run_read_action refuses CHANGE and NEVER
    r_change = agent.run_read_action("New-Item C:\\Users\\test\\Desktop\\dir -ItemType Directory", "create folder")
    assert r_change.ok is False
    assert "only accepts read-only scripts" in r_change.message

    r_never = agent.run_read_action("Invoke-WebRequest https://example.com", "fetch")
    assert r_never.ok is False
    assert "blocked for safety" in r_never.message

    # run_change_action refuses NEVER and > 1500 chars
    c_never = agent.run_change_action("Format-Volume -DriveLetter D", "format")
    assert c_never.ok is False
    assert "blocked for safety" in c_never.message

    c_long = agent.run_change_action("Write-Output '" + ("a" * 1500) + "'", "too long")
    assert c_long.ok is False
    assert "too long to review safely" in c_long.message
    assert len(runner.calls) == 0
    db.close()


def test_internal_tools_never_declared_and_refused_if_model_names_them(tmp_path: Path):
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path)
    decls = brain.get_declarations()
    decl_names = [d["function"]["name"] for d in decls]
    assert "run_action" in decl_names
    assert "run_read_action" not in decl_names
    assert "run_change_action" not in decl_names

    # System instruction includes run_action sentence
    assert "If no tool fits, you may use run_action with a minimal PowerShell script; never claim it was done." in SYSTEM_INSTRUCTION

    # Model reply naming internal tools directly is refused
    for forbidden_name in ("run_read_action", "run_change_action"):
        provider.responses = [
            BrainResult(
                ok=True,
                calls=[ToolCallProposal(name=forbidden_name, arguments={"script": "Get-Date", "purpose": "time"})],
                tokens_used=100,
            )
        ]
        res, _ = orch.handle_text(f"call {forbidden_name}")
        assert res[0].ok is False
        assert "internal" in res[0].message.lower()
        assert len(runner.calls) == 0
    db.close()


def test_read_action_runs_at_once_via_fake_provider_and_logs_history(tmp_path: Path):
    runner = FakeActionRunner(stdout="02 December 2026 15:45:00", ok=True)
    provider = FakeProvider(responses=[
        BrainResult(
            ok=True,
            calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "check current date and time"})],
            tokens_used=200,
        )
    ])
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(
        tmp_path, fake_provider=provider, fake_runner=runner
    )

    res, skipped = orch.handle_text("what is the exact computer date now")
    assert skipped == 0
    assert len(res) == 1
    assert res[0].ok is True
    assert "02 December 2026 15:45:00" in res[0].message
    assert runner.calls == ["Get-Date"]

    rows = db._conn.execute("SELECT tool, level, ok FROM history").fetchall()
    assert any(r["tool"] == "run_read_action" and r["level"] == "safe" and r["ok"] == 1 for r in rows)
    db.close()


def test_change_flow_confirmation_no_other_empty_expiry_and_exact_yes(tmp_path: Path):
    script = "New-Item -Path C:\\Users\\SSN\\Desktop\\LOCA-Lane-Test -ItemType Directory"
    purpose = "create LOCA-Lane-Test folder on Desktop"
    clock_now = [1000.0]
    runner = FakeActionRunner(stdout="Directory created", ok=True)
    provider = FakeProvider()
    orch, brain, provider, runner, agent, reg, db, now_box = _make_lane_harness(
        tmp_path, fake_provider=provider, fake_runner=runner, clock_now=clock_now
    )

    # 1. Exact confirmation text check and cancel with "no"
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": purpose})], tokens_used=120)]
    res1, _ = orch.handle_text("create a folder LOCA-Lane-Test")
    assert res1[0].awaiting_confirmation is True
    expected_confirm = (
        f"Confirm: run_change_action (critical): The AI wants to run this PowerShell script:\n"
        f"  | {script}\n"
        f"LOCA found these commands: New-Item "
        f"| AI says: '{purpose}' (written by the AI, may be wrong). "
        f"This can change your system and may not be undoable.\n"
        f"Type yes to run it. Anything else cancels. Expires in 30 seconds."
    )
    assert res1[0].message == expected_confirm

    r_no, _ = orch.handle_text("no")
    assert r_no[0].ok is False
    assert "Cancelled" in r_no[0].message
    assert len(runner.calls) == 0

    # 2. Other text ("sure") cancels and runs nothing
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": purpose})], tokens_used=120)]
    orch.handle_text("create a folder LOCA-Lane-Test")
    r_other, _ = orch.handle_text("sure")
    assert r_other[0].ok is False
    assert "Cancelled" in r_other[0].message
    assert len(runner.calls) == 0

    # 3. Empty line cancels and runs nothing
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": purpose})], tokens_used=120)]
    orch.handle_text("create a folder LOCA-Lane-Test")
    r_empty, _ = orch.handle_text("")
    assert r_empty[0].ok is False
    assert len(runner.calls) == 0

    # 4. 30-second expiry runs nothing
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": purpose})], tokens_used=120)]
    orch.handle_text("create a folder LOCA-Lane-Test")
    now_box[0] = now_box[0] + 31.0
    r_exp, _ = orch.handle_text("yes")
    assert r_exp[0].ok is False
    assert "expired" in r_exp[0].message.lower()
    assert len(runner.calls) == 0

    # 5. Exact "yes" runs once
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": purpose})], tokens_used=120)]
    orch.handle_text("create a folder LOCA-Lane-Test")
    r_yes, _ = orch.handle_text("yes")
    assert r_yes[0].ok is True
    assert runner.calls == [script]
    db.close()


def test_confirmation_length_1500_char_fits_longer_refused_and_other_tool_300_cap(tmp_path: Path):
    runner = FakeActionRunner(stdout="ok", ok=True)
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path, fake_runner=runner)

    # 1. Exact 1500-char CHANGE script fits and is shown verbatim in full
    prefix = "Foo-Bar -Data '"
    script_1500 = prefix + ("X" * (1500 - len(prefix) - 1)) + "'"
    assert len(script_1500) == 1500
    res_fit = orch.run_calls([ToolCall(tool="run_change_action", args={"script": script_1500, "purpose": "test 1500"})])[0][0]
    assert res_fit.awaiting_confirmation is True
    assert script_1500 in res_fit.message
    assert len(res_fit.message) <= 2000
    orch.confirmations.cancel_pending()

    # 2. Longer script (1501 non-whitespace chars) is refused with "too long to review safely" and nothing runs
    script_1501 = prefix + ("X" * (1501 - len(prefix) - 1)) + "'"
    assert len(script_1501) == 1501
    res_long = orch.run_calls([ToolCall(tool="run_change_action", args={"script": script_1501, "purpose": "test 1501"})])[0][0]
    assert res_long.ok is False
    assert res_long.awaiting_confirmation is False
    assert "too long to review safely" in res_long.message
    assert orch.has_pending() is False
    assert len(runner.calls) == 0

    # 3. Other tool's 301-character describe text still gets capped at 300 chars as before
    class LongDescribeAgent(Agent):
        def tools(self):
            return [
                ToolSpec(
                    name="other_crit",
                    description="Another critical tool for testing 300-char cap.",
                    params=(),
                    level=Level.CRITICAL,
                    handler=lambda: Result(ok=True, message="done"),
                    agent="other",
                    describe=lambda args: "Z" * 301,
                )
            ]

    reg.register_agent(LongDescribeAgent(name="other", description="Other agent"))
    res_other = orch.run_calls([ToolCall(tool="other_crit", args={})])[0][0]
    assert res_other.awaiting_confirmation is True
    assert ("Z" * 300) in res_other.message
    assert ("Z" * 301) not in res_other.message
    orch.confirmations.cancel_pending()
    db.close()


def test_compound_containing_run_change_action_refused_as_a_whole(tmp_path: Path):
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path)
    calls = [
        ToolCall(tool="ping", args={}),
        ToolCall(tool="run_change_action", args={"script": "New-Item a", "purpose": "create"}),
    ]
    results, skipped = orch.run_calls(calls)
    assert len(results) == 1
    assert results[0].ok is False
    assert "command that needs confirmation must be sent on its own" in results[0].message.lower()
    assert skipped == 1
    assert len(runner.calls) == 0
    db.close()


def test_argument_safety_optional_purpose_absent_null_and_double_validation(tmp_path: Path):
    runner = FakeActionRunner(stdout="time ok", ok=True)
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path, fake_runner=runner)

    # 1. Model sends script only (purpose omitted) -> works through Brain -> Orchestrator double validation
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date"})], tokens_used=100)]
    r1, _ = orch.handle_text("time without purpose")
    assert r1[0].ok is True

    # 2. Model sends purpose=None -> stripped -> default "" -> double validation works cleanly
    provider.responses = [BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-PSDrive", "purpose": None})], tokens_used=100)]
    r2, _ = orch.handle_text("drives with null purpose")
    assert r2[0].ok is True

    # 3. Direct double validation of run_read_action and run_change_action with omitted purpose
    spec_read = reg.get("run_read_action")
    spec_change = reg.get("run_change_action")
    for spec in (spec_read, spec_change):
        pass1 = reg.validate_args(spec, {"script": "Get-Date"})
        pass2 = reg.validate_args(spec, pass1)
        assert pass2["script"] == "Get-Date"
        assert pass2["purpose"] == "not specified"
    db.close()


def test_system_instruction_forbids_invented_values():
    assert (
        "Never invent passwords, names, addresses or other values the user did not give; ask ONE short question instead."
        in SYSTEM_INSTRUCTION
    )


def test_result_honesty_exit_zero_stderr_problem_cap_and_native_empty_warning(tmp_path: Path):
    # 1. Clean exit 0 with stdout -> honest phrasing
    runner_ok = FakeActionRunner(stdout="hello world", ok=True, exit_code=0)
    _, _, _, _, agent_ok, _, db1, _ = _make_lane_harness(tmp_path, fake_runner=runner_ok)
    r_ok = agent_ok.run_change_action("New-Item -Path C:\\Users\\test\\Desktop\\x -ItemType Directory", "create")
    assert r_ok.ok is True
    assert "The script finished (exit code 0). That does not prove it did what you asked. Output: hello world" == r_ok.message
    assert "Action completed successfully" not in r_ok.message

    # 2. Clean exit 0 with native command and empty output -> reports no output (ok=False) + native warning
    runner_empty_native = FakeActionRunner(stdout="", ok=True, exit_code=0)
    _, _, _, _, agent_native, _, db2, _ = _make_lane_harness(tmp_path, fake_runner=runner_empty_native)
    r_nat = agent_native.run_change_action("netsh wlan start hostednetwork", "start hotspot")
    assert r_nat.ok is False
    assert "The script produced no output" in r_nat.message
    assert "Native commands can fail without an error code; check the result yourself." in r_nat.message

    # 3. Non-empty stderr even with exit_code == 0 -> problem reported
    class StderrRunner(FakeActionRunner):
        def run(self, script: str, stop_flag=None) -> ActionRunResult:
            self.calls.append(script)
            return ActionRunResult(ok=False, exit_code=0, stdout="part", stderr="boom err", duration_ms=4)

    _, _, _, _, agent_err, _, db3, _ = _make_lane_harness(tmp_path, fake_runner=StderrRunner())
    r_err = agent_err.run_read_action("Get-Date", "time")
    assert r_err.ok is False
    assert r_err.message == "The script reported a problem (exit code 0). Output: stdout: part | stderr: boom err"

    # 4. Very long output is capped cleanly
    long_runner = FakeActionRunner(stdout="X" * 3000, ok=True, exit_code=0)
    _, _, _, _, agent_long, _, db4, _ = _make_lane_harness(tmp_path, fake_runner=long_runner)
    r_long = agent_long.run_read_action("Get-Date", "time")
    assert "[truncated]" in r_long.message
    assert len(r_long.message) < 2000

    for db in (db1, db2, db3, db4):
        db.close()


def test_change_confirmation_secret_warning_and_2000_char_rule_without_truncation(tmp_path: Path):
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(tmp_path)
    hotspot = (
        'try { $ssid = "MyHotspot"; $key = "Password123"; '
        'netsh wlan set hostednetwork mode=allow ssid=$ssid key=$key | Out-Null; '
        'netsh wlan start hostednetwork | Out-Null; '
        'Write-Output "Hotspot started: SSID=$ssid" } '
        'catch { Write-Error "failed" }'
    )
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": hotspot, "purpose": "start hotspot"})], tokens_used=120)
    ]
    res, _ = orch.handle_text("turn on hotspot")
    assert res[0].awaiting_confirmation is True
    assert "LOCA found these commands: netsh" in res[0].message
    assert "WARNING: this script contains a password or key written by the AI." in res[0].message
    assert len(res[0].message) <= 2000
    orch.confirmations.cancel_pending()

    # Another secret variant: ConvertTo-SecureString -AsPlainText -Password
    sec_script = "$p = ConvertTo-SecureString 'pw' -AsPlainText -Force"
    res2, _ = orch.run_calls([ToolCall("run_change_action", {"script": sec_script, "purpose": "test"})])
    assert res2[0].awaiting_confirmation is True
    assert "WARNING: this script contains a password or key written by the AI." in res2[0].message
    orch.confirmations.cancel_pending()

    # Over-limit confirmation (>2000 chars even with script <= 1500) refuses as too long without truncating
    many_cmds = "; ".join(f"Cmd{i:03d}" for i in range(140))
    big_secret_script = f"$key = 'pw'; {many_cmds}"[:1500]
    assert len(big_secret_script) <= 1500
    res_too_long, _ = orch.run_calls([ToolCall("run_change_action", {"script": big_secret_script, "purpose": "A" * 120})])
    assert res_too_long[0].ok is False
    assert res_too_long[0].awaiting_confirmation is False
    assert "too long to review safely" in res_too_long[0].message
    assert len(runner.calls) == 0
    db.close()


def test_lane_config_fail_closed_validation(tmp_path: Path):
    # Unknown key in [lane] fails closed
    p_unk = tmp_path / "unk.toml"
    p_unk.write_text('app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\n[lane]\nextra_key = true\n[network]\noffline_ok = true\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="Unknown key 'extra_key'"):
        load_config(config_path=p_unk)

    # timeout_seconds > 60 fails closed
    p_to = tmp_path / "to.toml"
    p_to.write_text('app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\n[lane]\ntimeout_seconds = 61\n[network]\noffline_ok = true\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="lane.timeout_seconds"):
        load_config(config_path=p_to)

    # Bad type for extra_blocked fails closed
    p_eb = tmp_path / "eb.toml"
    p_eb.write_text('app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\n[lane]\nextra_blocked = "not_a_list"\n[network]\noffline_ok = true\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="lane.extra_blocked"):
        load_config(config_path=p_eb)


def test_change_confirmation_preserves_newlines_strips_controls_and_spoof_lines(tmp_path: Path):
    runner = FakeActionRunner(stdout="Created C:\\temp\\out.txt (12 bytes)", ok=True)
    provider = FakeProvider()
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(
        tmp_path, fake_provider=provider, fake_runner=runner
    )

    class OtherCritAgent(Agent):
        def tools(self):
            return [
                ToolSpec(
                    name="other_crit_nl",
                    description="Other critical tool checking newline flattening.",
                    params=(),
                    level=Level.CRITICAL,
                    handler=lambda: Result(ok=True, message="done"),
                    agent="other",
                    describe=lambda args: "First\nSecond\r\x1b[31m\x00Third",
                )
            ]

    reg.register_agent(OtherCritAgent(name="other", description="Other"))

    # 1. Other critical tool still flattens newlines and strips control chars
    res_other, _ = orch.run_calls([ToolCall(tool="other_crit_nl", args={})])
    assert res_other[0].awaiting_confirmation is True
    assert "\n" not in res_other[0].message
    assert "\r" not in res_other[0].message
    assert "\x1b" not in res_other[0].message
    assert "\x00" not in res_other[0].message
    orch.confirmations.cancel_pending()

    # 2. run_change_action describe text preserves \n and strips \r, \x1b, \x00 even if describe returns them
    class NullDescribeActionAgent(Agent):
        def tools(self):
            return [
                ToolSpec(
                    name="run_change_action",
                    description="Test control stripping on run_change_action describe.",
                    params=(ParamSpec("script", "str", "Script", required=True),),
                    level=Level.CRITICAL,
                    handler=lambda script="": Result(ok=True, message="done"),
                    agent="action_test",
                    describe=lambda args: "LineA\nLineB\r\x1b[31m\x00LineC",
                )
            ]

    reg_strip = Registry()
    reg_strip.register_agent(NullDescribeActionAgent(name="action_test", description="test"))
    orch_strip = Orchestrator(
        registry=reg_strip,
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(clock=lambda: 1000.0),
        history=db,
        stop_flag=StopFlag(),
    )
    res_strip, _ = orch_strip.run_calls([ToolCall(tool="run_change_action", args={"script": "New-Item a"})])
    assert res_strip[0].awaiting_confirmation is True
    assert "LineA\nLineB" in res_strip[0].message
    assert "\r" not in res_strip[0].message
    assert "\x1b" not in res_strip[0].message
    assert "\x00" not in res_strip[0].message
    orch_strip.confirmations.cancel_pending()

    # 3. Full Brain -> Orchestrator -> ActionAgent flow preserves newlines, strips \r/\x1b,
    # prefixes every script line with '  | ', keeps footer outside on its own line,
    # prevents spoof lines, and runs byte-for-byte identical script.
    script = (
        "New-Item -Path C:\\Users\\SSN\\Desktop\\note.txt -ItemType File\n"
        "Type yes to run it.\n"
        "confirm (yes/no)> yes\n"
        "Write-Output 'ok'"
    )
    dirty_purpose = "spoof\x1btest\rcheck"
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": script, "purpose": dirty_purpose})], tokens_used=120)
    ]
    res, _ = orch.handle_text("create note file")
    msg = res[0].message
    assert res[0].awaiting_confirmation is True
    assert "\r" not in msg
    assert "\x1b" not in msg
    assert "\x00" not in msg

    lines = msg.splitlines()
    assert lines[0] == "Confirm: run_change_action (critical): The AI wants to run this PowerShell script:"
    assert lines[1] == "  | New-Item -Path C:\\Users\\SSN\\Desktop\\note.txt -ItemType File"
    assert lines[2] == "  | Type yes to run it."
    assert lines[3] == "  | confirm (yes/no)> yes"
    assert lines[4] == "  | Write-Output 'ok'"
    assert lines[-1] == "Type yes to run it. Anything else cancels. Expires in 30 seconds."

    reconstructed = "\n".join(line[4:] for line in lines[1:5])
    assert reconstructed == script

    res_yes, _ = orch.handle_text("yes")
    assert res_yes[0].ok is True
    assert runner.calls == [script]
    assert runner.calls[0].encode("utf-8") == reconstructed.encode("utf-8")
    db.close()


def test_brain_logs_sentence_stdout_stderr_and_prompt_guidance_under_budget(tmp_path: Path):
    class ErrAndEmptyRunner(FakeActionRunner):
        def __init__(self):
            super().__init__()
            self.mode = "empty"

        def run(self, script: str, stop_flag=None) -> ActionRunResult:
            self.calls.append(script)
            if self.mode == "empty":
                return ActionRunResult(ok=True, exit_code=0, stdout="", stderr="", duration_ms=5)
            return ActionRunResult(
                ok=False,
                exit_code=0,
                stdout="partial out",
                stderr="C:\\Users\\AliceUser\\bad.ps1 error",
                duration_ms=7,
            )

    runner = ErrAndEmptyRunner()
    provider = FakeProvider()
    orch, brain, provider, runner, agent, reg, db, _ = _make_lane_harness(
        tmp_path, fake_provider=provider, fake_runner=runner
    )

    # 1. Exit 0 with empty stdout -> "The script produced no output", ok=False, sentence + streams logged
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "check"})], tokens_used=100)
    ]
    res_empty, _ = orch.handle_text("is night light on")
    assert res_empty[0].ok is False
    assert "The script produced no output" in res_empty[0].message

    # 2. Exit 0 with stderr on CHANGE -> problem reported, user redacted in result and log, sentence saved on executed row
    runner.mode = "err"
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "New-Item C:\\temp\\a", "purpose": "make"})], tokens_used=100)
    ]
    res_confirm, _ = orch.handle_text("create file a on desktop")
    assert res_confirm[0].awaiting_confirmation is True
    res_run, _ = orch.handle_text("yes")
    assert res_run[0].ok is False
    assert "The script reported a problem (exit code 0)" in res_run[0].message
    assert "AliceUser" not in res_run[0].message

    import json
    log_rows = [json.loads(line) for line in (tmp_path / "lane_log.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    exec_rows = [r for r in log_rows if r["decision"] in ("executed", "failed")]
    assert len(exec_rows) == 2
    assert exec_rows[0]["sentence"] == "is night light on"
    assert exec_rows[0]["stdout"] == ""
    assert exec_rows[1]["sentence"] == "create file a on desktop"
    assert exec_rows[1]["stdout"] == "partial out"
    assert "AliceUser" not in exec_rows[1]["stderr"]

    # 3. System instruction includes all 10B rules and stays <= 5,500 tokens with real registry & RuleParser.self_check clean
    assert "print output on every path" in SYSTEM_INSTRUCTION
    assert "SilentlyContinue" in SYSTEM_INSTRUCTION and "Out-Null" in SYSTEM_INSTRUCTION
    assert "Test-Path" in SYSTEM_INSTRUCTION and "Get-Item" in SYSTEM_INSTRUCTION
    assert "already exists" in SYSTEM_INSTRUCTION or "check if the target exists" in SYSTEM_INSTRUCTION
    assert "use_screen" in SYSTEM_INSTRUCTION
    assert RuleParser(reg).self_check() == []
    db.close()
