"""Prompt 17A tests: single control enumerator, toggle by pattern, value-append, vk/unicode, visual confirm."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import uiautomation as auto

import loca.__main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    GuiBackendError,
    MAX_VALUE_APPEND_CHARS,
    WindowInfo,
    build_vk_char_events,
    enumerate_controls,
)
from loca.core.models import Level, Result, ToolSpec
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


def _make_settings(*, text_method: str = "auto") -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(
            enabled=True,
            screen_control_enabled=True,
            gui_actions_enabled=True,
            gui_input_mode="auto",
            gui_text_input_method=text_method,
        ),
        network=NetworkConfig(offline_ok=True),
    )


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


def _build_deep_display_tree():
    """Builds the real Display-page hierarchy with ToggleSwitch 6 levels deep under Group."""
    def _mk(ctype, name, *, aid="", cls="", rect=(10, 10, 100, 40), pats=None, children=()):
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
            NativeWindowHandle=0,
            ProcessId=555,
            GetPattern=lambda pid: pmap.get(pid),
            GetChildren=lambda: list(children),
        )

    card_text = _mk("TextControl", "Night light", cls="TextBlock")
    card_btn = _mk("ButtonControl", "Night light", aid="EntityItemButton", cls="Button", pats={auto.PatternId.InvokePattern: SimpleNamespace()}, children=[card_text])
    chevron_btn = _mk("ButtonControl", "Night light", aid="EntityItemButton", cls="Button", pats={auto.PatternId.InvokePattern: SimpleNamespace()})
    toggle_switch = _mk(
        "ButtonControl",
        "Night light",
        aid="SystemSettings_Display_BlueLig",
        cls="ToggleSwitch",
        pats={
            auto.PatternId.LegacyIAccessiblePattern: SimpleNamespace(),
            auto.PatternId.ScrollItemPattern: SimpleNamespace(),
            auto.PatternId.TogglePattern: SimpleNamespace(ToggleState=0),
        },
    )
    # Wrap ToggleSwitch 6 levels deep inside Group
    inner = toggle_switch
    for lvl in range(5):
        inner = _mk("PaneControl", f"Layer{lvl}", children=[inner])
    group = _mk("GroupControl", "Night light", aid="SystemSettings_Display_BlueLig", cls="NamedContainerAutomationPeer", children=[card_btn, inner, chevron_btn])
    win_node = _mk("WindowControl", "Settings", cls="ApplicationFrameWindow", children=[group])
    win_node.NativeWindowHandle = 0x777
    return win_node, toggle_switch


def test_single_enumerator_reaches_deep_toggleswitch_across_read_and_dump():
    win_node, toggle_switch = _build_deep_display_tree()
    items = enumerate_controls(win_node, max_depth=14, max_nodes=800, uia_mod=auto)
    assert any(it["node"] is toggle_switch for it in items)
    # Shallow walker (depth=3) would miss ToggleSwitch
    shallow = enumerate_controls(win_node, max_depth=3, max_nodes=800, uia_mod=auto)
    assert not any(it["node"] is toggle_switch for it in shallow)

    # read_window and dump_app_controls both see the exact same ToggleSwitch
    be = GuiBackend()
    be._uia = SimpleNamespace(PatternId=auto.PatternId, GetRootControl=lambda: SimpleNamespace(GetChildren=lambda: [win_node]), ControlFromHandle=lambda h: win_node if h == 0x777 else None)
    be.list_windows = lambda: [WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)]  # type: ignore[method-assign]
    be._get_top_level_candidates = lambda: [(win_node, "Settings", "SystemSettings.exe", "ApplicationFrameWindow", 555)]  # type: ignore[method-assign]

    rw = be.read_window("Settings", goal="Night light")
    assert rw.ok is True
    assert any(c.class_name == "ToggleSwitch" and c.toggle_state == "OFF" for c in (rw.all_controls or rw.controls))

    ok_d, lines_d = be.dump_app_controls("settings", match="Night light", limit=60)
    assert ok_d is True
    assert any("ToggleSwitch" in ln and "toggle=OFF" in ln for ln in lines_d)


def test_toggle_demo_picks_toggleswitch_never_clicks_entity_item_button(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    ctrls = [
        ControlInfo("Group", "Night light", True, ctrl_id=1, automation_id="SystemSettings_Display_BlueLig", class_name="NamedContainerAutomationPeer", patterns=("LegacyIAccessiblePattern", "ScrollItemPattern")),
        ControlInfo("Button", "Night light", True, ctrl_id=2, automation_id="EntityItemButton", class_name="Button", patterns=("InvokePattern",)),
        ControlInfo("Button", "Night light", True, ctrl_id=3, automation_id="SystemSettings_Display_BlueLig", class_name="ToggleSwitch", patterns=("LegacyIAccessiblePattern", "ScrollItemPattern", "TogglePattern"), toggle_state="OFF"),
        ControlInfo("Button", "Night light", True, ctrl_id=4, automation_id="EntityItemButton", class_name="Button", patterns=("InvokePattern",)),
    ]
    be = FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=0x777, fg_hwnd=0x777)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "tg.jsonl",
    )
    assert rc == 0
    assert all(entry.get("id") == 3 for entry in be.actions_log)
    assert be.controls[3].toggle_state == "OFF"


def test_value_append_preserves_existing_refuses_mismatch_too_long_readonly_and_noop():
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x333, pid=333)

    # 1. Empty -> "XYZ"
    be_empty = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333)
    ok_e, real_e, msg_e = be_empty.type_text_control(1, "XYZ")
    assert ok_e is True and real_e is False and be_empty.values[1] == "XYZ" and "path='value'" in msg_e

    # 2. Existing "abc" + "XYZ" -> "abcXYZ" (existing preserved)
    be_app = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333)
    be_app.values[1] = "abc"
    ok_a, real_a, msg_a = be_app.type_text_control(1, "XYZ")
    assert ok_a is True and real_a is False and be_app.values[1] == "abcXYZ" and "before_len=3" in msg_a

    # 3. Dual-read length mismatch -> value-append skipped (0 SetValue calls)
    be_mm = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333)
    be_mm.values[1] = "abc"
    be_mm.value_text_mismatch = True
    ok_m, real_m, _msg_m = be_mm.type_text_control(1, "XYZ")
    assert be_mm.set_value_calls == 0 and real_m is True and ok_m is True

    # 4. Existing > 20000 chars -> value-append skipped (0 SetValue calls)
    be_long = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333)
    be_long.values[1] = "a" * (MAX_VALUE_APPEND_CHARS + 1)
    be_long.type_text_control(1, "XYZ")
    assert be_long.set_value_calls == 0

    # 5. Read-only -> value-append skipped (0 SetValue calls)
    be_ro = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333, is_read_only=True)
    be_ro.type_text_control(1, "XYZ")
    assert be_ro.set_value_calls == 0

    # 6. SetValue silently does nothing + keys also fail -> FAIL, never PASS
    be_noop = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x333, fg_hwnd=0x333, value_set_is_noop=True, type_text_updates_value=False)
    ok_n, _rn, msg_n = be_noop.type_text_control(1, "XYZ")
    assert ok_n is False and "both value and keys" in msg_n.lower()


def test_keys_methods_unicode_vk_shift_unmappable_and_auto_fallback():
    # vk shift mapping for capital 'A' and unmappable char refusal
    def _fake_scan(code: int) -> int:
        if code == ord("A"):
            return (1 << 8) | 0x41  # Shift + VK_A
        if code == ord("a"):
            return 0x41
        return -1

    evs = build_vk_char_events("Aa", vk_scan_fn=_fake_scan)
    assert ("down", 0x10) in evs and ("up", 0x10) in evs and ("down", 0x41) in evs
    try:
        build_vk_char_events("€", vk_scan_fn=_fake_scan)
        raise AssertionError("Expected GuiBackendError for unmappable char")
    except GuiBackendError:
        pass

    # auto tries unicode first, then vk ONCE when unicode read-back does not change
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x444, pid=444)
    be = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x444, fg_hwnd=0x444)
    be.vk_scan_fn = _fake_scan
    be.keys_method_that_works = "vk"
    ok, _real, msg = be.type_text_control(1, "Aa", keys_only=True, text_input_method="auto")
    assert ok is True and "method=vk" in msg
    kinds = [x["kind"] for x in be.real_inputs_sent]
    assert kinds == ["unicode_text", "vk_text"]


def test_visual_confirmation_yes_no_timeout_eof_and_disagreement():
    outs: list[str] = []
    v, rc = main_mod._prompt_visual_confirmation("'LOCA gui demo 123'", demo_passed=True, input_fn=lambda _p: "yes", output_fn=outs.append)
    assert v == "yes" and rc == 0 and "USER CONFIRMED: yes" in outs

    # Disagreement: demo PASS but user says "no" -> non-zero exit
    outs2: list[str] = []
    v2, rc2 = main_mod._prompt_visual_confirmation("'LOCA gui demo 123'", demo_passed=True, input_fn=lambda _p: "no", output_fn=outs2.append)
    assert v2 == "no" and rc2 == 1 and "USER CONFIRMED: no" in outs2

    # Disagreement: demo FAIL but user says "yes" -> non-zero exit
    v3, rc3 = main_mod._prompt_visual_confirmation("'LOCA gui demo 123'", demo_passed=False, input_fn=lambda _p: "yes", output_fn=lambda _s: None)
    assert v3 == "yes" and rc3 == 1

    # Timeout -> "timeout"
    import time
    v4, rc4 = main_mod._prompt_visual_confirmation(
        "Night light switch is back in its original position",
        demo_passed=True,
        input_fn=lambda _p: (time.sleep(0.5), "yes")[1],
        output_fn=lambda _s: None,
        timeout_seconds=0.05,
    )
    assert v4 == "timeout" and rc4 == 1

    # EOF -> "no"
    def _eof(_p):
        raise EOFError()

    v5, rc5 = main_mod._prompt_visual_confirmation("'LOCA gui demo'", demo_passed=False, input_fn=_eof, output_fn=lambda _s: None)
    assert v5 == "no" and rc5 == 0
