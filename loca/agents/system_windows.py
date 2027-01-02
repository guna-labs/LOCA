"""Windows tools and Settings pages agent for LOCA.

Registers 12 controlled tools that safely launch fixed Windows administrative
utilities and Settings pages using the immutable launcher table.
Built in Prompt 5C.
"""

import logging
from typing import Any, Callable

from loca.agents.launcher import LaunchError, TARGETS, launch, launch_settings_uri, validate_settings_slug
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.settings_pages import _norm as _norm_page_text, resolve_settings_page

logger = logging.getLogger("loca")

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
        self._sleep_fn = sleep_fn
        self._mono_fn = mono_fn

    def _get_quota_guard(self) -> Any | None:
        if self._quota_guard is not None:
            return self._quota_guard
        if callable(self._quota_guard_fn):
            return self._quota_guard_fn()
        return None

    def _verify_settings_heading(self, expected_title: str) -> tuple[str, str]:
        """Polls up to 6s with light enumeration to verify the Settings page heading/breadcrumb.

        Returns ("verified", heading), ("mismatch", seen_heading), or ("unverified", reason_code).
        """
        import time as _time

        if not self._screen_control_enabled:
            return "unverified", "screen_reading_disabled"
        if self._gui_backend is None:
            return "unverified", "gui_backend_unavailable"
        has_consent = False
        try:
            has_consent = bool(self._consent_store is not None and self._consent_store.has_screen_consent())
        except Exception as exc:
            logger.debug("Settings consent check failed", exc_info=True)
            return "unverified", f"error:{type(exc).__name__}"
        if not has_consent:
            return "unverified", "no_screen_consent"

        pauser = self._sleep_fn or _time.sleep
        clock = self._mono_fn or _time.monotonic
        want = _norm_page_text(expected_title)
        deadline = clock() + 6.0
        last_seen = ""
        saw_window = False
        saw_headings = False
        while True:
            try:
                wins = self._gui_backend.find_app_windows("settings", max_results=1) if hasattr(self._gui_backend, "find_app_windows") else []
                if wins:
                    saw_window = True
                    w_info, raw_node = wins[0]
                    try:
                        _sid, ctrls = self._gui_backend.snapshot_from_enumeration(w_info, raw_node, light=True, match_name="")
                    except TypeError:
                        _sid, ctrls = self._gui_backend.snapshot_from_enumeration(w_info, raw_node)
                    headings = [
                        str(getattr(c, "name", "") or "").strip()
                        for c in (ctrls or ())
                        if str(getattr(c, "control_type", "") or "").lower() in ("text", "heading", "listitem")
                        and str(getattr(c, "name", "") or "").strip()
                    ]
                    for h in headings:
                        if _norm_page_text(h) == want:
                            return "verified", h
                    if headings:
                        saw_headings = True
                        last_seen = headings[-1]
            except Exception as exc:
                logger.debug("Settings heading verification failed", exc_info=True)
                return "unverified", f"error:{type(exc).__name__}"
            if clock() >= deadline:
                break
            pauser(0.3)
        if last_seen:
            return "mismatch", last_seen
        if not saw_window:
            return "unverified", "window_not_found"
        if not saw_headings:
            return "unverified", "heading_not_found"
        return "unverified", "poll_timeout"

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
                status, seen = self._verify_settings_heading(res.title)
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
            }
            msg = (
                f"AI usage: {data['calls_minute']}/{data['max_calls_minute']} calls and "
                f"{data['tokens_minute']}/{data['max_tokens_minute']} tokens in the last minute; "
                f"{data['calls_today']}/{data['max_calls_today']} calls and "
                f"{data['tokens_today']}/{data['max_tokens_today']} tokens today; "
                f"minute window frees in {wait_s}s."
            )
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
