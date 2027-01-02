"""GUI action dataclass, executor, verification, and audit log (Prompt 16A).

Every GUI action in LOCA MUST go through GuiActionExecutor.execute().
Pure orchestration layer with no direct desktop, native, or process APIs.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable

from loca.agents.gui_gate import ALLOW, ASK, LOG, REFUSE, classify, normalize_control_name
from loca.safety.stop import StopFlag
from loca.utils.consent import ConsentStore, GUI_CONSENT_TEXT

ACTION_KINDS: frozenset[str] = frozenset({
    "click",
    "double_click",
    "right_click",
    "hover",
    "toggle",
    "set_value",
    "type_text",
    "press_key",
    "scroll",
    "wait",
})

REAL_INPUT_BANNER = "LOCA is controlling the mouse and keyboard. Press Esc to stop."
GUI_DISABLED_MESSAGE = "GUI actions are off. Turn on gui_actions_enabled in settings."
MAX_WAIT_SECONDS = 3.0


def _default_audit_log_path() -> Path:
    root = Path(__file__).resolve().parent.parent.parent
    return root / "data" / "gui_log.jsonl"


@dataclass(frozen=True)
class GuiAction:
    kind: str
    snapshot_id: int
    control_id: int | None = None
    text: str = ""
    key: str = ""
    scroll_amount: int = 3
    wait_seconds: float = 0.0
    replace: bool = False
    keys_only: bool = False
    text_input_method: str = "auto"


@dataclass(frozen=True)
class GuiActionResult:
    ok: bool
    decision: str
    reason: str
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    windows_appeared: tuple[str, ...] = ()
    windows_disappeared: tuple[str, ...] = ()
    used_real_input: bool = False
    message: str = ""
    verified: str = "verified"  # "verified" | "failed" | "unverified"
    foreground_process: str = ""
    foreground_hwnd: int = 0
    target_hwnd: int = 0
    target_pid: int = 0
    ms: float = 0.0
    enum_ms: float = 0.0


class GuiActionExecutor:
    """Single gated executor for all GUI actions with stale-id checks, Esc stop, verify & audit log."""

    def __init__(
        self,
        backend: Any,
        *,
        gui_actions_enabled: bool = False,
        gui_input_mode: str = "auto",
        consent_store: ConsentStore | None = None,
        stop_flag: StopFlag | None = None,
        audit_log_path: Path | None = None,
        output_fn: Callable[[str], None] | None = None,
        blocked_apps: tuple[str, ...] | None = None,
    ):
        self.backend = backend
        self.gui_actions_enabled = bool(gui_actions_enabled)
        self.gui_input_mode = "mouse" if gui_input_mode == "mouse" else "auto"
        self.consent_store = consent_store if consent_store is not None else ConsentStore()
        self.stop_flag = stop_flag if stop_flag is not None else StopFlag()
        self.audit_log_path = Path(audit_log_path) if audit_log_path is not None else _default_audit_log_path()
        self.output_fn = output_fn or print
        self.blocked_apps = blocked_apps
        self._real_input_banner_shown = False
        self._request_stopped = False

    def begin_request(self) -> None:
        """Starts a new GUI action request, clearing the Esc/stop latch and real-input banner."""
        self._request_stopped = False
        self._real_input_banner_shown = False

    def end_request(self) -> None:
        """Ends the current GUI action request."""
        self._real_input_banner_shown = False

    def reset_request_banner(self) -> None:
        self._real_input_banner_shown = False

    def _emit(self, line: str) -> None:
        try:
            self.output_fn(line)
        except Exception:
            pass

    def _get_fg_info(self) -> tuple[int, str]:
        if hasattr(self.backend, "get_foreground_info"):
            try:
                hwnd, proc, _t, _b = self.backend.get_foreground_info()
                return int(hwnd or 0), str(proc or "")
            except Exception:
                return 0, ""
        return 0, ""

    def _get_fg_proc(self) -> str:
        return self._get_fg_info()[1]

    def _write_audit(
        self,
        *,
        action: GuiAction,
        control: Any,
        decision: str,
        reason: str,
        ok: bool,
        before: dict[str, Any],
        after: dict[str, Any],
        foreground_process: str = "",
        foreground_hwnd: int = 0,
        target_hwnd: int = 0,
        target_pid: int = 0,
        action_ms: float = 0.0,
        enum_ms: float = 0.0,
    ) -> None:
        """Appends one JSONL audit line without EVER logging typed text (only length)."""
        try:
            ctype = str(getattr(control, "control_type", "") or "") if control is not None else ""
            cname = normalize_control_name(str(getattr(control, "name", "") or "")) if control is not None else ""
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "action": action.kind,
                "control_type": ctype,
                "control_name": cname,
                "snapshot_id": action.snapshot_id,
                "decision": decision,
                "reason": reason,
                "ok": bool(ok),
                "before": before,
                "after": after,
                "text_length": len(action.text) if action.kind in ("type_text", "set_value") else 0,
                "foreground_process": foreground_process,
                "foreground_hwnd": int(foreground_hwnd or 0),
                "target_hwnd": int(target_hwnd or 0),
                "target_pid": int(target_pid or 0),
                "ms": round(float(action_ms or 0.0), 1),
                "enum_ms": round(float(enum_ms or 0.0), 1),
            }
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            # Audit logging must never raise into the caller.
            pass

    def _check_stop(self) -> str | None:
        if self._request_stopped:
            return "SKIPPED (stopped by user)"
        if self.stop_flag.is_set():
            self._request_stopped = True
            return "SKIPPED (stopped by user)"
        try:
            if self.backend.is_esc_pressed():
                self._request_stopped = True
                return "SKIPPED (stopped by user)"
        except Exception:
            pass
        return None

    def _snapshot_allowed_titles(self) -> set[str]:
        try:
            wins = self.backend.list_windows() or []
        except Exception:
            return set()
        return {
            str(w.title)
            for w in wins
            if getattr(w, "title_visible", True) and str(getattr(w, "title", "") or "").strip()
        }

    def execute(
        self,
        action: GuiAction,
        *,
        confirm_fn: Callable[[str], str] | None = None,
        heading: str = "",
        is_undo: bool = False,
        confirm_extra: str = "",
    ) -> GuiActionResult:
        """Runs a single GUI action strictly through enabled/consent -> stale -> stop -> gate -> execute -> verify -> audit."""
        import time as _time
        try:
            _t_act0 = _time.perf_counter()
        except Exception:
            _t_act0 = 0.0
        if action.kind not in ACTION_KINDS:
            return GuiActionResult(ok=False, decision=REFUSE, reason=f"Unknown action kind '{action.kind}'.", message=f"Refused unknown action '{action.kind}'.")

        if action.replace:
            return GuiActionResult(ok=False, decision=REFUSE, reason="replace_not_supported", verified="failed", message="replace is not supported")

        # 1. Enabled + consent check
        if not self.gui_actions_enabled:
            return GuiActionResult(ok=False, decision=REFUSE, reason="GUI actions disabled.", message=GUI_DISABLED_MESSAGE)
        if not self.consent_store.has_gui_consent():
            return GuiActionResult(ok=False, decision=REFUSE, reason="GUI consent missing.", message=GUI_CONSENT_TEXT)

        # 2. Stale snapshot check
        current_snap = getattr(self.backend, "current_snapshot_id", 0)
        if action.snapshot_id != current_snap:
            res = GuiActionResult(
                ok=False,
                decision=REFUSE,
                reason="stale",
                message=f"Refused stale action (snapshot {action.snapshot_id} != current {current_snap}).",
            )
            self._write_audit(action=action, control=None, decision=REFUSE, reason="stale", ok=False, before={}, after={})
            return res

        # 3. Stop / Esc check before doing anything
        stop_msg = self._check_stop()
        if stop_msg:
            res = GuiActionResult(ok=False, decision=REFUSE, reason="stopped", message=stop_msg)
            self._write_audit(action=action, control=None, decision=REFUSE, reason="stopped", ok=False, before={}, after={})
            return res

        # Lookup control & window from the latest snapshot
        control = None
        window = None
        if action.control_id is not None and hasattr(self.backend, "get_snapshot_control"):
            control, window = self.backend.get_snapshot_control(action.snapshot_id, action.control_id)
            if control is None:
                res = GuiActionResult(
                    ok=False,
                    decision=REFUSE,
                    reason="control_not_found",
                    message=f"Control id={action.control_id} not found in snapshot {action.snapshot_id}.",
                )
                self._write_audit(action=action, control=None, decision=REFUSE, reason="control_not_found", ok=False, before={}, after={})
                return res
        elif hasattr(self.backend, "get_snapshot_window"):
            window = self.backend.get_snapshot_window(action.snapshot_id)

        # 3b. Window identity check (HWND + PID, fail closed, never title)
        t_hwnd = int(getattr(window, "hwnd", 0) or 0) if window is not None else 0
        t_pid = int(getattr(window, "pid", 0) or 0) if window is not None else 0
        if window is not None and hasattr(self.backend, "verify_window_identity"):
            id_ok, id_msg = self.backend.verify_window_identity(window)
            if not id_ok:
                fg_h, fg_p = self._get_fg_info()
                id_reason = "identity_unknown" if "identity unknown" in (id_msg or "").lower() else "window_changed"
                res = GuiActionResult(
                    ok=False,
                    decision=REFUSE,
                    reason=id_reason,
                    verified="failed",
                    message=id_msg or "target window is gone or changed",
                    foreground_process=fg_p,
                    foreground_hwnd=fg_h,
                    target_hwnd=t_hwnd,
                    target_pid=t_pid,
                )
                self._write_audit(
                    action=action, control=control, decision=REFUSE, reason=id_reason, ok=False,
                    before={}, after={}, foreground_process=fg_p, foreground_hwnd=fg_h, target_hwnd=t_hwnd, target_pid=t_pid,
                )
                return res

        # 4. Gate classification
        ctype_low = str(getattr(control, "control_type", "") or "").strip().lower() if control is not None else ""
        if is_undo and ctype_low == "hyperlink":
            res = GuiActionResult(
                ok=False,
                decision=REFUSE,
                reason="hyperlink_refused_in_undo",
                message="Refused: Hyperlink controls are not allowed inside undo.",
            )
            self._write_audit(action=action, control=control, decision=REFUSE, reason="hyperlink_refused_in_undo", ok=False, before={}, after={})
            return res

        gate = classify(action, control, window, blocked_apps=self.blocked_apps)
        if gate.decision == REFUSE:
            res = GuiActionResult(ok=False, decision=REFUSE, reason=gate.reason, message=f"Refused: {gate.reason}")
            self._write_audit(action=action, control=control, decision=REFUSE, reason=gate.reason, ok=False, before={}, after={})
            return res

        if gate.decision == ASK or (ctype_low == "hyperlink" and heading):
            cname_norm = normalize_control_name(getattr(control, "name", "") or "")
            ctype_lbl = str(getattr(control, "control_type", "") or "control").strip() or "control"
            proc_lbl = str(getattr(window, "process_name", "") or "unknown").strip() or "unknown"
            hd_part = f" (heading '{heading}')" if heading else ""
            warn_part = ": this link may open a web page" if ctype_low == "hyperlink" else ""
            prefix = "Undo: " if is_undo else "GUI action requires confirmation: "
            if confirm_extra:
                prompt = f"{prefix}{confirm_extra} ({gate.reason}). Type yes to run it. Anything else cancels."
            else:
                prompt = (
                    f"{prefix}{action.kind} {ctype_lbl} '{cname_norm}' in {proc_lbl}{hd_part}{warn_part} "
                    f"({gate.reason}). Type yes to run it. Anything else cancels."
                )
            reply = ""
            if confirm_fn is not None:
                try:
                    reply = str(confirm_fn(prompt) or "").strip()
                except Exception:
                    reply = ""
            if reply.lower() != "yes":
                res = GuiActionResult(
                    ok=False,
                    decision=ASK,
                    reason=gate.reason,
                    message="Cancelled. Nothing was done.",
                )
                self._write_audit(action=action, control=control, decision=ASK, reason=gate.reason, ok=False, before={}, after={})
                return res

        if gate.decision == LOG:
            cname = normalize_control_name(getattr(control, "name", "") or "")
            self._emit(f"[GUI LOG] {action.kind} '{cname}' ({gate.reason})")

        # Re-check stop/Esc right before executing
        stop_msg = self._check_stop()
        if stop_msg:
            res = GuiActionResult(ok=False, decision=gate.decision, reason="stopped", message=stop_msg)
            self._write_audit(action=action, control=control, decision=gate.decision, reason="stopped", ok=False, before={}, after={})
            return res

        # 5. Read before-state & windows (capture exact text for append-only verification)
        before = self._read_state_safe(action.control_id)
        before_text: str | None = None
        if action.kind in ("type_text", "set_value") and action.control_id is not None:
            if hasattr(self.backend, "read_control_text_with_diag"):
                before_text, _ = self.backend.read_control_text_with_diag(action.control_id)
            elif hasattr(self.backend, "read_control_text"):
                before_text = self.backend.read_control_text(action.control_id)
        wins_before = self._snapshot_allowed_titles()
        fg_hwnd, fg_proc = self._get_fg_info()

        # Determine real input banner (type_text in auto mode uses ValuePattern or focus+unicode text, no mouse click)
        force_mouse = self.gui_input_mode == "mouse" or action.kind in ("double_click", "right_click", "hover", "scroll")
        used_real_input = False
        if (force_mouse or action.kind == "press_key") and not self._real_input_banner_shown:
            self._real_input_banner_shown = True
            self._emit(REAL_INPUT_BANNER)

        # 6. Execute action through backend primitives
        ok = False
        msg = ""
        try:
            ok, used_real_input, msg = self._dispatch(action, force_mouse=force_mouse)
        except Exception as e:
            ok = False
            msg = str(e)

        if used_real_input and not self._real_input_banner_shown:
            self._real_input_banner_shown = True
            self._emit(REAL_INPUT_BANNER)

        # 7. Verify after-state & window diff
        after = self._read_state_safe(action.control_id)
        wins_after = self._snapshot_allowed_titles()
        appeared = tuple(sorted(wins_after - wins_before))
        disappeared = tuple(sorted(wins_before - wins_after))

        # Latch stop if Esc or StopFlag became set during the action
        if not self._request_stopped:
            self._check_stop()

        verified_status = "verified" if ok else "failed"
        verify_note = ""
        if ok and action.kind in ("type_text", "set_value") and action.control_id is not None:
            rb_diag = ""
            if hasattr(self.backend, "read_control_text_with_diag"):
                actual_text, rb_diag = self.backend.read_control_text_with_diag(action.control_id)
            elif hasattr(self.backend, "read_control_text"):
                actual_text = self.backend.read_control_text(action.control_id)
            else:
                actual_text = None
            if actual_text is not None:
                expected = (before_text or "") + action.text
                if before_text is not None and actual_text == before_text:
                    ok = False
                    verified_status = "failed"
                    verify_note = " (verification failed: vacuous before == after)"
                elif actual_text == expected:
                    verified_status = "verified"
                else:
                    ok = False
                    verified_status = "failed"
                    verify_note = f" (verification failed: expected length {len(expected)}, got {len(actual_text)})"
            else:
                verified_status = "unverified"
                verify_note = f" (no read-back pattern available{': ' + rb_diag if rb_diag else ''})"
        elif ok and action.kind == "press_key" and str(action.key or "").strip().lower() == "ctrl+a":
            if hasattr(self.backend, "verify_ctrl_a_selected"):
                v_status, v_reason = self.backend.verify_ctrl_a_selected(action.control_id)
                verified_status = v_status
                if v_status == "failed":
                    ok = False
                    verify_note = f" (verification failed: {v_reason})"
                elif v_status in ("unverified", "verified") and v_reason:
                    verify_note = f" ({v_reason})"
            else:
                verified_status = "unverified"
                verify_note = " (TextPattern unavailable.)"

        try:
            act_ms = (_time.perf_counter() - _t_act0) * 1000.0 if _t_act0 else 0.0
        except Exception:
            act_ms = 0.0
        try:
            en_ms = float(getattr(self.backend, "last_enum_ms", 0.0) or 0.0)
        except Exception:
            en_ms = 0.0

        # 8. Audit log (never logs typed text; includes foreground process, HWND/PID & timing ms)
        self._write_audit(
            action=action,
            control=control,
            decision=gate.decision,
            reason=gate.reason,
            ok=ok,
            before=before,
            after=after,
            foreground_process=fg_proc,
            foreground_hwnd=fg_hwnd,
            target_hwnd=t_hwnd,
            target_pid=t_pid,
            action_ms=act_ms,
            enum_ms=en_ms,
        )
        return GuiActionResult(
            ok=ok,
            decision=gate.decision,
            reason=gate.reason,
            before=before,
            after=after,
            windows_appeared=appeared,
            windows_disappeared=disappeared,
            used_real_input=used_real_input,
            message=(msg or ("Action completed." if ok else "Action failed.")) + verify_note,
            verified=verified_status,
            foreground_process=fg_proc,
            foreground_hwnd=fg_hwnd,
            target_hwnd=t_hwnd,
            target_pid=t_pid,
            ms=round(act_ms, 1),
            enum_ms=round(en_ms, 1),
        )

    def _read_state_safe(self, control_id: int | None) -> dict[str, Any]:
        if control_id is None or not hasattr(self.backend, "read_control_state"):
            return {}
        try:
            st = self.backend.read_control_state(control_id)
            return dict(st) if isinstance(st, dict) else {}
        except Exception:
            return {}

    def _dispatch(self, action: GuiAction, *, force_mouse: bool) -> tuple[bool, bool, str]:
        k = action.kind
        cid = action.control_id
        if k == "wait":
            secs = max(0.0, min(MAX_WAIT_SECONDS, float(action.wait_seconds or 0.0)))
            import time
            time.sleep(secs)
            return True, False, f"Waited {secs:.1f}s."
        if k == "click":
            return self.backend.click_control(cid, force_mouse=force_mouse)
        if k == "double_click":
            return self.backend.double_click_control(cid)
        if k == "right_click":
            return self.backend.right_click_control(cid)
        if k == "hover":
            return self.backend.hover_control(cid)
        if k == "toggle":
            return self.backend.toggle_control(cid, force_mouse=force_mouse)
        if k == "set_value":
            return self.backend.set_value_control(cid, action.text)
        if k == "type_text":
            try:
                return self.backend.type_text_control(
                    cid,
                    action.text,
                    stop_flag=self.stop_flag,
                    force_mouse=force_mouse,
                    keys_only=action.keys_only,
                    text_input_method=action.text_input_method,
                )
            except TypeError:
                try:
                    return self.backend.type_text_control(
                        cid,
                        action.text,
                        stop_flag=self.stop_flag,
                        force_mouse=force_mouse,
                        keys_only=action.keys_only,
                    )
                except TypeError:
                    try:
                        return self.backend.type_text_control(cid, action.text, stop_flag=self.stop_flag, force_mouse=force_mouse)
                    except TypeError:
                        return self.backend.type_text_control(cid, action.text, stop_flag=self.stop_flag)
        if k == "press_key":
            return self.backend.press_key(action.key)
        if k == "scroll":
            return self.backend.scroll(action.scroll_amount, control_id=cid)
        return False, False, f"Unsupported action '{k}'."
