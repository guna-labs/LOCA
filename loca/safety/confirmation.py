"""Confirmation manager for LOCA.

Tracks and resolves at most one pending action requiring confirmation.
Replaces placeholder in Prompt 3.
"""

from dataclasses import dataclass
from enum import Enum
import logging
import time
from typing import Any, Callable

from loca.core.models import Decision, GateDecision, Level, ToolCall, ToolSpec

logger = logging.getLogger("loca")


class ResolveStatus(str, Enum):
    CONFIRMED = "confirmed"
    DENIED = "denied"
    EXPIRED = "expired"
    REJECTED_INPUT = "rejected_input"
    NO_PENDING = "no_pending"

    # Aliases
    CANCELLED = "denied"
    NONE = "no_pending"


@dataclass(frozen=True)
class PendingAction:
    tool_spec: ToolSpec
    tool_call: ToolCall
    gate: GateDecision
    created_at: float = 0.0

    @property
    def tool(self) -> str:
        return self.tool_spec.name if self.tool_spec else (self.tool_call.tool if self.tool_call else "")

    @property
    def args(self) -> dict[str, Any]:
        return self.tool_call.args if self.tool_call else {}

    @property
    def level(self) -> Level:
        return self.tool_spec.level if self.tool_spec else Level.CRITICAL

    @property
    def raw_text(self) -> str:
        return getattr(self.tool_call, "raw_text", "")

    @property
    def source(self) -> str:
        return getattr(self.tool_call, "source", "direct")


class ConfirmationManager:
    """Tracks and resolves at most one pending action requiring confirmation."""

    def __init__(
        self,
        ttl_seconds: float = 30.0,
        timeout_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ttl_seconds = timeout_seconds if timeout_seconds is not None else ttl_seconds
        self.timeout_seconds = self.ttl_seconds
        self.clock = clock
        self._pending: PendingAction | None = None

    def has_pending(self) -> bool:
        """Returns True if an action is currently pending confirmation."""
        return self._pending is not None

    def get_pending(self) -> PendingAction | None:
        """Returns the currently pending action, if any."""
        return self._pending

    def request(
        self,
        tool_spec: Any = None,
        tool_call: Any = None,
        gate: Any = None,
        **kwargs,
    ) -> PendingAction:
        """Stores a new pending action. Single-slot replacement."""
        now = self.clock()
        if self._pending is not None:
            logger.warning("Replacing existing pending confirmation for '%s'", self._pending.tool)

        # Handle kwargs if called with tool=... args=...
        if tool_spec is None and "tool" in kwargs:
            tool_name = kwargs.get("tool", "")
            args = kwargs.get("args", {})
            lvl = kwargs.get("level", Level.CRITICAL)
            tool_spec = ToolSpec(
                name=tool_name,
                description="Ad hoc",
                params=(),
                level=lvl,
                handler=lambda: None,
                agent="unknown",
            )
            tool_call = ToolCall(tool=tool_name, args=args)
            gate = GateDecision(Decision.CONFIRM, "Requires confirmation")

        new_action = PendingAction(
            tool_spec=tool_spec,
            tool_call=tool_call,
            gate=gate,
            created_at=now,
        )
        self._pending = new_action
        return new_action

    def resolve(self, answer_text: str) -> tuple[ResolveStatus, PendingAction | None]:
        """Resolves the pending action based on user input.

        - Trimmed case-insensitive 'yes' -> CONFIRMED, clears pending
        - Expired -> EXPIRED, clears pending
        - Anything else -> DENIED, clears pending
        - No pending -> NO_PENDING, None
        """
        if self._pending is None:
            return ResolveStatus.NO_PENDING, None

        action = self._pending
        self._pending = None
        now = self.clock()

        if now - action.created_at > self.ttl_seconds:
            return ResolveStatus.EXPIRED, action

        cleaned = answer_text.strip().lower()
        if cleaned == "yes":
            return ResolveStatus.CONFIRMED, action
        else:
            return ResolveStatus.DENIED, action

    def cancel_pending(self) -> PendingAction | None:
        """Explicitly cancels and returns the pending action, if any."""
        action = self._pending
        self._pending = None
        return action

    def format_description(self, action: PendingAction, spec: ToolSpec | None = None) -> str:
        """Formats the confirmation prompt message according to Prompt 3 rules:
        Confirm: <tool> (<level>)<arguments if any>. Type yes to run it. Anything else cancels. Expires in <N> seconds.
        """
        tool_name = action.tool
        level_val = action.level.value if hasattr(action.level, "value") else str(action.level)
        tool_spec = spec or action.tool_spec

        sensitive_params = set()
        if tool_spec and hasattr(tool_spec, "params"):
            sensitive_params = {p.name for p in tool_spec.params if getattr(p, "sensitive", False)}

        args_dict = action.args
        if args_dict:
            safe_args = {k: ("***" if k in sensitive_params else v) for k, v in args_dict.items()}
            args_str = f" with arguments {safe_args}"
        else:
            args_str = ""

        timeout_int = int(self.ttl_seconds)
        return (
            f"Confirm: {tool_name} ({level_val}){args_str}. "
            f"Type yes to run it. Anything else cancels. Expires in {timeout_int} seconds."
        )
