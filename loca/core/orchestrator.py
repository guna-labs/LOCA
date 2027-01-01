"""Central orchestrator for LOCA.

Validates tool calls, enforces safety gating with PermissionPolicy,
handles interactive confirmation, runs tools in worker threads with StopFlag,
logs audit history to SQLite, and coordinates command execution.
Built in Prompt 2, expanded in Prompt 3, repaired in Prompt 3B.
"""

from dataclasses import replace
from enum import Enum
import json
import threading
import time
from typing import Any, Callable, Sequence

from loca.core.models import Decision, GateDecision, Level, Result, ToolCall, ToolSpec
from loca.core.registry import ArgError, Registry
from loca.safety.confirmation import ConfirmationManager, PendingAction, ResolveStatus
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import Cancelled, StopFlag
from loca.storage.db import Database, HistoryEntry
from loca.utils.logger import setup_logger


class WorkerState(Enum):
    RUNNING = "running"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    RAISED = "raised"


class Orchestrator:
    def __init__(
        self,
        registry: Registry,
        parser: Callable[[str], Sequence[ToolCall] | None] | None = None,
        suggester: Callable[[str], str | None] | None = None,
        policy: PermissionPolicy | None = None,
        gate: Any = None,
        confirmation_manager: ConfirmationManager | None = None,
        confirmations: ConfirmationManager | None = None,
        stop_flag: StopFlag | None = None,
        stop: StopFlag | None = None,
        database: Database | None = None,
        history: Database | None = None,
        db: Database | None = None,
        disabled_tools: Any = None,
        stop_grace_seconds: float = 5.0,
        poll_seconds: float = 0.1,
        brain: Any | None = None,
        on_brain_result: Callable[[str, str, bool, str], str | None] | None = None,
    ):
        self.registry = registry
        self.parser = parser
        self.suggester = suggester
        self.brain = brain
        self.on_brain_result = on_brain_result
        self.disabled_tools: set[str] = set(disabled_tools or ())
        self.policy = policy or PermissionPolicy()
        if gate is not None:
            self.gate = gate
        else:
            self.gate = self.policy.check

        self.confirmations = confirmation_manager or confirmations or ConfirmationManager()
        self.confirmation_manager = self.confirmations
        self.stop_flag = stop_flag or stop or StopFlag()
        self.stop = self.stop_flag
        self.database = database or history or db
        self.history = self.database
        self.db = self.database
        self.stop_grace_seconds = stop_grace_seconds
        self.poll_seconds = poll_seconds
        self.logger = setup_logger("loca")

        self._active_thread: threading.Thread | None = None
        self._active_tool_name: str | None = None
        self._worker_done: threading.Event | None = None
        self._last_answer_raw_output: str | None = None

        self._ensure_history_columns()

    def _ensure_history_columns(self):
        """Ensures source and raw_text columns exist in SQLite history schema."""
        if self.database is not None and hasattr(self.database, "_conn"):
            try:
                lock = getattr(self.database, "_lock", None)
                if lock:
                    with lock:
                        self._apply_column_migrations()
                else:
                    self._apply_column_migrations()
            except Exception as e:
                self.logger.error(f"Error ensuring history table columns: {e}")

    def _apply_column_migrations(self):
        cur = self.database._conn.execute("PRAGMA table_info(history);")
        cols = {row[1] for row in cur.fetchall()}
        if "source" not in cols:
            self.database._conn.execute("ALTER TABLE history ADD COLUMN source TEXT NOT NULL DEFAULT 'direct';")
        if "raw_text" not in cols:
            self.database._conn.execute("ALTER TABLE history ADD COLUMN raw_text TEXT NOT NULL DEFAULT '';")
        self.database._conn.commit()

    def _poll_thread(self, t: threading.Thread, timeout: float):
        """Polls worker thread execution, injectable for testing."""
        if self._worker_done is not None:
            self._worker_done.wait(timeout=timeout)
        else:
            t.join(timeout=timeout)

    def _log_call(
        self,
        tool_name: str,
        level: Level | None,
        result: Result,
        raw_args: dict[str, Any],
        spec: ToolSpec | None = None,
        confirmed: int | None = None,
    ):
        safe_args = {}
        sensitive_params = set()
        if spec:
            sensitive_params = {p.name for p in spec.params if p.sensitive}

        for k, v in raw_args.items():
            if k in sensitive_params:
                safe_args[k] = "***"
            else:
                safe_args[k] = v

        level_str = level.value if level is not None else "unknown"
        confirmed_status = "none" if confirmed is None else ("yes" if confirmed == 1 else "no")
        self.logger.info(
            f"Tool call: tool={tool_name} level={level_str} ok={result.ok} confirmed={confirmed_status} duration={result.duration_ms}ms args={safe_args}"
        )

    def _record_history(
        self,
        tool: str,
        level: str,
        ok: int,
        verified: int,
        message: str,
        raw_text: str = "",
        args: dict[str, Any] | None = None,
        source: str = "direct",
        confirmed: int | None = None,
        duration_ms: int = 0,
        decision: str | None = None,
        status: str | None = None,
    ):
        if self.history is None:
            return

        try:
            spec = self.registry.get(tool)
            sensitive_params = {p.name for p in spec.params if p.sensitive} if spec else set()
            safe_args = {}
            if args:
                for k, v in args.items():
                    if k in sensitive_params:
                        safe_args[k] = "***"
                    elif tool in ("run_read_action", "run_change_action") and k == "script" and isinstance(v, str):
                        safe_args[k] = v[:200]
                    else:
                        safe_args[k] = v

            if decision is None:
                if confirmed is not None:
                    decision = "confirm"
                elif not ok and ("refused" in message.lower() or "denied" in message.lower() or "cannot run" in message.lower() or "unknown tool" in message.lower()):
                    decision = "deny"
                else:
                    decision = "allow"

            if status is not None:
                status_str = status
            else:
                status_str = "success" if ok else ("refused" if decision == "refuse" else ("denied" if decision == "deny" else ("cancelled" if "cancel" in message.lower() or "stop" in message.lower() else "failed")))
            entry = HistoryEntry(
                tool=tool,
                level=level,
                args=safe_args,
                confirmed=confirmed,
                ok=ok,
                status=status_str,
                duration_ms=float(duration_ms),
                decision=decision,
                reason=None,
                error=message if not ok else None,
                message=message,
            )
            row_id = self.history.record(entry)
            if row_id and row_id > 0 and hasattr(self.history, "_conn"):
                lock = getattr(self.history, "_lock", None)
                update_sql = "UPDATE history SET source = ?, raw_text = ? WHERE id = ?;"
                update_params = (source or "direct", raw_text or "", row_id)
                if lock:
                    with lock:
                        self.history._conn.execute(update_sql, update_params)
                        self.history._conn.commit()
                else:
                    self.history._conn.execute(update_sql, update_params)
                    self.history._conn.commit()
        except Exception as e:
            self.logger.error(f"Failed to record history entry: {e}")

    def is_disabled(self, tool_name: str) -> bool:
        """Returns True if the specified tool name is disabled in settings."""
        return tool_name in self.disabled_tools

    def execute(
        self,
        call: ToolCall,
        clear_stop_flag: bool = True,
        raw_text: str = "",
    ) -> Result:
        """Executes a single ToolCall after validation, safety check, and threading isolation."""
        start_time = time.perf_counter()

        if clear_stop_flag:
            self.stop.clear()

        # Check if previous worker thread is still active
        if (self._worker_done is not None and not self._worker_done.is_set()) or (
            self._active_thread is not None and self._active_thread.is_alive()
        ):
            duration = int((time.perf_counter() - start_time) * 1000)
            msg = f"Still waiting for {self._active_tool_name or 'previous tool'} to finish. Try again in a moment."
            res = Result(ok=False, message=msg, tool=call.tool, duration_ms=duration)
            self._log_call(call.tool, None, res, call.args)
            return res

        # 1. Look up tool in registry
        spec = self.registry.get(call.tool)
        if spec is None:
            duration = int((time.perf_counter() - start_time) * 1000)
            matches = self.registry.close_matches(call.tool, n=1) if hasattr(self.registry, "close_matches") else []
            sugg_text = f" Did you mean: {matches[0]}?" if matches else ""
            msg = f"Unknown tool '{call.tool}'.{sugg_text}"
            result = Result(ok=False, message=msg, tool=call.tool, duration_ms=duration)
            self._log_call(call.tool, None, result, call.args)
            self._record_history(
                tool=call.tool,
                level="unknown",
                ok=0,
                verified=0,
                message=msg,
                raw_text=raw_text,
                args=call.args,
                source=call.source,
                duration_ms=duration,
            )
            return result

        # Check if tool is disabled in settings
        if self.is_disabled(spec.name):
            duration = int((time.perf_counter() - start_time) * 1000)
            msg = f"The '{spec.name}' tool has been disabled in config/settings.toml."
            result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
            self._log_call(spec.name, spec.level, result, call.args, spec)
            self._record_history(
                tool=spec.name,
                level=spec.level.value,
                ok=0,
                verified=0,
                message=msg,
                raw_text=raw_text,
                args=call.args,
                source=call.source,
                duration_ms=duration,
                decision="refuse",
                status="refused",
            )
            return result

        # 2. Strict argument validation
        try:
            cleaned_args = self.registry.validate_args(spec, call.args)
        except ArgError as e:
            duration = int((time.perf_counter() - start_time) * 1000)
            msg = f"Cannot run {spec.name}: {e}"
            result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
            self._log_call(spec.name, spec.level, result, call.args, spec)
            self._record_history(
                tool=spec.name,
                level=spec.level.value,
                ok=0,
                verified=0,
                message=msg,
                raw_text=raw_text,
                args=call.args,
                source=call.source,
                duration_ms=duration,
            )
            return result

        # 3. Permission gate check
        try:
            decision = self.gate(spec, cleaned_args)
            if not isinstance(decision, (Decision, GateDecision)):
                decision = GateDecision(Decision.DENY, "Refused: Gate returned invalid decision type.")
        except Exception as e:
            decision = GateDecision(Decision.DENY, f"Refused: Gate raised error: {e}")

        dec_kind = decision.decision if isinstance(decision, GateDecision) else decision
        if dec_kind == Decision.CONFIRM:
            custom_desc: str | None = None
            if spec.level == Level.CRITICAL and getattr(spec, "describe", None) is not None:
                try:
                    custom_text = spec.describe(cleaned_args)
                    if custom_text and isinstance(custom_text, str) and custom_text.strip():
                        if spec.name == "run_change_action":
                            cleaned_desc = "".join(
                                ch
                                for ch in custom_text
                                if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127)
                            )
                            cleaned_desc = cleaned_desc.strip()
                            candidate = (
                                f"Confirm: {spec.name} (critical): {cleaned_desc}\n"
                                f"Type yes to run it. Anything else cancels. Expires in 30 seconds."
                            )
                            script_arg = cleaned_args.get("script", "") if isinstance(cleaned_args, dict) else ""
                            if len(script_arg) > 1500 or len(candidate) > 2000:
                                duration = int((time.perf_counter() - start_time) * 1000)
                                refuse_msg = "Refused: Script is too long to review safely."
                                res = Result(ok=False, message=refuse_msg, tool=spec.name, duration_ms=duration)
                                self._log_call(spec.name, spec.level, res, cleaned_args, spec)
                                self._record_history(
                                    tool=spec.name,
                                    level=spec.level.value,
                                    ok=0,
                                    verified=0,
                                    message=refuse_msg,
                                    raw_text=raw_text,
                                    args=cleaned_args,
                                    source=call.source,
                                    duration_ms=duration,
                                )
                                return res
                            custom_desc = candidate
                        else:
                            cleaned_desc = "".join(ch for ch in custom_text if ord(ch) >= 32 and ord(ch) != 127)
                            cleaned_desc = " ".join(cleaned_desc.split())
                            if len(cleaned_desc) > 300:
                                cleaned_desc = cleaned_desc[:300]
                            if cleaned_desc:
                                custom_desc = f"Confirm: {spec.name} (critical): {cleaned_desc} Type yes to run it. Anything else cancels. Expires in 30 seconds."
                except Exception:
                    pass

            call_for_confirm = replace(call, raw_text=raw_text) if raw_text and hasattr(call, "raw_text") else call
            action = self.confirmations.request(spec, call_for_confirm, decision)
            desc = custom_desc or self.confirmations.format_description(action, spec)
            result = Result(
                ok=False,
                message=desc,
                awaiting_confirmation=True,
                tool=spec.name,
                duration_ms=0,
            )
            return result

        elif dec_kind != Decision.ALLOW:
            duration = int((time.perf_counter() - start_time) * 1000)
            reason_msg = getattr(decision, "reason", "") or f"Refused: Access denied for {spec.name}."
            result = Result(ok=False, message=reason_msg, tool=spec.name, duration_ms=duration)
            self._log_call(spec.name, spec.level, result, cleaned_args, spec)
            self._record_history(
                tool=spec.name,
                level=spec.level.value,
                ok=0,
                verified=0,
                message=reason_msg,
                raw_text=raw_text,
                args=cleaned_args,
                source=call.source,
                duration_ms=duration,
            )
            return result

        # 4. Handler invocation in worker thread
        try:
            return self._run_in_worker_thread(
                spec=spec,
                cleaned_args=cleaned_args,
                call=call,
                start_time=start_time,
                confirmed=None,
                raw_text=raw_text,
            )
        except KeyboardInterrupt:
            self.stop.set()
            duration = int((time.perf_counter() - start_time) * 1000)
            msg = "Stopped by user."
            result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
            self._log_call(spec.name, spec.level, result, cleaned_args, spec, None)
            self._record_history(
                tool=spec.name,
                level=spec.level.value,
                ok=0,
                verified=0,
                message=msg,
                raw_text=raw_text,
                args=cleaned_args,
                source=call.source,
                confirmed=None,
                duration_ms=duration,
                decision="allow",
            )
            self.stop.reset()
            return result

    def _run_in_worker_thread(
        self,
        spec: ToolSpec,
        cleaned_args: dict[str, Any],
        call: ToolCall,
        start_time: float,
        confirmed: int | None = None,
        raw_text: str = "",
    ) -> Result:
        worker_done = threading.Event()
        worker_outcome: dict[str, Any] = {
            "state": WorkerState.RUNNING,
            "result": None,
            "exception": None,
        }

        def target():
            try:
                res = spec.handler(**cleaned_args)
                worker_outcome["state"] = WorkerState.FINISHED
                worker_outcome["result"] = res
            except Cancelled as e:
                worker_outcome["state"] = WorkerState.CANCELLED
                worker_outcome["exception"] = e
            except Exception as e:
                worker_outcome["state"] = WorkerState.RAISED
                worker_outcome["exception"] = e
            except BaseException as e:
                worker_outcome["state"] = WorkerState.RAISED
                worker_outcome["exception"] = e
            finally:
                worker_done.set()

        self.stop.reset()
        t = threading.Thread(target=target, daemon=True, name=f"Worker-{spec.name}")
        self._active_thread = t
        self._active_tool_name = spec.name
        self._worker_done = worker_done
        t.start()

        interrupted = False
        grace_expiry: float | None = None

        while not worker_done.is_set():
            try:
                self._poll_thread(t, self.poll_seconds)
                if worker_done.is_set():
                    break
                if self.stop.is_set():
                    if grace_expiry is None:
                        grace_expiry = time.monotonic() + self.stop_grace_seconds
                    elif time.monotonic() > grace_expiry:
                        duration = int((time.perf_counter() - start_time) * 1000)
                        msg = f"Stop requested, but {spec.name} did not stop in time. It may still be running."
                        res = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
                        self._log_call(spec.name, spec.level, res, cleaned_args, spec, confirmed)
                        self._record_history(
                            tool=spec.name,
                            level=spec.level.value,
                            ok=0,
                            verified=0,
                            message=msg,
                            raw_text=raw_text,
                            args=cleaned_args,
                            source=call.source,
                            confirmed=confirmed,
                            duration_ms=duration,
                            decision="confirm" if confirmed is not None else "allow",
                        )
                        return res
            except KeyboardInterrupt:
                if not interrupted:
                    interrupted = True
                    self.stop.set()
                    grace_expiry = time.monotonic() + self.stop_grace_seconds
                else:
                    duration = int((time.perf_counter() - start_time) * 1000)
                    msg = f"Stop requested, but {spec.name} did not stop in time. It may still be running."
                    res = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
                    self._log_call(spec.name, spec.level, res, cleaned_args, spec, confirmed)
                    self._record_history(
                        tool=spec.name,
                        level=spec.level.value,
                        ok=0,
                        verified=0,
                        message=msg,
                        raw_text=raw_text,
                        args=cleaned_args,
                        source=call.source,
                        confirmed=confirmed,
                        duration_ms=duration,
                        decision="confirm" if confirmed is not None else "allow",
                    )
                    return res

        duration = int((time.perf_counter() - start_time) * 1000)
        state = worker_outcome["state"]

        if state == WorkerState.CANCELLED or (self.stop.is_set() and state != WorkerState.FINISHED):
            msg = "Stopped by user."
            result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
            self.stop.reset()
        elif state == WorkerState.FINISHED:
            raw_res = worker_outcome["result"]
            if not isinstance(raw_res, Result):
                self.logger.error(f"Handler for '{spec.name}' returned non-Result: {type(raw_res).__name__}")
                msg = f"{spec.name} failed unexpectedly. Details are in the log."
                result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
            else:
                result = replace(raw_res, tool=spec.name, duration_ms=duration)
        elif state == WorkerState.RAISED:
            exc = worker_outcome["exception"]
            if isinstance(exc, Cancelled):
                msg = "Stopped by user."
                result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
                self.stop.reset()
            else:
                self.logger.error(f"Unexpected exception in tool '{spec.name}': {exc}", exc_info=exc)
                msg = f"{spec.name} failed unexpectedly. Details are in the log."
                result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)
        else:
            msg = f"Stop requested, but {spec.name} did not stop in time. It may still be running."
            result = Result(ok=False, message=msg, tool=spec.name, duration_ms=duration)

        self._log_call(spec.name, spec.level, result, cleaned_args, spec, confirmed)
        self._record_history(
            tool=spec.name,
            level=spec.level.value,
            ok=1 if result.ok else 0,
            verified=1 if result.verified else 0,
            message=result.message,
            raw_text=raw_text,
            args=cleaned_args,
            source=call.source,
            confirmed=confirmed,
            duration_ms=duration,
            decision="confirm" if confirmed is not None else "allow",
        )
        return result

    def has_pending(self) -> bool:
        """Returns True if a confirmation action is pending."""
        return self.confirmations.has_pending()

    def resolve_confirmation(self, user_text: str) -> Result:
        """Resolves a pending action confirmation with user's input."""
        start_time = time.perf_counter()
        status, action = self.confirmations.resolve(user_text)

        if status == ResolveStatus.NO_PENDING:
            return Result(ok=False, message="No action is currently pending confirmation.", duration_ms=0)

        if status in (ResolveStatus.DENIED, ResolveStatus.CANCELLED):
            tool_name = action.tool
            msg = "Cancelled. Nothing was run."
            res = Result(ok=False, message=msg, tool=tool_name, duration_ms=0)
            self._record_history(
                tool=tool_name,
                level=action.level.value if hasattr(action.level, "value") else str(action.level),
                ok=0,
                verified=0,
                message=msg,
                raw_text=action.raw_text,
                args=action.args,
                source=action.source,
                confirmed=0,
                duration_ms=0,
                decision="confirm",
            )
            return res

        if status == ResolveStatus.EXPIRED:
            tool_name = action.tool
            msg = "Confirmation expired. Action was not executed."
            res = Result(ok=False, message=msg, tool=tool_name, duration_ms=0)
            self._record_history(
                tool=tool_name,
                level=action.level.value if hasattr(action.level, "value") else str(action.level),
                ok=0,
                verified=0,
                message=msg,
                raw_text=action.raw_text,
                args=action.args,
                source=action.source,
                confirmed=0,
                duration_ms=0,
                decision="confirm",
            )
            return res

        # status == ResolveStatus.CONFIRMED:
        spec = action.tool_spec or self.registry.get(action.tool)
        if spec is None:
            return Result(ok=False, message=f"Unknown tool '{action.tool}'.", duration_ms=0)

        call = action.tool_call or ToolCall(tool=action.tool, args=action.args)
        res = self._run_in_worker_thread(
            spec=spec,
            cleaned_args=action.args,
            call=call,
            start_time=start_time,
            confirmed=1,
            raw_text=action.raw_text,
        )
        if res.ok and self.brain is not None and getattr(self.brain, "enabled", False) and action.raw_text:
            self.brain.record_success(action.raw_text, action.tool, action.args)
        return res

    def answer_pending(self, text: str) -> Result:
        """Alias for resolve_confirmation."""
        return self.resolve_confirmation(text)

    def request_stop(self) -> str:
        """Sets the stop flag, cancels any pending confirmation, and returns status."""
        self.stop.set()
        cancelled_pending = self.confirmations.cancel_pending()

        if cancelled_pending:
            self._record_history(
                tool=cancelled_pending.tool,
                level=cancelled_pending.level.value if hasattr(cancelled_pending.level, "value") else str(cancelled_pending.level),
                ok=0,
                verified=0,
                message="Cancelled. Nothing was run.",
                raw_text=cancelled_pending.raw_text,
                args=cancelled_pending.args,
                source=cancelled_pending.source,
                confirmed=0,
                duration_ms=0,
                decision="confirm",
            )

        running = self._active_thread is not None and self._active_thread.is_alive()
        parts = []
        if running:
            parts.append("Stop requested.")
        else:
            parts.append("Nothing is running.")
        if cancelled_pending:
            parts.append("Pending confirmation was cancelled.")

        return " ".join(parts)

    def run_calls(
        self,
        calls: Sequence[ToolCall],
        clear_stop_flag: bool = True,
        raw_text: str = "",
    ) -> tuple[list[Result], int]:
        """Runs tool calls sequentially, halting on failure, confirmation, or cancellation."""
        if clear_stop_flag:
            self.stop.clear()

        # All-or-nothing: refuse immediately if any call targets a disabled tool
        for call in calls:
            if self.is_disabled(call.tool):
                res = self.execute(call, clear_stop_flag=False, raw_text=raw_text or getattr(call, "raw_text", ""))
                return [res], len(calls) - 1

        # All-or-nothing: refuse compound commands containing CRITICAL or BLOCKED tools
        if len(calls) > 1:
            for call in calls:
                spec = self.registry.get(call.tool)
                if spec is not None and spec.level in (Level.CRITICAL, Level.BLOCKED):
                    msg = "A command that needs confirmation must be sent on its own. Say each command separately."
                    res = Result(ok=False, message=msg, tool=spec.name, duration_ms=0)
                    self._log_call(spec.name, spec.level, res, call.args, spec)
                    self._record_history(
                        tool=spec.name,
                        level=spec.level.value,
                        ok=0,
                        verified=0,
                        message=msg,
                        raw_text=raw_text or getattr(call, "raw_text", ""),
                        args=call.args,
                        source=call.source,
                        duration_ms=0,
                        decision="refuse",
                        status="refused",
                    )
                    return [res], len(calls) - 1

        results: list[Result] = []
        skipped = 0

        for i, call in enumerate(calls):
            if self.stop.is_set():
                skipped = len(calls) - i
                results.append(Result(ok=False, message="Stopped by user."))
                break

            res = self.execute(call, clear_stop_flag=False, raw_text=raw_text or getattr(call, "raw_text", ""))
            results.append(res)

            if res.awaiting_confirmation or not res.ok:
                skipped = len(calls) - 1 - i
                break

        return results, skipped

    def handle_text(self, text: str) -> tuple[list[Result], int]:
        """Processes user input; resolves pending confirmation if active, else parses."""
        self._last_answer_raw_output = None
        if self.confirmations.has_pending():
            res = self.resolve_confirmation(text)
            return [res], 0

        calls = self.parser(text) if self.parser is not None else None
        if calls is None:
            if self.brain is not None and getattr(self.brain, "enabled", False):
                plan = self.brain.handle(text)
                if plan is not None:
                    if plan.calls:
                        results, skipped = self.run_calls(plan.calls, clear_stop_flag=True, raw_text=text)
                        raw_output = results[0].message if results else ""
                        if plan.display_message and results:
                            first_res = results[0]
                            new_msg = f"{plan.display_message}\n{first_res.message}" if first_res.message else plan.display_message
                            results[0] = Result(
                                ok=first_res.ok,
                                message=new_msg,
                                data=first_res.data,
                                verified=first_res.verified,
                                needs_device_check=first_res.needs_device_check,
                                awaiting_confirmation=first_res.awaiting_confirmation,
                                tool=first_res.tool,
                                duration_ms=first_res.duration_ms,
                            )
                        if len(plan.calls) == 1 and results and results[0].ok and not results[0].awaiting_confirmation:
                            self.brain.record_success(text, plan.calls[0].tool, plan.calls[0].args)
                        if len(plan.calls) == 1 and results and not results[0].awaiting_confirmation:
                            cb = self.on_brain_result or getattr(self.brain, "answer_from_result", None)
                            if cb is not None:
                                answered_msg = cb(text, plan.calls[0].tool, results[0].ok, raw_output)
                                if isinstance(answered_msg, str) and answered_msg:
                                    first_res = results[0]
                                    self._last_answer_raw_output = raw_output
                                    if isinstance(first_res.data, dict):
                                        new_data = dict(first_res.data)
                                        new_data.setdefault("raw_output", raw_output)
                                        results[0] = replace(first_res, message=answered_msg, data=new_data)
                                    else:
                                        results[0] = replace(first_res, message=answered_msg)
                        return results, skipped
                    if plan.error_message:
                        return [Result(ok=False, message=plan.error_message)], 0
                    if plan.display_message:
                        return [Result(ok=True, message=plan.display_message)], 0

            msg = "I did not understand that. Type 'help' to see commands."
            if self.suggester is not None:
                try:
                    sugg = self.suggester(text)
                    if sugg:
                        msg = f"{msg}\n{sugg}"
                except Exception:
                    pass
            return [Result(ok=False, message=msg)], 0

        return self.run_calls(calls, clear_stop_flag=True, raw_text=text)
