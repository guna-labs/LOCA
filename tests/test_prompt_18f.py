"""Tests for Prompt 18F: RoleKey identity, capability checks, confirmation with state, log v3, stats matrix."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import loca.__main__ as main_mod
from loca.agents.gui_actions import GuiActionExecutor
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    WindowInfo,
    assign_role_keys_from_parents,
    build_role_key,
    find_controls_by_role,
)
from loca.core.gui_loop import (
    MAX_HISTORY_STEPS,
    build_observation,
    evaluate_postcondition,
    resolve_after_control,
    run_gui_loop,
)
from loca.core.llm_client import BrainResult
from loca.safety.stop import StopFlag

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


class _ScriptedProvider:
    def __init__(self, replies: list[str], *, tokens_per_call: int = 120) -> None:
        self._replies = list(replies)
        self._tok = tokens_per_call
        self.calls = 0
        self.prompts: list[str] = []

    def answer_text(self, u: str, _s: str) -> BrainResult:
        self.calls += 1
        self.prompts.append(u)
        txt = self._replies.pop(0) if self._replies else '{"action":"give_up","reason":"done"}'
        return BrainResult(ok=True, text=txt, tokens_used=self._tok, prompt_tokens=max(1, self._tok - 20))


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


def _make_synthetic_two_state_world() -> FakeGuiBackend:
    """SYNTHETIC world modeled on the real sub-page layout (neutral names, shared truncated aid)."""
    w = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=200, pid=300)
    raw = [
        ControlInfo("Group", "Warm option", True, ctrl_id=1, rect=(523, 139, 1773, 225)),
        ControlInfo("Button", "Turn on now", True, ctrl_id=2, rect=(1589, 163, 1752, 203), automation_id="SystemSettings_Display_Opt", class_name="Button", patterns=("InvokePattern",)),
        ControlInfo("Slider", "Strength", True, ctrl_id=3, rect=(1527, 252, 1751, 293), automation_id="SystemSettings_Display_Opt", class_name="Slider", patterns=("RangeValuePattern",)),
        ControlInfo("Text", "Strength", True, ctrl_id=4, rect=(544, 261, 610, 285)),
        ControlInfo("Button", "System", True, ctrl_id=5, rect=(523, 64, 691, 118), class_name="Breadcrumb", patterns=("InvokePattern",)),
        ControlInfo("Button", "Display", True, ctrl_id=6, rect=(691, 64, 860, 118), class_name="Breadcrumb", patterns=("InvokePattern",)),
        ControlInfo("Text", "Subpage", True, ctrl_id=10, rect=(861, 68, 1034, 115)),
    ]
    pmap = {1: None, 2: 1, 3: None, 4: None, 5: None, 6: None, 10: None}
    ctrls = assign_role_keys_from_parents(raw, pmap)
    be = FakeGuiBackend(windows=[w], controls=ctrls, active_window=w, target_hwnd=200, fg_hwnd=200)

    def _flip_click(cid, **_kw):
        c = be.controls.get(cid)
        if c is not None and cid == 2:
            # New RuntimeId, wider rect, flipped label, SAME RoleKey!
            be.controls[2] = ControlInfo(
                c.control_type, "Turn off now", True, ctrl_id=2,
                rect=(1560, 163, 1752, 203), automation_id=c.automation_id,
                class_name=c.class_name, patterns=c.patterns,
                runtime_id=(99, 99), role_key=c.role_key,
            )
            be.actions_log.append({"kind": "click", "id": cid, "flipped": True})
            return True, False, "Flipped"
        be.actions_log.append({"kind": "click", "id": cid})
        return True, False, "Clicked"

    be.click_control = _flip_click  # type: ignore[method-assign]
    return be


def test_two_state_button_verified_label_two_calls_not_nav(tmp_path: Path) -> None:
    be = _make_synthetic_two_state_world()
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"open_settings_page","page":"display"}',
        '{"action":"click","id":2,"expect":{"kind":"name_changed","id":2},"final":true}',
    ])
    res = run_gui_loop(
        "turn on option",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        open_settings_fn=lambda _p: SimpleNamespace(ok=True, verified=True, message="Opened"),
        confirm_fn=lambda _p: "yes",
        act=True,
        log_path=tmp_path / "l.jsonl",
        output_fn=lines.append,
    )
    joined = "\n".join(lines)
    assert res.status == "finished (verified (label))"
    assert "verified (label: 'Turn on now' -> 'Turn off now')" in joined
    assert "final ignored" not in joined
    assert "navigated" not in joined.lower()
    assert prov.calls == 2


def test_nav_card_real_fixture_then_subpage_button_verified_label(tmp_path: Path) -> None:
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    w = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)
    be.windows = [w]
    be.active_window = w
    be.target_hwnd = 100
    be.fg_hwnd = 100
    be.controls[101] = ControlInfo("Text", "Display", True, ctrl_id=101, rect=(525, 68, 640, 115))
    sub_btn = ControlInfo(
        "Button", "Turn on now", True, ctrl_id=200,
        rect=(1589, 163, 1752, 203), automation_id="Opt_Btn",
        class_name="Button", patterns=("InvokePattern",),
        role_key="rk:button|Button|Opt_Btn|group::|0",
    )

    def _nav_or_flip(cid, **_kw):
        c = be.controls.get(cid)
        if c is not None and cid == 3:
            be.controls = {
                101: ControlInfo("Text", "Night light", True, ctrl_id=101, rect=(525, 68, 700, 115)),
                200: sub_btn,
            }
            return True, False, "Navigated"
        if c is not None and cid == 200:
            be.controls[200] = ControlInfo(
                c.control_type, "Turn off now", True, ctrl_id=200,
                rect=(1550, 163, 1752, 203), automation_id=c.automation_id,
                class_name=c.class_name, patterns=c.patterns,
                role_key=c.role_key,
            )
            return True, False, "Flipped"
        return True, False, "Clicked"

    be.click_control = _nav_or_flip  # type: ignore[method-assign]
    lines: list[str] = []
    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        '{"action":"click","id":3,"expect":{"kind":"name_changed","id":3},"final":true}',
        '{"action":"click","id":200,"expect":{"kind":"name_changed","id":200},"final":true}',
    ])
    res = run_gui_loop(
        "turn on option",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        confirm_fn=lambda _p: "yes",
        act=True,
        log_path=tmp_path / "nav.jsonl",
        output_fn=lines.append,
    )
    joined = "\n".join(lines)
    assert "final ignored: navigated" in joined
    assert res.status == "finished (verified (label))"
    assert prov.calls == 3


def test_switch_world_polarity_confirmation_shows_current_and_expected(tmp_path: Path) -> None:
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    tc = next(c for c in be.controls.values() if c.class_name == "ToggleSwitch")
    prompts: list[str] = []
    lines: list[str] = []
    # Force ASK via non-allow or just inspect confirm_extra passed on toggle if ASK fires
    be.windows = [WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=100, pid=200)]
    be.active_window = be.windows[0]
    be.target_hwnd = 100
    be.fg_hwnd = 100

    # Make gate ask by spying on executor.execute
    ex = _executor(be, tmp_path)
    orig_exec = ex.execute
    seen_extra: list[str] = []

    def _spy(action, **kw):
        seen_extra.append(kw.get("confirm_extra", ""))
        return orig_exec(action, **kw)

    ex.execute = _spy  # type: ignore[method-assign]
    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        json.dumps({"action": "toggle", "id": tc.ctrl_id, "expect": "ON", "final": True}),
    ])
    res = run_gui_loop(
        "turn off option",
        backend=be,
        executor=ex,
        provider=prov,
        confirm_fn=lambda p: (prompts.append(p), "yes")[1],
        act=True,
        log_path=tmp_path / "sw.jsonl",
        output_fn=lines.append,
    )
    assert res.status == "finished (verified (state))"
    assert any("currently OFF, expected ON" in s for s in seen_extra)
    assert any("OFF -> ON" in ln for ln in lines)


def test_role_key_edge_cases_and_never_snapshot_id() -> None:
    # Shared aid across different types stays distinct
    s_ctrl = ControlInfo("Slider", "Strength", True, ctrl_id=1, automation_id="SharedAid", class_name="Slider", rect=(0, 0, 10, 10))
    b_ctrl = ControlInfo("Button", "Action", True, ctrl_id=2, automation_id="SharedAid", class_name="Button", rect=(0, 0, 10, 10))
    assert build_role_key(s_ctrl) != build_role_key(b_ctrl)

    # Identical siblings distinguished by ordinal
    sib_a = ControlInfo("Button", "Item", True, ctrl_id=10, automation_id="Dup", class_name="Button")
    sib_b = ControlInfo("Button", "Item", True, ctrl_id=11, automation_id="Dup", class_name="Button")
    assigned = assign_role_keys_from_parents([sib_a, sib_b], {10: None, 11: None})
    assert assigned[0].role_key != assigned[1].role_key

    # Ambiguous identity -> NOT VERIFIED (ambiguous identity)
    dup_after = [
        ControlInfo("Button", "X", True, ctrl_id=10, role_key=assigned[0].role_key),
        ControlInfo("Button", "Y", True, ctrl_id=99, role_key=assigned[0].role_key),
    ]
    assert resolve_after_control(assigned[0], dup_after) == (None, "ambiguous identity")
    assert evaluate_postcondition({"kind": "name_changed", "id": 10}, before_controls={10: assigned[0]}, after_controls=dup_after)[1] == "NOT VERIFIED (ambiguous identity)"

    # Control gone -> NOT VERIFIED (control gone)
    assert resolve_after_control(assigned[0], []) == (None, "control gone")
    assert evaluate_postcondition({"kind": "name_changed", "id": 10}, before_controls={10: assigned[0]}, after_controls=[])[1] == "NOT VERIFIED (control gone)"

    # Never lookup by snapshot id: same ctrl_id=10 with different role_key is NOT matched
    diff_after = [ControlInfo("Text", "Different", True, ctrl_id=10, role_key="rk:text|||0")]
    assert evaluate_postcondition({"kind": "name_changed", "id": 10}, before_controls={10: assigned[0]}, after_controls=diff_after)[1] == "NOT VERIFIED (control gone)"


def test_capability_checks_reject_before_confirmation(tmp_path: Path) -> None:
    be = _make_synthetic_two_state_world()
    # Add a switch so feedback lists SWITCHES
    be.controls[99] = ControlInfo("Button", "Main Switch", True, ctrl_id=99, toggle_state="OFF", class_name="ToggleSwitch", patterns=("TogglePattern",), role_key="rk:button|ToggleSwitch||0")
    confirm_calls = 0

    def _cf(_p: str) -> str:
        nonlocal confirm_calls
        confirm_calls += 1
        return "yes"

    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        '{"action":"toggle","id":5,"expect":"ON","final":true}',
        '{"action":"click","id":4,"expect":{"kind":"name_changed","id":4},"final":true}',
        '{"action":"give_up","reason":"stopped"}',
    ])
    lines: list[str] = []
    run_gui_loop(
        "toggle something",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        confirm_fn=_cf,
        act=True,
        log_path=tmp_path / "cap.jsonl",
        output_fn=lines.append,
    )
    joined = "\n".join(lines)
    assert confirm_calls == 0
    assert "has no toggle pattern. SWITCHES:" in joined
    assert "is not clickable" in joined


def test_declined_action_not_asked_twice(tmp_path: Path) -> None:
    be = _make_synthetic_two_state_world()
    confirm_calls = 0

    def _cf(_p: str) -> str:
        nonlocal confirm_calls
        confirm_calls += 1
        return "no"

    prov = _ScriptedProvider([
        '{"action":"observe","window":0}',
        '{"action":"click","id":2,"expect":{"kind":"name_changed","id":2},"final":true}',
        '{"action":"click","id":2,"expect":{"kind":"name_changed","id":2},"final":true}',
        '{"action":"click","id":2,"expect":{"kind":"name_changed","id":2},"final":true}',
    ])
    lines: list[str] = []
    res = run_gui_loop(
        "turn on option",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        confirm_fn=_cf,
        act=True,
        log_path=tmp_path / "dec.jsonl",
        output_fn=lines.append,
    )
    assert confirm_calls == 1
    assert any("declined earlier" in ln for ln in lines)
    assert res.stop_reason == "declined_earlier"


def test_alias_hint_on_real_fixture() -> None:
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    tc = next(c for c in be.controls.values() if c.class_name == "ToggleSwitch")
    obs, _ids = build_observation("night light", be.windows, list(be.controls.values()), selected_window_index=0)
    assert f"(same name as SWITCH id {tc.ctrl_id})" in obs


def test_log_schema_v3_and_stats_matrix(tmp_path: Path) -> None:
    lp = tmp_path / "agent_log.jsonl"
    be = _make_synthetic_two_state_world()
    secret_goal = "secret goal phrase xyz"
    run_gui_loop(
        secret_goal,
        backend=be,
        executor=_executor(be, tmp_path),
        provider=_ScriptedProvider([
            '{"action":"observe","window":0}',
            '{"action":"click","id":2,"expect":{"kind":"name_changed","id":2},"final":true}',
        ]),
        confirm_fn=lambda _p: "yes",
        act=True,
        log_path=lp,
        output_fn=lambda _s: None,
    )
    raw = lp.read_text(encoding="utf-8")
    assert secret_goal not in raw
    rec = json.loads(raw.strip().splitlines()[-1])
    assert rec["schema_version"] == 4
    acted_step = next(s for s in rec["steps"] if s["kind"] == "click")
    assert acted_step["expect"] == "name_changed"
    assert acted_step["name_before"] == "Turn on now"
    assert acted_step["name_after"] == "Turn off now"
    assert acted_step["tier"] == "verified (label)"
    assert acted_step["evidence"]

    # Append a v1 and v2 record and verify --agent-stats separates v1/v2/v3 and prints matrix
    with open(lp, "a", encoding="utf-8") as f:
        f.write(json.dumps({"goal_length": 5, "steps": [], "model_calls": 1, "estimated_tokens": 100, "stop_reason": "finish"}) + "\n")
        f.write(json.dumps({"schema_version": 2, "goal_length": 5, "acted": True, "status": "finished (verified (state))", "tier": "verified (state)", "verdict": "no", "steps": [{"kind": "toggle", "verified": True}], "model_calls": 2, "estimated_tokens": 200, "stop_reason": "verified_final"}) + "\n")
    out: list[str] = []
    rc = main_mod.run_agent_stats(log_path=lp, output_fn=out.append)
    assert rc == 0
    txt = "\n".join(out)
    assert "By schema: v1=1 | v2=1 | v3=0 | v4=1" in txt
    assert "FALSE-VERIFIED=1 (v3=0)" in txt
    assert "Tier x verdict:" in txt


def test_history_compaction_and_token_warning(tmp_path: Path) -> None:
    be = _make_synthetic_two_state_world()
    prov = _ScriptedProvider(
        [
            '{"action":"observe","window":0}',
            '{"action":"observe","window":0}',
            '{"action":"observe","window":0}',
            '{"action":"observe","window":0}',
            '{"action":"observe","window":0}',
            '{"action":"give_up","reason":"done"}',
        ],
        tokens_per_call=900,
    )
    lines: list[str] = []
    res = run_gui_loop(
        "check",
        backend=be,
        executor=_executor(be, tmp_path),
        provider=prov,
        act=True,
        max_steps=6,
        max_calls=6,
        log_path=tmp_path / "tok.jsonl",
        output_fn=lines.append,
    )
    assert res.tokens_used > 4000
    assert any("token warning" in ln for ln in lines)
    last_prompt = prov.prompts[-1]
    hist_part = last_prompt.split("HISTORY:\n", 1)[1].split("\nOBSERVATION:", 1)[0]
    hist_lines = [ln for ln in hist_part.splitlines() if ln.strip()]
    assert len(hist_lines) <= MAX_HISTORY_STEPS
