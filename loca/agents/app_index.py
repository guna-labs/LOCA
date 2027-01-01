"""Start menu application indexing, resolution, and protection checks.

Parses Get-StartApps JSON output, normalizes app queries, resolves queries using
exact and rapidfuzz token-aware scoring according to strict thresholds, and
enforces whole-word protection on administrative tools and shells.
Built in Prompt 6.
"""

from dataclasses import dataclass
import json
import re
from typing import Sequence

from rapidfuzz import fuzz

from loca.agents.launcher import validate_app_id
from loca.utils.config import DEFAULT_PROTECTED_APPS

# Matching threshold constants
MAX_QUERY_LENGTH: int = 60
ALLOWED_QUERY_CHARS: re.Pattern = re.compile(r"^[a-zA-Z0-9\s.+\-_#&']+$")

EXACT_MATCH_SCORE: float = 100.0
MATCH_MIN_SCORE: float = 90.0
MATCH_LEAD_MARGIN: float = 8.0
AMBIGUOUS_MIN_SCORE: float = 80.0
NOT_FOUND_THRESHOLD: float = 70.0

SEARCH_SHORT_QUERY_LEN: int = 4
SEARCH_SHORT_MIN_SCORE: float = 80.0
SEARCH_STANDARD_MIN_SCORE: float = 70.0


@dataclass(frozen=True)
class Match:
    """Represents a confident single application match."""
    entry: tuple[str, str]
    score: float = 100.0
    note: str = ""


@dataclass(frozen=True)
class Ambiguous:
    """Represents multiple plausible application matches requiring clarification."""
    candidates: list[str]


@dataclass(frozen=True)
class NotFound:
    """Represents an unresolvable query, with up to 3 nearest candidates if score >= 70."""
    nearest: list[str]


@dataclass(frozen=True)
class OneAppRefusal:
    """Represents a refusal for queries attempting compound operations via app parameter."""
    message: str = "I open one app at a time. Say: open <app>."


def normalize(text: str) -> str:
    """Normalizes text by lowercasing, replacing punctuation with spaces, and collapsing whitespace.

    Preserves '+', '#', and '&' to distinguish applications like Notepad++, C++, C#, and AT&T.
    """
    if not text:
        return ""
    # Lowercase and replace non-alphanumeric punctuation (except +, #, &) with single spaces
    lowered = text.lower()
    spaced = re.sub(r"[^\w\s+#&]", " ", lowered)
    return re.sub(r"\s+", " ", spaced).strip()


def parse_start_apps(text: str) -> list[tuple[str, str]]:
    """Parses raw JSON from Get-StartApps into validated (name, app_id) tuples.

    Handles both JSON arrays and single JSON objects. Skips entries with empty
    names or invalid AppIDs. Removes exact duplicates while preserving discovery order.

    Raises:
        ValueError: If input is not valid JSON or lacks valid structure.
    """
    if not text or not text.strip():
        return []

    try:
        data = json.loads(text)
    except Exception as e:
        raise ValueError(f"Failed to parse application list JSON: {e}") from None

    if isinstance(data, dict):
        raw_entries = [data]
    elif isinstance(data, list):
        raw_entries = data
    else:
        raise ValueError(f"Application list JSON must be an array or object, got {type(data).__name__}.")

    index: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        name = item.get("Name")
        app_id = item.get("AppID")
        if not name or not isinstance(name, str) or not name.strip():
            continue
        if not app_id or not isinstance(app_id, str):
            continue

        clean_name = name.strip()
        clean_app_id = app_id.strip()

        # Validate AppID via launcher validator
        try:
            validate_app_id(clean_app_id)
        except Exception:
            continue

        entry = (clean_name, clean_app_id)
        if entry not in seen:
            seen.add(entry)
            index.append(entry)

    return index


def resolve(
    query: str,
    index: Sequence[tuple[str, str]],
    protected_terms: Sequence[str] = DEFAULT_PROTECTED_APPS,
) -> Match | Ambiguous | NotFound | OneAppRefusal:
    """Resolves an app query against the Start menu index using exact and fuzzy matching.

    Rules:
      1. Exact normalized equality with exactly 1 entry -> Match.
      2. Multiple entries with identical exact normalized name:
         - If any is protected, refuse as protected.
         - If none are protected and they differ only by AppID, open the first in stable order
           (prefer package-family, then others) with note '(N entries are named X; opened the first)'.
      3. If normalized query contains whole word 'and' or 'then' without an exact match -> OneAppRefusal.
      4. Rapidfuzz token-aware scoring (WRatio):
         - Best score >= 90 and leads second best by >= 8 -> Match.
         - At least two candidates score >= 80 -> Ambiguous (up to 3).
         - Best score < 70 -> NotFound ([]).
         - Scores in between -> NotFound with nearest names (up to 3).

    Raises:
        ValueError: If query is empty, > 60 chars, or contains forbidden characters.
    """
    if not query or not isinstance(query, str):
        raise ValueError("App query must be a non-empty string.")

    trimmed_query = query.strip()
    if not (1 <= len(trimmed_query) <= MAX_QUERY_LENGTH):
        raise ValueError(f"App query length ({len(trimmed_query)}) must be between 1 and {MAX_QUERY_LENGTH} characters.")

    if not ALLOWED_QUERY_CHARS.match(trimmed_query):
        raise ValueError("App query contains invalid characters. Only letters, digits, spaces and . + - _ # & ' allowed.")

    if not index:
        return NotFound(nearest=[])

    norm_query = normalize(trimmed_query)

    # 1. Exact normalized match
    exact_matches = [e for e in index if normalize(e[0]) == norm_query]
    if len(exact_matches) == 1:
        return Match(entry=exact_matches[0], score=EXACT_MATCH_SCORE)
    elif len(exact_matches) > 1:
        # Check if any exact match is protected
        any_prot = any(is_protected(e[0], entry=e, protected_terms=protected_terms) for e in exact_matches)
        sorted_exact = sorted(exact_matches, key=lambda e: (0 if "!" in e[1] else 1, e[1]))
        if any_prot:
            # If any is protected, return the protected entry so caller refuses as protected
            prot_entry = next((e for e in sorted_exact if is_protected(e[0], entry=e, protected_terms=protected_terms)), sorted_exact[0])
            return Match(entry=prot_entry, score=EXACT_MATCH_SCORE)
        else:
            chosen = sorted_exact[0]
            note = f"({len(exact_matches)} entries are named {chosen[0]}; opened the first)"
            return Match(entry=chosen, score=EXACT_MATCH_SCORE, note=note)

    # 2. Compound attempt refusal: whole word 'and' or 'then' without exact match
    if re.search(r"\b(and|then)\b", norm_query):
        return OneAppRefusal()

    # 3. Rapidfuzz token-aware scoring
    scored: list[tuple[float, tuple[str, str]]] = []
    for entry in index:
        norm_entry = normalize(entry[0])
        score = float(fuzz.WRatio(norm_query, norm_entry))
        scored.append((score, entry))

    # Sort descending by score
    scored.sort(key=lambda x: x[0], reverse=True)

    best_score, best_entry = scored[0]

    # Best score >= 90 and leads second-best by >= 8 -> Match
    if best_score >= MATCH_MIN_SCORE:
        second_score = scored[1][0] if len(scored) > 1 else 0.0
        if best_score - second_score >= MATCH_LEAD_MARGIN:
            return Match(entry=best_entry, score=best_score)

    # At least two candidates score >= 80 -> Ambiguous
    candidates_80: list[str] = []
    for s, e in scored:
        if s >= AMBIGUOUS_MIN_SCORE:
            if e[0] not in candidates_80:
                candidates_80.append(e[0])

    if len(candidates_80) >= 2:
        return Ambiguous(candidates=candidates_80[:3])

    # Best score < 70 -> NotFound with no nearest candidates
    if best_score < NOT_FOUND_THRESHOLD:
        return NotFound(nearest=[])

    # Scores in between (70 <= score < 90, not meeting match or ambiguity threshold)
    nearest: list[str] = []
    for s, e in scored:
        if s >= NOT_FOUND_THRESHOLD:
            if e[0] not in nearest:
                nearest.append(e[0])
        if len(nearest) >= 3:
            break

    return NotFound(nearest=nearest)


def is_protected(
    query: str,
    entry: tuple[str, str] | None = None,
    protected_terms: Sequence[str] = DEFAULT_PROTECTED_APPS,
) -> bool:
    """Checks whether a query or matched entry corresponds to a protected tool or shell.

    Matches whole words or phrases only. Checks normalized query, normalized entry name,
    and lowercase AppID.
    """
    norm_query = normalize(query)
    norm_name = normalize(entry[0]) if entry else ""
    raw_appid = entry[1].lower() if entry else ""

    for term in protected_terms:
        term_clean = term.strip().lower()
        if not term_clean:
            continue

        # Whole-word or whole-phrase pattern
        pat = re.compile(r"(?:\b|^)" + re.escape(term_clean) + r"(?:\b|$)", re.IGNORECASE)

        if pat.search(norm_query):
            return True
        if norm_name and pat.search(norm_name):
            return True
        if raw_appid and pat.search(raw_appid):
            return True

    return False


def search_apps(
    query: str,
    index: Sequence[tuple[str, str]],
    protected_terms: Sequence[str] = DEFAULT_PROTECTED_APPS,
    limit: int = 8,
) -> list[str]:
    """Searches installed applications by name using substring and token-aware scoring.

    Results are ranked:
      1. Tier 3: Exact normalized match
      2. Tier 2: Word-start or prefix match
      3. Tier 1: Substring match
      4. Tier 0: Pure fuzzy match above threshold
    Ties within a tier are sorted by score descending, then alphabetically by name.
    """
    norm_q = normalize(query)
    if not norm_q:
        return []

    eligible: list[tuple[int, float, str, tuple[str, str]]] = []
    seen: set[str] = set()

    for entry in index:
        name = entry[0]
        if name in seen:
            continue
        norm_name = normalize(name)
        score = float(fuzz.WRatio(norm_q, norm_name))

        is_exact = norm_q == norm_name
        is_word_start = bool(re.search(r"\b" + re.escape(norm_q), norm_name))
        is_substr = norm_q in norm_name

        if len(norm_q) <= SEARCH_SHORT_QUERY_LEN:
            is_eligible = is_substr or score >= SEARCH_SHORT_MIN_SCORE
        else:
            is_eligible = is_substr or score >= SEARCH_STANDARD_MIN_SCORE

        if is_eligible:
            seen.add(name)
            if is_exact:
                tier = 3
            elif is_word_start:
                tier = 2
            elif is_substr:
                tier = 1
            else:
                tier = 0
            eligible.append((tier, score, name, entry))

    # Sort descending by tier, descending by score, ascending by name
    eligible.sort(key=lambda x: (-x[0], -x[1], x[2].lower()))

    results: list[str] = []
    for tier, score, name, entry in eligible[:limit]:
        prot = is_protected(name, entry=entry, protected_terms=protected_terms)
        tag = " (protected)" if prot else ""
        results.append(f"{name}{tag}")

    return results

