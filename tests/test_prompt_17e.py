"""Tests for Prompt 17E: verification reason codes and Settings heading diagnostic."""

from __future__ import annotations

import json
from pathlib import Path

from loca.__main__ import run_settings_verify_demo
from loca.agents.gui_backend import ControlInfo, FakeGuiBackend, WindowInfo
from loca.agents.system_windows import SystemWindowsAgent
from loca.core.models import Result
from loca.utils.config import BrainConfig, NetworkConfig, Settings


class _FakeConsent:
    def __init__(self, ok: bool = True, boom: Exception | None = None) -> None:
        self._ok = ok
        self._boom = boom

    def has_screen_consent(self) -> bool:
        if self._boom is not None:
            raise self._boom
        return self._ok


class _FakeClock:
    def __init__(self, step: float = 0.3) -> None:
        self.t = 0.0
        self.step = step

    def mono(self) -> float:
        return self.t

    def sleep(self, secs: float) -> None:
        self.t += max(secs, self.step)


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


def _open_settings(agent: SystemWindowsAgent, page: str = "dateandtime") -> Result:
    tool = next(t for t in agent.tools() if t.name == "open_settings_page")
    return tool.handler(page=page)


def _make_settings_backend(controls: list[ControlInfo] | None = None, *, win: bool = True) -> FakeGuiBackend:
    if not win:
        other = WindowInfo("Notepad", "notepad.exe", "Notepad", True, hwnd=0x9999, pid=9999)
        return FakeGuiBackend(windows=[other], controls=[], active_window=other)
    w = WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=0x1234, pid=4321)
    return FakeGuiBackend(
        windows=[w],
        controls=list(controls or []),
        active_window=w,
        target_hwnd=0x1234,
        fg_hwnd=0x1234,
    )


def test_reason_screen_reading_disabled() -> None:
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=False,
        consent_store=_FakeConsent(True),
        gui_backend=_make_settings_backend(),
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: screen_reading_disabled" in res.message
    assert res.data["reason"] == "screen_reading_disabled"


def test_reason_gui_backend_unavailable() -> None:
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=None,
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: gui_backend_unavailable" in res.message
    assert res.data["reason"] == "gui_backend_unavailable"


def test_reason_no_screen_consent() -> None:
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(False),
        gui_backend=_make_settings_backend(),
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: no_screen_consent" in res.message
    assert res.data["reason"] == "no_screen_consent"


def test_reason_window_not_found() -> None:
    clk = _FakeClock(step=3.5)
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_make_settings_backend(win=False),
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: window_not_found" in res.message
    assert res.data["reason"] == "window_not_found"


def test_reason_heading_not_found() -> None:
    clk = _FakeClock(step=3.5)
    ctrls = [
        ControlInfo("Button", "Toggle", True, ctrl_id=1, rect=(10, 10, 50, 30)),
    ]
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_make_settings_backend(controls=ctrls, win=True),
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: heading_not_found" in res.message
    assert res.data["reason"] == "heading_not_found"


def test_reason_error_in_consent_and_no_secret_leak() -> None:
    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(boom=RuntimeError("SECRET_CONSENT_TOKEN")),
        gui_backend=_make_settings_backend(),
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: error:RuntimeError" in res.message
    assert "SECRET" not in res.message
    assert "SECRET" not in json.dumps(res.data)
    assert res.data["reason"] == "error:RuntimeError"


def test_reason_error_in_poll_and_no_secret_leak() -> None:
    class _BoomBackend:
        def find_app_windows(self, app_query: str, max_results: int = 1):
            raise ValueError("SECRET_POLL_DETAIL")

    agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_BoomBackend(),
    )
    res = _open_settings(agent, "dateandtime")
    assert res.ok
    assert "could not verify: error:ValueError" in res.message
    assert "SECRET" not in res.message
    assert "SECRET" not in json.dumps(res.data)
    assert res.data["reason"] == "error:ValueError"


def test_verified_only_on_match_and_mismatch_reported() -> None:
    clk = _FakeClock(step=3.5)
    body_noise = [
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
    ]
    match_ctrls = [
        *body_noise,
        ControlInfo("Text", "Date & time", True, ctrl_id=1, rect=(524, 68, 724, 115)),
    ]
    agent_ok = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_make_settings_backend(controls=match_ctrls),
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    r_ok = _open_settings(agent_ok, "dateandtime")
    assert r_ok.ok
    assert r_ok.verified is True
    assert r_ok.data["verified"] is True

    clk2 = _FakeClock(step=3.5)
    wrong_ctrls = [
        *body_noise,
        ControlInfo("Text", "System", True, ctrl_id=1, rect=(524, 68, 640, 115)),
    ]
    agent_bad = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=_make_settings_backend(controls=wrong_ctrls),
        sleep_fn=clk2.sleep,
        mono_fn=clk2.mono,
    )
    r_bad = _open_settings(agent_bad, "dateandtime")
    assert r_bad.ok
    assert r_bad.verified is False
    assert r_bad.data["verified"] is False
    assert r_bad.data["seen"] == "System"
    assert "shows 'System' instead" in r_bad.message


def test_demo_refuses_without_config_or_consent() -> None:
    lines: list[str] = []
    rc1 = run_settings_verify_demo(
        "date and time",
        _make_settings(screen_on=False),
        consent_store=_FakeConsent(True),
        output_fn=lines.append,
    )
    assert rc1 == 1
    assert any("screen_reading_disabled" in ln for ln in lines)

    lines2: list[str] = []
    rc2 = run_settings_verify_demo(
        "date and time",
        _make_settings(screen_on=True),
        consent_store=_FakeConsent(False),
        output_fn=lines2.append,
    )
    assert rc2 == 1
    assert any("no_screen_consent" in ln for ln in lines2)


def test_demo_prints_candidates_stops_at_verified_and_no_input_calls() -> None:
    cfg = _make_settings(screen_on=True)
    ctrls = [
        ControlInfo("Edit", "Search box", True, ctrl_id=1, rect=(10, 10, 100, 40)),
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
        ControlInfo("Text", "Date & time", True, ctrl_id=2, rect=(524, 68, 724, 115)),
        ControlInfo("Text", "Below fold", True, ctrl_id=3, rect=(200, 900, 400, 947)),
        ControlInfo("Text", "Secret Pass", True, ctrl_id=4, rect=(10, 20, 90, 67), is_password=True),
    ]
    be = _make_settings_backend(controls=ctrls)
    win_agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=None,
    )
    clk = _FakeClock(step=0.5)
    lines: list[str] = []
    rc = run_settings_verify_demo(
        "date and time",
        cfg,
        sys_win_agent=win_agent,
        backend=be,
        consent_store=_FakeConsent(True),
        output_fn=lines.append,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert rc == 0
    joined = "\n".join(lines)
    assert "band:" in joined
    assert "breadcrumb:" in joined
    assert "leaf: 'Date & time'" in joined
    assert "'Date & time'" in joined
    assert "Search box" not in joined
    assert "Below fold" not in joined
    assert "Secret Pass" not in joined
    assert "decision: accepted" in joined
    assert "RESULT: verified" in joined
    assert "timing:" in joined
    # Two consecutive confirming polls required in 17F
    assert sum(1 for ln in lines if ln.startswith("poll ")) == 2
    # No input methods invoked
    assert be.actions_log == []


def test_demo_window_not_found() -> None:
    cfg = _make_settings(screen_on=True)
    be = _make_settings_backend(win=False)
    win_agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=None,
    )
    clk = _FakeClock(step=5.0)
    lines: list[str] = []
    rc = run_settings_verify_demo(
        "date and time",
        cfg,
        sys_win_agent=win_agent,
        backend=be,
        consent_store=_FakeConsent(True),
        output_fn=lines.append,
        sleep_fn=clk.sleep,
        mono_fn=clk.mono,
    )
    assert rc == 1
    assert any("RESULT: window_not_found" in ln for ln in lines)


def test_demo_save_confinement_and_fixture_format(tmp_path: Path) -> None:
    cfg = _make_settings(screen_on=True)
    outside = tmp_path / "escape.json"
    lines: list[str] = []
    rc_bad = run_settings_verify_demo(
        "date and time",
        cfg,
        save_path=str(outside),
        consent_store=_FakeConsent(True),
        output_fn=lines.append,
    )
    assert rc_bad == 1
    assert any("Refused" in ln for ln in lines)
    assert not outside.exists()

    target = Path("tests") / "fixtures" / "ui" / "_tmp_test_17e_verify.json"
    ctrls = [
        ControlInfo("Text", "Settings", True, ctrl_id=10, rect=(63, 20, 1687, 40)),
        ControlInfo("Text", "USERNAME", True, ctrl_id=11, rect=(110, 85, 205, 109)),
        ControlInfo("Text", "ACCOUNT_TYPE", True, ctrl_id=12, rect=(110, 109, 205, 129)),
        ControlInfo("Text", "Home", True, ctrl_id=13, rect=(75, 190, 122, 214)),
        ControlInfo("Text", "Date & time", True, ctrl_id=1, rect=(524, 68, 724, 115)),
    ]
    be = _make_settings_backend(controls=ctrls)
    win_agent = SystemWindowsAgent(
        settings_uri_launcher_fn=lambda slug: None,
        screen_control_enabled=True,
        consent_store=_FakeConsent(True),
        gui_backend=None,
    )
    clk = _FakeClock(step=0.5)
    lines_ok: list[str] = []
    try:
        rc_ok = run_settings_verify_demo(
            "date and time",
            cfg,
            save_path=str(target),
            sys_win_agent=win_agent,
            backend=be,
            consent_store=_FakeConsent(True),
            output_fn=lines_ok.append,
            sleep_fn=clk.sleep,
            mono_fn=clk.mono,
        )
        assert rc_ok == 0
        assert target.exists()
        assert any("Review the file before committing" in ln for ln in lines_ok)
        data = json.loads(target.read_text(encoding="utf-8"))
        assert isinstance(data, list) and len(data) == 1
        row = data[0]
        assert set(row.keys()) == {"id", "parent", "type", "name", "class", "aid", "patterns", "state", "rect", "enabled"}
    finally:
        if target.exists():
            target.unlink()
