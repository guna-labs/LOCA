"""Prompt 16Z tests: complete pattern probing, single state reader, dump filters, ctrl+a, keys path."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import uiautomation as auto

import loca.__main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    SUPPORTED_PATTERN_NAMES,
    WindowInfo,
    all_pattern_names,
    read_control_state,
    supported_patterns,
)
from loca.core.models import Level, Result, ToolSpec
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


def _make_settings(*, mode: str = "auto") -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, screen_control_enabled=True, gui_actions_enabled=True, gui_input_mode=mode),
        network=NetworkConfig(offline_ok=True),
    )


def _make_app_agent(cfg: Settings) -> AppAgent:
    fake_apps_json = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    return AppAgent(settings=cfg, list_apps_fn=lambda stop_flag=None: fake_apps_json, launcher_fn=lambda _id: None)


def _make_fake_sys_win():
    class _FakeSysWin:
        def tools(self):
            return [
                ToolSpec(
                    name="open_settings_page",
                    description="Open a Windows Settings page by slug.",
                    params=(),
                    level=Level.SAFE,
                    handler=lambda page="display": Result(ok=True, message=f"Opened {page}"),
                    agent="system_windows",
                )
            ]

    return _FakeSysWin()


def _make_exec(tmp_path: Path, backend: FakeGuiBackend) -> GuiActionExecutor:
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    return GuiActionExecutor(
        backend=backend,
        gui_actions_enabled=True,
        gui_input_mode="auto",
        consent_store=store,
        audit_log_path=tmp_path / "gui_log.jsonl",
        output_fn=lambda _s: None,
    )


def test_contract_probe_covers_every_installed_pattern_id():
    expected = tuple(sorted(k for k, v in vars(auto.PatternId).items() if k.endswith("Pattern") and isinstance(v, int)))
    assert len(expected) >= 25
    assert all_pattern_names(auto) == expected
    assert SUPPORTED_PATTERN_NAMES == expected
    # Every name must actually exist on auto.PatternId
    for name in SUPPORTED_PATTERN_NAMES:
        assert isinstance(getattr(auto.PatternId, name), int)


def test_supported_patterns_and_read_control_state_rich_patterns():
    pat_map = {
        auto.PatternId.TogglePattern: SimpleNamespace(ToggleState=1),
        auto.PatternId.RangeValuePattern: SimpleNamespace(Value=48.0, Minimum=0.0, Maximum=100.0),
        auto.PatternId.ExpandCollapsePattern: SimpleNamespace(ExpandCollapseState=1),
        auto.PatternId.SelectionItemPattern: SimpleNamespace(IsSelected=True),
        auto.PatternId.InvokePattern: SimpleNamespace(),
        auto.PatternId.ValuePattern: SimpleNamespace(IsReadOnly=False, Value="SECRET_DO_NOT_LEAK"),
        auto.PatternId.TextPattern: SimpleNamespace(DocumentRange=SimpleNamespace(GetText=lambda _n: "SECRET_DO_NOT_LEAK")),
    }
    ctrl = SimpleNamespace(GetPattern=lambda pid: pat_map.get(pid))
    pats = supported_patterns(ctrl, auto)
    assert {
        "TogglePattern",
        "RangeValuePattern",
        "ExpandCollapsePattern",
        "SelectionItemPattern",
        "InvokePattern",
        "ValuePattern",
        "TextPattern",
    }.issubset(pats)

    st = read_control_state(ctrl, auto)
    assert st["toggle_state"] == "ON"
    assert st["range_value"] == 48.0
    assert st["range_min"] == 0.0
    assert st["range_max"] == 100.0
    assert st["expand_state"] == "Expanded"
    assert st["selected"] is True
    assert st["read_only"] is False
    assert st["value_length"] == len("SECRET_DO_NOT_LEAK")
    # Never leaks raw text value
    assert "SECRET_DO_NOT_LEAK" not in repr(st)


def test_toggle_demo_uses_read_control_state_and_picks_toggle_not_card(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    ctrls = [
        ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="Button", patterns=("InvokePattern",), toggle_state=None),
        ControlInfo("Group", "Night light", True, ctrl_id=2, class_name="NamedContainerAutomationPeer", patterns=(), toggle_state=None),
        ControlInfo("Button", "Night light", True, ctrl_id=3, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF"),
    ]
    be = FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=0x777, fg_hwnd=0x777)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light",
        cfg,
        sys_win_agent=_make_fake_sys_win(),
        backend=be,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "toggle.jsonl",
    )
    assert rc == 0
    assert getattr(be, "read_control_state_calls", 0) > 0
    assert all(entry.get("id") == 3 for entry in be.actions_log)
    assert be.controls[3].toggle_state == "OFF"
    assert any("waited=" in ln for ln in outs)


def test_toggle_demo_waits_for_state_bearing_control_and_times_out_after_8s(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x778, pid=556)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # 1. First poll empty, then populated (requires 2 consecutive stable polls) -> succeeds
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=1, patterns=("TogglePattern",), toggle_state="OFF")],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    orig_enum = be.snapshot_from_enumeration
    calls = [0]

    def _delayed_enum(w_info, raw_node, max_depth=14, max_nodes=800):
        calls[0] += 1
        if calls[0] == 1:
            be.current_snapshot_id += 1
            return be.current_snapshot_id, []
        return orig_enum(w_info, raw_node, max_depth=max_depth, max_nodes=max_nodes)

    be.snapshot_from_enumeration = _delayed_enum  # type: ignore[method-assign]
    outs: list[str] = []
    now = [0.0]
    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "delay.jsonl",
    )
    assert rc == 0 and calls[0] == 3
    assert any("waited=0.60s" in ln for ln in outs)

    # 2. Never populated within 15s -> FAIL + CANDIDATES
    be_empty = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=1, patterns=("InvokePattern",), toggle_state=None)],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    outs2: list[str] = []
    now2 = [0.0]
    rc2 = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_empty, consent_store=store,
        output_fn=outs2.append, sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s), mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "empty.jsonl",
    )
    assert rc2 == 1 and now2[0] >= 15.0
    assert any("CANDIDATES:" in ln for ln in outs2)


def test_dump_app_controls_match_limit_skips_chrome_and_no_text_values():
    def _mk_node(ctype, name, *, aid="", cls="", rect=(0, 0, 100, 30), pats=None, children=()):
        pmap = pats or {}
        br = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
        return SimpleNamespace(
            ControlTypeName=ctype,
            Name=name,
            AutomationId=aid,
            ClassName=cls,
            BoundingRectangle=br,
            IsOffscreen=False,
            IsEnabled=True,
            IsKeyboardFocusable=True,
            HasKeyboardFocus=False,
            GetPattern=lambda pid: pmap.get(pid),
            GetChildren=lambda: list(children),
        )

    child = _mk_node("TextControl", "On schedule", rect=(10, 50, 80, 70))
    slider = _mk_node(
        "SliderControl",
        "Strength",
        aid="str_slider",
        pats={
            auto.PatternId.RangeValuePattern: SimpleNamespace(Value=45.0, Minimum=0.0, Maximum=100.0),
            auto.PatternId.ValuePattern: SimpleNamespace(IsReadOnly=False, Value="TOP_SECRET"),
        },
        children=[child],
    )
    chrome_close = _mk_node("ButtonControl", "Close", rect=(900, 0, 950, 30), pats={auto.PatternId.InvokePattern: SimpleNamespace()})
    empty_noise = _mk_node("GroupControl", "EmptyNoise", rect=(0, 0, 0, 0), pats={})
    parent_grp = _mk_node("GroupControl", "Night light panel", rect=(0, 0, 500, 300), children=[slider])
    win_node = _mk_node("WindowControl", "Settings", rect=(0, 0, 1000, 800), children=[chrome_close, empty_noise, parent_grp])

    be = GuiBackend()
    be._uia = SimpleNamespace(PatternId=auto.PatternId, GetRootControl=lambda: SimpleNamespace(GetChildren=lambda: [win_node]))
    be.list_windows = lambda: [WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x1, pid=10)]  # type: ignore[method-assign]

    # Default dump skips chrome Close and empty-rect no-pattern noise
    ok, lines = be.dump_app_controls("settings", limit=60)
    assert ok is True
    joined = "\n".join(lines)
    assert "Close" not in joined
    assert "EmptyNoise" not in joined
    assert "RangeValuePattern" in joined
    assert "range=45.0[0.0..100.0]" in joined
    assert "TOP_SECRET" not in joined

    # --match includes matched control, its parent, and direct children
    ok_m, lines_m = be.dump_app_controls("settings", match="Strength", limit=10)
    assert ok_m is True
    jm = "\n".join(lines_m)
    assert "Night light panel" in jm
    assert "Strength" in jm
    assert "On schedule" in jm

    # --limit enforced
    ok_l, lines_l = be.dump_app_controls("settings", limit=1)
    assert ok_l is True
    assert len(lines_l) <= 2  # header + 1 control


def test_ctrl_a_verification_full_partial_empty_and_missing_pattern(tmp_path: Path):
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x111, pid=111)

    # 1. Full non-empty selection -> PASS
    be_full = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x111, fg_hwnd=0x111)
    be_full.values[1] = "hello world"
    ex_full = _make_exec(tmp_path / "f", be_full)
    r_full = ex_full.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_full.ok is True and r_full.verified == "verified" and "sel_len=11" in r_full.message

    # 2. Partial selection -> FAIL
    be_part = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x111, fg_hwnd=0x111, select_on_ctrl_a=False)
    be_part.values[1] = "hello world"
    be_part._selected_text[1] = "hello"
    ex_part = _make_exec(tmp_path / "p", be_part)
    r_part = ex_part.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_part.ok is False and r_part.verified == "failed"

    # 3. Empty document -> UNVERIFIED (never vacuous PASS)
    be_empty = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x111, fg_hwnd=0x111)
    be_empty.values[1] = ""
    ex_empty = _make_exec(tmp_path / "e", be_empty)
    r_empty = ex_empty.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_empty.verified == "unverified"

    # 4. Missing TextPattern -> UNVERIFIED
    be_notp = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x111, fg_hwnd=0x111, has_text_pattern=False)
    be_notp.values[1] = "hello"
    ex_notp = _make_exec(tmp_path / "n", be_notp)
    r_notp = ex_notp.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_notp.verified == "unverified"


def test_keys_path_focus_check_read_sequence_and_keys_only_flag(tmp_path: Path):
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x222, pid=222)

    # 1. No focus -> FAIL with zero key events
    be_nf = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=win,
        target_hwnd=0x222,
        fg_hwnd=0x222,
        has_keyboard_focus=False,
        value_set_is_noop=True,
    )
    ok_nf, _r, msg_nf = be_nf.type_text_control(1, "abc", keys_only=True)
    assert ok_nf is False and "did not take focus" in msg_nf and be_nf.real_inputs_sent == []

    # 2. Late read-back (3rd read matches) -> PASS and reports reads list
    be_late = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=win,
        target_hwnd=0x222,
        fg_hwnd=0x222,
    )
    be_late.read_back_seq = ["", "a", "abc"]
    ok_l, _rl, msg_l = be_late.type_text_control(1, "abc", keys_only=True)
    assert ok_l is True and "reads: 0,1,3" in msg_l and be_late.set_value_calls == 0

    # 3. Never-changing reads -> FAIL and reports all 5 lengths
    be_bad = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=win,
        target_hwnd=0x222,
        fg_hwnd=0x222,
    )
    be_bad.values[1] = "1234567890123"
    be_bad.read_back_seq = ["1234567890123"] * 5
    ok_b, _rb, msg_b = be_bad.type_text_control(1, " 123", keys_only=True)
    assert ok_b is False and "reads: 13,13,13,13,13" in msg_b

    # 4. --keys-only in run_gui_demo skips SetValue entirely (0 calls)
    be_ko = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1, class_name="RichEditD2DPT")],
        active_window=win,
        target_hwnd=0x222,
        fg_hwnd=0x222,
    )
    be_ko.allow_existing_notepad_for_test = True
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]
    rc = main_mod.run_gui_demo(
        cfg,
        app_agent=_make_app_agent(cfg),
        backend=be_ko,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "ko.jsonl",
        keys_only=True,
    )
    assert rc == 0 and be_ko.set_value_calls == 0
