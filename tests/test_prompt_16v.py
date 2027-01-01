"""Tests for Prompt 16V: SetValue read-back fallback to keys, single supported_patterns(), selection check."""

import json
from pathlib import Path
from types import SimpleNamespace

from loca import __main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, WindowInfo, supported_patterns
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore

NOTEPAD_WIN = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True)


def _make_exec(tmp_path: Path, backend: FakeGuiBackend):
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    return GuiActionExecutor(
        backend,
        gui_actions_enabled=True,
        gui_input_mode="auto",
        consent_store=store,
        audit_log_path=tmp_path / "gui_log.jsonl",
        output_fn=lambda _s: None,
    )


def test_set_value_success_no_keys_and_noop_fallback_to_keys(tmp_path: Path):
    # 1. SetValue succeeds and read-back matches -> path='value', 1 SetValue, 0 key events
    be_ok = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=False,
    )
    ex_ok = _make_exec(tmp_path / "ok", be_ok)
    r_ok = ex_ok.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hello"))
    assert r_ok.ok is True and r_ok.verified == "verified"
    assert "path='value'" in r_ok.message
    assert be_ok.set_value_calls == 1
    assert be_ok.real_inputs_sent == []

    # 2. Fake RichEdit: SetValue returns ok without changing value -> fallback runs, path='keys'
    be_re = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
    )
    ex_re = _make_exec(tmp_path / "re", be_re)
    r_re = ex_re.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="LOCA gui demo"))
    assert r_re.ok is True and r_re.verified == "verified"
    assert "path='keys'" in r_re.message
    assert be_re.set_value_calls == 1
    assert len(be_re.real_inputs_sent) == 1
    assert be_re.real_inputs_sent[0]["kind"] == "unicode_text"
    assert be_re.values[1] == "LOCA gui demo"


def test_read_only_both_fail_and_fallback_requires_fg_and_focus(tmp_path: Path):
    # 3. Read-only control: SetValue never called, keys path used
    be_ro = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        is_read_only=True,
    )
    ex_ro = _make_exec(tmp_path / "ro", be_ro)
    r_ro = ex_ro.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert r_ro.ok is True and "path='keys'" in r_ro.message
    assert be_ro.set_value_calls == 0

    # 4. Both paths fail to change text -> FAIL describing both attempts
    be_both = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
        type_text_updates_value=False,
    )
    ex_both = _make_exec(tmp_path / "both", be_both)
    r_both = ex_both.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert r_both.ok is False and r_both.verified == "failed"
    assert "both value and keys" in r_both.message.lower()

    # 5. Fallback requires foreground guard and keyboard focus -> zero key events
    be_blk = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
        target_hwnd=100,
        fg_hwnd=200,
        fg_process="powershell.exe",
        can_activate=False,
    )
    ex_blk = _make_exec(tmp_path / "blk", be_blk)
    r_blk = ex_blk.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert r_blk.ok is False and be_blk.real_inputs_sent == []

    be_nofoc = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
        has_keyboard_focus=False,
    )
    ex_nofoc = _make_exec(tmp_path / "nf", be_nofoc)
    r_nofoc = ex_nofoc.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert r_nofoc.ok is False and "keyboard focus" in r_nofoc.message.lower()
    assert be_nofoc.real_inputs_sent == []


def test_supported_patterns_single_function_and_demo_step5_append(tmp_path: Path):
    # 7. Fake control exposing ONLY GetPattern returns exact set across dump & verification
    class _Node:
        def __init__(self):
            self.ControlTypeName = "DocumentControl"
            self.Name = "Text editor"
            self.AutomationId = "ed1"
            self.ClassName = "RichEditD2DPT"
            self.BoundingRectangle = SimpleNamespace(left=1, top=2, right=300, bottom=400)
            self.IsOffscreen = False
            self.IsEnabled = True
            self.IsKeyboardFocusable = True
            self.HasKeyboardFocus = True

        def GetChildren(self):
            return []

        def GetPattern(self, pid):
            if pid in (10014, 10002):
                return SimpleNamespace(Value="hi", DocumentRange=SimpleNamespace(GetText=lambda _n: "hi"), GetSelection=lambda: [SimpleNamespace(GetText=lambda _n: "hi")])
            return None

    fake_uia = SimpleNamespace(
        PatternId=SimpleNamespace(TextPattern=10014, ValuePattern=10002, InvokePattern=10000, TogglePattern=10015, ScrollPattern=10004)
    )
    node = _Node()
    assert supported_patterns(node, fake_uia) == {"TextPattern", "ValuePattern"}
    real_be = GuiBackend(uia_mod=fake_uia)
    real_be.current_snapshot_id = 1
    real_be._snapshots = {1: (NOTEPAD_WIN, {1: (ControlInfo("Document", "Text editor", True, ctrl_id=1), node)})}
    real_be._resolve_live_uia_node = lambda _t: node  # type: ignore[method-assign]
    v_stat, _v_msg = real_be.verify_ctrl_a_selected(1)
    assert v_stat == "verified"

    # Demo Step 3 + Step 4 (ctrl+a verified) + Step 5 (append ' 123' suffix verified)
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
        has_text_pattern=True,
        select_on_ctrl_a=True,
    )
    be.values[1] = "pre"  # Existing text -> warning + suffix append verification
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
        backend=be,
        consent_store=store,
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "gui_log.jsonl",
    )
    assert rc == 0
    assert any("already holds text" in ln for ln in outs)
    assert any("Step 3 (type_text): PASS" in ln for ln in outs)
    assert any("Step 4 (press_key ctrl+a): PASS" in ln for ln in outs)
    assert any("Step 5 (append ' 123'): PASS" in ln for ln in outs)
    assert be.values[1].endswith("LOCA gui demo 123")
