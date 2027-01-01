"""Prompt 17C tests: light enumeration, lazy pattern probing, readiness, demo order, timing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import uiautomation as auto

import loca.__main__ as main_mod
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    WindowInfo,
    enumerate_controls,
)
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


def _build_800_node_tree(counter: dict[str, int]):
    """Builds a fake window tree with ~799 filler nodes + 1 Night light ToggleSwitch."""
    def _mk(ctype, name, *, aid="", cls="", rect=(10, 10, 100, 40), pats=None, children=()):
        pmap = pats or {}
        br = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])

        def _get_pat(pid):
            counter["calls"] += 1
            return pmap.get(pid)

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
            GetPattern=_get_pat,
            GetChildren=lambda: list(children),
        )

    fillers = [_mk("TextControl", f"Filler {i}") for i in range(790)]
    ts = _mk(
        "ButtonControl",
        "Night light",
        aid="SystemSettings_Display_BlueLig",
        cls="ToggleSwitch",
        pats={auto.PatternId.TogglePattern: SimpleNamespace(ToggleState=0)},
    )
    grp = _mk("GroupControl", "Display group", children=[ts, *fillers[:100]])
    win = _mk("WindowControl", "Settings", cls="ApplicationFrameWindow", children=[grp, *fillers[100:]])
    win.NativeWindowHandle = 0x777
    return win, ts


def test_call_counts_light_enum_zero_and_lazy_probe_only_matched():
    counter = {"calls": 0}
    win, _ts = _build_800_node_tree(counter)

    # 1. Light enumeration performs ZERO pattern probes
    items = enumerate_controls(win, max_depth=14, max_nodes=800, uia_mod=auto, light=True)
    assert len(items) >= 700
    assert counter["calls"] == 0

    be = GuiBackend()
    be._uia = SimpleNamespace(PatternId=auto.PatternId, ControlFromHandle=lambda h: win if h == 0x777 else None)
    be._get_top_level_candidates = lambda: [(win, "Settings", "SystemSettings.exe", "ApplicationFrameWindow", 555)]  # type: ignore[method-assign]

    # 2. Dump with --match probes ONLY matched controls (+ parent/children)
    counter["calls"] = 0
    ok_d, lines_d = be.dump_app_controls("settings", match="Night light", limit=60)
    assert ok_d is True and any("ToggleSwitch" in ln for ln in lines_d)
    assert be.last_probe_controls <= 5
    assert counter["calls"] > 0
    assert counter["calls"] <= be.last_probe_controls * 40  # bounded by probed controls * pattern count

    # 3. Toggle demo snapshot_from_enumeration(light=True, match_name='Night light') probes ONLY Night light controls
    counter["calls"] = 0
    win_info = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    _sid, ctrls = be.snapshot_from_enumeration(win_info, win, light=True, match_name="Night light")
    assert len(ctrls) >= 700
    assert be.last_probe_controls == 1
    assert any(c.class_name == "ToggleSwitch" and c.toggle_state == "OFF" for c in ctrls)
    assert counter["calls"] <= 40

    # 4. read_window probes ONLY its selected controls (max 60), never all 790
    counter["calls"] = 0
    rw = be.read_window("Settings", goal="Night light")
    assert rw.ok is True
    assert be.last_probe_controls <= 60
    assert counter["calls"] <= 60 * 40


def test_readiness_light_poll_two_reads_agree_and_15s_timeout(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x303, pid=333)
    toggle = ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF")
    be = FakeGuiBackend(windows=[win], controls=[toggle], active_window=win, target_hwnd=0x303, fg_hwnd=0x303)
    seen_light: list[bool] = []
    orig_enum = be.snapshot_from_enumeration

    def _rec_enum(w_info, raw_node, max_depth=14, max_nodes=800, light=True, match_name=""):
        seen_light.append(bool(light))
        return orig_enum(w_info, raw_node, max_depth=max_depth, max_nodes=max_nodes, light=light, match_name=match_name)

    be.snapshot_from_enumeration = _rec_enum  # type: ignore[method-assign]
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "r1.jsonl",
    )
    assert rc == 0 and seen_light and all(seen_light)

    # Never appears -> FAIL at 15s with DIAGNOSTICS
    be_empty = FakeGuiBackend(windows=[win], controls=[], active_window=win, target_hwnd=0x303, fg_hwnd=0x303)
    outs2: list[str] = []
    now2 = [0.0]
    rc2 = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be_empty, consent_store=store,
        output_fn=outs2.append, sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s), mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "r2.jsonl",
    )
    assert rc2 == 1 and now2[0] >= 15.0 and any("DIAGNOSTICS:" in ln for ln in outs2)


def test_toggle_demo_step_order_confirm_after_revert_and_timeout_preserves_exit(tmp_path: Path):
    win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x777, pid=555)
    toggle = ControlInfo("Button", "Night light", True, ctrl_id=1, class_name="ToggleSwitch", patterns=("TogglePattern",), toggle_state="OFF")
    be = FakeGuiBackend(windows=[win], controls=[toggle], active_window=win, target_hwnd=0x777, fg_hwnd=0x777)
    cfg = _make_settings()
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []
    prompts: list[str] = []
    now = [0.0]

    def _confirm_yes(prompt: str) -> str:
        prompts.append(prompt)
        # Visual confirmation MUST happen AFTER Step 5 (revert) has already been emitted
        assert any("Step 5 (revert" in ln for ln in outs)
        return "yes"

    rc = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=outs.append, sleep_fn=lambda s: now.__setitem__(0, now[0] + s), mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "ord.jsonl", visual_input_fn=_confirm_yes,
    )
    assert rc == 0
    idx1 = next(i for i, ln in enumerate(outs) if ln.startswith("Step 1 "))
    idx2 = next(i for i, ln in enumerate(outs) if ln.startswith("Step 2 "))
    idx3 = next(i for i, ln in enumerate(outs) if ln.startswith("Step 3 (state before"))
    idx4 = next(i for i, ln in enumerate(outs) if ln.startswith("Step 4 (toggle"))
    idx5 = next(i for i, ln in enumerate(outs) if ln.startswith("Step 5 (revert"))
    idxu = next(i for i, ln in enumerate(outs) if ln.startswith("USER CONFIRMED:"))
    assert idx1 < idx2 < idx3 < idx4 < idx5 < idxu
    assert prompts and "(OFF)" in prompts[0]

    # "no" after PASS -> non-zero exit
    now2 = [0.0]
    rc_no = main_mod.run_gui_demo_toggle(
        "Night light", cfg, sys_win_agent=_make_fake_sys_win(), backend=be, consent_store=store,
        output_fn=lambda _s: None, sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s), mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "no.jsonl", visual_input_fn=lambda _p: "no",
    )
    assert rc_no == 1

    # timeout preserves PASS exit code (0)
    v_t, rc_t = main_mod._prompt_visual_confirmation(
        "Night light",
        demo_passed=True,
        input_fn=lambda _p: (__import__("time").sleep(0.3), "yes")[1],
        output_fn=lambda _s: None,
        timeout_seconds=0.05,
        timeout_preserves_exit=True,
    )
    assert v_t == "timeout" and rc_t == 0


def test_timing_line_and_audit_ms_fields(tmp_path: Path):
    line = main_mod._format_timing_line(
        open_page_ms=10, find_window_ms=5, enum_ms=20, nodes=100,
        probe_ms=8, probe_controls=2, probe_calls=64,
        toggle_ms=15, verify_ms=12, revert_ms=14, total_ms=98,
    )
    for key in ("open_page=", "find_window=", "enumerate=", "nodes=100", "probe=", "controls=2", "calls=64", "toggle=", "verify=", "revert=", "total="):
        assert key in line

    win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=0x555, pid=555)
    be = FakeGuiBackend(windows=[win], controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)], active_window=win, target_hwnd=0x555, fg_hwnd=0x555)
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    log_path = tmp_path / "audit.jsonl"
    ex = GuiActionExecutor(backend=be, gui_actions_enabled=True, consent_store=store, audit_log_path=log_path, output_fn=lambda _s: None)
    r = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hi"))
    assert r.ok is True
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert "ms" in entry and "enum_ms" in entry
