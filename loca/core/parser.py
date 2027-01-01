"""Offline rule-based command parser using regex and fuzzy matching for tool invocation.

Built in Prompt 4.
"""

from dataclasses import dataclass
import logging
import re
from typing import Any, Callable, Sequence
import unicodedata

from rapidfuzz import fuzz, process

from loca.core.models import ParamSpec, ToolCall, ToolSpec
from loca.core.registry import Registry

logger = logging.getLogger("loca")

LEADING_FILLERS = (
    "loca",
    "please",
    "can you",
    "could you",
    "would you",
    "will you",
    "kindly",
)

TRAILING_FILLERS = (
    "please",
)

_LEADING_FILLER_PATTERN = re.compile(
    r"^(?:loca|please|can\s+you|could\s+you|would\s+you|will\s+you|kindly)\b[, ]*",
    re.IGNORECASE,
)

_TRAILING_FILLER_PATTERN = re.compile(
    r"(?:,\s*|\s+)\bplease$",
    re.IGNORECASE,
)

_COMPOUND_SEP_PATTERN = re.compile(
    r"^(?:;|,|\s+and\s+then\s+|\s+then\s+|\s+and\s+)",
    re.IGNORECASE,
)


def has_control_chars(text: str) -> bool:
    """Checks whether the text contains control characters."""
    for ch in text:
        if ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) == "Cc":
            return True
    return False


def clean_text(text: str) -> str | None:
    """Performs pre-matching text cleaning according to Task 10.

    Rejects text that is empty, > 300 characters, or contains control characters.
    Collapses spaces, removes leading and trailing filler words and trailing punctuation.
    Preserves casing of all remaining text.
    """
    if not text or len(text) > 300:
        return None
    if has_control_chars(text):
        return None

    cleaned = text.strip()
    if not cleaned:
        return None

    # Collapse runs of spaces
    cleaned = re.sub(r"[ ]+", " ", cleaned)

    # Convert '%' directly following digits into ' percent' (Prompt 5B)
    cleaned = re.sub(r"(\d+)\s*%", r"\1 percent", cleaned)

    # Remove ONE trailing run of '.', '?' or '!'
    cleaned = re.sub(r"[.?!]+$", "", cleaned).strip()

    # Remove trailing filler ("please") with optional comma/spaces
    while True:
        m = _TRAILING_FILLER_PATTERN.search(cleaned)
        if m:
            cleaned = cleaned[: m.start()].strip()
        else:
            break

    # Remove leading filler (one or more with optional commas)
    while True:
        m = _LEADING_FILLER_PATTERN.match(cleaned)
        if m:
            cleaned = cleaned[m.end() :].strip()
        else:
            break

    # Re-collapse spaces and strip
    cleaned = re.sub(r"[ ]+", " ", cleaned).strip()
    if not cleaned:
        return None

    return cleaned


def split_compound(text: str) -> list[str]:
    """Splits compound command text outside single or double quotes."""
    parts = []
    current: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch == '"' and not in_single:
            in_double = not in_double
            current.append(ch)
            i += 1
        elif ch == "'" and not in_double:
            in_single = not in_single
            current.append(ch)
            i += 1
        elif not in_single and not in_double:
            m = _COMPOUND_SEP_PATTERN.match(text[i:])
            if m:
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                i += len(m.group(0))
            else:
                current.append(ch)
                i += 1
        else:
            current.append(ch)
            i += 1

    last = "".join(current).strip()
    if last:
        parts.append(last)
    return parts


@dataclass(frozen=True)
class _CompiledTemplate:
    tool_name: str
    phrase: str
    pattern: re.Pattern
    specificity: int
    param_map: dict[str, ParamSpec]


def _compile_template(phrase: str, spec: ToolSpec) -> _CompiledTemplate:
    param_map = {p.name: p for p in spec.params}

    # Specificity: count non-placeholder, non-space characters
    literal_only = re.sub(r"\{[^}]+\}", "", phrase)
    specificity_score = len(re.sub(r"\s+", "", literal_only))

    tokens = re.split(r"(\{[^}]+\})", phrase)
    regex_parts = []

    for token in tokens:
        if not token:
            continue
        if token.startswith("{") and token.endswith("}"):
            param_name = token[1:-1]
            p = param_map[param_name]
            if p.type == "int":
                regex_parts.append(f"(?P<{param_name}>\\d+)")
            elif p.type == "float":
                regex_parts.append(f"(?P<{param_name}>\\d+(?:\\.\\d+)?)")
            elif p.type == "choice":
                choices = sorted(p.choices or (), key=len, reverse=True)
                choices_pat = "|".join(re.escape(c) for c in choices)
                regex_parts.append(f"(?P<{param_name}>{choices_pat})")
            elif p.type == "str":
                regex_parts.append(f"(?P<{param_name}>\"[^\"]+\"|'[^']+'|.+?)")
        else:
            words = token.split()
            escaped_words = [re.escape(w) for w in words]
            prefix = r"\s+" if token.startswith(" ") else ""
            suffix = r"\s+" if token.endswith(" ") else ""
            regex_parts.append(prefix + r"\s+".join(escaped_words) + suffix)

    full_pattern = r"^" + "".join(regex_parts) + r"$"
    compiled = re.compile(full_pattern, re.IGNORECASE)
    return _CompiledTemplate(
        tool_name=spec.name,
        phrase=phrase,
        pattern=compiled,
        specificity=specificity_score,
        param_map=param_map,
    )


class RuleParser:
    """Offline rule-based command parser using regex and fuzzy matching."""

    def __init__(self, registry: Registry):
        self.registry = registry
        self.logger = logger
        self._templates: list[_CompiledTemplate] = []
        self._displayable_phrases: list[str] = []

        # Compile templates once from the registry
        seen_display = set()
        for tool in registry.tools():
            for phrase in tool.phrases:
                compiled = _compile_template(phrase, tool)
                self._templates.append(compiled)

                display = re.sub(r"\{([a-z0-9_]+)\}", r"<\1>", phrase)
                if display not in seen_display:
                    seen_display.add(display)
                    self._displayable_phrases.append(display)

    def _match_single(self, cleaned: str, raw_text: str) -> ToolCall | None:
        """Matches cleaned text against single-command templates with specificity and ambiguity rules."""
        matches: list[tuple[int, str, dict[str, str]]] = []

        for tmpl in self._templates:
            m = tmpl.pattern.fullmatch(cleaned)
            if m:
                args: dict[str, str] = {}
                for k, v in m.groupdict().items():
                    if v is not None:
                        val = v.strip()
                        param = tmpl.param_map.get(k)
                        if param and param.type == "str":
                            if (val.startswith('"') and val.endswith('"') and len(val) >= 2) or (
                                val.startswith("'") and val.endswith("'") and len(val) >= 2
                            ):
                                val = val[1:-1]
                        args[k] = val
                matches.append((tmpl.specificity, tmpl.tool_name, args))

        if not matches:
            return None

        max_score = max(score for score, _, _ in matches)
        best_matches = [m for m in matches if m[0] == max_score]
        best_tools = {tool_name for _, tool_name, _ in best_matches}

        if len(best_tools) > 1:
            self.logger.warning(
                f"Ambiguous command '{cleaned}': multiple tools {sorted(best_tools)} match with equal specificity score {max_score}."
            )
            return None

        winner_tool = best_matches[0][1]
        winner_args = best_matches[0][2]
        if winner_tool == "open_app":
            app_val = str(winner_args.get("app", "")).strip().lower()
            if re.search(r"\bsettings?\b", app_val) and app_val not in ("settings", "setting"):
                return None
        return ToolCall(tool=winner_tool, args=winner_args, source="parser", raw_text=raw_text)

    def parse(self, text: str) -> list[ToolCall] | None:
        """Parses input text into a list of ToolCalls or None. Never raises."""
        try:
            cleaned = clean_text(text)
            if cleaned is None:
                return None

            # 1. Try single command match first
            single = self._match_single(cleaned, raw_text=text)
            if single is not None:
                return [single]

            # 2. Try compound command match (2 or 3 parts)
            parts = split_compound(cleaned)
            if len(parts) < 2 or len(parts) > 3:
                return None

            calls: list[ToolCall] = []
            for part in parts:
                part_cleaned = clean_text(part)
                if part_cleaned is None:
                    return None
                part_call = self._match_single(part_cleaned, raw_text=text)
                if part_call is None:
                    return None
                calls.append(part_call)

            return calls
        except Exception as e:
            self.logger.error(f"RuleParser unexpected error parsing '{text}': {e}", exc_info=True)
            return None

    def __call__(self, text: str) -> list[ToolCall] | None:
        return self.parse(text)

    def suggest(self, text: str) -> str | None:
        """Returns a plain-English suggestion hint using rapidfuzz, or None. Never executes anything."""
        try:
            if not text or len(text) > 300 or has_control_chars(text):
                return None

            cleaned = clean_text(text) or text.strip()
            if not cleaned or not self._displayable_phrases:
                return None

            res = process.extractOne(
                cleaned,
                self._displayable_phrases,
                scorer=fuzz.WRatio,
                score_cutoff=75,
            )
            if res is None:
                return None

            best_phrase = res[0]
            ph_names = re.findall(r"<[^>]+>", best_phrase)
            if ph_names:
                placeholders_hint = ", ".join(ph_names)
                return f'Did you mean: "{best_phrase}"? (replace {placeholders_hint} with a real value)'
            return f'Did you mean: "{best_phrase}"?'
        except Exception as e:
            self.logger.error(f"RuleParser unexpected error in suggest('{text}'): {e}", exc_info=True)
            return None

    def self_check(self) -> list[str]:
        """Validates all registered tool phrases with sample values.

        Returns an empty list when all pass, or a list of failure descriptions.
        """
        failures: list[str] = []
        for tool in self.registry.tools():
            param_map = {p.name: p for p in tool.params}
            for phrase in tool.phrases:
                placeholders = re.findall(r"\{([^{}]*)\}", phrase)
                sample_args: dict[str, str] = {}

                for ph in placeholders:
                    p = param_map[ph]
                    if p.type == "int":
                        val = p.minimum if p.minimum is not None else 1
                        if p.maximum is not None and val > p.maximum:
                            val = p.maximum
                        if p.minimum is not None and val < p.minimum:
                            val = p.minimum
                        sample_args[ph] = str(val)
                    elif p.type == "float":
                        val = p.minimum if p.minimum is not None else 1.0
                        if p.maximum is not None and val > p.maximum:
                            val = p.maximum
                        if p.minimum is not None and val < p.minimum:
                            val = p.minimum
                        sample_args[ph] = str(val)
                    elif p.type == "choice":
                        val = p.choices[0] if p.choices else "choice"
                        sample_args[ph] = str(val)
                    elif p.type == "str":
                        sample_args[ph] = "sample text"
                    else:
                        sample_args[ph] = "sample"

                test_phrase = phrase
                for ph, s_val in sample_args.items():
                    test_phrase = test_phrase.replace(f"{{{ph}}}", s_val)

                calls = self(test_phrase)
                if not calls or len(calls) != 1:
                    failures.append(
                        f"Phrase '{phrase}' of tool '{tool.name}' formatted as '{test_phrase}' failed: expected 1 call, got {calls}."
                    )
                    continue

                call = calls[0]
                if call.tool != tool.name:
                    failures.append(
                        f"Phrase '{phrase}' of tool '{tool.name}' formatted as '{test_phrase}' returned tool '{call.tool}', expected '{tool.name}'."
                    )
                    continue

                for ph, s_val in sample_args.items():
                    if call.args.get(ph) != s_val:
                        failures.append(
                            f"Phrase '{phrase}' of tool '{tool.name}' formatted as '{test_phrase}' returned arg '{ph}'='{call.args.get(ph)}', expected '{s_val}'."
                        )

        return failures
