"""AI brain core coordinator for LOCA using Groq function calling.

Orchestrates tool declarations, replay caching (learned phrases),
quota checking, online gateway gating, one-round proposing, and safety checks.
Built in Prompt 9A.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Sequence

from loca.agents.network_backend import is_online
from loca.core.answers import (
    ANSWER_SYSTEM_INSTRUCTION,
    SENSITIVE_REFUSAL_NOTE,
    build_answer_user_message,
    get_result_limit,
    qualifies_for_answer,
    redact_for_answer,
)
from loca.core.llm_client import BrainProvider, BrainResult, Provider, ToolCallProposal
from loca.core.models import Level, Result, ToolCall, ToolSpec
from loca.core.quota import QuotaGuard
from loca.core.registry import ArgError, Registry
from loca.core.shortlist import DEFAULT_SHORTLIST_SIZE, shortlist
from loca.core.skills import (
    SkillStore,
    clear_all_entries_from_jsonl,
    count_entries_in_jsonl,
    last_entry_info,
    normalize_sentence,
    remove_last_entry_from_jsonl,
    remove_sentence_from_jsonl,
)
from loca.safety.action_policy import ActionPolicy, CLASS_CHANGE, CLASS_NEVER, CLASS_READ_ONLY
from loca.utils.config import DEFAULT_ANSWER_MAX_OUTPUT_CHARS, DEFAULT_ANSWER_TOOLS

logger = logging.getLogger("loca")

SYSTEM_INSTRUCTION = (
    "You control a Windows laptop through the listed tools only. "
    "Pick the tool(s) that match the user's request. "
    "Include only the parameters the user's request actually needs. "
    "Leave out any parameter the user did not mention, and never set include_dev_folders. "
    "If no tool fits, you may use run_action with a minimal PowerShell script; never claim it was done. "
    "Never invent passwords, names, addresses or other values the user did not give; ask ONE short question instead. "
    "If nothing fits, say plainly that you cannot do it. "
    "Ask ONE short question only if the request truly has two different meanings. "
    "Never claim an action was done. Do not invent tools. "
    "The user may write in English, Tamil or Tanglish. "
    "Use a listed tool only if its output directly and completely answers the request. "
    "If a tool would only give a partial or related view (for example a top-N list when the user asks whether one specific program is running), use run_action with a minimal read-only script that answers exactly. "
    "When asked whether an application is open, count only processes that have a visible window (MainWindowTitle is not empty); a process without a window does not mean the application is open. "
    "If a program or file name looks misspelled, use the most likely correct name. "
    "Every run_action script must print output on every path and must not hide errors with SilentlyContinue or Out-Null unless truly needed. "
    "Any script that creates or modifies a file must first check if the target exists (if so, report it and use a new name unless asked to replace it) and end by verifying with Test-Path and Get-Item to print the full path and size. "
    "For questions about what is on or off in the Windows interface, prefer use_screen when it is enabled instead of guessing registry values."
)

INTERNAL_ACTION_TOOLS: frozenset[str] = frozenset({"run_read_action", "run_change_action"})
MODEL_EXCLUDED_TOOLS: frozenset[str] = INTERNAL_ACTION_TOOLS | frozenset({"critical_demo", "wait", "ping"})
MAX_REPLAY_LINES = 500
CLARIFYING_TTL_SECONDS = 120.0


_SETTINGS_SCRIPT_START_RE = re.compile(
    r"""^(?:Write-Output\s+(?:'[^'$;`|]{0,120}'|"[^"$;`|]{0,120}")\s*;\s*)?Start-Process\s+(?:'ms-settings:([^'\"\s]+)'|"ms-settings:([^'\"\s]+)"|ms-settings:([^\s;'\"`|&]+))$""",
    re.IGNORECASE,
)


def extract_settings_slug_from_script(script: str) -> str | None:
    """If script is strictly a single Start-Process ms-settings:<slug> (optionally preceded by literal Write-Output), return validated slug."""
    if not isinstance(script, str):
        return None
    trimmed = script.strip()
    if not trimmed or "\n" in trimmed or "\r" in trimmed or "`" in trimmed or "$" in trimmed or "|" in trimmed:
        return None
    m = _SETTINGS_SCRIPT_START_RE.match(trimmed)
    if not m:
        return None
    raw_slug = m.group(1) or m.group(2) or m.group(3) or ""
    from loca.agents.launcher import LaunchError, validate_settings_slug
    try:
        return validate_settings_slug(raw_slug)
    except LaunchError:
        return None


def strip_none_args(args: Any) -> Any:
    """Drops entries whose value is None (JSON null) from an argument dictionary."""
    if not isinstance(args, dict):
        return args
    return {k: v for k, v in args.items() if v is not None}


def format_args_summary(args: dict[str, Any]) -> str:
    """Formats argument dictionary into human-readable k=v string, omitting None values."""
    if not args:
        return ""
    parts = []
    for k, v in args.items():
        if v is None:
            continue
        parts.append(f"{k}={v}")
    return " ".join(parts)


@dataclass
class BrainExecutionPlan:
    calls: list[ToolCall]
    display_message: str | None = None
    is_learned: bool = False
    is_clarifying: bool = False
    tokens_used: int = 0
    error_message: str | None = None


class Brain:
    """Coordinates online brain fallback, quota enforcement, and learned replay."""

    def __init__(
        self,
        registry: Registry,
        provider: BrainProvider | None = None,
        quota_guard: QuotaGuard | None = None,
        enabled: bool = False,
        declaration_mode: str = "compact",
        disabled_tools: set[str] | None = None,
        examples_file: Path | None = None,
        online_check_fn: Callable[[], bool] | None = None,
        action_policy: ActionPolicy | None = None,
        skill_store: SkillStore | None = None,
        lane_enabled: bool = False,
        answer_from_results: bool | None = None,
        answer_max_output_chars: int | None = None,
        answer_tools: Sequence[str] | None = None,
        tool_shortlist_enabled: bool | None = None,
        tool_shortlist_size: int | None = None,
    ):
        self.registry = registry
        self.provider: Provider | None = provider
        self.quota = quota_guard or QuotaGuard()
        self.enabled = enabled
        self.declaration_mode = declaration_mode if declaration_mode in ("compact", "full") else "compact"
        self.disabled_tools = set(disabled_tools or ())
        self.online_check_fn = online_check_fn or is_online
        self.action_policy = action_policy
        self.skill_store = skill_store
        self.lane_enabled = bool(lane_enabled)

        core_agent = getattr(registry, "_agents", {}).get("core") if registry is not None else None
        core_settings = getattr(core_agent, "settings", None) if core_agent is not None else None
        brain_cfg = getattr(core_settings, "brain", None) if core_settings is not None else None

        if answer_from_results is not None:
            self.answer_from_results = bool(answer_from_results)
        else:
            self.answer_from_results = bool(getattr(brain_cfg, "answer_from_results", False))

        if answer_max_output_chars is not None:
            self.answer_max_output_chars = max(1, min(int(answer_max_output_chars), 6000))
        else:
            cfg_max = getattr(brain_cfg, "answer_max_output_chars", DEFAULT_ANSWER_MAX_OUTPUT_CHARS)
            self.answer_max_output_chars = max(1, min(int(cfg_max), 6000))

        if answer_tools is not None:
            self.answer_tools = tuple(answer_tools)
        else:
            cfg_tools = getattr(brain_cfg, "answer_tools", DEFAULT_ANSWER_TOOLS)
            self.answer_tools = tuple(cfg_tools)

        if tool_shortlist_enabled is not None:
            self.tool_shortlist_enabled = bool(tool_shortlist_enabled)
        else:
            self.tool_shortlist_enabled = bool(getattr(brain_cfg, "tool_shortlist_enabled", True))

        if tool_shortlist_size is not None:
            self.tool_shortlist_size = max(1, min(int(tool_shortlist_size), 100))
        else:
            self.tool_shortlist_size = max(1, min(int(getattr(brain_cfg, "tool_shortlist_size", DEFAULT_SHORTLIST_SIZE)), 100))

        self._recent_tools: list[str] = []
        self._last_model_calls: int = 0
        self.stop_flag: Any = None
        self.wait_output_fn: Callable[[str], None] | None = None

        if examples_file is not None:
            self.examples_file = Path(examples_file)
        else:
            root = Path(__file__).resolve().parent.parent.parent
            self.examples_file = root / "data" / "brain_examples.jsonl"

        self._lock = threading.Lock()
        # Memory of exactly one recent clarifying question: (question_text, timestamp)
        self._last_clarifying: tuple[str, float] | None = None
        # Metadata from last Brain.handle plan for optional second-round answer step
        self._last_plan_meta: tuple[str, dict[str, Any], bool, str | None] | None = None
        # Pending information-call learn candidate requiring explicit user confirmation ("Was that answer right?")
        self._pending_info_learn: tuple[str, str, dict[str, Any]] | None = None
        # True when last run_action proposal was converted to SAFE open_settings_page (never offer for learning)
        self._last_converted_from_action: bool = False

    def get_learned_count(self) -> int:
        """Returns the number of valid learned examples in the replay cache."""
        if not self.examples_file.exists():
            return 0
        count = 0
        try:
            with open(self.examples_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        count += 1
        except Exception:
            pass
        return count

    def get_declarations(self, sentence: str | None = None) -> list[dict[str, Any]]:
        """Generates OpenAI-compatible function declarations for registered tools.

        When `sentence` is provided and `tool_shortlist_enabled` is True, returns
        only the shortlisted subset of declarations for that request.
        """
        decls: list[dict[str, Any]] = []
        scoring_items: list[Any] = []
        decls_by_name: dict[str, dict[str, Any]] = {}
        for tool in self.registry.tools():
            # Exclude BLOCKED, disabled, internal action-lane tools, and excluded debug/core tools
            if tool.level == Level.BLOCKED or tool.name in self.disabled_tools or tool.name in MODEL_EXCLUDED_TOOLS:
                continue

            desc = tool.description
            if self.declaration_mode == "compact":
                # First sentence up to 120 chars
                first_sentence = desc.split(".")[0] + "." if "." in desc else desc
                desc = first_sentence[:120]

            props: dict[str, Any] = {}
            for p in tool.params:
                p_desc = p.description
                if self.declaration_mode == "compact":
                    p_desc = p_desc[:60]

                type_map = {
                    "int": "integer",
                    "float": "number",
                    "bool": "boolean",
                    "str": "string",
                    "choice": "string",
                    "path": "string",
                }
                prop: dict[str, Any] = {
                    "type": type_map.get(p.type, "string"),
                    "description": p_desc,
                }
                if p.choices:
                    prop["enum"] = list(p.choices)
                if p.type in ("int", "float"):
                    if p.minimum is not None:
                        prop["minimum"] = p.minimum
                    if p.maximum is not None:
                        prop["maximum"] = p.maximum
                elif p.type == "str" and p.maximum is not None:
                    max_chars = int(p.maximum)
                    prop["maxLength"] = max_chars
                    if str(max_chars) not in p_desc:
                        suffix = f" (max length {max_chars} chars)"
                        prop["description"] = f"{p_desc}{suffix}" if self.declaration_mode != "compact" else p_desc[: max(0, 60 - len(suffix))] + suffix

                props[p.name] = prop

            required_list = [p.name for p in tool.params if p.required]

            decl_item = {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": desc,
                    "parameters": {
                        "type": "object",
                        "properties": props,
                        "required": required_list,
                    },
                },
            }
            decls.append(decl_item)
            scoring_items.append(tool)
            decls_by_name[tool.name] = decl_item

        if self.lane_enabled and self.action_policy is not None:
            ra_decl = {
                "type": "function",
                "function": {
                    "name": "run_action",
                    "description": (
                        "Use only when no other tool fits; never for reading Settings toggles from registry or opening settings pages, apps, folders or URIs. "
                        "Write a short Windows PowerShell script."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "script": {
                                "type": "string",
                                "maxLength": 4000,
                                "description": "Short Windows PowerShell script (maximum length 4000 characters).",
                            },
                            "purpose": {
                                "type": "string",
                                "maxLength": 120,
                                "description": "Brief description of what the script does (maximum length 120 characters).",
                            },
                        },
                        "required": ["script"],
                    },
                },
            }
            decls.append(ra_decl)
            scoring_items.append(ra_decl)
            decls_by_name["run_action"] = ra_decl

        if sentence is not None and self.tool_shortlist_enabled:
            picked = shortlist(
                sentence=sentence,
                registry_specs=scoring_items,
                recent_tools=self._recent_tools,
                k=self.tool_shortlist_size,
            )
            result_decls: list[dict[str, Any]] = []
            for item in picked:
                nm = item["function"]["name"] if isinstance(item, dict) else item.name
                if nm in decls_by_name:
                    result_decls.append(decls_by_name[nm])
            return result_decls
        return decls

    def _check_replay_cache(self, normalized: str) -> ToolCall | None:
        """Looks up normalized sentence in replay cache; validates tool & arguments."""
        if not self.examples_file.exists():
            return None

        try:
            with open(self.examples_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    if normalize_sentence(str(entry.get("sentence", ""))) == normalized and entry.get("outcome") == "ok":
                        tool_name = entry.get("tool")
                        args = entry.get("args", {})
                        if not tool_name or not isinstance(args, dict):
                            continue

                        # Check tool still exists, not disabled, not BLOCKED, and not non-replayable
                        spec = self.registry.get(tool_name)
                        if spec is None or spec.level == Level.BLOCKED or spec.name in self.disabled_tools or spec.name == "use_screen":
                            continue

                        # Validate arguments (strip None/null entries from old cache entries too)
                        try:
                            cleaned = self.registry.validate_args(spec, strip_none_args(args))
                            return ToolCall(tool=tool_name, args=strip_none_args(cleaned), source="brain")
                        except ArgError:
                            continue
        except Exception as e:
            logger.warning("Error reading replay cache: %s", e)

        return None

    def _write_brain_example(self, sentence: str, tool_name: str, args: dict[str, Any]) -> None:
        """Atomically appends one learned phrase entry to brain_examples.jsonl with MAX_REPLAY_LINES cap."""
        normalized = normalize_sentence(sentence)
        if not normalized or not tool_name:
            return
        with self._lock:
            try:
                self.examples_file.parent.mkdir(parents=True, exist_ok=True)
                lines: list[str] = []
                if self.examples_file.exists():
                    with open(self.examples_file, "r", encoding="utf-8") as f:
                        lines = [l for l in f if l.strip()]

                new_entry = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "sentence": normalized,
                    "tool": tool_name,
                    "args": strip_none_args(dict(args)),
                    "outcome": "ok",
                }
                new_line = json.dumps(new_entry) + "\n"
                lines.append(new_line)

                if len(lines) > MAX_REPLAY_LINES:
                    lines = lines[-MAX_REPLAY_LINES:]

                tmp_path = self.examples_file.parent / f"examples.tmp.{os.getpid()}.{time.time_ns()}"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.writelines(lines)
                os.replace(tmp_path, self.examples_file)
            except Exception as e:
                logger.warning("Could not record brain example: %s", e)

    def record_success(self, sentence: str, tool_name: str, args: dict[str, Any]):
        """Records non-information tool successes automatically; stages information results for confirmation.

        Information results (tools in answer_tools or run_read_action) and CHANGE scripts
        are NOT saved automatically; Console confirms before saving.
        """
        normalized = normalize_sentence(sentence)
        if not normalized or not tool_name:
            return

        if tool_name in ("run_change_action", "use_screen"):
            return

        with self._lock:
            if tool_name not in INTERNAL_ACTION_TOOLS:
                self._recent_tools = [tool_name, *[t for t in self._recent_tools if t != tool_name]][:3]
            was_learned = bool(self._last_plan_meta[2]) if self._last_plan_meta is not None else False
            is_info = tool_name == "run_read_action" or tool_name in set(self.answer_tools)

        if is_info:
            if not was_learned:
                with self._lock:
                    self._pending_info_learn = (sentence, tool_name, strip_none_args(dict(args)))
            return

        self._write_brain_example(sentence, tool_name, args)

    def pop_pending_info_learn(self) -> tuple[str, str, dict[str, Any]] | None:
        """Returns and clears the staged information-call learn candidate, if any."""
        with self._lock:
            item = self._pending_info_learn
            self._pending_info_learn = None
        return item

    def save_confirmed_info(self, sentence: str, tool_name: str, args: dict[str, Any]) -> bool:
        """Saves a user-confirmed information tool or READ-ONLY lane action."""
        normalized = normalize_sentence(sentence)
        if not normalized or not tool_name:
            return False
        if tool_name == "run_read_action":
            script = str(args.get("script", ""))
            if not script.strip() or self.skill_store is None:
                return False
            self.skill_store.record_skill(
                sentence=sentence,
                script=script,
                action_class="READ",
                purpose=str(args.get("purpose", "")),
            )
            return True
        self._write_brain_example(sentence, tool_name, args)
        return True

    def count_all_learned(self) -> tuple[int, int]:
        """Returns (lane_skills_count, brain_examples_count)."""
        skill_count = self.skill_store.count_skills() if self.skill_store is not None else 0
        with self._lock:
            try:
                ex_count = count_entries_in_jsonl(self.examples_file)
            except Exception as e:
                logger.warning("Could not count brain examples: %s", e)
                ex_count = 0
        return skill_count, ex_count

    def forget_all(self) -> tuple[int, int]:
        """Atomically clears all learned actions and learned phrases, returning (skills_removed, examples_removed)."""
        removed_skills = self.skill_store.clear_all_skills() if self.skill_store is not None else 0
        removed_examples = 0
        with self._lock:
            try:
                removed_examples = clear_all_entries_from_jsonl(self.examples_file, "examples.tmp")
            except Exception as e:
                logger.warning("Could not clear brain examples: %s", e)
        return removed_skills, removed_examples

    def record_confirmed_change(self, sentence: str, script: str, purpose: str = "") -> bool:
        """Records a CHANGE action skill ONLY after explicit user confirmation that it worked."""
        normalized = normalize_sentence(sentence)
        if not normalized or not script or not script.strip() or self.skill_store is None:
            return False
        self.skill_store.record_skill(
            sentence=sentence,
            script=script,
            action_class="CHANGE",
            purpose=purpose,
        )
        return True

    def forget_sentence(self, sentence: str) -> tuple[int, int]:
        """Atomically removes exact normalized sentence from lane_skills.jsonl and brain_examples.jsonl."""
        removed_skills = 0
        if self.skill_store is not None:
            removed_skills = self.skill_store.remove_skill(sentence)

        removed_examples = 0
        with self._lock:
            try:
                removed_examples = remove_sentence_from_jsonl(self.examples_file, sentence, "examples.tmp")
            except Exception as e:
                logger.warning("Could not remove brain example: %s", e)
        return removed_skills, removed_examples

    def forget_last(self) -> tuple[str | None, str | None]:
        """Removes the most recently saved learned action or learned phrase atomically.

        Returns (kind, sentence) where kind is 'action', 'phrase', or None if empty.
        """
        def _parse_ts(ts_str: str | None) -> float | None:
            if not ts_str:
                return None
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except Exception:
                return None

        skill_ts_str, skill_sentence = (
            self.skill_store.last_skill_info() if self.skill_store is not None else (None, None)
        )
        with self._lock:
            try:
                ex_ts_str, ex_sentence = last_entry_info(self.examples_file)
            except Exception as e:
                logger.warning("Could not inspect last brain example: %s", e)
                ex_ts_str, ex_sentence = None, None

        if skill_sentence is None and ex_sentence is None:
            return None, None

        choose_skill = False
        if skill_sentence is not None and ex_sentence is None:
            choose_skill = True
        elif skill_sentence is not None and ex_sentence is not None:
            s_epoch = _parse_ts(skill_ts_str)
            e_epoch = _parse_ts(ex_ts_str)
            if s_epoch is not None and e_epoch is not None:
                if s_epoch > e_epoch:
                    choose_skill = True
                elif e_epoch > s_epoch:
                    choose_skill = False
                else:
                    s_mtime = self.skill_store.skills_file.stat().st_mtime_ns if self.skill_store and self.skill_store.skills_file.exists() else 0
                    e_mtime = self.examples_file.stat().st_mtime_ns if self.examples_file.exists() else 0
                    choose_skill = s_mtime >= e_mtime
            else:
                s_mtime = self.skill_store.skills_file.stat().st_mtime_ns if self.skill_store and self.skill_store.skills_file.exists() else 0
                e_mtime = self.examples_file.stat().st_mtime_ns if self.examples_file.exists() else 0
                choose_skill = s_mtime >= e_mtime

        if choose_skill and self.skill_store is not None:
            removed = self.skill_store.remove_last_skill()
            if removed is not None:
                return "action", removed
            return None, None

        with self._lock:
            try:
                removed = remove_last_entry_from_jsonl(self.examples_file, "examples.tmp")
            except Exception as e:
                logger.warning("Could not remove last brain example: %s", e)
                removed = None
        if removed is not None:
            return "phrase", removed
        return None, None

    def _route_action_script(
        self,
        sentence: str,
        script: str,
        purpose: str,
        learned: bool,
        tokens_used: int = 0,
    ) -> BrainExecutionPlan:
        """Classifies a PowerShell script and routes it to NEVER refusal, run_read_action, or run_change_action."""
        if self.action_policy is None:
            return BrainExecutionPlan(
                calls=[],
                error_message="On-the-spot action policy is not configured.",
                tokens_used=tokens_used,
            )

        clean_purpose = str(purpose or "").strip()[:120]
        classification = self.action_policy.classify(script)

        if classification.action_class == CLASS_NEVER:
            reason_str = "; ".join(classification.reasons) or "safety policy violation"
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=CLASS_NEVER,
                    reasons=classification.reasons,
                    decision="blocked_never",
                    learned=learned,
                )
            return BrainExecutionPlan(
                calls=[],
                error_message=f"That action is blocked for safety ({reason_str}). Nothing was run.",
                tokens_used=tokens_used,
            )

        action_args: dict[str, Any] = {"script": script}
        if clean_purpose:
            action_args["purpose"] = clean_purpose

        if classification.action_class == CLASS_READ_ONLY:
            if self.skill_store is not None:
                self.skill_store.remember_script_sentence(script, sentence)
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=CLASS_READ_ONLY,
                    reasons=classification.reasons,
                    decision="learned_read" if learned else "proposed_read",
                    learned=learned,
                )
            disp = "(learned action)" if learned else (
                f"(AI) Running read-only script: {clean_purpose}" if clean_purpose else "(AI) Running read-only script"
            )
            return BrainExecutionPlan(
                calls=[ToolCall(tool="run_read_action", args=action_args, source="brain")],
                display_message=disp,
                is_learned=learned,
                tokens_used=tokens_used,
            )

        # CLASS_CHANGE
        if len(script) > 1500:
            if self.skill_store is not None:
                self.skill_store.log_action(
                    sentence=sentence,
                    script=script,
                    action_class=CLASS_CHANGE,
                    reasons=classification.reasons,
                    decision="refused_too_long",
                    learned=learned,
                )
            return BrainExecutionPlan(
                calls=[],
                error_message="Refused: Script is too long to review safely.",
                tokens_used=tokens_used,
            )

        if self.skill_store is not None:
            self.skill_store.remember_script_sentence(script, sentence)
            self.skill_store.log_action(
                sentence=sentence,
                script=script,
                action_class=CLASS_CHANGE,
                reasons=classification.reasons,
                decision="learned_change" if learned else "proposed_change",
                learned=learned,
            )
        return BrainExecutionPlan(
            calls=[ToolCall(tool="run_change_action", args=action_args, source="brain")],
            display_message="(learned action)" if learned else None,
            is_learned=learned,
            tokens_used=tokens_used,
        )

    def handle(self, raw_sentence: str) -> BrainExecutionPlan:
        """Main entry point: checks replay cache, learned skills, connectivity, quota, and provider."""
        with self._lock:
            self._last_plan_meta = None
            self._last_converted_from_action = False
            self._pending_info_learn = None
        plan = self._handle_impl(raw_sentence)
        if plan is not None and len(plan.calls) == 1:
            c = plan.calls[0]
            with self._lock:
                self._last_plan_meta = (
                    raw_sentence.strip(),
                    dict(c.args),
                    bool(plan.is_learned),
                    plan.display_message,
                )
        return plan

    def answer_from_result(
        self,
        sentence: str,
        tool_name: str,
        ok: bool,
        output_text: str,
    ) -> str | None:
        """Optionally sends a redacted, capped result in a second text-only call to answer the user."""
        with self._lock:
            meta = self._last_plan_meta
            self._last_plan_meta = None

        if meta is not None:
            _, tool_args, is_learned, display_message = meta
        else:
            tool_args, is_learned, display_message = {}, False, None

        if not ok and output_text in ("Stopped by user.",) or "did not stop in time" in output_text or "disabled in config" in output_text or "blocked for safety" in output_text:
            return None

        if not qualifies_for_answer(
            answer_from_results=self.answer_from_results,
            source="brain",
            is_learned=is_learned,
            tool_name=tool_name,
            tool_args=tool_args,
            allowed_tools=self.answer_tools,
            policy=self.action_policy,
        ):
            return None

        raw_view = f"{display_message}\n{output_text}" if display_message and output_text else (display_message or output_text)

        red = redact_for_answer(output_text, max_chars=self.answer_max_output_chars)
        logger.info(
            "Answer redaction: orig_chars=%d redacted_chars=%d sha256=%s too_sensitive=%s",
            red.original_chars,
            red.redacted_chars,
            red.sha256_prefix,
            red.too_sensitive,
        )
        if red.too_sensitive:
            return f"{raw_view}\n{SENSITIVE_REFUSAL_NOTE}"

        if self.provider is None:
            return f"{raw_view}\nAnswer step skipped: Groq provider is not configured."

        if not self.online_check_fn():
            return f"{raw_view}\nAnswer step skipped: No internet connection."

        item_limit = get_result_limit(tool_args)
        user_msg = build_answer_user_message(sentence, red.text, item_limit=item_limit)
        est_tokens = QuotaGuard.estimate_tokens(
            ANSWER_SYSTEM_INSTRUCTION,
            [],
            user_msg,
            last_prompt_tokens=None,
        )
        if hasattr(self.quota, "wait_and_reserve"):
            allowed, limit_msg = self.quota.wait_and_reserve(
                est_tokens,
                stop_flag=self.stop_flag,
                output_fn=self.wait_output_fn,
            )
        else:
            allowed, limit_msg = self.quota.check_and_reserve(est_tokens)
        if not allowed:
            return f"{raw_view}\nAnswer step skipped: {limit_msg}"

        self._last_model_calls += 1
        try:
            ans_res = self.provider.answer_text(user_msg, ANSWER_SYSTEM_INSTRUCTION)
        except Exception:
            return f"{raw_view}\nAnswer step skipped: Could not reach Groq."

        if ans_res.tokens_used > 0:
            saved_prompt_cal = getattr(self.quota, "_last_prompt_tokens", None)
            self.quota.record_actual_usage(actual_tokens=ans_res.tokens_used, estimated_tokens=est_tokens)
            self.quota._last_prompt_tokens = saved_prompt_cal

        if not ans_res.ok or not ans_res.text or not ans_res.text.strip():
            reason = ans_res.error or "No answer text returned."
            return f"{raw_view}\nAnswer step skipped: {reason}"

        answer_line = f"(AI answer) {ans_res.text.strip()[:500]}"
        # Part 5: quiet redundant exit-0 disclaimer + raw output on read-only learned replays when AI answered
        if is_learned and tool_name == "run_read_action":
            return f"{display_message}\n{answer_line}" if display_message else answer_line
        show_raw = bool(output_text.strip() and len(output_text.splitlines()) <= 10)
        if is_learned and display_message:
            return f"{display_message}\n{answer_line}\n{output_text}" if show_raw else f"{display_message}\n{answer_line}"
        return f"{answer_line}\n{output_text}" if show_raw else answer_line

    def pop_last_model_calls(self, screen_agent: Any = None) -> int:
        """Returns and resets total model calls made during the last request."""
        with self._lock:
            total = self._last_model_calls
            self._last_model_calls = 0
        if screen_agent is not None:
            total += int(getattr(screen_agent, "last_model_calls", 0) or 0)
            screen_agent.last_model_calls = 0
        return total

    def _handle_impl(self, raw_sentence: str) -> BrainExecutionPlan:
        with self._lock:
            self._last_model_calls = 0
        if not self.enabled:
            return BrainExecutionPlan(
                calls=[],
                error_message="I did not understand that. Type 'help' to see commands.",
            )

        sentence = raw_sentence.strip()
        if not sentence:
            return BrainExecutionPlan(calls=[], error_message="Empty command.")

        normalized = normalize_sentence(sentence)

        # 1. Replay cache check (learned phrases run WITHOUT calling the model)
        cached_call = self._check_replay_cache(normalized)
        if cached_call is not None:
            args_summary = format_args_summary(cached_call.args)
            disp = f"(learned) I understood: {cached_call.tool} {args_summary}".strip()
            return BrainExecutionPlan(
                calls=[cached_call],
                display_message=disp,
                is_learned=True,
            )

        # 1b. Learned action skill check (re-classifies saved script before running; never calls model)
        if self.lane_enabled and self.skill_store is not None and self.action_policy is not None:
            saved_skill = self.skill_store.lookup_skill(normalized)
            if saved_skill is not None:
                return self._route_action_script(
                    sentence=sentence,
                    script=saved_skill.script,
                    purpose=saved_skill.purpose,
                    learned=True,
                )

        # 2. Online connectivity check
        if not self.online_check_fn():
            return BrainExecutionPlan(
                calls=[],
                error_message="No internet connection. Rules and learned phrases still work.",
            )

        # 3. Provider availability check
        if self.provider is None:
            return BrainExecutionPlan(
                calls=[],
                error_message="Groq provider is not configured.",
            )

        # 4. Context for clarifying questions (120s TTL)
        context: list[dict[str, str]] = []
        with self._lock:
            if self._last_clarifying is not None:
                q_text, q_time = self._last_clarifying
                if (time.time() - q_time) <= CLARIFYING_TTL_SECONDS:
                    context.append({"role": "assistant", "content": q_text})
                self._last_clarifying = None

        # 5. Declarations & Token estimation
        decls = self.get_declarations(sentence=sentence)
        declared_names = {d["function"]["name"] for d in decls}
        est_tokens = self.quota.estimate_tokens(
            system_instruction=SYSTEM_INSTRUCTION,
            declarations=decls,
            sentence=sentence,
            context=context,
            last_prompt_tokens=self.quota._last_prompt_tokens,
        )

        # 6. Quota check & reserve BEFORE sending (wait-and-continue <= 60s)
        if hasattr(self.quota, "wait_and_reserve"):
            allowed, quota_err = self.quota.wait_and_reserve(
                est_tokens,
                stop_flag=self.stop_flag,
                output_fn=self.wait_output_fn,
            )
        else:
            allowed, quota_err = self.quota.check_and_reserve(est_tokens)
        if not allowed:
            return BrainExecutionPlan(
                calls=[],
                error_message=quota_err or "AI limit reached.",
            )

        # 7. Call provider
        with self._lock:
            self._last_model_calls += 1
        result: BrainResult = self.provider.propose(
            sentence=sentence,
            tools=decls,
            system_instruction=SYSTEM_INSTRUCTION,
            context=context,
        )

        # 8. Record actual tokens if available
        if result.tokens_used > 0:
            prompt_toks = getattr(result, "prompt_tokens", None)
            self.quota.record_actual_usage(result.tokens_used, est_tokens, prompt_tokens=prompt_toks)

        # 9. Handle provider error
        if not result.ok:
            return BrainExecutionPlan(
                calls=[],
                error_message=result.error or "Could not reach Groq.",
                tokens_used=result.tokens_used,
            )

        # 10. Handle tool call proposals
        if result.calls:
            # Reject direct calls to internal action tools or any tool not declared for this request
            for prop in result.calls[:3]:
                if prop.name in INTERNAL_ACTION_TOOLS:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Action '{prop.name}' is internal and cannot be called directly by AI.",
                        tokens_used=result.tokens_used,
                    )
                if prop.name not in declared_names:
                    logger.warning("Rejected undeclared tool proposal: tool=%s", prop.name)
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Unknown tool '{prop.name}' proposed by AI.",
                        tokens_used=result.tokens_used,
                    )

            # Route run_action through LOCA classifier (never mixed into multi-step plans)
            if any(prop.name == "run_action" for prop in result.calls[:3]):
                if not (self.lane_enabled and self.action_policy is not None):
                    return BrainExecutionPlan(
                        calls=[],
                        error_message="Unknown tool 'run_action' proposed by AI.",
                        tokens_used=result.tokens_used,
                    )
                if len(result.calls[:3]) > 1:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message="On-the-spot actions must be proposed one at a time.",
                        tokens_used=result.tokens_used,
                    )
                prop = result.calls[0]
                cleaned_raw = strip_none_args(prop.arguments)
                if not isinstance(cleaned_raw, dict) or not isinstance(cleaned_raw.get("script"), str) or not cleaned_raw.get("script", "").strip():
                    return BrainExecutionPlan(
                        calls=[],
                        error_message="Cannot run run_action: missing or invalid 'script' argument.",
                        tokens_used=result.tokens_used,
                    )
                unknown_keys = [k for k in cleaned_raw if k not in ("script", "purpose")]
                if unknown_keys:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Cannot run run_action: unknown argument '{unknown_keys[0]}'.",
                        tokens_used=result.tokens_used,
                    )
                purpose_val = cleaned_raw.get("purpose", "")
                if not isinstance(purpose_val, str):
                    return BrainExecutionPlan(
                        calls=[],
                        error_message="Cannot run run_action: 'purpose' must be a string.",
                        tokens_used=result.tokens_used,
                    )
                # Prompt 15C: convert pure Start-Process ms-settings:<slug> script to SAFE open_settings_page
                converted_slug = extract_settings_slug_from_script(cleaned_raw["script"])
                if converted_slug is not None:
                    osp_spec = self.registry.get("open_settings_page")
                    if (
                        osp_spec is not None
                        and osp_spec.level != Level.BLOCKED
                        and osp_spec.name not in self.disabled_tools
                    ):
                        try:
                            clean_osp_args = self.registry.validate_args(osp_spec, {"page": converted_slug})
                            logger.info("Converted run_action Start-Process ms-settings script to open_settings_page(%s)", converted_slug)
                            self._last_converted_from_action = True
                            return BrainExecutionPlan(
                                calls=[ToolCall(tool=osp_spec.name, args=clean_osp_args, source="brain")],
                                display_message=f"(AI) I understood: open_settings_page page={converted_slug}",
                                tokens_used=result.tokens_used,
                            )
                        except ArgError:
                            pass
                return self._route_action_script(
                    sentence=sentence,
                    script=cleaned_raw["script"],
                    purpose=purpose_val,
                    learned=False,
                    tokens_used=result.tokens_used,
                )

            validated_calls: list[ToolCall] = []
            understood_parts: list[str] = []

            for prop in result.calls[:3]:  # Maximum 3 calls
                spec = self.registry.get(prop.name)
                if spec is None:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Unknown tool '{prop.name}' proposed by AI.",
                        tokens_used=result.tokens_used,
                    )
                if spec.level == Level.BLOCKED:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Action '{prop.name}' is blocked by policy.",
                        tokens_used=result.tokens_used,
                    )
                if spec.name in self.disabled_tools:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"The '{prop.name}' tool has been disabled in config/settings.toml.",
                        tokens_used=result.tokens_used,
                    )

                # Before validation, drop arguments whose value is null/None (JSON null)
                filtered_args = strip_none_args(prop.arguments)
                try:
                    cleaned_args = self.registry.validate_args(spec, filtered_args)
                except ArgError as e:
                    return BrainExecutionPlan(
                        calls=[],
                        error_message=f"Cannot run {prop.name}: {e}",
                        tokens_used=result.tokens_used,
                    )

                non_none_args = strip_none_args(cleaned_args)
                validated_calls.append(ToolCall(tool=spec.name, args=non_none_args, source="brain"))
                display_args = (
                    {k: v for k, v in non_none_args.items() if k in filtered_args}
                    if isinstance(filtered_args, dict)
                    else non_none_args
                )
                args_summary = format_args_summary(display_args)
                understood_parts.append(f"{spec.name} {args_summary}".strip())

            disp = f"(AI) I understood: {', '.join(understood_parts)}"
            return BrainExecutionPlan(
                calls=validated_calls,
                display_message=disp,
                tokens_used=result.tokens_used,
            )

        # 11. Handle text or clarifying question
        if result.text:
            clean_text = result.text.strip()[:500]
            if result.is_clarifying and result.clarifying_question:
                with self._lock:
                    self._last_clarifying = (clean_text, time.time())
                return BrainExecutionPlan(
                    calls=[],
                    display_message=f"(AI) {clean_text}",
                    is_clarifying=True,
                    tokens_used=result.tokens_used,
                )

            return BrainExecutionPlan(
                calls=[],
                display_message=f"(AI) {clean_text}",
                tokens_used=result.tokens_used,
            )

        return BrainExecutionPlan(
            calls=[],
            error_message="I did not understand that. Type 'help' to see commands.",
            tokens_used=result.tokens_used,
        )
