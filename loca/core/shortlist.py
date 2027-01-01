"""Local deterministic tool shortlisting for LOCA AI brain (Prompt 15A).

Selects a small relevant subset of tool declarations per request using rapidfuzz
scoring, exact tool-name mentions, recent session tools, and always-included
general tools (run_action, use_screen). Zero model calls, zero network access.
"""

from collections.abc import Sequence
import re
from typing import Any

from rapidfuzz import fuzz

ALWAYS_INCLUDE_TOOLS: tuple[str, ...] = ("run_action", "use_screen")
DEFAULT_SHORTLIST_SIZE = 8


def _extract_item_meta(item: Any) -> tuple[str, str, tuple[str, ...]]:
    """Returns (name, description, phrases) for either a ToolSpec or OpenAI declaration dict."""
    if isinstance(item, dict):
        fn = item.get("function", item)
        name = str(fn.get("name", "")).strip()
        desc = str(fn.get("description", "")).strip()
        return name, desc, ()
    name = str(getattr(item, "name", "")).strip()
    desc = str(getattr(item, "description", "")).strip()
    raw_phrases = getattr(item, "phrases", ()) or ()
    phrases = tuple(str(p) for p in raw_phrases if isinstance(p, str))
    return name, desc, phrases


def _normalize_query(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_ ]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _score_tool(query_norm: str, query_tokens: set[str], name: str, desc: str, phrases: tuple[str, ...]) -> float:
    if not query_norm:
        return 0.0
    name_words = name.lower().replace("_", " ")
    phrase_text = " ".join(phrases).lower()
    corpus = f"{name_words} {desc.lower()} {phrase_text}"

    # Blend whole-phrase fuzzy match with token-set and partial matching for Tanglish/typos
    s_token = float(fuzz.token_set_ratio(query_norm, corpus))
    s_name = float(fuzz.partial_ratio(query_norm, name_words))
    s_phrase = float(fuzz.token_set_ratio(query_norm, phrase_text)) if phrase_text else 0.0

    # Reward exact word overlap against tool name and phrases
    name_toks = set(name_words.split())
    overlap_name = len(query_tokens & name_toks)
    overlap_phrase = len(query_tokens & set(re.findall(r"[a-z0-9]+", phrase_text))) if phrase_text else 0

    return (0.45 * s_token) + (0.35 * s_phrase) + (0.20 * s_name) + (overlap_name * 25.0) + (overlap_phrase * 8.0)


_AI_USAGE_TOKENS: frozenset[str] = frozenset({"quota", "token", "tokens", "usage", "budget", "limit", "limits"})


def shortlist(
    sentence: str,
    registry_specs: Sequence[Any],
    recent_tools: Sequence[str] | None = None,
    k: int = DEFAULT_SHORTLIST_SIZE,
) -> list[Any]:
    """Returns up to k declarations/specs relevant to sentence.

    Always includes `ALWAYS_INCLUDE_TOOLS` (`run_action`, `use_screen`) when
    present, plus any tool mentioned by exact name in `sentence`.
    """
    if not registry_specs:
        return []
    limit = max(1, int(k))
    query_norm = _normalize_query(sentence)
    query_tokens = set(query_norm.split())
    recent_order = [str(t).strip().lower() for t in (recent_tools or ()) if str(t).strip()]
    recent_rank = {name: idx for idx, name in enumerate(recent_order)}

    entries: list[tuple[str, Any, str, tuple[str, ...]]] = []
    for item in registry_specs:
        name, desc, phrases = _extract_item_meta(item)
        if name:
            entries.append((name, item, desc, phrases))

    selected_names: list[str] = []
    selected_set: set[str] = set()
    by_name = {name: item for name, item, _d, _p in entries}

    # 1. Always-include general tools (never dropped)
    for always_name in ALWAYS_INCLUDE_TOOLS:
        if always_name in by_name and always_name not in selected_set:
            selected_names.append(always_name)
            selected_set.add(always_name)

    # 2. Exact tool-name mention in sentence (underscore or space form)
    for name, _item, _desc, _phrases in entries:
        if name in selected_set:
            continue
        low = name.lower()
        spaced = low.replace("_", " ")
        if (
            re.search(rf"\b{re.escape(low)}\b", query_norm)
            or (spaced != low and re.search(rf"\b{re.escape(spaced)}\b", query_norm))
        ):
            selected_names.append(name)
            selected_set.add(name)

    # 2b. Settings-word boost: always include open_settings_page when sentence asks for settings
    if ("settings" in query_tokens or "setting" in query_tokens) and "open_settings_page" in by_name:
        if "open_settings_page" not in selected_set and len(selected_names) < limit:
            selected_names.append("open_settings_page")
            selected_set.add("open_settings_page")

    # 2c. AI usage boost: always include ai_usage for quota/token/budget questions
    if (query_tokens & _AI_USAGE_TOKENS) and "ai_usage" in by_name:
        if "ai_usage" not in selected_set and len(selected_names) < limit:
            selected_names.append("ai_usage")
            selected_set.add("ai_usage")

    # 3. Rank remaining tools with rapidfuzz + small recent-session boost
    scored: list[tuple[float, int, str]] = []
    for name, _item, desc, phrases in entries:
        if name in selected_set:
            continue
        score = _score_tool(query_norm, query_tokens, name, desc, phrases)
        r_idx = recent_rank.get(name.lower())
        if r_idx is not None:
            score += max(2.0, 12.0 - r_idx * 4.0)
        scored.append((score, 0 if r_idx is not None else 1, name))

    scored.sort(key=lambda row: (-row[0], row[1], row[2]))

    for _score, _rec_flag, name in scored:
        if len(selected_names) >= limit:
            break
        selected_names.append(name)
        selected_set.add(name)

    return [by_name[name] for name in selected_names]
