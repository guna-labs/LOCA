"""Tool registry and argument validator for LOCA.

Provides registration of agents and tools, strict type coercion and bounds checking,
fuzzy name matching, and tool declarations for brain integration.
Built in Prompt 2.
"""

import difflib
import re
from typing import Any, Sequence

from loca.core.models import Agent, Level, ParamSpec, ToolSpec


class ArgError(Exception):
    """Raised when argument validation or type coercion fails."""
    pass


class Registry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}
        self._agents: dict[str, Agent] = {}
        self._phrases: dict[str, str] = {}

    def register_agent(self, agent: Agent):
        """Registers an agent and all of its tools.

        Rejects duplicate agent names, duplicate tool names, invalid levels,
        and duplicate phrases across different tools.
        """
        if not isinstance(agent, Agent):
            raise ValueError(f"Object '{agent}' is not an instance of Agent.")
        if agent.name in self._agents:
            raise ValueError(f"Agent '{agent.name}' is already registered.")

        agent_tools = agent.tools()
        if not isinstance(agent_tools, Sequence):
            raise ValueError(f"Agent '{agent.name}' tools() must return a sequence.")

        # Pre-validate all tools and phrases before registering
        batch_phrases: dict[str, str] = {}
        for tool in agent_tools:
            if not isinstance(tool, ToolSpec):
                raise ValueError(f"Tool '{tool}' in agent '{agent.name}' is not an instance of ToolSpec.")
            if not isinstance(tool.level, Level):
                raise ValueError(f"Tool '{tool.name}' level is missing or not a valid Level.")
            if tool.name in self._tools:
                existing_agent = self._tools[tool.name].agent
                raise ValueError(
                    f"Duplicate tool '{tool.name}': already registered by agent '{existing_agent}'."
                )

            for param in tool.params:
                if param.type == "str" and param.maximum is not None and param.maximum > 10000:
                    raise ValueError(
                        f"String parameter '{param.name}' in tool '{tool.name}' cannot set maximum above 10,000 characters (got {param.maximum})."
                    )

            for phrase in tool.phrases:
                norm = " ".join(phrase.lower().split())
                if norm in self._phrases:
                    conflict_tool = self._phrases[norm]
                    raise ValueError(
                        f"Phrase '{phrase}' in tool '{tool.name}' conflicts with existing phrase in tool '{conflict_tool}'."
                    )
                if norm in batch_phrases:
                    conflict_tool = batch_phrases[norm]
                    raise ValueError(
                        f"Phrase '{phrase}' in tool '{tool.name}' conflicts with phrase in tool '{conflict_tool}'."
                    )
                batch_phrases[norm] = tool.name

        # Commit registration
        self._agents[agent.name] = agent
        for tool in agent_tools:
            self._tools[tool.name] = tool
        for norm, tool_name in batch_phrases.items():
            self._phrases[norm] = tool_name

    def all_phrases(self) -> list[tuple[str, str]]:
        """Returns all (phrase, tool_name) pairs across all registered tools."""
        result = []
        for tool in self.tools():
            for phrase in tool.phrases:
                result.append((phrase, tool.name))
        return result

    def get(self, name: str) -> ToolSpec | None:
        """Retrieves a tool by name, or None if not found."""
        return self._tools.get(name)

    def tools(self) -> list[ToolSpec]:
        """Returns all registered tools sorted by name."""
        return sorted(self._tools.values(), key=lambda t: t.name)

    def by_agent(self, agent_name: str) -> list[ToolSpec]:
        """Returns tools registered by a specific agent, sorted by name."""
        return sorted(
            [t for t in self._tools.values() if t.agent == agent_name],
            key=lambda t: t.name,
        )

    def close_matches(self, name: str, n: int = 3) -> list[str]:
        """Returns up to n close matching tool names using difflib."""
        return difflib.get_close_matches(name, list(self._tools.keys()), n=n, cutoff=0.5)

    def validate_args(self, spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
        """Validates and coerces arguments against a ToolSpec.

        Returns cleaned argument dictionary, or raises ArgError with clear reason.
        """
        if not isinstance(args, dict):
            raise ArgError(f"Arguments for tool '{spec.name}' must be a dictionary, got {type(args).__name__}.")

        valid_params = {p.name: p for p in spec.params}

        # Reject unknown arguments
        for k in args:
            if k not in valid_params:
                raise ArgError(f"Unknown argument '{k}' for tool '{spec.name}'.")

        cleaned: dict[str, Any] = {}

        for param in spec.params:
            if param.name not in args:
                if param.required:
                    raise ArgError(f"Missing required argument '{param.name}' for tool '{spec.name}'.")
                cleaned[param.name] = param.default
                continue

            raw_val = args[param.name]

            # Coerce int
            if param.type == "int":
                if isinstance(raw_val, bool):
                    raise ArgError(f"Argument '{param.name}' must be an integer, got boolean value '{raw_val}'.")
                if isinstance(raw_val, int):
                    coerced = raw_val
                elif isinstance(raw_val, str):
                    trimmed = raw_val.strip()
                    if not re.match(r"^[+-]?\d+$", trimmed):
                        raise ArgError(f"Argument '{param.name}' must be a valid integer, got '{raw_val}'.")
                    try:
                        coerced = int(trimmed)
                    except ValueError:
                        raise ArgError(f"Argument '{param.name}' must be a valid integer, got '{raw_val}'.")
                else:
                    raise ArgError(f"Argument '{param.name}' must be an integer, got {type(raw_val).__name__}.")

                if param.minimum is not None and coerced < param.minimum:
                    raise ArgError(f"Argument '{param.name}' value {coerced} is below minimum {param.minimum}.")
                if param.maximum is not None and coerced > param.maximum:
                    raise ArgError(f"Argument '{param.name}' value {coerced} exceeds maximum {param.maximum}.")
                cleaned[param.name] = coerced

            # Coerce float
            elif param.type == "float":
                if isinstance(raw_val, bool):
                    raise ArgError(f"Argument '{param.name}' must be a float, got boolean value '{raw_val}'.")
                if isinstance(raw_val, (int, float)):
                    coerced = float(raw_val)
                elif isinstance(raw_val, str):
                    trimmed = raw_val.strip()
                    try:
                        coerced = float(trimmed)
                    except ValueError:
                        raise ArgError(f"Argument '{param.name}' must be a valid float, got '{raw_val}'.")
                else:
                    raise ArgError(f"Argument '{param.name}' must be a float, got {type(raw_val).__name__}.")

                if param.minimum is not None and coerced < param.minimum:
                    raise ArgError(f"Argument '{param.name}' value {coerced} is below minimum {param.minimum}.")
                if param.maximum is not None and coerced > param.maximum:
                    raise ArgError(f"Argument '{param.name}' value {coerced} exceeds maximum {param.maximum}.")
                cleaned[param.name] = coerced

            # Coerce bool
            elif param.type == "bool":
                if isinstance(raw_val, bool):
                    coerced = raw_val
                elif isinstance(raw_val, int) and raw_val in (0, 1):
                    coerced = bool(raw_val)
                elif isinstance(raw_val, str):
                    s = raw_val.strip().lower()
                    if s in ("true", "yes", "on", "1"):
                        coerced = True
                    elif s in ("false", "no", "off", "0"):
                        coerced = False
                    else:
                        raise ArgError(
                            f"Argument '{param.name}' must be a boolean (true/false, yes/no, on/off, 1/0), got '{raw_val}'."
                        )
                else:
                    raise ArgError(f"Argument '{param.name}' must be a boolean, got {type(raw_val).__name__}.")
                cleaned[param.name] = coerced

            # Coerce str
            elif param.type == "str":
                if not isinstance(raw_val, str):
                    raise ArgError(f"Argument '{param.name}' must be a string, got {type(raw_val).__name__}.")
                trimmed = raw_val.strip()
                if not trimmed:
                    raise ArgError(f"Argument '{param.name}' must be a non-empty string.")
                max_len = int(param.maximum) if param.maximum is not None else 500
                if len(trimmed) > max_len:
                    raise ArgError(
                        f"Argument '{param.name}' exceeds maximum length of {max_len} characters ({len(trimmed)} chars)."
                    )
                if "\0" in raw_val:
                    raise ArgError(f"Argument '{param.name}' cannot contain null characters.")
                cleaned[param.name] = trimmed

            # Coerce choice
            elif param.type == "choice":
                if not isinstance(raw_val, (str, int, float)):
                    raise ArgError(
                        f"Argument '{param.name}' must match one of {param.choices}, got {type(raw_val).__name__}."
                    )
                s_val = str(raw_val).strip().lower()
                matched = None
                for canonical in (param.choices or ()):
                    if canonical.lower() == s_val:
                        matched = canonical
                        break
                if matched is None:
                    raise ArgError(
                        f"Argument '{param.name}' value '{raw_val}' is not one of allowed choices: {param.choices}."
                    )
                cleaned[param.name] = matched

        return cleaned

    def declarations(self) -> list[dict[str, Any]]:
        """Returns plain dict declarations of all registered tools for brain integration."""
        decls = []
        for tool in self.tools():
            type_mapping = {
                "int": "integer",
                "float": "number",
                "bool": "boolean",
                "str": "string",
                "choice": "string",
            }
            props = {}
            for p in tool.params:
                p_dict: dict[str, Any] = {
                    "type": type_mapping.get(p.type, "string"),
                    "description": p.description,
                }
                if p.choices:
                    p_dict["enum"] = list(p.choices)
                if p.minimum is not None:
                    p_dict["minimum"] = p.minimum
                if p.maximum is not None:
                    p_dict["maximum"] = p.maximum
                props[p.name] = p_dict

            required_list = [p.name for p in tool.params if p.required]

            decls.append({
                "name": tool.name,
                "description": tool.description,
                "level": tool.level.value,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required_list,
                },
            })
        return decls
