"""Tests for Prompt 16T: foreground guard, readiness, literal typing, and honest verification."""

import json
from pathlib import Path

from loca import __main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo, escape_sendkeys_literal
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore

NOTEPAD_WIN = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=100, pid=1000)


def _make_exec(tmp_path: Path, backend: FakeGuiBackend, *, input_mode: str = "auto"):
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    return GuiActionExecutor(
        backend,
        gui_actions_enabled=True,
        gui_input_mode=input_mode,
        consent_store=store,
        audit_log_path=tmp_path / "gui_log.jsonl",
        output_fn=lambda _s: None,
    )


def test_blocked_foreground_refuses_all_real_inputs_with_zero_sent(tmp_path: Path):
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[
            ControlInfo("Edit", "Text Editor", True, ctrl_id=1),
            ControlInfo("Button", "Open", True, ctrl_id=2),
        ],
        active_window=NOTEPAD_WIN,
        has_invoke=False,
        has_value=False,
        target_hwnd=100,
        fg_hwnd=200,
        fg_process="powershell.exe",
        fg_title="Windows PowerShell",
        can_activate=False,
    )
    ex = _make_exec(tmp_path, be, input_mode="mouse")

    r_key = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    r_txt = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hello"))
    r_clk = ex.execute(GuiAction("click", snapshot_id=1, control_id=2))

    assert r_key.ok is False and "blocked app" in r_key.message.lower()
    assert r_txt.ok is False and "blocked app" in r_txt.message.lower()
    assert r_clk.ok is False and "blocked app" in r_clk.message.lower()
    assert be.real_inputs_sent == []


def test_foreground_differs_activation_fail_and_success_within_2s(tmp_path: Path):
    # 1. Activation fails -> zero inputs sent
    now1 = [0.0]
    be_fail = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        target_hwnd=100,
        fg_hwnd=999,
        fg_process="other_app.exe",
        fg_title="Other",
        can_activate=False,
        mono_fn=lambda: now1[0],
        sleep_fn=lambda s: now1.__setitem__(0, now1[0] + s),
    )
    ex_fail = _make_exec(tmp_path / "f", be_fail)
    r_fail = ex_fail.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_fail.ok is False
    assert "not in the foreground" in r_fail.message.lower()
    assert be_fail.real_inputs_sent == []

    # 2. Activation succeeds within 2s -> input sent exactly once
    now2 = [0.0]
    be_ok = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        target_hwnd=100,
        fg_hwnd=999,
        fg_process="other_app.exe",
        fg_title="Other",
        can_activate=True,
        activate_after_seconds=0.8,
        mono_fn=lambda: now2[0],
        sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s),
    )
    ex_ok = _make_exec(tmp_path / "o", be_ok)
    r_ok = ex_ok.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_ok.ok is True
    assert len(be_ok.real_inputs_sent) == 1


def test_minimized_target_restored_and_wrong_point_owner_refused(tmp_path: Path):
    # Minimized target gets restored before real input
    be_min = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        minimized=True,
    )
    ex_min = _make_exec(tmp_path / "m", be_min)
    r_min = ex_min.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_min.ok is True
    assert be_min.minimized is False
    assert be_min.restored_count == 1

    # Mouse click where element at click point belongs to another window -> zero inputs
    be_pt = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Button", "Open", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_invoke=False,
        target_hwnd=100,
        fg_hwnd=100,
        point_owner_hwnd=777,
    )
    ex_pt = _make_exec(tmp_path / "p", be_pt, input_mode="mouse")
    r_pt = ex_pt.execute(GuiAction("click", snapshot_id=1, control_id=1))
    assert r_pt.ok is False
    assert "different window" in r_pt.message.lower()
    assert be_pt.real_inputs_sent == []


def test_literal_typing_escapes_special_sendkeys_characters(tmp_path: Path):
    payload = "{DELETE}^a%{F4}~ (test)"
    escaped = escape_sendkeys_literal(payload)
    assert escaped == "{{}DELETE{}}{^}a{%}{{}F4{}}{~} {(}test{)}"

    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=False,
    )
    ex = _make_exec(tmp_path, be, input_mode="mouse")
    res = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text=payload))
    assert res.ok is True and res.verified == "verified"
    assert be.values[1] == payload
    assert len(be.real_inputs_sent) == 1
    assert be.real_inputs_sent[0]["kind"] == "unicode_text"
    assert be.real_inputs_sent[0]["literal"] == payload


def test_readiness_wait_and_failure_diagnostics(tmp_path: Path):
    # Appears after 3s -> proceeds
    now1 = [0.0]
    be_ok = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Button", "Open", True, ctrl_id=1, rect=(10, 10, 100, 40))],
        active_window=NOTEPAD_WIN,
        has_invoke=False,
        rect_ready_after_seconds=3.0,
        mono_fn=lambda: now1[0],
        sleep_fn=lambda s: now1.__setitem__(0, now1[0] + s),
    )
    ex_ok = _make_exec(tmp_path / "r1", be_ok, input_mode="mouse")
    r_ok = ex_ok.execute(GuiAction("click", snapshot_id=1, control_id=1))
    assert r_ok.ok is True
    assert len(be_ok.real_inputs_sent) == 1

    # Never appears -> failure contains rect, IsOffscreen, minimized, foreground process name
    now2 = [0.0]
    be_bad = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Button", "Open", True, ctrl_id=1, rect=(0, 0, 0, 0))],
        active_window=NOTEPAD_WIN,
        has_invoke=False,
        rect_never_ready=True,
        mono_fn=lambda: now2[0],
        sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s),
    )
    ex_bad = _make_exec(tmp_path / "r2", be_bad, input_mode="mouse")
    r_bad = ex_bad.execute(GuiAction("click", snapshot_id=1, control_id=1))
    assert r_bad.ok is False
    assert "rect=" in r_bad.message
    assert "IsOffscreen=" in r_bad.message
    assert "minimized=" in r_bad.message
    assert "foreground=notepad.exe" in r_bad.message
    assert be_bad.real_inputs_sent == []


def test_honest_verification_for_ctrl_a_and_type_text_and_demo(tmp_path: Path):
    # 1. ctrl+a where selection does not match -> FAIL
    be_nosel = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        select_on_ctrl_a=False,
    )
    be_nosel.values[1] = "sample text"
    ex_nosel = _make_exec(tmp_path / "ns", be_nosel)
    r_nosel = ex_nosel.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_nosel.ok is False and r_nosel.verified == "failed"

    # 2. TextPattern unavailable -> UNVERIFIED (never PASS in demo)
    be_notp = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_text_pattern=False,
    )
    be_notp.allow_existing_notepad_for_test = True
    cfg = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, gui_actions_enabled=True, gui_input_mode="auto"),
        network=NetworkConfig(offline_ok=True),
    )
    fake_apps_json = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    agent = AppAgent(settings=cfg, list_apps_fn=lambda stop_flag=None: fake_apps_json, launcher_fn=lambda _id: None)
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]
    rc = main_mod.run_gui_demo(
        cfg,
        app_agent=agent,
        backend=be_notp,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "gui_log_demo.jsonl",
    )
    assert rc == 0
    step4 = next(ln for ln in outs if "Step 4 (press_key ctrl+a):" in ln)
    assert "UNVERIFIED" in step4 and "PASS" not in step4
    assert any("Foreground after demo:" in ln for ln in outs)

    # 3. type_text where value does not change -> FAIL
    be_noval = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        type_text_updates_value=False,
    )
    ex_noval = _make_exec(tmp_path / "nv", be_noval)
    r_noval = ex_noval.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="LOCA gui demo"))
    assert r_noval.ok is False and r_noval.verified == "failed"
