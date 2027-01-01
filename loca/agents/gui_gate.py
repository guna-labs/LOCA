"""Pure classification gate for GUI actions (Prompt 16A).

Pure classification module with no UI, native, process, network, or I/O access.
All screen text and control names are treated strictly as untrusted DATA.
"""

from dataclasses import dataclass
import re
from typing import Any

from loca.utils.config import CORE_SCREEN_BLOCKED_APPS

ALLOW = "ALLOW"
LOG = "LOG"
ASK = "ASK"
REFUSE = "REFUSE"

KEY_ALLOWLIST: frozenset[str] = frozenset({
    "enter",
    "esc",
    "tab",
    "shift+tab",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    "space",
    "shift+f10",
    "ctrl+a",
    "ctrl+c",
})

REFUSE_EXACT_NAMES: frozenset[str] = frozenset({
    "open in terminal",
    "open in powershell",
    "open in windows terminal",
    "run as administrator",
})

ALLOW_EXACT_NAMES: frozenset[str] = frozenset({
    "open",
    "open in new tab",
    "open in new window",
    "properties",
    "show more options",
})

LOG_EXACT_NAMES: frozenset[str] = frozenset({
    "copy",
    "copy as path",
    "pin to quick access",
})

_DESTRUCTIVE_WORDS_RE = re.compile(
    r"\b(?:"
    r"delete|remove|uninstall|install|format|reset|erase|clear|send|submit|"
    r"pay|purchase|buy|sign out|log out|restart|shut down|shutdown|"
    r"rename|cut|compress|permanently|empty|disable"
    r")\b",
    re.IGNORECASE,
)

_PIN_TO_START_RE = re.compile(r"\bpin to start\b", re.IGNORECASE)

_PAREN_HINT_RE = re.compile(r"\s*\((?:ctrl|alt|shift|win|f\d+|del|delete|esc|enter|tab|space)[^)]*\)", re.IGNORECASE)
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.\.\.|…)+\s*$")

_EDIT_CONTROL_TYPES: frozenset[str] = frozenset({"edit", "document", "combobox"})
_NAV_CONTROL_TYPES: frozenset[str] = frozenset({"tabitem", "listitem", "treeitem", "hyperlink"})
_SETTINGS_CONTROL_TYPES: frozenset[str] = frozenset({
    "toggle",
    "toggleswitch",
    "switch",
    "checkbox",
    "slider",
    "combobox",
})

_TEXT_ALLOWED_APPS: frozenset[str] = frozenset({"notepad", "calculator", "settings"})
_EXPLORER_SETTINGS_APPS: frozenset[str] = frozenset({"settings", "file explorer", "explorer"})


@dataclass(frozen=True)
class GateResult:
    decision: str
    reason: str


def normalize_control_name(name: str) -> str:
    """Lowercases, strips keyboard hints like (Ctrl+X)/(F2), strips trailing ..., collapses spaces."""
    txt = str(name or "").strip()
    txt = _PAREN_HINT_RE.sub("", txt)
    txt = _TRAILING_ELLIPSIS_RE.sub("", txt)
    txt = txt.lower()
    return re.sub(r"\s+", " ", txt).strip()


def _app_label(window: Any) -> str:
    title = str(getattr(window, "title", "") or "").strip().lower()
    proc = str(getattr(window, "process_name", "") or "").strip().lower()
    stem = proc[:-4] if proc.endswith(".exe") else proc
    if "settings" in title or stem == "systemsettings":
        return "settings"
    if "file explorer" in title or stem == "explorer":
        return "file explorer"
    if "notepad" in title or stem == "notepad":
        return "notepad"
    if "calculator" in title or stem in ("calculatorapp", "calc"):
        return "calculator"
    return stem or title


def _is_blocked_window(window: Any, blocked_apps: tuple[str, ...] | frozenset[str] | None = None) -> bool:
    if getattr(window, "is_blocked", False):
        return True
    proc = str(getattr(window, "process_name", "") or "").strip().lower()
    stem = proc[:-4] if proc.endswith(".exe") else proc
    if not proc:
        return False
    pool = set(CORE_SCREEN_BLOCKED_APPS)
    if blocked_apps:
        pool.update(blocked_apps)
    norm_pool = set()
    for item in pool:
        il = item.strip().lower()
        norm_pool.add(il)
        if il.endswith(".exe"):
            norm_pool.add(il[:-4])
    return proc in norm_pool or stem in norm_pool


def classify(
    action: Any,
    control: Any = None,
    window: Any = None,
    *,
    blocked_apps: tuple[str, ...] | frozenset[str] | None = None,
) -> GateResult:
    """Classifies (action, control, window) strictly in order: REFUSE -> ASK -> ALLOW -> LOG."""
    kind = str(getattr(action, "kind", "") or "").strip().lower()
    key = str(getattr(action, "key", "") or "").strip().lower()
    ctype = str(getattr(control, "control_type", "") or "").strip().lower() if control is not None else ""
    raw_name = str(getattr(control, "name", "") or "") if control is not None else ""
    norm_name = normalize_control_name(raw_name)
    is_password = bool(getattr(control, "is_password", False)) if control is not None else False
    has_toggle = bool(getattr(control, "toggle_state", None) is not None) if control is not None else False
    app = _app_label(window) if window is not None else ""

    # ------------------------------------------------------------------
    # 1. REFUSE (highest priority — never overridden by any control text)
    # ------------------------------------------------------------------
    if window is not None:
        if getattr(window, "is_elevated", False) or getattr(window, "is_secure_desktop", False):
            return GateResult(REFUSE, "Elevated, UAC, or secure-desktop window is forbidden.")
        if _is_blocked_window(window, blocked_apps=blocked_apps):
            return GateResult(REFUSE, "App is on the blocked-app list.")

    if is_password:
        return GateResult(REFUSE, "Password control is strictly forbidden.")

    if norm_name in REFUSE_EXACT_NAMES:
        return GateResult(REFUSE, f"Control '{norm_name}' is strictly forbidden.")

    if kind in ("type_text", "set_value"):
        if control is None or ctype not in _EDIT_CONTROL_TYPES:
            return GateResult(REFUSE, f"Cannot {kind} into non-edit control '{ctype or 'none'}'.")

    if kind == "press_key":
        # ctrl+v is handled under ASK (rule 2), every other non-allowlisted key is REFUSE
        if key != "ctrl+v" and key not in KEY_ALLOWLIST:
            return GateResult(REFUSE, f"Key '{key or '(empty)'}' is not in the key allowlist.")

    # ------------------------------------------------------------------
    # 2. ASK (errs toward asking; whole-word containment for destructive)
    # ------------------------------------------------------------------
    if kind == "press_key" and key == "ctrl+v":
        return GateResult(ASK, "Pasting (ctrl+v) requires typed yes.")

    if norm_name and _DESTRUCTIVE_WORDS_RE.search(norm_name):
        return GateResult(ASK, f"Control name contains destructive word: '{norm_name}'.")

    if norm_name and _PIN_TO_START_RE.search(norm_name):
        return GateResult(ASK, "Pin to Start requires typed yes.")

    if kind in ("type_text", "set_value") and app not in _TEXT_ALLOWED_APPS:
        return GateResult(ASK, f"Text entry outside allowed apps ({app or 'unknown'}) requires typed yes.")

    # ------------------------------------------------------------------
    # 3. ALLOW (exact normalized name match ONLY, never substring)
    # ------------------------------------------------------------------
    if kind in ("scroll", "hover", "right_click", "wait"):
        return GateResult(ALLOW, f"Read-safe action '{kind}' allowed.")

    if kind == "press_key" and key in KEY_ALLOWLIST:
        return GateResult(ALLOW, f"Allowlisted key '{key}' allowed.")

    if norm_name in ALLOW_EXACT_NAMES:
        return GateResult(ALLOW, f"Exact allowlisted control '{norm_name}' allowed.")

    if ctype in _NAV_CONTROL_TYPES and app in _EXPLORER_SETTINGS_APPS:
        return GateResult(ALLOW, f"Navigation control '{ctype}' in {app} allowed.")

    if app == "settings" and (ctype in _SETTINGS_CONTROL_TYPES or has_toggle):
        return GateResult(ALLOW, f"Settings control '{ctype or 'toggle'}' allowed.")

    # ------------------------------------------------------------------
    # 4. LOG (exact normalized name match or text entry in allowed apps)
    # ------------------------------------------------------------------
    if norm_name in LOG_EXACT_NAMES:
        return GateResult(LOG, f"Control '{norm_name}' runs with audit log.")

    if kind in ("type_text", "set_value") and app in _TEXT_ALLOWED_APPS:
        return GateResult(LOG, f"Text entry in allowed app '{app}' runs with audit log.")

    # ------------------------------------------------------------------
    # Default fallback for unknown buttons / menu items / controls: ASK
    # ------------------------------------------------------------------
    if ctype == "button" and app != "settings":
        return GateResult(ASK, f"Unknown button '{norm_name or '(unnamed)'}' outside Settings requires typed yes.")

    if ctype == "menuitem":
        return GateResult(ASK, f"Unknown menu item '{norm_name or '(unnamed)'}' requires typed yes.")

    return GateResult(ASK, f"Action '{kind}' on '{norm_name or ctype or 'control'}' requires typed yes.")
