"""Tests for Prompt 16S: real-class contracts and end-to-end --gui-demo / --gui-dump-menu tests."""

import ast
import inspect
from pathlib import Path

from loca import __main__ as main_mod
from loca.agents.app_agent import AppAgent
from loca.agents.gui_actions import GuiAction, GuiActionExecutor
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, GuiBackend, ReadWindowResult, WindowInfo
from loca.agents.launcher import open_default
from loca.utils.config import BrainConfig, NetworkConfig, Settings
from loca.utils.consent import ConsentStore


def _make_settings(*, enabled: bool = True) -> Settings:
    return Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, gui_actions_enabled=enabled, gui_input_mode="auto"),
        network=NetworkConfig(offline_ok=True),
    )


def test_real_class_contract_for_gui_demo_and_dump_menu():
    """Asserts every method called on real classes in run_gui_demo/run_gui_dump_menu exists with compatible signature."""
    # Parse __main__.py AST to prove no direct open_app method call exists on app_agent/agent
    src = Path(main_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "open_app":
            raise AssertionError(f"Direct .open_app attribute call found in __main__.py line {node.lineno}")

    # Real AppAgent exposes tools() with open_app(app=...)
    import json
    cfg = _make_settings()
    fake_apps_json = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    real_agent = AppAgent(settings=cfg, list_apps_fn=lambda stop_flag=None: fake_apps_json, launcher_fn=lambda _id: None)
    inspect.signature(real_agent.tools).bind()
    open_tool = next(t for t in real_agent.tools() if t.name == "open_app")
    inspect.signature(open_tool.handler).bind(app="notepad")

    # Real GuiBackend signatures
    inspect.signature(GuiBackend.read_window).bind(object(), "Notepad", goal="text editor")
    inspect.signature(GuiBackend.get_snapshot_window).bind(object(), 1)
    inspect.signature(GuiBackend.get_snapshot_control).bind(object(), 1, 1)
    inspect.signature(GuiBackend.list_windows).bind(object())
    inspect.signature(GuiBackend.right_click_control).bind(object(), 1)
    inspect.signature(GuiBackend.type_text_control).bind(object(), 1, "hi", stop_flag=None)
    inspect.signature(GuiBackend.press_key).bind(object(), "ctrl+a")
    inspect.signature(GuiBackend.read_control_state).bind(object(), 1)
    inspect.signature(GuiBackend.is_esc_pressed).bind(object())

    # Real GuiActionExecutor, ConsentStore, launcher
    inspect.signature(GuiActionExecutor.execute).bind(object(), GuiAction("press_key", 1, key="esc"))
    inspect.signature(ConsentStore.has_gui_consent).bind(object())
    inspect.signature(ConsentStore.grant_gui_consent).bind(object())
    inspect.signature(open_default).bind(r"C:\Temp")


def test_gui_demo_end_to_end_real_app_agent_and_failure(tmp_path: Path):
    import json
    cfg = _make_settings(enabled=True)
    launched_ids: list[str] = []
    fake_apps_json = json.dumps([{"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}])
    real_agent = AppAgent(
        settings=cfg,
        list_apps_fn=lambda stop_flag=None: fake_apps_json,
        launcher_fn=launched_ids.append,
    )
    notepad_win = WindowInfo("Untitled - Notepad", "notepad.exe", "Notepad", True, hwnd=100, pid=1000)
    fake_be = FakeGuiBackend(
        windows=[notepad_win],
        controls=[ControlInfo("Edit", "Text Editor", True, ctrl_id=1)],
        active_window=notepad_win,
        value_set_is_noop=True,
    )
    fake_be.allow_existing_notepad_for_test = True
    store = ConsentStore(tmp_path / "consent.json")
    outs: list[str] = []
    now = [0.0]

    rc = main_mod.run_gui_demo(
        cfg,
        app_agent=real_agent,
        backend=fake_be,
        consent_store=store,
        input_fn=lambda _p: "yes",
        output_fn=outs.append,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        mono_fn=lambda: now[0],
        audit_log_path=tmp_path / "gui_log.jsonl",
    )
    assert rc == 0
    assert launched_ids == ["Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"]
    assert fake_be.values[1] == "LOCA gui demo 123"
    assert any("Step 1 (open Notepad): PASS" in line for line in outs)
    assert any("Step 2 (observe Notepad): PASS" in line for line in outs)
    assert any("Step 3 (type_text): PASS" in line for line in outs)
    assert any("Step 4 (press_key ctrl+a): PASS" in line for line in outs)
    assert any("Step 5 (append ' 123'): PASS" in line for line in outs)

    # Failure path: Notepad window not found within 5 seconds
    class _MissingNotepadBackend(FakeGuiBackend):
        def read_window(self, title_contains: str, goal: str = "") -> ReadWindowResult:
            return ReadWindowResult(ok=False, error="Window not found.")

    outs_fail: list[str] = []
    now_fail = [0.0]
    rc_fail = main_mod.run_gui_demo(
        cfg,
        app_agent=real_agent,
        backend=_MissingNotepadBackend(),
        consent_store=store,
        input_fn=lambda _p: "yes",
        output_fn=outs_fail.append,
        sleep_fn=lambda s: now_fail.__setitem__(0, now_fail[0] + s),
        mono_fn=lambda: now_fail[0],
        audit_log_path=tmp_path / "gui_log2.jsonl",
    )
    assert rc_fail != 0
    assert any("FAIL: Notepad window not found" in line for line in outs_fail)


def test_gui_dump_menu_lists_gates_no_click_and_refuses_bad_path(tmp_path: Path):
    cfg = _make_settings(enabled=True)
    target_dir = tmp_path / "MyFolder"
    target_dir.mkdir()
    opened: list[str] = []
    explorer_win = WindowInfo(tmp_path.name, "explorer.exe", "CabinetWClass", True, hwnd=100, pid=1000)
    fake_be = FakeGuiBackend(
        windows=[explorer_win],
        controls=[
            ControlInfo("ListItem", "MyFolder", True, ctrl_id=1),
            ControlInfo("MenuItem", "Open", True, ctrl_id=2),
            ControlInfo("MenuItem", "Delete", True, ctrl_id=3),
            ControlInfo("MenuItem", "Open in Terminal", True, ctrl_id=4),
        ],
        active_window=explorer_win,
    )
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_gui_consent()
    outs: list[str] = []

    rc = main_mod.run_gui_dump_menu(
        str(target_dir),
        cfg,
        backend=fake_be,
        consent_store=store,
        open_folder_fn=opened.append,
        output_fn=outs.append,
        sleep_fn=lambda _s: None,
        audit_log_path=tmp_path / "gui_log.jsonl",
    )
    assert rc == 0
    assert opened == [str(tmp_path)]
    joined = "\n".join(outs)
    assert "'open'" in joined and "ALLOW" in joined
    assert "'delete'" in joined and "ASK" in joined
    assert "'open in terminal'" in joined and "REFUSE" in joined
    assert not any(a["kind"] == "click" for a in fake_be.actions_log)
    esc_actions = [a for a in fake_be.actions_log if a["kind"] == "press_key" and a["key"] == "esc"]
    assert len(esc_actions) == 1

    # Refuses non-existent folder
    outs_bad: list[str] = []
    rc_bad = main_mod.run_gui_dump_menu(
        str(tmp_path / "does_not_exist"),
        cfg,
        backend=fake_be,
        consent_store=store,
        open_folder_fn=opened.append,
        output_fn=outs_bad.append,
        sleep_fn=lambda _s: None,
        audit_log_path=tmp_path / "gui_log_bad.jsonl",
    )
    assert rc_bad != 0
    assert any("Refused:" in line for line in outs_bad)
