"""Unit tests for loca.agents.gui_backend and screen config settings (fakes only; zero real UIA/windows)."""

from dataclasses import dataclass
import logging
from pathlib import Path
import pytest

from loca.agents.gui_backend import (
    GuiBackend,
    HIDDEN_TITLE,
    MAX_CONTROLS,
    MAX_CONTROL_CHARS,
    MAX_CONTROL_NAME_CHARS,
    MAX_WINDOWS,
)
from loca.utils.config import (
    CORE_SCREEN_BLOCKED_APPS,
    ConfigError,
    DEFAULT_SCREEN_TITLE_APPS,
    load_config,
)


@dataclass
class _FakeRect:
    w: int = 800
    h: int = 600

    def width(self) -> int:
        return self.w

    def height(self) -> int:
        return self.h


class _FakeTogglePattern:
    def __init__(self, state: int):
        self.ToggleState = state


class _FakeSelectionPattern:
    def __init__(self, selected: bool):
        self.IsSelected = selected


class _FakeControl:
    def __init__(
        self,
        *,
        name: str = "",
        control_type: str = "TextControl",
        class_name: str = "",
        pid: int = 100,
        is_offscreen: bool = False,
        rect: _FakeRect | None = None,
        enabled: bool = True,
        is_password: bool = False,
        toggle_state_num: int | None = None,
        selected_val: bool | None = None,
        value_secret: str | None = None,
        children: list["_FakeControl"] | None = None,
        children_exc: Exception | None = None,
    ):
        self.Name = name
        self.ControlTypeName = control_type
        self.ClassName = class_name
        self.ProcessId = pid
        self.IsOffscreen = is_offscreen
        self.BoundingRectangle = rect or _FakeRect()
        self.IsEnabled = enabled
        self.IsPassword = is_password
        self._toggle_state_num = toggle_state_num
        self._selected_val = selected_val
        self.Value = value_secret
        self._children = list(children or [])
        self._children_exc = children_exc

    def GetChildren(self):
        if self._children_exc is not None:
            raise self._children_exc
        return list(self._children)

    def GetTogglePattern(self):
        if self._toggle_state_num is None:
            return None
        return _FakeTogglePattern(self._toggle_state_num)

    def GetSelectionItemPattern(self):
        if self._selected_val is None:
            return None
        return _FakeSelectionPattern(self._selected_val)

    def GetValuePattern(self):
        raise AssertionError("ValuePattern must never be read for edit or document controls!")

    def GetTextPattern(self):
        raise AssertionError("TextPattern must never be read for document controls!")


class _FakeUIA:
    def __init__(self, top_windows: list[_FakeControl]):
        self._root = _FakeControl(name="Desktop", control_type="PaneControl", children=top_windows)

    def GetRootControl(self):
        return self._root


def test_screen_config_defaults_forbidden_title_apps_and_blocked_shortening_warning(tmp_path: Path, caplog):
    # 1. Defaults OFF, default title apps, core blocked apps
    cfg_def = tmp_path / "def.toml"
    cfg_def.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nenabled = false\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    loaded = load_config(config_path=cfg_def)
    assert loaded.brain.screen_control_enabled is False
    assert loaded.brain.screen_title_apps == DEFAULT_SCREEN_TITLE_APPS
    assert loaded.brain.screen_blocked_apps == CORE_SCREEN_BLOCKED_APPS
    assert loaded.brain.screen_blocked_warning is None

    # 2. Bad type for screen_control_enabled fails closed
    bad_bool = tmp_path / "bad_bool.toml"
    bad_bool.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nscreen_control_enabled = "yes"\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="brain.screen_control_enabled"):
        load_config(config_path=bad_bool)

    # 3. Browser, mail, or chat app in screen_title_apps fails closed
    for forbidden in ("chrome", "msedge.exe", "Outlook", "WhatsApp", "Discord"):
        bad_title = tmp_path / f"bad_title_{forbidden}.toml"
        bad_title.write_text(
            f'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nscreen_title_apps = ["Settings", "{forbidden}"]\n[network]\noffline_ok = true\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="Forbidden browser/mail/chat app"):
            load_config(config_path=bad_title)

    # 4. Shortening screen_blocked_apps emits plain warning and retains core defaults
    short_blk = tmp_path / "short_blk.toml"
    short_blk.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nscreen_blocked_apps = ["MyCustomApp.exe"]\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="loca"):
        short_loaded = load_config(config_path=short_blk)
    assert short_loaded.brain.screen_blocked_warning is not None
    assert "core blocked defaults" in short_loaded.brain.screen_blocked_warning.lower()
    for core_item in CORE_SCREEN_BLOCKED_APPS:
        assert core_item in short_loaded.brain.screen_blocked_apps
    assert "MyCustomApp.exe" in short_loaded.brain.screen_blocked_apps
    assert any("core blocked defaults" in r.message.lower() for r in caplog.records)


def test_list_windows_title_privacy_blocked_apps_and_20_cap():
    proc_map = {
        1: ("ApplicationFrameHost.exe", False, False),
        2: ("explorer.exe", False, False),
        3: ("notepad.exe", False, False),
        4: ("CalculatorApp.exe", False, False),
        5: ("chrome.exe", False, False),
        6: ("olk.exe", False, False),
        7: ("WhatsApp.exe", False, False),
        8: ("Code.exe", False, False),
        9: ("cmd.exe", False, False),
        10: ("KeePassXC.exe", False, False),
        11: ("SecHealthUI.exe", False, False),
    }
    for pid in range(20, 50):
        proc_map[pid] = (f"app{pid}.exe", False, False)

    fake_windows = [
        _FakeControl(name="Settings", class_name="ApplicationFrameWindow", pid=1),
        _FakeControl(name="Downloads - File Explorer", class_name="CabinetWClass", pid=2),
        _FakeControl(name="notes.txt - Notepad", class_name="Notepad", pid=3),
        _FakeControl(name="Calculator", class_name="ApplicationFrameWindow", pid=4),
        _FakeControl(name="Bank Account - Google Chrome", class_name="Chrome_WidgetWin_1", pid=5),
        _FakeControl(name="Private Inbox - Outlook", class_name="rctrl_renwnd32", pid=6),
        _FakeControl(name="Family Chat - WhatsApp", class_name="WinUIDesktopWin32WindowClass", pid=7),
        _FakeControl(name="secret_repo - Visual Studio Code", class_name="Chrome_WidgetWin_1", pid=8),
        _FakeControl(name="Command Prompt", class_name="ConsoleWindowClass", pid=9),
        _FakeControl(name="Passwords.kdbx - KeePassXC", class_name="Qt6QWindowIcon", pid=10),
        _FakeControl(name="Windows Security", class_name="ApplicationFrameWindow", pid=11),
        _FakeControl(name="Hidden Offscreen", class_name="Pane", pid=20, is_offscreen=True),
    ] + [_FakeControl(name=f"Extra Window {pid}", class_name="CustomWin", pid=pid) for pid in range(21, 50)]

    backend = GuiBackend(
        uia_mod=_FakeUIA(fake_windows),
        proc_info_fn=lambda pid: proc_map.get(pid, ("unknown", False, False)),
        self_elevated_fn=lambda: False,
    )
    listed = backend.list_windows()

    assert len(listed) == MAX_WINDOWS == 20
    titles_by_proc = [(w.process_name, w.title, w.title_visible, w.window_class) for w in listed]

    # Allowed titles shown verbatim
    assert ("ApplicationFrameHost.exe", "Settings", True, "ApplicationFrameWindow") in titles_by_proc
    assert ("explorer.exe", "Downloads - File Explorer", True, "CabinetWClass") in titles_by_proc
    assert ("notepad.exe", "notes.txt - Notepad", True, "Notepad") in titles_by_proc
    assert ("CalculatorApp.exe", "Calculator", True, "ApplicationFrameWindow") in titles_by_proc

    # Browser / mail / chat titles NEVER shown; process & class still returned
    assert ("chrome.exe", HIDDEN_TITLE, False, "Chrome_WidgetWin_1") in titles_by_proc
    assert ("olk.exe", HIDDEN_TITLE, False, "rctrl_renwnd32") in titles_by_proc
    assert ("WhatsApp.exe", HIDDEN_TITLE, False, "WinUIDesktopWin32WindowClass") in titles_by_proc
    joined = " ".join(w.title for w in listed)
    assert "Bank Account" not in joined
    assert "Private Inbox" not in joined
    assert "Family Chat" not in joined

    # Blocked apps omitted completely from list_windows
    listed_procs = {w.process_name for w in listed}
    assert not ({"Code.exe", "cmd.exe", "KeePassXC.exe", "SecHealthUI.exe"} & listed_procs)

    # Hidden browser window cannot be probed by secret title via read_window
    probe_hidden = backend.read_window("Bank Account", goal="is bank open")
    assert probe_hidden.ok is False
    assert "Bank Account" not in (probe_hidden.formatted_text or "")

    # Explicitly asking to read a blocked app refuses plainly
    for blocked_q in ("Code.exe", "cmd.exe", "Antigravity.exe", "KeePassXC"):
        blk = backend.read_window(blocked_q, goal="read it")
        assert blk.ok is False
        assert "blocked" in (blk.error or "").lower()


def test_read_window_toggle_detection_redaction_elevation_and_relevance_partial_list():
    # Build simulated Display page with ~174 named controls (static texts, images, sliders, buttons)
    # with "Night light" as a ButtonControl supporting TogglePattern (ToggleState=0) near the end!
    controls: list[_FakeControl] = []
    for i in range(130):
        controls.append(_FakeControl(name=f"Display label info line {i}", control_type="TextControl"))
    for i in range(15):
        controls.append(_FakeControl(name=f"Banner icon {i}", control_type="ImageControl"))
    # Password field and edit box with sensitive values that must NEVER be read
    controls.append(_FakeControl(name="PIN code", control_type="EditControl", is_password=True, value_secret="9999"))
    controls.append(_FakeControl(name="Notes editor", control_type="EditControl", value_secret="SECRET_EDIT_CONTENT"))
    controls.append(_FakeControl(name="Secret Doc", control_type="DocumentControl", value_secret="SECRET_DOC_TEXT"))
    # Interactive controls including a long >60-char name
    controls.append(_FakeControl(name="X" * 85, control_type="ButtonControl", enabled=True))
    for i in range(24):
        controls.append(_FakeControl(name=f"Extra Setting Toggle {i}", control_type="ButtonControl", toggle_state_num=1))
    # Target Night light Button with Toggle capability (ToggleState=0 -> Off) at position 172 of 174
    controls.append(
        _FakeControl(
            name="Night light",
            control_type="ButtonControl",
            enabled=True,
            toggle_state_num=0,
        )
    )
    controls.append(_FakeControl(name="HDR", control_type="ButtonControl", enabled=True, toggle_state_num=1))

    settings_win = _FakeControl(name="Settings", class_name="ApplicationFrameWindow", pid=10, children=controls)
    elevated_notepad = _FakeControl(
        name="Admin - Notepad",
        class_name="Notepad",
        pid=11,
        children=[_FakeControl(name="Hidden", control_type="ButtonControl")],
    )

    proc_map = {
        10: ("SystemSettings.exe", False, False),
        11: ("notepad.exe", True, False),
    }

    backend = GuiBackend(
        uia_mod=_FakeUIA([settings_win, elevated_notepad]),
        proc_info_fn=lambda pid: proc_map[pid],
        self_elevated_fn=lambda: False,
    )

    # 1. Night light Button with TogglePattern is ranked at top, toggle=Off detected, static noise dropped,
    #    174 total named controls -> <=60 kept, <=2000 chars, marked partial with omitted count
    res = backend.read_window("Settings", goal="is night light on?")
    assert res.ok is True
    assert res.partial is True
    assert res.total_named_controls == 174  # 130+15+2 (edit/doc, excl 1 password)+1+24+1+1 = 174 named controls
    assert len(res.controls) <= MAX_CONTROLS
    assert len(res.formatted_text) <= MAX_CONTROL_CHARS
    assert res.omitted_count == res.total_named_controls - len(res.controls)
    assert f"[partial list: showing {len(res.controls)} of {res.total_named_controls} controls ({res.omitted_count} omitted)]" in res.formatted_text

    # First interactive control matches "Night light" with state=OFF regardless of ControlType="Button"
    assert res.controls[0].name == "Night light"
    assert res.controls[0].control_type == "Button"
    assert res.controls[0].toggle_state == "OFF"
    assert "id=1 [Button] Night light (state=OFF)" in res.formatted_text
    assert "enabled" not in res.formatted_text.lower()

    # Password field, edit value, and document text NEVER appear; long name truncated to 60 chars
    assert "PIN code" not in res.formatted_text
    assert "9999" not in res.formatted_text
    assert "SECRET_EDIT_CONTENT" not in res.formatted_text
    assert "SECRET_DOC_TEXT" not in res.formatted_text
    assert ("X" * (MAX_CONTROL_NAME_CHARS + 1)) not in res.formatted_text
    assert ("X" * MAX_CONTROL_NAME_CHARS) in res.formatted_text

    # Static text without goal word match was dropped
    assert "Display label info line" not in res.formatted_text
    assert "Banner icon" not in res.formatted_text

    # 2. Elevated window refuses plainly
    res_elev = backend.read_window("Notepad", goal="read notepad")
    assert res_elev.ok is False
    assert "cannot read this window" in (res_elev.error or "").lower()


def test_regression_night_light_at_150_normalization_disabled_and_10_goal_cap():
    # Regression shape: 174 controls where 149 interactive controls/toggles appear BEFORE
    # [Button] Night light (enabled=True, ToggleState=0 OFF) at position 150!
    controls: list[_FakeControl] = []
    for i in range(150):
        controls.append(
            _FakeControl(name=f"Other Option {i}", control_type="ButtonControl", enabled=True, toggle_state_num=1)
        )
    controls.append(
        _FakeControl(name="Night light", control_type="ButtonControl", enabled=True, toggle_state_num=0)
    )
    controls.append(
        _FakeControl(name="Disabled Unknown Toggle", control_type="ToggleSwitchControl", enabled=False, toggle_state_num=2)
    )
    for i in range(22):
        controls.append(_FakeControl(name=f"Tail Static {i}", control_type="TextControl"))

    win = _FakeControl(name="Settings", class_name="ApplicationFrameWindow", pid=10, children=controls)
    be = GuiBackend(
        uia_mod=_FakeUIA([win]),
        proc_info_fn=lambda pid: ("SystemSettings.exe", False, False),
        self_elevated_fn=lambda: False,
    )

    # Spacing/punctuation normalization: "nightlight", "night-light", "night light" all find "Night light" at pos 150
    for goal_q in ("nightlight", "night-light", "night light"):
        res = be.read_window("Settings", goal=goal_q)
        assert res.ok is True
        assert res.total_named_controls == 174
        assert res.partial is True
        assert res.omitted_count == 174 - len(res.controls)
        assert any(c.name == "Night light" and c.toggle_state == "OFF" for c in res.controls)
        assert "id=1 [Button] Night light (state=OFF)" in res.formatted_text
        assert "enabled" not in res.formatted_text.lower()

    # Clickability "(disabled)" appears ONLY when enabled=False; UNKNOWN state shown cleanly
    res_dis = be.read_window("Settings", goal="Disabled Unknown Toggle")
    assert "(state=UNKNOWN) (disabled)" in res_dis.formatted_text
    assert "enabled" not in res_dis.formatted_text.lower()

    # 10-control goal-match cap: 60 non-matching short items + 12 matching buttons
    # Guarantee top 10 goal matches stay included, while 11th/12th may be omitted when list reaches MAX_CONTROLS
    cap_controls: list[_FakeControl] = [
        _FakeControl(name=f"T{i}", control_type="ButtonControl", toggle_state_num=1) for i in range(60)
    ] + [
        _FakeControl(name=f"Night Match {i:02d}", control_type="ButtonControl", enabled=True) for i in range(12)
    ]
    win_cap = _FakeControl(name="Settings", class_name="ApplicationFrameWindow", pid=10, children=cap_controls)
    be_cap = GuiBackend(
        uia_mod=_FakeUIA([win_cap]),
        proc_info_fn=lambda pid: ("SystemSettings.exe", False, False),
        self_elevated_fn=lambda: False,
    )
    res_cap = be_cap.read_window("Settings", goal="night")
    assert res_cap.ok is True
    assert res_cap.partial is True
    matched_names = [c.name for c in res_cap.controls if "Night Match" in c.name]
    assert len(matched_names) == 10
    assert res_cap.omitted_count == 72 - len(res_cap.controls)

    # Toggles, switches, and checkboxes rank ahead of non-toggle buttons
    rank_controls = [
        _FakeControl(name="Plain Button One", control_type="ButtonControl", enabled=True),
        _FakeControl(name="Checkbox Switch Two", control_type="CheckBoxControl", enabled=True, toggle_state_num=0),
        _FakeControl(name="Main Toggle Switch", control_type="ToggleSwitchControl", enabled=True, toggle_state_num=1),
    ]
    win_rank = _FakeControl(name="Settings", class_name="ApplicationFrameWindow", pid=10, children=rank_controls)
    be_rank = GuiBackend(
        uia_mod=_FakeUIA([win_rank]),
        proc_info_fn=lambda pid: ("SystemSettings.exe", False, False),
        self_elevated_fn=lambda: False,
    )
    res_rank = be_rank.read_window("Settings", goal="overview")
    assert res_rank.controls[-1].name == "Plain Button One"
    assert res_rank.controls[0].control_type in ("CheckBox", "ToggleSwitch")
