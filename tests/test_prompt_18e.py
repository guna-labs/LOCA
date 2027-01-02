"""Tests for Prompt 18E: element identity, evidence tiers, safe undo, human verdicts."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import loca.__main__ as main_mod
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo, control_fingerprint
from loca.core.gui_loop import (
    GUI_LOOP_SYSTEM_INSTRUCTION,
    append_verdict_to_log,
    build_observation,
    evaluate_postcondition,
    run_gui_loop,
    undo_last_task,
)
from loca.core.llm_client import BrainResult
from loca.safety.stop import StopFlag

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


class _ScriptedProvider:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls = 0

    def answer_text(self, _u: str, _s: str) -> BrainResult:
        self.calls += 1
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


def _make_nav_world() -> FakeGuiBackend:
    """World built from real display_night_light.json made reactive with synthetic sub-page & browser link."""
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    # Tag existing Display controls with stable RuntimeIds + Display heading texts
    w = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)
    be.windows = [w]
    be.active_window = w
    be.target_hwnd = 100
    be.fg_hwnd = 100
    be.controls[101] = ControlInfo("Text", "Settings", True, ctrl_id=101, rect=(63, 20, 1687, 40), runtime_id=(1, 101))
    be.controls[102] = ControlInfo("Text", "USERNAME", True, ctrl_id=102, rect=(110, 85, 205, 109), runtime_id=(1, 102))
    be.controls[103] = ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=103, rect=(110, 109, 205, 129), runtime_id=(1, 103))
    be.controls[104] = ControlInfo("Text", "Home", True, ctrl_id=104, rect=(75, 190, 122, 214), runtime_id=(1, 104))
    be.controls[105] = ControlInfo("Text", "Display", True, ctrl_id=105, rect=(525, 68, 640, 115), runtime_id=(1, 105))
    # Give fixture controls unique RuntimeIds
    for cid, c in list(be.controls.items()):
        if c.runtime_id is None:
            be.controls[cid] = ControlInfo(
                c.control_type, c.name, c.enabled, c.toggle_state, c.checked, c.selected,
                c.ctrl_id, c.is_password, c.rect, c.automation_id, c.class_name, c.tree_pos,
                c.sibling_index, c.patterns, runtime_id=(1, cid),
            )
    be._subpage_controls = {
        101: be.controls[101],
        102: be.controls[102],
        103: be.controls[103],
        104: be.controls[104],
        105: ControlInfo("Text", "Night light", True, ctrl_id=105, rect=(525, 68, 700, 115), runtime_id=(2, 105)),
        # Same numeric id=3 now denotes a DIFFERENT element!
        3: ControlInfo("Button", "Adjusting display brightness automatically", True, ctrl_id=3, runtime_id=(2, 300), patterns=("InvokePattern",)),
        7: ControlInfo("Button", "Night light", True, ctrl_id=7, toggle_state="OFF", class_name="ToggleSwitch", patterns=("TogglePattern",), runtime_id=(1, 7)),
        20: ControlInfo("Hyperlink", "Help link", True, ctrl_id=20, patterns=("InvokePattern",), runtime_id=(2, 20)),
    }
    def _nav_click(cid, **_kw):
        c = be.controls.get(cid)
        if c is not None and cid == 3 and c.name == "Night light":
            # Card navigates to sub-page; id=3 reused by a different control!
            be.controls = dict(be._subpage_controls)
            be.actions_log.append({"kind": "click", "id": cid, "nav": True})
            return True, False, "Navigated"
        if c is not None and cid == 20:
            # Link opens fake chrome.exe window
            be.windows.append(WindowInfo("Secret Web", "chrome.exe", "Chrome_WidgetWin_1", True, hwnd=999, pid=9999))
            be.actions_log.append({"kind": "click", "id": cid, "opened": "chrome.exe"})
            return True, False, "Opened link"
        be.actions_log.append({"kind": "click", "id": cid})
        return True, False, "Clicked"
    be.click_control = _nav_click  # type: ignore[method-assign]
    return be


def test_reproduce_card_nav_final_ignored_then_toggle_verified_state(tmp_path: Path) -> None:
    be = _make_nav_world()
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        '{"action":"click","id":3,"expect":{"kind":"name_changed","id":3},"final":true}',
        '{"action":"toggle","id":7,"expect":"ON","final":true}',
    ])
    res = run_gui_loop(
        "turn on night light",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        confirm_fn=lambda _p: "yes",
        act=True,
        log_path=tmp_path / "l.jsonl",
        output_fn=lines.append,
    )
    joined = "\n".join(lines)
    assert "navigated to 'Night light'" in joined
    assert "final ignored: navigated" in joined
    assert "NOT VERIFIED (control gone)" in joined
    assert res.status == "finished (verified (state))"
    assert prov.calls == 3


def test_evidence_tiers_and_finish_evidence(tmp_path: Path) -> None:
    b_sw = {5: ControlInfo("Button", "Sw", True, ctrl_id=5, toggle_state="OFF", runtime_id=(9, 5))}
    a_sw_on = [ControlInfo("Button", "Sw", True, ctrl_id=5, toggle_state="ON", runtime_id=(9, 5))]
    a_sw_diff = [ControlInfo("Button", "Sw", True, ctrl_id=5, toggle_state="ON", class_name="DifferentControl", runtime_id=(9, 999))]

    assert evaluate_postcondition({"kind": "state", "id": 5, "value": "ON"}, before_controls=b_sw, after_controls=a_sw_on)[1] == "verified (state)"
    assert evaluate_postcondition({"kind": "state", "id": 5, "value": "ON"}, before_controls=b_sw, after_controls=a_sw_diff)[1] == "NOT VERIFIED (control gone)"
    assert evaluate_postcondition({"kind": "name_changed", "id": 5}, before_controls=b_sw, after_controls=[ControlInfo("Button", "Renamed", True, ctrl_id=5, class_name="DifferentControl", runtime_id=(9, 999))], navigated=False)[1] == "NOT VERIFIED (control gone)"
    assert evaluate_postcondition({"kind": "name_changed", "id": 5}, before_controls=b_sw, after_controls=[ControlInfo("Button", "Renamed", True, ctrl_id=5, runtime_id=(9, 5))], navigated=False)[1] == "verified (label)"
    assert evaluate_postcondition({"kind": "name_changed", "id": 5}, before_controls=b_sw, after_controls=[ControlInfo("Button", "Renamed", True, ctrl_id=5, runtime_id=(9, 5))], navigated=True)[1] == "NOT VERIFIED (navigated)"
    assert evaluate_postcondition({"kind": "heading", "value": "Display"}, before_controls=b_sw, after_controls=a_sw_on, after_heading="Display")[1] == "verified (navigation)"
    assert evaluate_postcondition({"kind": "element_exists", "name": "Sw"}, before_controls=b_sw, after_controls=a_sw_on)[1] == "NOT VERIFIED (weak evidence)"
    assert evaluate_postcondition({"kind": "none"}, before_controls=b_sw, after_controls=a_sw_on)[1] == "NOT VERIFIED (none)"

    # finish.evidence weak vs strong
    be = _make_nav_world()
    r_weak = run_gui_loop(
        "check",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=_ScriptedProvider([
            '{"action":"observe","window":0}',
            '{"action":"finish","answer":"Off visible","evidence":{"kind":"element_exists","name":"Off"}}',
        ]),
        act=True,
        log_path=tmp_path / "weak.jsonl",
        output_fn=lambda _s: None,
    )
    assert r_weak.status == "NOT VERIFIED (weak evidence)"


def test_new_window_warning_and_safe_undo_and_hyperlink_refusal(tmp_path: Path) -> None:
    be = _make_nav_world()
    # Jump to subpage directly for link click test
    be.controls = dict(be._subpage_controls)
    lines: list[str] = []
    ex = _executor(be, tmp_path)
    res = run_gui_loop(
        "open help",
        backend=be,
        executor=ex,
        provider=_ScriptedProvider([
            '{"action":"observe","window":0}',
            '{"action":"click","id":20,"expect":{"kind":"none"},"final":true}',
        ]),
        confirm_fn=lambda _p: "yes",
        act=True,
        log_path=tmp_path / "nw.jsonl",
        output_fn=lines.append,
    )
    assert any("WARNING: this action opened chrome.exe" in ln for ln in lines)
    assert "Secret Web" not in "\n".join(lines)
    # Undo refuses Hyperlink directly
    msgs_link = undo_last_task(res.undo_stack, ex, be, output_fn=lambda _s: None)
    assert any("refused" in m.lower() and "hyperlink" in m.lower() for m in msgs_link)

    # Executor itself refuses Hyperlink when is_undo=True
    res_ex = ex.execute(
        GuiAction(kind="click", snapshot_id=be.current_snapshot_id, control_id=20),
        is_undo=True,
        confirm_fn=lambda _p: "yes",
    )
    assert res_ex.ok is False and res_ex.reason == "hyperlink_refused_in_undo"

    # Undo after navigation -> not undoable: navigated
    msgs_nav = undo_last_task([{"kind": "click", "control_type": "Button", "control_name": "Card", "navigated": True}], ex, be, output_fn=lambda _s: None)
    assert any("not undoable: navigated" in m for m in msgs_nav)

    # Undo after opening window -> not undoable: opened a window
    msgs_win = undo_last_task([{"kind": "click", "control_type": "Button", "control_name": "Btn", "opened_window": True}], ex, be, output_fn=lambda _s: None)
    assert any("not undoable: opened a window" in m for m in msgs_win)


def test_confirmation_text_and_hyperlink_warning(tmp_path: Path) -> None:
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)
    link = ControlInfo("Hyperlink", "Help link", True, ctrl_id=1, patterns=("InvokePattern",))
    be = FakeGuiBackend(windows=[win], controls=[link], active_window=win, target_hwnd=100, fg_hwnd=100)
    ex = _executor(be, tmp_path)
    seen_prompts: list[str] = []
    ex.execute(
        GuiAction(kind="click", snapshot_id=be.current_snapshot_id, control_id=1),
        heading="Display",
        confirm_fn=lambda p: (seen_prompts.append(p) or "no"),
    )
    assert len(seen_prompts) == 1
    p = seen_prompts[0]
    assert "Hyperlink" in p
    assert "SystemSettings.exe" in p
    assert "heading 'Display'" in p
    assert "this link may open a web page" in p


def test_observation_grouping_and_token_budgets() -> None:
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    obs, _ = build_observation("turn off night light", be.windows, list(be.controls.values()), selected_window_index=0, heading_leaf="Display", include_controls=True)
    assert "SWITCHES:" in obs
    assert "BUTTONS:" in obs
    assert obs.index("SWITCHES:") < obs.index("BUTTONS:")
    sys_est = len(GUI_LOOP_SYSTEM_INSTRUCTION) // 4
    obs1, _ = build_observation("turn off", be.windows, list(be.controls.values()), selected_window_index=None, include_controls=False)
    call1_est = (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs1)) // 4
    call2_est = (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(obs)) // 4
    assert sys_est <= 600, f"sys_est={sys_est}"
    assert call1_est <= 700, f"call1_est={call1_est}"
    assert call2_est <= 950, f"call2_est={call2_est}"


def test_human_verdict_schema_v2_and_false_verified_missed_stats(tmp_path: Path) -> None:
    log_p = tmp_path / "agent_log.jsonl"
    be = _make_nav_world()
    run_gui_loop(
        "PRIVATE_GOAL_ABC",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=_ScriptedProvider([
            '{"action":"observe","window":0}',
            '{"action":"toggle","id":7,"expect":"ON","final":true}',
        ]),
        act=True,
        log_path=log_p,
        output_fn=lambda _s: None,
    )
    append_verdict_to_log(log_p, "no")
    rec = json.loads(log_p.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert rec["schema_version"] == 3
    assert rec["verdict"] == "no"
    assert "PRIVATE_GOAL_ABC" not in log_p.read_text(encoding="utf-8")

    # Add a MISSED record + an unlabelled legacy record
    extra = [
        {"schema_version": 2, "timestamp": "2027-01-02T12:00:00", "goal_length": 10, "acted": True, "status": "NOT VERIFIED (none)", "tier": "NOT VERIFIED (none)", "verdict": "yes", "steps": [], "model_calls": 2, "estimated_tokens": 500, "stop_reason": "finish"},
        {"timestamp": "2027-01-02T11:00:00", "goal_length": 10, "status": "gave_up", "steps": [], "model_calls": 3, "estimated_tokens": 800, "stop_reason": "give_up"},
    ]
    with open(log_p, "a", encoding="utf-8") as f:
        for e in extra:
            f.write(json.dumps(e) + "\n")

    out: list[str] = []
    main_mod.run_agent_stats(log_path=log_p, output_fn=out.append)
    joined = "\n".join(out)
    assert "FALSE-VERIFIED=1" in joined
    assert "MISSED=1" in joined
    assert "unlabelled=1" in joined
    assert "PRIVATE_GOAL_ABC" not in joined
