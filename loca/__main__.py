"""Main execution entry point for LOCA.

Checks Python version, initializes configuration, registry, stop flag,
SQLite history database, and launches either startup diagnostics (--check)
or interactive console loop.
Built in Prompt 1, updated in Prompts 2, 3, and 3B.
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable

# Version gate: must be at least Python 3.11
if sys.version_info < (3, 11):
    print(
        f"ERROR: LOCA requires Python 3.11 or higher. Running on {sys.version}.",
        file=sys.stderr,
    )
    sys.exit(1)

from loca.agents.action_agent import ActionAgent
from loca.agents.action_runner import ActionRunner
from loca.agents.app_agent import AppAgent
from loca.agents.audio_backend import AudioBackend
from loca.agents.display_backend import DisplayBackend
from loca.agents.file_agent import FileAgent
from loca.agents import network_backend
from loca.agents.network_agent import NetworkAgent
from loca.agents.power_agent import PowerAgent
from loca.agents.screen_agent import ScreenAgent
from loca.agents.system_agent import SystemAgent
from loca.agents.system_windows import SystemWindowsAgent
from loca.core.builtin_agent import CoreAgent
from loca.core.brain import Brain
from loca.core.llm_client import GroqProvider
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.core.skills import SkillStore
from loca.safety.action_policy import ActionPolicy
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console
from loca.utils.config import Settings, get_project_root, load_config, validate_apps_config, validate_files_config, validate_tools_config
from loca.utils.logger import setup_logger
from loca.utils.single_instance import SingleInstanceLock


def create_default_registry(
    settings: Settings,
    stop_flag: StopFlag,
    action_policy: ActionPolicy | None = None,
    action_runner: ActionRunner | None = None,
    skill_store: SkillStore | None = None,
    gui_backend: Any | None = None,
    provider: Any | None = None,
    quota_guard: QuotaGuard | None = None,
    online_check_fn: Any | None = None,
) -> tuple[Registry, CoreAgent]:
    """Instantiates and registers all default LOCA agents, validating tools configuration."""
    registry = Registry()
    core_agent = CoreAgent(settings=settings, registry=registry, stop_flag=stop_flag)
    registry.register_agent(core_agent)
    system_agent = SystemAgent(
        stop_flag=stop_flag,
        audio_backend=AudioBackend(),
        display_backend=DisplayBackend(),
    )
    registry.register_agent(system_agent)
    from loca.utils.consent import ConsentStore

    system_windows_agent = SystemWindowsAgent(
        quota_guard=quota_guard,
        screen_control_enabled=bool(settings.brain.screen_control_enabled if hasattr(settings, "brain") else False),
        consent_store=ConsentStore(),
        gui_backend=gui_backend,
    )
    registry.register_agent(system_windows_agent)
    app_agent = AppAgent(stop_flag=stop_flag, settings=settings)
    registry.register_agent(app_agent)
    power_agent = PowerAgent()
    registry.register_agent(power_agent)
    file_agent = FileAgent(stop_flag=stop_flag, settings=settings)
    registry.register_agent(file_agent)
    network_agent = NetworkAgent(stop_flag=stop_flag)
    registry.register_agent(network_agent)

    lane_cfg = getattr(settings, "lane", None)
    files_cfg = getattr(settings, "files", None)
    effective_policy = action_policy or ActionPolicy(
        extra_blocked=lane_cfg.extra_blocked if lane_cfg else (),
        max_script_chars=lane_cfg.max_script_chars if lane_cfg else 4000,
        project_root=get_project_root(),
        extra_protected_paths=files_cfg.protected_paths if files_cfg else (),
    )
    effective_runner = action_runner or ActionRunner(
        timeout_seconds=lane_cfg.timeout_seconds if lane_cfg else 30.0,
    )
    action_agent = ActionAgent(
        policy=effective_policy,
        runner=effective_runner,
        stop_flag=stop_flag,
        skill_store=skill_store,
    )
    registry.register_agent(action_agent)

    screen_agent = ScreenAgent(
        settings=settings,
        stop_flag=stop_flag,
        backend=gui_backend,
        provider=provider,
        quota_guard=quota_guard,
        online_check_fn=online_check_fn,
    )
    registry.register_agent(screen_agent)

    validate_tools_config(settings, registry._tools.keys())
    validate_apps_config(settings)
    validate_files_config(settings)
    return registry, core_agent


def build_app(
    settings: Settings | None = None,
    db: Database | None = None,
    stop_flag: StopFlag | None = None,
    confirm_controlled: bool = False,
    parser: Any = None,
    stop_grace_seconds: float = 5.0,
    poll_seconds: float = 0.1,
    brain: Any | None = None,
    action_runner: ActionRunner | None = None,
    action_policy: ActionPolicy | None = None,
    skill_store: SkillStore | None = None,
    clock_fn: Any | None = None,
) -> tuple[Orchestrator, CoreAgent, Console, StopFlag]:
    """Builds and wires the LOCA application components with a shared StopFlag."""
    if settings is None:
        settings = load_config()

    shared_stop = stop_flag or StopFlag()
    lane_cfg = getattr(settings, "lane", None)
    files_cfg = getattr(settings, "files", None)
    effective_policy = action_policy or ActionPolicy(
        extra_blocked=lane_cfg.extra_blocked if lane_cfg else (),
        max_script_chars=lane_cfg.max_script_chars if lane_cfg else 4000,
        project_root=get_project_root(),
        extra_protected_paths=files_cfg.protected_paths if files_cfg else (),
    )
    effective_runner = action_runner or ActionRunner(
        timeout_seconds=lane_cfg.timeout_seconds if lane_cfg else 30.0,
    )
    effective_skill_store = skill_store or SkillStore(clock_fn=clock_fn)

    registry, core_agent = create_default_registry(
        settings,
        shared_stop,
        action_policy=effective_policy,
        action_runner=effective_runner,
        skill_store=effective_skill_store,
    )

    rule_parser = parser or RuleParser(registry)
    suggester = rule_parser.suggest if hasattr(rule_parser, "suggest") else None

    disabled_tools = set(settings.tools.disabled) if hasattr(settings, "tools") else set()
    policy = PermissionPolicy(confirm_controlled=confirm_controlled)

    if brain is None:
        from loca.core.quota import build_provider_and_quota

        provider, quota_guard = build_provider_and_quota(settings)
        brain_enabled = settings.brain.enabled if hasattr(settings, "brain") else False
        lane_enabled = bool(brain_enabled and (lane_cfg.enabled if lane_cfg else True))
        brain = Brain(
            registry=registry,
            provider=provider,
            quota_guard=quota_guard,
            enabled=brain_enabled,
            declaration_mode=settings.brain.declaration_mode if hasattr(settings, "brain") else "compact",
            disabled_tools=disabled_tools,
            action_policy=effective_policy,
            skill_store=effective_skill_store,
            lane_enabled=lane_enabled,
            tool_shortlist_enabled=settings.brain.tool_shortlist_enabled if hasattr(settings, "brain") else True,
            tool_shortlist_size=settings.brain.tool_shortlist_size if hasattr(settings, "brain") else 8,
        )

    screen_agent = registry._agents.get("screen")
    if isinstance(screen_agent, ScreenAgent):
        if screen_agent.provider is None:
            screen_agent.provider = getattr(brain, "provider", None)
        if screen_agent.quota is None:
            screen_agent.quota = getattr(brain, "quota", None)
        if hasattr(brain, "online_check_fn") and brain.online_check_fn is not None:
            screen_agent.online_check_fn = brain.online_check_fn
        else:
            screen_agent.online_check_fn = network_backend.is_online

    sys_win_agent = registry._agents.get("system_windows")
    if isinstance(sys_win_agent, SystemWindowsAgent) and sys_win_agent._quota_guard is None:
        sys_win_agent._quota_guard = getattr(brain, "quota", None)

    orchestrator = Orchestrator(
        registry=registry,
        policy=policy,
        history=db,
        stop_flag=shared_stop,
        parser=rule_parser,
        suggester=suggester,
        disabled_tools=disabled_tools,
        stop_grace_seconds=stop_grace_seconds,
        poll_seconds=poll_seconds,
        brain=brain,
    )
    console = Console(orchestrator=orchestrator)
    if isinstance(screen_agent, ScreenAgent) and screen_agent.step_output_fn is None:
        screen_agent.step_output_fn = lambda msg: console.output_fn(msg)
    return orchestrator, core_agent, console, shared_stop


def _flush_logs() -> None:
    for handler in list(logging.getLogger("loca").handlers):
        try:
            handler.flush()
        except Exception:
            pass


def ensure_gui_consent_cli(
    consent_store: Any,
    *,
    gui_actions_enabled: bool,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    timeout_seconds: float = 30.0,
) -> tuple[bool, int]:
    """Prompts for versioned gui_actions consent on CLI commands with a 30s daemon-thread timeout."""
    import threading
    from loca.agents.gui_actions import GUI_DISABLED_MESSAGE
    from loca.utils.consent import GUI_CONSENT_TEXT

    emit = output_fn or print
    if not gui_actions_enabled:
        emit(GUI_DISABLED_MESSAGE)
        return False, 1
    if consent_store.has_gui_consent():
        return True, 0

    emit(GUI_CONSENT_TEXT)
    reader = input_fn or input
    result_box: list[str] = []
    err_box: list[BaseException] = []

    def _read() -> None:
        try:
            result_box.append(reader("confirm (yes/no)> "))
        except BaseException as exc:
            err_box.append(exc)

    th = threading.Thread(target=_read, name="GuiConsentInput", daemon=True)
    th.start()
    th.join(timeout=max(0.0, float(timeout_seconds)))

    if th.is_alive() or err_box or not result_box:
        emit("GUI consent not granted. Nothing was done.")
        return False, 1

    answer = str(result_box[0] or "").strip().lower()
    if answer != "yes":
        emit("GUI consent not granted. Nothing was done.")
        return False, 1

    consent_store.grant_gui_consent()
    emit("GUI actions consent granted.")
    return True, 0


def _prompt_visual_confirmation(
    expected_text: str,
    *,
    demo_passed: bool,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    timeout_seconds: float = 30.0,
    prompt_override: str | None = None,
    timeout_preserves_exit: bool = False,
) -> tuple[str, int]:
    """Asks the user to visually confirm the demo result on screen (daemon thread, exact 'yes')."""
    import threading

    emit = output_fn or print
    reader = input_fn or input
    prompt = prompt_override or f"Do you see {expected_text} on screen? (yes/no)> "
    box: list[str] = []
    errs: list[BaseException] = []

    def _read() -> None:
        try:
            box.append(reader(prompt))
        except BaseException as exc:
            errs.append(exc)

    th = threading.Thread(target=_read, name="VisualConfirmInput", daemon=True)
    th.start()
    th.join(timeout=timeout_seconds)
    if th.is_alive():
        verdict = "timeout"
    elif errs or not box:
        verdict = "no"
    elif str(box[0] or "").strip().lower() == "yes":
        verdict = "yes"
    else:
        verdict = "no"
    emit(f"USER CONFIRMED: {verdict}")
    if timeout_preserves_exit and verdict == "timeout":
        return verdict, (0 if demo_passed else 1)
    agrees = (demo_passed and verdict == "yes") or ((not demo_passed) and verdict != "yes")
    return verdict, (0 if agrees else 1)


def _format_timing_line(
    *,
    open_page_ms: float | None = None,
    find_window_ms: float | None = None,
    enum_ms: float | None = None,
    nodes: int | None = None,
    probe_ms: float | None = None,
    probe_controls: int | None = None,
    probe_calls: int | None = None,
    toggle_ms: float | None = None,
    verify_ms: float | None = None,
    revert_ms: float | None = None,
    total_ms: float | None = None,
    omit_unmeasured: bool = False,
) -> str:
    """Formats the single phase timing summary line (never raises).

    When omit_unmeasured=True, omits None or unmeasured phases instead of printing 0ms.
    """
    try:
        parts: list[str] = []

        def _add(label: str, val: float | None, extra: str = "") -> None:
            if val is None:
                return
            if omit_unmeasured and val <= 0.0 and not extra:
                return
            parts.append(f"{label}={val:.0f}ms{extra}")

        _add("open_page", open_page_ms)
        _add("find_window", find_window_ms)
        if enum_ms is not None and (not omit_unmeasured or enum_ms > 0.0 or (nodes is not None and nodes > 0)):
            n_s = f" (nodes={int(nodes)})" if nodes is not None else ""
            parts.append(f"enumerate={enum_ms:.0f}ms{n_s}")
        if probe_ms is not None and (not omit_unmeasured or probe_ms > 0.0 or (probe_controls is not None and probe_controls > 0)):
            c_s = f" (controls={int(probe_controls or 0)}, calls={int(probe_calls or 0)})" if (probe_controls is not None or probe_calls is not None) else ""
            parts.append(f"probe={probe_ms:.0f}ms{c_s}")
        _add("toggle", toggle_ms)
        _add("verify", verify_ms)
        _add("revert", revert_ms)
        _add("total", total_ms)
        if not parts:
            return "timing: unavailable"
        return "timing: " + " ".join(parts)
    except Exception:
        return "timing: unavailable"


def run_gui_demo(
    config: Settings,
    *,
    app_agent: AppAgent | None = None,
    backend: Any | None = None,
    consent_store: Any | None = None,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    mono_fn: Callable[[], float] | None = None,
    audit_log_path: Path | None = None,
    keys_only: bool = False,
    text_input_method: str | None = None,
    visual_input_fn: Callable[[str], str] | None = None,
    confirm_visual: bool = False,
) -> int:
    """Runs --gui-demo using real AppAgent.tools() open_app handler, GuiActionExecutor, and gui_gate."""
    import time as _time
    from loca.agents.gui_actions import GuiAction, GuiActionExecutor
    from loca.agents.gui_backend import GuiBackend
    from loca.utils.consent import ConsentStore

    emit = output_fn or print
    pauser = sleep_fn or _time.sleep
    clock = mono_fn or _time.monotonic
    store = consent_store if consent_store is not None else ConsentStore()

    ok_consent, consent_rc = ensure_gui_consent_cli(
        store,
        gui_actions_enabled=config.brain.gui_actions_enabled,
        input_fn=input_fn,
        output_fn=emit,
    )
    if not ok_consent:
        return consent_rc

    stop_flag = StopFlag()
    be = backend if backend is not None else GuiBackend(
        title_apps=config.brain.screen_title_apps,
        blocked_apps=config.brain.screen_blocked_apps,
    )
    executor = GuiActionExecutor(
        backend=be,
        gui_actions_enabled=config.brain.gui_actions_enabled,
        gui_input_mode=config.brain.gui_input_mode,
        consent_store=store,
        stop_flag=stop_flag,
        audit_log_path=audit_log_path,
        output_fn=emit,
        blocked_apps=config.brain.screen_blocked_apps,
    )
    agent = app_agent if app_agent is not None else AppAgent(settings=config, stop_flag=stop_flag)
    # Refuse if any Notepad window already exists before Step 1
    pre_notepad = [
        w for w in (be.list_windows() or [])
        if "notepad" in (w.process_name or "").lower()
    ]
    if pre_notepad and not getattr(be, "allow_existing_notepad_for_test", False):
        emit("Notepad already holds text: close it without saving and run the demo again")
        return 1

    open_tool = next(t for t in agent.tools() if t.name == "open_app")
    open_res = open_tool.handler(app="notepad")
    emit(f"Step 1 (open Notepad): {'PASS' if open_res.ok else 'FAIL'} - {open_res.message}")
    if not open_res.ok:
        return 1

    deadline = clock() + 5.0
    read_res = None
    while True:
        post_notepad = [w for w in (be.list_windows() or []) if "notepad" in (w.process_name or "").lower()]
        if len(post_notepad) > 1:
            emit("SKIPPED: more than one Notepad window detected; aborting demo.")
            return 1
        read_res = be.read_window("Notepad", goal="text editor")
        if read_res.ok:
            break
        if clock() >= deadline:
            emit("FAIL: Notepad window not found")
            return 1
        pauser(0.25)

    # Pick editor strictly: Edit or Document (never TitleBar), preferring class containing RichEdit or Edit
    candidates = [
        c for c in read_res.controls
        if c.control_type.lower() in ("edit", "document")
        and c.control_type.lower() != "titlebar"
        and c.ctrl_id is not None
    ]
    candidates.sort(
        key=lambda c: (
            1 if ("richedit" in (c.class_name or "").lower() or "edit" in (c.class_name or "").lower()) else 0,
            1 if c.control_type.lower() == "document" else 0,
        ),
        reverse=True,
    )
    edit_ctrl = candidates[0] if candidates else None
    if edit_ctrl is None or edit_ctrl.ctrl_id is None:
        emit("Step 2 (find edit control): FAIL - no edit/document control found")
        return 1
    win_obj = be.get_snapshot_window(read_res.snapshot_id) if hasattr(be, "get_snapshot_window") else None
    t_hwnd = int(getattr(win_obj, "hwnd", 0) or 0)
    t_pid = int(getattr(win_obj, "pid", 0) or 0)
    emit(f"Step 2 (observe Notepad): PASS - snapshot={read_res.snapshot_id} edit_id={edit_ctrl.ctrl_id} target_hwnd=0x{t_hwnd:x} target_pid={t_pid}")

    def _status_label(res: Any) -> str:
        if getattr(res, "reason", "") == "skipped_stopped":
            return "SKIPPED"
        if not res.ok or getattr(res, "verified", "failed") == "failed":
            return "FAIL"
        if getattr(res, "verified", "verified") == "unverified":
            return "UNVERIFIED"
        return "PASS"

    def _fmt_ids(res: Any) -> str:
        return (
            f"target_hwnd=0x{getattr(res, 'target_hwnd', t_hwnd):x} target_pid={getattr(res, 'target_pid', t_pid)} "
            f"fg_hwnd=0x{getattr(res, 'foreground_hwnd', 0):x} fg={getattr(res, 'foreground_process', '')}"
        )

    init_state = be.read_control_state(edit_ctrl.ctrl_id) if hasattr(be, "read_control_state") else {}
    if init_state.get("value_length", 0) > 0:
        emit("Notepad already holds text: close it without saving and run the demo again")
        return 1

    failed_any = False
    type_res = key_res = right_res = append_res = None
    executor.begin_request()
    try:
        use_method = str(text_input_method or getattr(config.brain, "gui_text_input_method", "auto") or "auto").strip().lower()
        type_res = executor.execute(
            GuiAction(
                kind="type_text",
                snapshot_id=read_res.snapshot_id,
                control_id=edit_ctrl.ctrl_id,
                text="LOCA gui demo",
                keys_only=keys_only,
                text_input_method=use_method,
            )
        )
        lbl3 = _status_label(type_res)
        emit(f"Step 3 (type_text): {lbl3} {_fmt_ids(type_res)} before={type_res.before} after={type_res.after} - {type_res.message}")
        if lbl3 == "FAIL":
            failed_any = True

        if failed_any:
            emit("Step 4 (press_key ctrl+a): SKIPPED (earlier step failed)")
            emit("Step 4b (press_key right): SKIPPED (earlier step failed)")
            emit("Step 5 (append ' 123'): SKIPPED (earlier step failed)")
        else:
            key_res = executor.execute(
                GuiAction(kind="press_key", snapshot_id=read_res.snapshot_id, control_id=edit_ctrl.ctrl_id, key="ctrl+a")
            )
            lbl4 = _status_label(key_res)
            emit(f"Step 4 (press_key ctrl+a): {lbl4} {_fmt_ids(key_res)} - {key_res.message}")
            if lbl4 == "FAIL":
                failed_any = True

        if not failed_any:
            right_res = executor.execute(
                GuiAction(kind="press_key", snapshot_id=read_res.snapshot_id, control_id=edit_ctrl.ctrl_id, key="right")
            )
            lbl4b = _status_label(right_res)
            if lbl4b == "FAIL" and hasattr(be, "bring_to_foreground") and t_hwnd:
                be.bring_to_foreground(t_hwnd)
                right_res = executor.execute(
                    GuiAction(kind="press_key", snapshot_id=read_res.snapshot_id, control_id=edit_ctrl.ctrl_id, key="right")
                )
                lbl4b = _status_label(right_res)
            emit(f"Step 4b (press_key right): {lbl4b} {_fmt_ids(right_res)} - {right_res.message}")
            if lbl4b == "FAIL":
                failed_any = True

        if not failed_any:
            append_res = executor.execute(
                GuiAction(
                    kind="type_text",
                    snapshot_id=read_res.snapshot_id,
                    control_id=edit_ctrl.ctrl_id,
                    text=" 123",
                    keys_only=keys_only,
                    text_input_method=use_method,
                )
            )
            lbl5 = _status_label(append_res)
            emit(f"Step 5 (append ' 123'): {lbl5} {_fmt_ids(append_res)} before={append_res.before} after={append_res.after} - {append_res.message}")
            if lbl5 == "FAIL":
                failed_any = True

        if hasattr(be, "read_control_lengths_diag"):
            ld = be.read_control_lengths_diag(edit_ctrl.ctrl_id)
            emit(
                f"Read-back lengths diag: value_len={ld.get('value_len')} (ok={ld.get('value_ok')}) "
                f"text_len={ld.get('text_len')} (ok={ld.get('text_ok')})"
            )
    finally:
        executor.end_request()

    if hasattr(be, "get_foreground_info"):
        _fh, fp, _ft, fb = be.get_foreground_info()
        emit(f"Foreground after demo: {fp} (blocked={fb})")

    emit("Notepad text is unsaved and can be discarded.")
    emit(_format_timing_line(
        enum_ms=float(getattr(be, "last_enum_ms", 0.0) or 0.0),
        nodes=int(getattr(be, "last_node_count", 0) or 0),
        probe_ms=float(getattr(be, "last_probe_ms", 0.0) or 0.0),
        probe_controls=int(getattr(be, "last_probe_controls", 0) or 0),
        probe_calls=int(getattr(be, "last_probe_calls", 0) or 0),
        omit_unmeasured=True,
    ))
    demo_ok = not failed_any
    if confirm_visual or visual_input_fn is not None:
        _v, v_rc = _prompt_visual_confirmation(
            "'LOCA gui demo 123'" if not keys_only else "'LOCA gui demo'",
            demo_passed=demo_ok,
            input_fn=visual_input_fn,
            output_fn=emit,
        )
        return v_rc if demo_ok else 1
    return 0 if demo_ok else 1


def run_gui_demo_toggle(
    toggle_name: str = "Night light",
    config: Settings | None = None,
    *,
    page: str = "display",
    sys_win_agent: Any | None = None,
    backend: Any | None = None,
    consent_store: Any | None = None,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    mono_fn: Callable[[], float] | None = None,
    audit_log_path: Path | None = None,
    visual_input_fn: Callable[[str], str] | None = None,
    confirm_visual: bool = False,
) -> int:
    """Dev command: opens Settings page (default 'display'), toggles named TogglePattern control, verifies flip, ALWAYS reverts in finally."""
    import time as _time
    from loca.agents.gui_actions import GuiAction, GuiActionExecutor
    from loca.agents.gui_backend import GuiBackend
    from loca.agents.gui_gate import normalize_control_name
    from loca.agents.system_windows import SystemWindowsAgent, validate_settings_slug
    from loca.utils.consent import ConsentStore

    emit = output_fn or print
    pauser = sleep_fn or _time.sleep
    clock = mono_fn or _time.monotonic
    store = consent_store if consent_store is not None else ConsentStore()
    cfg = config if config is not None else load_config()

    slug = str(page or "").strip()
    try:
        slug = validate_settings_slug(slug)
    except Exception:
        emit(f"FAIL: invalid --page slug '{slug}' (must match ^[a-z0-9]+(-[a-z0-9]+)*$, max 40 chars).")
        return 1

    ok_consent, consent_rc = ensure_gui_consent_cli(
        store,
        gui_actions_enabled=cfg.brain.gui_actions_enabled,
        input_fn=input_fn,
        output_fn=emit,
    )
    if not ok_consent:
        return consent_rc

    stop_flag = StopFlag()
    be = backend if backend is not None else GuiBackend(
        title_apps=cfg.brain.screen_title_apps,
        blocked_apps=cfg.brain.screen_blocked_apps,
    )
    executor = GuiActionExecutor(
        backend=be,
        gui_actions_enabled=cfg.brain.gui_actions_enabled,
        gui_input_mode=cfg.brain.gui_input_mode,
        consent_store=store,
        stop_flag=stop_flag,
        audit_log_path=audit_log_path,
        output_fn=emit,
        blocked_apps=cfg.brain.screen_blocked_apps,
    )
    t_total0 = _time.perf_counter()
    open_page_ms = 0.0
    find_win_ms = 0.0
    toggle_ms = 0.0
    verify_ms = 0.0
    revert_ms = 0.0

    win_agent = sys_win_agent if sys_win_agent is not None else SystemWindowsAgent()
    osp_tool = next(t for t in win_agent.tools() if t.name == "open_settings_page")
    t_op0 = _time.perf_counter()
    open_res = osp_tool.handler(page=slug)
    open_page_ms = (_time.perf_counter() - t_op0) * 1000.0
    emit(f"Step 1 (open {slug} settings): {'PASS' if open_res.ok else 'FAIL'} - {open_res.message}")
    if not open_res.ok:
        return 1

    start_t = clock()
    deadline = start_t + 15.0
    snap_id = 0
    selected_win: Any = None
    last_controls: list[Any] = []
    toggle_matches: list[Any] = []
    want_norm = normalize_control_name(toggle_name)
    polls = 0
    first_node_count: int | None = None
    last_node_count = 0
    win_diags: list[dict[str, Any]] = []
    considered_hwnds: set[int] = set()

    def _summarize_controls(w_obj: Any, ctrls: list[Any]) -> dict[str, Any]:
        from collections import Counter

        type_counts = Counter(str(getattr(c, "control_type", "") or "Unknown") for c in ctrls)
        name_hits = sum(1 for c in ctrls if want_norm and want_norm in normalize_control_name(c.name))
        tgl_hits = sum(
            1 for c in ctrls
            if "TogglePattern" in tuple(getattr(c, "patterns", ()) or ())
            or str(getattr(c, "toggle_state", "") or "").upper() in ("ON", "OFF")
        )
        return {
            "win": w_obj,
            "node_count": len(ctrls),
            "top_types": type_counts.most_common(6),
            "name_hits": name_hits,
            "tgl_hits": tgl_hits,
        }

    while True:
        polls += 1
        t_fw0 = _time.perf_counter()
        found_wins = be.find_app_windows("settings", max_results=3) if hasattr(be, "find_app_windows") else []
        find_win_ms += (_time.perf_counter() - t_fw0) * 1000.0
        chosen_win = None
        chosen_snap = 0
        chosen_ctrls: list[Any] = []
        poll_diags: list[dict[str, Any]] = []

        for w_info, raw_node in found_wins:
            w_hwnd = int(getattr(w_info, "hwnd", 0) or 0)
            considered_hwnds.add(w_hwnd)
            if hasattr(be, "snapshot_from_enumeration"):
                try:
                    s_id, ctrls = be.snapshot_from_enumeration(w_info, raw_node, light=True, match_name=want_norm)
                except TypeError:
                    s_id, ctrls = be.snapshot_from_enumeration(w_info, raw_node)
            else:
                rr = be.read_window("Settings", goal=toggle_name)
                s_id = rr.snapshot_id
                ctrls = list(tuple(getattr(rr, "all_controls", ()) or ()) or tuple(rr.controls or ()))
            d = _summarize_controls(w_info, ctrls)
            poll_diags.append(d)
            if chosen_win is None or (d["name_hits"] > 0 and not any(x.get("name_hits", 0) > 0 for x in poll_diags[:-1])):
                chosen_win = w_info
                chosen_snap = s_id
                chosen_ctrls = ctrls

        win_diags = poll_diags
        selected_win = chosen_win
        snap_id = chosen_snap
        last_controls = chosen_ctrls
        cur_node_count = len(chosen_ctrls)
        if first_node_count is None:
            first_node_count = cur_node_count
        last_node_count = cur_node_count

        if chosen_win is not None:
            # Light filter first: controls named as requested with ToggleSwitch class (or TogglePattern after lazy probe)
            found_now: list[Any] = []
            for c in chosen_ctrls:
                if c.ctrl_id is None:
                    continue
                if normalize_control_name(c.name) != want_norm:
                    continue
                st = be.read_control_state(c.ctrl_id) if hasattr(be, "read_control_state") else {}
                tstate = str(st.get("toggle_state") or "").upper()
                pats = tuple(st.get("patterns") or ())
                # Navigation controls (InvokePattern only, no TogglePattern) are NEVER selected
                has_toggle = ("TogglePattern" in pats) or (tstate in ("ON", "OFF") and pats != ("InvokePattern",))
                if has_toggle and tstate in ("ON", "OFF"):
                    found_now.append(c)
            if found_now:
                ts_only = [c for c in found_now if "toggleswitch" in (getattr(c, "class_name", "") or "").lower()]
                candidates = ts_only if len(ts_only) == 1 else found_now
                if len(candidates) == 1:
                    # Confirm chosen toggle's state with two consecutive reads 200 ms apart
                    cand = candidates[0]
                    st1 = be.read_control_state(cand.ctrl_id) if hasattr(be, "read_control_state") else {}
                    s1 = str(st1.get("toggle_state") or "").upper()
                    pauser(0.2)
                    st2 = be.read_control_state(cand.ctrl_id) if hasattr(be, "read_control_state") else {}
                    s2 = str(st2.get("toggle_state") or "").upper()
                    if s1 in ("ON", "OFF") and s1 == s2:
                        toggle_matches = candidates
                        break
                else:
                    toggle_matches = candidates
                    break
        if clock() >= deadline:
            break
        pauser(0.3)

    waited_s = max(0.0, clock() - start_t)
    emit(f"Step 2 (wait for Settings state): waited={waited_s:.2f}s polls={polls}")

    def _emit_diagnostics() -> None:
        lines: list[str] = ["DIAGNOSTICS:"]
        for d in win_diags[:3]:
            w = d["win"]
            t_str = w.title if getattr(w, "title_visible", False) else "(hidden)"
            types_s = ",".join(f"{k}:{v}" for k, v in d["top_types"]) or "none"
            lines.append(
                f"  win={w.process_name} hwnd=0x{int(getattr(w, 'hwnd', 0) or 0):x} pid={int(getattr(w, 'pid', 0) or 0)} "
                f"title={t_str!r} nodes={d['node_count']}"
            )
            lines.append(f"  types=[{types_s}] match_count={d['name_hits']} toggles={d['tgl_hits']}")
        lines.append(f"  polls={polls} first_nodes={first_node_count or 0} last_nodes={last_node_count}")
        dump_override = getattr(be, "dump_finder_override", None)
        dump_wins = dump_override("settings") if callable(dump_override) else (
            be.find_app_windows("settings", max_results=1) if hasattr(be, "find_app_windows") else []
        )
        if dump_wins:
            dw, dnode = dump_wins[0]
            dhwnd = int(getattr(dw, "hwnd", 0) or 0)
            if hasattr(be, "snapshot_from_enumeration"):
                _dsid, dctrls = be.snapshot_from_enumeration(dw, dnode)
            else:
                dctrls = last_controls
            dm_count = sum(1 for c in dctrls if want_norm and want_norm in normalize_control_name(c.name))
            lines.append(f"  dump-path check: hwnd=0x{dhwnd:x} match_count={dm_count}")
            if considered_hwnds and dhwnd not in considered_hwnds:
                lines.append("  WINDOW MISMATCH")
        else:
            lines.append("  dump-path check: no window found")
        for ln in lines[:20]:
            emit(ln)

    if selected_win is None:
        emit("FAIL: Settings window not found")
        _emit_diagnostics()
        return 1

    def _emit_candidates() -> None:
        want_c = normalize_control_name(toggle_name)
        matches = [c for c in last_controls if want_c and want_c in normalize_control_name(c.name)]
        emit("CANDIDATES:")
        if not matches:
            emit("  (none)")
            return
        for c in matches[:15]:
            st = be.read_control_state(c.ctrl_id) if (c.ctrl_id is not None and hasattr(be, "read_control_state")) else {}
            pats = ",".join(tuple(st.get("patterns") or getattr(c, "patterns", ()) or ())) or "none"
            raw_ts = st.get("toggle_state") if st.get("toggle_state") is not None else c.toggle_state
            tstate = str(raw_ts).upper() if raw_ts is not None else "none"
            aid_s = getattr(c, "automation_id", "") or "-"
            rect_s = str(getattr(c, "rect", None))
            emit(
                f"  id={c.ctrl_id} type={c.control_type} class={getattr(c, 'class_name', '') or '-'} "
                f"aid={aid_s} patterns=[{pats}] state={tstate} enabled={bool(c.enabled)} rect={rect_s}"
            )

    if len(toggle_matches) == 0:
        emit("FAIL: cannot read state")
        _emit_candidates()
        _emit_diagnostics()
        return 1
    if len(toggle_matches) > 1:
        emit(f"FAIL: ambiguous ({len(toggle_matches)} matching toggle controls for '{toggle_name}')")
        _emit_candidates()
        _emit_diagnostics()
        return 1
    toggle_ctrl = toggle_matches[0]

    before_state = str(toggle_ctrl.toggle_state).upper()
    emit(f"Step 3 (state before '{toggle_name}'): {before_state}")
    t_hwnd = int(getattr(selected_win, "hwnd", 0) or 0)
    t_pid = int(getattr(selected_win, "pid", 0) or 0)
    did_flip = False
    ok_demo = False
    ret_rc = 1
    executor.begin_request()
    try:
        t_tg0 = _time.perf_counter()
        try:
            r1 = executor.execute(
                GuiAction(kind="toggle", snapshot_id=snap_id, control_id=toggle_ctrl.ctrl_id)
            )
        except Exception as exc:
            toggle_ms = (_time.perf_counter() - t_tg0) * 1000.0
            did_flip = True
            emit(f"Step 4 (toggle): FAIL exception={type(exc).__name__}: {exc}")
            ret_rc = 1
            r1 = None
        if r1 is not None:
            toggle_ms = (_time.perf_counter() - t_tg0) * 1000.0

            path_used = "mouse" if r1.used_real_input else "pattern"
            t_vf0 = _time.perf_counter()
            poll_end = clock() + 2.0
            after_state = before_state
            while True:
                st = be.read_control_state(toggle_ctrl.ctrl_id) if hasattr(be, "read_control_state") else {}
                cur = str(st.get("toggle_state") or "").upper()
                if cur in ("ON", "OFF") and cur != before_state:
                    after_state = cur
                    did_flip = True
                    break
                if clock() >= poll_end:
                    after_state = cur or before_state
                    break
                pauser(0.2)
            verify_ms = (_time.perf_counter() - t_vf0) * 1000.0

            ok_demo = bool(r1.ok and did_flip)
            emit(
                f"Step 4 (toggle '{toggle_name}'): {'PASS' if ok_demo else 'FAIL'} decision={r1.decision} "
                f"path={path_used} before={before_state} after={after_state} target_hwnd=0x{t_hwnd:x} target_pid={t_pid}"
            )
            ret_rc = 0 if ok_demo else 1
    finally:
        if did_flip or not ok_demo:
            t_rv0 = _time.perf_counter()
            try:
                rev = executor.execute(
                    GuiAction(kind="toggle", snapshot_id=snap_id, control_id=toggle_ctrl.ctrl_id)
                )
                rev_st = be.read_control_state(toggle_ctrl.ctrl_id) if hasattr(be, "read_control_state") else {}
                final_state = str(rev_st.get("toggle_state") or "UNKNOWN").upper()
                rev_path = "mouse" if rev.used_real_input else "pattern"
                emit(
                    f"Step 5 (revert '{toggle_name}'): {'PASS' if final_state == before_state else 'FAIL'} "
                    f"decision={rev.decision} path={rev_path} final={final_state} target_hwnd=0x{t_hwnd:x} target_pid={t_pid}"
                )
            except Exception as rexc:
                emit(f"Step 5 (revert '{toggle_name}'): FAIL exception={type(rexc).__name__}: {rexc}")
            revert_ms = (_time.perf_counter() - t_rv0) * 1000.0
        executor.end_request()
    if confirm_visual or visual_input_fn is not None:
        _v, v_rc = _prompt_visual_confirmation(
            f"{toggle_name} switch is back in its original position ({before_state})",
            demo_passed=ok_demo,
            input_fn=visual_input_fn,
            output_fn=emit,
            timeout_seconds=60.0,
            prompt_override=f"Is the {toggle_name} switch back in its original position ({before_state})? (yes/no)> ",
            timeout_preserves_exit=True,
        )
        if ok_demo and v_rc != 0:
            emit("Visual confirmation disagreed with PASS verdict.")
            ret_rc = 1
    emit(_format_timing_line(
        open_page_ms=open_page_ms,
        find_window_ms=find_win_ms,
        enum_ms=float(getattr(be, "last_enum_ms", 0.0) or 0.0),
        nodes=int(getattr(be, "last_node_count", 0) or 0),
        probe_ms=float(getattr(be, "last_probe_ms", 0.0) or 0.0),
        probe_controls=int(getattr(be, "last_probe_controls", 0) or 0),
        probe_calls=int(getattr(be, "last_probe_calls", 0) or 0),
        toggle_ms=toggle_ms,
        verify_ms=verify_ms,
        revert_ms=revert_ms,
        total_ms=(_time.perf_counter() - t_total0) * 1000.0,
    ))
    return ret_rc


def run_settings_verify_demo(
    page_query: str,
    config: Settings,
    *,
    save_path: str | None = None,
    overwrite: bool = False,
    error_log_path: Path | None = None,
    sys_win_agent: Any | None = None,
    backend: Any | None = None,
    consent_store: Any | None = None,
    stop_flag: Any | None = None,
    output_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    mono_fn: Callable[[], float] | None = None,
    verify_fn: Callable[..., tuple[str, str]] | None = None,
) -> int:
    """Read-only diagnostic calling the shared verify_settings_page_heading() and printing timings/large texts."""
    import json as _json
    import time as _time
    from loca.agents.gui_backend import GuiBackend
    from loca.agents.system_windows import SystemWindowsAgent, verify_settings_page_heading
    from loca.core.settings_pages import accepted_leaf_names, resolve_settings_page
    from loca.utils.consent import ConsentStore

    emit = output_fn or print
    store = consent_store if consent_store is not None else ConsentStore()

    if not config.brain.screen_control_enabled:
        emit("Cannot run --settings-verify-demo: screen_reading_disabled")
        return 1
    if not store.has_screen_consent():
        emit("Cannot run --settings-verify-demo: no_screen_consent")
        return 1

    save_target: Path | None = None
    if save_path is not None and str(save_path).strip():
        proj_root = get_project_root().resolve()
        allowed_dir = (proj_root / "tests" / "fixtures" / "ui").resolve()
        cand = Path(save_path)
        resolved = cand.resolve() if cand.is_absolute() else (proj_root / cand).resolve()
        try:
            resolved.relative_to(allowed_dir)
        except ValueError:
            emit(f"Refused: --save path must be under tests\\fixtures\\ui\\ (got '{save_path}').")
            return 1
        if resolved.exists() and not overwrite:
            emit(f"Refused: '{resolved.name}' already exists; use --overwrite to replace it.")
            return 1
        save_target = resolved

    resolved_page = resolve_settings_page(page_query)
    if not resolved_page.ok or not resolved_page.slug or not resolved_page.title:
        emit(f"FAIL: {resolved_page.error or f'Could not resolve {page_query!r}'}")
        return 1

    be = backend if backend is not None else GuiBackend(
        title_apps=config.brain.screen_title_apps,
        blocked_apps=config.brain.screen_blocked_apps,
    )
    win_agent = sys_win_agent if sys_win_agent is not None else SystemWindowsAgent(
        screen_control_enabled=config.brain.screen_control_enabled,
        consent_store=store,
        gui_backend=None,  # launch only; diagnostic calls shared verify_fn below
    )
    osp_tool = next(t for t in win_agent.tools() if t.name == "open_settings_page")
    t_total0 = _time.perf_counter()
    t_op0 = _time.perf_counter()
    open_res = osp_tool.handler(page=resolved_page.slug)
    open_page_ms = (_time.perf_counter() - t_op0) * 1000.0
    if not open_res.ok:
        emit(f"RESULT: error:LaunchFailed - {open_res.message}")
        return 1

    last_fixture: list[dict[str, Any]] = []

    def _on_poll(info: dict[str, Any]) -> None:
        nonlocal last_fixture
        p_num = int(info.get("poll", 0))
        el_ms = float(info.get("elapsed_ms", 0.0))
        gap_ms = float(info.get("gap_ms", 0.0))
        find_s = "cached" if info.get("cached") else f"{float(info.get('find_ms', 0.0)):.0f}ms"
        enum_ms = float(info.get("enum_ms", 0.0))
        read_ms = float(info.get("read_ms", 0.0))
        if not info.get("window"):
            emit(
                f"poll {p_num} ({el_ms:.0f}ms, gap={gap_ms:.0f}ms, find={find_s}): "
                f"window=no nodes=0 why={info.get('why', '')}"
            )
            return
        band_items = list(info.get("band") or ())
        large_items = list(info.get("large_texts") or ())
        breadcrumb = list(info.get("breadcrumb") or ())
        leaf = str(info.get("leaf") or "")
        state = str(info.get("state") or "")
        median_h = float(info.get("median_height", 0.0))
        threshold = float(info.get("threshold", 0.0))
        accepted = bool(info.get("accepted", False))
        why = str(info.get("why") or "")
        reads_cnt = int(info.get("reads", 0))
        rr_tag = ", reread=yes" if info.get("reread") else ""
        emit(
            f"poll {p_num} ({el_ms:.0f}ms, gap={gap_ms:.0f}ms, find={find_s}, "
            f"enum={enum_ms:.0f}ms, read={read_ms:.0f}ms, reads={reads_cnt}{rr_tag}): "
            f"window=yes proc={info.get('proc', '')} nodes={int(info.get('nodes', 0))} state={state}"
        )
        emit(f"  median_h={median_h:.1f} threshold={threshold:.1f}")
        large_desc = ", ".join(
            f"{it['name']!r}(h={it['height']},t={it.get('top', 0)},aid={it.get('aid') or '-'},cls={it.get('class') or '-'})"
            for it in large_items
        ) or "(none)"
        emit(f"  large_texts: {large_desc}")
        band_desc = ", ".join(f"{b['name']!r}(h={b['height']})" for b in band_items) or "(empty)"
        emit(f"  band: {band_desc}")
        emit(f"  breadcrumb: {' > '.join(breadcrumb) if breadcrumb else '(empty)'}")
        emit(f"  leaf: {leaf!r}")
        emit(f"  decision: {'accepted' if accepted else 'not accepted'} ({why})")
        if save_target is not None and not info.get("reread"):
            seen_keys: set[tuple[str, tuple[int, ...]]] = set()
            saved: list[dict[str, Any]] = []
            for item in (*large_items, *band_items):
                rt = list(item["rect"]) if item.get("rect") else [0, 0, 0, 0]
                key = (str(item["name"]), tuple(rt))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                saved.append({
                    "id": len(saved),
                    "parent": None,
                    "type": "Text",
                    "name": item["name"],
                    "class": item.get("class") or "TextBlock",
                    "aid": item.get("aid") or "",
                    "patterns": [],
                    "state": None,
                    "rect": rt,
                    "enabled": True,
                })
            last_fixture = saved

    def _on_error(tb_text: str) -> None:
        emit("ERROR TRACEBACK:")
        for ln in tb_text.splitlines():
            emit(f"  {ln}")
        err_target = error_log_path if error_log_path is not None else (get_project_root() / "data" / "last_verify_error.txt")
        try:
            err_target.parent.mkdir(parents=True, exist_ok=True)
            err_target.write_text(tb_text + "\n", encoding="utf-8")
        except Exception:
            pass

    accepted = accepted_leaf_names(resolved_page.title, resolved_page.synonyms, resolved_page.landing)
    shared_verify = verify_fn or verify_settings_page_heading
    status, seen = shared_verify(
        resolved_page.title,
        accepted_leaves=accepted,
        screen_control_enabled=config.brain.screen_control_enabled,
        consent_store=store,
        gui_backend=be,
        stop_flag=stop_flag,
        sleep_fn=sleep_fn,
        mono_fn=mono_fn,
        poll_callback=_on_poll,
        error_callback=_on_error,
    )

    if save_target is not None:
        save_target.parent.mkdir(parents=True, exist_ok=True)
        save_target.write_text(_json.dumps(last_fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        emit(f"Saved fixture: {save_target} ({len(last_fixture)} nodes)")
        emit("Review the file before committing: it contains control names from your screen.")

    if status == "verified":
        result_str = "verified"
    elif status == "mismatch":
        result_str = f"the window shows '{seen}' instead"
    elif status == "stopped":
        result_str = "stopped"
    else:
        result_str = seen

    emit(f"RESULT: {result_str}")
    emit(_format_timing_line(
        open_page_ms=open_page_ms,
        enum_ms=float(getattr(be, "last_enum_ms", 0.0) or 0.0),
        nodes=int(getattr(be, "last_node_count", 0) or 0),
        total_ms=(_time.perf_counter() - t_total0) * 1000.0,
        omit_unmeasured=True,
    ))
    return 0 if status == "verified" else 1


def run_gui_dump_control(
    app_query: str,
    config: Settings,
    *,
    match: str = "",
    limit: int = 60,
    save_path: str | None = None,
    backend: Any | None = None,
    consent_store: Any | None = None,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
) -> int:
    """Read-only diagnostics listing UIA control metadata and pattern names (never text values)."""
    import threading
    from loca.agents.gui_backend import GuiBackend
    from loca.utils.consent import ConsentStore, SCREEN_CONSENT_TEXT

    emit = output_fn or print
    store = consent_store if consent_store is not None else ConsentStore()
    if not config.brain.screen_control_enabled:
        emit("Screen reading is off. Turn on screen_control_enabled in settings.")
        return 1
    if not store.has_screen_consent():
        emit(SCREEN_CONSENT_TEXT)
        reader = input_fn or input
        box: list[str] = []
        errs: list[BaseException] = []

        def _r() -> None:
            try:
                box.append(reader("confirm (yes/no)> "))
            except BaseException as exc:
                errs.append(exc)

        th = threading.Thread(target=_r, name="ScreenConsentInput", daemon=True)
        th.start()
        th.join(timeout=30.0)
        if th.is_alive() or errs or not box or str(box[0] or "").strip().lower() != "yes":
            emit("Screen reading consent not granted. Nothing was read.")
            return 1
        store.grant_screen_consent()
        emit("Screen reading consent granted.")

    be = backend if backend is not None else GuiBackend(
        title_apps=config.brain.screen_title_apps,
        blocked_apps=config.brain.screen_blocked_apps,
    )
    cap = max(1, min(150, int(limit or 60)))
    try:
        ok, lines = be.dump_app_controls(app_query, match=match, limit=cap, save_path=save_path)
    except TypeError:
        try:
            ok, lines = be.dump_app_controls(app_query, match=match, limit=cap)
        except TypeError:
            ok, lines = be.dump_app_controls(app_query)
    for ln in lines[: cap + 1]:
        emit(ln)
    emit(_format_timing_line(
        enum_ms=float(getattr(be, "last_enum_ms", 0.0) or 0.0),
        nodes=int(getattr(be, "last_node_count", 0) or 0),
        probe_ms=float(getattr(be, "last_probe_ms", 0.0) or 0.0),
        probe_controls=int(getattr(be, "last_probe_controls", 0) or 0),
        probe_calls=int(getattr(be, "last_probe_calls", 0) or 0),
    ))
    return 0 if ok else 1


def run_gui_dump_menu(
    folder_arg: str,
    config: Settings,
    *,
    backend: Any | None = None,
    consent_store: Any | None = None,
    open_folder_fn: Callable[[str], Any] | None = None,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    audit_log_path: Path | None = None,
    keys_only: bool = False,
) -> int:
    """Runs --gui-dump-menu using open_default, GuiActionExecutor, and gui_gate without clicking any menu item."""
    import time as _time
    from loca.agents.gui_actions import GuiAction, GuiActionExecutor
    from loca.agents.gui_backend import GuiBackend
    from loca.agents.gui_gate import classify, normalize_control_name
    from loca.agents.launcher import open_default
    from loca.utils.consent import ConsentStore

    emit = output_fn or print
    pauser = sleep_fn or _time.sleep
    store = consent_store if consent_store is not None else ConsentStore()

    ok_consent, consent_rc = ensure_gui_consent_cli(
        store,
        gui_actions_enabled=config.brain.gui_actions_enabled,
        input_fn=input_fn,
        output_fn=emit,
    )
    if not ok_consent:
        return consent_rc

    target_folder = Path(str(folder_arg)).expanduser()
    if not target_folder.is_absolute() or not target_folder.is_dir():
        emit(f"Refused: '{folder_arg}' is not an existing absolute folder path.")
        return 1

    stop_flag = StopFlag()
    be = backend if backend is not None else GuiBackend(
        title_apps=config.brain.screen_title_apps,
        blocked_apps=config.brain.screen_blocked_apps,
    )
    executor = GuiActionExecutor(
        backend=be,
        gui_actions_enabled=config.brain.gui_actions_enabled,
        gui_input_mode=config.brain.gui_input_mode,
        consent_store=store,
        stop_flag=stop_flag,
        audit_log_path=audit_log_path,
        output_fn=emit,
        blocked_apps=config.brain.screen_blocked_apps,
    )

    parent_dir = target_folder.parent
    opener = open_folder_fn or open_default
    opener(str(parent_dir))
    pauser(1.5)
    read_res = be.read_window(parent_dir.name, goal=target_folder.name)
    if not read_res.ok:
        emit(f"Could not read Explorer window: {read_res.error}")
        return 1
    item_ctrl = next(
        (c for c in read_res.controls if c.name.lower() == target_folder.name.lower() and c.ctrl_id is not None),
        None,
    )
    if item_ctrl is None:
        emit(f"Folder item '{target_folder.name}' not found in Explorer controls.")
        return 1
    rc_res = executor.execute(
        GuiAction(kind="right_click", snapshot_id=read_res.snapshot_id, control_id=item_ctrl.ctrl_id)
    )
    if not rc_res.ok:
        emit(f"Right-click failed: {rc_res.message}")
        return 1
    pauser(0.5)
    menu_read = be.read_window(parent_dir.name, goal="menu")
    emit(f"Context menu items for '{target_folder.name}':")
    win_info = be.get_snapshot_window(menu_read.snapshot_id)
    for c in menu_read.controls:
        if c.control_type.lower() == "menuitem":
            gd = classify(
                GuiAction(kind="click", snapshot_id=menu_read.snapshot_id, control_id=c.ctrl_id),
                c,
                win_info,
                blocked_apps=config.brain.screen_blocked_apps,
            )
            emit(f"  - {normalize_control_name(c.name)!r} [{c.control_type}] -> {gd.decision} ({gd.reason})")
    executor.execute(GuiAction(kind="press_key", snapshot_id=menu_read.snapshot_id, key="esc"))
    return 0


def _read_line_with_timeout(
    prompt: str,
    *,
    timeout_seconds: float = 30.0,
    input_fn: Callable[[str], str] | None = None,
) -> str:
    """Reads one line from stdin (or injectable input_fn) with a daemon-thread timeout (no msvcrt)."""
    import threading

    reader = input_fn or input
    result_box: list[str] = []
    err_box: list[BaseException] = []

    def _read() -> None:
        try:
            result_box.append(reader(prompt))
        except BaseException as exc:
            err_box.append(exc)

    th = threading.Thread(target=_read, name="AgentDemoInput", daemon=True)
    th.start()
    th.join(timeout=max(0.0, float(timeout_seconds)))
    if th.is_alive() or err_box or not result_box:
        return ""
    return str(result_box[0] or "")


def run_agent_stats(
    *,
    log_path: Path | None = None,
    output_fn: Callable[[str], None] | None = None,
) -> int:
    """Read-only summary from data/agent_log.jsonl including schema_version 1/2/3 & tier x verdict matrix."""
    import json as _json

    emit = output_fn or print
    target = Path(log_path) if log_path is not None else (get_project_root() / "data" / "agent_log.jsonl")
    if not target.exists():
        emit("no agent tasks yet")
        return 0
    rows: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = _json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except Exception:
            continue
    if not rows:
        emit("no agent tasks yet")
        return 0

    by_reason: dict[str, int] = {}
    tier_counts: dict[str, int] = {}
    tier_matrix: dict[str, dict[str, int]] = {}
    verdict_counts: dict[str, int] = {"yes": 0, "no": 0, "skip": 0}
    verified_cnt = 0
    not_verified_cnt = 0
    acted_cnt = 0
    false_verified = 0
    missed = 0
    unlabelled = 0
    v1_count = 0
    v2_calls = 0
    v2_tokens = 0
    v2_count = 0
    v3_calls = 0
    v3_tokens = 0
    v3_count = 0
    v3_fv = 0
    v3_missed = 0
    v4_count = 0
    by_model: dict[str, dict[str, int]] = {}

    for r in rows:
        sr = str(r.get("stop_reason") or "unknown")
        by_reason[sr] = by_reason.get(sr, 0) + 1
        st_str = str(r.get("status") or "")
        tier_str = str(r.get("tier") or "")
        steps_list = list(r.get("steps") or ())
        is_ver = ("verified" in st_str and "NOT VERIFIED" not in st_str) or sr == "verified_final" or any(bool(s.get("verified")) for s in steps_list if s.get("kind") in ("toggle", "click", "finish"))
        if is_ver:
            verified_cnt += 1
        else:
            not_verified_cnt += 1
        if r.get("acted"):
            acted_cnt += 1
        sv = int(r.get("schema_version", 1) or 1)
        m_name = str(r.get("model") or "unknown")
        if sv >= 2:
            mc_r = int(r.get("model_calls", 0) or 0)
            tk_r = int(r.get("estimated_tokens", 0) or 0)
            if sv == 2:
                v2_count += 1
                v2_calls += mc_r
                v2_tokens += tk_r
            elif sv == 3:
                v3_count += 1
                v3_calls += mc_r
                v3_tokens += tk_r
            elif sv >= 4:
                v4_count += 1
                bm = by_model.setdefault(m_name, {"tasks": 0, "fv": 0, "missed": 0})
                bm["tasks"] += 1
            t_key = tier_str or "none"
            tier_counts[t_key] = tier_counts.get(t_key, 0) + 1
            raw_vd = r.get("verdict")
            vd_col = str(raw_vd).lower() if raw_vd else "none"
            if vd_col not in ("yes", "no", "skip", "none"):
                vd_col = "skip"
            row_m = tier_matrix.setdefault(t_key, {"yes": 0, "no": 0, "skip": 0, "none": 0})
            row_m[vd_col] += 1
            vd = str(raw_vd or "skip").lower()
            if vd not in verdict_counts:
                vd = "skip"
            verdict_counts[vd] += 1
            if is_ver and vd == "no":
                false_verified += 1
                if sv == 3:
                    v3_fv += 1
                elif sv >= 4:
                    by_model.setdefault(m_name, {"tasks": 0, "fv": 0, "missed": 0})["fv"] += 1
            if (not is_ver) and vd == "yes":
                missed += 1
                if sv == 3:
                    v3_missed += 1
                elif sv >= 4:
                    by_model.setdefault(m_name, {"tasks": 0, "fv": 0, "missed": 0})["missed"] += 1
        else:
            v1_count += 1
            unlabelled += 1

    n = len(rows)
    emit(f"Agent tasks: {n} | acted={acted_cnt} | verified={verified_cnt} | not_verified={not_verified_cnt} | unlabelled={unlabelled}")
    emit(f"By schema: v1={v1_count} | v2={v2_count} | v3={v3_count} | v4={v4_count}")
    if v2_count:
        emit(f"v2 mean calls={v2_calls / v2_count:.2f} | v2 mean tokens={v2_tokens / v2_count:.1f}")
    else:
        emit("v2 mean calls=0.00 | v2 mean tokens=0.0")
    if v3_count:
        emit(f"v3 mean calls={v3_calls / v3_count:.2f} | v3 mean tokens={v3_tokens / v3_count:.1f}")
    else:
        emit("v3 mean calls=0.00 | v3 mean tokens=0.0")
    emit(
        f"Verdicts: yes={verdict_counts['yes']} no={verdict_counts['no']} skip={verdict_counts['skip']} "
        f"| FALSE-VERIFIED={false_verified} (v3={v3_fv}) | MISSED={missed} (v3={v3_missed})"
    )
    if by_model:
        emit("By model:")
        for mn in sorted(by_model):
            bm = by_model[mn]
            emit(f"  {mn}: tasks={bm['tasks']} FALSE-VERIFIED={bm['fv']} MISSED={bm['missed']}")
    if tier_counts:
        emit("By tier: " + ", ".join(f"{k}={v}" for k, v in sorted(tier_counts.items())))
    if tier_matrix:
        emit("Tier x verdict:")
        for tk in sorted(tier_matrix):
            rm = tier_matrix[tk]
            emit(f"  {tk}: yes={rm['yes']} no={rm['no']} skip={rm['skip']} none={rm['none']}")
    emit("By stop reason: " + ", ".join(f"{k}={v}" for k, v in sorted(by_reason.items())))
    emit("Last 10 tasks:")
    for r in rows[-10:]:
        ts = str(r.get("timestamp") or "")[:19]
        gl = int(r.get("goal_length", 0) or 0)
        sc = len(list(r.get("steps") or ()))
        mc = int(r.get("model_calls", 0) or 0)
        st = str(r.get("status") or r.get("stop_reason") or "")
        sv = int(r.get("schema_version", 1) or 1)
        vd_s = f" | verdict={r.get('verdict')}" if sv >= 2 else ""
        emit(f"  {ts} | goal_len={gl} | steps={sc} | calls={mc} | {st}{vd_s}")
    return 0


def run_agent_demo(
    goal: str,
    config: Settings,
    *,
    act: bool = False,
    print_prompt: bool = False,
    verbose: bool = False,
    max_steps: int = 6,
    backend: Any | None = None,
    executor: Any | None = None,
    provider: Any | None = None,
    quota_guard: Any | None = None,
    consent_store: Any | None = None,
    output_fn: Callable[[str], None] | None = None,
    input_fn: Callable[[str], str] | None = None,
    log_path: Path | None = None,
    error_log_path: Path | None = None,
) -> int:
    """Dev command: run the model-driven GUI task loop (dry run by default; --act executes; --print-prompt prints first request)."""
    from loca.agents.gui_actions import GuiActionExecutor
    from loca.agents.gui_backend import GuiBackend, extract_settings_title_row
    from loca.agents.system_windows import SystemWindowsAgent, _format_safe_traceback
    from loca.core.gui_loop import GUI_LOOP_SYSTEM_INSTRUCTION, build_observation, run_gui_loop, undo_last_task
    from loca.core.quota import build_provider_and_quota
    from loca.safety.stop import StopFlag
    from loca.utils.consent import ConsentStore

    emit = output_fn or print
    store = consent_store if consent_store is not None else ConsentStore()

    try:
        if not config.brain.screen_control_enabled:
            emit("Cannot run --agent-demo: screen_reading_disabled")
            return 1
        if not store.has_screen_consent():
            emit("Cannot run --agent-demo: no_screen_consent")
            return 1
        if act and not print_prompt:
            if not config.brain.gui_actions_enabled:
                emit("Cannot run --agent-demo --act: gui_actions_disabled")
                return 1
            if not store.has_gui_consent():
                ok_c, rc_c = ensure_gui_consent_cli(
                    store,
                    gui_actions_enabled=bool(config.brain.gui_actions_enabled),
                    input_fn=input_fn,
                    output_fn=emit,
                )
                if not ok_c:
                    return rc_c

        be = backend if backend is not None else GuiBackend(
            title_apps=config.brain.screen_title_apps,
            blocked_apps=config.brain.screen_blocked_apps,
        )

        # --print-prompt: build and print the FIRST request (window list only, NO controls/HEADING)
        if print_prompt:
            from loca.core.app_policy import can_list

            all_wins = list(be.list_windows() or ())
            allowed_wins = [w for w in all_wins if can_list(w.process_name)]
            if not allowed_wins:
                emit("WINDOWS: (none allowed — model would need to choose or open a window)")
                return 0
            obs_text, valid_ids = build_observation(
                goal, allowed_wins, (), selected_window_index=None, heading_leaf="", include_controls=False
            )
            user_prompt = f"GOAL: {goal}\nHISTORY:\n(none)\nOBSERVATION:\n{obs_text}"
            est_tokens = (len(GUI_LOOP_SYSTEM_INSTRUCTION) + len(user_prompt)) // 4
            emit("=== SYSTEM INSTRUCTION ===")
            emit(GUI_LOOP_SYSTEM_INSTRUCTION)
            emit("=== USER PROMPT ===")
            emit(user_prompt)
            emit(f"controls={len(valid_ids)} | estimated_tokens={est_tokens} | model_calls=0 | quota_reserved=0")
            return 0

        sf = StopFlag()
        ex = executor if executor is not None else GuiActionExecutor(
            be,
            gui_actions_enabled=bool(act and config.brain.gui_actions_enabled),
            gui_input_mode=config.brain.gui_input_mode,
            consent_store=store,
            stop_flag=sf,
            output_fn=emit,
            blocked_apps=config.brain.screen_blocked_apps,
        )

        # Always obtain default provider & quota limits through the shared factory (never hand-read config)
        prov = provider
        qg = quota_guard
        if prov is None or qg is None:
            try:
                fac_prov, fac_qg = build_provider_and_quota(config)
            except Exception as exc:
                emit(f"AI provider unavailable: {type(exc).__name__}")
                return 1
            if prov is None:
                prov = fac_prov
            if qg is None:
                qg = fac_qg
        if prov is None:
            emit("AI provider unavailable: no provider configured")
            return 1

        win_agent = SystemWindowsAgent(
            screen_control_enabled=config.brain.screen_control_enabled,
            consent_store=store,
            gui_backend=be,
            stop_flag=sf,
        )
        osp_handler = next(t for t in win_agent.tools() if t.name == "open_settings_page").handler

        def _confirm(prompt_text: str) -> str:
            emit(prompt_text)
            return _read_line_with_timeout("confirm (yes/no)> ", timeout_seconds=30.0, input_fn=input_fn) or ""

        res = run_gui_loop(
            goal,
            backend=be,
            executor=ex,
            provider=prov,
            quota_guard=qg,
            open_settings_fn=lambda page: osp_handler(page=page),
            stop_flag=sf,
            confirm_fn=_confirm,
            output_fn=emit,
            act=bool(act),
            verbose=bool(verbose),
            max_steps=max(1, int(max_steps)),
            log_path=log_path,
        )
        emit(f"STATUS: {res.status} ({res.stop_reason}) | calls={res.model_calls} | tokens={res.tokens_used}")
        if res.answer:
            emit(f"Model says: {res.answer}")
            emit(f"LOCA observed: {res.last_effect or 'no state-changing action performed'}")

        if act:
            v_raw = (_read_line_with_timeout("Did LOCA do what you wanted? (yes/no/skip)> ", timeout_seconds=30.0, input_fn=input_fn) or "").strip().lower()
            verdict = v_raw if v_raw in ("yes", "no") else "skip"
            res.verdict = verdict
            from loca.core.gui_loop import append_verdict_to_log

            append_verdict_to_log(
                Path(log_path) if log_path is not None else (get_project_root() / "data" / "agent_log.jsonl"),
                verdict,
            )

        if act and res.undo_stack:
            ans = (_read_line_with_timeout("Undo the last task? (yes/no)> ", timeout_seconds=30.0, input_fn=input_fn) or "").strip().lower()
            if ans == "yes":
                undo_last_task(res.undo_stack, ex, be, confirm_fn=_confirm, output_fn=emit)
        return 0 if (res.status.startswith("finished (verified") or res.status == "dry_run") else 1
    except Exception as exc:
        emit(f"agent demo error: {type(exc).__name__}")
        err_target = error_log_path if error_log_path is not None else (get_project_root() / "data" / "last_agent_error.txt")
        try:
            err_target.parent.mkdir(parents=True, exist_ok=True)
            err_target.write_text(_format_safe_traceback(exc) + "\n", encoding="utf-8")
        except Exception:
            pass
        return 1


def main(lock_path: Any | None = None) -> int:
    parser = argparse.ArgumentParser(description="LOCA - Local Operating & Computer Assistant")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run startup verification check and exit cleanly.",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Launch LOCA with system tray icon and compact window.",
    )
    parser.add_argument(
        "--tray-smoke",
        action="store_true",
        help="Build real tray icon and window, run for 3 seconds, destroy both, and exit cleanly.",
    )
    parser.add_argument(
        "--screen-smoke",
        action="store_true",
        help="Read visible window titles (allowed apps only) and Settings controls without network/model calls, then exit.",
    )
    parser.add_argument(
        "--screen-dump",
        type=str,
        default=None,
        metavar="GOAL",
        help="Print the exact compact Settings control list the model would receive for GOAL without model/network calls.",
    )
    parser.add_argument(
        "--save",
        nargs="?",
        const="__DEFAULT_SCREEN_SAVE__",
        default=None,
        metavar="PATH",
        help="With --screen-dump, save JSON dump. With --gui-dump-control, save fixture under tests\\fixtures\\ui\\.",
    )
    parser.add_argument(
        "--agent-demo",
        type=str,
        default=None,
        metavar="GOAL",
        help="Developer check: run the model-driven GUI loop for GOAL (dry run by default; add --act to execute).",
    )
    parser.add_argument(
        "--agent-stats",
        action="store_true",
        help="Show read-only summary statistics from data/agent_log.jsonl (no goal text).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="With --agent-demo, print each raw model reply truncated to 300 chars (never logged).",
    )
    parser.add_argument(
        "--print-prompt",
        action="store_true",
        help="With --agent-demo, print the first model request without calling the model, using quota, or acting.",
    )
    parser.add_argument(
        "--act",
        action="store_true",
        help="With --agent-demo, execute actions through the safety gate and consents (default is dry run).",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=6,
        help="With --agent-demo, maximum loop steps (default 6).",
    )
    parser.add_argument(
        "--gui-demo",
        action="store_true",
        help="Developer desktop check: open Notepad, type 'LOCA gui demo', verify value length, press ctrl+a (requires gui_actions_enabled + consent).",
    )
    parser.add_argument(
        "--keys-only",
        action="store_true",
        help="With --gui-demo, skip ValuePattern.SetValue and use the keys path from an empty Notepad.",
    )
    parser.add_argument(
        "--method",
        type=str,
        choices=("auto", "unicode", "vk"),
        default=None,
        help="With --gui-demo --keys-only, force text input method (auto, unicode, or vk).",
    )
    parser.add_argument(
        "--gui-demo-toggle",
        nargs="?",
        const="Night light",
        default=None,
        metavar="NAME",
        help="Developer desktop check: open Settings page (default: display), toggle NAME, verify flip, and revert (default: Night light).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow --settings-verify-demo --save to overwrite an existing fixture file.",
    )
    parser.add_argument(
        "--page",
        type=str,
        default="display",
        metavar="SLUG",
        help="With --gui-demo-toggle, ms-settings page slug to open (default: display).",
    )
    parser.add_argument(
        "--gui-dump-menu",
        default=None,
        metavar="FOLDER",
        help="Developer desktop check: open FOLDER's parent in Explorer, right-click it, list menu items with gate decisions, press Esc.",
    )
    parser.add_argument(
        "--settings-verify-demo",
        default=None,
        metavar="PAGE",
        help="Read-only diagnostic: open Settings PAGE, print top-220px heading candidates per poll, and report RESULT.",
    )
    parser.add_argument(
        "--gui-dump-control",
        default=None,
        metavar="APP",
        help="Read-only diagnostics: list control metadata and supported patterns for APP (never prints text values).",
    )
    parser.add_argument(
        "--match",
        type=str,
        default="",
        metavar="TEXT",
        help="With --gui-dump-control, filter controls matching TEXT (includes parent and direct children).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=60,
        metavar="N",
        help="With --gui-dump-control, max controls to print (default 60, max 150).",
    )
    args = parser.parse_args()

    instance_lock: SingleInstanceLock | None = None
    db: Database | None = None
    orchestrator: Orchestrator | None = None
    stop_flag: StopFlag | None = None
    tray: Any | None = None
    stopped_printed = False

    def _report_ctrl_c() -> None:
        nonlocal stopped_printed
        if not stopped_printed:
            stopped_printed = True
            print("\nLOCA stopped.")

    try:
        try:
            config = load_config()
            create_default_registry(config, StopFlag())
        except Exception as e:
            print(f"Configuration initialization error: {e}", file=sys.stderr)
            return 1

        logger = setup_logger("loca", settings=config)

        # Print Configuration Summary banner only for --check (verified by tests) and console mode
        if args.check or not (
            args.tray
            or args.tray_smoke
            or args.screen_smoke
            or args.screen_dump is not None
            or args.gui_demo
            or args.gui_dump_menu is not None
            or args.gui_dump_control is not None
        ):
            banner = [
                "=" * 50,
                f"  {config.app_name} - Local Operating & Computer Assistant",
                "=" * 50,
                f"Python Version : {sys.version.split()[0]}",
            ]
            for line in config.provider_status_lines():
                banner.append(line)
            banner.extend([
                "-" * 50,
                "Configuration Summary:",
                config.masked_summary(),
                "=" * 50,
            ])
            print("\n".join(banner))

        if args.check:
            logger.info("LOCA startup check completed successfully.")
            return 0

        if args.screen_smoke:
            from loca.agents.gui_backend import GuiBackend

            backend = GuiBackend(
                title_apps=config.brain.screen_title_apps,
                blocked_apps=config.brain.screen_blocked_apps,
            )
            wins = backend.list_windows()
            print(f"Visible windows: {len(wins)}")
            for w in wins[:5]:
                shown_title = w.title if w.title_visible else "(hidden)"
                print(f"  - {shown_title} [{w.process_name}, {w.window_class}]")
            settings_win = next((w for w in wins if w.title_visible and "settings" in w.title.lower()), None)
            if settings_win is not None:
                read_res = backend.read_window("Settings", goal="night light")
                if not read_res.ok:
                    print(f"Settings read: {read_res.error}")
                else:
                    print(
                        f"Settings controls: {len(read_res.controls)} of {read_res.total_named_controls} "
                        f"({len(read_res.formatted_text)} chars, partial={read_res.partial}, omitted={read_res.omitted_count})"
                    )
                    night_ctrls = [c for c in read_res.controls if "night" in c.name.lower()]
                    for c in night_ctrls:
                        print(f"  night control: [{c.control_type}] {c.name} enabled={c.enabled} toggle={c.toggle_state}")
                    if not night_ctrls:
                        print("  night control: not found in compact list")
            else:
                print("Settings window: not open or not visible")
            return 0

        if args.screen_dump is not None:
            from loca.agents.gui_backend import GuiBackend

            goal_text = str(args.screen_dump)
            backend = GuiBackend(
                title_apps=config.brain.screen_title_apps,
                blocked_apps=config.brain.screen_blocked_apps,
            )
            wins = backend.list_windows()
            win_records = []
            print(f"Visible windows: {len(wins)}")
            for w in wins:
                shown_title = w.title if w.title_visible else "(hidden)"
                print(f"  - {shown_title} [{w.process_name}, {w.window_class}]")
                win_records.append({
                    "title": shown_title,
                    "process_name": w.process_name,
                    "window_class": w.window_class,
                    "title_visible": bool(w.title_visible),
                })

            settings_win = next((w for w in wins if w.title_visible and "settings" in w.title.lower()), None)
            read_res = None
            if settings_win is not None:
                read_res = backend.read_window("Settings", goal=goal_text)
                if not read_res.ok:
                    print(f"Settings read: {read_res.error}")
                else:
                    print(read_res.formatted_text)
            else:
                print("Settings window: not open or not visible")

            if args.save:
                out_path = get_project_root() / "eval" / "fixtures" / "screen_settings_display.json"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "goal": goal_text,
                    "windows": win_records,
                    "settings_found": settings_win is not None,
                    "read_ok": bool(read_res and read_res.ok),
                    "error": read_res.error if (read_res and not read_res.ok) else None,
                    "total_named_controls": read_res.total_named_controls if (read_res and read_res.ok) else 0,
                    "omitted_count": read_res.omitted_count if (read_res and read_res.ok) else 0,
                    "goal_matched_count": read_res.goal_matched_count if (read_res and read_res.ok) else 0,
                    "partial": bool(read_res and read_res.partial),
                    "formatted_text": read_res.formatted_text if (read_res and read_res.ok) else "",
                    "controls": [
                        {
                            "id": c.ctrl_id,
                            "control_type": c.control_type,
                            "name": c.name,
                            "enabled": c.enabled,
                            "toggle_state": c.toggle_state,
                            "checked": c.checked,
                            "selected": c.selected,
                        }
                        for c in (read_res.controls if (read_res and read_res.ok) else ())
                    ],
                }
                out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                print(f"Saved screen dump to {out_path}")
            return 0

        if args.agent_stats:
            return run_agent_stats()

        if args.agent_demo is not None:
            return run_agent_demo(
                args.agent_demo,
                config,
                act=bool(args.act),
                print_prompt=bool(args.print_prompt),
                verbose=bool(args.verbose),
                max_steps=int(args.max_steps),
            )

        if args.gui_demo or args.gui_demo_toggle is not None or args.gui_dump_menu is not None or args.gui_dump_control is not None or args.settings_verify_demo is not None:
            if args.settings_verify_demo is not None:
                save_arg = args.save if (args.save and args.save != "__DEFAULT_SCREEN_SAVE__") else None
                return run_settings_verify_demo(args.settings_verify_demo, config, save_path=save_arg, overwrite=bool(args.overwrite))
            if args.gui_demo:
                return run_gui_demo(config, keys_only=args.keys_only, text_input_method=args.method, confirm_visual=True)
            if args.gui_demo_toggle is not None:
                return run_gui_demo_toggle(args.gui_demo_toggle, config, page=args.page, confirm_visual=True)
            if args.gui_dump_control is not None:
                save_arg = args.save if (args.save and args.save != "__DEFAULT_SCREEN_SAVE__") else None
                return run_gui_dump_control(args.gui_dump_control, config, match=args.match, limit=args.limit, save_path=save_arg)
            return run_gui_dump_menu(args.gui_dump_menu, config)

        instance_lock = SingleInstanceLock(lock_path=lock_path)
        if not instance_lock.acquire():
            print("LOCA is already running. Close the existing instance first.")
            return 0

        # Initialize SQLite history database only after acquiring single-instance lock
        try:
            db_path = get_project_root() / "data" / "loca.db"
            db = Database(db_path)
        except Exception as e:
            print(f"History is unavailable: {e}", file=sys.stderr)

        orchestrator, core_agent, console, stop_flag = build_app(
            settings=config,
            db=db,
        )
        if args.tray or args.tray_smoke:
            from loca.ui.tray import LocaTray
            from loca.ui.window import LocaWindow

            status_agent = SystemAgent(
                stop_flag=None,
                audio_backend=AudioBackend(),
                display_backend=DisplayBackend(),
            )
            window = LocaWindow(
                frontend=console,
                cached_online_fn=lambda: getattr(network_backend, "_cached_online", None),
                status_agent=status_agent,
                smoke_seconds=3.0 if args.tray_smoke else None,
            )
            console.output_fn = window.emit_output
            tray = LocaTray(
                on_open=window.request_open_from_tray,
                on_status=window.request_status_from_tray,
                on_stop=window.stop_current_action,
                on_quit=window.request_quit_from_tray,
            )
            window.tray_controller = tray
            window.start()
        else:
            console.start()
    except KeyboardInterrupt:
        if orchestrator is not None:
            try:
                if orchestrator.has_pending():
                    orchestrator.confirmations.cancel_pending()
                orchestrator.request_stop()
            except Exception:
                pass
        elif stop_flag is not None:
            try:
                stop_flag.request_stop()
            except Exception:
                pass
        _report_ctrl_c()
    finally:
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        _flush_logs()
        if db is not None:
            try:
                db.close()
            except Exception:
                pass
        if instance_lock is not None:
            instance_lock.release()

    return 0


if __name__ == "__main__":
    sys.exit(main())
