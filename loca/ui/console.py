"""Interactive text console interface for LOCA.

Provides REPL prompt, command parsing (run <tool> [k=v ...]),
safety confirmation workflow, history inspection, and clean exit handling.
Built in Prompt 2, expanded in Prompt 3, repaired in Prompt 3B.
"""

from datetime import datetime, timezone
import logging
import shlex
import string
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from loca.core.models import Decision, GateDecision, Level, Result, ToolCall, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.skills import normalize_sentence
from loca.safety.confirmation import ResolveStatus
from loca.utils.consent import (
    CLOUD_NOTICE_TEXT,
    ConsentStore,
    PRIVACY_SUMMARY_LINES,
    SCREEN_CONSENT_TEXT,
)
from loca.utils.logger import silence_console_info

LEARN_CONFIRM_TOOL = "confirm_save_learned_action"
INFO_LEARN_CONFIRM_TOOL = "confirm_save_info_answer"
FORGET_ALL_CONFIRM_TOOL = "confirm_forget_all"
SCREEN_CONSENT_CONFIRM_TOOL = "confirm_screen_consent"


def parse_run_command(trimmed: str) -> tuple[str, dict[str, str]]:
    """Parses a direct run command line using shlex in non-POSIX mode.

    Accepts unquoted and quoted values with punctuation (e.g. paths, dots, hyphens, colons),
    rejects empty values, duplicate argument names, and tokens missing '=', and normalizes
    tool name to lowercase.
    """
    try:
        lexer = shlex.shlex(trimmed, posix=False)
        lexer.wordchars = string.ascii_letters + string.digits + "_-.:/\\@+~%,#$*!"
        tokens = list(lexer)
    except ValueError as e:
        raise ValueError(f"Command parse error: {e}")

    if len(tokens) < 2 or tokens[0].lower() != "run":
        raise ValueError("Usage: run <tool> [name=value ...]")

    tool_name = tokens[1].lower()
    args: dict[str, str] = {}
    i = 2
    n_tokens = len(tokens)

    while i < n_tokens:
        tok = tokens[i]
        # Case 1: token is "name=value" or "name="
        if "=" in tok and tok != "=":
            k, v = tok.split("=", 1)
            k = k.strip()
            v = v.strip()
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                v = v[1:-1]
            if (k.startswith('"') and k.endswith('"')) or (k.startswith("'") and k.endswith("'")):
                k = k[1:-1]
            if not v:
                raise ValueError(f"Argument '{k}' has an empty value. Expected name=value.")
            if k in args:
                raise ValueError(f"Duplicate argument '{k}'. Each argument can only be specified once.")
            args[k] = v
            i += 1
        # Case 2: name, =, value
        elif i + 1 < n_tokens and tokens[i + 1] == "=":
            k = tok.strip()
            if (k.startswith('"') and k.endswith('"')) or (k.startswith("'") and k.endswith("'")):
                k = k[1:-1]
            if i + 2 < n_tokens and tokens[i + 2] != "=":
                v = tokens[i + 2].strip()
                if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                    v = v[1:-1]
                if not v:
                    raise ValueError(f"Argument '{k}' has an empty value. Expected name=value.")
                if k in args:
                    raise ValueError(f"Duplicate argument '{k}'. Each argument can only be specified once.")
                args[k] = v
                i += 3
            else:
                raise ValueError(f"Argument '{k}' has an empty value. Expected name=value.")
        else:
            raise ValueError(f"Invalid argument format '{tok}'. Expected name=value.")

    return tool_name, args


@runtime_checkable
class FrontEnd(Protocol):
    """Shared interactive front-end contract for console and tray window."""

    orchestrator: Orchestrator

    def get_prompt(self) -> str:
        """Returns the current prompt string reflecting pending confirmation state."""
        ...

    def handle_line(self, line: str) -> bool:
        """Handles one line of typed user input; returns True when exit/quit was requested."""
        ...

    def request_stop(self) -> str:
        """Requests cooperative cancellation through the orchestrator stop flag."""
        ...

    def cancel_pending(self) -> None:
        """Cancels any pending confirmation without executing anything."""
        ...


class Console:
    """Interactive text console and shared FrontEnd driving LOCA Orchestrator."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ):
        self.orchestrator = orchestrator
        self.input_fn = input_fn
        self.output_fn = output_fn
        self._last_raw_result: str | None = None
        brain = getattr(orchestrator, "brain", None)
        if brain is not None:
            if getattr(brain, "stop_flag", None) is None:
                brain.stop_flag = getattr(orchestrator, "stop", None)
            if getattr(brain, "wait_output_fn", None) is None:
                brain.wait_output_fn = lambda msg: self.output_fn(msg)

    def _log_exception_file_only(self, message: str) -> None:
        """Writes an exception traceback only to file handlers (never console stderr)."""
        loca_logger = logging.getLogger("loca")
        stream_handlers = [
            (h, h.level)
            for h in loca_logger.handlers
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        ]
        for h, _ in stream_handlers:
            h.setLevel(logging.CRITICAL + 1)
        try:
            loca_logger.exception(message)
        finally:
            for h, old_level in stream_handlers:
                h.setLevel(old_level)

    def _handle_unexpected_error(self) -> None:
        """Logs traceback strictly to file, cancels any pending confirmation, and notifies user cleanly."""
        self._log_exception_file_only("Unhandled exception while handling command.")
        if self.orchestrator.has_pending():
            self.orchestrator.confirmations.cancel_pending()
        self.output_fn(
            "Something went wrong and the command may not have completed. Details were written to the log."
        )

    def _remember_raw_result(self, res: Result):
        if getattr(res, "awaiting_confirmation", False):
            return
        data = res.data if isinstance(res.data, dict) else {}
        if "raw_output" in data and data["raw_output"] is not None:
            self._last_raw_result = str(data["raw_output"])
        else:
            orch_raw = getattr(self.orchestrator, "_last_answer_raw_output", None)
            if orch_raw is not None:
                self._last_raw_result = str(orch_raw)
                self.orchestrator._last_answer_raw_output = None
            elif res.message:
                self._last_raw_result = res.message

    def _display_results(self, results: Sequence[Result], skipped: int = 0):
        for res in results:
            self._remember_raw_result(res)
            if res.message:
                self.output_fn(res.message)
        if skipped > 0:
            self.output_fn(f"({skipped} subsequent action(s) skipped)")

    def _handle_details_command(self):
        if not self._last_raw_result or not self._last_raw_result.strip():
            self.output_fn("No previous result details available.")
            return
        brain = getattr(self.orchestrator, "brain", None)
        max_chars = int(getattr(brain, "answer_max_output_chars", 3000)) if brain is not None else 3000
        raw = self._last_raw_result
        if len(raw) > max_chars:
            cut = max(0, max_chars - len("\n[truncated]"))
            raw = raw[:cut].rstrip() + "\n[truncated]"
        self.output_fn(raw)

    def _print_tools_table(self):
        tools = self.orchestrator.registry.tools()
        if not tools:
            self.output_fn("No tools registered.")
            return

        header = f"{'Name':<15} {'Level':<12} {'Agent':<10} {'Description'}"
        separator = f"{'-'*15} {'-'*12} {'-'*10} {'-'*40}"
        self.output_fn(header)
        self.output_fn(separator)
        for t in tools:
            line = f"{t.name:<15} {t.level.value:<12} {t.agent:<10} {t.description}"
            self.output_fn(line)
        self.output_fn("")
        self.output_fn("Console Commands:")
        self.output_fn("  details                  Show the last raw result (capped).")
        self.output_fn("  forget last              Remove the most recently saved learned action or phrase.")
        self.output_fn("  forget all               Remove all saved learned actions and phrases (with confirmation).")
        self.output_fn("  forget <exact sentence>  Remove an exact sentence from learned actions and phrases.")
        self.output_fn("  privacy                  Show what LOCA sends to the cloud and stores locally.")
        self.output_fn("  revoke screen consent    Remove saved consent for read-only screen reading.")

    def _get_consent_store(self) -> ConsentStore:
        screen_agent = self.orchestrator.registry._agents.get("screen")
        if screen_agent is not None and hasattr(screen_agent, "consent_store") and screen_agent.consent_store is not None:
            return screen_agent.consent_store
        if not hasattr(self, "_consent_store") or self._consent_store is None:
            self._consent_store = ConsentStore()
        return self._consent_store

    def _emit_model_calls_used(self) -> None:
        brain = getattr(self.orchestrator, "brain", None)
        if brain is None or not hasattr(brain, "pop_last_model_calls"):
            return
        sc = self.orchestrator.registry._agents.get("screen")
        used = brain.pop_last_model_calls(screen_agent=sc)
        if used > 0:
            self.output_fn(f"(model calls used: {used})")

    def _maybe_show_cloud_notice(self, trimmed: str) -> None:
        brain = getattr(self.orchestrator, "brain", None)
        if brain is None or not getattr(brain, "enabled", False):
            return
        parser = getattr(self.orchestrator, "parser", None)
        if parser is not None and parser.parse(trimmed) is not None:
            return
        online_fn = getattr(brain, "online_check_fn", None)
        if callable(online_fn) and not online_fn():
            return
        store = self._get_consent_store()
        if not store.has_cloud_notice():
            self.output_fn(CLOUD_NOTICE_TEXT)
            store.mark_cloud_notice_seen()

    def _maybe_request_screen_consent(self, results: Sequence[Result]) -> None:
        if self.orchestrator.has_pending():
            return
        for res in results:
            if isinstance(res.data, dict) and res.data.get("consent_required") is True:
                goal = str(res.data.get("goal", "")).strip()
                spec = ToolSpec(
                    name=SCREEN_CONSENT_CONFIRM_TOOL,
                    description="Confirm read-only screen reading consent.",
                    params=(),
                    level=Level.CRITICAL,
                    handler=lambda: Result(ok=True, message=""),
                    agent="console",
                )
                call = ToolCall(
                    tool=SCREEN_CONSENT_CONFIRM_TOOL,
                    args={"goal": goal},
                    source="brain",
                    raw_text=goal,
                )
                self.orchestrator.confirmations.request(
                    tool_spec=spec,
                    tool_call=call,
                    gate=GateDecision(Decision.CONFIRM, SCREEN_CONSENT_TEXT),
                )
                return

    def _handle_forget_command(self, trimmed: str):
        brain = getattr(self.orchestrator, "brain", None)
        if brain is None:
            self.output_fn("Learned memory is unavailable.")
            return

        rest = trimmed[len("forget"):].strip()
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ('"', "'"):
            rest = rest[1:-1].strip()
        if not normalize_sentence(rest):
            self.output_fn("Usage: forget last | forget all | forget <exact sentence>")
            return

        if normalize_sentence(rest) == "all":
            skill_count, example_count = brain.count_all_learned()
            total = skill_count + example_count
            if total == 0:
                self.output_fn("No learned entries to remove.")
                return
            spec = ToolSpec(
                name=FORGET_ALL_CONFIRM_TOOL,
                description="Confirm removing all learned phrases and learned actions.",
                params=(),
                level=Level.CRITICAL,
                handler=lambda: Result(ok=True, message=""),
                agent="console",
            )
            call = ToolCall(
                tool=FORGET_ALL_CONFIRM_TOOL,
                args={"skills": skill_count, "examples": example_count},
                source="direct",
                raw_text=trimmed,
            )
            self.orchestrator.confirmations.request(
                tool_spec=spec,
                tool_call=call,
                gate=GateDecision(Decision.CONFIRM, "Confirm removing all learned entries"),
            )
            noun = "entry" if total == 1 else "entries"
            self.output_fn(
                f"Confirm: remove all {total} learned {noun} ({skill_count} from lane_skills.jsonl, {example_count} from brain_examples.jsonl). "
                "Type yes to remove them. Anything else cancels."
            )
            return

        if normalize_sentence(rest) == "last":
            kind, sentence = brain.forget_last()
            if kind is None:
                self.output_fn("Removed 0 entries. No learned actions or learned phrases found.")
            else:
                label = "learned action" if kind == "action" else "learned phrase"
                self.output_fn(f"Removed 1 {label} ('{sentence}').")
            return

        removed_skills, removed_examples = brain.forget_sentence(normalize_sentence(rest))
        total = removed_skills + removed_examples
        if total == 0:
            self.output_fn("No learned entry for that sentence.")
            return
        noun = "entry" if total == 1 else "entries"
        self.output_fn(
            f"Removed {total} learned {noun} ({removed_skills} from lane_skills.jsonl, {removed_examples} from brain_examples.jsonl)."
        )

    def _handle_history_command(self, cmd: str):
        tokens = cmd.split()
        limit = 10
        if len(tokens) > 1:
            try:
                limit = int(tokens[1])
                if limit < 1 or limit > 50:
                    self.output_fn("Usage: history [N] (N must be a positive integer between 1 and 50)")
                    return
            except ValueError:
                self.output_fn("Usage: history [N] (N must be a positive integer)")
                return

        if self.orchestrator.history is None:
            self.output_fn("History is unavailable.")
            return

        entries = self.orchestrator.history.get_recent(limit=limit)
        if not entries:
            self.output_fn("No history yet.")
            return

        header = f"{'Time':<19} {'Tool':<15} {'Level':<10} {'Asked':<6} {'Result':<6} {'Message'}"
        separator = f"{'-'*19} {'-'*15} {'-'*10} {'-'*6} {'-'*6} {'-'*50}"
        self.output_fn(header)
        self.output_fn(separator)
        for e in entries:
            try:
                dt = datetime.fromisoformat(e.timestamp)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                local_dt = dt.astimezone()
                time_str = local_dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                time_str = str(e.timestamp)[:19]

            tool_str = e.tool
            level_str = e.level or "unknown"
            if e.confirmed == 1:
                asked_str = "yes"
            elif e.confirmed == 0:
                asked_str = "no"
            else:
                asked_str = "-"

            res_str = "ok" if e.ok else "failed"
            clean_msg = " ".join((e.message or "").split())
            msg_cut = clean_msg[:50]
            self.output_fn(f"{time_str:<19} {tool_str:<15} {level_str:<10} {asked_str:<6} {res_str:<6} {msg_cut}")

    def cancel_pending(self) -> None:
        """Cancels any pending confirmation without executing anything."""
        if self.orchestrator.has_pending():
            self.orchestrator.confirmations.cancel_pending()

    def request_stop(self) -> str:
        """Requests cooperative cancellation through the existing orchestrator stop flag."""
        msg = self.orchestrator.request_stop()
        if "Stop requested" in msg:
            return "Stop requested. Any running actions will be halted."
        return msg

    def get_prompt(self) -> str:
        """Returns the exact prompt label matching any pending confirmation state."""
        pending = self.orchestrator.confirmations.get_pending()
        has_pending = pending is not None
        pending_tool = pending.tool if pending is not None else ""
        if pending_tool == LEARN_CONFIRM_TOOL:
            return "Did that do what you wanted? (yes/no)> "
        if pending_tool == INFO_LEARN_CONFIRM_TOOL:
            return "Was that answer right? (yes/no)> "
        if has_pending:
            return "confirm (yes/no)> "
        return "loca> "

    def handle_line(self, line: str) -> bool:
        """Processes one typed line through the single shared LOCA pipeline.

        Returns True when the user typed exit or quit, False otherwise.
        """
        pending = self.orchestrator.confirmations.get_pending()
        has_pending = pending is not None
        pending_tool = pending.tool if pending is not None else ""
        is_learn_pending = pending_tool in (
            LEARN_CONFIRM_TOOL,
            INFO_LEARN_CONFIRM_TOOL,
            FORGET_ALL_CONFIRM_TOOL,
            SCREEN_CONSENT_CONFIRM_TOOL,
        )

        trimmed = line.strip()
        if trimmed in {"exit", "quit"}:
            self.cancel_pending()
            self.output_fn("Goodbye!")
            return True

        if is_learn_pending:
            if pending_tool == INFO_LEARN_CONFIRM_TOOL and trimmed.lower() == "details":
                self._handle_details_command()
                return False
            status, resolved_action = self.orchestrator.confirmations.resolve(trimmed or "no")
            brain = getattr(self.orchestrator, "brain", None)
            if pending_tool == SCREEN_CONSENT_CONFIRM_TOOL:
                if status == ResolveStatus.CONFIRMED and resolved_action is not None:
                    self._get_consent_store().grant_screen_consent()
                    goal = str(resolved_action.args.get("goal", "")).strip()
                    if goal:
                        try:
                            run_res, run_skip = self.orchestrator.run_calls(
                                [ToolCall(tool="use_screen", args={"goal": goal}, source="brain")]
                            )
                        except KeyboardInterrupt:
                            self.orchestrator.request_stop()
                            run_res, run_skip = [Result(ok=False, message="Stopped by user.")], 0
                        except Exception:
                            self._handle_unexpected_error()
                            return False
                        self._display_results(run_res, run_skip)
                        self._emit_model_calls_used()
                elif status == ResolveStatus.EXPIRED and trimmed.lower() == "yes":
                    self.output_fn("Screen reading consent expired. Nothing was read.")
                else:
                    self.output_fn("Screen reading consent not granted. Nothing was read.")
            elif pending_tool == FORGET_ALL_CONFIRM_TOOL:
                if status == ResolveStatus.CONFIRMED:
                    rem_s, rem_e = brain.forget_all() if brain is not None else (0, 0)
                    rem_total = rem_s + rem_e
                    noun = "entry" if rem_total == 1 else "entries"
                    self.output_fn(
                        f"Removed {rem_total} learned {noun} ({rem_s} from lane_skills.jsonl, {rem_e} from brain_examples.jsonl)."
                    )
                elif status == ResolveStatus.EXPIRED and trimmed.lower() == "yes":
                    self.output_fn("Confirmation expired. Nothing was removed.")
                else:
                    self.output_fn("Cancelled. Nothing was removed.")
            elif pending_tool == INFO_LEARN_CONFIRM_TOOL:
                if status == ResolveStatus.CONFIRMED and resolved_action is not None:
                    target_tool = resolved_action.args.get("target_tool", "")
                    target_args = resolved_action.args.get("tool_args", {})
                    saved = False
                    if brain is not None:
                        saved = brain.save_confirmed_info(
                            sentence=resolved_action.raw_text,
                            tool_name=target_tool,
                            args=target_args if isinstance(target_args, dict) else {},
                        )
                    if saved:
                        label = "learned action" if target_tool == "run_read_action" else "learned phrase"
                        self.output_fn(f"Saved as a {label}.")
                    else:
                        self.output_fn("Not saved.")
                elif status == ResolveStatus.EXPIRED and trimmed.lower() == "yes":
                    self.output_fn("Timed out, not saved.")
                else:
                    self.output_fn("Not saved.")
            else:
                if status == ResolveStatus.CONFIRMED and resolved_action is not None:
                    saved = False
                    if brain is not None:
                        saved = brain.record_confirmed_change(
                            sentence=resolved_action.raw_text,
                            script=resolved_action.args.get("script", ""),
                            purpose=resolved_action.args.get("purpose", ""),
                        )
                    self.output_fn("Saved as a learned action." if saved else "Not saved.")
                elif status == ResolveStatus.EXPIRED and trimmed.lower() == "yes":
                    self.output_fn("Timed out, not saved.")
                else:
                    self.output_fn("Not saved.")
            return False

        if not trimmed:
            if has_pending:
                self.orchestrator.resolve_confirmation("no")
                self.output_fn("Cancelled. Nothing was run.")
            return False

        if has_pending:
            was_change_action = pending.tool == "run_change_action"
            raw_sentence = pending.raw_text
            pending_script = pending.args.get("script", "")
            pending_purpose = pending.args.get("purpose", "")
            if trimmed.lower() == "yes":
                try:
                    res = self.orchestrator.resolve_confirmation("yes")
                except Exception:
                    self._handle_unexpected_error()
                    return False
                self._remember_raw_result(res)
                if res.message:
                    self.output_fn(res.message)
                brain = getattr(self.orchestrator, "brain", None)
                exit_code = res.data.get("exit_code") if isinstance(res.data, dict) else None
                err_text = (res.data.get("stderr") or "").strip() if isinstance(res.data, dict) else ""
                if (
                    was_change_action
                    and res.ok
                    and exit_code == 0
                    and not err_text
                    and raw_sentence
                    and brain is not None
                    and getattr(brain, "enabled", False)
                    and getattr(brain, "skill_store", None) is not None
                ):
                    learn_spec = ToolSpec(
                        name=LEARN_CONFIRM_TOOL,
                        description="Confirm whether a state-changing action worked as intended.",
                        params=(),
                        level=Level.CRITICAL,
                        handler=lambda: Result(ok=True, message=""),
                        agent="console",
                    )
                    learn_call = ToolCall(
                        tool=LEARN_CONFIRM_TOOL,
                        args={"script": pending_script, "purpose": pending_purpose},
                        source=pending.source,
                        raw_text=raw_sentence,
                    )
                    self.orchestrator.confirmations.request(
                        tool_spec=learn_spec,
                        tool_call=learn_call,
                        gate=GateDecision(Decision.CONFIRM, "Confirm learned action outcome"),
                    )
            else:
                self.orchestrator.resolve_confirmation("no")
                self.output_fn("Cancelled. Nothing was run.")
            return False

        if trimmed in {"help", "tools"}:
            self._print_tools_table()
            return False

        if trimmed.lower() == "details":
            self._handle_details_command()
            return False

        if trimmed.lower() == "privacy":
            for line_out in PRIVACY_SUMMARY_LINES:
                self.output_fn(line_out)
            return False

        if trimmed.lower() == "revoke screen consent":
            revoked = self._get_consent_store().revoke_screen_consent()
            self.output_fn(
                "Screen reading consent revoked." if revoked else "No screen reading consent was recorded."
            )
            return False

        if trimmed.lower() == "revoke gui consent":
            revoked = self._get_consent_store().revoke_gui_consent()
            self.output_fn(
                "GUI actions consent revoked." if revoked else "No GUI actions consent was recorded."
            )
            return False

        if trimmed.lower() == "forget" or trimmed.lower().startswith("forget "):
            self._handle_forget_command(trimmed)
            return False

        if trimmed in {"brain", "brain status"}:
            core_agent = self.orchestrator.registry._agents.get("core")
            if core_agent and hasattr(core_agent, "settings"):
                for line_out in core_agent.settings.provider_status_lines():
                    self.output_fn(line_out)
            brain = getattr(self.orchestrator, "brain", None)
            if brain is not None:
                online_str = "yes" if brain.online_check_fn() else "no"
                enabled_str = "yes" if brain.enabled else "no"
                prov = brain.provider
                key_str = "yes" if (prov and getattr(prov, "api_key", None)) else "no"
                model_str = getattr(prov, "model", "") or "not set"
                today_calls = brain.quota.today_calls
                max_cpd = brain.quota.max_calls_per_day
                min_calls = brain.quota.get_minute_call_count()
                max_cpm = brain.quota.max_calls_per_minute
                today_tokens = brain.quota.today_tokens
                max_tpd = brain.quota.max_tokens_per_day
                min_tokens = brain.quota.get_minute_token_count()
                max_tpm = brain.quota.max_tokens_per_minute
                learned_count = brain.get_learned_count()

                self.output_fn(f"Enabled: {enabled_str}")
                self.output_fn(f"Online: {online_str}")
                self.output_fn(f"Provider: groq")
                self.output_fn(f"Model: {model_str}")
                self.output_fn(f"Key present: {key_str}")
                self.output_fn(f"Calls today: {today_calls} of {max_cpd}")
                self.output_fn(f"Calls this minute: {min_calls} of {max_cpm}")
                self.output_fn(f"Tokens today: {today_tokens} of {max_tpd}")
                self.output_fn(f"Tokens this minute: {min_tokens} of {max_tpm}")
                self.output_fn(f"Learned examples: {learned_count}")
                wait_s = brain.quota.get_minute_wait_seconds()
                if wait_s > 0:
                    self.output_fn(f"Next call possible in: {wait_s} s")
                else:
                    self.output_fn("Next call possible: now")
            return False

        if trimmed == "stop":
            self.output_fn(self.request_stop())
            return False

        if trimmed == "history" or trimmed.startswith("history "):
            self._handle_history_command(trimmed)
            return False

        if trimmed.startswith("run ") or trimmed == "run":
            try:
                tool_name, args = parse_run_command(trimmed)
            except ValueError as e:
                self.output_fn(str(e))
                return False
            except Exception as e:
                self.output_fn(f"Command parse error: {e}")
                return False

            call = ToolCall(tool=tool_name, args=args, source="direct")
            try:
                res = self.orchestrator.execute(call, raw_text=trimmed)
            except KeyboardInterrupt:
                self.orchestrator.request_stop()
                res = Result(ok=False, message="Stopped by user.", tool=tool_name, duration_ms=0)
            except Exception:
                self._handle_unexpected_error()
                return False
            self._display_results([res], 0)
            self._maybe_request_screen_consent([res])
            return False

        # Unrecognized commands flow through orchestrator handle_text
        self._maybe_show_cloud_notice(trimmed)
        try:
            results, skipped = self.orchestrator.handle_text(trimmed)
        except KeyboardInterrupt:
            self.orchestrator.request_stop()
            results = [Result(ok=False, message="Stopped by user.")]
            skipped = 0
        except Exception:
            self._handle_unexpected_error()
            return False
        self._display_results(results, skipped)
        self._emit_model_calls_used()
        self._maybe_request_screen_consent(results)
        brain = getattr(self.orchestrator, "brain", None)
        pending_info = (
            brain.pop_pending_info_learn()
            if brain is not None and hasattr(brain, "pop_pending_info_learn")
            else None
        )
        if pending_info is not None and not self.orchestrator.has_pending():
            info_sentence, info_tool, info_args = pending_info
            info_spec = ToolSpec(
                name=INFO_LEARN_CONFIRM_TOOL,
                description="Confirm whether the information answer was right before saving.",
                params=(),
                level=Level.CRITICAL,
                handler=lambda: Result(ok=True, message=""),
                agent="console",
            )
            info_call = ToolCall(
                tool=INFO_LEARN_CONFIRM_TOOL,
                args={"target_tool": info_tool, "tool_args": dict(info_args)},
                source="brain",
                raw_text=info_sentence,
            )
            self.orchestrator.confirmations.request(
                tool_spec=info_spec,
                tool_call=info_call,
                gate=GateDecision(Decision.CONFIRM, "Confirm learned answer outcome"),
            )
        return False

    def start(self):
        """Starts the interactive console loop."""
        silence_console_info("loca")
        while True:
            prompt_str = self.get_prompt()
            try:
                line = self.input_fn(prompt_str)
            except EOFError:
                self.cancel_pending()
                self.output_fn("\nGoodbye!")
                break
            except KeyboardInterrupt:
                self.cancel_pending()
                self.orchestrator.request_stop()
                for handler in list(logging.getLogger("loca").handlers):
                    try:
                        handler.flush()
                    except Exception:
                        pass
                self.output_fn("\nLOCA stopped.")
                break

            try:
                if self.handle_line(line):
                    break
            except KeyboardInterrupt:
                self.cancel_pending()
                self.orchestrator.request_stop()
                for handler in list(logging.getLogger("loca").handlers):
                    try:
                        handler.flush()
                    except Exception:
                        pass
                self.output_fn("\nLOCA stopped.")
                break
