"""Tests for Prompt 16W: append-only typing, Esc latch, no vacuous PASS, foreground audit, strict demo."""

import json
from pathlib import Path
from types import SimpleNamespace

from loca import __main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, WindowInfo
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore

NOTEPAD_WIN = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=100, pid=1000)


def _make_exec(tmp_path: Path, backend: FakeGuiBackend):
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    audit = tmp_path / "gui_log.jsonl"
    ex = GuiActionExecutor(
        backend,
        gui_actions_enabled=True,
        gui_input_mode="auto",
        consent_store=store,
        audit_log_path=audit,
        output_fn=lambda _s: None,
    )
    return ex, audit


def test_append_only_setvalue_only_when_empty_and_no_replace(tmp_path: Path):
    # Non-empty control: SetValue NEVER called, keys path appends at caret
    be_ne = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
    )
    be_ne.values[1] = "abc"
    ex_ne, audit_ne = _make_exec(tmp_path / "ne", be_ne)
    r_ne = ex_ne.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="XYZ"))
    assert r_ne.ok is True and r_ne.verified == "verified"
    assert be_ne.set_value_calls == 1
    assert be_ne.values[1] == "abcXYZ"
    assert "path='value'" in r_ne.message

    # Foreground process recorded in audit log, typed text NEVER logged
    raw_audit = audit_ne.read_text(encoding="utf-8")
    assert "XYZ" not in raw_audit
    entry = json.loads(raw_audit.strip().splitlines()[-1])
    assert entry["foreground_process"] == "notepad.exe"

    # Empty control: SetValue called once
    be_em = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
    )
    ex_em, _ = _make_exec(tmp_path / "em", be_em)
    r_em = ex_em.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hello"))
    assert r_em.ok is True and r_em.verified == "verified"
    assert be_em.set_value_calls == 1
    assert "path='value'" in r_em.message

    # Unreadable length: SetValue NEVER called
    be_un = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
    )
    be_un.unreadable_text = True  # type: ignore[attr-defined]
    ex_un, _ = _make_exec(tmp_path / "un", be_un)
    r_un = ex_un.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="hi"))
    assert be_un.set_value_calls == 0
    assert r_un.verified == "unverified"
    assert "COMError" in r_un.message

    # Replace request refused
    r_rep = ex_em.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="x", replace=True))
    assert r_rep.ok is False and "replace is not supported" in r_rep.message.lower()


def test_vacuous_pass_prevented_and_read_back_order_with_diagnostics(tmp_path: Path):
    # Vacuous pass: before == after with pre-existing text matching typed text -> FAIL
    be_vac = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Document", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
        has_value=True,
        value_set_is_noop=True,
        type_text_updates_value=False,
    )
    be_vac.values[1] = "LOCA gui demo"
    # Force backend to report ok=True so executor's own vacuous before==after check is tested directly
    be_vac.type_text_control = lambda *_a, **_kw: (True, False, "claimed ok")  # type: ignore[method-assign]
    ex_vac, _ = _make_exec(tmp_path / "vac", be_vac)
    r_vac = ex_vac.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="LOCA gui demo"))
    assert r_vac.ok is False and r_vac.verified == "failed"
    assert "vacuous" in r_vac.message.lower()

    # Read-back order: TextPattern preferred, ValuePattern fallback, both failing returns exception text
    class _FailPat:
        @property
        def Value(self):
            raise RuntimeError("vp boom")

        @property
        def DocumentRange(self):
            raise ValueError("tp boom")

    node = SimpleNamespace(
        GetPattern=lambda pid: _FailPat() if pid in (10014, 10002) else None,
    )
    fake_uia = SimpleNamespace(PatternId=SimpleNamespace(TextPattern=10014, ValuePattern=10002))
    real_be = GuiBackend(uia_mod=fake_uia)
    real_be.current_snapshot_id = 1
    real_be._snapshots = {1: (NOTEPAD_WIN, {1: (ControlInfo("Document", "Text editor", True, ctrl_id=1), node)})}
    real_be._resolve_live_uia_node = lambda _t: node  # type: ignore[method-assign]
    txt, diag = real_be.read_control_text_with_diag(1)
    assert txt is None
    assert "ValueError: tp boom" in diag
    assert "RuntimeError: vp boom" in diag


def test_esc_latch_skips_remaining_actions_and_clears_next_request(tmp_path: Path):
    be = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[ControlInfo("Edit", "Text editor", True, ctrl_id=1)],
        active_window=NOTEPAD_WIN,
    )
    ex, _ = _make_exec(tmp_path, be)
    ex.begin_request()
    r1 = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r1.ok is True
    # Esc pressed between action 1 and action 2 (and released before action 3)
    be.esc_pressed = True
    r2 = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="ctrl+a"))
    be.esc_pressed = False
    r3 = ex.execute(GuiAction("type_text", snapshot_id=1, control_id=1, text="SHOULD NOT RUN"))
    r4 = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert "SKIPPED" in r2.message
    assert "SKIPPED" in r3.message and r3.reason == "stopped"
    assert "SKIPPED" in r4.message and r4.reason == "stopped"
    assert len(be.real_inputs_sent) == 1
    ex.end_request()

    # Next begin_request() clears the latch
    ex.begin_request()
    r5 = ex.execute(GuiAction("press_key", snapshot_id=1, control_id=1, key="right"))
    assert r5.ok is True


def test_demo_picks_document_not_titlebar_refuses_nonempty_and_runs_clean(tmp_path: Path):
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

    # 1. Non-empty Notepad refused
    be_ne = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[
            ControlInfo("TitleBar", "Untitled - Notepad", True, ctrl_id=1),
            ControlInfo("Document", "Text editor", True, ctrl_id=2, class_name="RichEditD2DPT"),
        ],
        active_window=NOTEPAD_WIN,
    )
    be_ne.values[2] = "existing"
    outs_ne: list[str] = []
    now = [0.0]
    rc_ne = main_mod.run_gui_demo(
        cfg,
        app_agent=agent,
        backend=be_ne,
        consent_store=store,
        output_fn=outs_ne.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "log_ne.jsonl",
    )
    assert rc_ne != 0
    assert any("already holds text" in ln for ln in outs_ne)

    # 2. Empty Notepad: picks Document (id=2, not TitleBar id=1), types -> ctrl+a -> right -> ' 123'
    be_ok = FakeGuiBackend(
        windows=[NOTEPAD_WIN],
        controls=[
            ControlInfo("TitleBar", "Untitled - Notepad", True, ctrl_id=1),
            ControlInfo("Document", "Text editor", True, ctrl_id=2, class_name="RichEditD2DPT"),
        ],
        active_window=NOTEPAD_WIN,
        value_set_is_noop=True,
    )
    be_ok.allow_existing_notepad_for_test = True
    outs_ok: list[str] = []
    now2 = [0.0]
    rc_ok = main_mod.run_gui_demo(
        cfg,
        app_agent=agent,
        backend=be_ok,
        consent_store=store,
        output_fn=outs_ok.append,
        sleep_fn=lambda s: now2.__setitem__(0, now2[0] + s),
        mono_fn=lambda: now2[0],
        audit_log_path=tmp_path / "log_ok.jsonl",
    )
    assert rc_ok == 0
    assert any("edit_id=2" in ln for ln in outs_ok)
    assert be_ok.values[2] == "LOCA gui demo 123"
    assert any("Read-back lengths diag:" in ln for ln in outs_ok)
