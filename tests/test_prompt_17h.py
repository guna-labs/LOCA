"""Tests for Prompt 17H: TypeError fix, real-typed stub, cheap confirm, pruning, debug errors."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

from loca.__main__ import run_settings_verify_demo
from loca.agents.gui_backend import (
    ControlInfo,
    FakeGuiBackend,
    GuiBackend,
    WindowInfo,
    enumerate_controls,
    extract_settings_title_row,
)
from loca.agents.system_windows import SystemWindowsAgent, verify_settings_page_heading
from loca.core.settings_pages import accepted_leaf_names
from loca.utils.config import BrainConfig, NetworkConfig, Settings

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


class _FakeConsent:
    def __init__(self, ok: bool = True, boom: Exception | None = None) -> None:
        self._ok = ok
        self._boom = boom

    def has_screen_consent(self) -> bool:
        if self._boom is not None:
            raise self._boom
        return self._ok


class _FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.t = 0.0
        self.step = step

    def mono(self) -> float:
        return self.t

    def sleep(self, secs: float) -> None:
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


def _make_real_typed_node(item: dict, children: list = ()):
    r = item.get("rect") or [0, 0, 0, 0]
    br = SimpleNamespace(left=int(r[0]), top=int(r[1]), right=int(r[2]), bottom=int(r[3]))
    ct = str(item.get("type") or "Text")
    return SimpleNamespace(
        ControlTypeName=f"{ct}Control",
        Name=str(item.get("name") or ""),
        ClassName=str(item.get("class") or ""),
        AutomationId=str(item.get("aid") or ""),
        IsEnabled=bool(item.get("enabled", True)),
        IsOffscreen=False,
        BoundingRectangle=br,
        NativeWindowHandle=0x4444 if ct.lower() == "window" else 0,
        ProcessId=5555,
        GetChildren=lambda: list(children),
        GetPattern=lambda _pid: None,
    )


def _build_fixture_tree(filename: str):
    raw = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    children = [_make_real_typed_node(it) for it in raw[1:]]
    root = _make_real_typed_node(raw[0], children=children)
    return root, raw


class _RealTypedGuiBackend(GuiBackend):
    """Stub inheriting REAL GuiBackend.is_window_handle_alive / verify_window_identity / snapshot_from_enumeration."""

    def __init__(self, fixture_names: list[str]) -> None:
        super().__init__()
        self._seq_names = list(fixture_names)
        self._seq_idx = 0
        self._win = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x4444, pid=5555)
        self._alive_checked = 0

    def _run_in_uia_context(self, fn):
        return fn()

    def _get_top_level_candidates(self):
        root, _raw = _build_fixture_tree(self._seq_names[min(self._seq_idx, len(self._seq_names) - 1)])
        return [(root, "Settings", "SystemSettings.exe", "ApplicationFrameWindow", 5555)]

    def verify_window_identity(self, window: WindowInfo | None) -> tuple[bool, str]:
        self._alive_checked += 1
        if window is None or int(window.hwnd) != 0x4444 or int(window.pid) != 5555:
            return False, "gone"
        return True, ""

    def snapshot_from_enumeration(
        self,
        win_info: WindowInfo,
        raw_node,
        *,
        max_depth: int = 14,
        max_nodes: int = 800,
        light: bool = True,
        match_name: str = "",
        prune_top_ratio: float | None = None,
    ) -> tuple[int, list[ControlInfo]]:
        idx = min(self._seq_idx, len(self._seq_names) - 1)
        self._seq_idx += 1
        root, _raw = _build_fixture_tree(self._seq_names[idx])
        return super().snapshot_from_enumeration(
            win_info,
            root,
            max_depth=max_depth,
            max_nodes=max_nodes,
            light=light,
            match_name=match_name,
            prune_top_ratio=prune_top_ratio,
        )


def test_real_typed_stub_is_window_handle_alive_poll2_no_typeerror() -> None:
    """Reproduces the exact 17G TypeError (verify_window_identity(hwnd, pid) vs (win_info))."""
    be = _RealTypedGuiBackend([
        "settings_title_loading.json",
        "settings_title_datetime.json",
        "settings_title_datetime.json",
    ])
    clk = _FakeClock()
    status, seen = verify_settings_page_heading(
        "Date & time",
        accepted_leaves=accepted_leaf_names("Date & time", ("date and time",), ()),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert status == "verified"
    assert seen == "Date & time"
    assert be._alive_checked >= 1


def test_real_typed_stub_all_recorded_fixture_sequences() -> None:
    cases = [
        ("settings_title_datetime.json", "Date & time", ("date and time",), ()),
        ("settings_title_accounts.json", "Accounts", (), ("Your info",)),
        ("settings_title_bluetooth_landing.json", "Bluetooth & devices", (), ("Devices",)),
        ("settings_title_display.json", "Display", (), ()),
        ("settings_title_nightlight.json", "Night light", (), ()),
    ]
    for fname, title, syns, landing in cases:
        be = _RealTypedGuiBackend(["settings_title_loading.json", fname, fname])
        clk = _FakeClock()
        status, _seen = verify_settings_page_heading(
            title,
            accepted_leaves=accepted_leaf_names(title, syns, landing),
            screen_control_enabled=True,
            consent_store=_FakeConsent(True),
            gui_backend=be,
            sleep_fn=clk.sleep,
            mono_fn=clk.mono,
        )
        assert status == "verified", f"Failed sequence loading -> {fname}: {status}"


def test_contract_backend_method_signatures_and_return_types() -> None:
    real_be = GuiBackend()
    fake_be = FakeGuiBackend()
    for method_name in ("is_window_handle_alive", "find_app_windows", "snapshot_from_enumeration", "reread_title_row_elements"):
        assert hasattr(real_be, method_name)
        assert hasattr(fake_be, method_name)
        r_sig = inspect.signature(getattr(real_be, method_name))
        f_sig = inspect.signature(getattr(fake_be, method_name))
        assert list(r_sig.parameters.keys()) == list(f_sig.parameters.keys()), f"Signature mismatch on {method_name}"

    assert isinstance(fake_be.is_window_handle_alive(None), bool)
    assert isinstance(fake_be.find_app_windows("settings"), list)
    ok_rr, names_rr = fake_be.reread_title_row_elements([])
    assert isinstance(ok_rr, bool) and isinstance(names_rr, list)


def test_confirming_poll_uses_cheap_reread_and_falls_back_when_stale() -> None:
    be = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_datetime.json",
        FIXTURES_DIR / "settings_title_datetime.json",
    ])
    clk = _FakeClock()
    polls: list[dict] = []
    s, seen = verify_settings_page_heading(
        "Date & time",
        accepted_leaves=accepted_leaf_names("Date & time", ("date and time",), ()),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
        poll_callback=polls.append,
    )
    assert s == "verified" and seen == "Date & time"
    assert len(polls) == 2
    assert polls[1]["reread"] is True
    assert polls[1]["reads"] < polls[0]["reads"]

    # Stale element triggers full poll fallback
    be_stale = FakeGuiBackend.from_fixture_sequence([
        FIXTURES_DIR / "settings_title_datetime.json",
        FIXTURES_DIR / "settings_title_datetime.json",
        FIXTURES_DIR / "settings_title_datetime.json",
    ])
    be_stale.stale_reread = True
    polls2: list[dict] = []
    s2, _seen2 = verify_settings_page_heading(
        "Date & time",
        accepted_leaves=accepted_leaf_names("Date & time", ("date and time",), ()),
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=be_stale,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
        poll_callback=polls2.append,
    )
    assert s2 == "verified"
    assert polls2[1]["reread"] is False


def test_pruning_reduces_reads_and_preserves_lower_subtree_skip() -> None:
    lower_child = SimpleNamespace(
        ControlTypeName="TextControl",
        Name="ShouldNotBeVisited",
        ClassName="",
        AutomationId="",
        IsEnabled=True,
        BoundingRectangle=SimpleNamespace(left=100, top=750, right=300, bottom=780),
        GetChildren=lambda: [],
    )
    lower_container = SimpleNamespace(
        ControlTypeName="GroupControl",
        Name="LowerBody",
        ClassName="",
        AutomationId="",
        IsEnabled=True,
        BoundingRectangle=SimpleNamespace(left=0, top=700, right=1920, bottom=1080),
        GetChildren=lambda: [lower_child],
    )
    root, _raw = _build_fixture_tree("settings_title_datetime.json")
    orig_children = root.GetChildren()
    root.GetChildren = lambda: [*orig_children, lower_container]

    rc_unpruned = {"reads": 0}
    items_full = enumerate_controls(root, light=True, read_counter=rc_unpruned)
    rc_pruned = {"reads": 0}
    items_pruned = enumerate_controls(root, light=True, prune_top_ratio=0.35, read_counter=rc_pruned)

    assert rc_pruned["reads"] < rc_unpruned["reads"]
    assert not any(it.get("name") == "ShouldNotBeVisited" for it in items_pruned)
    assert any(it.get("name") == "ShouldNotBeVisited" for it in items_full)

    ctrls_p = [
        ControlInfo(
            control_type=str(it.get("control_type") or ""),
            name=str(it.get("name") or ""),
            enabled=True,
            ctrl_id=i,
            rect=it.get("rect"),
        )
        for i, it in enumerate(items_pruned[1:], start=1)
    ]
    info = extract_settings_title_row(ctrls_p, window_rect=items_pruned[0]["rect"])
    assert info["leaf"] == "Date & time"


def test_demo_error_traceback_and_tool_secret_isolation(tmp_path: Path) -> None:
    err_file = tmp_path / "last_verify_error.txt"

    class _BoomBackend:
        def find_app_windows(self, app_query: str, max_results: int = 1):
            raise RuntimeError("SECRET_DEMO_DIAG_TOKEN")

    cfg = _make_settings(screen_on=True)
    win_agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=None,
    )
    lines: list[str] = []
    rc = run_settings_verify_demo(
        "date and time",
        cfg,
        error_log_path=err_file,
        sys_win_agent=win_agent,
        backend=_BoomBackend(),
        consent_store=_FakeConsent(True),
        output_fn=lines.append,
        sleep_fn=lambda _s: None,
    )
    assert rc == 1
    joined = "\n".join(lines)
    assert "frame " in joined
    assert "RuntimeError: SECRET_DEMO_DIAG_TOKEN" in joined
    assert err_file.exists()
    assert "SECRET_DEMO_DIAG_TOKEN" in err_file.read_text(encoding="utf-8")

    # Tool path MUST hide the message completely
    tool_agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_BoomBackend(),
        sleep_fn=lambda _s: None,
    )
    res = next(t for t in tool_agent.tools() if t.name == "open_settings_page").handler(page="dateandtime")
    assert "could not verify: error:RuntimeError" in res.message
    assert "SECRET" not in res.message
    assert "SECRET" not in json.dumps(res.data)
