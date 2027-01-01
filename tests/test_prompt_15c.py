"""Tests for Prompt 15C: settings shortlist boost, ms-settings conversion, hygiene, screen hint, .gitignore."""

from pathlib import Path

import pytest

from loca.__main__ import build_app
from loca.agents.gui_backend import ControlInfo, ReadWindowResult, WindowInfo
from loca.agents.screen_agent import ScreenAgent
from loca.agents.system_windows import SystemWindowsAgent
from loca.core.brain import Brain, SYSTEM_INSTRUCTION, extract_settings_slug_from_script
from loca.core.llm_client import BrainResult, ToolCallProposal
from loca.core.models import Level, ParamSpec, Result, ToolSpec, Agent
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
from loca.ui.console import Console
from loca.utils.config import BrainConfig, LaneConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


class _FakeProvider:
    def __init__(self, responses=None, answer_responses=None):
        self.responses = list(responses or [])
        self.answer_responses = list(answer_responses or [])
        self.history = []

    def propose(self, sentence, tools=None, system_instruction=None, **kwargs):
        self.history.append({"mode": "propose", "sentence": sentence, "tools": tools})
        if self.responses:
            return self.responses.pop(0)
        return BrainResult(ok=False, error="No scripted response")

    def answer_text(self, user_content, system_instruction):
        self.history.append({"mode": "answer_text", "user_content": user_content, "system_instruction": system_instruction})
        if self.answer_responses:
            return self.answer_responses.pop(0)
        return BrainResult(ok=True, text="ok", tokens_used=10)


class _FakeActionStub(Agent):
    def __init__(self):
        super().__init__(name="action", description="action stub")

    def tools(self):
        return (
            ToolSpec(
                name="run_read_action",
                description="Run read action.",
                params=(
                    ParamSpec(name="script", type="str", description="Script.", required=True),
                    ParamSpec(name="purpose", type="str", description="Purpose.", required=False, default=""),
                ),
                level=Level.SAFE,
                agent="action",
                handler=lambda script="", purpose="": Result(ok=True, message="ok", data={"exit_code": 0}, tool="run_read_action"),
            ),
            ToolSpec(
                name="run_change_action",
                description="Run change action.",
                params=(
                    ParamSpec(name="script", type="str", description="Script.", required=True),
                    ParamSpec(name="purpose", type="str", description="Purpose.", required=False, default=""),
                ),
                level=Level.CRITICAL,
                agent="action",
                handler=lambda script="", purpose="": Result(ok=True, message="changed", data={"exit_code": 0}, tool="run_change_action"),
            ),
        )


class _FakeGuiBackend:
    def __init__(self, windows, read_map):
        self._windows = list(windows)
        self._read_map = dict(read_map)

    def list_windows(self):
        return list(self._windows)

    def read_window(self, title_contains, goal=""):
        return self._read_map[title_contains]


# ---------------------------------------------------------------------------
# 1. Shortlist includes open_settings_page for all six settings phrasings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    [
        "open personalization settings",
        "open bluetooth settings",
        "open windows update settings",
        "open sound settings page",
        "open night light settings",
        "open accounts settings",
        "take me to privacy settings",
    ],
)
def test_shortlist_includes_open_settings_page_for_settings_phrasings(phrase: str):
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, tool_shortlist_enabled=True, tool_shortlist_size=8),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
    )
    orch, *_ = build_app(settings=settings, db=None)
    decls = orch.brain.get_declarations(phrase)
    names = [d["function"]["name"] for d in decls]
    assert "open_settings_page" in names, f"Missing open_settings_page for {phrase!r}: {names}"
    assert len(decls) <= 8


def test_declarations_updated_and_under_budget():
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, tool_shortlist_enabled=False),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
    )
    orch, *_ = build_app(settings=settings, db=None)
    decls = orch.brain.get_declarations()
    assert len(decls) == 60
    est = QuotaGuard.estimate_tokens(SYSTEM_INSTRUCTION, decls, "open personalization settings")
    assert est <= 5500
    by_name = {d["function"]["name"]: d["function"]["description"] for d in decls}
    assert "never for opening settings pages" in by_name["run_action"].lower()
    for slug in ("display", "nightlight", "bluetooth", "sound", "personalization", "windowsupdate"):
        assert slug in by_name["open_settings_page"]


# ---------------------------------------------------------------------------
# 2. Strict Start-Process ms-settings:<slug> conversion & hygiene
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "script,expected",
    [
        ("Start-Process 'ms-settings:personalization'", "personalization"),
        ('Start-Process "ms-settings:network-wifi"', "network-wifi"),
        ("Start-Process ms-settings:windowsupdate", "windowsupdate"),
        ("  Start-Process 'ms-settings:privacy-location'  ", "privacy-location"),
        ("Write-Output 'Opening settings'; Start-Process 'ms-settings:display'", "display"),
        ('Write-Output "Opening"; Start-Process "ms-settings:nightlight"', "nightlight"),
        ("Write-Output 'ok'; Start-Process ms-settings:sound", "sound"),
    ],
)
def test_extract_settings_slug_accepts_exact_shapes(script: str, expected: str):
    assert extract_settings_slug_from_script(script) == expected


@pytest.mark.parametrize(
    "script",
    [
        "Start-Process 'ms-settings:display'; Remove-Item C:\\x",
        "Start-Process 'ms-settings:display'; Write-Output 'done'",
        "Start-Process 'ms-settings:display' | Out-Null",
        "$p = 'display'; Start-Process 'ms-settings:$p'",
        "Start-Process \"ms-settings:$env:PAGE\"",
        "Start-Process 'http://example.com'",
        "Start-Process 'http:example'",
        "Start-Process 'file:///C:/Windows/notepad.exe'",
        "Start-Process 'ms-settings:display?tab=1'",
        "Start-Process 'ms-settings:Display'",
        "Start-Process 'ms-settings:'",
        "Start-Process 'ms-settings:display'; Start-Process 'ms-settings:sound'",
        "Start-Process `ms-settings:display`",
        "Start-Process 'ms-settings:display' -Verb RunAs",
        "Get-Date; Start-Process 'ms-settings:display'",
        "Start-Process 'ms-settings:" + "a" * 41 + "'",
    ],
)
def test_extract_settings_slug_rejects_unsafe_or_extra(script: str):
    assert extract_settings_slug_from_script(script) is None


def test_converted_settings_call_is_safe_and_skips_learning_prompt(tmp_path: Path):
    launched: list[str] = []
    reg = Registry()
    reg.register_agent(SystemWindowsAgent(settings_uri_launcher_fn=launched.append))
    reg.register_agent(_FakeActionStub())
    policy = ActionPolicy(project_root=tmp_path / "proj")
    store = SkillStore(skills_file=tmp_path / "skills.jsonl", log_file=tmp_path / "log.jsonl")
    prov = _FakeProvider(
        responses=[
            BrainResult(
                ok=True,
                calls=[ToolCallProposal("run_action", {"script": "Start-Process 'ms-settings:personalization'", "purpose": "open personalization"})],
                tokens_used=20,
            ),
            BrainResult(
                ok=True,
                calls=[ToolCallProposal("run_action", {"script": "Start-Process 'ms-settings:display'; Write-Output 'extra'", "purpose": "extra stmt"})],
                tokens_used=20,
            ),
        ]
    )
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json"),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
        skill_store=store,
        action_policy=policy,
        lane_enabled=True,
    )
    db = Database(tmp_path / "c.db")
    orch = Orchestrator(
        registry=reg,
        parser=RuleParser(reg),
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(),
        history=db,
        stop_flag=StopFlag(),
        brain=brain,
    )
    outs: list[str] = []
    con = Console(orch, input_fn=lambda _p: "exit", output_fn=outs.append)

    # 1. Pure Start-Process ms-settings:personalization -> converted to SAFE open_settings_page, NO confirm, NO learning prompt
    con.handle_line("open personalization settings")
    assert launched == ["personalization"]
    assert not orch.has_pending()
    assert not any("Did that do what you wanted?" in o for o in outs)
    assert not any("Type yes to run it" in o for o in outs)
    assert brain._last_converted_from_action is True
    assert store.lookup_skill("open personalization settings") is None

    # 2. Extra statement after semicolon -> NOT converted, goes through CRITICAL confirmation
    outs.clear()
    con.handle_line("open display with extra")
    assert orch.has_pending() is True
    assert orch.confirmations.get_pending().tool == "run_change_action"
    assert brain._last_converted_from_action is False
    con.handle_line("no")
    db.close()


# ---------------------------------------------------------------------------
# 3. Wrong-page Settings hint (0 extra model calls)
# ---------------------------------------------------------------------------

def test_screen_wrong_page_settings_hint_zero_extra_calls(tmp_path: Path):
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_screen_consent()
    be = _FakeGuiBackend(
        windows=[WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True)],
        read_map={
            "Settings": ReadWindowResult(
                ok=True,
                window_title="Settings",
                process_name="SystemSettings.exe",
                window_class="ApplicationFrameWindow",
                controls=(ControlInfo("Button", "Bluetooth", True, toggle_state="ON", ctrl_id=1),),
                total_named_controls=10,
                omitted_count=9,
                goal_matched_count=0,
                partial=True,
                formatted_text="Window: Settings\nid=1 [Button] Bluetooth (state=ON)",
            )
        },
    )
    prov = _FakeProvider(
        answer_responses=[BrainResult(ok=True, text='{"action": "answer", "text": "Night light control not visible."}', tokens_used=15)]
    )
    agent = ScreenAgent(
        backend=be,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "q.json"),
        online_check_fn=lambda: True,
        screen_control_enabled=True,
        consent_store=store,
        step_output_fn=lambda _m: None,
    )
    res = agent.use_screen("is night light on?")
    assert res.ok is True
    assert "Settings is open on another page (Settings)." in res.message
    assert "Open the relevant Settings page first and ask again." in res.message
    assert len(prov.history) == 1  # 0 extra model calls


# ---------------------------------------------------------------------------
# 4. .gitignore contains all required private/runtime entries
# ---------------------------------------------------------------------------

def test_gitignore_lists_required_private_and_runtime_paths():
    lines = {
        ln.strip()
        for ln in Path(".gitignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    required = {".env", ".venv/", "data/", "*.db", "*.log", "*.jsonl", "config/settings.toml"}
    missing = required - lines
    assert not missing, f"Missing from .gitignore: {sorted(missing)}"
    assert "config/settings.example.toml" not in lines
