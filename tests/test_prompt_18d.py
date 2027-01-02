"""Tests for Prompt 18D: click reply repair, finish evidence, Explorer class policy, agent stats."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import patch

import loca.__main__ as main_mod
from loca.agents.gui_actions import GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo
from loca.core.app_policy import can_read_for_agent, can_title
from loca.core.gui_loop import (
    GUI_LOOP_SYSTEM_INSTRUCTION,
    build_observation,
    describe_reply_shape,
    parse_model_action,
    run_gui_loop,
)
from loca.core.llm_client import BrainResult
from loca.safety.stop import StopFlag
from loca.utils.config import load_config

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_TOML = PROJECT_ROOT / "config" / "settings.example.toml"


class _ScriptedProvider:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls = 0
        self.prompts: list[str] = []

    def answer_text(self, user_content: str, system_instruction: str) -> BrainResult:
        self.calls += 1
        self.prompts.append(user_content)
        txt = self._replies.pop(0) if self._replies else '{"action":"give_up","reason":"done"}'
        return BrainResult(ok=True, text=txt, tokens_used=120, prompt_tokens=100)


class _FakeConsent:
    def has_screen_consent(self) -> bool:
        return True

    def has_gui_consent(self) -> bool:
        return True


def _executor(be: FakeGuiBackend, tmp_path: Path) -> GuiActionExecutor:
    return GuiActionExecutor(
        be,
        gui_actions_enabled=True,
        consent_store=_FakeConsent(),
        stop_flag=StopFlag(),
        audit_log_path=tmp_path / "gui_log.jsonl",
        output_fn=lambda _s: None,
    )


def _make_synthetic_switch_world(initial_state: str = "ON") -> FakeGuiBackend:
    """Synthetic Settings-like world with a neutral two-state switch."""
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)
    ctrls = [
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
        ControlInfo("Text", "System", True, ctrl_id=1, rect=(525, 68, 640, 115)),
        ControlInfo("Text", "Display", True, ctrl_id=2, rect=(692, 68, 808, 115)),
        ControlInfo("Button", "Mode switch", True, ctrl_id=5, toggle_state=initial_state, patterns=("TogglePattern",), class_name="ToggleSwitch"),
    ]
    return FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=100, fg_hwnd=100)


def test_lenient_reply_shapes_and_unknown_action_rejected() -> None:
    valid_ids = {5}
    # click without expect -> kind none
    a1, e1 = parse_model_action('{"action":"click","id":5,"confirmed":true}', valid_ids=valid_ids, window_count=1)
    assert e1 is None and a1["expect"] == {"kind": "none"} and "confirmed" not in a1
    # click with expect null -> kind none
    a2, e2 = parse_model_action('{"action":"click","id":"5","expect":null}', valid_ids=valid_ids, window_count=1)
    assert e2 is None and a2["id"] == 5 and a2["expect"] == {"kind": "none"}
    # string forms
    a3, e3 = parse_model_action('{"action":"click","id":5,"expect":"name_changed(5)"}', valid_ids=valid_ids, window_count=1)
    assert e3 is None and a3["expect"] == {"kind": "name_changed", "id": 5}
    a4, e4 = parse_model_action('{"action":"click","id":5,"expect":"state(5, ON)"}', valid_ids=valid_ids, window_count=1)
    assert e4 is None and a4["expect"] == {"kind": "state", "id": 5, "value": "ON"}
    a5, e5 = parse_model_action('{"action":"click","id":5,"expect":"heading(Display)"}', valid_ids=valid_ids, window_count=1)
    assert e5 is None and a5["expect"] == {"kind": "heading", "value": "Display"}
    a6, e6 = parse_model_action('{"action":"click","id":5,"expect":"element_exists(Turn off now)"}', valid_ids=valid_ids, window_count=1)
    assert e6 is None and a6["expect"] == {"kind": "element_exists", "name": "Turn off now"}
    a7, e7 = parse_model_action('{"action":"click","id":5,"expect":"none"}', valid_ids=valid_ids, window_count=1)
    assert e7 is None and a7["expect"] == {"kind": "none"}
    # unknown action still rejected with example
    bad, berr = parse_model_action('{"action":"nuke","id":5}', valid_ids=valid_ids, window_count=1)
    assert bad is None and "unknown action" in berr
    # toggle expect missing -> NONE
    t1, te1 = parse_model_action('{"action":"toggle","id":5}', valid_ids=valid_ids, window_count=1)
    assert te1 is None and t1["expect"] == "NONE"


def test_repair_attempts_and_diagnostics_hide_secret_values(tmp_path: Path) -> None:
    shape = describe_reply_shape('{"action":"click","id":"SECRET_VALUE","final":true}')
    assert "reply keys:" in shape
    assert "expect: missing" in shape
    assert "SECRET_VALUE" not in shape

    be = _make_synthetic_switch_world("OFF")
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":5,"expect":"bad_form(x)","secret":"SECRET_VALUE"}',
        '{"action":"click","id":5,"expect":"bad_form(y)"}',
        '{"action":"toggle","id":5,"expect":"ON","final":true}',
    ])
    log_p = tmp_path / "agent_log.jsonl"
    res = run_gui_loop(
        "turn on switch",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        max_steps=6,
        log_path=log_p,
        output_fn=lines.append,
    )
    assert res.status == "finished (verified)"
    assert "SECRET_VALUE" not in "\n".join(lines)
    assert "SECRET_VALUE" not in log_p.read_text(encoding="utf-8")


def test_finish_with_evidence_verified_false_missing_and_bad_id(tmp_path: Path) -> None:
    be_on = _make_synthetic_switch_world("ON")
    prov_ok = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"finish","answer":"Already on","evidence":{"kind":"state","id":5,"value":"ON"}}',
    ])
    r_ok = run_gui_loop(
        "turn on",
        backend=be_on,
        executor=_executor(be_on, tmp_path),
        provider=prov_ok,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        log_path=tmp_path / "l1.jsonl",
        output_fn=lambda _s: None,
    )
    assert r_ok.status == "finished (verified: evidence checked)"
    assert prov_ok.calls == 2
    assert be_on.actions_log == []

    be_off = _make_synthetic_switch_world("OFF")
    prov_bad = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"finish","answer":"Already on","evidence":{"kind":"state","id":5,"value":"ON"}}',
    ])
    r_bad = run_gui_loop(
        "turn on",
        backend=be_off,
        executor=_executor(be_off, tmp_path),
        provider=prov_bad,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        log_path=tmp_path / "l2.jsonl",
        output_fn=lambda _s: None,
    )
    assert r_bad.status == "finished (NOT VERIFIED: evidence false)"

    prov_none = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"finish","answer":"Done"}',
    ])
    r_none = run_gui_loop(
        "turn on",
        backend=be_on,
        executor=_executor(be_on, tmp_path),
        provider=prov_none,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        log_path=tmp_path / "l3.jsonl",
        output_fn=lambda _s: None,
    )
    assert r_none.status == "finished (NOT VERIFIED: no evidence)"

    ev_bad, ev_err = parse_model_action('{"action":"finish","answer":"x","evidence":{"kind":"state","id":999,"value":"ON"}}', valid_ids={5}, window_count=1)
    assert ev_bad is None and "not in the latest snapshot" in ev_err


def test_sequential_step_numbers_and_single_finish_print(tmp_path: Path) -> None:
    be = _make_synthetic_switch_world("ON")
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"finish","answer":"Already on","evidence":{"kind":"state","id":5,"value":"ON"}}',
    ])
    res = run_gui_loop(
        "turn on",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        log_path=tmp_path / "seq.jsonl",
        output_fn=lines.append,
    )
    step_nums = [int(m.group(1)) for ln in lines if (m := re.match(r"step (\d+):", ln))]
    assert step_nums == list(range(1, len(step_nums) + 1))
    assert not any(ln.startswith("Model says:") for ln in lines)
    assert res.status == "finished (verified: evidence checked)"


def test_explorer_class_policy_cabinet_only(tmp_path: Path) -> None:
    assert can_read_for_agent("explorer.exe", "Documents", "CabinetWClass") is True
    assert can_title("explorer.exe", "Documents", "CabinetWClass") is True
    for bad_cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", ""):
        assert can_read_for_agent("explorer.exe", "Taskbar", bad_cls) is False
        assert can_title("explorer.exe", "Taskbar", bad_cls) is False

    tray = WindowInfo("Taskbar", "explorer.exe", "Shell_TrayWnd", True, hwnd=1, pid=10)
    be = FakeGuiBackend(windows=[tray], controls=[], active_window=tray, target_hwnd=1, fg_hwnd=1)
    prov = _ScriptedProvider(['{"action":"observe","window":0}', '{"action":"give_up","reason":"locked"}'])
    res = run_gui_loop(
        "check taskbar",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        act=True,
        log_path=tmp_path / "exp.jsonl",
        output_fn=lambda _s: None,
    )
    assert res.steps[0].status == "refused"
    assert res.steps[0].reason == "not readable by policy"


def test_agent_stats_missing_and_populated(tmp_path: Path) -> None:
    missing = tmp_path / "none.jsonl"
    out_m: list[str] = []
    assert main_mod.run_agent_stats(log_path=missing, output_fn=out_m.append) == 0
    assert out_m == ["no agent tasks yet"]

    log_p = tmp_path / "agent_log.jsonl"
    rows = [
        {"timestamp": "2027-01-02T10:00:00", "goal": "SECRET_GOAL_TEXT", "goal_length": 15, "status": "finished (verified: evidence checked)", "steps": [{"kind": "finish", "verified": True}], "model_calls": 2, "estimated_tokens": 900, "stop_reason": "finish"},
        {"timestamp": "2027-01-02T10:01:00", "goal_length": 18, "status": "gave_up", "steps": [{"kind": "invalid", "verified": False}], "model_calls": 3, "estimated_tokens": 1200, "stop_reason": "repair_limit"},
    ]
    log_p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    out_s: list[str] = []
    assert main_mod.run_agent_stats(log_path=log_p, output_fn=out_s.append) == 0
    joined = "\n".join(out_s)
    assert "SECRET_GOAL_TEXT" not in joined
    assert "Agent tasks: 2 | verified=1 | not_verified=1" in joined
    assert "Mean calls=2.50" in joined
    assert "goal_len=15" in joined
    assert "goal_len=18" in joined


def test_verbose_prints_truncated_raw_reply_and_never_logs_it(tmp_path: Path) -> None:
    be = _make_synthetic_switch_world("ON")
    long_raw = '{"action":"finish","answer":"' + ("RAW_SECRET_" * 40) + '"}'
    lines_v: list[str] = []
    log_p = tmp_path / "verbose_log.jsonl"
    run_gui_loop(
        "check",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=_ScriptedProvider([long_raw]),
        verbose=True,
        log_path=log_p,
        output_fn=lines_v.append,
    )
    raw_lines = [ln for ln in lines_v if ln.startswith("[raw reply] ")]
    assert len(raw_lines) == 1
    assert len(raw_lines[0]) <= len("[raw reply] ") + 300
    assert "RAW_SECRET_" not in log_p.read_text(encoding="utf-8")

    lines_q: list[str] = []
    run_gui_loop(
        "check",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=_ScriptedProvider([long_raw]),
        verbose=False,
        log_path=tmp_path / "quiet_log.jsonl",
        output_fn=lines_q.append,
    )
    assert not any(ln.startswith("[raw reply] ") for ln in lines_q)


def test_token_budgets_and_agent_stats_main_entrypoint(tmp_path: Path) -> None:
    be = _make_synthetic_switch_world("ON")
    obs1, _ = build_observation("turn off", be.windows, list(be.controls.values()), selected_window_index=None, include_controls=False)
    obs2, _ = build_observation("turn off", be.windows, list(be.controls.values()), selected_window_index=0, heading_leaf="Display", include_controls=True)
    assert len(GUI_LOOP_SYSTEM_INSTRUCTION) // 4 <= 520
    assert (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs1)) // 4 <= 700
    assert (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs2)) // 4 <= 900

    env_file = tmp_path / "empty.env"
    env_file.write_text("", encoding="utf-8")
    cfg = load_config(config_path=EXAMPLE_TOML, env_path=env_file)
    cfg = replace(cfg, brain=replace(cfg.brain, screen_control_enabled=True, gui_actions_enabled=True))
    with (
        patch.object(main_mod, "load_config", return_value=cfg),
        patch("sys.argv", ["loca", "--agent-stats"]),
    ):
        rc = main_mod.main(lock_path=tmp_path / "loca.lock")
    assert rc == 0
