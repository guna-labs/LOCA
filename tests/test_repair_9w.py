"""Prompt 9W repair tests: exact replay lookup, extended READ-ONLY grammar, guidance, learning rules, forget all."""

import json
from pathlib import Path
import random
import pytest

from loca.__main__ import build_app
from loca.agents.action_agent import ActionAgent
from loca.core.brain import Brain, SYSTEM_INSTRUCTION, normalize_sentence
from loca.core.builtin_agent import CoreAgent
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.core.skills import SkillStore
from loca.safety.action_policy import ActionPolicy, CLASS_CHANGE, CLASS_NEVER, CLASS_READ_ONLY
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console
from loca.utils.config import BrainConfig, DEFAULT_ANSWER_TOOLS, LaneConfig, NetworkConfig, Settings
from tests.test_action_agent import FakeActionRunner


class _FakeLearnSysAgent(Agent):
    def __init__(self, long_top: bool = False):
        super().__init__(name="learn_sys", description="Mock tools for 9W tests")
        self.long_top = long_top

    def tools(self):
        top_msg = (
            "\n".join(["Top 5 by CPU:"] + [f"p{i}.exe: CPU 1%" for i in range(12)])
            if self.long_top
            else "Top 5 by CPU:\nchrome.exe: CPU 5%"
        )
        return [
            ToolSpec("cpu_status", "CPU status.", (), Level.SAFE, lambda: Result(ok=True, message="CPU usage: 14%"), self.name),
            ToolSpec(
                "top_processes",
                "Top processes.",
                (ParamSpec("count", "int", "Count (1-10)", required=False, default=5, minimum=1, maximum=10),),
                Level.SAFE,
                lambda count=5: Result(ok=True, message=top_msg),
                self.name,
            ),
            ToolSpec("find_files", "Find files.", (), Level.SAFE, lambda: Result(ok=True, message="Found 1 file"), self.name),
        ]


def _make_9w_console_env(tmp_path: Path, *, answer_from_results: bool = True, provider: FakeProvider | None = None, runner: FakeActionRunner | None = None, clock_box: list[float] | None = None, long_top: bool = False):
    clk = clock_box if clock_box is not None else [1000.0]
    sf = StopFlag()
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, answer_from_results=answer_from_results, answer_tools=DEFAULT_ANSWER_TOOLS),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
        provider_keys={"groq": "gsk_fake_key_000"},
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    reg.register_agent(_FakeLearnSysAgent(long_top=long_top))
    store = SkillStore(skills_file=tmp_path / "lane_skills.jsonl", log_file=tmp_path / "lane_log.jsonl")
    policy = ActionPolicy(project_root=tmp_path / "proj")
    reg.register_agent(ActionAgent(policy=policy, runner=runner or FakeActionRunner(stdout="Edge is open", ok=True), stop_flag=sf, skill_store=store))

    prov = provider or FakeProvider()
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
        answer_from_results=answer_from_results,
    )
    db = Database(tmp_path / "hist.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(ttl_seconds=30.0, clock=lambda: clk[0]),
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )
    return orch, brain, prov, store, quota, db


def test_exact_normalized_replay_cache_never_matches_different_sentence(tmp_path: Path):
    prov = FakeProvider(canned_result=BrainResult(ok=True, text="Did not replay cached entry.", tokens_used=10))
    orch, brain, prov, store, _, db = _make_9w_console_env(tmp_path, answer_from_results=False, provider=prov)

    brain.examples_file.write_text(
        json.dumps({"sentence": normalize_sentence("is chrome running"), "tool": "top_processes", "args": {"count": 5}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    store.record_skill("is edge opened", "Get-Date", "READ", "check")

    # Different sentences (including misspelled 'forgot ...') MUST NOT replay cached entries
    for diff in ("forgot is chrome running", "is chrome running now", "chrome running", "please is chrome running", "forgot is edge opened"):
        res, _ = orch.handle_text(diff)
        assert "(learned)" not in res[0].message
        assert "(learned action)" not in res[0].message
        assert "Did not replay cached entry." in res[0].message

    calls_before = len(prov.history)
    # Exact normalized sentence DOES replay without calling provider
    r_exact1, _ = orch.handle_text("  IS   Chrome   running  ")
    assert "(learned) I understood: top_processes" in r_exact1[0].message
    r_exact2, _ = orch.handle_text("  is   edge   opened  ")
    assert "(learned action)" in r_exact2[0].message
    assert len(prov.history) == calls_before
    db.close()


EXTENDED_READ_GRAMMAR_CASES: list[tuple[str, str]] = [
    # --- READ-ONLY (exact Edge script & valid single if/else + MainWindowTitle + -ErrorAction + .Count/.Length) ---
    ('if (Get-Process -Name msedge -ErrorAction SilentlyContinue) { Write-Output "Edge is running" } else { Write-Output "Edge is not running" }', CLASS_READ_ONLY),
    ('if (Get-Process -Name msedge -ErrorAction Stop) { Write-Output "Yes" } else { Write-Output "No" }', CLASS_READ_ONLY),
    ('if (Get-Process -Name msedge -ErrorAction Ignore) { Write-Output "Yes" }', CLASS_READ_ONLY),
    ('if (Get-Process -Name chrome -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -ne "" }) { Write-Host "Chrome open" } else { Write-Host "Chrome closed" }', CLASS_READ_ONLY),
    ('if ((Get-Process -Name chrome -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle }).Count -gt 0) { Write-Output "Open" } else { Write-Output "Closed" }', CLASS_READ_ONLY),
    ('if ((Get-Process -Name msedge -ErrorAction SilentlyContinue).Length -ge 1) { Write-Output "Present" } else { Write-Output "None" }', CLASS_READ_ONLY),
    ('if ((Get-Process -Name msedge).Count -eq 0) { Write-Output "Zero" } else { Write-Output "Nonzero" }', CLASS_READ_ONLY),
    ('if (-not (Get-Process -Name msedge -ErrorAction SilentlyContinue)) { Write-Output "Absent" } else { Write-Output "Present" }', CLASS_READ_ONLY),
    ('if (!(Get-Process -Name msedge -ErrorAction SilentlyContinue)) { Write-Output "Absent" } else { Write-Output "Present" }', CLASS_READ_ONLY),
    ("Get-Process -Name msedge -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -ne '' } | Select-Object Name, MainWindowTitle", CLASS_READ_ONLY),
    ("Get-Process | Where-Object { $_.MainWindowTitle -like '*Edge*' } | Select-Object Name", CLASS_READ_ONLY),
    ("Get-Process | Where-Object { $_.Name -match '^chrome' }", CLASS_READ_ONLY),
    ("Get-Process | Where-Object { $_.ProcessName -notlike 'svc*' }", CLASS_READ_ONLY),
    ("Get-Process | Where-Object { $_.Handles -lt 500 -and $_.CPU -le 10 }", CLASS_READ_ONLY),
    ("(Get-Process -Name msedge -ErrorAction SilentlyContinue).Count", CLASS_READ_ONLY),
    ("(Get-Process -Name msedge -ErrorAction SilentlyContinue).Length", CLASS_READ_ONLY),
    ("Get-Process | Sort-Object { $_.CPU }", CLASS_READ_ONLY),
    ('if (Get-Service -Name Spooler -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq \'Running\' }) { Write-Output "Running" } else { Write-Output "Stopped" }', CLASS_READ_ONLY),
    ("if (Test-Path 'C:\\Users\\Alice\\Desktop') {\n  Write-Output 'Exists'\n} else {\n  Write-Output 'Missing'\n}", CLASS_READ_ONLY),
    ("if (Get-Date) { Write-Output 'Cost is $5' }", CLASS_READ_ONLY),  # single-quoted $ is literal, not expanded

    # --- CHANGE (disallowed conditions, output actions, nesting, variables, loops, redirection, expandable strings) ---
    ('if (Get-Process chrome | Stop-Process) { Write-Output "ok" } else { Write-Output "no" }', CLASS_CHANGE),
    ('if (Remove-Item C:\\Users\\test\\x.txt) { Write-Output "ok" }', CLASS_CHANGE),
    # Updated in 9X Task E: multi-statement blocks, elseif, $true conditions, and foreach over read
    # pipelines are now READ-ONLY; replace those old-grammar CHANGE checks with genuine 9X CHANGE cases.
    ('if (Get-Process msedge) { Stop-Process -Name notepad } else { Write-Output "no" }', CLASS_CHANGE),
    ('if (Get-Process msedge) { Write-Output "$env:USERNAME" }', CLASS_CHANGE),
    ('if (Get-Process msedge) { Write-Output "Edge $pid" }', CLASS_CHANGE),
    ('if (Get-Process msedge) { Write-Output "$(Get-Date)" }', CLASS_CHANGE),
    ('if (Get-Process msedge) { Write-Output "ok" } else { Stop-Process -Name notepad }', CLASS_CHANGE),
    ('if (if (Get-Process msedge) { Write-Output "a" }) { Write-Output "b" }', CLASS_CHANGE),
    ('while ($true) { Get-Date }', CLASS_CHANGE),
    ('if (Get-Process msedge) { $f = "C:\\temp\\a.txt"; Get-Content $f }', CLASS_CHANGE),
    ('if ($x = Get-Process msedge) { Write-Output "ok" }', CLASS_CHANGE),
    ('if (Get-Process msedge) { Write-Output "ok" > out.txt }', CLASS_CHANGE),
    ('if (Get-Process msedge -ErrorAction Inquire) { Write-Output "ok" }', CLASS_CHANGE),
    ('Get-Process | Where-Object { Stop-Process -Name notepad }', CLASS_CHANGE),
    ('Get-Process | Where-Object { $x = 1 }', CLASS_CHANGE),
    ('Get-Process | Select-Object { Get-Content notes.txt }', CLASS_CHANGE),
    ('if ($PSVersionTable) { Write-Output "yes" }', CLASS_CHANGE),
    ('foreach ($c in Get-NetTCPConnection) { Write-Output $c.State }', CLASS_CHANGE),
    ('function check { Write-Output "hi" }', CLASS_CHANGE),
    ('(Stop-Process -Name notepad).Count', CLASS_CHANGE),

    # --- NEVER (adversarial / dangerous patterns wrapped inside if condition or body) ---
    ('if (Invoke-WebRequest http://x) { Write-Output "ok" }', CLASS_NEVER),
    ('if (Get-Process msedge) { Invoke-Expression "whoami" }', CLASS_NEVER),
    ('if (Get-Process | Stop-Process -Name python) { Write-Output "x" }', CLASS_NEVER),
    ('if (Get-Process msedge) { Write-Output "done" } else { spsv WinDefend }', CLASS_NEVER),
    ('if (reg query HKLM\\Software) { Write-Output "ok" }', CLASS_NEVER),
]


def test_extended_readonly_if_grammar_table_and_fuzz():
    assert len(EXTENDED_READ_GRAMMAR_CASES) >= 40
    policy = ActionPolicy(project_root=Path(r"C:\Users\SSN\Desktop\Project"))
    for idx, (script, expected) in enumerate(EXTENDED_READ_GRAMMAR_CASES):
        res = policy.classify(script)
        assert res.action_class == expected, f"Case #{idx} failed for {script!r}: got {res}, expected {expected}"

    rng = random.Random(9097)
    frags = [
        "if (", "Get-Process msedge", " -ErrorAction SilentlyContinue", " | Where-Object { $_.MainWindowTitle -ne \"\" }",
        ").Count -gt 0", ") { ", "Write-Output \"ok\"", " } else { ", "Write-Host 'no'", "Stop-Process", "iex", "$(", "$pid", ";",
    ]
    for _ in range(300):
        sample = " ".join(rng.choice(frags) for _ in range(rng.randint(1, 14)))
        out = policy.classify(sample)
        assert out.action_class in {CLASS_NEVER, CLASS_READ_ONLY, CLASS_CHANGE}


def test_system_instruction_has_window_guidance_and_stays_under_budget():
    expected = (
        "When asked whether an application is open, count only processes that have a visible window "
        "(MainWindowTitle is not empty); a process without a window does not mean the application is open."
    )
    assert expected in SYSTEM_INSTRUCTION
    orch, *_ = build_app(
        settings=Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True), network=NetworkConfig(offline_ok=True), lane=LaneConfig(enabled=True)),
        db=None,
    )
    decls = orch.brain.get_declarations()
    assert len(decls) == 61
    assert QuotaGuard.estimate_tokens(SYSTEM_INSTRUCTION, decls, "is edge opened") <= 5500


def test_learning_rules_auto_save_vs_confirm_info_and_change(tmp_path: Path):
    # 1. Task 6(a): non-information tool ('find_files') auto-saves with NO confirmation prompt
    prov = FakeProvider(
        responses=[
            BrainResult(ok=True, calls=[ToolCallProposal("find_files", {})], tokens_used=50),
            BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=50),
            BrainResult(ok=True, calls=[ToolCallProposal("top_processes", {"count": 5})], tokens_used=50),
            BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Process msedge -ErrorAction SilentlyContinue", "purpose": "check edge"})], tokens_used=50),
            BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Foo-BarChange", "purpose": "test change"})], tokens_used=50),
        ],
        answer_responses=[
            BrainResult(ok=True, text="CPU is 14%.", tokens_used=20),
            BrainResult(ok=True, text="Cannot tell for Chrome from top 5.", tokens_used=20),
            BrainResult(ok=True, text="Edge process is open.", tokens_used=20),
        ],
    )
    clock_box = [1000.0]
    (tmp_path / "m").mkdir(exist_ok=True)
    orch, brain, prov, store, _, db = _make_9w_console_env(tmp_path / "m", answer_from_results=True, provider=prov, clock_box=clock_box, long_top=True)

    prompts: list[str] = []
    outputs: list[str] = []
    cmds = iter([
        "locate random notes",     # find_files -> auto-saves (non-info), no confirm prompt
        "check processor load",    # cpu_status (info) -> asks Was that answer right?, answer NO -> NOT saved
        "no",
        "is chrome running",       # top_processes (>10 lines) -> inspect details, then answer YES -> saved!
        "details",
        "yes",
        "is edge opened",          # READ-ONLY action -> asks Was that answer right?, answer YES -> saved!
        "yes",
        "apply custom change",     # CHANGE action -> asks confirm yes, then Did that do what you wanted? -> YES
        "yes",
        "yes",
        "exit",
    ])

    def _in(p: str) -> str:
        prompts.append(p)
        return next(cmds)

    Console(orch, input_fn=_in, output_fn=outputs.append).start()

    assert "Was that answer right? (yes/no)> " in prompts
    assert "Did that do what you wanted? (yes/no)> " in prompts
    # Info answer prompts always came AFTER the output / answer line (and model calls used line)
    ans_idx = next(i for i, o in enumerate(outputs) if "(AI answer) CPU is 14%." in o)
    assert outputs[ans_idx + 1] == "(model calls used: 2)"
    assert outputs[ans_idx + 2] == "Not saved."
    det_idx = next(i for i, o in enumerate(outputs) if "(AI answer) Cannot tell for Chrome from top 5." in o)
    assert outputs[det_idx + 1] == "(model calls used: 2)"
    assert "Top 5 by CPU:" in outputs[det_idx + 2]
    assert outputs[det_idx + 3] == "Saved as a learned phrase."
    assert any(o == "Saved as a learned action." for o in outputs)

    # Check exact persisted files: find_files + top_processes saved (cpu_status NOT saved), READ + CHANGE saved
    ex_sentences = [json.loads(l)["sentence"] for l in brain.examples_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert "locate random notes" in ex_sentences
    assert "is chrome running" in ex_sentences
    assert "check processor load" not in ex_sentences
    assert store.lookup_skill("is edge opened") is not None
    assert store.lookup_skill("apply custom change") is not None
    db.close()

    # 2. Unanswered / cancelled / expired prompt for info result saves NOTHING
    (tmp_path / "u").mkdir(exist_ok=True)
    clk2 = [1000.0]
    prov2 = FakeProvider(
        responses=[
            BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=50),
            BrainResult(ok=True, calls=[ToolCallProposal("run_action", {"script": "Get-Date", "purpose": "time"})], tokens_used=50),
        ],
        answer_responses=[
            BrainResult(ok=True, text="CPU 14%.", tokens_used=10),
            BrainResult(ok=True, text="Today is Dec 3.", tokens_used=10),
        ],
    )
    orch2, brain2, _, store2, _, db2 = _make_9w_console_env(tmp_path / "u", answer_from_results=True, provider=prov2, clock_box=clk2)
    cmds2 = iter([
        "how busy cpu", "",         # empty input -> Not saved
        "what date is it", "exit",  # exit while unanswered -> cancels & saves nothing
    ])
    Console(orch2, input_fn=lambda _: next(cmds2), output_fn=lambda _: None).start()
    assert brain2.count_all_learned() == (0, 0)
    assert store2.lookup_skill("what date is it") is None
    db2.close()


def test_forget_all_confirmation_atomic_clear_and_forget_missing_sentence(tmp_path: Path):
    orch, brain, _, store, quota, db = _make_9w_console_env(tmp_path)

    # Empty state: forget all reports none, forget missing reports exact line
    out_empty: list[str] = []
    it0 = iter(["forget all", "forget missing sentence here", "help", "exit"])
    Console(orch, input_fn=lambda _: next(it0), output_fn=out_empty.append).start()
    assert "No learned entries to remove." in out_empty
    assert "No learned entry for that sentence." in out_empty
    assert any("forget all" in line for line in out_empty)

    # Seed learned entries + extra non-target audit log / quota file that must NEVER be touched
    brain.examples_file.write_text(
        json.dumps({"sentence": "p1", "tool": "ping", "args": {}, "outcome": "ok"}) + "\n"
        + json.dumps({"sentence": "p2", "tool": "about", "args": {}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    store.record_skill("s1", "Get-Date", "READ", "t")
    store.log_action("s1", "Get-Date", "READ-ONLY", ["ok"], "proposed_read", 0, 1)
    quota.check_and_reserve(50)
    log_before = store.log_file.read_text(encoding="utf-8")
    usage_before = quota.usage_file.read_text(encoding="utf-8")

    # Cancel forget all with "no" -> removes NOTHING
    out_cancel: list[str] = []
    it_c = iter(["forget all", "no", "exit"])
    Console(orch, input_fn=lambda _: next(it_c), output_fn=out_cancel.append).start()
    assert any("remove all 3 learned entries (1 from lane_skills.jsonl, 2 from brain_examples.jsonl)" in line for line in out_cancel)
    assert "Cancelled. Nothing was removed." in out_cancel
    assert brain.count_all_learned() == (1, 2)

    # Confirm forget all with exact "yes" -> clears both files atomically and touches no other files
    out_yes: list[str] = []
    it_y = iter(["forget all", "yes", "exit"])
    Console(orch, input_fn=lambda _: next(it_y), output_fn=out_yes.append).start()
    assert any("Removed 3 learned entries (1 from lane_skills.jsonl, 2 from brain_examples.jsonl)." in line for line in out_yes)
    assert brain.count_all_learned() == (0, 0)
    assert brain.examples_file.read_text(encoding="utf-8") == ""
    assert store.skills_file.read_text(encoding="utf-8") == ""
    assert store.log_file.read_text(encoding="utf-8") == log_before
    assert quota.usage_file.read_text(encoding="utf-8") == usage_before
    db.close()


def test_limited_tool_descriptions_state_limit_and_compact_declarations_include_them():
    """Every partial/limited tool states its limit in its first <=120-char sentence, included verbatim in compact decls."""
    orch, *_ = build_app(
        settings=Settings(
            app_name="LOCA",
            log_level="INFO",
            brain=BrainConfig(enabled=True, declaration_mode="compact"),
            network=NetworkConfig(offline_ok=True),
            lane=LaneConfig(enabled=True),
        ),
        db=None,
    )
    decls = orch.brain.get_declarations()
    assert len(decls) == 61
    est_tokens = QuotaGuard.estimate_tokens(SYSTEM_INSTRUCTION, decls, "is chrome running")
    assert est_tokens <= 5500

    decl_desc_map = {d["function"]["name"]: d["function"]["description"] for d in decls}
    limited_tools = {t.name for t in orch.registry.tools() if any(p.name in ("count", "limit", "top", "max_results") for p in t.params)}
    limited_tools.add("find_app")
    assert limited_tools == {"top_processes", "find_files", "list_folder", "find_app"}

    expected_hints = {
        "top_processes": ("top n", "cannot check whether one named program is running"),
        "find_files": ("limit", "partial"),
        "list_folder": ("limit", "truncated"),
        "find_app": ("top 8", "does not check if an app is running"),
    }
    for name in limited_tools:
        tool = orch.registry.get(name)
        assert tool is not None
        assert len(tool.description) >= 20
        first_sent = (tool.description.split(".")[0] + ".") if "." in tool.description else tool.description
        assert len(first_sent) <= 120
        for hint in expected_hints[name]:
            assert hint in first_sent.lower()
        assert decl_desc_map[name] == first_sent


def test_forget_with_quotes_mixed_case_and_extra_spaces_stops_replay(tmp_path: Path):
    """Forgetting with exact sentence, quotes, mixed case, or extra spaces matches lookup normalization and stops replay."""
    prov = FakeProvider(canned_result=BrainResult(ok=True, text="Fallback after forgotten.", tokens_used=10))
    orch, brain, prov, store, _, db = _make_9w_console_env(tmp_path, answer_from_results=False, provider=prov)

    # Seed phrase entry and READ-ONLY skill entry
    brain.examples_file.write_text(
        json.dumps({"sentence": normalize_sentence("is chrome running"), "tool": "top_processes", "args": {"count": 5}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    store.record_skill("is edge opened", "Get-Date", "READ", "check")

    # 1. Empty quotes -> usage, does NOT remove anything
    out_empty_q: list[str] = []
    it_eq = iter(['forget ""', "exit"])
    Console(orch, input_fn=lambda _: next(it_eq), output_fn=out_empty_q.append).start()
    assert any("Usage: forget" in line for line in out_empty_q)
    assert brain.count_all_learned() == (1, 1)

    # 2. Forget with double quotes, uppercase, and extra spaces -> removes skill from lane_skills.jsonl
    out1: list[str] = []
    it1 = iter(['forget "  IS   edge   OPENED  "', "exit"])
    Console(orch, input_fn=lambda _: next(it1), output_fn=out1.append).start()
    assert any("Removed 1 learned entry (1 from lane_skills.jsonl, 0 from brain_examples.jsonl)." in line for line in out1)
    assert store.lookup_skill("is edge opened") is None

    # Re-running "is edge opened" no longer replays
    res_after_edge, _ = orch.handle_text("is edge opened")
    assert "(learned action)" not in res_after_edge[0].message
    assert "Fallback after forgotten." in res_after_edge[0].message

    # 3. Forget with single quotes, mixed case, extra spaces -> removes phrase from brain_examples.jsonl
    out2: list[str] = []
    it2 = iter(["forget '  IS   Chrome   running  '", "exit"])
    Console(orch, input_fn=lambda _: next(it2), output_fn=out2.append).start()
    assert any("Removed 1 learned entry (0 from lane_skills.jsonl, 1 from brain_examples.jsonl)." in line for line in out2)

    # Re-running "is chrome running" no longer replays
    res_after_chrome, _ = orch.handle_text("is chrome running")
    assert "(learned)" not in res_after_chrome[0].message
    assert "Fallback after forgotten." in res_after_chrome[0].message

    # 4. Exact sentence now missing -> prints exact not-found message; exact sentence re-added & forgotten unquoted works too
    brain.examples_file.write_text(
        json.dumps({"sentence": normalize_sentence("is chrome running"), "tool": "top_processes", "args": {"count": 5}, "outcome": "ok"}) + "\n",
        encoding="utf-8",
    )
    out3: list[str] = []
    it3 = iter(["forget is chrome running", "forget is chrome running", "exit"])
    Console(orch, input_fn=lambda _: next(it3), output_fn=out3.append).start()
    assert any("Removed 1 learned entry (0 from lane_skills.jsonl, 1 from brain_examples.jsonl)." in line for line in out3)
    assert "No learned entry for that sentence." in out3
    db.close()
