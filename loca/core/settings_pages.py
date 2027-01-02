"""Windows Settings page catalog loader and fuzzy/exact resolver (Prompt 17D).

Uses rapidfuzz strictly for bounded fuzzy matching over the local catalog.
Never guesses: requires score >= 85 AND at least 8 points margin above 2nd best.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from rapidfuzz import fuzz

CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "settings_pages.json"
FUZZY_MIN_SCORE = 85.0
FUZZY_MIN_MARGIN = 8.0


def _norm(text: str) -> str:
    s = re.sub(r"[&]", " and ", str(text or "").lower())
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


@dataclass(frozen=True)
class SettingsPageEntry:
    slug: str
    title: str
    synonyms: tuple[str, ...]
    source: str
    landing: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolveResult:
    ok: bool
    slug: str | None = None
    title: str | None = None
    synonyms: tuple[str, ...] = ()
    landing: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()
    closest: tuple[str, ...] = ()
    error: str | None = None


def accepted_leaf_names(
    title: str,
    synonyms: tuple[str, ...] | list[str] = (),
    landing: tuple[str, ...] | list[str] = (),
) -> set[str]:
    """Returns normalized accepted leaf headings for a Settings page request."""
    out: set[str] = set()
    for s in (title, *synonyms, *landing):
        ns = _norm(s)
        if ns:
            out.add(ns)
    return out


def load_catalog(path: Path | None = None) -> list[SettingsPageEntry]:
    target = Path(path) if path is not None else CATALOG_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    entries: list[SettingsPageEntry] = []
    for item in raw:
        entries.append(
            SettingsPageEntry(
                slug=str(item["slug"]),
                title=str(item["title"]),
                synonyms=tuple(str(s) for s in (item.get("synonyms") or ())),
                source=str(item.get("source") or "memory"),
                landing=tuple(str(s) for s in (item.get("landing") or ())),
            )
        )
    return entries


def resolve_settings_page(query: str, *, catalog: list[SettingsPageEntry] | None = None) -> ResolveResult:
    """Resolves a Settings page slug or natural name against the catalog.

    Order:
    1. Exact slug in catalog
    2. Exact normalized title or synonym
    3. Fuzzy match over titles + synonyms (score >= 85 AND >= 8 pts margin over 2nd best)
    4. Otherwise refuse cleanly with top 3 closest titles (or ask if ambiguous).
    """
    raw_q = str(query or "").strip()
    if not raw_q:
        return ResolveResult(ok=False, error="Please specify a Settings page name or slug.")

    pages = catalog if catalog is not None else load_catalog()
    by_slug = {p.slug: p for p in pages}

    # 1. Exact slug match
    if raw_q in by_slug:
        ent = by_slug[raw_q]
        return ResolveResult(ok=True, slug=ent.slug, title=ent.title, synonyms=ent.synonyms, landing=ent.landing)

    # Reject malformed raw slug shapes with uppercase or forbidden chars when no spaces exist
    if " " not in raw_q and any(c in raw_q for c in (":", "/", "\\", "?", "=")):
        return ResolveResult(
            ok=False,
            error=f"Invalid settings page slug '{raw_q}'. Use a page name or lowercase slug.",
        )

    nq = _norm(raw_q)
    if not nq:
        return ResolveResult(ok=False, error="Please specify a Settings page name or slug.")

    # 2. Exact normalized title or synonym match
    exact_hits: list[SettingsPageEntry] = []
    for ent in pages:
        keys = {_norm(ent.title), *(_norm(s) for s in ent.synonyms)}
        if nq in keys:
            exact_hits.append(ent)
    if len(exact_hits) == 1:
        ent = exact_hits[0]
        return ResolveResult(ok=True, slug=ent.slug, title=ent.title, synonyms=ent.synonyms, landing=ent.landing)
    if len(exact_hits) > 1:
        titles = tuple(e.title for e in exact_hits[:5])
        return ResolveResult(
            ok=False,
            ambiguous=titles,
            error=f"Multiple Settings pages match '{raw_q}': {', '.join(titles)}. Which one?",
        )

    # 3. Fuzzy match (score >= 85 AND >= 8 points above 2nd best)
    scored: list[tuple[float, SettingsPageEntry]] = []
    for ent in pages:
        best_for_ent = max(
            fuzz.ratio(nq, _norm(k))
            for k in (ent.title, *ent.synonyms)
            if _norm(k)
        )
        scored.append((float(best_for_ent), ent))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    if not scored:
        return ResolveResult(ok=False, error="Settings catalog is empty.")

    top_score, top_ent = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    if top_score >= FUZZY_MIN_SCORE and (top_score - second_score) >= FUZZY_MIN_MARGIN:
        return ResolveResult(
            ok=True,
            slug=top_ent.slug,
            title=top_ent.title,
            synonyms=top_ent.synonyms,
            landing=top_ent.landing,
        )

    # Two near-equal high matches -> ask which one
    if top_score >= FUZZY_MIN_SCORE and (top_score - second_score) < FUZZY_MIN_MARGIN:
        near = tuple(e.title for s, e in scored[:3] if (top_score - s) < FUZZY_MIN_MARGIN)
        return ResolveResult(
            ok=False,
            ambiguous=near,
            error=f"Which Settings page did you mean? {', '.join(near)}",
        )

    closest = tuple(e.title for _s, e in scored[:3])
    return ResolveResult(
        ok=False,
        closest=closest,
        error=f"I could not find that page. Closest: {', '.join(closest)}",
    )
