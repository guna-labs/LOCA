"""Prompt 16Y tests: real top-level window identity (fail closed), Display-page toggle demo, candidates."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import loca.__main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    WindowInfo,
    resolve_top_level_identity,
)
from loca.agents.gui_gate import REFUSE
from loca.core.models import Level, Result, ToolSpec
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


def _make_settings(*, mode: str = "auto") -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, gui_actions_enabled=True, gui_input_mode=mode),
        network=NetworkConfig(offline_ok=True),
    )


def _make_app_agent(cfg: Settings) -> AppAgent:
    fake_apps_json = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    return AppAgent(settings=cfg, list_apps_fn=lambda stop_flag=None: fake_apps_json, launcher_fn=lambda _id: None)


def _make_fake_sys_win(opened_pages: list[str] | None = None):
    class _FakeSysWin:
        def tools(self):
            def _open(page="display"):
                if opened_pages is not None:
                    opened_pages.append(page)
                return Result(ok=True, message=f"Opened {page}")

            return [
                ToolSpec(
                    name="open_settings_page",
                    description="Open a Windows Settings page by slug.",
                    params=(),
                    level=Level.SAFE,
                    handler=_open,
                    agent="system_windows",
                )
            ]

    return _FakeSysWin()


def _make_exec(tmp_path: Path, backend: FakeGuiBackend, *, mode: str = "auto") -> GuiActionExecutor:
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    return GuiActionExecutor(
        backend=backend,
        gui_actions_enabled=True,
        gui_input_mode=mode,
        consent_store=store,
        audit_log_path=tmp_path / "gui_log.jsonl",
        output_fn=lambda _s: None,
    )


def test_resolve_top_level_identity_walks_up_from_child_and_demo_shows_nonzero(tmp_path: Path):
    top = SimpleNamespace(NativeWindowHandle=0x223344, ProcessId=7788, GetParentControl=lambda: None)
    mid = SimpleNamespace(NativeWindowHandle=0, ProcessId=7788, GetParentControl=lambda: top)
    edit = SimpleNamespace(NativeWindowHandle=0, ProcessId=7788, GetParentControl=lambda: mid)

    hwnd, pid = resolve_top_level_identity(edit)
    assert hwnd == 0x223344
    assert pid == 7788

    # Demo prints non-zero target_hwnd and target_pid on every step
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=hwnd, pid=pid)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1, class_name="RichEditD2DPT")],
        active_window=win,
        target_hwnd=hwnd,
        fg_hwnd=hwnd,
        value_set_is_noop=True,
    )
    be.allow_existing_notepad_for_test = True
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]
    rc = main_mod.run_gui_demo(
        cfg,
        app_agent=_make_app_agent(cfg),
        backend=be,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "demo.jsonl",
    )
    assert rc == 0
    step_lines = [ln for ln in outs if ln.startswith("Step ") and "target_hwnd=" in ln]
    assert len(step_lines) >= 4
    for ln in step_lines:
        assert "target_hwnd=0x223344" in ln
        assert "target_pid=7788" in ln


def test_identity_unknown_fails_closed_for_all_real_input_actions(tmp_path: Path):
    # No ancestor with handle -> (0, 0)
    orphan = SimpleNamespace(NativeWindowHandle=0, ProcessId=0, GetParentControl=lambda: None)
    assert resolve_top_level_identity(orphan) == (0, 0)

    for bad_win in (
        WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0, pid=1234),
        WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x1234, pid=0),
        WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x1234, pid=1234, identity_unknown=True),
    ):
        be = FakeGuiBackend(
            windows=[bad_win],
            controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1, class_name="RichEditD2DPT")],
            active_window=bad_win,
            target_hwnd=bad_win.hwnd,
            fg_hwnd=bad_win.hwnd,
            value_set_is_noop=True,
        )
        ex = _make_exec(tmp_path, be)
        for act in (
            GuiAction("type_text", snapshot_id=1, control_id=1, text="x"),
            GuiAction("press_key", snapshot_id=1, control_id=1, key="right"),
            GuiAction("click", snapshot_id=1, control_id=1),
            GuiAction("right_click", snapshot_id=1, control_id=1),
            GuiAction("scroll", snapshot_id=1, control_id=1, scroll_amount=3),
        ):
            r = ex.execute(act)
            assert r.ok is False
            assert r.decision == REFUSE
            assert r.reason == "identity_unknown"
            assert r.message == "target identity unknown"
        assert be.real_inputs_sent == []
        # Pattern-only read is unaffected
        txt, _ = be.read_control_text_with_diag(1)
        assert txt == ""


def test_identity_gone_or_pid_changed_refused(tmp_path: Path):
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x5678, pid=4321)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=win,
        target_hwnd=0x5678,
        fg_hwnd=0x5678,
    )
    ex = _make_exec(tmp_path, be)

    be.window_alive = False
    r_dead = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r_dead.ok is False and r_dead.reason == "window_changed" and "target window is gone or changed" in r_dead.message

    be.window_alive = True
    be.current_hwnd_pid = 9999
    r_pid = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r_pid.ok is False and r_pid.reason == "window_changed" and "target window is gone or changed" in r_pid.message


def test_reresolution_after_title_change_and_exact_readback_pass():
    node_doc = SimpleNamespace(
        ControlTypeName="DocumentControl",
        Name="Text editor",
        AutomationId="ed",
        ClassName="RichEditD2DPT",
        GetChildren=lambda: [],
    )
    root = SimpleNamespace(
        ControlTypeName="WindowControl",
        Name="*Untitled - Notepad",
        AutomationId="",
        ClassName="Notepad",
        GetChildren=lambda: [node_doc],
    )
    be = GuiBackend()
    be._uia = SimpleNamespace(ControlFromHandle=lambda h: root if h == 0x999 else None)
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x999, pid=5555)
    be.current_snapshot_id = 1
    be.get_snapshot_window = lambda _sid: win  # type: ignore[method-assign]
    be.verify_window_identity = lambda _w: (True, "")  # type: ignore[method-assign]

    target = ControlInfo("Document", "Text editor", True, ctrl_id=1, automation_id="ed", class_name="RichEditD2DPT")
    assert be._resolve_live_uia_node(target) is node_doc


def test_toggle_demo_display_page_picks_toggle_not_nav_card_and_reverts(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    ctrls = [
        ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="NavigationCard", toggle_state=None, patterns=("InvokePattern",), rect=(10, 10, 200, 60)),
        ControlInfo("Button", "Night light", True, ctrl_id=2, class_name="ToggleSwitch", toggle_state="OFF", patterns=("TogglePattern",), rect=(220, 10, 300, 60)),
        ControlInfo("Text", "Night light", True, ctrl_id=3, class_name="TextBlock", toggle_state=None, patterns=(), rect=(10, 70, 150, 90)),
    ]
    be = FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=0x777, fg_hwnd=0x777)
    opened: list[str] = []
    outs: list[str] = []
    now = [0.0]
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    rc = main_mod.run_gui_demo_toggle(
        "Night light",
        cfg,
        sys_win_agent=_make_fake_sys_win(opened),
        backend=be,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "toggle.jsonl",
    )
    assert rc == 0
    assert opened == ["display"]
    assert be.controls[2].toggle_state == "OFF"
    # Navigation card (id=1) was never touched
    assert all(entry.get("id") == 2 for entry in be.actions_log)
    assert any("Step 4 (toggle 'Night light'): PASS" in ln and "before=OFF after=ON" in ln for ln in outs)
    assert any("Step 5 (revert 'Night light'): PASS" in ln and "final=OFF" in ln for ln in outs)


def test_toggle_demo_none_or_ambiguous_prints_candidates_no_action(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x778, pid=556)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # 1. No matching toggle
    be_none = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="NavCard", patterns=("InvokePattern",), toggle_state=None),
            ControlInfo("Text", "Night light settings", True, ctrl_id=2, class_name="TextBlock", patterns=(), toggle_state=None),
        ],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    outs_none: list[str] = []
    rc_none = main_mod.run_gui_demo_toggle("Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_none, consent_store=store, output_fn=outs_none.append, audit_log_path=tmp_path / "none.jsonl")
    assert rc_none == 1
    assert any("CANDIDATES:" in ln for ln in outs_none)
    assert any("patterns=[InvokePattern]" in ln and "state=none" in ln for ln in outs_none)
    assert be_none.actions_log == []

    # 2. Two matching toggles -> ambiguous, no action
    be_amb = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleA", patterns=("TogglePattern",), toggle_state="OFF"),
            ControlInfo("Button", "Night light", True, ctrl_id=2, class_name="ToggleB", patterns=("TogglePattern",), toggle_state="ON"),
        ],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    outs_amb: list[str] = []
    rc_amb = main_mod.run_gui_demo_toggle("Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_amb, consent_store=store, output_fn=outs_amb.append, audit_log_path=tmp_path / "amb.jsonl")
    assert rc_amb == 1
    assert any("ambiguous" in ln.lower() for ln in outs_amb)
    assert any("CANDIDATES:" in ln for ln in outs_amb)
    assert be_amb.actions_log == []

    # 3. Unknown state -> no action
    be_unk = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=1, patterns=("TogglePattern",), toggle_state="UNKNOWN")],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    outs_unk: list[str] = []
    rc_unk = main_mod.run_gui_demo_toggle("Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_unk, consent_store=store, output_fn=outs_unk.append, audit_log_path=tmp_path / "unk.jsonl")
    assert rc_unk == 1
    assert any("CANDIDATES:" in ln for ln in outs_unk)
    assert be_unk.actions_log == []


def test_toggle_demo_page_slug_validation(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x779, pid=557)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=1, patterns=("TogglePattern",), toggle_state="OFF")],
        active_window=win,
        target_hwnd=0x779,
        fg_hwnd=0x779,
    )
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # Valid slug accepted
    opened: list[str] = []
    now = [0.0]
    rc_ok = main_mod.run_gui_demo_toggle(
        "Night light", cfg, page="display-nightlight", sys_win_agent=_make_fake_sys_win(opened),
        backend=be, consent_store=store, output_fn=lambda _s: None,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0], audit_log_path=tmp_path / "ok.jsonl",
    )
    assert rc_ok == 0 and opened == ["display-nightlight"]

    # Invalid slugs refused
    for bad in ("Display", "night light", "display/sub", "ms-settings:display", "http://x", ""):
        outs: list[str] = []
        rc_bad = main_mod.run_gui_demo_toggle(
            "Night light", cfg, page=bad, sys_win_agent=_make_fake_sys_win(),
            backend=be, consent_store=store, output_fn=outs.append, audit_log_path=tmp_path / "bad.jsonl",
        )
        assert rc_bad == 1
        assert any("invalid --page slug" in ln for ln in outs)


def test_toggle_demo_nightlight_page_style_tree_refuses_with_candidates(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x780, pid=558)
    be = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Button", "Turn on now", True, ctrl_id=1, patterns=("InvokePattern",), toggle_state=None),
            ControlInfo("Text", "Night light schedule", True, ctrl_id=2, patterns=(), toggle_state=None),
        ],
        active_window=win,
        target_hwnd=0x780,
        fg_hwnd=0x780,
    )
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, page="nightlight", sys_win_agent=_make_fake_sys_win(),
        backend=be, consent_store=store, output_fn=outs.append, audit_log_path=tmp_path / "nl.jsonl",
    )
    assert rc == 1
    assert any("FAIL: cannot read state" in ln for ln in outs)
    assert any("CANDIDATES:" in ln for ln in outs)
    assert any("id=2" in ln for ln in outs)
    assert be.actions_log == []
