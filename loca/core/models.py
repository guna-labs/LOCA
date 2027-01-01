"""Core data models and contracts for LOCA.

Defines Level, ParamSpec, ToolSpec, Result, ToolCall, and the Agent ABC.
Built in Prompt 2.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Callable, Sequence

_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_VALID_PARAM_TYPES = {"int", "float", "str", "bool", "choice"}
_FORBIDDEN_CONSOLE_COMMANDS = {"exit", "quit", "help", "tools", "run", "history", "stop"}


class Level(str, Enum):
    SAFE = "safe"
    CONTROLLED = "controlled"
    CRITICAL = "critical"
    BLOCKED = "blocked"


class Decision(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


@dataclass(frozen=True)
class GateDecision:
    decision: Decision
    reason: str = ""

    @property
    def is_allowed(self) -> bool:
        return self.decision == Decision.ALLOW

    @property
    def needs_confirm(self) -> bool:
        return self.decision == Decision.CONFIRM

    @property
    def is_denied(self) -> bool:
        return self.decision == Decision.DENY

    @property
    def kind(self) -> Decision:
        return self.decision


# Aliases for convenience / backward compatibility
GateDecision.ALLOW = Decision.ALLOW
GateDecision.CONFIRM = Decision.CONFIRM
GateDecision.DENY = Decision.DENY


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str
    description: str
    required: bool = True
    default: Any = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    choices: tuple[str, ...] | None = None
    sensitive: bool = False

    def __post_init__(self):
        if not self.name or not isinstance(self.name, str) or not self.name.isidentifier():
            raise ValueError(f"ParamSpec name '{self.name}' must be a valid identifier.")
        if self.type not in _VALID_PARAM_TYPES:
            raise ValueError(
                f"ParamSpec type '{self.type}' for param '{self.name}' must be one of {sorted(_VALID_PARAM_TYPES)}."
            )
        if self.type == "choice":
            if not self.choices or not isinstance(self.choices, (tuple, list)):
                raise ValueError(f"ParamSpec '{self.name}' of type 'choice' must specify a non-empty sequence of choices.")
            # Convert list to tuple if necessary
            object.__setattr__(self, "choices", tuple(str(c) for c in self.choices))
        elif self.choices is not None:
            raise ValueError(f"ParamSpec '{self.name}' with type '{self.type}' cannot define choices.")

        if self.type in {"int", "float"}:
            if self.minimum is not None and not isinstance(self.minimum, (int, float)):
                raise ValueError(f"ParamSpec '{self.name}' minimum must be a number.")
            if self.maximum is not None and not isinstance(self.maximum, (int, float)):
                raise ValueError(f"ParamSpec '{self.name}' maximum must be a number.")
            if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
                raise ValueError(
                    f"ParamSpec '{self.name}' minimum ({self.minimum}) cannot exceed maximum ({self.maximum})."
                )
        elif self.type == "str":
            if self.minimum is not None:
                raise ValueError(f"ParamSpec '{self.name}' of type 'str' cannot define minimum.")
            if self.maximum is not None:
                if isinstance(self.maximum, bool) or not isinstance(self.maximum, int) or self.maximum <= 0:
                    raise ValueError(f"ParamSpec '{self.name}' of type 'str' maximum must be a positive integer.")
                if self.maximum > 10000:
                    raise ValueError(
                        f"ParamSpec '{self.name}' of type 'str' cannot set maximum above 10,000 characters (got {self.maximum})."
                    )
        else:
            if self.minimum is not None or self.maximum is not None:
                raise ValueError(f"ParamSpec '{self.name}' of type '{self.type}' cannot define minimum or maximum.")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params: tuple[ParamSpec, ...]
    level: Level
    handler: Callable[..., "Result"]
    agent: str
    needs_admin: bool = False
    phrases: tuple[str, ...] = ()
    describe: Callable[[dict[str, Any]], str | None] | None = None

    def __post_init__(self):
        if not self.name or not isinstance(self.name, str) or not _TOOL_NAME_PATTERN.match(self.name):
            raise ValueError(
                f"ToolSpec name '{self.name}' is invalid. Must consist of lowercase letters, digits, and underscores, starting with a letter."
            )
        if not isinstance(self.level, Level):
            raise ValueError(f"ToolSpec level for '{self.name}' is required and must be an instance of Level enum.")
        if not callable(self.handler):
            raise ValueError(f"ToolSpec handler for '{self.name}' must be callable.")
        if self.describe is not None and not callable(self.describe):
            raise ValueError(f"ToolSpec describe for '{self.name}' must be callable or None.")
        if not self.agent or not isinstance(self.agent, str):
            raise ValueError(f"ToolSpec agent for '{self.name}' must be a non-empty string.")

        if isinstance(self.params, (list, tuple)):
            for p in self.params:
                if not isinstance(p, ParamSpec):
                    raise ValueError(f"ToolSpec param '{p}' in '{self.name}' must be an instance of ParamSpec.")
            object.__setattr__(self, "params", tuple(self.params))
        else:
            raise ValueError(f"ToolSpec params for '{self.name}' must be a sequence of ParamSpec.")

        # Phrases validation
        if self.phrases is None:
            object.__setattr__(self, "phrases", ())
        elif not isinstance(self.phrases, (list, tuple)):
            raise ValueError(f"ToolSpec phrases for '{self.name}' must be a sequence of strings.")
        else:
            param_map = {p.name: p for p in self.params}
            required_no_default = {p.name for p in self.params if p.required and p.default is None}
            seen_phrases = set()
            validated_phrases = []

            for phrase in self.phrases:
                if not isinstance(phrase, str):
                    raise ValueError(f"ToolSpec phrase in '{self.name}' must be a string, got {type(phrase).__name__}.")

                # 1 to 100 characters
                if not (1 <= len(phrase) <= 100):
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' must be between 1 and 100 characters (got {len(phrase)})."
                    )

                # Same phrase may not appear twice in one tool
                if phrase in seen_phrases:
                    raise ValueError(f"Duplicate phrase '{phrase}' in tool '{self.name}'.")
                seen_phrases.add(phrase)

                # Single spaces only, no leading/trailing spaces
                if phrase != phrase.strip() or "  " in phrase:
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' must use single spaces only with no leading/trailing spaces."
                    )

                # May not begin with a word that is a console command
                first_word = phrase.split()[0].lower()
                if first_word in _FORBIDDEN_CONSOLE_COMMANDS:
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' cannot begin with console command '{first_word}'."
                    )

                # Balanced braces
                if phrase.count("{") != phrase.count("}") or "{{" in phrase or "}}" in phrase:
                    raise ValueError(f"Phrase '{phrase}' in '{self.name}' contains malformed or unbalanced braces.")

                # Extract placeholders
                placeholders = re.findall(r"\{([^{}]*)\}", phrase)
                test_str = re.sub(r"\{[^{}]*\}", "x", phrase)
                if "{" in test_str or "}" in test_str:
                    raise ValueError(f"Phrase '{phrase}' in '{self.name}' contains malformed braces.")

                # Lowercase letters, digits, single spaces and {placeholders} only
                if not re.fullmatch(r"^[a-z0-9 ]+$", test_str):
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' contains invalid characters. Only lowercase letters, digits, single spaces, and {{placeholders}} allowed."
                    )

                seen_in_phrase = set()
                str_count = 0
                for ph in placeholders:
                    if not ph:
                        raise ValueError(f"Phrase '{phrase}' in '{self.name}' contains empty placeholder '{{}}'.")
                    if ph in seen_in_phrase:
                        raise ValueError(
                            f"Placeholder '{{{ph}}}' appears more than once in phrase '{phrase}' for tool '{self.name}'."
                        )
                    seen_in_phrase.add(ph)

                    if ph not in param_map:
                        raise ValueError(
                            f"Placeholder '{{{ph}}}' in phrase '{phrase}' is not a parameter of tool '{self.name}'."
                        )

                    p_spec = param_map[ph]
                    if p_spec.type == "bool":
                        raise ValueError(
                            f"Placeholder '{{{ph}}}' in phrase '{phrase}' of type bool is not supported in phrases yet."
                        )
                    if p_spec.type == "str":
                        str_count += 1

                if str_count > 1:
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' has {str_count} 'str' placeholders; at most 1 is allowed."
                    )

                missing_req = required_no_default - seen_in_phrase
                if missing_req:
                    raise ValueError(
                        f"Phrase '{phrase}' in '{self.name}' missing required parameter(s) without defaults: {sorted(missing_req)}."
                    )

                validated_phrases.append(phrase)

            object.__setattr__(self, "phrases", tuple(validated_phrases))


@dataclass(frozen=True)
class Result:
    ok: bool
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    verified: bool = False
    needs_device_check: bool = False
    awaiting_confirmation: bool = False
    tool: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class ToolCall:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    source: str = "direct"
    raw_text: str = ""

    def __post_init__(self):
        if not self.tool or not isinstance(self.tool, str):
            raise ValueError("ToolCall tool name must be a non-empty string.")
        if not isinstance(self.args, dict):
            raise ValueError("ToolCall args must be a dictionary.")



class Agent(ABC):
    def __init__(self, name: str, description: str):
        if not name or not isinstance(name, str):
            raise ValueError("Agent name must be a non-empty string.")
        self.name = name
        self.description = description

    @abstractmethod
    def tools(self) -> Sequence[ToolSpec]:
        """Returns the list of ToolSpec items provided by this agent."""
        pass
