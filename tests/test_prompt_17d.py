"""Prompt 17D tests: real-dump fixtures, Settings catalog/resolver/verification, ai_usage, timing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import uiautomation as auto

import loca.__main__ as main_mod
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, WindowInfo
from loca.agents.gui_gate import ALLOW, ASK, LOG, REFUSE, classify
from loca.agents.gui_actions import GuiAction
from loca.agents.launcher import validate_settings_slug
from loca.agents.system_windows import SystemWindowsAgent
from loca.core.models import Level
from loca.core.quota import QuotaGuard
from loca.core.settings_pages import _norm, load_catalog, resolve_settings_page
from loca.core.shortlist import shortlist
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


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


def test_catalog_valid_unique_and_contains_required_pages():
    pages = load_catalog()
    assert len(pages) >= 40
    slugs = set()
    seen_keys: dict[str, str] = {}
    for p in pages:
        assert validate_settings_slug(p.slug) == p.slug
        assert p.slug not in slugs, f"Duplicate slug: {p.slug}"
        slugs.add(p.slug)
        assert p.title.strip()
        assert p.source in ("docs", "memory")
        for k in (p.title, *p.synonyms):
            nk = _norm(k)
            assert nk not in seen_keys or seen_keys[nk] == p.slug, f"Duplicate synonym/title {nk!r}: {seen_keys.get(nk)} vs {p.slug}"
            seen_keys[nk] = p.slug

    for req in (
        "display", "nightlight", "sound", "notifications", "powersleep", "storagesense",
        "multitasking", "about", "bluetooth", "network-wifi", "network-ethernet", "network-vpn",
        "network-airplanemode", "network-mobilehotspot", "network-proxy", "personalization",
        "personalization-background", "colors", "themes", "lockscreen", "taskbar",
        "personalization-start", "appsfeatures", "defaultapps", "startupapps", "yourinfo",
        "emailandaccounts", "signinoptions", "dateandtime", "regionlanguage", "keyboard",
        "mousetouchpad", "devices-touchpad", "privacy-location", "privacy-webcam",
        "privacy-microphone", "windowsupdate", "recovery", "activation",
    ):
        assert req in slugs, f"Missing required catalog slug: {req}"


def test_resolver_exact_synonyms_fuzzy_margin_ambiguous_and_malformed():
    assert resolve_settings_page("date and time").slug == "dateandtime"
    assert resolve_settings_page("accounts").slug == "yourinfo"
    assert resolve_settings_page("night light").slug == "nightlight"
    assert resolve_settings_page("bluetooth").slug == "bluetooth"
    assert resolve_settings_page("wifi").slug == "network-wifi"
    assert resolve_settings_page("display").slug == "display"

    # Nonsense returns top 3 closest and opens nothing
    bad = resolve_settings_page("xyzzyqqq nonexistentsetting")
    assert bad.ok is False and len(bad.closest) == 3 and "Closest:" in (bad.error or "")

    # Malformed slug refused
    mal = resolve_settings_page("ms-settings:display")
    assert mal.ok is False
    mal2 = resolve_settings_page("display/sub")
    assert mal2.ok is False

    # Fuzzy margin rule: two near-equal entries in a custom catalog -> ambiguous, never guesses
    from loca.core.settings_pages import SettingsPageEntry
    custom = [
        SettingsPageEntry("alpha", "Alpha settings", ("alpha page",), "memory"),
        SettingsPageEntry("alphb", "Alphb settings", ("alphb page",), "memory"),
    ]
    r_amb = resolve_settings_page("alphc settings", catalog=custom)
    assert r_amb.ok is False and len(r_amb.ambiguous) >= 2 and "Which" in (r_amb.error or "")


def test_open_settings_page_verification_matched_mismatch_and_no_consent(tmp_path: Path):
    launched: list[str] = []
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    store = ConsentStore(tmp_path / "consent.json")

    # 1. No consent -> "could not verify" (never claims verified)
    be_ok = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
            ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
            ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
            ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
            ControlInfo("Text", "Date & time", True, ctrl_id=1, rect=(524, 68, 724, 115)),
        ],
        active_window=win,
        target_hwnd=0x777,
        fg_hwnd=0x777,
    )
    ag_nc = SystemWindowsAgent(
        settings_uri_launcher_fn=launched.append,
        screen_control_enabled=True,
        consent_store=store,
        gui_backend=be_ok,
        sleep_fn=lambda _s: None,
    )
    osp_nc = next(t for t in ag_nc.tools() if t.name == "open_settings_page")
    r_nc = osp_nc.handler(page="date and time")
    assert r_nc.ok is True and "could not verify" in r_nc.message and r_nc.verified is False
    assert launched == ["dateandtime"]

    # 2. Screen reading disabled -> "could not verify"
    store.grant_screen_consent()
    ag_off = SystemWindowsAgent(
        settings_uri_launcher_fn=launched.append,
        screen_control_enabled=False,
        consent_store=store,
        gui_backend=be_ok,
        sleep_fn=lambda _s: None,
    )
    r_off = next(t for t in ag_off.tools() if t.name == "open_settings_page").handler(page="accounts")
    assert r_off.ok is True and "could not verify" in r_off.message and r_off.verified is False

    # 3. Heading matches -> "(verified)"
    ag_ok = SystemWindowsAgent(
        settings_uri_launcher_fn=launched.append,
        screen_control_enabled=True,
        consent_store=store,
        gui_backend=be_ok,
        sleep_fn=lambda _s: None,
    )
    r_ok = next(t for t in ag_ok.tools() if t.name == "open_settings_page").handler(page="date and time")
    assert r_ok.ok is True and "(verified)" in r_ok.message and r_ok.verified is True

    # 4. Heading differs -> "shows '<seen>' instead"
    be_mm = FakeGuiBackend(
        windows=[win],
        controls=[
            ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
            ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
            ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
            ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
            ControlInfo("Text", "Display", True, ctrl_id=1, rect=(524, 68, 640, 115)),
        ],
        active_window=win,
        target_hwnd=0x777,
        fg_hwnd=0x777,
    )
    now = [0.0]
    ag_mm = SystemWindowsAgent(
        settings_uri_launcher_fn=launched.append,
        screen_control_enabled=True,
        consent_store=store,
        gui_backend=be_mm,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
    )
    r_mm = next(t for t in ag_mm.tools() if t.name == "open_settings_page").handler(page="date and time")
    assert r_mm.ok is True and "shows 'Display' instead" in r_mm.message and r_mm.verified is False


def test_ai_usage_tool_read_only_counts_and_shortlist(tmp_path: Path):
    qg = QuotaGuard(
        max_calls_per_minute=8,
        max_calls_per_day=150,
        max_tokens_per_minute=7500,
        max_tokens_per_day=190000,
        usage_file=tmp_path / "usage.json",
    )
    ok, _ = qg.check_and_reserve(1200)
    assert ok is True
    before = qg.get_status()

    ag = SystemWindowsAgent(quota_guard=qg)
    tool = next(t for t in ag.tools() if t.name == "ai_usage")
    assert tool.level == Level.SAFE
    r = tool.handler()
    assert r.ok is True
    assert r.data["calls_minute"] == 1 and r.data["tokens_minute"] == 1200
    assert r.data["calls_today"] == 1 and r.data["tokens_today"] == 1200
    assert r.data["max_calls_day"] if "max_calls_day" in r.data else r.data["max_calls_today"] == 150
    # Did NOT reserve or consume quota
    assert qg.get_status() == before

    # Counts: 65 tools, 61 declared
    from loca.__main__ import create_default_registry
    from loca.core.brain import INTERNAL_ACTION_TOOLS, MODEL_EXCLUDED_TOOLS
    from loca.safety.stop import StopFlag
    cfg = _make_settings()
    reg, _core = create_default_registry(cfg, StopFlag())
    tools = list(reg._tools.values())
    decl = [t for t in tools if t.name not in MODEL_EXCLUDED_TOOLS and t.name not in INTERNAL_ACTION_TOOLS]
    assert len(tools) == 65
    # Shortlist contains ai_usage for quota/token queries
    for q in ("quota usage", "tokens used today", "how many AI calls left"):
        sl = [t.name for t in shortlist(q, decl, k=8)]
        assert "ai_usage" in sl, f"ai_usage missing from shortlist for {q!r}: {sl}"


def test_fixtures_display_toggle_notepad_and_gate_matrix(tmp_path: Path):
    # 1. display_night_light.json -> toggle demo picks ToggleSwitch, flips, reverts, never clicks EntityItemButton
    be_d = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    assert any(c.class_name == "ToggleSwitch" and c.toggle_state == "OFF" for c in be_d.controls.values())
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    now = [0.0]

    class _FakeSysWin:
        def tools(self):
            from loca.core.models import Result, ToolSpec
            return [ToolSpec(name="open_settings_page", description="open", params=(), level=Level.SAFE, handler=lambda page="display": Result(ok=True, message="ok"), agent="system_windows")]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_FakeSysWin(), backend=be_d, consent_store=store,
        output_fn=lambda _s: None, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "tg_fix.jsonl",
    )
    assert rc == 0
    ts_id = next(cid for cid, c in be_d.controls.items() if c.class_name == "ToggleSwitch")
    assert all(entry.get("id") == ts_id for entry in be_d.actions_log)
    assert be_d.controls[ts_id].toggle_state == "OFF"

    # 2. notepad_empty.json -> demo runs cleanly on Document 'Text editor' (RichEditD2DPT)
    np_win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x2222, pid=2222)
    be_np = FakeGuiBackend.from_fixture(FIXTURES_DIR / "notepad_empty.json", window=np_win, value_set_is_noop=False)
    be_np.allow_existing_notepad_for_test = True
    from loca.agents.app_agent import AppAgent
    fake_apps = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    app_ag = AppAgent(settings=cfg, list_apps_fn=lambda stop_flag=None: fake_apps, launcher_fn=lambda _id: None)
    outs_np: list[str] = []
    now2 = [0.0]
    rc_np = main_mod.run_gui_demo(
        cfg, app_agent=app_ag, backend=be_np, consent_store=store, output_fn=outs_np.append,
        sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s), mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "np_fix.jsonl",
    )
    assert rc_np == 0
    assert any("Step 3 (type_text): PASS" in ln for ln in outs_np)

    # 3. explorer_folder_context_menu.json -> exact gate matrix
    exp_win = WindowInfo("MyFolder", "explorer.exe", "CabinetWClass", True, hwnd=0x3333, pid=3333)
    be_m = FakeGuiBackend.from_fixture(FIXTURES_DIR / "explorer_folder_context_menu.json", window=exp_win)
    by_name = {c.name.lower(): c for c in be_m.controls.values()}
    expected_decisions = {
        "open": ALLOW,
        "open in new tab": ALLOW,
        "open in new window": ALLOW,
        "properties": ALLOW,
        "show more options": ALLOW,
        "copy": LOG,
        "copy as path": LOG,
        "pin to quick access": LOG,
        "cut": ASK,
        "rename": ASK,
        "delete": ASK,
        "compress to": ASK,
        "pin to start": ASK,
        "wiztree": ASK,
        "system": ASK,
        "open in terminal": REFUSE,
    }
    for m_name, want_dec in expected_decisions.items():
        ctrl = by_name[m_name]
        got = classify(GuiAction("click", snapshot_id=1, control_id=ctrl.ctrl_id), ctrl, exp_win)
        assert got.decision == want_dec, f"{m_name!r}: expected {want_dec}, got {got.decision}"


def test_dump_save_refuses_outside_fixtures_dir_and_saves_matched_only():
    def _mk(ctype, name, *, aid="", cls="", rect=(10, 10, 100, 40), pats=None, children=()):
        pmap = pats or {}
        br = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
        return SimpleNamespace(
            ControlTypeName=ctype, Name=name, AutomationId=aid, ClassName=cls, BoundingRectangle=br,
            IsOffscreen=False, IsEnabled=True, IsKeyboardFocusable=True, HasKeyboardFocus=False,
            NativeWindowHandle=0, ProcessId=555, GetPattern=lambda pid: pmap.get(pid),
            GetChildren=lambda: list(children),
        )

    child = _mk("TextControl", "Off")
    ts = _mk("ButtonControl", "Night light", cls="ToggleSwitch", pats={auto.PatternId.TogglePattern: SimpleNamespace(ToggleState=0)}, children=[child])
    parent = _mk("GroupControl", "Display group", children=[ts])
    other = _mk("TextControl", "Unrelated control")
    win = _mk("WindowControl", "Settings", cls="ApplicationFrameWindow", children=[parent, other])
    win.NativeWindowHandle = 0x777

    be = GuiBackend()
    be._uia = SimpleNamespace(PatternId=auto.PatternId, ControlFromHandle=lambda h: win if h == 0x777 else None)
    be._get_top_level_candidates = lambda: [(win, "Settings", "SystemSettings.exe", "ApplicationFrameWindow", 555)]  # type: ignore[method-assign]

    # Outside tests/fixtures/ui/ -> refused
    ok_bad, lines_bad = be.dump_app_controls("settings", match="Night light", save_path="C:/Temp/evil.json")
    assert ok_bad is False and any("Refused" in ln for ln in lines_bad)

    # Valid path inside tests/fixtures/ui/ -> saves ONLY matched + parent + direct children
    rel_out = Path("tests/fixtures/ui/_tmp_test_dump_17d.json")
    abs_out = Path(__file__).resolve().parent.parent / rel_out
    try:
        ok_s, lines_s = be.dump_app_controls("settings", match="Night light", save_path=str(rel_out))
        assert ok_s is True and abs_out.exists()
        assert any("Review the file before committing" in ln for ln in lines_s)
        saved = json.loads(abs_out.read_text(encoding="utf-8"))
        saved_names = {n["name"] for n in saved}
        assert "Night light" in saved_names and "Display group" in saved_names and "Off" in saved_names
        assert "Unrelated control" not in saved_names
        for node in saved:
            assert "value" not in node and "text" not in node
    finally:
        if abs_out.exists():
            abs_out.unlink()


def test_notepad_timing_line_omits_unmeasured_phases():
    line = main_mod._format_timing_line(
        enum_ms=0.0,
        nodes=0,
        probe_ms=0.0,
        probe_controls=22,
        probe_calls=704,
        omit_unmeasured=True,
    )
    assert "total=0ms" not in line
    assert "open_page=" not in line
    assert "toggle=" not in line
    assert "probe=0ms (controls=22, calls=704)" in line
