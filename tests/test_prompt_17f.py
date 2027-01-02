"""Tests for Prompt 17F: Settings verification reads the page-title leaf with 2-poll confirmation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from loca.__main__ import run_settings_verify_demo
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo, extract_settings_title_band
from loca.agents.system_windows import SystemWindowsAgent, verify_settings_page_heading
from loca.core.settings_pages import accepted_leaf_names, load_catalog, resolve_settings_page
from loca.safety.stop import StopFlag
from loca.utils.config import BrainConfig, NetworkConfig, Settings

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


class _FakeConsent:
    def __init__(self, ok: bool = True) -> None:
        self._ok = ok

    def has_screen_consent(self) -> bool:
        return self._ok


class _FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.t = 0.0
        self.step = step
        self.sleeps: list[float] = []

    def mono(self) -> float:
        return self.t

    def sleep(self, secs: float) -> None:
        self.sleeps.append(float(secs))
        self.t += float(secs) + self.step


def _make_settings(*, screen_on: bool = True) -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(
            enabled=True,
            screen_control_enabled=screen_on,
            gui_actions_enabled=True,
            gui_input_mode="auto",
        ),
        network=NetworkConfig(offline_ok=True),
    )


def _load_fixture_ctrls(filename: str) -> tuple[list[ControlInfo], tuple[int, int, int, int]]:
    raw = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    win_rect = (0, 0, 1920, 1080)
    ctrls: list[ControlInfo] = []
    for idx, item in enumerate(raw):
        r = item.get("rect")
        rt = (int(r[0]), int(r[1]), int(r[2]), int(r[3])) if r else None
        if idx == 0 and str(item.get("type") or "").lower() == "window":
            if rt is not None:
                win_rect = rt
            continue
        ctrls.append(
            ControlInfo(
                control_type=str(item.get("type") or ""),
                name=str(item.get("name") or ""),
                enabled=bool(item.get("enabled", True)),
                ctrl_id=int(item.get("id", idx)),
                rect=rt,
                automation_id=str(item.get("aid") or ""),
                class_name=str(item.get("class") or ""),
            )
        )
    return ctrls, win_rect


def test_band_selection_on_real_fixtures() -> None:
    expected = [
        ("settings_title_dateandtime.json", ["Time & language", "Date & time"], "Date & time"),
        ("settings_title_accounts.json", ["Accounts", "Your info"], "Your info"),
        ("settings_title_nightlight.json", ["System", "Display", "Night light"], "Night light"),
        ("settings_title_personalization.json", ["Personalization"], "Personalization"),
    ]
    for fname, exp_bc, exp_leaf in expected:
        ctrls, wrect = _load_fixture_ctrls(fname)
        _band, bc, leaf = extract_settings_title_band(ctrls, window_rect=wrect)
        assert bc == exp_bc, f"{fname}: got {bc}"
        assert leaf == exp_leaf, f"{fname}: got {leaf}"
        for forbidden in ("ChevronTextBlock", "Find a setting", "Home", "Settings", "\ue721", "\ue76c", "\ue70e"):
            assert forbidden not in bc


def test_sequence_accounts_waits_for_two_confirming_polls() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_dateandtime.json",
        FIXTURES_DIR / "settings_title_accounts.json",
        FIXTURES_DIR / "settings_title_accounts.json",
    ])
    clk = _FakeClock()
    res_page = resolve_settings_page("accounts")
    accepted = accepted_leaf_names(res_page.title or "", res_page.synonyms, res_page.landing)
    polls: list[dict] = []
    status, seen = verify_settings_page_heading(
        res_page.title or "",
        accepted_leaves=accepted,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
        poll_callback=polls.append,
    )
    assert status == "verified"
    assert seen == "Your info"
    assert len(polls) == 3
    assert clk.sleeps[0] >= 0.3
    assert polls[0]["accepted"] is False
    assert polls[1]["accepted"] is True
    assert polls[2]["accepted"] is True


def test_ancestor_breadcrumb_never_verifies() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_nightlight.json",
    ])
    clk = _FakeClock(step=1.5)
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    osp = next(t for t in agent.tools() if t.name == "open_settings_page")
    res = osp.handler(page="display")
    assert res.ok is True
    assert res.verified is False
    assert "the window shows 'Night light' instead" in res.message


def test_bluetooth_showing_display_reports_mismatch() -> None:
    display_ctrls = [
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
        ControlInfo("Text", "System", True, ctrl_id=1, rect=(525, 68, 640, 115)),
        ControlInfo("Text", "ChevronTextBlock", True, ctrl_id=2, rect=(641, 79, 691, 104)),
        ControlInfo("Text", "Display", True, ctrl_id=3, rect=(692, 68, 808, 115)),
        ControlInfo("Text", "Bluetooth & devices", True, ctrl_id=4, rect=(75, 310, 240, 334)),
    ]
    be = FakeGuiBackend.from_fixture_sequence([display_ctrls])
    be._fixture_window_rect = (0, 0, 1920, 1080)
    clk = _FakeClock(step=1.5)
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    osp = next(t for t in agent.tools() if t.name == "open_settings_page")
    res = osp.handler(page="bluetooth")
    assert res.ok is True
    assert res.verified is False
    assert "shows 'Display' instead" in res.message


def test_unstable_leaf_flipping_between_polls() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_accounts.json",
        FIXTURES_DIR / "settings_title_dateandtime.json",
        FIXTURES_DIR / "settings_title_accounts.json",
        FIXTURES_DIR / "settings_title_dateandtime.json",
    ])
    clk = _FakeClock(step=1.5)
    status, seen = verify_settings_page_heading(
        "Accounts",
        accepted_leaves=accepted_leaf_names("Accounts", (), ("Your info",)),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert status == "unverified"
    assert seen == "unstable"


def test_empty_band_and_glyph_only_names_ignored() -> None:
    glyph_ctrls = [
        ControlInfo("Text", "\ue76c", True, ctrl_id=1, rect=(525, 68, 560, 115)),
        ControlInfo("Text", "\ue70e", True, ctrl_id=2, rect=(570, 68, 605, 115)),
        ControlInfo("Text", "ChevronTextBlock", True, ctrl_id=3, rect=(610, 68, 650, 115)),
    ]
    be = FakeGuiBackend.from_fixture_sequence([glyph_ctrls])
    be._fixture_window_rect = (0, 0, 1920, 1080)
    clk = _FakeClock(step=2.0)
    status, seen = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert status == "unverified"
    assert seen == "heading_not_found"


def test_stop_flag_ends_polling_immediately() -> None:
    sf = StopFlag()
    sf.set()
    be = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_dateandtime.json"])
    clk = _FakeClock()
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        stop_flag=sf,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    osp = next(t for t in agent.tools() if t.name == "open_settings_page")
    res = osp.handler(page="dateandtime")
    assert res.verified is False
    assert "stopped" in res.message.lower()
    assert res.data.get("reason") == "stopped"
    assert clk.sleeps == []


def test_contract_tool_path_and_demo_call_same_function() -> None:
    calls: list[tuple[str, bool, bool]] = []
    orig = verify_settings_page_heading

    def _spy(*args, **kwargs):
        title = kwargs.get("expected_title", args[0] if args else "")
        calls.append((title, kwargs.get("gui_backend") is not None, kwargs.get("poll_callback") is not None))
        return orig(*args, **kwargs)

    be = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_dateandtime.json"])
    clk = _FakeClock()
    with patch("loca.agents.system_windows.verify_settings_page_heading", side_effect=_spy):
        agent = SystemWindowsAgent(
            settings_uri_launcher_fn=lambda slug: None,
            screen_control_enabled=True,
            consent_store=_FakeConsent(True),
            gui_backend=be,
            sleep_fn=clk.sleep,
            mono_fn=clk.mono,
        )
        osp = next(t for t in agent.tools() if t.name == "open_settings_page")
        r_tool = osp.handler(page="dateandtime")
        assert r_tool.verified is True

        lines: list[str] = []
        win_agent = SystemWindowsAgent(
            settings_uri_launcher_fn=lambda slug: None,
            screen_control_enabled=True,
            consent_store=_FakeConsent(True),
            gui_backend=None,
        )
        rc = run_settings_verify_demo(
            "date and time",
            _make_settings(screen_on=True),
            sys_win_agent=win_agent,
            backend=be,
            consent_store=_FakeConsent(True),
            output_fn=lines.append,
            sleep_fn=clk.sleep,
            mono_fn=clk.mono,
        )
        assert rc == 0
    assert calls[0] == ("Date & time", True, False)
    assert any(c == ("Date & time", True, True) for c in calls[1:])


def test_catalog_landing_only_on_observed_pages() -> None:
    pages = load_catalog()
    with_landing = [p for p in pages if p.landing]
    assert [p.slug for p in with_landing] == ["bluetooth", "yourinfo"]
    for p in with_landing:
        assert all(isinstance(x, str) and x.strip() for x in p.landing)
    by_slug = {p.slug: p for p in with_landing}
    assert "Your info" in by_slug["yourinfo"].landing
    assert "Devices" in by_slug["bluetooth"].landing
