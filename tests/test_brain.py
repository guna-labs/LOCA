"""Unit tests for loca.core.brain (Brain coordinator and Orchestrator AI fallback).

Tests rules-first, learned-replay cache, quota checking, clarifying questions,
CRITICAL and CONTROLLED tool confirmations, declaration token estimates,
argument validation, and text reply safety. Pure unit tests with zero network.
Built in Prompt 9A.
"""

from pathlib import Path
import time
import pytest

from loca.core.brain import Brain, BrainExecutionPlan
from loca.core.builtin_agent import CoreAgent
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.models import Agent, Level, Result, ToolCall, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.utils.config import BrainConfig, NetworkConfig, Settings


def make_test_environment(
    tmp_path: Path,
    enabled: bool = True,
    model: str = "openai/gpt-oss-120b",
    api_key: str = "gsk_test123",
    online: bool = True,
    fake_provider: FakeProvider | None = None,
    confirm_controlled: bool = False,
):
    registry = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=enabled),
        network=NetworkConfig(offline_ok=True),
        provider_keys={"groq": api_key},
    )
    stop_flag = StopFlag()
    core_agent = CoreAgent(settings=settings, registry=registry, stop_flag=stop_flag)
    registry.register_agent(core_agent)

    provider = fake_provider or FakeProvider()
    quota_file = tmp_path / "brain_usage.json"
    quota = QuotaGuard(usage_file=quota_file)
    examples_file = tmp_path / "brain_examples.jsonl"

    brain = Brain(
        registry=registry,
        provider=provider,
        quota_guard=quota,
        enabled=enabled,
        examples_file=examples_file,
        online_check_fn=lambda: online,
        tool_shortlist_enabled=False,
    )

    parser = RuleParser(registry)
    policy = PermissionPolicy(confirm_controlled=confirm_controlled)
    confirmations = ConfirmationManager()

    orchestrator = Orchestrator(
        registry=registry,
        parser=parser,
        policy=policy,
        confirmations=confirmations,
        stop_flag=stop_flag,
        brain=brain,
    )
    return orchestrator, brain, provider, registry


def test_rules_first_bypasses_provider(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(ok=True, text="Model answer"))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    # "ping" is understood by RuleParser
    results, skipped = orch.handle_text("ping")
    assert len(results) == 1
    assert results[0].ok is True
    assert results[0].message == "pong"
    # Provider must NOT have been called
    assert len(fake.history) == 0


def test_brain_disabled_returns_rule_unknown(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(ok=True, text="Model answer"))
    orch, brain, provider, reg = make_test_environment(tmp_path, enabled=False, fake_provider=fake)

    results, skipped = orch.handle_text("unrecognized gibberish")
    assert len(results) == 1
    assert results[0].ok is False
    assert "I did not understand that" in results[0].message
    assert len(fake.history) == 0


def test_empty_model_refuses_cleanly(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(ok=False, error="Set the Groq model in settings.toml."))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    results, skipped = orch.handle_text("please turn down volume")
    assert len(results) == 1
    assert results[0].ok is False
    assert "Set the Groq model in settings.toml" in results[0].message


def test_offline_bypasses_provider(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(ok=True, text="Model answer"))
    orch, brain, provider, reg = make_test_environment(tmp_path, online=False, fake_provider=fake)

    results, skipped = orch.handle_text("do something complex")
    assert len(results) == 1
    assert results[0].ok is False
    assert "No internet connection" in results[0].message
    assert len(fake.history) == 0


def test_safe_tool_proposal_executes_and_labels_ai(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("about", {})],
        tokens_used=150,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    results, skipped = orch.handle_text("tanglish sentence meaning about")
    assert len(results) == 1
    assert results[0].ok is True
    assert "(AI) I understood: about" in results[0].message
    assert "LOCA" in results[0].message
    assert len(fake.history) == 1


def test_critical_tool_proposal_requires_exact_yes(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("crit_test", {})],
        tokens_used=150,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    class _CritAgent(Agent):
        def tools(self):
            return [ToolSpec("crit_test", "Declared critical test tool.", (), Level.CRITICAL, lambda: Result(ok=True, message="crit_test ran"), "test")]

    reg.register_agent(_CritAgent(name="crit_test_agent", description="Test crit agent"))

    # Turn 1: Propose critical action -> enters confirmation flow
    results, skipped = orch.handle_text("please do critical action")
    assert len(results) == 1
    assert results[0].awaiting_confirmation is True
    assert "(AI) I understood: crit_test" in results[0].message
    assert "Confirm: crit_test (critical)" in results[0].message
    assert orch.has_pending() is True

    # Turn 2: Non-yes input cancels
    cancel_results, _ = orch.handle_text("no")
    assert cancel_results[0].ok is False
    assert "Cancelled" in cancel_results[0].message
    assert orch.has_pending() is False

    # Turn 3: Try again and confirm with exact "yes"
    orch.handle_text("please do critical action")
    assert orch.has_pending() is True
    confirm_results, _ = orch.handle_text("yes")
    assert confirm_results[0].ok is True
    assert "crit_test ran" in confirm_results[0].message
    assert orch.has_pending() is False


def test_model_cannot_claim_safe_for_critical_tool(tmp_path: Path):
    # Model returns proposal; LOCA permissions check registry level, NOT model claims
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("crit_test", {})],
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    class _CritAgent(Agent):
        def tools(self):
            return [ToolSpec("crit_test", "Declared critical test tool.", (), Level.CRITICAL, lambda: Result(ok=True, message="crit_test ran"), "test")]

    reg.register_agent(_CritAgent(name="crit_test_agent", description="Test crit agent"))

    results, _ = orch.handle_text("run critical action")
    # Must STILL trigger confirmation because registry says CRITICAL
    assert results[0].awaiting_confirmation is True
    assert "Confirm: crit_test (critical)" in results[0].message


def test_controlled_tool_confirmation_when_controlled_flag_true(tmp_path: Path):
    # Register a controlled tool
    def dummy_handler():
        return Result(ok=True, message="controlled ran")

    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("ctrl_tool", {})],
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(
        tmp_path,
        fake_provider=fake,
        confirm_controlled=True,
    )
    class DummyAgent(Agent):
        def tools(self):
            return [ToolSpec(
                name="ctrl_tool",
                description="Controlled test tool.",
                params=(),
                level=Level.CONTROLLED,
                handler=dummy_handler,
                agent="test",
            )]

    reg.register_agent(DummyAgent(name="test", description="Test agent"))

    results, _ = orch.handle_text("run controlled test")
    assert results[0].awaiting_confirmation is True
    assert "Confirm: ctrl_tool (controlled)" in results[0].message


def test_invalid_tool_name_refused(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("nonexistent_hacker_tool", {})],
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    results, _ = orch.handle_text("hack the system")
    assert len(results) == 1
    assert results[0].ok is False
    assert "Unknown tool 'nonexistent_hacker_tool'" in results[0].message


def test_invalid_arguments_refused_by_registry(tmp_path: Path):
    from loca.core.models import ParamSpec

    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("bounded_tool", {"seconds": 9999})],
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    class _BoundedAgent(Agent):
        def tools(self):
            return [ToolSpec(
                "bounded_tool",
                "Bounded int test tool.",
                (ParamSpec("seconds", "int", "Seconds", required=True, minimum=1, maximum=30),),
                Level.SAFE,
                lambda seconds: Result(ok=True, message=f"ok {seconds}"),
                "test",
            )]

    reg.register_agent(_BoundedAgent(name="bounded_agent", description="Test bounded agent"))

    results, _ = orch.handle_text("wait forever")
    assert len(results) == 1
    assert results[0].ok is False
    assert "Cannot run bounded_tool" in results[0].message


def test_four_or_more_calls_capped_at_three(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[
            ToolCallProposal("about", {}),
            ToolCallProposal("about", {}),
            ToolCallProposal("about", {}),
            ToolCallProposal("about", {}),
        ],
        tokens_used=200,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    plan = brain.handle("about four times")
    # Maximum 3 calls accepted
    assert len(plan.calls) == 3


def test_text_reply_capped_at_500_chars_and_never_executed(tmp_path: Path):
    long_malicious_text = "run critical_demo " + ("A" * 600)
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        text=long_malicious_text,
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    results, _ = orch.handle_text("tell me how to run critical demo")
    assert len(results) == 1
    assert results[0].ok is True
    # Labeled (AI)
    assert results[0].message.startswith("(AI) ")
    # Capped at 500 chars (+ prefix)
    assert len(results[0].message) <= 510
    # Nothing was executed
    assert orch.has_pending() is False


def test_clarifying_question_context_memory_and_expiration(tmp_path: Path):
    q_text = "Did you mean screen brightness or audio volume?"
    fake = FakeProvider(responses=[
        # 1st response: asking clarifying question
        BrainResult(ok=True, text=q_text, clarifying_question=q_text, is_clarifying=True, tokens_used=50),
        # 2nd response: executing tool after clarification
        BrainResult(ok=True, calls=[ToolCallProposal("about", {})], tokens_used=60),
    ])
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    # Turn 1: Model asks question
    res1, _ = orch.handle_text("make it 50 percent")
    assert res1[0].ok is True
    assert f"(AI) {q_text}" in res1[0].message

    # Turn 2: User answers within TTL -> context carries the previous question
    res2, _ = orch.handle_text("volume please")
    assert res2[0].ok is True
    assert "(AI) I understood: about" in res2[0].message

    # Verify context in 2nd call to provider
    assert len(fake.history) == 2
    call2_context = fake.history[1]["context"]
    assert len(call2_context) == 1
    assert call2_context[0]["role"] == "assistant"
    assert call2_context[0]["content"] == q_text


def test_replay_cache_exact_match_makes_zero_provider_calls(tmp_path: Path):
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("about", {})],
        tokens_used=100,
    ))
    orch, brain, provider, reg = make_test_environment(tmp_path, fake_provider=fake)

    # Turn 1: Handled by AI -> succeeds and gets recorded in replay cache
    res1, _ = orch.handle_text("tamil sentence for about")
    assert len(fake.history) == 1
    assert "(AI) I understood: about" in res1[0].message

    # Turn 2: Same sentence repeated -> handled by replay cache with ZERO new provider calls
    res2, _ = orch.handle_text("tamil sentence for about")
    assert len(fake.history) == 1  # Still 1! Zero new calls
    assert "(learned) I understood: about" in res2[0].message
    assert "LOCA" in res2[0].message


def test_replay_cache_stale_or_disabled_entry_ignored(tmp_path: Path):
    orch, brain, provider, reg = make_test_environment(tmp_path)
    # Record entry for a tool that gets disabled
    brain.record_success("turn off screen", "sleep", {})
    brain.disabled_tools.add("sleep")

    # Stale/disabled entry must be ignored
    plan = brain.handle("turn off screen")
    assert plan.is_learned is False


def test_replay_cache_cap_at_500_lines(tmp_path: Path):
    orch, brain, provider, reg = make_test_environment(tmp_path)

    # Write 550 entries
    for i in range(550):
        brain.record_success(f"sentence number {i}", "ping", {})

    lines = [l for l in brain.examples_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 500
    assert "sentence number 549" in lines[-1]
    assert "sentence number 0" not in brain.examples_file.read_text(encoding="utf-8")


def test_compact_vs_full_declarations_size(tmp_path: Path):
    orch, brain, provider, reg = make_test_environment(tmp_path)

    brain.declaration_mode = "compact"
    compact_decls = brain.get_declarations()

    brain.declaration_mode = "full"
    full_decls = brain.get_declarations()

    assert len(compact_decls) == len(full_decls)
    # Descriptions in compact mode are capped at 120 chars
    for d in compact_decls:
        assert len(d["function"]["description"]) <= 120


def test_system_instruction_contains_required_sentence():
    from loca.core.brain import SYSTEM_INSTRUCTION
    required_sentence = (
        "Include only the parameters the user's request actually needs. "
        "Leave out any parameter the user did not mention, and never set include_dev_folders."
    )
    assert required_sentence in SYSTEM_INSTRUCTION


def test_null_argument_dropped_before_validation_applies_tool_default(tmp_path: Path):
    from loca.core.models import ParamSpec, ToolSpec, Level
    orch, brain, provider, reg = make_test_environment(tmp_path)
    brain.quota.max_calls_per_minute = 10

    tool_called_args = {}

    def dummy_handler(**kwargs):
        tool_called_args.update(kwargs)
        return Result(ok=True, message="dummy executed")

    test_tool = ToolSpec(
        name="test_tool",
        description="Test tool with required and optional params.",
        level=Level.SAFE,
        handler=dummy_handler,
        agent="test",
        params=(
            ParamSpec(name="query", type="str", description="Search query", required=True),
            ParamSpec(name="max_size_mb", type="float", description="Max size in MB", required=False, default=50.0),
        ),
    )

    class DummyAgent(Agent):
        def tools(self):
            return [test_tool]

    reg.register_agent(DummyAgent(name="test", description="Test agent"))

    # 1. Model reply with max_size_mb: null no longer fails; default (50.0) applies
    provider.responses = [
        BrainResult(
            ok=True,
            calls=[ToolCallProposal(name="test_tool", arguments={"query": "test", "max_size_mb": None})],
            tokens_used=100,
        )
    ]
    plan = brain.handle("run test")
    assert plan.error_message is None
    assert len(plan.calls) == 1
    assert plan.calls[0].args["query"] == "test"
    assert plan.calls[0].args["max_size_mb"] == 50.0

    # 2. Explicit valid value is kept
    provider.responses = [
        BrainResult(
            ok=True,
            calls=[ToolCallProposal(name="test_tool", arguments={"query": "test", "max_size_mb": 100.0})],
            tokens_used=100,
        )
    ]
    plan2 = brain.handle("run test 100mb")
    assert plan2.error_message is None
    assert plan2.calls[0].args["max_size_mb"] == 100.0

    # 3. Required parameter given as null is still refused with the plain validator message
    provider.responses = [
        BrainResult(
            ok=True,
            calls=[ToolCallProposal(name="test_tool", arguments={"query": None, "max_size_mb": 50.0})],
            tokens_used=100,
        )
    ]
    plan3 = brain.handle("run test without query")
    assert plan3.error_message is not None
    assert "Missing required argument 'query' for tool 'test_tool'" in plan3.error_message
    assert len(plan3.calls) == 0


def test_apps_above_50mb_before_and_after_fix_a(tmp_path: Path):
    from loca.agents.file_agent import FileAgent
    orch, brain, provider, reg = make_test_environment(tmp_path)
    file_agent = FileAgent(reg, StopFlag())
    reg.register_agent(file_agent)

    # Exact null-heavy arguments returned by the model on the "apps above 50mb" query
    raw_model_args = {
        "where": "home",
        "min_size_mb": 50.0,
        "max_size_mb": None,
        "name_contains": None,
        "extensions": "exe",
        "modified_within_days": None,
        "limit": 100,
        "sort": "size",
        "time_limit_seconds": 20,
    }

    # Simulate BEFORE fix A: passing raw_model_args directly to registry.validate_args
    spec = reg.get("find_files")
    assert spec is not None
    before_failed = False
    before_err = ""
    try:
        reg.validate_args(spec, raw_model_args)
    except Exception as e:
        before_failed = True
        before_err = str(e)

    assert before_failed is True
    assert "Argument 'max_size_mb' must be a float, got NoneType" in before_err

    # AFTER fix A: Brain.handle drops all None arguments before validation
    provider.responses = [
        BrainResult(
            ok=True,
            calls=[ToolCallProposal(name="find_files", arguments=dict(raw_model_args))],
            tokens_used=150,
        )
    ]
    plan = brain.handle("find apps above 50mb")
    assert plan.error_message is None
    assert len(plan.calls) == 1
    assert plan.calls[0].tool == "find_files"
    assert plan.calls[0].args["min_size_mb"] == 50.0
    assert plan.calls[0].args["extensions"] == "exe"
    assert "max_size_mb" not in plan.calls[0].args
    assert "name_contains" not in plan.calls[0].args
    assert "modified_within_days" not in plan.calls[0].args


def test_isolation_build_app_blocks_dotenv_network_and_data_writes(tmp_path: Path, monkeypatch):
    from loca.__main__ import build_app
    from loca.core.llm_client import GroqProvider

    # Fake .env file in working directory containing a fake key line
    (tmp_path / ".env").write_text("GROQ_API_KEY=" + "gsk_" + "fake_cwd_key_999\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    orch, core, console, flag = build_app()

    # Reads no key from .env or environment
    assert core.settings.provider_key_status("groq") == "not set"
    assert orch.brain.provider.api_key is None

    # Default [brain] enabled is False in build_app tests unless caller sets it
    assert orch.brain.enabled is False

    # Brain data files redirected to tmp_path
    assert orch.brain.quota.usage_file.resolve().parent == tmp_path.resolve()
    assert orch.brain.examples_file.resolve().parent == tmp_path.resolve()

    # No network call on handling text
    results, skipped = orch.handle_text("unrecognized gibberish text")
    assert len(results) == 1
    assert results[0].ok is False
    assert "I did not understand that" in results[0].message

    # Recording an example writes only inside tmp_path, never production data/
    orch.brain.record_success("unrecognized gibberish text", "ping", {})
    assert orch.brain.examples_file.exists()

    # Calling GroqProvider without an injected fake opener raises test failure loudly
    unisolated_prov = GroqProvider(api_key="gsk_fake", model="openai/gpt-oss-120b")
    with pytest.raises(pytest.fail.Exception, match="Accidental network HTTP call"):
        unisolated_prov.propose("hi", [], "sys")


def _register_fake_find_files_tool(reg: Registry) -> list[dict]:
    from loca.core.models import ParamSpec
    executed_calls: list[dict] = []

    def fake_find_files(**kwargs):
        executed_calls.append(kwargs)
        return Result(ok=True, message=f"Found 2 files (min_size_mb={kwargs.get('min_size_mb')}, extensions={kwargs.get('extensions')})")

    spec = ToolSpec(
        name="find_files",
        description="Fake find_files tool.",
        level=Level.SAFE,
        handler=fake_find_files,
        agent="fake_file",
        params=(
            ParamSpec(name="where", type="str", description="Folder", required=False, default="home"),
            ParamSpec(name="min_size_mb", type="float", description="Min MB", required=False, default=None, minimum=0.0, maximum=10000000.0),
            ParamSpec(name="max_size_mb", type="float", description="Max MB", required=False, default=None, minimum=0.0, maximum=10000000.0),
            ParamSpec(name="name_contains", type="str", description="Name", required=False, default=None),
            ParamSpec(name="extensions", type="str", description="Exts", required=False, default=None),
            ParamSpec(name="modified_within_days", type="int", description="Days", required=False, default=None, minimum=1, maximum=36500),
            ParamSpec(name="limit", type="int", description="Limit", required=False, default=20, minimum=1, maximum=100),
            ParamSpec(name="sort", type="choice", description="Sort", required=False, default="size", choices=("size", "newest")),
            ParamSpec(name="time_limit_seconds", type="int", description="Time limit", required=False, default=20, minimum=1, maximum=120),
            ParamSpec(name="include_dev_folders", type="choice", description="Dev folders", required=False, default="no", choices=("no", "yes")),
        ),
    )

    class FakeFileAgent(Agent):
        def tools(self):
            return [spec]

    reg.register_agent(FakeFileAgent(name="fake_file", description="Fake file agent"))
    return executed_calls


def test_find_files_exact_evidence_reply_executes_with_no_none_in_display_or_cache(tmp_path: Path):
    import json
    orch, brain, provider, reg = make_test_environment(tmp_path)
    executed_calls = _register_fake_find_files_tool(reg)

    # Exact model reply from device evidence (with null values for max_size_mb, name_contains, modified_within_days)
    exact_model_args = {
        "where": "home",
        "min_size_mb": 50.0,
        "max_size_mb": None,
        "name_contains": None,
        "extensions": "exe",
        "modified_within_days": None,
        "limit": 20,
        "sort": "size",
        "time_limit_seconds": 20,
        "include_dev_folders": "no",
    }
    provider.responses = [
        BrainResult(
            ok=True,
            calls=[ToolCallProposal(name="find_files", arguments=exact_model_args)],
            tokens_used=200,
        )
    ]

    results, skipped = orch.handle_text("find files larger than 50 mb with extension exe")
    assert skipped == 0
    assert len(results) == 1
    assert results[0].ok is True
    assert "Found 2 files" in results[0].message

    # Displayed "(AI) I understood" line has NO None entries
    first_line = results[0].message.splitlines()[0]
    assert first_line.startswith("(AI) I understood: find_files ")
    assert "None" not in first_line
    assert "null" not in first_line
    assert "min_size_mb=50.0" in first_line
    assert "extensions=exe" in first_line

    # Fake tool received validated args with defaults applied
    assert len(executed_calls) == 1
    assert executed_calls[0]["min_size_mb"] == 50.0
    assert executed_calls[0]["max_size_mb"] is None
    assert executed_calls[0]["name_contains"] is None
    assert executed_calls[0]["modified_within_days"] is None

    # Recorded learned example never stores None/null arguments
    saved_lines = [json.loads(l) for l in brain.examples_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(saved_lines) == 1
    assert all(v is not None for v in saved_lines[0]["args"].values())
    assert "max_size_mb" not in saved_lines[0]["args"]


def test_string_none_or_null_for_numeric_param_refused_plainly(tmp_path: Path):
    orch, brain, provider, reg = make_test_environment(tmp_path)
    brain.quota.max_calls_per_minute = 10
    _register_fake_find_files_tool(reg)

    for bad_val, param_name, expected_msg in [
        ("None", "min_size_mb", "must be a valid float"),
        ("null", "min_size_mb", "must be a valid float"),
        ("None", "limit", "must be a valid integer"),
        ("null", "limit", "must be a valid integer"),
    ]:
        provider.responses = [
            BrainResult(
                ok=True,
                calls=[ToolCallProposal(name="find_files", arguments={param_name: bad_val})],
                tokens_used=100,
            )
        ]
        plan = brain.handle(f"find files {param_name}={bad_val}")
        assert len(plan.calls) == 0
        assert plan.error_message is not None
        assert f"Cannot run find_files: Argument '{param_name}' {expected_msg}" in plan.error_message


def test_replay_path_drops_nulls_from_old_entries(tmp_path: Path):
    import json
    orch, brain, provider, reg = make_test_environment(tmp_path)
    executed_calls = _register_fake_find_files_tool(reg)

    # Pre-seed an old brain_examples.jsonl entry containing JSON null values
    old_entry = {
        "timestamp": "2026-11-30T10:00:00+00:00",
        "sentence": "find large exe files",
        "tool": "find_files",
        "args": {
            "where": "home",
            "min_size_mb": 50.0,
            "max_size_mb": None,
            "name_contains": None,
            "extensions": "exe",
            "modified_within_days": None,
        },
        "outcome": "ok",
    }
    brain.examples_file.write_text(json.dumps(old_entry) + "\n", encoding="utf-8")

    # Replay executes WITHOUT calling provider and WITHOUT failing on None
    results, skipped = orch.handle_text("find large exe files")
    assert len(provider.history) == 0
    assert len(results) == 1
    assert results[0].ok is True
    assert "(learned) I understood: find_files" in results[0].message
    assert "None" not in results[0].message.splitlines()[0]
    assert len(executed_calls) == 1
    assert executed_calls[0]["min_size_mb"] == 50.0
    assert executed_calls[0]["max_size_mb"] is None


def test_string_param_maximum_uses_maxlength_in_declarations(tmp_path: Path):
    from loca.core.models import ParamSpec
    orch, brain, provider, reg = make_test_environment(tmp_path)

    custom_tool = ToolSpec(
        name="long_text_tool",
        description="Tool with string maximum length.",
        level=Level.SAFE,
        handler=lambda body: Result(ok=True, message=body),
        agent="test_str",
        params=(
            ParamSpec(name="body", type="str", description="Text body", maximum=4000),
            ParamSpec(name="count", type="int", description="Numeric count", minimum=1, maximum=10),
        ),
    )

    class StrAgent(Agent):
        def tools(self):
            return [custom_tool]

    reg.register_agent(StrAgent(name="test_str", description="Test string agent"))
    decls = brain.get_declarations()
    tool_decl = next(d for d in decls if d["function"]["name"] == "long_text_tool")
    props = tool_decl["function"]["parameters"]["properties"]

    # String parameter uses maxLength and character-length description, NEVER numeric range maximum/minimum
    assert props["body"]["maxLength"] == 4000
    assert "4000" in props["body"]["description"]
    assert "maximum" not in props["body"]
    assert "minimum" not in props["body"]

    # Numeric parameter still uses numeric range minimum/maximum
    assert props["count"]["minimum"] == 1
    assert props["count"]["maximum"] == 10
    assert "maxLength" not in props["count"]


def test_brain_second_round_answer_for_read_action_and_default_self_check(tmp_path: Path):
    from loca.__main__ import create_default_registry
    from loca.core.parser import RuleParser
    from loca.safety.stop import StopFlag
    from tests.test_answers import _make_9c_harness

    # 1. Windows build question via share-safe read action gets "(AI answer)"
    prov = FakeProvider(
        responses=[
            BrainResult(
                ok=True,
                calls=[ToolCallProposal("run_action", {"script": "Get-CimInstance Win32_OperatingSystem | Select-Object BuildNumber", "purpose": "get Windows build"})],
                tokens_used=200,
            ),
            BrainResult(ok=True, text="Your Windows build number is 26100.", tokens_used=90),
        ]
    )
    orch, brain, prov, _, quota, db = _make_9c_harness(tmp_path, provider=prov)
    res, _ = orch.handle_text("show my Windows build number")
    assert len(prov.history) == 2
    assert res[0].message.startswith("(AI answer) Your Windows build number is 26100.")
    assert "The script finished (exit code 0)" in res[0].message

    # 2. Disallowed read-only command (Get-ChildItem) does NOT trigger second call
    prov2 = FakeProvider(
        responses=[
            BrainResult(
                ok=True,
                calls=[ToolCallProposal("run_action", {"script": "Get-ChildItem", "purpose": "list current dir"})],
                tokens_used=200,
            ),
            BrainResult(ok=True, text="SHOULD NOT RUN", tokens_used=90),
        ]
    )
    orch2, _, prov2, _, _, db2 = _make_9c_harness(tmp_path / "b2", provider=prov2)
    res2, _ = orch2.handle_text("list current folder via script")
    assert len(prov2.history) == 1
    assert "(AI answer)" not in res2[0].message

    # 3. RuleParser self_check has no conflicts / ambiguity
    cfg = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True), network=NetworkConfig(offline_ok=True))
    reg, _ = create_default_registry(cfg, StopFlag())
    assert RuleParser(reg).self_check() == []
    db.close()
    db2.close()


def test_replay_cache_enforces_current_disabled_blocked_validation_and_policy_gates(tmp_path: Path):
    import json
    from loca.core.models import ParamSpec
    from loca.core.skills import SkillStore
    from loca.safety.action_policy import ActionPolicy
    from tests.test_action_agent import FakeActionRunner
    from loca.agents.action_agent import ActionAgent

    reg = Registry()
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True), network=NetworkConfig(offline_ok=True))
    sf = StopFlag()
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))

    exec_log: list[str] = []
    disabled_tool = ToolSpec(
        name="my_disabled_tool",
        description="Disabled later.",
        params=(),
        level=Level.SAFE,
        handler=lambda: exec_log.append("disabled") or Result(ok=True, message="ran disabled"),
        agent="custom",
    )
    blocked_tool = ToolSpec(
        name="my_blocked_tool",
        description="Blocked later.",
        params=(),
        level=Level.BLOCKED,
        handler=lambda: exec_log.append("blocked") or Result(ok=True, message="ran blocked"),
        agent="custom",
    )
    validated_tool = ToolSpec(
        name="my_validated_tool",
        description="Strict positive int.",
        level=Level.SAFE,
        params=(ParamSpec(name="count", type="int", description="Count", required=True, minimum=1, maximum=10),),
        handler=lambda count: exec_log.append(f"validated:{count}") or Result(ok=True, message=f"count={count}"),
        agent="custom",
    )
    crit_tool = ToolSpec(
        name="my_critical_tool",
        description="Critical check.",
        params=(),
        level=Level.CRITICAL,
        handler=lambda: exec_log.append("critical") or Result(ok=True, message="ran critical"),
        agent="custom",
    )

    class _CustomAgent(Agent):
        def tools(self):
            return [disabled_tool, blocked_tool, validated_tool, crit_tool]

    reg.register_agent(_CustomAgent(name="custom", description="Custom test agent"))
    policy = ActionPolicy(project_root=tmp_path)
    store = SkillStore(skills_file=tmp_path / "lane_skills.jsonl", log_file=tmp_path / "lane_log.jsonl")
    runner = FakeActionRunner(stdout="ok", exit_code=0)
    reg.register_agent(ActionAgent(policy=policy, runner=runner, stop_flag=sf, skill_store=store))

    examples_file = tmp_path / "brain_examples.jsonl"
    examples_file.write_text(
        "\n".join([
            json.dumps({"sentence": "run disabled cached", "tool": "my_disabled_tool", "args": {}, "outcome": "ok"}),
            json.dumps({"sentence": "run blocked cached", "tool": "my_blocked_tool", "args": {}, "outcome": "ok"}),
            json.dumps({"sentence": "run invalid args cached", "tool": "my_validated_tool", "args": {"count": 99}, "outcome": "ok"}),
            json.dumps({"sentence": "run critical cached", "tool": "my_critical_tool", "args": {}, "outcome": "ok"}),
        ]) + "\n",
        encoding="utf-8",
    )

    store.record_skill("run never cached action", "Invoke-Expression 'whoami'", "READ", "bad never")
    store.record_skill("run change cached action", "Stop-Process -Name notepad", "READ", "reclassified change")

    prov = FakeProvider(canned_result=BrainResult(ok=True, calls=[], text="Fallback answer only.", tokens_used=10))
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json", max_calls_per_minute=20)
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=quota,
        enabled=True,
        examples_file=examples_file,
        disabled_tools={"my_disabled_tool"},
        online_check_fn=lambda: True,
        action_policy=policy,
        skill_store=store,
        lane_enabled=True,
    )
    orch = Orchestrator(
        registry=reg,
        parser=RuleParser(reg),
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(),
        stop_flag=sf,
        brain=brain,
    )

    # 1. Disabled tool cached entry must be skipped by replay pre-filter and never executed
    assert brain._check_replay_cache("run disabled cached") is None
    res_dis, _ = orch.handle_text("run disabled cached")
    assert "disabled" not in exec_log
    assert not any("ran disabled" in r.message for r in res_dis)

    # 2. BLOCKED tool cached entry must be skipped by replay pre-filter and never executed
    assert brain._check_replay_cache("run blocked cached") is None
    res_blk, _ = orch.handle_text("run blocked cached")
    assert "blocked" not in exec_log
    assert not any("ran blocked" in r.message for r in res_blk)

    # 3. Cached entry with now-invalid args must be rejected by replay validation and never executed
    assert brain._check_replay_cache("run invalid args cached") is None
    orch.handle_text("run invalid args cached")
    assert not any(item.startswith("validated:") for item in exec_log)

    # 4. Critical tool cached entry STILL routes through ConfirmationManager (never runs silently)
    res_crit, _ = orch.handle_text("run critical cached")
    assert len(res_crit) == 1
    assert res_crit[0].awaiting_confirmation is True
    assert "critical" not in exec_log
    orch.confirmations.cancel_pending()

    # 5. Learned skill now classified NEVER is refused plainly (runner never called)
    res_never, _ = orch.handle_text("run never cached action")
    assert len(res_never) == 1
    assert res_never[0].ok is False
    assert "blocked for safety" in res_never[0].message.lower()
    assert runner.calls == []

    # 6. Learned skill now classified CHANGE requires typed confirmation (runner never called silently)
    res_chg, _ = orch.handle_text("run change cached action")
    assert len(res_chg) == 1
    assert res_chg[0].awaiting_confirmation is True
    assert runner.calls == []
    orch.confirmations.cancel_pending()


def test_legacy_screen_toggle_replay_rejected_as_unknown_tool(tmp_path: Path):
    """A learned screen_toggle entry in brain_examples.jsonl is rejected safely as an unknown tool."""
    import json
    from loca.core.models import ToolCall

    reg = Registry()
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True), network=NetworkConfig(offline_ok=True))
    sf = StopFlag()
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    assert reg.get("screen_toggle") is None

    examples_file = tmp_path / "brain_examples.jsonl"
    examples_file.write_text(
        json.dumps(
            {
                "sentence": "turn on night light",
                "tool": "screen_toggle",
                "args": {"page": "nightlight", "control": "Night light", "to": "on"},
                "outcome": "ok",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    prov = FakeProvider(canned_result=BrainResult(ok=True, calls=[], text="Cannot change that directly.", tokens_used=10))
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json", max_calls_per_minute=20)
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=quota,
        enabled=True,
        examples_file=examples_file,
        online_check_fn=lambda: True,
    )
    orch = Orchestrator(
        registry=reg,
        parser=RuleParser(reg),
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(),
        stop_flag=sf,
        brain=brain,
    )

    assert brain._check_replay_cache("turn on night light") is None
    res_replay, _ = orch.handle_text("turn on night light")
    assert len(res_replay) == 1
    assert res_replay[0].ok is False or "(AI)" in res_replay[0].message

    res_direct, _ = orch.run_calls(
        [ToolCall(tool="screen_toggle", args={"page": "nightlight", "control": "Night light", "to": "on"}, source="brain")]
    )
    assert len(res_direct) == 1
    assert res_direct[0].ok is False
    assert "Unknown tool 'screen_toggle'" in res_direct[0].message

