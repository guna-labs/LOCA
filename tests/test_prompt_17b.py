"""Prompt 17B tests: shared window finder, readiness stability polling, diagnostics & WINDOW MISMATCH."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import uiautomation as auto

import loca.__main__ as main_mod
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, WindowInfo
from loca.core.models import Level, Result, ToolSpec
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


def _make_settings() -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, screen_control_enabled=True, gui_actions_enabled=True, gui_input_mode="auto"),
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


def test_demo_and_dump_use_same_window_finder_and_enumeration(tmp_path: Path):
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

    ts = _mk(
        "ButtonControl",
        "Night light",
        aid="SystemSettings_Display_BlueLig",
        cls="ToggleSwitch",
        pats={auto.PatternId.TogglePattern: SimpleNamespace(ToggleState=0)},
    )
    win_node = _mk("WindowControl", "Settings", cls="ApplicationFrameWindow", children=[ts])
    win_node.NativeWindowHandle = 0x777

    be = GuiBackend()
    be._uia = SimpleNamespace(PatternId=auto.PatternId, ControlFromHandle=lambda h: win_node if h == 0x777 else None)
    be._get_top_level_candidates = lambda: [(win_node, "Settings", "SystemSettings.exe", "ApplicationFrameWindow", 555)]  # type: ignore[method-assign]

    found = be.find_app_windows("settings", max_results=3)
    assert len(found) == 1 and found[0][0].hwnd == 0x777
    _sid, ctrls = be.snapshot_from_enumeration(found[0][0], found[0][1])
    assert any(c.class_name == "ToggleSwitch" and c.toggle_state == "OFF" for c in ctrls)

    ok_d, lines_d = be.dump_app_controls("settings", match="Night light", limit=20)
    assert ok_d is True and any("ToggleSwitch" in ln and "toggle=OFF" in ln for ln in lines_d)


def test_toggle_demo_picks_populated_window_among_two_settings_windows(tmp_path: Path):
    w_empty = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x101, pid=111)
    w_full = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x202, pid=222)
    toggle = ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF")
    be = FakeGuiBackend(windows=[w_empty, w_full], controls=[], active_window=w_empty, target_hwnd=0x202, fg_hwnd=0x202)
    be.window_controls_map = {0x101: [], 0x202: [toggle]}
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "two.jsonl",
    )
    assert rc == 0
    assert any("target_hwnd=0x202" in ln for ln in outs)
    assert be.controls[1].toggle_state == "OFF"


def test_toggle_demo_waits_for_four_empty_polls_and_two_stable_polls(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x303, pid=333)
    toggle = ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF")
    be = FakeGuiBackend(windows=[win], controls=[], active_window=win, target_hwnd=0x303, fg_hwnd=0x303)
    poll_n = [0]

    def _dynamic_enum(w_info, raw_node, max_depth=14, max_nodes=800):
        poll_n[0] += 1
        be.current_snapshot_id += 1
        if poll_n[0] <= 4:
            be.controls = {}
            return be.current_snapshot_id, []
        be.controls = {1: toggle}
        return be.current_snapshot_id, [toggle]

    be.snapshot_from_enumeration = _dynamic_enum  # type: ignore[method-assign]
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "stable.jsonl",
    )
    # 4 empty polls + poll 5 (first populated) + poll 6 (second consecutive identical count) = 6 polls
    assert rc == 0 and poll_n[0] == 6
    assert any("polls=6" in ln for ln in outs)


def test_toggle_demo_never_populated_15s_timeout_diagnostics_and_window_mismatch(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x404, pid=444)
    other = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x909, pid=999)
    be = FakeGuiBackend(windows=[win], controls=[], active_window=win, target_hwnd=0x404, fg_hwnd=0x404)
    be.dump_finder_override = lambda _q: [(other, other)]
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "timeout.jsonl",
    )
    assert rc == 1 and now[0] >= 15.0
    joined = "\n".join(outs)
    assert "DIAGNOSTICS:" in joined
    assert "dump-path check:" in joined
    assert "WINDOW MISMATCH" in joined
    assert be.actions_log == []


def test_toggle_demo_invoke_only_and_ambiguous_fail_with_diagnostics(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x505, pid=555)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # 1. Invoke-only card -> FAIL with diagnostics, no action
    be_inv = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=1, patterns=("InvokePattern",), toggle_state=None)],
        active_window=win,
        target_hwnd=0x505,
        fg_hwnd=0x505,
    )
    outs1: list[str] = []
    now1 = [0.0]
    rc1 = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_inv, consent_store=store,
        output_fn=outs1.append, sleep_fn=lambda s: now1.__setitem__(0, now1[0] + s), mono_fn=lambda: now1[0],
        audit_log_path=tmp_path / "inv.jsonl",
    )
    assert rc1 == 1 and any("DIAGNOSTICS:" in ln for ln in outs1) and be_inv.actions_log == []

    # 2. Ambiguous: two ToggleSwitch controls -> FAIL with diagnostics, no action
    be_amb = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF"),
            ControlInfo("Button", "Night light", True, ctrl_id=2, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="ON"),
        ],
        active_window=win,
        target_hwnd=0x505,
        fg_hwnd=0x505,
    )
    outs2: list[str] = []
    now2 = [0.0]
    rc2 = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_amb, consent_store=store,
        output_fn=outs2.append, sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s), mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "amb.jsonl",
    )
    assert rc2 == 1 and any("ambiguous" in ln.lower() for ln in outs2) and any("DIAGNOSTICS:" in ln for ln in outs2)
    assert be_amb.actions_log == []


def test_each_poll_reenumerates_when_tree_changes(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x606, pid=666)
    toggle = ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF")
    filler = ControlInfo("Text", "Other", True, ctrl_id=2)
    be = FakeGuiBackend(windows=[win], controls=[], active_window=win, target_hwnd=0x606, fg_hwnd=0x606)
    counts: list[int] = []

    def _changing_enum(w_info, raw_node, max_depth=14, max_nodes=800):
        be.current_snapshot_id += 1
        n = len(counts) + 1
        if n == 1:
            ctrls = []
        elif n == 2:
            ctrls = [filler]
        else:
            ctrls = [toggle, filler]
        counts.append(len(ctrls))
        be.controls = {c.ctrl_id: c for c in ctrls if c.ctrl_id is not None}
        return be.current_snapshot_id, ctrls

    be.snapshot_from_enumeration = _changing_enum  # type: ignore[method-assign]
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=lambda _s: None, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "chg.jsonl",
    )
    assert rc == 0 and counts == [0, 1, 2, 2]
