"""Permission policy engine for LOCA.

Evaluates ToolSpec permission levels against security policies, returning
GateDecision objects with allow, confirm, or deny decisions. Replaces placeholder in Prompt 3.
"""

from typing import Any

from loca.core.models import Decision, GateDecision, Level, ToolSpec


class PermissionPolicy:
    """Security permission policy deciding whether a tool invocation is allowed,
    requires interactive user confirmation, or is strictly denied.
    """

    def __init__(self, confirm_controlled: bool = False):
        self.confirm_controlled = confirm_controlled

    def check(self, tool_spec: Any, tool_call: Any = None) -> GateDecision:
        """Determines the security gate decision for a given tool specification.

        Never raises an unhandled exception; returns a fail-closed DENY upon any error.
        Levels are fixed at registration.
        """
        try:
            if not isinstance(tool_spec, ToolSpec):
                return GateDecision(Decision.DENY, "Refused: Invalid or missing ToolSpec.")

            tool_name = tool_spec.name
            level = tool_spec.level

            if level == Level.SAFE:
                return GateDecision(Decision.ALLOW, "")

            if level == Level.CONTROLLED:
                if self.confirm_controlled:
                    return GateDecision(
                        Decision.CONFIRM,
                        f"Action '{tool_name}' modifies system state and requires confirmation.",
                    )
                return GateDecision(Decision.ALLOW, "")

            if level == Level.CRITICAL:
                return GateDecision(
                    Decision.CONFIRM,
                    f"CRITICAL action '{tool_name}' requires explicit confirmation.",
                )

            if level == Level.BLOCKED:
                return GateDecision(
                    Decision.DENY,
                    f"Action '{tool_name}' is blocked by policy and cannot be executed.",
                )

            return GateDecision(
                Decision.DENY,
                f"Refused: Tool '{tool_name}' has unrecognized permission level '{level}'.",
            )
        except Exception as e:
            return GateDecision(Decision.DENY, f"Refused: Permission check error: {e}")

    def decide(self, spec: Any, args: dict[str, Any] | None = None) -> GateDecision:
        """Alias for check method."""
        return self.check(spec, args)
