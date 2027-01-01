"""Internal action agent exposing run_read_action and run_change_action.

These two tools are NEVER included in the AI model's tool declarations.
Both re-classify scripts with ActionPolicy as defense in depth before executing
through ActionRunner. Built in Prompt 9B.
"""

from typing import Any, Sequence

from loca.agents.action_runner import ActionRunner
from loca.core.answers import redact_for_answer
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.skills import SkillStore
from loca.safety.action_policy import (
    ActionPolicy,
    CLASS_CHANGE,
    CLASS_NEVER,
    CLASS_READ_ONLY,
    contains_literal_secret,
    is_native_command,
)
from loca.safety.stop import Cancelled, StopFlag

MAX_CONFIRM_SCRIPT_CHARS = 1500
MAX_DISPLAY_STREAM_CHARS = 1500
OUTPUT_TRUNCATED_NOTE = "\n[Output truncated at 64 KB]"


class ActionAgent(Agent):
    """Executes classified read-only and confirmed state-changing PowerShell actions."""

    def __init__(
        self,
        policy: ActionPolicy | None = None,
        runner: ActionRunner | None = None,
        stop_flag: StopFlag | None = None,
        skill_store: SkillStore | None = None,
    ):
        super().__init__(
            name="action",
            description="Executes policy-classified PowerShell scripts through read-only and confirmed lanes.",
        )
        self.policy = policy or ActionPolicy()
        self.runner = runner or ActionRunner()
        self.stop_flag = stop_flag or StopFlag()
        self.skill_store = skill_store

    def _describe_change(self, args: dict[str, Any]) -> str:
        """Builds detailed critical confirmation text with prefixed script lines, classifier commands, AI purpose, and secret warning."""
        script = str(args.get("script") or "")
        purpose = str(args.get("purpose") or "").strip()[:120]
        classification = self.policy.classify(script)
        cmds_text = ", ".join(classification.commands) if classification.commands else "none detected"
        normalized_script = script.replace("\r\n", "\n").replace("\r", "\n")
        prefixed_script = "\n".join(f"  | {line}" for line in normalized_script.split("\n"))
        desc = (
            f"The AI wants to run this PowerShell script:\n{prefixed_script}\n"
            f"LOCA found these commands: {cmds_text} "
            f"| AI says: '{purpose}' (written by the AI, may be wrong). "
            f"This can change your system and may not be undoable."
        )
        if contains_literal_secret(script):
            desc = f"{desc} WARNING: this script contains a password or key written by the AI."
        return desc

    def _cap_stream_text(self, text: str) -> str:
        cleaned = (text or "").strip()
        if len(cleaned) > MAX_DISPLAY_STREAM_CHARS:
            return cleaned[:MAX_DISPLAY_STREAM_CHARS] + "... [truncated]"
        return cleaned

    def _redact_and_cap_error(self, text: str) -> str:
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        return redact_for_answer(cleaned, max_chars=MAX_DISPLAY_STREAM_CHARS).text

    def _format_run_output(self, script_res: Any, used_native: bool = False) -> Result:
        out_clean = self._cap_stream_text(getattr(script_res, "stdout", "") or "")
        err_clean = self._redact_and_cap_error(getattr(script_res, "stderr", "") or "")

        if out_clean and err_clean:
            output_text = f"stdout: {out_clean} | stderr: {err_clean}"
        elif err_clean:
            output_text = f"stderr: {err_clean}"
        elif out_clean:
            output_text = out_clean
        else:
            output_text = "none"

        if getattr(script_res, "truncated", False):
            output_text = f"{output_text}{OUTPUT_TRUNCATED_NOTE}"

        exit_code = int(getattr(script_res, "exit_code", -1))
        has_problem = (not script_res.ok) or (exit_code != 0) or bool(err_clean)

        if has_problem:
            if exit_code == -1 and getattr(script_res, "error", None):
                msg = (
                    f"{script_res.error}\n"
                    f"The script reported a problem (exit code {exit_code}). Output: {output_text}"
                )
            else:
                msg = f"The script reported a problem (exit code {exit_code}). Output: {output_text}"
            ok = False
        elif not out_clean:
            msg = "The script produced no output. That does not prove it did what you asked."
            ok = False
        else:
            msg = f"The script finished (exit code 0). That does not prove it did what you asked. Output: {output_text}"
            ok = True

        if used_native and not out_clean and not err_clean:
            msg = f"{msg}\nNative commands can fail without an error code; check the result yourself."

        return Result(
            ok=ok,
            message=msg,
            data={
                "exit_code": exit_code,
                "stdout": out_clean,
                "stderr": err_clean,
                "duration_ms": getattr(script_res, "duration_ms", 0),
                "used_native": used_native,
            },
            verified=True,
            needs_device_check=False,
        )

    def _resolve_sentence(self, script: str) -> str:
        if self.skill_store is not None and hasattr(self.skill_store, "lookup_script_sentence"):
            return self.skill_store.lookup_script_sentence(script)
        return ""

    def run_read_action(self, script: str, purpose: str = "") -> Result:
        """Runs a strictly verified READ-ONLY PowerShell script without modifying system state."""
        classification = self.policy.classify(script)
        sentence = self._resolve_sentence(script)
        if classification.action_class == CLASS_NEVER:
            reason = "; ".join(classification.reasons) or "safety policy violation"
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=CLASS_NEVER,
                    reasons=classification.reasons,
                    decision="blocked_never",
                )
            return Result(ok=False, message=f"That action is blocked for safety ({reason}). Nothing was run.")

        if classification.action_class != CLASS_READ_ONLY:
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=classification.action_class,
                    reasons=classification.reasons,
                    decision="refused_non_read",
                )
            return Result(ok=False, message="Refused: run_read_action only accepts read-only scripts.")

        return self._execute_and_format(script, classification, CLASS_READ_ONLY, sentence=sentence)

    def run_change_action(self, script: str, purpose: str = "") -> Result:
        """Runs a state-changing PowerShell script only after explicit confirmation."""
        classification = self.policy.classify(script)
        sentence = self._resolve_sentence(script)
        if classification.action_class == CLASS_NEVER:
            reason = "; ".join(classification.reasons) or "safety policy violation"
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=CLASS_NEVER,
                    reasons=classification.reasons,
                    decision="blocked_never",
                )
            return Result(ok=False, message=f"That action is blocked for safety ({reason}). Nothing was run.")

        if len(script) > MAX_CONFIRM_SCRIPT_CHARS:
            return Result(ok=False, message="Refused: Script is too long to review safely.")

        return self._execute_and_format(script, classification, CLASS_CHANGE, sentence=sentence)

    def _execute_and_format(
        self,
        script: str,
        classification: Any,
        action_class: str,
        sentence: str = "",
    ) -> Result:
        """Executes script via ActionRunner with cancellation logging and honest result formatting."""
        try:
            run_res = self.runner.run(script, stop_flag=self.stop_flag)
        except Cancelled:
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=action_class,
                    reasons=classification.reasons,
                    decision="cancelled",
                )
            raise

        used_native = any(is_native_command(c) for c in classification.commands)
        result = self._format_run_output(run_res, used_native=used_native)
        if self.skill_store is not None:
            self.skill_store.log_action(
                sentence=sentence,
                script=script,
                action_class=action_class,
                reasons=classification.reasons,
                decision="executed" if result.ok else "failed",
                exit_code=run_res.exit_code,
                duration_ms=run_res.duration_ms,
                stdout=getattr(run_res, "stdout", "") or "",
                stderr=getattr(run_res, "stderr", "") or "",
            )
        return result

    def tools(self) -> Sequence[ToolSpec]:
        common_params = (
            ParamSpec(
                name="script",
                type="str",
                description="PowerShell script text to execute.",
                required=True,
                maximum=4000,
            ),
            ParamSpec(
                name="purpose",
                type="str",
                description="Short plain-language summary of what the script does.",
                required=False,
                default="not specified",
            ),
        )
        return (
            ToolSpec(
                name="run_read_action",
                description="Executes a verified read-only PowerShell script locally without modifying system state.",
                level=Level.SAFE,
                handler=self.run_read_action,
                agent=self.name,
                phrases=(),
                params=common_params,
            ),
            ToolSpec(
                name="run_change_action",
                description="Executes a state-changing PowerShell script locally only after explicit user confirmation.",
                level=Level.CRITICAL,
                handler=self.run_change_action,
                agent=self.name,
                phrases=(),
                params=common_params,
                describe=self._describe_change,
            ),
        )
