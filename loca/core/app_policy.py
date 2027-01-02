"""Single source of truth for readable-app and browser privacy policy (Prompt 18C).

Reuses DEFAULT_SCREEN_TITLE_APPS, CORE_SCREEN_BLOCKED_APPS, and FORBIDDEN_SCREEN_TITLE_APPS
from loca.utils.config (no duplicate lists).
"""

from __future__ import annotations

from typing import Iterable

from loca.utils.config import (
    CORE_SCREEN_BLOCKED_APPS,
    DEFAULT_SCREEN_TITLE_APPS,
    FORBIDDEN_SCREEN_TITLE_APPS,
)

BROWSER_PROCESSES: frozenset[str] = frozenset({
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
})

# Known host process names mapping to friendly titles in DEFAULT_SCREEN_TITLE_APPS
_TITLE_APP_PROCESSES: dict[str, tuple[str, ...]] = {
    "settings": ("systemsettings.exe", "applicationframehost.exe"),
    "file explorer": ("explorer.exe",),
    "notepad": ("notepad.exe",),
    "calculator": ("calculatorapp.exe", "calc.exe"),
}


def _norm_proc(process: str) -> str:
    return str(process or "").strip().lower()


def _proc_stem(process: str) -> str:
    p = _norm_proc(process)
    return p[:-4] if p.endswith(".exe") else p


def is_browser(process: str) -> bool:
    """Returns True if process is a web browser (never readable by agent loop or use_screen)."""
    p = _norm_proc(process)
    stem = _proc_stem(process)
    return p in BROWSER_PROCESSES or f"{stem}.exe" in BROWSER_PROCESSES or stem in FORBIDDEN_SCREEN_TITLE_APPS


def _is_blocked(process: str, blocked_apps: Iterable[str] | None = None) -> bool:
    p = _norm_proc(process)
    stem = _proc_stem(process)
    if not p:
        return False
    pool = set(CORE_SCREEN_BLOCKED_APPS)
    if blocked_apps is not None:
        pool.update(blocked_apps)
    norm_pool = set()
    for item in pool:
        il = str(item or "").strip().lower()
        norm_pool.add(il)
        if il.endswith(".exe"):
            norm_pool.add(il[:-4])
    return p in norm_pool or stem in norm_pool


def can_list(process: str, *, blocked_apps: Iterable[str] | None = None) -> bool:
    """Every non-blocked app may appear in the window list."""
    return not _is_blocked(process, blocked_apps=blocked_apps)


def is_explorer(process: str) -> bool:
    p = _norm_proc(process)
    stem = _proc_stem(process)
    return p == "explorer.exe" or stem == "explorer"


def can_title(
    process: str,
    title: str = "",
    window_class: str = "",
    *,
    title_apps: Iterable[str] = DEFAULT_SCREEN_TITLE_APPS,
) -> bool:
    """Returns True only for title-allowed apps (never browsers; explorer only for CabinetWClass)."""
    if is_browser(process):
        return False
    if is_explorer(process):
        return str(window_class or "").strip().lower() == "cabinetwclass"
    p = _norm_proc(process)
    title_l = str(title or "").strip().lower()
    allowed_set = {str(a or "").strip().lower() for a in title_apps if str(a or "").strip()}
    for friendly in allowed_set:
        if friendly in FORBIDDEN_SCREEN_TITLE_APPS:
            continue
        if friendly in title_l:
            return True
        procs = _TITLE_APP_PROCESSES.get(friendly, ())
        if p in procs:
            return True
        if _proc_stem(process) == friendly:
            return True
    return False


def can_read_for_agent(
    process: str,
    title: str = "",
    window_class: str = "",
    *,
    title_apps: Iterable[str] = DEFAULT_SCREEN_TITLE_APPS,
    blocked_apps: Iterable[str] | None = None,
) -> bool:
    """Only non-blocked, non-browser, title-allowed apps may be read/acted on (explorer: CabinetWClass only)."""
    if _is_blocked(process, blocked_apps=blocked_apps):
        return False
    if is_browser(process):
        return False
    if is_explorer(process):
        return str(window_class or "").strip().lower() == "cabinetwclass"
    return can_title(process, title, window_class, title_apps=title_apps)
