"""Tests for Prompt 15A: side-effect-free check_docs, window consent path, shortlist, undeclared rejection, Provider, and quota defaults."""

import logging
from pathlib import Path
import pytest

from loca.agents.gui_backend import ControlInfo, ReadWindowResult, WindowInfo
from loca.agents.screen_agent import ScreenAgent
from loca.core.brain import Brain
from loca.core.llm_client import BrainResult, FakeProvider, GroqProvider, Provider, ToolCallProposal, build_provider
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.core.shortlist import ALWAYS_INCLUDE_TOOLS, shortlist
from loca.safety.action_policy import ActionPolicy
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console
from loca.ui.window import LocaWindow
from loca.utils.config import BrainConfig, ConfigError, NetworkConfig, Settings, load_config
from loca.utils.consent import ConsentStore
from scripts import check_docs as check_docs_mod


def _dummy_spec(name: str, desc: str, phrases: tuple[str, ...] = (), level: Level = Level.SAFE) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=desc,
        params=(),
        level=level,
        handler=lambda: Result(ok=True, message=f"ran {name}"),
        agent="dummy",
        phrases=phrases,
    )


def test_check_docs_has_no_side_effects_in_empty_data_dir(tmp_path: Path, monkeypatch):
    empty_data = tmp_path / "empty_data"
    empty_data.mkdir()

    def _forbid_build_app(*_a, **_kw):
        raise AssertionError("check_docs must NOT call build_app()!")

    def _forbid_quota(*_a, **_kw):
        raise AssertionError("check_docs must NOT construct QuotaGuard!")

    import loca.__main__ as main_mod
    import loca.core.quota as quota_mod

    monkeypatch.setattr(main_mod, "build_app", _forbid_build_app)
    monkeypatch.setattr(quota_mod, "QuotaGuard", _forbid_quota)
    monkeypatch.chdir(tmp_path)

    ok, errors = check_docs_mod.check_docs()
    assert ok is True, errors
    assert errors == []
    assert list(empty_data.iterdir()) == []
    assert not (tmp_path / "data").exists()


def test_window_shares_console_confirmation_manager_for_screen_consent(tmp_path: Path):
    class _FakeBE:
        def __init__(self):
            self.list_calls = 0

        def list_windows(self):
            self.list_calls += 1
            return [WindowInfo("Settings", "ApplicationFrameHost.exe", "ApplicationFrameWindow", True)]

        def read_window(self, title_contains: str, goal: str = ""):
            return ReadWindowResult(
                ok=True,
                window_title="Settings",
                controls=(ControlInfo("Button", "Night light", True, toggle_state="OFF", ctrl_id=1),),
                formatted_text="id=1 [Button] Night light (state=OFF)",
            )

    be = _FakeBE()
    store = ConsentStore(tmp_path / "consent.json")
    prov = FakeProvider(
        responses=[BrainResult(ok=True, calls=[ToolCallProposal("use_screen", {"goal": "is night light on?"})], tokens_used=30)],
        answer_responses=[
            BrainResult(ok=True, text='{"action": "report_control", "id": 1}', tokens_used=15),
        ],
    )
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True, screen_control_enabled=True), network=NetworkConfig(offline_ok=True))
    sf = StopFlag()
    reg = Registry()
    reg.register_agent(
        ScreenAgent(
            settings=settings,
            stop_flag=sf,
            backend=be,
            provider=prov,
            quota_guard=QuotaGuard(usage_file=tmp_path / "u1.json", max_calls_per_minute=20),
            online_check_fn=lambda: True,
            consent_store=store,
            step_output_fn=lambda _m: None,
        )
    )
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u2.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
    )
    db = Database(tmp_path / "w.db")
    orch = Orchestrator(
        registry=reg,
        parser=RuleParser(reg),
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(),
        history=db,
        stop_flag=sf,
        brain=brain,
    )
    outs: list[str] = []
    con = Console(orch, input_fn=lambda _p: "exit", output_fn=outs.append)
    win = LocaWindow(frontend=con)

    win.frontend.handle_line("look at my screen for night light")
    assert be.list_calls == 0
    assert win.frontend.orchestrator.confirmations.get_pending() is not None
    assert "Confirmation pending" in win.get_confirmation_banner_text()

    win.frontend.handle_line("yes")
    assert store.has_screen_consent() is True
    assert be.list_calls == 1
    assert any("Night light: OFF" in o for o in outs)
    db.close()


def test_shortlist_always_includes_general_and_exact_name_and_respects_k():
    specs = [
        _dummy_spec("run_action", "Run a minimal PowerShell script."),
        _dummy_spec("use_screen", "Read visible windows and controls."),
        _dummy_spec("cpu_status", "Show CPU usage percentage.", ("cpu usage",)),
        _dummy_spec("ram_status", "Show free and used RAM memory.", ("ram usage",)),
        _dummy_spec("disk_status", "Show free disk space on a drive.", ("disk space",)),
        _dummy_spec("battery_status", "Show battery level and charging state.", ("battery status",)),
        _dummy_spec("volume_set", "Set speaker volume level.", ("set volume",)),
        _dummy_spec("brightness_set", "Set display brightness level.", ("set brightness",)),
        _dummy_spec("wifi_status", "Show connected Wi-Fi network details.", ("wifi status",)),
        _dummy_spec("list_trash", "Show items in LOCA trash.", ("show trash",)),
    ]
    picked = shortlist("show my cpu usage", specs, k=4)
    names = [s.name for s in picked]
    assert len(names) == 4
    for always in ("run_action", "use_screen"):
        assert always in names
    assert "cpu_status" in names

    # With k=2 and a query matching cpu_status, always-include tools still occupy both slots
    picked_tight = shortlist("show my cpu usage", specs, k=2)
    tight_names = [s.name for s in picked_tight]
    assert {"run_action", "use_screen"}.issubset(set(tight_names))

    # Exact tool name mention included even when sentence gives no description words
    picked_exact = shortlist("please invoke list_trash right now", specs, k=4)
    assert "list_trash" in [s.name for s in picked_exact]
    assert {"run_action", "use_screen"}.issubset(set(s.name for s in picked_exact))


def test_undeclared_tool_proposal_rejected_with_shortlist_on_and_off(tmp_path: Path, caplog):
    specs = [
        _dummy_spec("ping", "Ping health check tool."),
        _dummy_spec("use_screen", "Read visible screen controls."),
        _dummy_spec("cpu_status", "Check CPU utilization.", ("cpu usage",)),
        _dummy_spec("ram_status", "Check RAM utilization.", ("ram usage",)),
        _dummy_spec("disk_status", "Check disk space.", ("disk space",)),
        _dummy_spec("wifi_status", "Check Wi-Fi SSID details.", ("wifi status",)),
        _dummy_spec("list_trash", "Show items in trash.", ("show trash",)),
    ]

    class _DummyAgent(Agent):
        def tools(self):
            return specs

    reg = Registry()
    reg.register_agent(_DummyAgent(name="dummy", description="Dummy test tools"))

    # 1. Shortlist ON: model proposes 'list_trash' (in registry, NOT in shortlist for "cpu usage")
    prov_on = FakeProvider(
        responses=[BrainResult(ok=True, calls=[ToolCallProposal("list_trash", {"secret_arg": "DO_NOT_LOG"})], tokens_used=20)]
    )
    brain_on = Brain(
        registry=reg,
        provider=prov_on,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u1.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "e1.jsonl",
        online_check_fn=lambda: True,
        tool_shortlist_enabled=True,
        tool_shortlist_size=3,
    )
    with caplog.at_level(logging.WARNING, logger="loca"):
        plan_on = brain_on.handle("check cpu usage")
    assert plan_on.calls == []
    assert "Unknown tool 'list_trash'" in (plan_on.error_message or "")
    assert "list_trash" in caplog.text
    assert "DO_NOT_LOG" not in caplog.text  # Tool name only, no arguments!

    # 2. Shortlist OFF: model proposes 'ping' (in registry, intentionally excluded via MODEL_EXCLUDED_TOOLS)
    prov_off = FakeProvider(
        responses=[BrainResult(ok=True, calls=[ToolCallProposal("ping", {})], tokens_used=20)]
    )
    brain_off = Brain(
        registry=reg,
        provider=prov_off,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u2.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "e2.jsonl",
        online_check_fn=lambda: True,
        tool_shortlist_enabled=False,
    )
    assert len(brain_off.get_declarations("check cpu usage")) == 6  # all except excluded 'ping'
    plan_off = brain_off.handle("say pong")
    assert plan_off.calls == []
    assert "Unknown tool 'ping'" in (plan_off.error_message or "")

    # 3. No silent retry with full list when model says it cannot find a tool
    prov_miss = FakeProvider(responses=[BrainResult(ok=True, text="I cannot do that.", tokens_used=15)])
    brain_miss = Brain(
        registry=reg,
        provider=prov_miss,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u3.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "e3.jsonl",
        online_check_fn=lambda: True,
        tool_shortlist_enabled=True,
        tool_shortlist_size=3,
    )
    plan_miss = brain_miss.handle("do something impossible")
    assert plan_miss.calls == []
    assert len(prov_miss.history) == 1
    assert len(prov_miss.history[0]["tools"]) == 3


def test_shortlist_config_defaults_and_validation(tmp_path: Path):
    cfg = tmp_path / "ok.toml"
    cfg.write_text('app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\n[network]\noffline_ok = true\n', encoding="utf-8")
    loaded = load_config(config_path=cfg)
    assert loaded.brain.tool_shortlist_enabled is True
    assert loaded.brain.tool_shortlist_size == 8

    cfg_bad = tmp_path / "bad.toml"
    cfg_bad.write_text('app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\ntool_shortlist_size = 0\n[network]\noffline_ok = true\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="tool_shortlist_size"):
        load_config(config_path=cfg_bad)


def test_provider_interface_groq_and_unknown_provider_fails_cleanly():
    assert issubclass(GroqProvider, Provider)
    assert issubclass(FakeProvider, Provider)
    prov = build_provider("groq", api_key="", model="openai/gpt-oss-120b")
    assert isinstance(prov, GroqProvider)
    with pytest.raises(ValueError, match="Unsupported AI provider 'nonexistent'"):
        build_provider("nonexistent")


def test_quota_guard_new_token_defaults_and_wait_message(tmp_path: Path):
    qg = QuotaGuard(usage_file=tmp_path / "q.json")
    assert qg.max_tokens_per_minute == 7500
    assert qg.max_tokens_per_day == 190000
    ok_first, _ = qg.check_and_reserve(7500)
    assert ok_first is True
    allowed, msg = qg.check_and_reserve(100)
    assert allowed is False
    assert "7500" in (msg or "")
