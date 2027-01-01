"""Unit tests for loca.core.skills (Prompt 9B learned skills cache and lane audit log)."""

from datetime import datetime, timezone
import json
from pathlib import Path
import pytest

from loca.agents.action_agent import ActionAgent
from loca.core.brain import Brain, SYSTEM_INSTRUCTION
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.core.skills import MAX_LOG_LINES, MAX_SKILLS_LINES, SkillStore
from loca.safety.action_policy import ActionPolicy
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from tests.test_action_agent import FakeActionRunner


def test_learned_skill_replay_no_model_call_and_reclassifies(tmp_path: Path):
    skills_file = tmp_path / "lane_skills.jsonl"
    log_file = tmp_path / "lane_log.jsonl"
    store = SkillStore(skills_file=skills_file, log_file=log_file)
    runner = FakeActionRunner(stdout="02 Dec 2026", ok=True)
    provider = FakeProvider(responses=[
        BrainResult(
            ok=True,
            calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "get system time"})],
            tokens_used=200,
        )
    ])
    reg = Registry()
    stop_flag = StopFlag()
    policy = ActionPolicy()
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=stop_flag, skill_store=store))
    brain = Brain(
        registry=reg,
        provider=provider,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
    )
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=Database(tmp_path / "h.db"),
        stop_flag=stop_flag,
        parser=RuleParser(reg),
        brain=brain,
    )

    # 1. First call invokes provider once; READ-ONLY stages pending confirmation rather than auto-saving (9W)
    res1, _ = orch.handle_text("Tell me system time")
    assert res1[0].ok is True
    assert len(provider.history) == 1
    assert store.lookup_skill("Tell me system time") is None
    pending = brain.pop_pending_info_learn()
    assert pending is not None
    assert brain.save_confirmed_info(*pending) is True

    # 2. Second exact normalized sentence replays WITHOUT calling provider
    res2, _ = orch.handle_text("  tell me   system time ")
    assert res2[0].ok is True
    assert "(learned action)" in res2[0].message
    assert len(provider.history) == 1

    # 3. If policy now blocks that script (e.g. extra_blocked), replay REFUSES cleanly!
    brain.action_policy = ActionPolicy(extra_blocked=["Get-Date"])
    res3, _ = orch.handle_text("tell me system time")
    assert res3[0].ok is False
    assert "blocked for safety" in res3[0].message
    assert len(provider.history) == 1


def test_learned_change_skill_still_asks_yes_every_time(tmp_path: Path):
    skills_file = tmp_path / "lane_skills.jsonl"
    log_file = tmp_path / "lane_log.jsonl"
    store = SkillStore(skills_file=skills_file, log_file=log_file)
    script = "New-Item -Path C:\\Users\\SSN\\Desktop\\LOCA-Lane-Test -ItemType Directory"
    store.record_skill("create folder on desktop", script, "CHANGE", "create folder")

    runner = FakeActionRunner(stdout="created", ok=True)
    provider = FakeProvider()
    reg = Registry()
    stop_flag = StopFlag()
    policy = ActionPolicy()
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=stop_flag, skill_store=store))
    brain = Brain(
        registry=reg,
        provider=provider,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json"),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
    )
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=Database(tmp_path / "h.db"),
        stop_flag=stop_flag,
        parser=RuleParser(reg),
        brain=brain,
    )

    res, _ = orch.handle_text("create folder on desktop")
    assert len(provider.history) == 0
    assert res[0].awaiting_confirmation is True
    assert "(learned action)" in res[0].message
    assert "Type yes to run it" in res[0].message
    assert len(runner.calls) == 0


def test_skills_and_lane_logs_caps_and_corrupt_lines(tmp_path: Path):
    skills_file = tmp_path / "lane_skills.jsonl"
    log_file = tmp_path / "lane_log.jsonl"
    store = SkillStore(skills_file=skills_file, log_file=log_file)

    # Seed corrupt line at start
    skills_file.write_text("NOT VALID JSON {\n", encoding="utf-8")
    for i in range(MAX_SKILLS_LINES + 25):
        store.record_skill(f"sentence {i}", "Get-Date", "READ", "time")

    lines = [l for l in skills_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == MAX_SKILLS_LINES
    assert store.lookup_skill(f"sentence {MAX_SKILLS_LINES + 24}") is not None
    assert store.lookup_skill("sentence 0") is None

    # Audit log capped at 1000 lines
    for i in range(MAX_LOG_LINES + 20):
        store.log_action(f"s {i}", "Get-Date", "READ-ONLY", ["ok"], "executed", exit_code=0, duration_ms=1)
    log_lines = [l for l in log_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(log_lines) == MAX_LOG_LINES


def test_declaration_size_under_budget_and_history_script_truncation(tmp_path: Path):
    from loca.__main__ import create_default_registry
    from loca.utils.config import BrainConfig, LaneConfig, NetworkConfig, Settings
    cfg = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
    )
    sf = StopFlag()
    policy = ActionPolicy(extra_blocked=cfg.lane.extra_blocked, max_script_chars=cfg.lane.max_script_chars)
    ss = SkillStore(skills_file=tmp_path / "s.jsonl", log_file=tmp_path / "l.jsonl")
    reg, _ = create_default_registry(cfg, sf, action_policy=policy, action_runner=FakeActionRunner(), skill_store=ss)
    b = Brain(
        registry=reg,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json"),
        enabled=True,
        declaration_mode="compact",
        disabled_tools=set(cfg.tools.disabled),
        action_policy=policy,
        skill_store=ss,
        lane_enabled=True,
    )
    decls = b.get_declarations()
    est = QuotaGuard.estimate_tokens(SYSTEM_INSTRUCTION, decls, "tell me the system time")
    assert est <= 5500

    # History table stores first 200 characters of script
    db = Database(tmp_path / "hist.db")
    orch = Orchestrator(registry=reg, policy=PermissionPolicy(), history=db, stop_flag=sf, brain=b)
    long_change = "Foo-Bar -Data '" + ("X" * 350) + "'"
    orch.run_calls([{"tool": "run_change_action", "args": {"script": long_change, "purpose": "p"}}]) if False else None
    from loca.core.models import ToolCall
    orch.run_calls([ToolCall(tool="run_change_action", args={"script": long_change, "purpose": "p"})])
    orch.handle_text("yes")
    rows = db._conn.execute("SELECT tool, args FROM history WHERE tool = 'run_change_action'").fetchall()
    assert len(rows) == 1
    saved_args = json.loads(rows[0]["args"])
    assert len(saved_args["script"]) == 200
    db.close()


def test_change_action_never_auto_saved_while_read_only_exit_zero_saves(tmp_path: Path):
    skills_file = tmp_path / "lane_skills.jsonl"
    log_file = tmp_path / "lane_log.jsonl"
    store = SkillStore(skills_file=skills_file, log_file=log_file)
    runner = FakeActionRunner(stdout="ok", ok=True, exit_code=0)
    provider = FakeProvider()
    reg = Registry()
    sf = StopFlag()
    policy = ActionPolicy()
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=sf, skill_store=store))
    brain = Brain(
        registry=reg,
        provider=provider,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
    )
    db = Database(tmp_path / "h.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )

    # 1. CHANGE exits 0 via orchestrator alone -> MUST NOT be auto-saved
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-Bar", "purpose": "change"})], tokens_used=100)
    ]
    orch.handle_text("do something custom")
    res_yes, _ = orch.handle_text("yes")
    assert res_yes[0].ok is True
    assert store.lookup_skill("do something custom") is None

    # 2. READ-ONLY exits 0 via orchestrator alone -> NOT auto-saved in 9W until confirmed
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "read"})], tokens_used=100)
    ]
    res_ro, _ = orch.handle_text("current clock check")
    assert res_ro[0].ok is True
    assert store.lookup_skill("current clock check") is None
    pending_ro = brain.pop_pending_info_learn()
    assert pending_ro is not None
    assert brain.save_confirmed_info(*pending_ro) is True
    assert store.lookup_skill("current clock check") is not None

    # 3. READ-ONLY with stderr problem -> NOT auto-saved
    class ProblemRunner(FakeActionRunner):
        def run(self, script: str, stop_flag=None):
            from loca.agents.action_runner import ActionRunResult
            self.calls.append(script)
            return ActionRunResult(ok=False, exit_code=0, stdout="", stderr="err", duration_ms=2)

    reg2 = Registry()
    sf2 = StopFlag()
    reg2.register_agent(ActionAgent(policy=policy, runner=ProblemRunner(), stop_flag=sf2, skill_store=store))
    brain.registry = reg2
    provider.responses = [
        BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "read"})], tokens_used=100)
    ]
    orch2 = Orchestrator(registry=reg2, policy=PermissionPolicy(), history=db, stop_flag=sf2, parser=RuleParser(reg2), brain=brain)
    res_bad, _ = orch2.handle_text("broken read")
    assert res_bad[0].ok is False
    assert store.lookup_skill("broken read") is None
    db.close()


def test_lane_log_records_sentence_stdout_stderr_redacted_and_capped_2000(tmp_path: Path):
    skills_file = tmp_path / "lane_skills.jsonl"
    log_file = tmp_path / "lane_log.jsonl"
    store = SkillStore(skills_file=skills_file, log_file=log_file)

    store.remember_script_sentence("Get-Date", "  Check  TIME Now ")
    assert store.lookup_script_sentence("Get-Date") == "check time now"

    long_out = ("word " * 500) + "\nC:\\Users\\AliceUser\\secret.txt\nfoo@example.com\npassword=topsecret\n"
    long_err = ("errword " * 400) + "\nBearer " + ("B" * 40) + "\n"
    store.log_action(
        sentence="  Check  TIME Now ",
        script="Get-Date",
        action_class="READ-ONLY",
        reasons=["allowlist"],
        decision="executed",
        exit_code=0,
        duration_ms=12,
        stdout=long_out,
        stderr=long_err,
    )
    rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    row = rows[0]
    assert row["sentence"] == "check time now"
    assert len(row["stdout"]) <= 2000
    assert len(row["stderr"]) <= 2000
    assert "AliceUser" not in row["stdout"]
    assert "foo@example.com" not in row["stdout"]
    assert "topsecret" not in row["stdout"]
    assert ("B" * 40) not in row["stderr"]
    assert "[truncated]" in row["stdout"]
    assert "[truncated]" in row["stderr"]
