"""Tests for Prompt 17G: title-row rule, loading state, window cache, and honest timeout reasons."""

from __future__ import annotations

import json
from pathlib import Path

from loca.__main__ import run_settings_verify_demo
from loca.agents.gui_backend import (
    TITLE_ROW_HEIGHT_RATIO,
    ControlInfo,
    FakeGuiBackend,
    WindowInfo,
    extract_settings_title_row,
)
from loca.agents.system_windows import SystemWindowsAgent, verify_settings_page_heading
from loca.core.settings_pages import accepted_leaf_names, load_catalog, resolve_settings_page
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


def test_title_row_on_all_recorded_fixtures() -> None:
    cases = [
        ("settings_title_datetime.json", "ready", ["Time & language", "Date & time"], "Date & time"),
        ("settings_title_accounts.json", "ready", ["Accounts", "Your info"], "Your info"),
        ("settings_title_nightlight.json", "ready", ["System", "Display", "Night light"], "Night light"),
        ("settings_title_display.json", "ready", ["System", "Display"], "Display"),
        ("settings_title_bluetooth_landing.json", "ready", ["Bluetooth & devices", "Devices"], "Devices"),
        ("settings_title_loading.json", "loading", [], ""),
    ]
    for fname, exp_state, exp_bc, exp_leaf in cases:
        ctrls, wrect = _load_fixture_ctrls(fname)
        info = extract_settings_title_row(ctrls, window_rect=wrect)
        assert info["state"] == exp_state, f"{fname}: {info}"
        assert info["breadcrumb"] == exp_bc, f"{fname}: {info}"
        assert info["leaf"] == exp_leaf, f"{fname}: {info}"
        assert "CLOCK_TEXT" not in info["breadcrumb"]


def test_body_text_equal_to_leaf_never_verifies() -> None:
    be = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_display.json"])
    clk = _FakeClock(step=2.5)
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    osp = next(t for t in agent.tools() if t.name == "open_settings_page")
    res = osp.handler(page="nightlight")
    assert res.verified is False
    assert "shows 'Display' instead" in res.message


def test_sequences_loading_then_datetime_and_confirmation_extension() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_datetime.json",
        FIXTURES_DIR / "settings_title_datetime.json",
    ])
    clk = _FakeClock(step=0.0)
    polls: list[dict] = []
    status, seen = verify_settings_page_heading(
        "Date & time",
        accepted_leaves=accepted_leaf_names("Date & time", ("date and time",), ()),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
        poll_callback=polls.append,
    )
    assert status == "verified"
    assert seen == "Date & time"
    assert polls[0]["state"] == "loading"
    assert polls[0]["accepted"] is False

    # Slow 2s gap after loading -> still verifies accounts
    be2 = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_accounts.json",
        FIXTURES_DIR / "settings_title_accounts.json",
    ])
    clk2 = _FakeClock(step=2.0)
    s2, seen2 = verify_settings_page_heading(
        "Accounts",
        accepted_leaves=accepted_leaf_names("Accounts", (), ("Your info",)),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be2,
        sleep_fn=clk2.sleep,
        mono_fn=clk2.mono,
    )
    assert s2 == "verified"
    assert seen2 == "Your info"

    # Display appears right at the end of the 10s budget -> confirmation extended by up to 3s!
    be3 = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_display.json",
        FIXTURES_DIR / "settings_title_display.json",
    ])
    t_vals = [0.0, 0.3, 9.8, 10.3, 10.8]
    idx = {"i": 0}

    def _mono():
        return t_vals[min(idx["i"], len(t_vals) - 1)]

    def _sleep(sec):
        idx["i"] = min(idx["i"] + 1, len(t_vals) - 1)

    s3, seen3 = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be3,
        sleep_fn=_sleep,
        mono_fn=_mono,
    )
    assert s3 == "verified"
    assert seen3 == "Display"


def test_unconfirmed_timeout_vs_unstable_vs_heading_not_found() -> None:
    # Accepted once, then budget + 3s confirmation expires -> unconfirmed_timeout (NOT unstable)
    be_once = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_display.json",
    ])
    t_once = [0.0, 0.3, 9.5, 13.0]
    i1 = {"i": 0}
    s1, seen1 = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_once,
        sleep_fn=lambda _s: i1.__setitem__("i", min(i1["i"] + 1, len(t_once) - 1)),
        mono_fn=lambda: t_once[min(i1["i"], len(t_once) - 1)],
    )
    assert s1 == "unverified"
    assert seen1 == "unconfirmed_timeout"

    # Flips repeatedly (>= 2 leaf changes) -> unstable
    be_flip = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_display.json",
        FIXTURES_DIR / "settings_title_accounts.json",
        FIXTURES_DIR / "settings_title_display.json",
        FIXTURES_DIR / "settings_title_accounts.json",
    ])
    clk_flip = _FakeClock(step=3.0)
    s2, seen2 = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_flip,
        sleep_fn=clk_flip.sleep,
        mono_fn=clk_flip.mono,
    )
    assert s2 == "unverified"
    assert seen2 == "unstable"

    # Never leaves loading -> heading_not_found
    be_load = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_loading.json"])
    clk_load = _FakeClock(step=5.0)
    s3, seen3 = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_load,
        sleep_fn=clk_load.sleep,
        mono_fn=clk_load.mono,
    )
    assert s3 == "unverified"
    assert seen3 == "heading_not_found"


def test_bluetooth_landing_and_nightlight_mismatch() -> None:
    pages = load_catalog()
    bt = next(p for p in pages if p.slug == "bluetooth")
    assert "Devices" in bt.landing

    be_bt = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_bluetooth_landing.json"])
    clk = _FakeClock()
    agent_bt = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_bt,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    r_bt = next(t for t in agent_bt.tools() if t.name == "open_settings_page").handler(page="bluetooth")
    assert r_bt.verified is True

    be_nl = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_nightlight.json"])
    clk2 = _FakeClock(step=3.5)
    agent_nl = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_nl,
        sleep_fn=clk2.sleep,
        mono_fn=clk2.mono,
    )
    r_nl = next(t for t in agent_nl.tools() if t.name == "open_settings_page").handler(page="display")
    assert r_nl.verified is False
    assert "shows 'Night light' instead" in r_nl.message


def test_window_handle_cache_refinds_only_when_replaced() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_display.json",
        FIXTURES_DIR / "settings_title_display.json",
    ])
    clk = _FakeClock()
    status, _seen = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert status == "verified"
    assert be.find_window_calls == 1

    # Now simulate window replacement mid-poll
    be2 = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_loading.json",
        FIXTURES_DIR / "settings_title_display.json",
        FIXTURES_DIR / "settings_title_display.json",
    ])
    poll_n = {"n": 0}

    def _on_poll(_info):
        poll_n["n"] += 1
        if poll_n["n"] == 1:
            be2.windows = [
                WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0xBEEF, pid=7777)
            ]

    clk2 = _FakeClock()
    s2, _seen2 = verify_settings_page_heading(
        "Display",
        accepted_leaves={"display"},
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be2,
        sleep_fn=clk2.sleep,
        mono_fn=clk2.mono,
        poll_callback=_on_poll,
    )
    assert s2 == "verified"
    assert be2.find_window_calls == 2


def test_save_overwrite_protection_and_confinement(tmp_path: Path) -> None:
    cfg = _make_settings(screen_on=True)
    outside = tmp_path / "outside.json"
    lines_out: list[str] = []
    assert run_settings_verify_demo(
        "display",
        cfg,
        save_path=str(outside),
        consent_store=_FakeConsent(True),
        output_fn=lines_out.append,
    ) == 1
    assert any("Refused" in ln for ln in lines_out)

    target = FIXTURES_DIR / "_tmp_test_17g_save.json"
    target.write_text("[]\n", encoding="utf-8")
    try:
        # Refused without --overwrite
        lines_no: list[str] = []
        rc_no = run_settings_verify_demo(
            "display",
            cfg,
            save_path=str(target),
            overwrite=False,
            consent_store=_FakeConsent(True),
            output_fn=lines_no.append,
        )
        assert rc_no == 1
        assert any("use --overwrite" in ln for ln in lines_no)
        assert target.read_text(encoding="utf-8") == "[]\n"

        # Allowed with --overwrite
        be = FakeGuiBackend.from_fixture_sequence([FIXTURES_DIR / "settings_title_datetime.json"])
        win_agent = SystemWindowsAgent(
            settings_uri_launcher_fn=lambda slug: None,
            screen_control_enabled=True,
            consent_store=_FakeConsent(True),
            gui_backend=None,
        )
        clk = _FakeClock()
        lines_yes: list[str] = []
        rc_yes = run_settings_verify_demo(
            "date and time",
            cfg,
            save_path=str(target),
            overwrite=True,
            sys_win_agent=win_agent,
            backend=be,
            consent_store=_FakeConsent(True),
            output_fn=lines_yes.append,
            sleep_fn=clk.sleep,
            mono_fn=clk.mono,
        )
        assert rc_yes == 0
        saved = json.loads(target.read_text(encoding="utf-8"))
        names = {row["name"] for row in saved}
        assert "Date & time" in names
        assert "CLOCK_TEXT" in names
    finally:
        if target.exists():
            target.unlink()


def test_threshold_margins_on_recorded_rows() -> None:
    ctrls, wrect = _load_fixture_ctrls("settings_title_datetime.json")
    info = extract_settings_title_row(ctrls, window_rect=wrect)
    median_h = info["median_height"]
    threshold = info["threshold"]
    assert median_h == 24.0
    assert TITLE_ROW_HEIGHT_RATIO == 1.75
    assert threshold == 42.0
    smallest_large = 47.0
    largest_excluded = 37.0
    margin_above = (smallest_large - threshold) / threshold
    margin_below = (threshold - largest_excluded) / threshold
    assert margin_above >= 0.10
    assert margin_below >= 0.10
