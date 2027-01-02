"""Tests for Prompt 18C: readable-app policy, auto-observe, effect report, honest status."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from loca.agents.gui_actions import GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo
from loca.agents.screen_agent import ScreenAgent
from loca.core.app_policy import BROWSER_PROCESSES, can_list, can_read_for_agent, can_title, is_browser
from loca.core.gui_loop import (
    GUI_LOOP_SYSTEM_INSTRUCTION,
    build_observation,
    describe_effect,
    run_gui_loop,
    undo_last_task,
)
from loca.core.llm_client import BrainResult
from loca.safety.stop import StopFlag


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


def _make_synthetic_flip_backend() -> FakeGuiBackend:
    """Synthetic Settings-like window with a two-state button 'Turn on now' <-> 'Turn off now'."""
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)
    ctrls = [
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
        ControlInfo("Text", "System", True, ctrl_id=1, rect=(525, 68, 640, 115)),
        ControlInfo("Text", "Display", True, ctrl_id=2, rect=(692, 68, 808, 115)),
        ControlInfo("Button", "Turn on now", True, ctrl_id=3, patterns=("InvokePattern",), rect=(550, 200, 700, 240)),
    ]
    be = FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=100, fg_hwnd=100)
    def _flip_click(cid, **_kw):
        c = be.controls.get(cid)
        if c is not None and c.ctrl_id == 3:
            new_name = "Turn off now" if c.name == "Turn on now" else "Turn on now"
            be.controls[cid] = ControlInfo(
                c.control_type, new_name, c.enabled, ctrl_id=c.ctrl_id, patterns=c.patterns, rect=c.rect
            )
            be.actions_log.append({"kind": "click", "id": cid, "after_name": new_name})
            return True, False, f"Clicked '{new_name}'"
        be.actions_log.append({"kind": "click", "id": cid})
        return True, False, "Clicked"
    be.click_control = _flip_click  # type: ignore[method-assign]
    return be


def test_app_policy_browsers_never_readable_and_leak_test(tmp_path: Path) -> None:
    for b in BROWSER_PROCESSES:
        assert is_browser(b) is True
        assert can_title(b, "Secret Tab") is False
        assert can_read_for_agent(b, "Secret Tab") is False
    assert can_list("Code.exe") is False
    assert can_read_for_agent("SystemSettings.exe", "Settings") is True
    assert can_read_for_agent("notepad.exe", "*Untitled - Notepad") is True

    chrome = WindowInfo("SECRET_TAB_TITLE", "chrome.exe", "Chrome_WidgetWin_1", True, hwnd=1, pid=10)
    firefox = WindowInfo("SECRET_FF_TITLE", "firefox.exe", "MozillaWindowClass", True, hwnd=2, pid=20)
    blocked = WindowInfo("Code - secret.py", "Code.exe", "Chrome_WidgetWin_1", True, hwnd=3, pid=30)
    settings_w = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=4, pid=40)
    notepad_w = WindowInfo("*Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=5, pid=50)
    secret_ctrls = [ControlInfo("Hyperlink", "SECRET_BOOKMARK", True, ctrl_id=99, patterns=("InvokePattern",))]
    be = FakeGuiBackend(
        windows=[chrome, firefox, blocked, settings_w, notepad_w],
        controls=secret_ctrls,
        active_window=chrome,
        target_hwnd=1,
        fg_hwnd=1,
    )
    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        '{"action":"give_up","reason":"blocked"}',
    ])
    res = run_gui_loop(
        "read something",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        act=True,
        log_path=tmp_path / "agent_log.jsonl",
        output_fn=lambda _s: None,
    )
    for p in prov.prompts:
        assert "SECRET_TAB_TITLE" not in p
        assert "SECRET_FF_TITLE" not in p
        assert "SECRET_BOOKMARK" not in p
        assert "Code.exe" not in p
        assert "CONTROLS" not in p
        assert "HEADING:" not in p
        assert "(hidden)" in p
    assert res.steps[0].status == "refused"
    assert res.steps[0].reason == "not readable by policy"


def test_call_1_has_no_controls_and_no_heading_and_token_budgets() -> None:
    be = _make_synthetic_flip_backend()
    obs1, ids1 = build_observation("flip", be.windows, list(be.controls.values()), selected_window_index=None, include_controls=False)
    assert "CONTROLS" not in obs1
    assert "HEADING:" not in obs1
    assert ids1 == set()
    sys_est = len(GUI_LOOP_SYSTEM_INSTRUCTION) // 4
    call1_est = (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs1)) // 4
    assert sys_est <= 450, f"sys_est={sys_est}"
    assert call1_est <= 700, f"call1_est={call1_est}"

    obs2, _ids2 = build_observation("flip", be.windows, list(be.controls.values()), selected_window_index=0, heading_leaf="Display", include_controls=True)
    call2_est = (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs2)) // 4
    assert call2_est <= 900, f"call2_est={call2_est}"


def test_auto_observe_two_calls_verified_and_unverified_honest_status(tmp_path: Path) -> None:
    be = _make_synthetic_flip_backend()
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":3,"expect":{"kind":"name_changed","id":3},"final":true}',
    ])
    res = run_gui_loop(
        "turn on display option",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        confirm_fn=lambda _p: "yes",
        log_path=tmp_path / "agent_log.jsonl",
        output_fn=lines.append,
    )
    assert res.status == "finished (verified)"
    assert prov.calls == 2
    assert any("observed Settings" in ln for ln in lines)
    assert any("effect: 'Turn on now' -> 'Turn off now'" in ln for ln in lines)

    # Same scenario with postcondition none -> NOT VERIFIED, Model says + LOCA observed
    be2 = _make_synthetic_flip_backend()
    lines2: list[str] = []
    prov2 = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":3,"expect":{"kind":"none"},"final":true}',
    ])
    res2 = run_gui_loop(
        "turn on display option",
        backend=be2,
        executor=_executor(be2, tmp_path),
        provider=prov2,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        confirm_fn=lambda _p: "yes",
        log_path=tmp_path / "agent_log2.jsonl",
        output_fn=lines2.append,
    )
    assert res2.status == "finished (NOT VERIFIED)"
    assert prov2.calls == 2

    # Explicit finish after postcondition none -> Model says + LOCA observed
    be3 = _make_synthetic_flip_backend()
    lines3: list[str] = []
    prov3 = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":3,"expect":{"kind":"none"},"final":false}',
        '{"action":"finish","answer":"All done"}',
    ])
    res3 = run_gui_loop(
        "turn on display option",
        backend=be3,
        executor=_executor(be3, tmp_path),
        provider=prov3,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        confirm_fn=lambda _p: "yes",
        log_path=tmp_path / "agent_log3.jsonl",
        output_fn=lines3.append,
    )
    assert res3.status == "finished (NOT VERIFIED)"
    assert any("Model says: All done" in ln for ln in lines3)
    assert any("LOCA observed: 'Turn on now' -> 'Turn off now'" in ln for ln in lines3)


def test_effect_report_cases() -> None:
    b = ControlInfo("Button", "Turn on now", True, ctrl_id=1, toggle_state="OFF")
    a_flip = ControlInfo("Button", "Turn off now", True, ctrl_id=1, toggle_state="ON")
    eff, flipped = describe_effect(b, a_flip, before_heading="Home", after_heading="Display")
    assert flipped is True
    assert "'Turn on now' -> 'Turn off now'" in eff
    assert "OFF -> ON" in eff
    assert "heading 'Home' -> 'Display'" in eff

    eff_none, fl_none = describe_effect(b, b)
    assert eff_none == "no visible change" and fl_none is False

    eff_gone, fl_gone = describe_effect(b, None)
    assert eff_gone == "control gone" and fl_gone is False


def test_dry_run_opens_page_and_never_clicks(tmp_path: Path) -> None:
    be = _make_synthetic_flip_backend()
    opened: list[str] = []
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":3,"expect":{"kind":"name_changed","id":3},"final":true}',
    ])
    res = run_gui_loop(
        "turn on option",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        open_settings_fn=lambda p: (opened.append(p) or SimpleNamespace(ok=True, verified=True, message="Opened")),
        act=False,
        log_path=tmp_path / "dry.jsonl",
        output_fn=lines.append,
    )
    assert res.status == "dry_run"
    assert opened == ["display"]
    assert be.actions_log == []
    assert any("[DRY RUN] would click 'Turn on now' (id 3)" in ln for ln in lines)


def test_click_undo_flips_back_through_gate_and_rejects_non_flip(tmp_path: Path) -> None:
    be = _make_synthetic_flip_backend()
    ex = _executor(be, tmp_path)
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":3,"expect":{"kind":"name_changed","id":3},"final":true}',
    ])
    res = run_gui_loop(
        "flip button",
        backend=be,
        executor=ex,
        provider=prov,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        act=True,
        confirm_fn=lambda _p: "yes",
        log_path=tmp_path / "undo.jsonl",
        output_fn=lambda _s: None,
    )
    assert be.controls[3].name == "Turn off now"
    # Declining ASK gate during undo must NOT verify and must NOT flip back
    msgs_decl = undo_last_task(res.undo_stack, ex, be, confirm_fn=lambda _p: "no", output_fn=lambda _s: None)
    assert any("not verified" in m for m in msgs_decl)
    assert be.controls[3].name == "Turn off now"
    msgs = undo_last_task(res.undo_stack, ex, be, confirm_fn=lambda _p: "yes", output_fn=lambda _s: None)
    assert any("verified" in m for m in msgs)
    assert be.controls[3].name == "Turn on now"

    msgs_no = undo_last_task([{"kind": "click", "control_name": "Link", "name_flipped": False}], ex, be, output_fn=lambda _s: None)
    assert any("not undoable:" in m for m in msgs_no)


def test_use_screen_refuses_browser_window() -> None:
    agent = ScreenAgent(screen_control_enabled=True, consent_store=_FakeConsent())
    chrome = WindowInfo("Secret Tab", "chrome.exe", "Chrome_WidgetWin_1", True, hwnd=1, pid=10)
    picked, reason = agent._pick_target_window([chrome], "read chrome tab")
    assert picked is None
    assert "No readable" in reason
