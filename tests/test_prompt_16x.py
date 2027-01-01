"""Prompt 16X tests: stable window identity, foreground acquisition, fail-fast demo, toggle demo."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import loca.__main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, ReadWindowResult, WindowInfo
from loca.agents.gui_gate import ALLOW
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.core.models import Level, Result, ToolSpec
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


def _make_fake_sys_win(ok: bool = True, msg: str = "Opened nightlight"):
    class _FakeSysWin:
        def tools(self):
            return [
                ToolSpec(
                    name="open_settings_page",
                    description="Open a Windows Settings page by slug.",
                    params=(),
                    level=Level.SAFE,
                    handler=lambda page="nightlight": Result(ok=ok, message=msg),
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


def test_window_identity_title_change_ok_closed_or_pid_mismatch_fails(tmp_path: Path):
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x1234, pid=4242)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1, class_name="RichEditD2DPT")],
        active_window=win,
        target_hwnd=0x1234,
        fg_hwnd=0x1234,
        value_set_is_noop=True,
    )
    ex = _make_exec(tmp_path, be)
    # 1. Title changes with unsaved '*' prefix -> identity still matches
    be.active_window = WindowInfo("*Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x1234, pid=4242)
    r_ok = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert r_ok.ok is True
    assert r_ok.target_hwnd == 0x1234
    assert r_ok.target_pid == 4242

    # 2. Closed window -> fails with exact reason
    be.window_alive = False
    r_dead = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r_dead.ok is False
    assert r_dead.reason == "window_changed"
    assert "target window is gone or changed" in r_dead.message

    # 3. Window alive but PID changed (recycled HWND) -> fails with exact reason
    be.window_alive = True
    be.current_hwnd_pid = 9999
    r_pid = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r_pid.ok is False
    assert r_pid.reason == "window_changed"
    assert "target window is gone or changed" in r_pid.message


def test_resolve_live_uia_node_uses_hwnd_and_sibling_index_not_title():
    node_a = SimpleNamespace(ControlTypeName="ButtonControl", Name="Night light", AutomationId="nl", ClassName="Toggle", GetChildren=lambda: [])
    node_b = SimpleNamespace(ControlTypeName="ButtonControl", Name="Night light", AutomationId="nl", ClassName="Toggle", GetChildren=lambda: [])
    root = SimpleNamespace(ControlTypeName="WindowControl", Name="*Completely Different Title*", AutomationId="", ClassName="App", GetChildren=lambda: [node_a, node_b])

    fake_uia = SimpleNamespace(ControlFromHandle=lambda hwnd: root if hwnd == 0x555 else None)
    be = GuiBackend()
    be._uia = fake_uia
    win = WindowInfo("Original Title", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x555, pid=111)
    be.current_snapshot_id = 7
    be.get_snapshot_window = lambda _sid: win  # type: ignore[method-assign]
    be.verify_window_identity = lambda _w: (True, "")  # type: ignore[method-assign]

    t0 = ControlInfo("Button", "Night light", True, ctrl_id=1, automation_id="nl", class_name="Toggle", sibling_index=0)
    t1 = ControlInfo("Button", "Night light", True, ctrl_id=2, automation_id="nl", class_name="Toggle", sibling_index=1)
    assert be._resolve_live_uia_node(t0) is node_a
    assert be._resolve_live_uia_node(t1) is node_b


def test_bring_to_foreground_attach_thread_fallback_and_both_fail():
    # FakeGuiBackend path: SetForegroundWindow fails -> AttachThreadInput succeeds
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x200, pid=222)
    be = FakeGuiBackend(windows=[win], active_window=win, target_hwnd=0x200, fg_hwnd=0x999, fg_process="Code.exe")
    be.set_fg_succeeds = False
    be.attach_thread_succeeds = True
    ok, method, reason = be.bring_to_foreground(0x200)
    assert ok is True and method == "AttachThreadInput" and reason == ""
    assert be.fg_hwnd == 0x200

    # Both fail -> False
    be.fg_hwnd = 0x999
    be.fg_process = "Code.exe"
    be.attach_thread_succeeds = False
    ok2, _m2, reason2 = be.bring_to_foreground(0x200)
    assert ok2 is False and "not in the foreground" in reason2


def test_bring_to_foreground_real_method_uses_attach_thread_input_on_failure():
    state = {"fg": 0x999, "attached": [], "set_calls": 0}

    class _FakeUser32:
        def IsIconic(self, _h):
            return False

        def ShowWindow(self, _h, _c):
            return True

        def SetForegroundWindow(self, h):
            state["set_calls"] += 1
            if state["attached"] and state["attached"][-1][2] is True:
                state["fg"] = h
            return True

        def GetWindowThreadProcessId(self, _h, _p):
            return 777

        def AttachThreadInput(self, cur_t, fg_t, flag):
            state["attached"].append((cur_t, fg_t, flag))
            return True

    class _FakeKernel32:
        def GetCurrentThreadId(self):
            return 555

    be = GuiBackend()
    be._uia = SimpleNamespace()
    be.get_foreground_info = lambda: (state["fg"], "Code.exe" if state["fg"] == 0x999 else "notepad.exe", "", state["fg"] == 0x999)  # type: ignore[method-assign]
    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=_FakeUser32(), kernel32=_FakeKernel32()))
    with patch("loca.agents.gui_backend.ctypes", fake_ctypes):
        ok, method, _reason = be.bring_to_foreground(0x300, timeout_seconds=0.0)
    assert ok is True
    assert method == "AttachThreadInput"
    assert (555, 777, True) in state["attached"]
    assert (555, 777, False) in state["attached"]


def test_gui_demo_fail_fast_skips_remaining_steps_and_logs_ids(tmp_path: Path):
    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0xAAA, pid=333)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1, class_name="RichEditD2DPT")],
        active_window=win,
        target_hwnd=0xAAA,
        fg_hwnd=0xAAA,
        value_set_is_noop=True,
        type_text_updates_value=False,
    )
    be.allow_existing_notepad_for_test = True
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    log_path = tmp_path / "gui_log.jsonl"
    now = [0.0]

    rc = main_mod.run_gui_demo(
        cfg,
        app_agent=_make_app_agent(cfg),
        backend=be,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=log_path,
    )
    assert rc == 1
    assert any("Step 3 (type_text): FAIL" in ln and "target_hwnd=0xaaa" in ln and "target_pid=333" in ln and "fg_hwnd=0xaaa" in ln for ln in outs)
    assert any("Step 4 (press_key ctrl+a): SKIPPED" in ln for ln in outs)
    assert any("Step 4b (press_key right): SKIPPED" in ln for ln in outs)
    assert any("Step 5 (append ' 123'): SKIPPED" in ln for ln in outs)
    assert len(be.actions_log) == 2  # set_value + single type_text step (Steps 4, 4b, 5 skipped)
    entries = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert entries
    assert entries[0]["target_hwnd"] == 0xAAA
    assert entries[0]["target_pid"] == 333
    assert entries[0]["foreground_hwnd"] == 0xAAA
    assert entries[0]["foreground_process"] == "notepad.exe"


def test_gui_demo_refuses_existing_notepad_and_aborts_on_two_new_windows(tmp_path: Path):
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # 1. Existing Notepad before Step 1 -> refused
    w1 = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x111, pid=101)
    be_pre = FakeGuiBackend(windows=[w1], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=w1)
    outs_pre: list[str] = []
    rc_pre = main_mod.run_gui_demo(cfg, app_agent=_make_app_agent(cfg), backend=be_pre, consent_store=store, output_fn=outs_pre.append, audit_log_path=tmp_path / "pre.jsonl")
    assert rc_pre == 1
    assert any("already holds text" in ln for ln in outs_pre)

    # 2. Two Notepad windows after Step 1 -> SKIPPED abort
    w2 = WindowInfo("Other - Notepad", "notepad.exe", "Notepad", True, hwnd=0x222, pid=202)
    be_two = FakeGuiBackend(windows=[w1, w2], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=w1)
    list_calls = [0]

    def _list_windows():
        list_calls[0] += 1
        return [] if list_calls[0] == 1 else [w1, w2]

    be_two.list_windows = _list_windows  # type: ignore[method-assign]
    outs_two: list[str] = []
    rc_two = main_mod.run_gui_demo(cfg, app_agent=_make_app_agent(cfg), backend=be_two, consent_store=store, output_fn=outs_two.append, audit_log_path=tmp_path / "two.jsonl")
    assert rc_two == 1
    assert any("SKIPPED: more than one Notepad window" in ln for ln in outs_two)


def test_read_control_text_retries_two_fails_then_succeeds_and_all_fail():
    be = FakeGuiBackend(controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)])
    be.values[1] = "hello"
    be.read_back_fail_count = 2
    txt, _diag = be.read_control_text_with_diag(1, max_attempts=3, retry_delay=0.0)
    assert txt == "hello"

    be.read_back_fail_count = 5
    txt2, diag2 = be.read_control_text_with_diag(1, max_attempts=3, retry_delay=0.0)
    assert txt2 is None and "COMError" in diag2


def test_toggle_demo_selects_real_toggle_verifies_and_reverts(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    ctrls = [
        ControlInfo("Text", "Night light", True, ctrl_id=1, toggle_state=None),
        ControlInfo("Button", "Night light", True, ctrl_id=2, toggle_state="OFF"),
        ControlInfo("Group", "Night light", True, ctrl_id=3, toggle_state=None),
    ]
    be = FakeGuiBackend(windows=[win], controls=ctrls, active_window=win, target_hwnd=0x777, fg_hwnd=0x777)
    cfg = _make_settings(mode="auto")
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
    assert be.controls[2].toggle_state == "OFF"  # reverted back to initial OFF
    assert any("Step 4 (toggle 'Night light'): PASS" in ln and f"decision={ALLOW}" in ln and "path=pattern" in ln and "before=OFF after=ON" in ln for ln in outs)
    assert any("Step 5 (revert 'Night light'): PASS" in ln and "final=OFF" in ln for ln in outs)


def test_toggle_demo_unknown_state_refuses_no_flip_and_exception_revert(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x778, pid=556)
    cfg = _make_settings(mode="auto")
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()

    # 1. Unknown state -> refuse without toggling
    be_unk = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=2, toggle_state="UNKNOWN")],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    outs_unk: list[str] = []
    rc_unk = main_mod.run_gui_demo_toggle("Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_unk, consent_store=store, output_fn=outs_unk.append, audit_log_path=tmp_path / "unk.jsonl")
    assert rc_unk == 1
    assert any("FAIL: cannot read state" in ln for ln in outs_unk)
    assert be_unk.actions_log == []

    # 2. Exception during toggle -> FAIL and reverts in finally
    be_exc = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=2, toggle_state="OFF")],
        active_window=win,
        target_hwnd=0x778,
        fg_hwnd=0x778,
    )
    calls = [0]
    orig_toggle = be_exc.toggle_control

    def _boom_first(cid, force_mouse=False):
        calls[0] += 1
        if calls[0] == 1:
            be_exc.controls[cid] = ControlInfo("Button", "Night light", True, ctrl_id=cid, toggle_state="ON")
            raise RuntimeError("boom")
        return orig_toggle(cid, force_mouse=force_mouse)

    be_exc.toggle_control = _boom_first  # type: ignore[method-assign]
    outs_exc: list[str] = []
    now = [0.0]
    rc_exc = main_mod.run_gui_demo_toggle(
        "Night light",
        cfg,
        sys_win_agent=_make_fake_sys_win(),
        backend=be_exc,
        consent_store=store,
        output_fn=outs_exc.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "exc.jsonl",
    )
    assert rc_exc == 1
    assert any("Step 4 (toggle 'Night light'): FAIL" in ln for ln in outs_exc)
    assert any("Step 5 (revert 'Night light'): PASS" in ln and "final=OFF" in ln for ln in outs_exc)
    assert be_exc.controls[2].toggle_state == "OFF"


def test_toggle_demo_mouse_mode_uses_mouse_path_after_fg_guard(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x888, pid=666)
    be = FakeGuiBackend(
        windows=[win],
        controls=[ControlInfo("Button", "Night light", True, ctrl_id=2, toggle_state="OFF")],
        active_window=win,
        target_hwnd=0x888,
        fg_hwnd=0x888,
    )
    cfg = _make_settings(mode="mouse")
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
        audit_log_path=tmp_path / "mouse.jsonl",
    )
    assert rc == 0
    assert any("path=mouse" in ln for ln in outs)
    assert be.controls[2].toggle_state == "OFF"
