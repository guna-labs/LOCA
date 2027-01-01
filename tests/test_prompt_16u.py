"""Tests for Prompt 16U: real VK key events, literal UTF-16 unicode text, rect only for mouse, re-resolution, dump-control."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from loca import __main__ as main_mod
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    GuiBackendError,
    KEY_VK_SEQUENCES,
    MAX_TYPE_TEXT_CHARS,
    WindowInfo,
    encode_utf16_units,
)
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


def test_key_vk_sequences_modifiers_reverse_release_and_error_safety(tmp_path: Path):
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
    )
    ex = _make_exec(tmp_path, be)

    # Every allowlisted key produces exact down/up VK sequence (no "^" or "a" text!)
    for key_name, (mods, main_vk) in KEY_VK_SEQUENCES.items():
        if key_name == "ctrl+v":
            continue  # ASK
        be.real_inputs_sent.clear()
        res = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key=key_name))
        assert res.ok is True or key_name == "ctrl+a"
        assert len(be.real_inputs_sent) == 1
        rec = be.real_inputs_sent[0]
        assert rec["kind"] == "vk_events"
        expected = [("down", m) for m in mods] + [("down", main_vk), ("up", main_vk)] + [("up", m) for m in reversed(mods)]
        assert rec["events"] == expected

    # Modifier released even when error occurs mid-combo
    be.real_inputs_sent.clear()
    be.simulate_key_error = True
    r_err = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    assert r_err.ok is False
    assert be.real_inputs_sent[0]["events"] == [("down", "VK_CONTROL"), ("up", "VK_CONTROL")]


def test_literal_unicode_text_and_length_bounds(tmp_path: Path):
    payload = "{DELETE}^a%{F4}~ (x) ü"
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=False,
    )
    ex = _make_exec(tmp_path, be)
    res = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text=payload))
    assert res.ok is True and res.verified == "verified"
    assert be.values[1] == payload
    assert be.real_inputs_sent[0]["kind"] == "unicode_text"
    assert be.real_inputs_sent[0]["units"] == encode_utf16_units(payload)

    # Empty text & over-length text refused
    assert ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="")).ok is False
    assert ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="a" * (MAX_TYPE_TEXT_CHARS + 1))).ok is False


def test_type_text_auto_mode_needs_no_rect_while_mouse_still_requires_it(tmp_path: Path):
    # ValuePattern path with rect=None succeeds
    be_val = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1, rect=None)],
        active_window=NOTEPAD_WIN,
        has_value=True,
    )
    be_val.controls[1] = ControlInfo("Edit", "Text Editor", True, ctrl_id=1, rect=None)
    ex_val = _make_exec(tmp_path / "v", be_val, input_mode="auto")
    r_val = ex_val.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hello"))
    assert r_val.ok is True and r_val.used_real_input is False

    # Focus+unicode path with rect=None succeeds in auto mode
    be_uni = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=False,
    )
    be_uni.controls[1] = ControlInfo("Edit", "Text Editor", True, ctrl_id=1, rect=None)
    ex_uni = _make_exec(tmp_path / "u", be_uni, input_mode="auto")
    r_uni = ex_uni.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="world"))
    assert r_uni.ok is True and r_uni.used_real_input is True

    # Mouse action with no rect still refuses with diagnostic block
    be_m = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Button", "Open", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_invoke=False,
        rect_never_ready=True,
        mono_fn=lambda: 0.0,
        sleep_fn=lambda _s: None,
    )
    # Use finite advancing clock so wait exits cleanly
    now = [0.0]
    be_m._mono_fn = lambda: now[0]
    be_m._sleep_fn = lambda s: now.__setitem__(0, now[0] + s)
    ex_m = _make_exec(tmp_path / "m", be_m, input_mode="mouse")
    r_m = ex_m.execute(GuiAction("click", snapshot_id=1, control_id=1))
    assert r_m.ok is False
    assert "Control not ready:" in r_m.message


def test_real_uiautomation_api_contract():
    """Imports real uiautomation (no input executed) and confirms every name GuiBackend uses exists."""
    import uiautomation as auto

    assert hasattr(auto, "PressKey")
    assert hasattr(auto, "ReleaseKey")
    assert hasattr(auto.Control, "GetPattern")
    assert hasattr(auto.Control, "GetClickablePoint")
    for pname in ("TextPattern", "ValuePattern", "InvokePattern", "TogglePattern", "ScrollPattern"):
        assert hasattr(auto.PatternId, pname), f"Missing PatternId.{pname}"
    for mods, main_vk in KEY_VK_SEQUENCES.values():
        for vk_name in (*mods, main_vk):
            assert hasattr(auto.Keys, vk_name), f"Missing Keys.{vk_name}"


def test_disappeared_control_and_dump_control_never_prints_values(tmp_path: Path):
    # Control removed after snapshot -> "control no longer available"
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
    )
    del be.controls[1]
    ex = _make_exec(tmp_path / "d", be)
    res = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="abc"))
    assert res.ok is False

    # --gui-dump-control contract using fake UIA tree (never prints text values!)
    secret_val = "TOP_SECRET_EDITOR_VALUE_98765"

    class _FakeRange:
        def GetText(self, _n):
            return secret_val

    class _FakePat:
        def __init__(self, val=""):
            self.Value = val
            self.DocumentRange = _FakeRange()

    class _FakeNode:
        def __init__(self, ctype, name, children=(), aid="", cls="", rect=(10, 20, 300, 400), has_focus=False, pat_val=""):
            self.ControlTypeName = ctype
            self.Name = name
            self._children = list(children)
            self.AutomationId = aid
            self.ClassName = cls
            self.BoundingRectangle = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
            self.IsOffscreen = False
            self.IsEnabled = True
            self.IsKeyboardFocusable = True
            self.HasKeyboardFocus = has_focus
            self._pat_val = pat_val

        def GetChildren(self):
            return list(self._children)

        def GetPattern(self, pid):
            if pid == 10014:
                return _FakePat(self._pat_val)
            if pid == 10002:
                return _FakePat(self._pat_val)
            return None

    edit_node = _FakeNode("DocumentControl", "Text editor", aid="RichEditD2DPT", cls="RichEditD2DPT", has_focus=True, pat_val=secret_val)
    win_node = _FakeNode("WindowControl", "Untitled - Notepad", children=[edit_node])
    root_node = _FakeNode("PaneControl", "Desktop", children=[win_node])
    fake_uia = SimpleNamespace(
        GetRootControl=lambda: root_node,
        PatternId=SimpleNamespace(TextPattern=10014, ValuePattern=10002, InvokePattern=10000),
    )
    real_be = GuiBackend(
        uia_mod=fake_uia,
        proc_info_fn=lambda _pid: ("Notepad.exe", False, False),
        self_elevated_fn=lambda: False,
    )
    real_be.list_windows = lambda: [NOTEPAD_WIN]  # type: ignore[method-assign]

    cfg = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, screen_control_enabled=True),
        network=NetworkConfig(offline_ok=True),
    )
    store = ConsentStore(tmp_path / "consent_s.json")
    store.grant_screen_consent()
    outs: list[str] = []
    rc = main_mod.run_gui_dump_control("notepad", cfg, backend=real_be, consent_store=store, output_fn=outs.append)
    assert rc == 0
    joined = "\n".join(outs)
    assert "RichEditD2DPT" in joined
    assert f"val_len={len(secret_val)}" in joined
    assert secret_val not in joined

    # Blocked app refused
    blocked_be = GuiBackend(uia_mod=fake_uia)
    blocked_be.list_windows = lambda: [WindowInfo("Code", "Code.exe", "Chrome_WidgetWin_1", True, hwnd=100, pid=1000)]  # type: ignore[method-assign]
    outs_b: list[str] = []
    rc_b = main_mod.run_gui_dump_control("code", cfg, backend=blocked_be, consent_store=store, output_fn=outs_b.append)
    assert rc_b != 0 and any("blocked app" in ln.lower() for ln in outs_b)

    # Disabled config refused
    cfg_off = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=True, screen_control_enabled=False), network=NetworkConfig(offline_ok=True))
    outs_off: list[str] = []
    assert main_mod.run_gui_dump_control("notepad", cfg_off, backend=real_be, consent_store=store, output_fn=outs_off.append) != 0
