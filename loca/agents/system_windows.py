"""Windows tools and Settings pages agent for LOCA.

Registers 12 controlled tools that safely launch fixed Windows administrative
utilities and Settings pages using the immutable launcher table.
Built in Prompt 5C.
"""

import logging
from typing import Any, Callable

from loca.agents.gui_backend import extract_settings_title_row
from loca.agents.launcher import LaunchError, TARGETS, launch, launch_settings_uri, validate_settings_slug
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.settings_pages import _norm as _norm_page_text, accepted_leaf_names, resolve_settings_page

logger = logging.getLogger("loca")


def _extract_win_rect(raw_node: Any, gui_backend: Any) -> tuple[int, int, int, int] | None:
    fw_rect = getattr(gui_backend, "_fixture_window_rect", None)
    if isinstance(fw_rect, tuple) and len(fw_rect) == 4 and fw_rect[3] > fw_rect[1]:
        return fw_rect
    lw_rect = getattr(gui_backend, "last_window_rect", None)
    if isinstance(lw_rect, tuple) and len(lw_rect) == 4 and lw_rect[3] > lw_rect[1]:
        return lw_rect
    try:
        br = getattr(raw_node, "BoundingRectangle", None)
        if br is not None:
            rect = (int(br.left), int(br.top), int(br.right), int(br.bottom))
            if rect[3] > rect[1]:
                return rect
    except Exception:
        pass
    return None


def _format_safe_traceback(exc: BaseException) -> str:
    """Formats traceback as 'frame file:line function' lines (no local variables) plus exception type/message."""
    import traceback as _tb

    frames = _tb.extract_tb(exc.__traceback__)
    lines = [f"frame {f.filename}:{f.lineno} {f.name}" for f in frames]
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)


def verify_settings_page_heading(
    expected_title: str,
    *,
    accepted_leaves: set[str] | tuple[str, ...] | list[str] = (),
    screen_control_enabled: bool = False,
    consent_store: Any | None = None,
    gui_backend: Any | None = None,
    stop_flag: Any | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    mono_fn: Callable[[], float] | None = None,
    poll_callback: Callable[[dict[str, Any]], None] | None = None,
    error_callback: Callable[[str], None] | None = None,
) -> tuple[str, str]:
    """Single shared Settings page verification used by BOTH open_settings_page and --settings-verify-demo.

    Uses the DPI-independent title band (tallest top-25% Text controls, excluding empty/PUA/ChevronTextBlock).
    Only the LEAF (last breadcrumb item) is accepted; ancestors NEVER verify.
    First poll waits >= 300ms after launch; polls every 500ms up to 6s; requires 2 consecutive matching polls.
    Returns ("verified", leaf), ("mismatch", seen_leaf), ("stopped", msg), or ("unverified", reason_code).
    """
    import time as _time

    if not screen_control_enabled:
        return "unverified", "screen_reading_disabled"
    if gui_backend is None:
        return "unverified", "gui_backend_unavailable"
    has_consent = False
    try:
        has_consent = bool(consent_store is not None and consent_store.has_screen_consent())
    except Exception as exc:
        logger.warning("Settings consent check failed: %s: %s", type(exc).__name__, exc, exc_info=True)
        if error_callback is not None:
            error_callback(_format_safe_traceback(exc))
        return "unverified", f"error:{type(exc).__name__}"
    if not has_consent:
        return "unverified", "no_screen_consent"

    pauser = sleep_fn or _time.sleep
    clock = mono_fn or _time.monotonic
    accepted_norm = {_norm_page_text(x) for x in (accepted_leaves or (expected_title,)) if _norm_page_text(x)}
    if not accepted_norm:
        nt = _norm_page_text(expected_title)
        if nt:
            accepted_norm.add(nt)

    if stop_flag is not None and stop_flag.is_set():
        return "stopped", "Stopped by user."

    start_t = clock()
    deadline = start_t + 10.0
    pauser(0.3)

    cached_win: Any | None = None
    cached_node: Any | None = None
    last_poll_end_t = start_t
    last_leaf = ""
    last_leaf_norm = ""
    accepted_ctrl_ids: list[int] = []
    accepted_breadcrumb: list[str] = []
    consecutive_ok = 0
    accepted_ever = False
    leaf_flips = 0
    saw_window = False
    saw_title_row = False
    poll_idx = 0

    while True:
        if stop_flag is not None and stop_flag.is_set():
            return "stopped", "Stopped by user."
        poll_idx += 1
        poll_start_t = clock()
        elapsed_ms = (poll_start_t - start_t) * 1000.0
        gap_ms = (poll_start_t - last_poll_end_t) * 1000.0 if poll_idx > 1 else elapsed_ms
        try:
            # Use cached HWND/PID handle when still alive; re-find only if missing/invalid
            used_cache = False
            find_ms = 0.0
            if cached_win is not None and cached_node is not None:
                is_alive = (
                    bool(gui_backend.is_window_handle_alive(cached_win))
                    if hasattr(gui_backend, "is_window_handle_alive")
                    else False
                )
                if is_alive:
                    used_cache = True
                    wins = [(cached_win, cached_node)]
                else:
                    cached_win = None
                    cached_node = None
            if not used_cache:
                t_f0 = _time.perf_counter()
                wins = (
                    gui_backend.find_app_windows("settings", max_results=1)
                    if hasattr(gui_backend, "find_app_windows")
                    else []
                )
                find_ms = (_time.perf_counter() - t_f0) * 1000.0
                if wins:
                    cached_win, cached_node = wins[0]

            if not wins:
                if poll_callback is not None:
                    poll_callback({
                        "poll": poll_idx,
                        "elapsed_ms": elapsed_ms,
                        "gap_ms": gap_ms,
                        "find_ms": find_ms,
                        "cached": used_cache,
                        "enum_ms": 0.0,
                        "read_ms": 0.0,
                        "window": False,
                        "state": "no_window",
                        "median_height": 0.0,
                        "threshold": 0.0,
                        "large_texts": [],
                        "band": [],
                        "breadcrumb": [],
                        "leaf": "",
                        "accepted": False,
                        "why": "window_not_found",
                    })
            else:
                saw_window = True
                w_info, raw_node = wins[0]
                # Cheap confirming poll: re-read ONLY saved title-row elements first
                if consecutive_ok == 1 and accepted_ctrl_ids and hasattr(gui_backend, "reread_title_row_elements"):
                    t_rr0 = _time.perf_counter()
                    rr_ok, rr_names = gui_backend.reread_title_row_elements(accepted_ctrl_ids)
                    rr_ms = (_time.perf_counter() - t_rr0) * 1000.0
                    rr_reads = int(getattr(gui_backend, "last_read_count", 0) or 0)
                    if rr_ok and rr_names == accepted_breadcrumb and rr_names:
                        consecutive_ok = 2
                        if poll_callback is not None:
                            poll_callback({
                                "poll": poll_idx,
                                "elapsed_ms": elapsed_ms,
                                "gap_ms": gap_ms,
                                "find_ms": find_ms,
                                "cached": used_cache,
                                "enum_ms": 0.0,
                                "read_ms": rr_ms,
                                "reads": rr_reads,
                                "reread": True,
                                "window": True,
                                "state": "ready",
                                "proc": str(getattr(w_info, "process_name", "")),
                                "hwnd": int(getattr(w_info, "hwnd", 0) or 0),
                                "nodes": len(rr_names),
                                "median_height": 0.0,
                                "threshold": 0.0,
                                "large_texts": [],
                                "band": [],
                                "breadcrumb": list(rr_names),
                                "leaf": rr_names[-1],
                                "accepted": True,
                                "why": "accepted (confirm 2/2, fast re-read)",
                            })
                        return "verified", rr_names[-1]
                    # Element missing, stale, or renamed -> fall through to full poll
                    accepted_ctrl_ids = []
                    accepted_breadcrumb = []

                t_r0 = _time.perf_counter()
                try:
                    _sid, ctrls = gui_backend.snapshot_from_enumeration(
                        w_info, raw_node, light=True, match_name="", prune_top_ratio=0.35
                    )
                except TypeError:
                    try:
                        _sid, ctrls = gui_backend.snapshot_from_enumeration(w_info, raw_node, light=True, match_name="")
                    except TypeError:
                        _sid, ctrls = gui_backend.snapshot_from_enumeration(w_info, raw_node)
                read_ms = (_time.perf_counter() - t_r0) * 1000.0
                enum_ms = float(getattr(gui_backend, "last_enum_ms", 0.0) or 0.0)
                reads_cnt = int(getattr(gui_backend, "last_read_count", 0) or 0)
                win_rect = _extract_win_rect(raw_node, gui_backend)
                row_info = extract_settings_title_row(ctrls or (), window_rect=win_rect)
                state = str(row_info["state"])
                band = list(row_info["title_row"])
                breadcrumb = list(row_info["breadcrumb"])
                leaf = str(row_info["leaf"])
                large_texts = list(row_info["large_texts"])
                median_h = float(row_info["median_height"])
                threshold = float(row_info["threshold"])
                leaf_norm = _norm_page_text(leaf)
                is_accepted = False
                if state == "loading" or not leaf:
                    why = "loading (no large text yet)"
                    consecutive_ok = 0
                    accepted_ctrl_ids = []
                    accepted_breadcrumb = []
                else:
                    saw_title_row = True
                    if last_leaf_norm and leaf_norm != last_leaf_norm:
                        leaf_flips += 1
                    is_accepted = leaf_norm in accepted_norm
                    if is_accepted:
                        accepted_ever = True
                        if last_leaf_norm == leaf_norm:
                            consecutive_ok += 1
                            why = f"accepted (confirm {consecutive_ok}/2)"
                        else:
                            consecutive_ok = 1
                            accepted_ctrl_ids = [int(c.ctrl_id) for c in band if c.ctrl_id is not None]
                            accepted_breadcrumb = list(breadcrumb)
                            why = "accepted (confirm 1/2)"
                            # Guarantee up to 3 more seconds for the confirming poll even if budget used up
                            if deadline < clock() + 3.0:
                                deadline = clock() + 3.0
                    else:
                        consecutive_ok = 0
                        accepted_ctrl_ids = []
                        accepted_breadcrumb = []
                        if any(_norm_page_text(anc) in accepted_norm for anc in breadcrumb[:-1]):
                            why = "not accepted (ancestor breadcrumb only)"
                        else:
                            why = f"not accepted (leaf '{leaf}' != expected)"
                    last_leaf = leaf
                    last_leaf_norm = leaf_norm

                if poll_callback is not None:
                    band_items = [
                        {
                            "name": str(c.name).strip(),
                            "height": (int(c.rect[3]) - int(c.rect[1])) if c.rect is not None else 0,
                            "top": int(c.rect[1]) if c.rect is not None else 0,
                            "aid": str(getattr(c, "automation_id", "") or ""),
                            "class": str(getattr(c, "class_name", "") or ""),
                            "rect": c.rect,
                        }
                        for c in band
                    ]
                    large_items = [
                        {
                            "name": str(c.name).strip(),
                            "height": (int(c.rect[3]) - int(c.rect[1])) if c.rect is not None else 0,
                            "top": int(c.rect[1]) if c.rect is not None else 0,
                            "aid": str(getattr(c, "automation_id", "") or ""),
                            "class": str(getattr(c, "class_name", "") or ""),
                            "rect": c.rect,
                        }
                        for c in large_texts
                    ]
                    poll_callback({
                        "poll": poll_idx,
                        "elapsed_ms": elapsed_ms,
                        "gap_ms": gap_ms,
                        "find_ms": find_ms,
                        "cached": used_cache,
                        "enum_ms": enum_ms,
                        "read_ms": read_ms,
                        "reads": reads_cnt,
                        "reread": False,
                        "window": True,
                        "state": state,
                        "proc": str(getattr(w_info, "process_name", "")),
                        "hwnd": int(getattr(w_info, "hwnd", 0) or 0),
                        "nodes": int(getattr(gui_backend, "last_node_count", len(ctrls or ())) or 0),
                        "median_height": median_h,
                        "threshold": threshold,
                        "large_texts": large_items,
                        "band": band_items,
                        "breadcrumb": breadcrumb,
                        "leaf": leaf,
                        "accepted": is_accepted,
                        "why": why,
                    })

                if consecutive_ok >= 2:
                    return "verified", leaf
        except Exception as exc:
            logger.warning("Settings heading verification failed: %s: %s", type(exc).__name__, exc, exc_info=True)
            if error_callback is not None:
                error_callback(_format_safe_traceback(exc))
            return "unverified", f"error:{type(exc).__name__}"

        last_poll_end_t = clock()
        if last_poll_end_t >= deadline:
            break
        pauser(0.5)
        if accepted_ever and consecutive_ok == 1 and clock() > deadline:
            break

    if not saw_window:
        return "unverified", "window_not_found"
    if not saw_title_row:
        return "unverified", "heading_not_found"
    if leaf_flips >= 2:
        return "unverified", "unstable"
    if accepted_ever and consecutive_ok == 1:
        return "unverified", "unconfirmed_timeout"
    if last_leaf:
        return "mismatch", last_leaf
    return "unverified", "poll_timeout"

# Phrase templates for each of the 12 launcher targets
TARGET_PHRASES: dict[str, tuple[str, ...]] = {
    "task_manager": (
        "open task manager",
        "open the task manager",
        "show task manager",
        "launch task manager",
    ),
    "device_manager": (
        "open device manager",
        "open the device manager",
        "show device manager",
    ),
    "control_panel": (
        "open control panel",
        "open the control panel",
        "show control panel",
    ),
    "services": (
        "open services",
        "open the services window",
        "show services",
    ),
    "system_properties": (
        "open system properties",
        "show system properties",
    ),
    "environment_variables": (
        "open environment variables",
        "edit environment variables",
        "show environment variables",
    ),
    "wifi_settings": (
        "open wifi settings",
        "open wi fi settings",
        "open network settings",
    ),
    "bluetooth_settings": (
        "open bluetooth settings",
        "show bluetooth settings",
    ),
    "display_settings": (
        "open display settings",
        "show display settings",
    ),
    "sound_settings": (
        "open sound settings",
        "show sound settings",
    ),
    "apps_settings": (
        "open apps settings",
        "open installed apps",
    ),
    "windows_update": (
        "open windows update",
        "open update settings",
    ),
}


class SystemWindowsAgent(Agent):
    """Agent providing controlled access to fixed Windows utility and settings windows."""

    def __init__(
        self,
        launcher_fn: Callable[..., Any] | None = None,
        settings_uri_launcher_fn: Callable[..., Any] | None = None,
        quota_guard: Any | None = None,
        quota_guard_fn: Callable[[], Any] | None = None,
        screen_control_enabled: bool = False,
        consent_store: Any | None = None,
        gui_backend: Any | None = None,
        stop_flag: Any | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        mono_fn: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            name="system_windows",
            description="Windows utility windows and Settings pages launcher agent.",
        )
        self._launcher = launcher_fn or launch
        self._settings_uri_launcher = settings_uri_launcher_fn or launch_settings_uri
        self._quota_guard = quota_guard
        self._quota_guard_fn = quota_guard_fn
        self._screen_control_enabled = bool(screen_control_enabled)
        self._consent_store = consent_store
        self._gui_backend = gui_backend
        self._stop_flag = stop_flag
        self._sleep_fn = sleep_fn
        self._mono_fn = mono_fn

    def _get_quota_guard(self) -> Any | None:
        if self._quota_guard is not None:
            return self._quota_guard
        if callable(self._quota_guard_fn):
            return self._quota_guard_fn()
        return None

    def _verify_settings_heading(
        self,
        expected_title: str,
        *,
        accepted_leaves: set[str] | tuple[str, ...] | list[str] = (),
        poll_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[str, str]:
        """Delegates directly to the single shared verify_settings_page_heading function."""
        return verify_settings_page_heading(
            expected_title,
            accepted_leaves=accepted_leaves or (expected_title,),
            screen_control_enabled=self._screen_control_enabled,
            consent_store=self._consent_store,
            gui_backend=self._gui_backend,
            stop_flag=self._stop_flag,
            sleep_fn=self._sleep_fn,
            mono_fn=self._mono_fn,
            poll_callback=poll_callback,
        )

    def tools(self) -> list[ToolSpec]:
        """Generates the 12 fixed launcher tools in a loop from TARGETS."""
        specs: list[ToolSpec] = []

        for target in TARGETS:
            target_id = target.id
            display_name = target.display_name
            tool_name = f"open_{target_id}"
            phrases = TARGET_PHRASES.get(target_id, ())

            def make_handler(tid: str, dname: str):
                def handler(**kwargs: Any) -> Result:
                    try:
                        self._launcher(tid)
                        if tid in ("device_manager", "services"):
                            msg = f"Opening {dname}. Windows may ask for your permission. (needs verification on your device)."
                        else:
                            msg = f"Opening {dname} (needs verification on your device)."
                        return Result(
                            ok=True,
                            message=msg,
                            needs_device_check=True,
                            tool=f"open_{tid}",
                        )
                    except LaunchError as e:
                        return Result(ok=False, message=str(e), tool=f"open_{tid}")
                    except Exception as e:
                        return Result(ok=False, message=f"Launch failed: {e}", tool=f"open_{tid}")

                return handler

            specs.append(
                ToolSpec(
                    name=tool_name,
                    description=f"Opens the Windows {display_name} window or settings page.",
                    level=Level.CONTROLLED,
                    handler=make_handler(target_id, display_name),
                    agent=self.name,
                    params=(),
                    needs_admin=False,
                    phrases=phrases,
                )
            )

        def _open_settings_page(page: str) -> Result:
            try:
                res = resolve_settings_page(page)
                if not res.ok or not res.slug or not res.title:
                    return Result(ok=False, message=res.error or f"Could not find Settings page '{page}'.", tool="open_settings_page")
                clean_slug = validate_settings_slug(res.slug)
                self._settings_uri_launcher(clean_slug)
                accepted = accepted_leaf_names(res.title, res.synonyms, res.landing)
                status, seen = self._verify_settings_heading(res.title, accepted_leaves=accepted)
                if status == "stopped":
                    return Result(
                        ok=False,
                        message="Stopped by user.",
                        verified=False,
                        needs_device_check=False,
                        tool="open_settings_page",
                        data={"slug": clean_slug, "title": res.title, "verified": False, "reason": "stopped"},
                    )
                if status == "verified":
                    return Result(
                        ok=True,
                        message=f"Opened '{res.title}' settings (verified)",
                        verified=True,
                        needs_device_check=False,
                        tool="open_settings_page",
                        data={"slug": clean_slug, "title": res.title, "verified": True},
                    )
                if status == "mismatch":
                    return Result(
                        ok=True,
                        message=f"Requested '{res.title}' settings; the window shows '{seen}' instead",
                        verified=False,
                        needs_device_check=True,
                        tool="open_settings_page",
                        data={"slug": clean_slug, "title": res.title, "seen": seen, "verified": False},
                    )
                if seen == "unconfirmed_timeout":
                    return Result(
                        ok=True,
                        message=f"Requested '{res.title}' settings; the page appeared but could not be confirmed in time",
                        verified=False,
                        needs_device_check=True,
                        tool="open_settings_page",
                        data={"slug": clean_slug, "title": res.title, "verified": False, "reason": seen},
                    )
                return Result(
                    ok=True,
                    message=f"Requested '{res.title}' settings (could not verify: {seen})",
                    verified=False,
                    needs_device_check=True,
                    tool="open_settings_page",
                    data={"slug": clean_slug, "title": res.title, "verified": False, "reason": seen},
                )
            except LaunchError as e:
                return Result(ok=False, message=str(e), tool="open_settings_page")
            except Exception as e:
                return Result(ok=False, message=f"Launch failed: {e}", tool="open_settings_page")

        specs.append(
            ToolSpec(
                name="open_settings_page",
                description=(
                    "Opens a Windows Settings page by name or slug (for example 'date and time', 'accounts', 'bluetooth', 'night light')."
                ),
                level=Level.SAFE,
                handler=_open_settings_page,
                agent=self.name,
                params=(
                    ParamSpec(
                        name="page",
                        type="str",
                        description="a Windows Settings page name or slug, for example 'date and time', 'accounts', 'bluetooth', 'night light'",
                        required=True,
                        maximum=60,
                    ),
                ),
                needs_admin=False,
                phrases=(),
            )
        )

        def _ai_usage() -> Result:
            qg = self._get_quota_guard()
            if qg is None:
                return Result(ok=False, message="AI quota tracker is unavailable.", tool="ai_usage")
            st = qg.get_status()
            wait_s = int(qg.get_minute_wait_seconds()) if hasattr(qg, "get_minute_wait_seconds") else 0
            all_models = qg.get_all_model_statuses() if hasattr(qg, "get_all_model_statuses") else [st]
            data = {
                "calls_minute": int(st["calls_minute"]),
                "max_calls_minute": int(st["max_calls_minute"]),
                "tokens_minute": int(st["tokens_minute"]),
                "max_tokens_minute": int(st["max_tokens_minute"]),
                "calls_today": int(st["calls_today"]),
                "max_calls_today": int(st["max_calls_today"]),
                "tokens_today": int(st["tokens_today"]),
                "max_tokens_today": int(st["max_tokens_today"]),
                "minute_wait_seconds": wait_s,
                "models": all_models,
            }
            lines: list[str] = []
            for ms in all_models:
                m_lbl = str(ms.get("model") or "default")
                line = (
                    f"{m_lbl}: {ms['calls_minute']}/{ms['max_calls_minute']} calls and "
                    f"{ms['tokens_minute']}/{ms['max_tokens_minute']} tokens/min; "
                    f"{ms['calls_today']}/{ms['max_calls_today']} calls and "
                    f"{ms['tokens_today']}/{ms['max_tokens_today']} tokens today"
                )
                rem_req = ms.get("provider_remaining_requests")
                if rem_req is not None:
                    as_of = ms.get("provider_as_of") or "unknown"
                    rst = ms.get("provider_reset_requests") or "unknown"
                    line += f" | Groq reports: {rem_req} requests left (as of {as_of}, reset: {rst})"
                else:
                    line += " | reset: unknown"
                lines.append(line)
            msg = "AI usage (minute window frees in " + f"{wait_s}s):\n" + "\n".join(lines)
            return Result(ok=True, message=msg, data=data, verified=True, tool="ai_usage")

        specs.append(
            ToolSpec(
                name="ai_usage",
                description="report how much of the AI call/token budget was used (minute and today)",
                level=Level.SAFE,
                handler=_ai_usage,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(),
            )
        )

        return specs
