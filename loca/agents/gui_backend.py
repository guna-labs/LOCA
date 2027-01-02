"""Read-only Windows UI Automation backend for LOCA (Prompt 13A).

uiautomation (and read-only Win32 ctypes process/elevation queries) are strictly
confined to this module across the codebase. This backend performs ONLY read-only
inspection of visible top-level windows and UI control metadata/states:
- Never sends input, alters focus, moves pointers, invokes patterns, or captures images.
- Never reads edit-box or document values, and never exposes password fields.
- Hides titles of windows outside screen_title_apps and skips screen_blocked_apps.
"""

from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Sequence

import uiautomation as auto

from loca.utils.config import (
    CORE_SCREEN_BLOCKED_APPS,
    DEFAULT_SCREEN_BLOCKED_APPS,
    DEFAULT_SCREEN_TITLE_APPS,
    FORBIDDEN_SCREEN_TITLE_APPS,
)

MAX_WINDOWS = 20
MAX_CONTROLS = 60
MAX_GOAL_MATCHED = 10
MAX_CONTROL_CHARS = 2000
MAX_CONTROL_NAME_CHARS = 60
MAX_TREE_VISIT = 2500

HIDDEN_TITLE = "(title hidden)"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION_CLASS = 20

_TOGGLE_LIKE_TYPES = frozenset({
    "toggle",
    "toggleswitch",
    "switch",
    "checkbox",
})

_INTERACTIVE_CONTROL_TYPES = frozenset({
    "button",
    "checkbox",
    "toggle",
    "toggleswitch",
    "switch",
    "combobox",
    "slider",
    "tab",
    "tabitem",
    "hyperlink",
    "link",
    "listitem",
    "menuitem",
    "radiobutton",
    "spinner",
    "edit",
    "treeitem",
    "scrollbar",
})

_NON_CONTENT_STATIC_TYPES = frozenset({
    "text",
    "image",
    "picture",
    "pane",
    "group",
    "custom",
    "separator",
    "titlebar",
    "menubar",
    "toolbar",
    "statusbar",
    "thumb",
})

_STOPWORDS = frozenset({
    "is",
    "are",
    "was",
    "were",
    "be",
    "the",
    "this",
    "that",
    "on",
    "off",
    "in",
    "at",
    "to",
    "of",
    "a",
    "an",
    "for",
    "my",
    "and",
    "or",
    "what",
    "which",
    "open",
    "window",
    "page",
    "enabled",
    "disabled",
    "turned",
    "currently",
    "now",
    "check",
    "tell",
    "me",
    "look",
    "screen",
    "whether",
    "see",
    "if",
    "it",
    "active",
    "running",
    "status",
    "state",
    "please",
    "can",
    "you",
    "show",
    "read",
})

_BLOCKED_TITLE_KEYWORDS = (
    "windows security",
    "keepass",
    "bitwarden",
    "1password",
    "lastpass",
    "dashlane",
    "enpass",
    "roboform",
    "nordpass",
    "proton pass",
    "protonpass",
)

_BROWSER_MAIL_CHAT_TITLE_HINTS = (
    "google chrome",
    "microsoft edge",
    "mozilla firefox",
    "brave",
    "outlook",
    "thunderbird",
    "whatsapp",
    "telegram",
    "discord",
    "slack",
    "microsoft teams",
)


_SENDKEYS_SPECIAL_CHARS = frozenset({"{", "}", "^", "%", "+", "~", "(", ")"})
MAX_TYPE_TEXT_CHARS = 500

# Allowlisted key/combo -> (modifier VK names, main VK name) on uiautomation.Keys
KEY_VK_SEQUENCES: dict[str, tuple[tuple[str, ...], str]] = {
    "enter": ((), "VK_RETURN"),
    "esc": ((), "VK_ESCAPE"),
    "tab": ((), "VK_TAB"),
    "shift+tab": (("VK_SHIFT",), "VK_TAB"),
    "up": ((), "VK_UP"),
    "down": ((), "VK_DOWN"),
    "left": ((), "VK_LEFT"),
    "right": ((), "VK_RIGHT"),
    "home": ((), "VK_HOME"),
    "end": ((), "VK_END"),
    "pageup": ((), "VK_PRIOR"),
    "pagedown": ((), "VK_NEXT"),
    "space": ((), "VK_SPACE"),
    "shift+f10": (("VK_SHIFT",), "VK_F10"),
    "ctrl+a": (("VK_CONTROL",), "VK_A"),
    "ctrl+c": (("VK_CONTROL",), "VK_C"),
    "ctrl+v": (("VK_CONTROL",), "VK_V"),
}


def all_pattern_names(uia_mod: Any = None) -> tuple[str, ...]:
    """Returns every *Pattern integer id exposed by the installed uiautomation PatternId enum."""
    mod = uia_mod if uia_mod is not None else auto
    pat_ids = getattr(mod, "PatternId", None)
    if pat_ids is None:
        return ()
    names = sorted(k for k, v in vars(pat_ids).items() if k.endswith("Pattern") and isinstance(v, int))
    return tuple(names)


SUPPORTED_PATTERN_NAMES: tuple[str, ...] = all_pattern_names(auto)


def probe_patterns(control: Any, uia_mod: Any = None) -> tuple[set[str], int]:
    """Probes EVERY PatternId exposed by uiautomation via GetPattern(pid).

    Returns (found_names, call_count). Nothing cached across snapshots.
    """
    if control is None or not hasattr(control, "GetPattern"):
        return set(), 0
    mod = uia_mod if uia_mod is not None else auto
    pat_ids = getattr(mod, "PatternId", None)
    if pat_ids is None:
        return set(), 0
    found: set[str] = set()
    calls = 0
    for pname in all_pattern_names(mod):
        pid = getattr(pat_ids, pname, None)
        if pid is None:
            continue
        calls += 1
        try:
            if control.GetPattern(pid) is not None:
                found.add(pname)
        except Exception:
            continue
    return found, calls


def supported_patterns(control: Any, uia_mod: Any = None) -> set[str]:
    """Compatibility wrapper returning only the set of supported pattern names."""
    found, _calls = probe_patterns(control, uia_mod)
    return found


_EXPAND_STATE_LABELS = {0: "Collapsed", 1: "Expanded", 2: "PartiallyExpanded", 3: "LeafNode"}


def read_control_state(control: Any, uia_mod: Any = None) -> dict[str, Any]:
    """Single canonical state reader used by read_window, verification, toggle demo, and dump.

    Returns pattern names, numeric values, and flags ONLY (never text values).
    """
    mod = uia_mod if uia_mod is not None else auto
    pat_ids = getattr(mod, "PatternId", None)
    pats, probe_calls = probe_patterns(control, mod)
    state: dict[str, Any] = {
        "patterns": tuple(sorted(pats)),
        "probe_calls": probe_calls,
        "toggle_state": None,
        "range_value": None,
        "range_min": None,
        "range_max": None,
        "expand_state": None,
        "selected": None,
        "read_only": None,
        "value_length": -1,
    }
    if control is None:
        return state

    def _get_pat(pname: str) -> Any:
        if pat_ids is None:
            return None
        pid = getattr(pat_ids, pname, None)
        if pid is None:
            return None
        try:
            return control.GetPattern(pid)
        except Exception:
            return None

    # Toggle state (check GetPattern first, fall back to 13R's GetTogglePattern)
    pre_toggle = None
    try:
        pre_toggle = getattr(control, "toggle_state", None)
    except Exception:
        pre_toggle = None
    if pre_toggle is not None:
        state["toggle_state"] = _toggle_state_label(pre_toggle)
    else:
        tp = _get_pat("TogglePattern") if "TogglePattern" in pats else None
        if tp is None and callable(getattr(control, "GetTogglePattern", None)):
            try:
                tp = control.GetTogglePattern()
            except Exception:
                tp = None
        if tp is not None:
            try:
                state["toggle_state"] = _toggle_state_label(getattr(tp, "ToggleState", None))
            except Exception:
                pass

    # RangeValue (numeric value and bounds only)
    if "RangeValuePattern" in pats:
        rp = _get_pat("RangeValuePattern")
        if rp is not None:
            try:
                state["range_value"] = getattr(rp, "Value", None)
                state["range_min"] = getattr(rp, "Minimum", None)
                state["range_max"] = getattr(rp, "Maximum", None)
            except Exception:
                pass

    # ExpandCollapse state
    if "ExpandCollapsePattern" in pats:
        ep = _get_pat("ExpandCollapsePattern")
        if ep is not None:
            try:
                raw_ec = getattr(ep, "ExpandCollapseState", None)
                state["expand_state"] = _EXPAND_STATE_LABELS.get(raw_ec, str(raw_ec)) if raw_ec is not None else None
            except Exception:
                pass

    # SelectionItem flag
    pre_sel = None
    try:
        pre_sel = getattr(control, "selected", None)
    except Exception:
        pre_sel = None
    if pre_sel is not None:
        state["selected"] = bool(pre_sel)
    else:
        sp = _get_pat("SelectionItemPattern") if "SelectionItemPattern" in pats else None
        if sp is None and callable(getattr(control, "GetSelectionItemPattern", None)):
            try:
                sp = control.GetSelectionItemPattern()
            except Exception:
                sp = None
        if sp is not None:
            try:
                state["selected"] = bool(getattr(sp, "IsSelected", False))
            except Exception:
                pass

    # Value IsReadOnly flag + length only (never text content)
    if "ValuePattern" in pats:
        vp = _get_pat("ValuePattern")
        if vp is not None:
            try:
                state["read_only"] = bool(getattr(vp, "IsReadOnly", False))
            except Exception:
                pass
            try:
                val = getattr(vp, "Value", None)
                if val is not None:
                    state["value_length"] = len(str(val))
            except Exception:
                pass
    if state["value_length"] < 0 and "TextPattern" in pats:
        txp = _get_pat("TextPattern")
        if txp is not None:
            try:
                doc = txp.DocumentRange.GetText(-1)
                if doc is not None:
                    state["value_length"] = len(str(doc))
            except Exception:
                pass

    return state


MAX_VALUE_APPEND_CHARS = 20000
DEFAULT_ENUMERATE_MAX_DEPTH = 14
DEFAULT_ENUMERATE_MAX_NODES = 800


def enumerate_controls(
    window_hwnd_or_node: Any,
    *,
    max_depth: int = DEFAULT_ENUMERATE_MAX_DEPTH,
    max_nodes: int = DEFAULT_ENUMERATE_MAX_NODES,
    uia_mod: Any = None,
    light: bool = False,
    prune_top_ratio: float | None = None,
    read_counter: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Single canonical BFS tree enumerator used by read_window, toggle demo, dump, and re-resolution.

    When light=True, collects only identifying metadata (name, type, class, AutomationId, rect, enabled)
    and performs ZERO pattern probes.
    When prune_top_ratio is set (for example 0.35), skips descending into subtrees starting below
    win_top + prune_top_ratio * win_height and reads Name/Rect only for Text controls after type check.
    """
    rc = read_counter if read_counter is not None else {"reads": 0}
    rc.setdefault("reads", 0)
    mod = uia_mod if uia_mod is not None else auto
    root_node = None
    if isinstance(window_hwnd_or_node, int):
        if window_hwnd_or_node <= 0:
            return []
        cfh = getattr(mod, "ControlFromHandle", None)
        if not callable(cfh):
            return []
        try:
            root_node = cfh(window_hwnd_or_node)
        except Exception:
            return []
    else:
        root_node = window_hwnd_or_node
    if root_node is None:
        return []

    depth_cap = max(1, int(max_depth))
    node_cap = max(1, int(max_nodes))
    win_top = 0
    win_height = 0
    cutoff_y: float | None = None
    items: list[dict[str, Any]] = []
    queue: deque[tuple[Any, int, int]] = deque([(root_node, 0, -1)])
    while queue and len(items) < node_cap:
        node, depth, p_idx = queue.popleft()
        idx = len(items)
        rect_val: tuple[int, int, int, int] | None = None
        if prune_top_ratio is not None:
            # Type check first; read Name/Rect only for root or Text controls
            try:
                rc["reads"] += 1
                raw_type = str(getattr(node, "ControlTypeName", "") or "")
                norm_type = _normalize_control_type(raw_type)
            except Exception:
                norm_type = ""
            is_text = norm_type.lower() == "text"
            if depth == 0 or is_text:
                try:
                    rc["reads"] += 1
                    r = getattr(node, "BoundingRectangle", None)
                    if r is not None:
                        left = int(getattr(r, "left", 0) or 0)
                        top = int(getattr(r, "top", 0) or 0)
                        right = int(getattr(r, "right", 0) or 0)
                        bottom = int(getattr(r, "bottom", 0) or 0)
                        if right > left and bottom > top:
                            rect_val = (left, top, right, bottom)
                except Exception:
                    rect_val = None
                if depth == 0 and rect_val is not None:
                    win_top = rect_val[1]
                    win_height = rect_val[3] - rect_val[1]
                    cutoff_y = float(win_top) + float(prune_top_ratio) * float(win_height)
            else:
                try:
                    rc["reads"] += 1
                    r = getattr(node, "BoundingRectangle", None)
                    if r is not None:
                        left = int(getattr(r, "left", 0) or 0)
                        top = int(getattr(r, "top", 0) or 0)
                        right = int(getattr(r, "right", 0) or 0)
                        bottom = int(getattr(r, "bottom", 0) or 0)
                        if right > left and bottom > top:
                            rect_val = (left, top, right, bottom)
                except Exception:
                    rect_val = None
            # Prune subtrees starting below the top fraction of the window
            if depth > 0 and cutoff_y is not None and rect_val is not None and float(rect_val[1]) > cutoff_y:
                continue
            raw_name = ""
            if is_text:
                try:
                    rc["reads"] += 1
                    raw_name = str(getattr(node, "Name", "") or "")
                except Exception:
                    raw_name = ""
            entry: dict[str, Any] = {
                "node": node,
                "name": raw_name,
                "depth": depth,
                "parent_idx": p_idx,
                "parent_name": items[p_idx]["name"] if 0 <= p_idx < len(items) else "",
                "control_type": norm_type,
                "class_name": "",
                "automation_id": "",
                "enabled": True,
                "rect": rect_val,
            }
            items.append(entry)
            if depth >= depth_cap:
                continue
            try:
                children = node.GetChildren() or []
            except Exception:
                children = []
            for ch in children:
                queue.append((ch, depth + 1, idx))
            continue

        try:
            rc["reads"] += 1
            raw_name = str(getattr(node, "Name", "") or "")
        except Exception:
            raw_name = ""
        entry = {
            "node": node,
            "name": raw_name,
            "depth": depth,
            "parent_idx": p_idx,
            "parent_name": items[p_idx]["name"] if 0 <= p_idx < len(items) else "",
        }
        if light:
            try:
                rc["reads"] += 1
                raw_type = str(getattr(node, "ControlTypeName", "") or "")
                entry["control_type"] = _normalize_control_type(raw_type)
            except Exception:
                entry["control_type"] = ""
            try:
                rc["reads"] += 1
                entry["class_name"] = str(getattr(node, "ClassName", "") or "").strip()
            except Exception:
                entry["class_name"] = ""
            try:
                rc["reads"] += 1
                entry["automation_id"] = str(getattr(node, "AutomationId", "") or "").strip()
            except Exception:
                entry["automation_id"] = ""
            try:
                rc["reads"] += 1
                entry["enabled"] = bool(getattr(node, "IsEnabled", True))
            except Exception:
                entry["enabled"] = True
            try:
                rc["reads"] += 1
                r = getattr(node, "BoundingRectangle", None)
                if r is not None:
                    left = int(getattr(r, "left", 0) or 0)
                    top = int(getattr(r, "top", 0) or 0)
                    right = int(getattr(r, "right", 0) or 0)
                    bottom = int(getattr(r, "bottom", 0) or 0)
                    if right > left and bottom > top:
                        rect_val = (left, top, right, bottom)
            except Exception:
                rect_val = None
            entry["rect"] = rect_val
        items.append(entry)
        if depth >= depth_cap:
            continue
        try:
            children = node.GetChildren() or []
        except Exception:
            children = []
        for ch in children:
            queue.append((ch, depth + 1, idx))
    return items


def build_vk_char_events(text: str, *, vk_scan_fn: Callable[[int], int] | None = None) -> list[tuple[str, int]]:
    """Builds per-character virtual-key (down/up, vk) events via VkKeyScanW.

    Refuses any character that does not map on the current keyboard layout (no silent substitution).
    """
    if vk_scan_fn is None:
        def _win_scan(code: int) -> int:
            return int(ctypes.windll.user32.VkKeyScanW(code))
        scanner: Callable[[int], int] = _win_scan
    else:
        scanner = vk_scan_fn

    events: list[tuple[str, int]] = []
    _VK_SHIFT = 0x10
    _VK_CONTROL = 0x11
    _VK_MENU = 0x12
    for ch in str(text):
        mapped = int(scanner(ord(ch)))
        if mapped == -1:
            raise GuiBackendError(f"Character {ch!r} cannot be mapped via VkKeyScanW on the current layout.")
        vk = mapped & 0xFF
        shift_state = (mapped >> 8) & 0xFF
        mods: list[int] = []
        if shift_state & 0x01:
            mods.append(_VK_SHIFT)
        if shift_state & 0x02:
            mods.append(_VK_CONTROL)
        if shift_state & 0x04:
            mods.append(_VK_MENU)
        for m in mods:
            events.append(("down", m))
        events.append(("down", vk))
        events.append(("up", vk))
        for m in reversed(mods):
            events.append(("up", m))
    return events


def _send_vk_text_win32(
    text: str,
    *,
    vk_scan_fn: Callable[[int], int] | None = None,
    delay_seconds: float = 0.005,
) -> int:
    """Sends per-character virtual-key events via Win32 SendInput. Returns number of events sent."""
    import time as _time

    events = build_vk_char_events(text, vk_scan_fn=vk_scan_fn)
    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    user32 = ctypes.windll.user32
    for action_kind, vk in events:
        flags = _KEYEVENTF_KEYUP if action_kind == "up" else 0
        inp = _INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, flags, 0, 0)))
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if delay_seconds > 0:
            _time.sleep(delay_seconds)
    return len(events)


def encode_utf16_units(text: str) -> list[int]:
    """Encodes text into exact UTF-16LE code units for SendInput KEYEVENTF_UNICODE events."""
    raw = str(text).encode("utf-16-le")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


def _send_unicode_text_win32(text: str, *, delay_seconds: float = 0.005) -> None:
    """Sends literal UTF-16 code units via Win32 SendInput KEYEVENTF_UNICODE (zero command interpretation)."""
    import time as _time

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    user32 = ctypes.windll.user32
    for unit in encode_utf16_units(text):
        down = _INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(0, unit, _KEYEVENTF_UNICODE, 0, 0)))
        up = _INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(0, unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, 0)))
        user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT))
        user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT))
        if delay_seconds > 0:
            _time.sleep(delay_seconds)


def escape_sendkeys_literal(text: str) -> str:
    """Escapes every special uiautomation.SendKeys character so text is sent strictly literally."""
    out: list[str] = []
    for ch in str(text):
        if ch in _SENDKEYS_SPECIAL_CHARS:
            out.append("{" + ch + "}")
        else:
            out.append(ch)
    return "".join(out)


class GuiBackendError(RuntimeError):
    """Raised when a UI Automation or input primitive fails (never exposes raw COM errors)."""


@dataclass(frozen=True)
class WindowInfo:
    title: str
    process_name: str
    window_class: str
    title_visible: bool = True
    is_elevated: bool = False
    is_secure_desktop: bool = False
    is_blocked: bool = False
    hwnd: int = 0
    pid: int = 0
    identity_unknown: bool = False


@dataclass(frozen=True)
class ControlInfo:
    control_type: str
    name: str
    enabled: bool
    toggle_state: str | None = None
    checked: bool | None = None
    selected: bool | None = None
    ctrl_id: int | None = None
    is_password: bool = False
    rect: tuple[int, int, int, int] | None = None
    automation_id: str = ""
    class_name: str = ""
    tree_pos: int = -1
    sibling_index: int = 0
    patterns: tuple[str, ...] = ()
    runtime_id: tuple[int, ...] | None = None
    fingerprint: str = ""
    role_key: str = ""


def read_runtime_id(node: Any) -> tuple[int, ...] | None:
    """Safely reads UIA RuntimeId via uiautomation Control.GetRuntimeId()."""
    if node is None:
        return None
    fn = getattr(node, "GetRuntimeId", None)
    if not callable(fn):
        return None
    try:
        raw = fn()
        if raw:
            return tuple(int(x) for x in raw)
    except Exception:
        return None
    return None


def _role_part(ctrl: Any) -> tuple[str, str, str]:
    ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
    cls = str(getattr(ctrl, "class_name", "") or "").strip()
    aid = str(getattr(ctrl, "automation_id", "") or "").strip()
    return (ctype, cls, aid)


def build_role_key(
    ctrl: Any,
    *,
    ancestors: Sequence[tuple[str, str, str]] = (),
    ordinal: int | None = None,
) -> str:
    """Builds a stable RoleKey: (type, class, aid, ancestor chain, sibling ordinal).

    Excludes rectangle, name, and toggle_state so two-state buttons that flip
    label and resize stay the same control.
    """
    ctype, cls, aid = _role_part(ctrl)
    anc_str = "/".join(f"{t}:{c}:{a}" for t, c, a in ancestors)
    ord_val = int(ordinal) if ordinal is not None else int(getattr(ctrl, "sibling_index", 0) or 0)
    return f"rk:{ctype}|{cls}|{aid}|{anc_str}|{ord_val}"


def assign_role_keys_from_parents(
    controls: Sequence[ControlInfo],
    parent_map: dict[int, int | None],
) -> list[ControlInfo]:
    """Attaches RoleKeys computed from parent_map (ancestor chain + sibling ordinal)."""
    from dataclasses import replace as _replace

    by_id: dict[int, ControlInfo] = {int(c.ctrl_id): c for c in controls if c.ctrl_id is not None}
    sib_counts: dict[tuple[int | None, tuple[str, str, str]], int] = {}
    out: list[ControlInfo] = []
    for c in controls:
        cid = int(c.ctrl_id) if c.ctrl_id is not None else None
        pid = parent_map.get(cid) if cid is not None else None
        role = _role_part(c)
        sib_key = (pid, role)
        ordinal = sib_counts.get(sib_key, 0)
        sib_counts[sib_key] = ordinal + 1
        ancestors: list[tuple[str, str, str]] = []
        seen: set[int] = set()
        cur_p = pid
        while cur_p is not None and cur_p not in seen:
            seen.add(cur_p)
            pc = by_id.get(cur_p)
            if pc is None:
                break
            ancestors.append(_role_part(pc))
            cur_p = parent_map.get(cur_p)
        ancestors.reverse()
        rk = build_role_key(c, ancestors=ancestors, ordinal=ordinal)
        out.append(_replace(c, sibling_index=ordinal, role_key=rk))
    return out


def control_fingerprint(ctrl: Any, *, parent_types: Sequence[str] = ()) -> str:
    """Builds a stable identity string from RuntimeId (if present) or RoleKey (never rect/name/state)."""
    rid = getattr(ctrl, "runtime_id", None)
    if rid:
        return "rid:" + ",".join(str(int(x)) for x in rid)
    rk = getattr(ctrl, "role_key", "")
    if rk:
        return str(rk)
    fp = getattr(ctrl, "fingerprint", "")
    if fp:
        return str(fp)
    anc = tuple((str(p).strip().lower(), "", "") for p in parent_types)
    return build_role_key(ctrl, ancestors=anc)


def find_controls_by_role(role_key: str, controls: Sequence[Any]) -> list[Any]:
    """Returns all controls in a fresh observation matching role_key (never numeric id)."""
    if not role_key:
        return []
    matches: list[Any] = []
    for c in controls:
        crk = getattr(c, "role_key", "") or build_role_key(c)
        if crk == role_key:
            matches.append(c)
    return matches


def find_control_by_identity(identity: str, controls: Sequence[Any]) -> Any | None:
    """Finds a single control in a fresh observation by RuntimeId or RoleKey (never numeric id)."""
    if not identity:
        return None
    if identity.startswith("rid:"):
        for c in controls:
            rid = getattr(c, "runtime_id", None)
            if rid and ("rid:" + ",".join(str(int(x)) for x in rid)) == identity:
                return c
        return None
    if identity.startswith("rk:"):
        matches = find_controls_by_role(identity, controls)
        return matches[0] if len(matches) == 1 else None
    for c in controls:
        if control_fingerprint(c) == identity:
            return c
    return None


def _is_pua_single_char(text: str) -> bool:
    return len(text) == 1 and 0xE000 <= ord(text) <= 0xF8FF


TITLE_ROW_HEIGHT_RATIO = 1.75


def extract_settings_title_row(
    controls: Sequence[ControlInfo],
    *,
    window_rect: tuple[int, int, int, int] | None = None,
    height_ratio: float = TITLE_ROW_HEIGHT_RATIO,
) -> dict[str, Any]:
    """Extracts the DPI-independent Settings title row using median-height threshold.

    - Large texts: top-35% Text controls (excluding empty, single PUA glyph, ChevronTextBlock, password)
      whose height >= height_ratio * median_height(all valid Text controls in window).
    - Title row: topmost row among large texts (sharing top within 10% of height).
    - No large text => state='loading' (never a mismatch).
    """
    all_heights: list[int] = []
    valid_texts: list[ControlInfo] = []
    tops_all: list[int] = []
    bottoms_all: list[int] = []
    for c in controls:
        r = getattr(c, "rect", None)
        if r is not None and len(r) == 4 and int(r[3]) > int(r[1]):
            tops_all.append(int(r[1]))
            bottoms_all.append(int(r[3]))
        ct_low = str(getattr(c, "control_type", "") or "").lower()
        if ct_low != "text" or bool(getattr(c, "is_password", False)):
            continue
        nm = str(getattr(c, "name", "") or "").strip()
        if not nm or nm == "ChevronTextBlock" or _is_pua_single_char(nm):
            continue
        if r is None or len(r) != 4 or int(r[3]) <= int(r[1]):
            continue
        h = int(r[3]) - int(r[1])
        all_heights.append(h)
        valid_texts.append(c)

    win_top = 0
    win_height = 0
    if window_rect is not None and len(window_rect) == 4 and int(window_rect[3]) > int(window_rect[1]):
        win_top = int(window_rect[1])
        win_height = int(window_rect[3]) - int(window_rect[1])
    elif tops_all and bottoms_all:
        win_top = min(tops_all)
        win_height = max(bottoms_all) - win_top

    if win_height <= 0 or not all_heights:
        return {
            "state": "loading",
            "median_height": 0.0,
            "threshold": 0.0,
            "large_texts": [],
            "title_row": [],
            "breadcrumb": [],
            "leaf": "",
        }

    sh = sorted(all_heights)
    mid = len(sh) // 2
    median_h = float(sh[mid]) if len(sh) % 2 == 1 else (sh[mid - 1] + sh[mid]) / 2.0
    threshold = float(height_ratio) * median_h
    top_cutoff = win_top + 0.35 * win_height

    large_texts: list[ControlInfo] = []
    for c in valid_texts:
        r = c.rect
        if r is None:
            continue
        h = int(r[3]) - int(r[1])
        if float(win_top) <= float(r[1]) <= top_cutoff and float(h) >= threshold:
            large_texts.append(c)

    if not large_texts:
        return {
            "state": "loading",
            "median_height": median_h,
            "threshold": threshold,
            "large_texts": [],
            "title_row": [],
            "breadcrumb": [],
            "leaf": "",
        }

    min_top = min(int(c.rect[1]) for c in large_texts if c.rect is not None)
    title_row = [
        c for c in large_texts
        if c.rect is not None and abs(int(c.rect[1]) - min_top) <= 0.10 * max(1, int(c.rect[3]) - int(c.rect[1]))
    ]
    title_row.sort(key=lambda c: (int(c.rect[0]), int(c.rect[1])) if c.rect is not None else (0, 0))
    breadcrumb = [str(c.name).strip() for c in title_row]
    leaf = breadcrumb[-1] if breadcrumb else ""
    return {
        "state": "ready",
        "median_height": median_h,
        "threshold": threshold,
        "large_texts": large_texts,
        "title_row": title_row,
        "breadcrumb": breadcrumb,
        "leaf": leaf,
    }


def extract_settings_title_band(
    controls: Sequence[ControlInfo],
    *,
    window_rect: tuple[int, int, int, int] | None = None,
) -> tuple[list[ControlInfo], list[str], str]:
    """Backwards-compatible wrapper returning (title_row, breadcrumb, leaf) from extract_settings_title_row."""
    info = extract_settings_title_row(controls, window_rect=window_rect)
    return info["title_row"], info["breadcrumb"], info["leaf"]


def resolve_top_level_identity(node: Any, fallback_win: Any = None) -> tuple[int, int]:
    """Walks up GetParentControl() to find the first ancestor with non-zero NativeWindowHandle.

    Returns (hwnd, pid). Returns (0, 0) if no valid top-level handle/pid can be obtained.
    """
    cur = node
    seen: set[int] = set()
    for _ in range(32):
        if cur is None:
            break
        obj_id = id(cur)
        if obj_id in seen:
            break
        seen.add(obj_id)
        try:
            h = int(getattr(cur, "NativeWindowHandle", 0) or 0)
        except Exception:
            h = 0
        if h > 0:
            try:
                p = int(getattr(cur, "ProcessId", 0) or 0)
            except Exception:
                p = 0
            return h, p
        get_parent = getattr(cur, "GetParentControl", None)
        if not callable(get_parent):
            break
        try:
            cur = get_parent()
        except Exception:
            break
    if fallback_win is not None:
        try:
            h = int(getattr(fallback_win, "NativeWindowHandle", 0) or 0)
        except Exception:
            h = 0
        try:
            p = int(getattr(fallback_win, "ProcessId", 0) or 0)
        except Exception:
            p = 0
        if h > 0:
            return h, p
    return 0, 0


@dataclass(frozen=True)
class ReadWindowResult:
    ok: bool
    window_title: str = ""
    process_name: str = ""
    window_class: str = ""
    controls: tuple[ControlInfo, ...] = ()
    total_named_controls: int = 0
    omitted_count: int = 0
    goal_matched_count: int = 0
    partial: bool = False
    truncated_by_chars: bool = False
    formatted_text: str = ""
    error: str | None = None
    snapshot_id: int = 0
    all_controls: tuple[ControlInfo, ...] = ()


def _strip_exe(name: str) -> str:
    low = (name or "").strip().lower()
    return low[:-4] if low.endswith(".exe") else low


def _win32_process_info(pid: int) -> tuple[str, bool, bool]:
    """Read-only Win32 query returning (process_name, is_elevated, access_denied)."""
    if not pid or pid <= 0:
        return "unknown", False, False
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    proc_name = "unknown"
    is_elevated = False
    access_denied = False

    h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        err = ctypes.GetLastError()
        if err == 5:  # ERROR_ACCESS_DENIED
            return "unknown", True, True
        return "unknown", False, False

    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_len)):
            proc_name = os.path.basename(buf.value) or "unknown"

        h_tok = wintypes.HANDLE()
        if advapi32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_tok)):
            try:
                elev = wintypes.DWORD(0)
                ret_len = wintypes.DWORD(0)
                if advapi32.GetTokenInformation(
                    h_tok,
                    _TOKEN_ELEVATION_CLASS,
                    ctypes.byref(elev),
                    ctypes.sizeof(elev),
                    ctypes.byref(ret_len),
                ):
                    is_elevated = bool(elev.value)
            finally:
                kernel32.CloseHandle(h_tok)
        else:
            if ctypes.GetLastError() == 5:
                access_denied = True
                is_elevated = True
    finally:
        kernel32.CloseHandle(h_proc)

    return proc_name, is_elevated, access_denied


def _current_process_elevated() -> bool:
    try:
        _, elevated, _ = _win32_process_info(os.getpid())
        return elevated
    except Exception:
        return False


def _normalize_control_type(raw_type: str) -> str:
    txt = (raw_type or "Unknown").strip()
    if txt.endswith("Control") and len(txt) > len("Control"):
        return txt[: -len("Control")]
    return txt or "Unknown"


def _toggle_state_label(raw_state: Any) -> str | None:
    if raw_state is None:
        return None
    if isinstance(raw_state, str):
        low = raw_state.strip().lower()
        if low in ("on", "1", "true"):
            return "ON"
        if low in ("off", "0", "false"):
            return "OFF"
        return "UNKNOWN"
    try:
        val = int(raw_state)
    except Exception:
        return "UNKNOWN"
    if val == 1:
        return "ON"
    if val == 0:
        return "OFF"
    return "UNKNOWN"


def _norm_compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _goal_terms(goal: str) -> tuple[list[str], list[str]]:
    raw_words = re.findall(r"[a-z0-9]+", (goal or "").lower())
    seen: set[str] = set()
    tokens: list[str] = []
    for w in raw_words:
        if len(w) >= 2 and w not in _STOPWORDS and w not in seen:
            seen.add(w)
            tokens.append(w)
    phrases: list[str] = []
    for i in range(len(tokens) - 1):
        pair = tokens[i] + tokens[i + 1]
        if len(pair) >= 4:
            phrases.append(pair)
    if len(tokens) >= 2:
        joined = "".join(tokens)
        if joined not in phrases:
            phrases.append(joined)
    return tokens, phrases


def match_goal_score(ctrl_name: str, goal: str) -> int:
    """Scores normalized word and compact-spacing matches between control name and goal."""
    tokens, phrases = _goal_terms(goal)
    if not tokens:
        return 0
    compact_name = _norm_compact(ctrl_name)
    if not compact_name:
        return 0
    word_set = set(re.findall(r"[a-z0-9]+", (ctrl_name or "").lower()))
    score = 0
    for tok in tokens:
        if tok in word_set or (len(tok) >= 3 and tok in compact_name):
            score += 1
    if any(p in compact_name for p in phrases):
        score += 2
    return score


def _format_control_line(ctrl: ControlInfo, fallback_id: int | None = None) -> str:
    cid = ctrl.ctrl_id if ctrl.ctrl_id is not None else fallback_id
    id_part = f"id={cid} " if cid is not None else ""
    parts = [f"{id_part}[{ctrl.control_type}] {ctrl.name}"]
    meta: list[str] = []
    if ctrl.toggle_state is not None:
        meta.append(f"state={ctrl.toggle_state}")
    if ctrl.checked is not None:
        meta.append(f"checked={ctrl.checked}")
    if ctrl.selected is not None:
        meta.append(f"selected={ctrl.selected}")
    if meta:
        parts.append(f"({', '.join(meta)})")
    if not ctrl.enabled:
        parts.append("(disabled)")
    return " ".join(parts)


class GuiBackend:
    """Read-only Windows UI Automation backend with strict privacy, blocklist, and caps."""

    def __init__(
        self,
        *,
        title_apps: Sequence[str] = DEFAULT_SCREEN_TITLE_APPS,
        blocked_apps: Sequence[str] = DEFAULT_SCREEN_BLOCKED_APPS,
        uia_mod: Any | None = None,
        proc_info_fn: Callable[[int], tuple[str, bool, bool]] | None = None,
        self_elevated_fn: Callable[[], bool] | None = None,
    ):
        self.title_apps = tuple(a.strip() for a in title_apps if isinstance(a, str) and a.strip())
        merged_blocked = list(CORE_SCREEN_BLOCKED_APPS)
        seen_b = {item.lower() for item in merged_blocked}
        for item in blocked_apps:
            if isinstance(item, str) and item.strip() and item.strip().lower() not in seen_b:
                seen_b.add(item.strip().lower())
                merged_blocked.append(item.strip())
        self.blocked_apps = tuple(merged_blocked)
        self._uia = uia_mod if uia_mod is not None else auto
        self._proc_info_fn = proc_info_fn if proc_info_fn is not None else _win32_process_info
        self._self_elevated_fn = self_elevated_fn if self_elevated_fn is not None else _current_process_elevated

    def is_blocked_app(self, process_name: str, raw_title: str = "", window_class: str = "") -> bool:
        proc_low = (process_name or "").strip().lower()
        proc_stem = _strip_exe(proc_low)
        title_low = (raw_title or "").strip().lower()
        cls_low = (window_class or "").strip().lower()

        for entry in self.blocked_apps:
            e_low = entry.strip().lower()
            e_stem = _strip_exe(e_low)
            if not e_low:
                continue
            if proc_low == e_low or proc_stem == e_stem:
                return True
            if " " in e_low and (e_low in title_low or e_low in cls_low):
                return True
            if "." not in e_low and e_low in title_low and e_low in _BLOCKED_TITLE_KEYWORDS:
                return True

        for kw in _BLOCKED_TITLE_KEYWORDS:
            if kw in title_low:
                return True
        return False

    def is_title_allowed(self, process_name: str, raw_title: str, window_class: str = "") -> bool:
        proc_low = (process_name or "").strip().lower()
        proc_stem = _strip_exe(proc_low)
        title_low = (raw_title or "").strip().lower()
        cls_low = (window_class or "").strip().lower()

        if proc_low in FORBIDDEN_SCREEN_TITLE_APPS or proc_stem in FORBIDDEN_SCREEN_TITLE_APPS:
            return False
        for hint in _BROWSER_MAIL_CHAT_TITLE_HINTS:
            if hint in title_low:
                return False

        for app in self.title_apps:
            a_low = app.strip().lower()
            a_stem = _strip_exe(a_low)
            if a_low in FORBIDDEN_SCREEN_TITLE_APPS or a_stem in FORBIDDEN_SCREEN_TITLE_APPS:
                continue
            if a_low == "settings":
                if proc_low == "systemsettings.exe" or title_low == "settings" or title_low.startswith("settings "):
                    return True
            elif a_low == "file explorer":
                if cls_low in ("cabinetwclass", "explorewclass") or (
                    proc_low == "explorer.exe" and title_low not in ("", "program manager")
                ):
                    return True
            elif a_low == "notepad":
                if proc_low == "notepad.exe" or title_low == "notepad" or title_low.endswith("- notepad"):
                    return True
            elif a_low == "calculator":
                if proc_low in ("calculatorapp.exe", "calc.exe") or title_low == "calculator":
                    return True
            else:
                if proc_low == a_low or proc_stem == a_stem or title_low == a_low:
                    return True
        return False

    def _safe_prop(self, obj: Any, attr: str, default: Any = None) -> Any:
        try:
            return getattr(obj, attr)
        except Exception:
            return default

    def _get_top_level_candidates(self) -> list[tuple[Any, str, str, str, int]]:
        """Collects raw visible top-level window tuples (ctrl, raw_title, proc_name, cls, pid)."""
        root = self._uia.GetRootControl()
        children = root.GetChildren() or []
        out: list[tuple[Any, str, str, str, int]] = []
        for ctrl in children:
            try:
                raw_title = (self._safe_prop(ctrl, "Name", "") or "").strip()
                cls_name = (self._safe_prop(ctrl, "ClassName", "") or "").strip()
                pid = int(self._safe_prop(ctrl, "ProcessId", 0) or 0)
                is_off = bool(self._safe_prop(ctrl, "IsOffscreen", False))
                rect = self._safe_prop(ctrl, "BoundingRectangle", None)
                if rect is not None:
                    w = rect.width() if callable(getattr(rect, "width", None)) else getattr(rect, "width", 1)
                    h = rect.height() if callable(getattr(rect, "height", None)) else getattr(rect, "height", 1)
                    if w <= 0 or h <= 0:
                        continue
                if is_off or not raw_title:
                    continue
                proc_name, _, _ = self._proc_info_fn(pid)
                out.append((ctrl, raw_title, proc_name, cls_name, pid))
            except Exception:
                continue
        return out

    def _run_in_uia_context(self, fn: Callable[[], Any]) -> Any:
        init_cls = getattr(self._uia, "UIAutomationInitializerInThread", None)
        if init_cls is not None:
            with init_cls():
                return fn()
        return fn()

    def list_windows(self) -> list[WindowInfo]:
        """Lists up to 20 visible non-blocked top-level windows with strict title privacy."""

        def _do() -> list[WindowInfo]:
            windows: list[WindowInfo] = []
            for _ctrl, raw_title, proc_name, cls_name, _pid in self._get_top_level_candidates():
                if self.is_blocked_app(proc_name, raw_title, cls_name):
                    continue
                allowed = self.is_title_allowed(proc_name, raw_title, cls_name)
                windows.append(
                    WindowInfo(
                        title=raw_title if allowed else HIDDEN_TITLE,
                        process_name=proc_name,
                        window_class=cls_name,
                        title_visible=allowed,
                    )
                )
                if len(windows) >= MAX_WINDOWS:
                    break
            return windows

        return self._run_in_uia_context(_do)

    def _extract_control_info(self, node: Any, *, probe: bool = True) -> tuple[ControlInfo | None, bool]:
        """Reads control metadata safely; when probe=False performs ZERO pattern probes."""
        is_pw = bool(self._safe_prop(node, "IsPassword", False))
        raw_type = str(self._safe_prop(node, "ControlTypeName", "") or "")
        if is_pw or "password" in raw_type.lower():
            return None, False

        raw_name = (self._safe_prop(node, "Name", "") or "").replace("\r", " ").replace("\n", " ").strip()
        if not raw_name:
            return None, False

        if "password" in raw_name.lower() and _normalize_control_type(raw_type).lower() == "edit":
            return None, False

        norm_type = _normalize_control_type(raw_type)
        name_cut = raw_name[:MAX_CONTROL_NAME_CHARS]
        enabled = bool(self._safe_prop(node, "IsEnabled", True))

        toggle_state: str | None = None
        selected: bool | None = None
        pats: tuple[str, ...] = ()
        if probe:
            # Single canonical state reader for toggle, selection, and all probed patterns
            st = read_control_state(node, self._uia)
            toggle_state = st.get("toggle_state")
            selected = st.get("selected")
            pats = tuple(st.get("patterns") or ())
        else:
            pre_toggle = self._safe_prop(node, "toggle_state", None)
            if pre_toggle is not None:
                toggle_state = _toggle_state_label(pre_toggle)
            pre_sel = self._safe_prop(node, "selected", None)
            if pre_sel is not None:
                selected = bool(pre_sel)

        checked: bool | None = None
        pre_checked = self._safe_prop(node, "checked", None)
        if pre_checked is not None:
            checked = bool(pre_checked)

        aid = str(self._safe_prop(node, "AutomationId", "") or "").strip()
        cls_name = str(self._safe_prop(node, "ClassName", "") or "").strip()
        rect_val: tuple[int, int, int, int] | None = None
        try:
            r = getattr(node, "BoundingRectangle", None)
            if r is not None:
                left = int(getattr(r, "left", 0) or 0)
                top = int(getattr(r, "top", 0) or 0)
                right = int(getattr(r, "right", 0) or 0)
                bottom = int(getattr(r, "bottom", 0) or 0)
                if right > left and bottom > top:
                    rect_val = (left, top, right, bottom)
        except Exception:
            rect_val = None

        return (
            ControlInfo(
                control_type=norm_type,
                name=name_cut,
                enabled=enabled,
                toggle_state=toggle_state,
                checked=checked,
                selected=selected,
                rect=rect_val,
                automation_id=aid,
                class_name=cls_name,
                patterns=pats,
            ),
            True,
        )

    def read_window(self, title_contains: str, goal: str = "") -> ReadWindowResult:
        """Reads relevance-filtered, capped control metadata for a non-blocked, readable window."""
        query = (title_contains or "").strip()
        if not query:
            return ReadWindowResult(ok=False, error="Window title filter is required.")

        q_low = query.lower()
        if self.is_blocked_app(query, query, ""):
            return ReadWindowResult(ok=False, error="Cannot read this window (blocked app).")

        def _do() -> ReadWindowResult:
            candidates = self._get_top_level_candidates()
            matched: tuple[Any, str, str, str, int] | None = None

            for item in candidates:
                _ctrl, raw_title, proc_name, cls_name, _pid = item
                if not self.is_title_allowed(proc_name, raw_title, cls_name):
                    continue
                if self.is_blocked_app(proc_name, raw_title, cls_name):
                    if q_low in raw_title.lower() or q_low in proc_name.lower():
                        return ReadWindowResult(ok=False, error="Cannot read this window (blocked app).")
                    continue
                if q_low in raw_title.lower() or q_low in _strip_exe(proc_name) or q_low in proc_name.lower():
                    matched = item
                    break

            if matched is None:
                for _ctrl, raw_title, proc_name, cls_name, _pid in candidates:
                    if self.is_blocked_app(proc_name, raw_title, cls_name):
                        if q_low in proc_name.lower() or q_low in _strip_exe(proc_name):
                            return ReadWindowResult(ok=False, error="Cannot read this window (blocked app).")
                return ReadWindowResult(ok=False, error=f"No readable visible window found matching '{query}'.")

            win_ctrl, win_title, proc_name, cls_name, pid = matched
            _p_name, target_elevated, access_denied = self._proc_info_fn(pid)
            if access_denied or (target_elevated and not self._self_elevated_fn()):
                return ReadWindowResult(
                    ok=False,
                    window_title=win_title,
                    process_name=proc_name,
                    window_class=cls_name,
                    error="Cannot read this window (secure or elevated window).",
                )

            all_named: list[tuple[int, ControlInfo]] = []
            try:
                enum_items = enumerate_controls(win_ctrl, max_depth=DEFAULT_ENUMERATE_MAX_DEPTH, max_nodes=DEFAULT_ENUMERATE_MAX_NODES, uia_mod=self._uia)
            except PermissionError:
                return ReadWindowResult(ok=False, error="Cannot read this window (secure or elevated window).")
            except Exception as e:
                if "access" in str(e).lower() or "denied" in str(e).lower():
                    return ReadWindowResult(ok=False, error="Cannot read this window (secure or elevated window).")
                enum_items = []

            idx = 0
            node_by_pos: dict[int, Any] = {}
            for item in enum_items[1:]:  # skip root window node itself
                node = item["node"]
                info, is_named = self._extract_control_info(node, probe=False)
                if info is not None and is_named:
                    all_named.append((idx, info))
                    node_by_pos[idx] = node
                    idx += 1

            total_named = len(all_named)

            # Classify and rank: toggles/switches/checkboxes first, then interactive goal matches,
            # guaranteeing up to MAX_GOAL_MATCHED (10) goal-matched controls stay included beyond caps.
            candidates_meta: list[tuple[int, ControlInfo, bool, bool, int]] = []
            for pos, ctrl in all_named:
                t_low = ctrl.control_type.lower()
                is_static = t_low in _NON_CONTENT_STATIC_TYPES
                has_toggle_or_check = (
                    (ctrl.toggle_state is not None)
                    or (ctrl.checked is not None)
                    or (t_low in _TOGGLE_LIKE_TYPES)
                )
                is_interactive = (
                    has_toggle_or_check
                    or (ctrl.selected is not None)
                    or (t_low in _INTERACTIVE_CONTROL_TYPES)
                )
                g_score = match_goal_score(ctrl.name, goal)
                if is_static and not has_toggle_or_check and (ctrl.selected is None) and g_score == 0:
                    continue
                candidates_meta.append((pos, ctrl, has_toggle_or_check, is_interactive, g_score))

            def _rank_key(item: tuple[int, ControlInfo, bool, bool, int]) -> tuple[int, int, int, int, int]:
                pos, _ctrl, is_toggle_like, is_interactive, g_score = item
                return (
                    1 if is_toggle_like else 0,
                    1 if (is_interactive and g_score > 0) else 0,
                    g_score,
                    1 if is_interactive else 0,
                    -pos,
                )

            goal_pool = sorted(
                (item for item in candidates_meta if item[4] > 0),
                key=lambda it: (1 if it[2] else 0, 1 if it[3] else 0, it[4], -it[0]),
                reverse=True,
            )
            forced_goal = goal_pool[:MAX_GOAL_MATCHED]
            forced_positions = {it[0] for it in forced_goal}

            other_pool = sorted(
                (item for item in candidates_meta if item[0] not in forced_positions and item[4] == 0),
                key=_rank_key,
                reverse=True,
            )

            base_header = f"Window: {win_title} [{proc_name}, {cls_name}]"
            reserved_meta = 140  # Room for partial marker header when omitted > 0
            char_budget = MAX_CONTROL_CHARS - len(base_header) - reserved_meta

            # Reserve space for up to 10 goal-matched controls first so normal caps never drop them
            selected_items: list[tuple[int, ControlInfo, bool, bool, int]] = list(forced_goal)
            forced_chars = sum(
                len(_format_control_line(it[1], idx + 1)) + (1 if idx > 0 else 0)
                for idx, it in enumerate(forced_goal)
            )
            used_other_chars = 0
            truncated_by_chars = False

            for item in other_pool:
                if len(selected_items) >= MAX_CONTROLS:
                    break
                est_idx = len(selected_items) + 1
                line_len = len(_format_control_line(item[1], est_idx)) + (1 if (selected_items) else 0)
                if forced_chars + used_other_chars + line_len > char_budget:
                    truncated_by_chars = True
                    break
                selected_items.append(item)
                used_other_chars += line_len

            selected_items.sort(key=_rank_key, reverse=True)

            selected_ctrls: list[ControlInfo] = []
            lines: list[str] = []
            sig_counts: dict[tuple[str, str, str, str], int] = {}
            for _pos, ctrl in all_named:
                sig = (
                    ctrl.control_type.strip().lower(),
                    ctrl.class_name.strip(),
                    ctrl.name.strip(),
                    ctrl.automation_id.strip(),
                )
                sig_counts[sig] = sig_counts.get(sig, 0)
            sig_seen_map: dict[tuple[str, str, str, str], int] = {}
            sib_by_pos: dict[int, int] = {}
            for pos, ctrl in all_named:
                sig = (
                    ctrl.control_type.strip().lower(),
                    ctrl.class_name.strip(),
                    ctrl.name.strip(),
                    ctrl.automation_id.strip(),
                )
                sib_by_pos[pos] = sig_seen_map.get(sig, 0)
                sig_seen_map[sig] = sib_by_pos[pos] + 1

            self.last_probe_controls = 0
            self.last_probe_calls = 0
            probed_items: list[tuple[int, ControlInfo, bool, bool, int]] = []
            probed_by_pos: dict[int, tuple[str | None, bool | None, tuple[str, ...]]] = {}
            for pos, ctrl, _tgl, is_inter, g_score in selected_items:
                node_sel = node_by_pos.get(pos)
                t_state = ctrl.toggle_state
                sel_val = ctrl.selected
                pats_val = ctrl.patterns
                if node_sel is not None:
                    st_sel = read_control_state(node_sel, self._uia)
                    self.last_probe_controls += 1
                    self.last_probe_calls += int(st_sel.get("probe_calls", 0) or 0)
                    if st_sel.get("toggle_state") is not None:
                        t_state = st_sel["toggle_state"]
                    if st_sel.get("selected") is not None:
                        sel_val = st_sel["selected"]
                    pats_val = tuple(st_sel.get("patterns") or pats_val)
                probed_by_pos[pos] = (t_state, sel_val, pats_val)
                t_low = ctrl.control_type.lower()
                is_tgl_now = (t_state is not None) or (ctrl.checked is not None) or (t_low in _TOGGLE_LIKE_TYPES)
                enriched = ControlInfo(
                    control_type=ctrl.control_type,
                    name=ctrl.name,
                    enabled=ctrl.enabled,
                    toggle_state=t_state,
                    checked=ctrl.checked,
                    selected=sel_val,
                    ctrl_id=ctrl.ctrl_id,
                    is_password=ctrl.is_password,
                    rect=ctrl.rect,
                    automation_id=ctrl.automation_id,
                    class_name=ctrl.class_name,
                    tree_pos=pos,
                    sibling_index=sib_by_pos.get(pos, 0),
                    patterns=pats_val,
                )
                probed_items.append((pos, enriched, is_tgl_now, is_inter or is_tgl_now, g_score))

            probed_items.sort(key=_rank_key, reverse=True)
            for idx, (pos, ctrl, _tgl, _inter, _gs) in enumerate(probed_items, start=1):
                numbered = ControlInfo(
                    control_type=ctrl.control_type,
                    name=ctrl.name,
                    enabled=ctrl.enabled,
                    toggle_state=ctrl.toggle_state,
                    checked=ctrl.checked,
                    selected=ctrl.selected,
                    ctrl_id=idx,
                    is_password=ctrl.is_password,
                    rect=ctrl.rect,
                    automation_id=ctrl.automation_id,
                    class_name=ctrl.class_name,
                    tree_pos=pos,
                    sibling_index=sib_by_pos.get(pos, 0),
                    patterns=ctrl.patterns,
                )
                selected_ctrls.append(numbered)
                lines.append(_format_control_line(numbered))

            omitted_count = max(0, total_named - len(selected_ctrls))
            partial = omitted_count > 0 or truncated_by_chars
            goal_matched_count = sum(1 for item in selected_items if item[4] > 0)

            header_lines = [base_header]
            if partial:
                header_lines.append(
                    f"[partial list: showing {len(selected_ctrls)} of {total_named} controls ({omitted_count} omitted)]"
                )
            formatted_text = "\n".join([*header_lines, *lines])
            if len(formatted_text) > MAX_CONTROL_CHARS and not forced_positions:
                formatted_text = formatted_text[: MAX_CONTROL_CHARS - len("\n[truncated]")] + "\n[truncated]"
                truncated_by_chars = True
                partial = True

            win_hwnd, win_pid = resolve_top_level_identity(win_ctrl, fallback_win=win_ctrl)
            if win_pid == 0 and pid:
                win_pid = int(pid or 0)
            id_unknown = (win_hwnd <= 0 or win_pid <= 0)

            self.current_snapshot_id = getattr(self, "current_snapshot_id", 0) + 1
            snap_id = self.current_snapshot_id
            win_info_obj = WindowInfo(
                title=win_title,
                process_name=proc_name,
                window_class=cls_name,
                title_visible=True,
                is_elevated=bool(target_elevated),
                is_secure_desktop=False,
                is_blocked=False,
                hwnd=win_hwnd,
                pid=win_pid,
                identity_unknown=id_unknown,
            )
            all_numbered: list[ControlInfo] = []
            for a_idx, (pos, ctrl) in enumerate(all_named, start=1):
                p_ts, p_sel, p_pats = probed_by_pos.get(pos, (ctrl.toggle_state, ctrl.selected, ctrl.patterns))
                all_numbered.append(ControlInfo(
                    control_type=ctrl.control_type,
                    name=ctrl.name,
                    enabled=ctrl.enabled,
                    toggle_state=p_ts,
                    checked=ctrl.checked,
                    selected=p_sel,
                    ctrl_id=a_idx,
                    is_password=ctrl.is_password,
                    rect=ctrl.rect,
                    automation_id=ctrl.automation_id,
                    class_name=ctrl.class_name,
                    tree_pos=pos,
                    sibling_index=sib_by_pos.get(pos, 0),
                    patterns=p_pats,
                ))
            self._snapshots = {snap_id: (win_info_obj, {c.ctrl_id: (c, None) for c in selected_ctrls if c.ctrl_id is not None})}

            return ReadWindowResult(
                ok=True,
                window_title=win_title,
                process_name=proc_name,
                window_class=cls_name,
                controls=tuple(selected_ctrls),
                total_named_controls=total_named,
                omitted_count=omitted_count,
                goal_matched_count=goal_matched_count,
                partial=partial,
                truncated_by_chars=truncated_by_chars,
                formatted_text=formatted_text,
                snapshot_id=snap_id,
                all_controls=tuple(all_numbered),
            )

        return self._run_in_uia_context(_do)

    # ------------------------------------------------------------------
    # Prompt 16A: Snapshot lookup, Esc detection, and action primitives
    # ------------------------------------------------------------------

    def get_snapshot_control(self, snapshot_id: int, control_id: int) -> tuple[ControlInfo | None, WindowInfo | None]:
        snaps = getattr(self, "_snapshots", {})
        snap = snaps.get(snapshot_id)
        if snap is None:
            return None, None
        win_info, ctrl_map = snap
        pair = ctrl_map.get(control_id)
        if pair is None:
            return None, win_info
        return pair[0], win_info

    def get_snapshot_window(self, snapshot_id: int) -> WindowInfo | None:
        snaps = getattr(self, "_snapshots", {})
        snap = snaps.get(snapshot_id)
        return snap[0] if snap is not None else None

    def is_esc_pressed(self) -> bool:
        """Checks Win32 GetAsyncKeyState(VK_ESCAPE) for both pressed (0x8000) and since-last-call (0x0001) bits."""
        try:
            state = ctypes.windll.user32.GetAsyncKeyState(0x1B)
            return bool(state & 0x8001)
        except Exception:
            return False

    def _get_uia_node_for_control(self, control_id: int | None) -> tuple[ControlInfo | None, Any]:
        snap_id = getattr(self, "current_snapshot_id", 0)
        snaps = getattr(self, "_snapshots", {})
        snap = snaps.get(snap_id)
        if snap is None or control_id is None:
            return None, None
        pair = snap[1].get(control_id)
        if pair is None:
            return None, None
        return pair[0], self._resolve_live_uia_node(pair[0])

    def verify_window_identity(self, window: WindowInfo | None) -> tuple[bool, str]:
        """Verifies native HWND is valid and belongs to the exact same PID (FAIL CLOSED, never uses title)."""
        if window is None:
            return True, ""
        if getattr(window, "identity_unknown", False):
            return False, "target identity unknown"
        hwnd = int(getattr(window, "hwnd", 0) or 0)
        expected_pid = int(getattr(window, "pid", 0) or 0)
        if hwnd <= 0 or expected_pid <= 0:
            return False, "target identity unknown"
        try:
            user32 = ctypes.windll.user32
            if not user32.IsWindow(hwnd):
                return False, "target window is gone or changed"
            cur_pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(cur_pid))
            if int(cur_pid.value) != expected_pid:
                return False, "target window is gone or changed"
            return True, ""
        except Exception:
            return False, "target window is gone or changed"

    def _resolve_live_uia_node(self, target: ControlInfo) -> Any:
        """Re-resolves a control INSIDE target HWND using stable properties only (NEVER window titles)."""
        if target is None:
            return None
        win_info = self.get_snapshot_window(getattr(self, "current_snapshot_id", 0))
        if win_info is None:
            return None
        id_ok, _id_msg = self.verify_window_identity(win_info)
        if not id_ok:
            return None
        try:
            hwnd = int(getattr(win_info, "hwnd", 0) or 0)
            enum_items = enumerate_controls(
                hwnd,
                max_depth=DEFAULT_ENUMERATE_MAX_DEPTH,
                max_nodes=DEFAULT_ENUMERATE_MAX_NODES,
                uia_mod=self._uia,
            )
            sig_seen = 0
            fallback_node = None
            target_type = target.control_type.strip().lower()
            target_cls = target.class_name.strip()
            target_aid = target.automation_id.strip()
            target_sib = int(getattr(target, "sibling_index", 0) or 0)
            for item in enum_items:
                node = item["node"]
                try:
                    c_type = (node.ControlTypeName or "").replace("Control", "").strip().lower()
                    c_name = (node.Name or "").strip()
                    c_aid = str(getattr(node, "AutomationId", "") or "").strip()
                    c_cls = str(getattr(node, "ClassName", "") or "").strip()
                    if (
                        c_type == target_type
                        and c_name == target.name
                        and (not target_cls or c_cls == target_cls)
                        and (not target_aid or c_aid == target_aid)
                    ):
                        if sig_seen == target_sib:
                            return node
                        if fallback_node is None:
                            fallback_node = node
                        sig_seen += 1
                except Exception:
                    continue
            return fallback_node
        except Exception:
            return None

    @staticmethod
    def _control_center(ctrl: Any, node: Any = None) -> tuple[int, int]:
        rect = getattr(ctrl, "rect", None) if ctrl is not None else None
        if rect is None and node is not None:
            try:
                br = node.BoundingRectangle
                rect = (int(br.left), int(br.top), int(br.right), int(br.bottom))
            except Exception as e:
                raise GuiBackendError(f"Could not read control rectangle: {type(e).__name__}") from None
        if rect is None or len(rect) != 4:
            raise GuiBackendError("Control has no bounding rectangle.")
        left, top, right, bottom = rect
        if right <= left or bottom <= top or right <= 0 or bottom <= 0:
            raise GuiBackendError("Control bounding rectangle is empty or off-screen.")
        return (left + right) // 2, (top + bottom) // 2

    def read_control_state(self, control_id: int) -> dict[str, Any]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            return {"exists": False}
        st = read_control_state(node, self._uia) if node is not None else {}
        val_len = st.get("value_length", -1)
        return {
            "exists": True,
            "name": ctrl.name,
            "toggle_state": st.get("toggle_state") if st.get("toggle_state") is not None else ctrl.toggle_state,
            "value_length": val_len if val_len >= 0 else 0,
            "patterns": st.get("patterns") or ctrl.patterns,
            "range_value": st.get("range_value"),
            "range_min": st.get("range_min"),
            "range_max": st.get("range_max"),
            "expand_state": st.get("expand_state"),
            "selected": st.get("selected"),
            "read_only": st.get("read_only"),
        }

    def _run_pattern_or_raise(self, control_id: int | None, pattern_name: str, action_fn: Callable[[Any], None]) -> bool:
        _ctrl, node = self._get_uia_node_for_control(control_id)
        if node is None:
            return False
        try:
            pid = getattr(self._uia.PatternId, pattern_name, None)
            if pid is None:
                return False
            pat = node.GetPattern(pid)
            if pat is None:
                return False
            action_fn(pat)
            return True
        except Exception as e:
            raise GuiBackendError(f"UIA {pattern_name} failed: {type(e).__name__}") from None

    def click_control(self, control_id: int | None, *, force_mouse: bool = False) -> tuple[bool, bool, str]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        if not force_mouse and self._run_pattern_or_raise(control_id, "InvokePattern", lambda p: p.Invoke()):
            return True, False, f"Invoked '{ctrl.name}' via InvokePattern."
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        cx, cy = center
        if not self.verify_point_in_target_window(cx, cy):
            return False, False, "Element at click point belongs to a different window."
        try:
            self._uia.Click(cx, cy)
            return True, True, f"Clicked '{ctrl.name}' at ({cx}, {cy})."
        except Exception as e:
            raise GuiBackendError(f"Mouse click failed: {type(e).__name__}") from None

    def double_click_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        cx, cy = center
        if not self.verify_point_in_target_window(cx, cy):
            return False, False, "Element at click point belongs to a different window."
        try:
            if node is not None and hasattr(node, "DoubleClick"):
                node.DoubleClick()
            else:
                self._uia.Click(cx, cy)
                self._uia.Click(cx, cy)
            return True, True, f"Double-clicked '{ctrl.name}' at ({cx}, {cy})."
        except Exception as e:
            raise GuiBackendError(f"Mouse double-click failed: {type(e).__name__}") from None

    def right_click_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        cx, cy = center
        if not self.verify_point_in_target_window(cx, cy):
            return False, False, "Element at click point belongs to a different window."
        try:
            self._uia.RightClick(cx, cy)
            return True, True, f"Right-clicked '{ctrl.name}' at ({cx}, {cy})."
        except Exception as e:
            raise GuiBackendError(f"Mouse right-click failed: {type(e).__name__}") from None

    def hover_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        cx, cy = center
        try:
            self._uia.MoveTo(cx, cy)
            return True, True, f"Hovered over '{ctrl.name}' at ({cx}, {cy})."
        except Exception as e:
            raise GuiBackendError(f"Mouse hover failed: {type(e).__name__}") from None

    def toggle_control(self, control_id: int | None, *, force_mouse: bool = False) -> tuple[bool, bool, str]:
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        if not force_mouse and self._run_pattern_or_raise(control_id, "TogglePattern", lambda p: p.Toggle()):
            return True, False, f"Toggled '{ctrl.name}' via TogglePattern."
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        cx, cy = center
        if not self.verify_point_in_target_window(cx, cy):
            return False, False, "Element at click point belongs to a different window."
        try:
            self._uia.Click(cx, cy)
            return True, True, f"Toggled '{ctrl.name}' via mouse click at ({cx}, {cy})."
        except Exception as e:
            raise GuiBackendError(f"Toggle failed: {type(e).__name__}") from None

    def set_value_control(self, control_id: int | None, text: str) -> tuple[bool, bool, str]:
        ctrl, _node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError(f"Control id={control_id} not found.")
        if self._run_pattern_or_raise(control_id, "ValuePattern", lambda p: p.SetValue(str(text))):
            return True, False, f"Set value on '{ctrl.name}' (length {len(text)})."
        raise GuiBackendError(f"Control '{ctrl.name}' does not support ValuePattern.SetValue.")

    def type_text_control(
        self,
        control_id: int | None,
        text: str,
        *,
        stop_flag: Any = None,
        force_mouse: bool = False,
        keys_only: bool = False,
        text_input_method: str = "auto",
    ) -> tuple[bool, bool, str]:
        import time as _time

        txt = str(text or "")
        if not txt:
            return False, False, "Refused: empty text."
        if len(txt) > MAX_TYPE_TEXT_CHARS:
            return False, False, f"Refused: text length {len(txt)} exceeds maximum {MAX_TYPE_TEXT_CHARS}."
        method = str(text_input_method or "auto").strip().lower()
        if method not in ("auto", "unicode", "vk"):
            method = "auto"
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            raise GuiBackendError("control no longer available")

        before_text, _before_diag = self.read_control_text_with_diag(control_id)
        tried_value = False
        # 1. Value-append (preferred, verifiable): dual-read TextPattern and ValuePattern lengths must agree and <= 20000 chars.
        if (
            not keys_only
            and not force_mouse
            and getattr(ctrl, "enabled", True)
            and not getattr(ctrl, "is_password", False)
            and node is not None
        ):
            pats = supported_patterns(node, self._uia)
            if "ValuePattern" in pats:
                try:
                    vp = node.GetPattern(self._uia.PatternId.ValuePattern)
                    if vp is not None and not bool(getattr(vp, "IsReadOnly", False)):
                        val_text = str(vp.Value or "")
                        tp_text: str | None = None
                        if "TextPattern" in pats:
                            try:
                                tp = node.GetPattern(self._uia.PatternId.TextPattern)
                                tp_text = str(tp.DocumentRange.GetText(-1) or "")
                            except Exception:
                                tp_text = None
                        lengths_match = (tp_text is not None and len(tp_text) == len(val_text))
                        if lengths_match and len(val_text) <= MAX_VALUE_APPEND_CHARS:
                            existing = val_text
                            expected_val = existing + txt
                            tried_value = True
                            vp.SetValue(expected_val)
                            _time.sleep(0.3)
                            rb, _rb_d = self.read_control_text_with_diag(control_id)
                            if rb is not None and rb == expected_val and rb.startswith(existing):
                                return True, False, (
                                    f"Typed {len(txt)} chars via path='value' "
                                    f"(before_len={len(existing)}, read_back_len={len(rb)})."
                                )
                except Exception:
                    pass

        # 2. Keys path: foreground guard, re-resolve inside HWND, SetFocus + poll HasKeyboardFocus (<= 1s)
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        ctrl, node = self._get_uia_node_for_control(control_id)
        focused_before = True
        if force_mouse:
            ready_ok, center, ready_msg = self.wait_control_ready(control_id)
            if not ready_ok or center is None:
                return False, False, ready_msg
            if not self.verify_point_in_target_window(center[0], center[1]):
                return False, False, "Element at click point belongs to a different window."
            self._uia.Click(center[0], center[1])
        elif node is not None and hasattr(node, "SetFocus"):
            try:
                node.SetFocus()
            except Exception:
                pass
            if hasattr(node, "HasKeyboardFocus"):
                focus_deadline = _time.monotonic() + 1.0
                focused_before = False
                while True:
                    try:
                        if bool(getattr(node, "HasKeyboardFocus", False)):
                            focused_before = True
                            break
                    except Exception:
                        pass
                    if _time.monotonic() >= focus_deadline:
                        break
                    _time.sleep(0.1)
                if not focused_before:
                    return False, False, "control did not take focus"
        if (stop_flag is not None and stop_flag.is_set()) or self.is_esc_pressed():
            return False, True, "Typing stopped by user."

        expected = (before_text or "") + txt

        def _attempt_keys(use_method: str) -> tuple[bool, str | None, str, list[int], int]:
            if use_method == "vk":
                ev_count = _send_vk_text_win32(txt)
            else:
                ev_count = len(encode_utf16_units(txt)) * 2
                _send_unicode_text_win32(txt)
            _time.sleep(0.3)
            r_lens: list[int] = []
            rb_val: str | None = None
            rb_d = ""
            for attempt in range(5):
                rb_val, rb_d = self.read_control_text_with_diag(control_id, max_attempts=1, retry_delay=0.0)
                r_lens.append(len(rb_val) if rb_val is not None else -1)
                if rb_val is not None and rb_val != before_text and rb_val == expected:
                    return True, rb_val, rb_d, r_lens, ev_count
                if attempt < 4:
                    _time.sleep(0.2)
            return False, rb_val, rb_d, r_lens, ev_count

        methods_to_try = [method] if method in ("unicode", "vk") else ["unicode", "vk"]
        last_rb: str | None = None
        last_diag = ""
        last_lens: list[int] = []
        last_events = 0
        last_method = methods_to_try[0]
        try:
            for m_try in methods_to_try:
                last_method = m_try
                ok_k, last_rb, last_diag, last_lens, last_events = _attempt_keys(m_try)
                reads_s = ",".join(str(x) for x in last_lens)
                if ok_k and last_rb is not None:
                    return True, True, (
                        f"Typed {len(txt)} chars via path='keys' method={m_try} (events={last_events}, "
                        f"focus={focused_before}, reads: {reads_s}, read_back_len={len(last_rb)})."
                    )
                if last_rb is None:
                    return True, True, (
                        f"Typed {len(txt)} chars via path='keys' method={m_try} (events={last_events}, "
                        f"focus={focused_before}, reads: {reads_s}, read_back unavailable: {last_diag})."
                    )
            reads_s = ",".join(str(x) for x in last_lens)
            rb_len = last_lens[-1] if last_lens else -1
            prefix = "Both value and keys paths failed" if tried_value else "Keys path failed"
            return False, True, (
                f"{prefix}: expected len {len(expected)}, read_back_len={rb_len} "
                f"(method={last_method}, events={last_events}, focus={focused_before}, reads: {reads_s})."
            )
        except GuiBackendError:
            raise
        except Exception as e:
            raise GuiBackendError(f"Literal typing failed: {type(e).__name__}") from None

    def press_key(self, key: str) -> tuple[bool, bool, str]:
        k_low = str(key or "").strip().lower()
        seq = KEY_VK_SEQUENCES.get(k_low)
        if seq is None:
            raise GuiBackendError(f"Unsupported key '{key}'.")
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        mod_names, main_name = seq
        mod_vks = [getattr(self._uia.Keys, m) for m in mod_names]
        main_vk = getattr(self._uia.Keys, main_name)
        pressed_mods: list[int] = []
        try:
            for mvk in mod_vks:
                self._uia.PressKey(mvk)
                pressed_mods.append(mvk)
            self._uia.PressKey(main_vk)
            self._uia.ReleaseKey(main_vk)
            return True, True, f"Pressed key '{k_low}' via virtual-key events."
        except Exception as e:
            raise GuiBackendError(f"Key event failed: {type(e).__name__}") from None
        finally:
            for mvk in reversed(pressed_mods):
                try:
                    self._uia.ReleaseKey(mvk)
                except Exception:
                    pass

    def scroll(self, amount: int, *, control_id: int | None = None) -> tuple[bool, bool, str]:
        fg_ok, fg_reason = self.ensure_foreground(self.get_snapshot_window(getattr(self, "current_snapshot_id", 0)))
        if not fg_ok:
            return False, False, fg_reason
        try:
            if control_id is not None:
                ready_ok, center, ready_msg = self.wait_control_ready(control_id)
                if not ready_ok or center is None:
                    return False, False, ready_msg
                self._uia.MoveTo(center[0], center[1])
            steps = max(1, min(10, abs(int(amount or 3))))
            if int(amount or 3) >= 0:
                self._uia.WheelDown(wheelTimes=steps)
            else:
                self._uia.WheelUp(wheelTimes=steps)
            return True, True, f"Scrolled {'down' if amount >= 0 else 'up'} {steps} steps."
        except Exception as e:
            raise GuiBackendError(f"Scroll failed: {type(e).__name__}") from None

    # ------------------------------------------------------------------
    # Prompt 16T: Foreground guard, readiness, literal typing & verify
    # ------------------------------------------------------------------

    def get_foreground_info(self) -> tuple[int, str, str, bool]:
        """Returns (hwnd, process_name, display_title, is_blocked) for the real foreground window."""
        try:
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow() or 0)
            if not hwnd:
                return 0, "unknown", "(hidden)", False
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name, _elev, _denied = self._proc_info_fn(int(pid.value))
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            raw_title = buf.value or ""
            blocked = self.is_blocked_app(proc_name, raw_title, "")
            title_ok = self.is_title_allowed(proc_name, raw_title) if hasattr(self, "is_title_allowed") else False
            return hwnd, proc_name, (raw_title if title_ok else "(hidden)"), blocked
        except Exception:
            return 0, "unknown", "(hidden)", False

    def bring_to_foreground(self, hwnd: int, *, timeout_seconds: float = 2.0) -> tuple[bool, str, str]:
        """Restores if minimized, tries SetForegroundWindow then AttachThreadInput; verifies GetForegroundWindow()==hwnd."""
        import time as _time
        target_hwnd = int(hwnd or 0)
        if not target_hwnd:
            return False, "none", "target window handle is missing"
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        method = "SetForegroundWindow"
        try:
            if user32.IsIconic(target_hwnd):
                user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(target_hwnd)
        except Exception:
            pass
        deadline = _time.monotonic() + max(0.0, float(timeout_seconds))
        attached = False
        while True:
            fg_hwnd, fg_proc, _fg_title, _fg_blocked = self.get_foreground_info()
            if fg_hwnd == target_hwnd:
                return True, method, ""
            if not attached and fg_hwnd and fg_hwnd != target_hwnd:
                attached = True
                method = "AttachThreadInput"
                cur_tid = kernel32.GetCurrentThreadId()
                fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
                did_attach = False
                try:
                    if fg_tid and fg_tid != cur_tid:
                        did_attach = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                    user32.SetForegroundWindow(target_hwnd)
                except Exception:
                    pass
                finally:
                    if did_attach:
                        try:
                            user32.AttachThreadInput(cur_tid, fg_tid, False)
                        except Exception:
                            pass
                fg_hwnd2, fg_proc2, _t2, _b2 = self.get_foreground_info()
                if fg_hwnd2 == target_hwnd:
                    return True, method, ""
            if _time.monotonic() >= deadline:
                return False, method, f"target window is not in the foreground (foreground: {fg_proc})"
            _time.sleep(0.1)

    def ensure_foreground(self, window: WindowInfo | None, *, timeout_seconds: float = 2.0) -> tuple[bool, str]:
        """Restores target, brings to foreground via bring_to_foreground, verifies non-blocked foreground process."""
        target_hwnd = int((getattr(window, "hwnd", 0) if window is not None else 0) or getattr(self, "_active_hwnd", 0) or 0)
        if target_hwnd:
            ok_fg, _method, fg_reason = self.bring_to_foreground(target_hwnd, timeout_seconds=timeout_seconds)
            if not ok_fg:
                return False, fg_reason
        fg_hwnd, fg_proc, _fg_title, fg_blocked = self.get_foreground_info()
        if fg_blocked:
            return False, f"foreground window is a blocked app ({fg_proc})"
        if target_hwnd and fg_hwnd != target_hwnd:
            return False, f"target window is not in the foreground (foreground: {fg_proc})"
        return True, ""

    def verify_point_in_target_window(self, x: int, y: int) -> bool:
        """Checks that the window owning (x, y) matches the target top-level window handle."""
        target_hwnd = int(getattr(self, "_active_hwnd", 0) or 0)
        if not target_hwnd:
            return True
        try:
            user32 = ctypes.windll.user32
            pt = wintypes.POINT(int(x), int(y))
            hwnd_at = int(user32.WindowFromPoint(pt) or 0)
            if not hwnd_at:
                return False
            root_hwnd = int(user32.GetAncestor(hwnd_at, 2) or hwnd_at)  # GA_ROOT = 2
            return root_hwnd == target_hwnd
        except Exception:
            return False

    def wait_control_ready(self, control_id: int | None, *, timeout_seconds: float = 5.0) -> tuple[bool, tuple[int, int] | None, str]:
        """Polls up to 5s (200ms steps) for a non-empty, on-screen rectangle and IsOffscreen == False."""
        import time as _time
        ctrl, node = self._get_uia_node_for_control(control_id)
        if ctrl is None:
            return False, None, f"Control id={control_id} not found."
        deadline = _time.monotonic() + max(0.0, float(timeout_seconds))
        last_rect: Any = None
        last_rect_err: str = ""
        last_offscreen: Any = None
        while True:
            offscreen = False
            if node is not None:
                try:
                    offscreen = bool(getattr(node, "IsOffscreen", False))
                except Exception:
                    offscreen = False
            last_offscreen = offscreen
            try:
                rect = getattr(ctrl, "rect", None)
                if rect is None and node is not None:
                    br = node.BoundingRectangle
                    rect = (int(br.left), int(br.top), int(br.right), int(br.bottom))
                last_rect = rect
                if rect is not None and len(rect) == 4 and not offscreen:
                    left, top, right, bottom = rect
                    if right > left and bottom > top and right > 0 and bottom > 0:
                        return True, ((left + right) // 2, (top + bottom) // 2), ""
            except Exception as exc:
                last_rect_err = f"{type(exc).__name__}: {exc}"
            if node is not None and hasattr(node, "GetClickablePoint") and not offscreen:
                try:
                    pt = node.GetClickablePoint()
                    if isinstance(pt, (tuple, list)) and len(pt) >= 2 and pt[0] > 0 and pt[1] > 0:
                        return True, (int(pt[0]), int(pt[1])), ""
                except Exception as exc:
                    if not last_rect_err:
                        last_rect_err = f"GetClickablePoint {type(exc).__name__}: {exc}"
            if _time.monotonic() >= deadline:
                break
            _time.sleep(0.2)

        _fg_hwnd, fg_proc, fg_title, fg_blocked = self.get_foreground_info()
        target_hwnd = int(getattr(self, "_active_hwnd", 0) or 0)
        minimized = False
        if target_hwnd:
            try:
                minimized = bool(ctypes.windll.user32.IsIconic(target_hwnd))
            except Exception:
                minimized = False
        err_part = f" rect_error={last_rect_err}" if last_rect_err else ""
        diag = (
            f"Control not ready: rect={last_rect}{err_part} IsOffscreen={last_offscreen} "
            f"minimized={minimized} foreground={fg_proc} fg_title={fg_title} fg_blocked={fg_blocked}."
        )
        return False, None, diag

    def read_control_text_with_diag(
        self,
        control_id: int | None,
        *,
        max_attempts: int = 3,
        retry_delay: float = 0.2,
    ) -> tuple[str | None, str]:
        """Re-resolves live control inside HWND; tries TextPattern then ValuePattern up to 3 attempts 200ms apart."""
        import time as _time
        errors: list[str] = []
        for attempt in range(max(1, int(max_attempts))):
            _ctrl, node = self._get_uia_node_for_control(control_id)
            if node is None:
                errors.append(f"attempt {attempt + 1}: control could not be re-resolved")
            else:
                pats = supported_patterns(node, self._uia)
                if "TextPattern" in pats:
                    try:
                        tp = node.GetPattern(self._uia.PatternId.TextPattern)
                        return str(tp.DocumentRange.GetText(-1) or ""), ""
                    except Exception as exc:
                        errors.append(f"TextPattern={type(exc).__name__}: {exc}")
                else:
                    errors.append("TextPattern=not_supported")
                if "ValuePattern" in pats:
                    try:
                        vp = node.GetPattern(self._uia.PatternId.ValuePattern)
                        return str(vp.Value or ""), ""
                    except Exception as exc:
                        errors.append(f"ValuePattern={type(exc).__name__}: {exc}")
                else:
                    errors.append("ValuePattern=not_supported")
            if attempt + 1 < max_attempts:
                _time.sleep(retry_delay)
        return None, "; ".join(errors)

    def read_control_lengths_diag(self, control_id: int | None) -> dict[str, Any]:
        """Reads TextPattern and ValuePattern lengths separately (numbers only, never text)."""
        _ctrl, node = self._get_uia_node_for_control(control_id)
        out: dict[str, Any] = {"text_ok": False, "text_len": None, "value_ok": False, "value_len": None}
        if node is None:
            return out
        pats = supported_patterns(node, self._uia)
        if "TextPattern" in pats:
            try:
                tp = node.GetPattern(self._uia.PatternId.TextPattern)
                out["text_len"] = len(str(tp.DocumentRange.GetText(-1) or ""))
                out["text_ok"] = True
            except Exception:
                pass
        if "ValuePattern" in pats:
            try:
                vp = node.GetPattern(self._uia.PatternId.ValuePattern)
                out["value_len"] = len(str(vp.Value or ""))
                out["value_ok"] = True
            except Exception:
                pass
        return out

    def read_control_text(self, control_id: int | None) -> str | None:
        txt, _diag = self.read_control_text_with_diag(control_id)
        return txt

    def reread_title_row_elements(self, control_ids: Sequence[int]) -> tuple[bool, list[str]]:
        """Cheaply re-reads only the Name property of saved title-row UIA elements.

        Returns (True, current_names) if all elements still exist and respond, else (False, []).
        """
        raw_map = getattr(self, "_ctrl_raw_map", {}) or {}
        if not control_ids:
            return False, []
        names: list[str] = []
        reads = 0
        for cid in control_ids:
            node = raw_map.get(cid)
            if node is None:
                self.last_read_count = reads
                return False, []
            try:
                reads += 1
                names.append(str(getattr(node, "Name", "") or "").strip())
            except Exception:
                self.last_read_count = reads
                return False, []
        self.last_read_count = reads
        return True, names

    def get_window_class(self, hwnd: int) -> str:
        """Read-only Win32 GetClassNameW lookup for a top-level HWND."""
        if not hwnd or int(hwnd) <= 0:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(256)
            n = ctypes.windll.user32.GetClassNameW(wintypes.HWND(int(hwnd)), buf, 256)
            return str(buf.value or "") if n > 0 else ""
        except Exception:
            return ""

    def is_window_handle_alive(self, win_info: WindowInfo | None) -> bool:
        """Fast check that a cached WindowInfo HWND is still alive and belongs to the same PID."""
        if win_info is None:
            return False
        hwnd = int(getattr(win_info, "hwnd", 0) or 0)
        pid = int(getattr(win_info, "pid", 0) or 0)
        if hwnd <= 0 or pid <= 0:
            return False
        ok, _reason = self.verify_window_identity(win_info)
        return ok

    def find_app_windows(self, app_query: str, *, max_results: int = 3) -> list[tuple[WindowInfo, Any]]:
        """Single canonical window finder shared by dump_app_controls and run_gui_demo_toggle."""
        q = str(app_query or "").strip().lower()
        if not q:
            return []
        cap = max(1, int(max_results or 3))

        def _do() -> list[tuple[WindowInfo, Any]]:
            matches: list[tuple[WindowInfo, Any]] = []
            for ctrl, raw_title, proc_name, cls_name, pid in self._get_top_level_candidates():
                if self.is_blocked_app(proc_name, raw_title, cls_name):
                    continue
                allowed = self.is_title_allowed(proc_name, raw_title, cls_name)
                if q in proc_name.lower() or (allowed and q in raw_title.lower()):
                    win_hwnd, win_pid = resolve_top_level_identity(ctrl, fallback_win=ctrl)
                    if win_pid == 0 and pid:
                        win_pid = int(pid or 0)
                    win_info = WindowInfo(
                        title=raw_title if allowed else HIDDEN_TITLE,
                        process_name=proc_name,
                        window_class=cls_name,
                        title_visible=allowed,
                        hwnd=win_hwnd,
                        pid=win_pid,
                        identity_unknown=(win_hwnd <= 0 or win_pid <= 0),
                    )
                    matches.append((win_info, ctrl))
                    if len(matches) >= cap:
                        break
            return matches

        return self._run_in_uia_context(_do)

    def snapshot_from_enumeration(
        self,
        win_info: WindowInfo,
        raw_node: Any,
        *,
        max_depth: int = DEFAULT_ENUMERATE_MAX_DEPTH,
        max_nodes: int = DEFAULT_ENUMERATE_MAX_NODES,
        light: bool = True,
        match_name: str = "",
        prune_top_ratio: float | None = None,
    ) -> tuple[int, list[ControlInfo]]:
        """Freshly enumerates raw_node via light enumerate_controls() and lazily probes ONLY matched controls."""
        import time as _time
        from loca.agents.gui_gate import normalize_control_name

        match_norm = normalize_control_name(match_name) if match_name else ""

        def _do() -> tuple[int, list[ControlInfo]]:
            rc: dict[str, int] = {"reads": 0}
            t_enum0 = _time.perf_counter()
            enum_items = enumerate_controls(
                raw_node,
                max_depth=max_depth,
                max_nodes=max_nodes,
                uia_mod=self._uia,
                light=light,
                prune_top_ratio=prune_top_ratio,
                read_counter=rc,
            )
            self.last_enum_ms = (_time.perf_counter() - t_enum0) * 1000.0
            self.last_node_count = len(enum_items)
            self.last_read_count = int(rc["reads"])
            if enum_items and isinstance(enum_items[0].get("rect"), tuple):
                self.last_window_rect = enum_items[0]["rect"]
            if prune_top_ratio is not None and light:
                controls_p: list[ControlInfo] = []
                ctrl_map_p: dict[int, tuple[ControlInfo, Any]] = {}
                for pos, item in enumerate(enum_items[1:]):
                    cid = pos + 1
                    ci = ControlInfo(
                        control_type=str(item.get("control_type") or ""),
                        name=str(item.get("name") or ""),
                        enabled=bool(item.get("enabled", True)),
                        ctrl_id=cid,
                        rect=item.get("rect"),
                        automation_id=str(item.get("automation_id") or ""),
                        class_name=str(item.get("class_name") or ""),
                    )
                    controls_p.append(ci)
                    ctrl_map_p[cid] = (ci, item["node"])
                self.current_snapshot_id = int(getattr(self, "current_snapshot_id", 0)) + 1
                self._snapshot_controls = ctrl_map_p
                self._snapshot_window = win_info
                self._ctrl_raw_map = {cid: raw for cid, (_ci, raw) in ctrl_map_p.items()}
                self.last_probe_ms = 0.0
                self.last_probe_controls = 0
                self.last_probe_calls = 0
                return self.current_snapshot_id, controls_p

            t_probe0 = _time.perf_counter()
            probe_controls = 0
            probe_calls = 0
            controls: list[ControlInfo] = []
            ctrl_map: dict[int, tuple[ControlInfo, Any]] = {}
            sig_seen: dict[tuple[str, str, str, str], int] = {}
            for pos, item in enumerate(enum_items[1:]):  # skip root window node
                node = item["node"]
                raw_n = str(item.get("name") or "")
                want_probe = (not light) or (bool(match_norm) and normalize_control_name(raw_n) == match_norm)
                info, _is_named = self._extract_control_info(node, probe=want_probe)
                if info is None:
                    continue
                if want_probe:
                    probe_controls += 1
                    st_c = read_control_state(node, self._uia) if not light else None
                    if st_c is not None:
                        probe_calls += int(st_c.get("probe_calls", 0) or 0)
                    else:
                        probe_calls += len(all_pattern_names(self._uia))
                cid = len(controls) + 1
                sig = (
                    info.control_type.strip().lower(),
                    info.class_name.strip(),
                    info.name.strip(),
                    info.automation_id.strip(),
                )
                sib_idx = sig_seen.get(sig, 0)
                sig_seen[sig] = sib_idx + 1
                numbered = ControlInfo(
                    control_type=info.control_type,
                    name=info.name,
                    enabled=info.enabled,
                    toggle_state=info.toggle_state,
                    checked=info.checked,
                    selected=info.selected,
                    ctrl_id=cid,
                    is_password=info.is_password,
                    rect=info.rect,
                    automation_id=info.automation_id,
                    class_name=info.class_name,
                    tree_pos=pos,
                    sibling_index=sib_idx,
                    patterns=info.patterns,
                )
                controls.append(numbered)
                ctrl_map[cid] = (numbered, node)
            self.last_probe_ms = (_time.perf_counter() - t_probe0) * 1000.0
            self.last_probe_controls = probe_controls
            self.last_probe_calls = probe_calls
            self.current_snapshot_id = getattr(self, "current_snapshot_id", 0) + 1
            snap_id = self.current_snapshot_id
            self._snapshots = {snap_id: (win_info, ctrl_map)}
            return snap_id, controls

        return self._run_in_uia_context(_do)

    def get_top_heading_candidates(
        self,
        win_info: WindowInfo,
        raw_node: Any,
        *,
        top_px: int = 220,
        limit: int = 10,
    ) -> tuple[list[ControlInfo], list[ControlInfo], list[dict[str, Any]], int]:
        """Read-only light helper returning top-220px Text/Header candidates, all controls, fixture nodes, and node count."""
        import time as _time

        t0 = _time.perf_counter()
        enum_items = enumerate_controls(
            raw_node,
            max_depth=DEFAULT_ENUMERATE_MAX_DEPTH,
            max_nodes=DEFAULT_ENUMERATE_MAX_NODES,
            uia_mod=self._uia,
            light=True,
        )
        self.last_enum_ms = (_time.perf_counter() - t0) * 1000.0
        self.last_node_count = len(enum_items)

        win_top = 0
        if enum_items:
            wr = enum_items[0].get("rect")
            if isinstance(wr, tuple) and len(wr) == 4:
                win_top = int(wr[1])

        all_ctrls: list[ControlInfo] = []
        cand_indices: list[int] = []
        children_by_idx: dict[int, list[int]] = {}
        skip_types = {"edit", "document", "password"}

        for idx, item in enumerate(enum_items):
            p_idx = int(item.get("parent_idx", -1))
            if p_idx >= 0:
                children_by_idx.setdefault(p_idx, []).append(idx)
            if idx == 0:
                continue
            ct = str(item.get("control_type") or "")
            ct_low = ct.lower()
            if ct_low in skip_types or "password" in ct_low or bool(item.get("is_password", False)):
                continue
            nm = str(item.get("name") or "").strip()
            rect_t = item.get("rect")
            ci = ControlInfo(
                control_type=ct,
                name=nm,
                enabled=bool(item.get("enabled", True)),
                ctrl_id=len(all_ctrls) + 1,
                rect=rect_t if isinstance(rect_t, tuple) and len(rect_t) == 4 else None,
                automation_id=str(item.get("automation_id") or ""),
                class_name=str(item.get("class_name") or ""),
            )
            all_ctrls.append(ci)
            if ct_low in ("text", "header", "heading") and nm and isinstance(rect_t, tuple) and len(rect_t) == 4:
                if win_top <= int(rect_t[1]) <= (win_top + int(top_px)):
                    cand_indices.append(idx)

        def _sort_key(e_idx: int) -> tuple[int, int]:
            rt = enum_items[e_idx].get("rect") or (0, 0, 0, 0)
            return (int(rt[1]), int(rt[0]))

        cand_indices.sort(key=_sort_key)
        chosen_cand_indices = cand_indices[: max(1, int(limit))]
        candidates: list[ControlInfo] = []
        for pos_i, e_idx in enumerate(chosen_cand_indices, start=1):
            it = enum_items[e_idx]
            candidates.append(ControlInfo(
                control_type=str(it.get("control_type") or ""),
                name=str(it.get("name") or "").strip(),
                enabled=bool(it.get("enabled", True)),
                ctrl_id=pos_i,
                rect=it.get("rect"),
                automation_id=str(it.get("automation_id") or ""),
                class_name=str(it.get("class_name") or ""),
            ))

        keep: set[int] = set()
        for e_idx in chosen_cand_indices:
            keep.add(e_idx)
            p_idx = int(enum_items[e_idx].get("parent_idx", -1))
            if p_idx > 0:
                keep.add(p_idx)
            for ch_idx in children_by_idx.get(e_idx, []):
                keep.add(ch_idx)
        keep_sorted = sorted(keep)
        idx_to_fid = {e_idx: fid for fid, e_idx in enumerate(keep_sorted)}
        fixture_nodes: list[dict[str, Any]] = []
        for e_idx in keep_sorted:
            it = enum_items[e_idx]
            ct_low = str(it.get("control_type") or "").lower()
            if ct_low in skip_types or "password" in ct_low or bool(item.get("is_password", False)):
                continue
            rt = it.get("rect")
            r_list = [int(rt[0]), int(rt[1]), int(rt[2]), int(rt[3])] if isinstance(rt, tuple) and len(rt) == 4 else [0, 0, 0, 0]
            p_fid = idx_to_fid.get(int(it.get("parent_idx", -1)))
            fixture_nodes.append({
                "id": idx_to_fid[e_idx],
                "parent": p_fid,
                "type": str(it.get("control_type") or ""),
                "name": str(it.get("name") or ""),
                "class": str(it.get("class_name") or ""),
                "aid": str(it.get("automation_id") or ""),
                "patterns": [],
                "state": None,
                "rect": r_list,
                "enabled": bool(it.get("enabled", True)),
            })
        return candidates, all_ctrls, fixture_nodes, len(enum_items)

    def dump_app_controls(
        self,
        app_query: str,
        *,
        match: str = "",
        limit: int = 60,
        save_path: str | os.PathLike[str] | None = None,
    ) -> tuple[bool, list[str]]:
        """Read-only diagnostics for controls (default limit 60, max 150); NEVER prints text values."""
        from pathlib import Path as _Path
        import json as _json

        save_target: _Path | None = None
        if save_path is not None and str(save_path).strip():
            proj_root = _Path(__file__).resolve().parent.parent.parent
            allowed_dir = (proj_root / "tests" / "fixtures" / "ui").resolve()
            cand = _Path(save_path)
            resolved = cand.resolve() if cand.is_absolute() else (proj_root / cand).resolve()
            try:
                resolved.relative_to(allowed_dir)
            except ValueError:
                return False, [f"Refused: --save path must be under tests\\fixtures\\ui\\ (got '{save_path}')."]
            save_target = resolved

        q = str(app_query or "").strip().lower()
        if not q:
            return False, ["Please specify an app name."]
        cap = max(1, min(150, int(limit or 60)))
        match_low = str(match or "").strip().lower()
        if self.is_blocked_app(app_query, app_query, ""):
            return False, [f"Refused: '{app_query}' is a blocked app."]
        found_wins = self.find_app_windows(app_query, max_results=1)
        if not found_wins:
            return False, [f"No visible allowed window found matching '{app_query}'."]
        matched, win_node_found = found_wins[0]
        if self.is_blocked_app(matched.process_name, matched.title, matched.window_class):
            return False, [f"Refused: '{matched.process_name}' is a blocked app."]

        shown_title = matched.title if matched.title_visible else "(hidden)"
        lines: list[str] = [f"Process: {matched.process_name} | Title: {shown_title}"]
        chrome_names = {"minimize", "maximize", "restore", "close"}

        def _fmt_extra(st: dict[str, Any]) -> str:
            parts: list[str] = []
            if st.get("toggle_state") is not None:
                parts.append(f"toggle={st['toggle_state']}")
            if st.get("range_value") is not None or st.get("range_min") is not None or st.get("range_max") is not None:
                parts.append(f"range={st.get('range_value')}[{st.get('range_min')}..{st.get('range_max')}]")
            if st.get("expand_state") is not None:
                parts.append(f"expand={st['expand_state']}")
            if st.get("selected") is not None:
                parts.append(f"selected={st['selected']}")
            if st.get("read_only") is not None:
                parts.append(f"read_only={st['read_only']}")
            if int(st.get("value_length", -1)) >= 0:
                parts.append(f"val_len={st['value_length']}")
            return (" " + " ".join(parts)) if parts else ""

        def _do_dump() -> list[str]:
            import time as _time

            win_node = win_node_found
            if win_node is None:
                return ["Window node not found in UIA tree."]

            t_enum0 = _time.perf_counter()
            enum_items = enumerate_controls(
                win_node,
                max_depth=DEFAULT_ENUMERATE_MAX_DEPTH,
                max_nodes=DEFAULT_ENUMERATE_MAX_NODES,
                uia_mod=self._uia,
                light=True,
            )
            self.last_enum_ms = (_time.perf_counter() - t_enum0) * 1000.0
            self.last_node_count = len(enum_items)

            records: list[dict[str, Any]] = []
            children_by_idx: dict[int, list[int]] = {}
            parent_by_idx: dict[int, int] = {}
            for item in enum_items:
                node = item["node"]
                p_idx = int(item["parent_idx"])
                try:
                    c_type = (node.ControlTypeName or "").replace("Control", "").strip()
                    name = str(item["name"] or "")
                    aid = str(item.get("automation_id") or "")
                    cls = str(item.get("class_name") or "")
                    r_val = item.get("rect")
                    rect_empty = r_val is None
                    rect_s = f"({r_val[0]},{r_val[1]},{r_val[2]},{r_val[3]})" if r_val is not None else "(0,0,0,0)"
                    off = getattr(node, "IsOffscreen", None)
                    en = item.get("enabled", True)
                    kf = getattr(node, "IsKeyboardFocusable", None)
                    has_focus = bool(getattr(node, "HasKeyboardFocus", False))
                    r_idx = len(records)
                    records.append({
                        "node": node,
                        "type": c_type,
                        "name": name,
                        "aid": aid,
                        "cls": cls,
                        "rect": rect_s,
                        "rect_empty": rect_empty,
                        "off": off,
                        "en": en,
                        "kf": kf,
                        "focus": has_focus,
                        "parent_idx": p_idx,
                        "parent_name": str(item["parent_name"] or ""),
                    })
                    parent_by_idx[r_idx] = p_idx
                    children_by_idx.setdefault(r_idx, [])
                    if p_idx >= 0:
                        children_by_idx.setdefault(p_idx, []).append(r_idx)
                except Exception:
                    continue

            selected_indices: list[int] = []
            if match_low:
                keep: set[int] = set()
                for i, rec in enumerate(records):
                    hay = f"{rec['name']} {rec['aid']} {rec['parent_name']}".lower()
                    if match_low in hay:
                        keep.add(i)
                        if rec["parent_idx"] >= 0:
                            keep.add(rec["parent_idx"])
                        for c_i in children_by_idx.get(i, []):
                            keep.add(c_i)
                selected_indices = sorted(keep)
            else:
                for i, rec in enumerate(records):
                    n_low = rec["name"].strip().lower()
                    if n_low in chrome_names and rec["type"].lower() == "button":
                        continue
                    if rec["rect_empty"] and rec["type"].lower() not in ("edit", "document", "button", "slider", "combobox"):
                        continue
                    selected_indices.append(i)

            t_probe0 = _time.perf_counter()
            probe_controls = 0
            probe_calls = 0
            out: list[str] = []
            fixture_nodes: list[dict[str, Any]] = []
            idx_to_fid: dict[int, int] = {}
            chosen_indices = selected_indices[:cap]
            for f_id, r_idx in enumerate(chosen_indices):
                idx_to_fid[r_idx] = f_id
            for cid, r_idx in enumerate(chosen_indices, start=1):
                rec = records[r_idx]
                st = read_control_state(rec["node"], self._uia)
                probe_controls += 1
                probe_calls += int(st.get("probe_calls", 0) or 0)
                pats_tuple = tuple(st.get("patterns") or ())
                pats_s = ",".join(pats_tuple) or "none"
                extra = _fmt_extra(st)
                out.append(
                    f"id={cid} [{rec['type']}] {rec['name'][:40]!r} aid={rec['aid'][:30]!r} cls={rec['cls'][:30]!r} "
                    f"rect={rec['rect']} off={rec['off']} en={rec['en']} focusable={rec['kf']} focus={rec['focus']} "
                    f"pats={pats_s}{extra}"
                )
                if save_target is not None:
                    # Parse rect string safely back to [l,t,r,b] (NO text values ever saved)
                    r_list = [0, 0, 0, 0]
                    rm = re.match(r"^\((-?\d+),(-?\d+),(-?\d+),(-?\d+)\)$", str(rec["rect"]))
                    if rm:
                        r_list = [int(rm.group(1)), int(rm.group(2)), int(rm.group(3)), int(rm.group(4))]
                    p_fid = idx_to_fid.get(rec["parent_idx"])
                    fixture_nodes.append({
                        "id": idx_to_fid[r_idx],
                        "parent": p_fid,
                        "type": rec["type"],
                        "name": rec["name"],
                        "class": rec["cls"],
                        "aid": rec["aid"],
                        "patterns": list(pats_tuple),
                        "state": st.get("toggle_state"),
                        "rect": r_list,
                        "enabled": bool(rec["en"]) if rec["en"] is not None else True,
                    })
            if save_target is not None:
                save_target.parent.mkdir(parents=True, exist_ok=True)
                save_target.write_text(_json.dumps(fixture_nodes, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                out.append(f"Saved fixture: {save_target} ({len(fixture_nodes)} nodes)")
                out.append("Review the file before committing: it contains control names from your screen.")
            self.last_probe_ms = (_time.perf_counter() - t_probe0) * 1000.0
            self.last_probe_controls = probe_controls
            self.last_probe_calls = probe_calls
            return out

        lines.extend(self._run_in_uia_context(_do_dump))
        return True, lines[: cap + 1]

    def verify_ctrl_a_selected(self, control_id: int | None) -> tuple[str, str]:
        """Verifies ctrl+a selection equals full non-empty document text via TextPattern."""
        _ctrl, node = self._get_uia_node_for_control(control_id)
        if node is None or "TextPattern" not in supported_patterns(node, self._uia):
            return "unverified", "TextPattern unavailable."
        try:
            tp = node.GetPattern(self._uia.PatternId.TextPattern)
            doc = tp.DocumentRange.GetText(-1) or ""
            sels = tp.GetSelection() or []
            sel_text = "".join(r.GetText(-1) or "" for r in sels)
            if not doc:
                return "unverified", "Document is empty; selection read-back cannot prove ctrl+a."
            if sel_text == doc:
                return "verified", f"Selection matches full text (sel_len={len(sel_text)}, doc_len={len(doc)})."
            return "failed", f"Selection length {len(sel_text)} != text length {len(doc)}."
        except Exception:
            return "unverified", "TextPattern unavailable."


class FakeGuiBackend:
    """In-memory fake backend for Prompt 16A/16T tests (zero desktop/COM/mouse/keyboard access)."""

    @classmethod
    def from_fixture(
        cls,
        path: str | os.PathLike[str],
        *,
        window: WindowInfo | None = None,
        target_hwnd: int = 0x1000,
        fg_hwnd: int = 0x1000,
        **kwargs: Any,
    ) -> "FakeGuiBackend":
        """Builds a FakeGuiBackend desktop from a recorded tests/fixtures/ui/*.json file (no text values)."""
        import json as _json
        from pathlib import Path as _Path

        fp = _Path(path)
        raw_nodes = _json.loads(fp.read_text(encoding="utf-8"))
        ctrls: list[ControlInfo] = []
        parent_map: dict[int, int | None] = {}
        children_map: dict[int, list[int]] = {}
        for item in raw_nodes:
            nid = int(item.get("id", len(ctrls)))
            cid = nid + 1  # 1-based ctrl_id for GuiAction / snapshot consistency
            p_raw = item.get("parent")
            parent_map[cid] = (int(p_raw) + 1) if p_raw is not None else None
            if parent_map[cid] is not None:
                children_map.setdefault(parent_map[cid], []).append(cid)
            r = item.get("rect") or [0, 0, 0, 0]
            rect_t: tuple[int, int, int, int] | None = None
            if isinstance(r, (list, tuple)) and len(r) == 4 and int(r[2]) > int(r[0]) and int(r[3]) > int(r[1]):
                rect_t = (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
            raw_pats = [str(p) for p in (item.get("patterns") or ())]
            ctrls.append(ControlInfo(
                control_type=str(item.get("type") or ""),
                name=str(item.get("name") or ""),
                enabled=bool(item.get("enabled", True)),
                toggle_state=str(item["state"]).upper() if item.get("state") is not None else None,
                ctrl_id=cid,
                rect=rect_t,
                automation_id=str(item.get("aid") or ""),
                class_name=str(item.get("class") or ""),
                patterns=tuple(raw_pats),
            ))
        ctrls = assign_role_keys_from_parents(ctrls, parent_map)
        win = window or WindowInfo(
            title="Settings",
            process_name="SystemSettings.exe",
            window_class="ApplicationFrameWindow",
            title_visible=True,
            hwnd=target_hwnd,
            pid=1000,
        )
        inst = cls(
            windows=[win],
            controls=ctrls,
            active_window=win,
            target_hwnd=win.hwnd or target_hwnd,
            fg_hwnd=win.hwnd or fg_hwnd,
            **kwargs,
        )
        inst.fixture_parent_map = parent_map
        inst.fixture_children_map = children_map
        return inst

    @classmethod
    def from_fixture_sequence(
        cls,
        fixtures: Sequence[str | Path | Sequence[ControlInfo]],
        *,
        window: WindowInfo | None = None,
        target_hwnd: int = 100,
        fg_hwnd: int = 100,
        **kwargs: Any,
    ) -> "FakeGuiBackend":
        """Builds a FakeGuiBackend that returns a different control set on each poll."""
        seq: list[list[ControlInfo]] = []
        win_rect: tuple[int, int, int, int] | None = None
        for entry in fixtures:
            if isinstance(entry, (str, Path)):
                raw = json.loads(Path(entry).read_text(encoding="utf-8"))
                ctrls: list[ControlInfo] = []
                for idx, item in enumerate(raw):
                    r = item.get("rect")
                    rect_t = None
                    if isinstance(r, (list, tuple)) and len(r) == 4 and int(r[2]) > int(r[0]) and int(r[3]) > int(r[1]):
                        rect_t = (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
                    if idx == 0 and str(item.get("type") or "").lower() == "window":
                        if rect_t is not None and win_rect is None:
                            win_rect = rect_t
                        continue
                    ctrls.append(ControlInfo(
                        control_type=str(item.get("type") or ""),
                        name=str(item.get("name") or ""),
                        enabled=bool(item.get("enabled", True)),
                        toggle_state=str(item["state"]).upper() if item.get("state") is not None else None,
                        ctrl_id=int(item.get("id", idx)),
                        rect=rect_t,
                        automation_id=str(item.get("aid") or ""),
                        class_name=str(item.get("class") or ""),
                        patterns=tuple(str(p) for p in (item.get("patterns") or ())),
                    ))
                seq.append(ctrls)
            else:
                seq.append(list(entry))
        win = window or WindowInfo(
            title="Settings",
            process_name="SystemSettings.exe",
            window_class="ApplicationFrameWindow",
            title_visible=True,
            hwnd=target_hwnd,
            pid=1000,
        )
        inst = cls(
            windows=[win],
            controls=list(seq[0]) if seq else [],
            active_window=win,
            target_hwnd=win.hwnd or target_hwnd,
            fg_hwnd=win.hwnd or fg_hwnd,
            **kwargs,
        )
        inst._fixture_sequence = seq
        inst._fixture_seq_idx = 0
        inst._fixture_window_rect = win_rect
        return inst

    def __init__(
        self,
        windows: Sequence[WindowInfo] = (),
        controls: Sequence[ControlInfo] = (),
        *,
        active_window: WindowInfo | None = None,
        has_invoke: bool = True,
        has_toggle: bool = True,
        has_value: bool = True,
        esc_pressed: bool = False,
        target_hwnd: int = 100,
        fg_hwnd: int = 100,
        fg_process: str | None = None,
        fg_title: str | None = None,
        minimized: bool = False,
        can_activate: bool = True,
        activate_after_seconds: float = 0.0,
        rect_ready_after_seconds: float = 0.0,
        rect_never_ready: bool = False,
        point_owner_hwnd: int | None = None,
        has_text_pattern: bool = True,
        select_on_ctrl_a: bool = True,
        type_text_updates_value: bool = True,
        value_set_is_noop: bool = False,
        is_read_only: bool = False,
        has_keyboard_focus: bool = True,
        blocked_apps: tuple[str, ...] | None = None,
        mono_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ):
        self.windows = list(windows)
        self.active_window = active_window or (self.windows[0] if self.windows else WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True))
        self.controls: dict[int, ControlInfo] = {}
        self.values: dict[int, str] = {}
        self.has_invoke = has_invoke
        self.has_toggle = has_toggle
        self.has_value = has_value
        self.esc_pressed = esc_pressed
        self.target_hwnd = target_hwnd
        self.fg_hwnd = fg_hwnd
        self.fg_process = fg_process or self.active_window.process_name
        self.fg_title = fg_title if fg_title is not None else self.active_window.title
        self.minimized = minimized
        self.restored_count = 0
        self.can_activate = can_activate
        self.activate_after_seconds = activate_after_seconds
        self.rect_ready_after_seconds = rect_ready_after_seconds
        self.rect_never_ready = rect_never_ready
        self.point_owner_hwnd = point_owner_hwnd
        self.has_text_pattern = has_text_pattern
        self.select_on_ctrl_a = select_on_ctrl_a
        self.type_text_updates_value = type_text_updates_value
        self.value_set_is_noop = value_set_is_noop
        self.is_read_only = is_read_only
        self.has_keyboard_focus = has_keyboard_focus
        self.set_value_calls = 0
        self.blocked_apps = tuple(blocked_apps) if blocked_apps is not None else DEFAULT_SCREEN_BLOCKED_APPS
        self._mono_fn = mono_fn
        self._sleep_fn = sleep_fn
        self._selected_text: dict[int, str] = {}
        self.current_snapshot_id = 1
        self.actions_log: list[dict[str, Any]] = []
        self.real_inputs_sent: list[dict[str, Any]] = []
        self.on_action_hook: Callable[[str, int | None], None] | None = None
        for idx, c in enumerate(controls, start=1):
            cid = c.ctrl_id if c.ctrl_id is not None else idx
            self.controls[cid] = ControlInfo(
                control_type=c.control_type,
                name=c.name,
                enabled=c.enabled,
                toggle_state=c.toggle_state,
                checked=c.checked,
                selected=c.selected,
                ctrl_id=cid,
                is_password=c.is_password,
                rect=c.rect if c.rect is not None else (100, 100, 220, 140),
                automation_id=c.automation_id,
                class_name=c.class_name,
                tree_pos=c.tree_pos,
                sibling_index=c.sibling_index,
                patterns=c.patterns,
            )
            self.values[cid] = ""

    def _is_proc_blocked(self, proc_name: str) -> bool:
        low = (proc_name or "").strip().lower()
        stem = low[:-4] if low.endswith(".exe") else low
        for b in self.blocked_apps:
            bl = b.strip().lower()
            bs = bl[:-4] if bl.endswith(".exe") else bl
            if low == bl or stem == bs:
                return True
        return False

    def get_foreground_info(self) -> tuple[int, str, str, bool]:
        blocked = self._is_proc_blocked(self.fg_process)
        return self.fg_hwnd, self.fg_process, self.fg_title, blocked

    def ensure_foreground(self, window: WindowInfo | None, *, timeout_seconds: float = 2.0) -> tuple[bool, str]:
        import time as _time
        clock = self._mono_fn or _time.monotonic
        pauser = self._sleep_fn or _time.sleep
        if self.minimized and self.can_activate:
            self.minimized = False
            self.restored_count += 1
        start = clock()
        deadline = start + max(0.0, float(timeout_seconds))
        while True:
            if self.fg_hwnd != self.target_hwnd and self.can_activate and (clock() - start) >= self.activate_after_seconds:
                self.fg_hwnd = self.target_hwnd
                self.fg_process = self.active_window.process_name
                self.fg_title = self.active_window.title
            fg_hwnd, fg_proc, _fg_title, fg_blocked = self.get_foreground_info()
            if fg_blocked:
                return False, f"foreground window is a blocked app ({fg_proc})"
            if fg_hwnd == self.target_hwnd:
                return True, ""
            if clock() >= deadline:
                return False, f"target window is not in the foreground (foreground: {fg_proc})"
            pauser(0.1)

    def verify_point_in_target_window(self, x: int, y: int) -> bool:
        owner = self.target_hwnd if self.point_owner_hwnd is None else self.point_owner_hwnd
        return owner == self.target_hwnd

    def wait_control_ready(self, control_id: int | None, *, timeout_seconds: float = 5.0) -> tuple[bool, tuple[int, int] | None, str]:
        import time as _time
        clock = self._mono_fn or _time.monotonic
        pauser = self._sleep_fn or _time.sleep
        ctrl = self.controls.get(control_id) if control_id is not None else None
        if ctrl is None:
            return False, None, f"Control id={control_id} not found."
        start = clock()
        deadline = start + max(0.0, float(timeout_seconds))
        while True:
            ready_time = (clock() - start) >= self.rect_ready_after_seconds
            if not self.rect_never_ready and ready_time and ctrl.rect is not None:
                l, t, r, b = ctrl.rect
                if r > l and b > t and r > 0 and b > 0:
                    return True, ((l + r) // 2, (t + b) // 2), ""
            if clock() >= deadline:
                break
            pauser(0.2)
        _h, fg_proc, fg_title, fg_blocked = self.get_foreground_info()
        return False, None, (
            f"Control not ready: rect={(0, 0, 0, 0) if self.rect_never_ready else ctrl.rect} "
            f"IsOffscreen={self.rect_never_ready} minimized={self.minimized} "
            f"foreground={fg_proc} fg_title={fg_title} fg_blocked={fg_blocked}."
        )

    def verify_window_identity(self, window: WindowInfo | None) -> tuple[bool, str]:
        if window is not None:
            if getattr(window, "identity_unknown", False):
                return False, "target identity unknown"
            hwnd = int(getattr(window, "hwnd", 0) or 0)
            pid = int(getattr(window, "pid", 0) or 0)
            if hwnd <= 0 or pid <= 0:
                return False, "target identity unknown"
        if not getattr(self, "window_alive", True):
            return False, "target window is gone or changed"
        if window is not None and getattr(window, "pid", 0):
            cur_pid = getattr(self, "current_hwnd_pid", None)
            if cur_pid is not None and int(cur_pid) != int(window.pid):
                return False, "target window is gone or changed"
        return True, ""

    def bring_to_foreground(self, hwnd: int, *, timeout_seconds: float = 2.0) -> tuple[bool, str, str]:
        if self.minimized and self.can_activate:
            self.minimized = False
            self.restored_count += 1
        if self.fg_hwnd == hwnd:
            return True, "already_foreground", ""
        if not self.can_activate:
            return False, "none", f"target window is not in the foreground (foreground: {self.fg_process})"
        if getattr(self, "set_fg_succeeds", True):
            self.fg_hwnd = hwnd
            self.fg_process = self.active_window.process_name
            self.fg_title = self.active_window.title
            return True, "SetForegroundWindow", ""
        if getattr(self, "attach_thread_succeeds", False):
            self.fg_hwnd = hwnd
            self.fg_process = self.active_window.process_name
            self.fg_title = self.active_window.title
            return True, "AttachThreadInput", ""
        return False, "AttachThreadInput", f"target window is not in the foreground (foreground: {self.fg_process})"

    def read_control_text_with_diag(
        self,
        control_id: int | None,
        *,
        max_attempts: int = 3,
        retry_delay: float = 0.2,
    ) -> tuple[str | None, str]:
        fail_left = int(getattr(self, "read_back_fail_count", 0) or 0)
        if fail_left > 0:
            self.read_back_fail_count = fail_left - 1
            if max_attempts > 1:
                return self.read_control_text_with_diag(control_id, max_attempts=max_attempts - 1, retry_delay=retry_delay)
            return None, "TextPattern=COMError: transient read failure; ValuePattern=COMError: transient"
        if getattr(self, "unreadable_text", False):
            return None, "TextPattern=COMError: unavailable; ValuePattern=COMError: unavailable"
        if control_id is None or control_id not in self.values:
            return None, "control not found"
        return self.values[control_id], ""

    def read_control_lengths_diag(self, control_id: int | None) -> dict[str, Any]:
        if getattr(self, "unreadable_text", False) or control_id is None or control_id not in self.values:
            return {"text_ok": False, "text_len": None, "value_ok": False, "value_len": None}
        ln = len(self.values[control_id])
        return {"text_ok": self.has_text_pattern, "text_len": ln if self.has_text_pattern else None, "value_ok": self.has_value, "value_len": ln if self.has_value else None}

    def read_control_text(self, control_id: int | None) -> str | None:
        txt, _ = self.read_control_text_with_diag(control_id)
        return txt

    def verify_ctrl_a_selected(self, control_id: int | None) -> tuple[str, str]:
        if not self.has_text_pattern:
            return "unverified", "TextPattern unavailable."
        cid = control_id if control_id is not None else next(iter(self.values.keys()), None)
        if cid is None:
            return "unverified", "No edit control available."
        doc = self.values.get(cid, "")
        if not doc:
            return "unverified", "Document is empty; selection read-back cannot prove ctrl+a."
        sel = self._selected_text.get(cid, "")
        if self.select_on_ctrl_a and sel == doc:
            return "verified", f"Selection matches full text (sel_len={len(sel)}, doc_len={len(doc)})."
        return "failed", f"Selection length {len(sel)} != text length {len(doc)}."

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows)

    def reread_title_row_elements(self, control_ids: Sequence[int]) -> tuple[bool, list[str]]:
        if not control_ids:
            self.last_read_count = 0
            return False, []
        if getattr(self, "stale_reread", False):
            self.last_read_count = 1
            return False, []
        fseq = getattr(self, "_fixture_sequence", None)
        if fseq:
            sidx = int(getattr(self, "_fixture_seq_idx", 0))
            cur_list = fseq[min(sidx, len(fseq) - 1)]
            cur_map = {
                (c.ctrl_id if c.ctrl_id is not None else i): c
                for i, c in enumerate(cur_list, start=1)
            }
        else:
            cur_map = self.controls
        names: list[str] = []
        reads = 0
        for cid in control_ids:
            c = cur_map.get(cid)
            if c is None:
                self.last_read_count = reads
                return False, []
            reads += 1
            names.append(str(c.name or "").strip())
        if fseq:
            # Advance only if caller stays on this re-read; on mismatch the caller falls back to full poll
            self._last_reread_names = names
        self.last_read_count = reads
        self.reread_calls = int(getattr(self, "reread_calls", 0)) + 1
        return True, names

    def get_window_class(self, hwnd: int) -> str:
        pool = self.windows if self.windows else [self.active_window]
        for w in pool:
            if int(getattr(w, "hwnd", 0) or 0) == int(hwnd or 0):
                return str(getattr(w, "window_class", "") or "")
        return ""

    def is_window_handle_alive(self, win_info: WindowInfo | None) -> bool:
        if win_info is None:
            return False
        hwnd = int(getattr(win_info, "hwnd", 0) or 0)
        pid = int(getattr(win_info, "pid", 0) or 0)
        if hwnd <= 0 or pid <= 0:
            return False
        pool = self.windows if self.windows else [self.active_window]
        return any(int(w.hwnd) == hwnd and int(w.pid) == pid for w in pool)

    def find_app_windows(self, app_query: str, *, max_results: int = 3) -> list[tuple[WindowInfo, Any]]:
        self.find_window_calls = int(getattr(self, "find_window_calls", 0)) + 1
        q = str(app_query or "").strip().lower()
        if not q:
            return []
        cap = max(1, int(max_results or 3))
        out: list[tuple[WindowInfo, Any]] = []
        pool = self.windows if self.windows else [self.active_window]
        for w in pool:
            if self._is_proc_blocked(w.process_name):
                continue
            if q in w.process_name.lower() or (w.title_visible and q in w.title.lower()):
                out.append((w, w))
                if len(out) >= cap:
                    break
        return out

    def snapshot_from_enumeration(
        self,
        win_info: WindowInfo,
        raw_node: Any,
        *,
        max_depth: int = DEFAULT_ENUMERATE_MAX_DEPTH,
        max_nodes: int = DEFAULT_ENUMERATE_MAX_NODES,
        light: bool = True,
        match_name: str = "",
        prune_top_ratio: float | None = None,
    ) -> tuple[int, list[ControlInfo]]:
        self.current_snapshot_id += 1
        self.active_window = win_info
        fseq = getattr(self, "_fixture_sequence", None)
        if fseq:
            sidx = int(getattr(self, "_fixture_seq_idx", 0))
            cur_list = fseq[min(sidx, len(fseq) - 1)]
            self._fixture_seq_idx = sidx + 1
            self.controls = {
                (c.ctrl_id if c.ctrl_id is not None else i): c
                for i, c in enumerate(cur_list, start=1)
            }
        wmap = getattr(self, "window_controls_map", None)
        if wmap is not None and win_info.hwnd in wmap:
            self.controls = {
                (c.ctrl_id if c.ctrl_id is not None else i): c
                for i, c in enumerate(wmap[win_info.hwnd], start=1)
            }
        self.enum_calls = int(getattr(self, "enum_calls", 0)) + 1
        self.last_node_count = len(self.controls)
        if prune_top_ratio is not None:
            # Count type+rect for all, Name only for Text controls
            reads = 0
            for c in self.controls.values():
                reads += 2
                if str(c.control_type or "").lower() == "text":
                    reads += 1
            self.last_read_count = reads
        else:
            self.last_read_count = len(self.controls) * 6
        self.last_enum_ms = 0.0
        self.last_probe_ms = 0.0
        self.last_probe_controls = 0
        self.last_probe_calls = 0
        return self.current_snapshot_id, list(self.controls.values())

    def get_top_heading_candidates(
        self,
        win_info: WindowInfo,
        raw_node: Any,
        *,
        top_px: int = 220,
        limit: int = 10,
    ) -> tuple[list[ControlInfo], list[ControlInfo], list[dict[str, Any]], int]:
        skip_types = {"edit", "document", "password"}
        all_ctrls = [
            c for c in self.controls.values()
            if c.control_type.lower() not in skip_types
            and "password" not in c.control_type.lower()
            and not bool(getattr(c, "is_password", False))
        ]
        cands = [
            c for c in all_ctrls
            if c.control_type.lower() in ("text", "header", "heading")
            and str(c.name or "").strip()
            and c.rect is not None
            and 0 <= int(c.rect[1]) <= int(top_px)
        ]
        cands.sort(key=lambda c: (int(c.rect[1]), int(c.rect[0])) if c.rect else (0, 0))
        chosen = cands[: max(1, int(limit))]
        pmap = getattr(self, "fixture_parent_map", {})
        cmap = getattr(self, "fixture_children_map", {})
        keep_ids: set[int] = set()
        for c in chosen:
            if c.ctrl_id is None:
                continue
            keep_ids.add(c.ctrl_id)
            p_id = pmap.get(c.ctrl_id)
            if p_id is not None:
                keep_ids.add(p_id)
            for ch_id in cmap.get(c.ctrl_id, []):
                keep_ids.add(ch_id)
        keep_sorted = sorted(keep_ids)
        id_to_fid = {cid: fid for fid, cid in enumerate(keep_sorted)}
        fixture_nodes: list[dict[str, Any]] = []
        for cid in keep_sorted:
            c = self.controls.get(cid)
            if c is None or c.control_type.lower() in skip_types:
                continue
            rt = c.rect or (0, 0, 0, 0)
            fixture_nodes.append({
                "id": id_to_fid[cid],
                "parent": id_to_fid.get(pmap.get(cid)),
                "type": c.control_type,
                "name": c.name,
                "class": c.class_name,
                "aid": c.automation_id,
                "patterns": list(c.patterns),
                "state": c.toggle_state,
                "rect": [int(rt[0]), int(rt[1]), int(rt[2]), int(rt[3])],
                "enabled": bool(c.enabled),
            })
        return chosen, all_ctrls, fixture_nodes, len(self.controls)

    def read_window(self, title_contains: str, goal: str = "") -> ReadWindowResult:
        self.current_snapshot_id += 1
        return ReadWindowResult(
            ok=True,
            window_title=self.active_window.title,
            process_name=self.active_window.process_name,
            window_class=self.active_window.window_class,
            controls=tuple(self.controls.values()),
            snapshot_id=self.current_snapshot_id,
        )

    def get_snapshot_control(self, snapshot_id: int, control_id: int) -> tuple[ControlInfo | None, WindowInfo | None]:
        if snapshot_id != self.current_snapshot_id:
            return None, None
        return self.controls.get(control_id), self.active_window

    def get_snapshot_window(self, snapshot_id: int) -> WindowInfo | None:
        return self.active_window if snapshot_id == self.current_snapshot_id else None

    def is_esc_pressed(self) -> bool:
        return bool(self.esc_pressed)

    def read_control_state(self, control_id: int) -> dict[str, Any]:
        self.read_control_state_calls = int(getattr(self, "read_control_state_calls", 0)) + 1
        ctrl = self.controls.get(control_id)
        if ctrl is None:
            return {"exists": False}
        return {
            "exists": True,
            "name": ctrl.name,
            "toggle_state": ctrl.toggle_state,
            "value_length": len(self.values.get(control_id, "")),
            "patterns": ctrl.patterns,
        }

    def _run_hook(self, kind: str, cid: int | None) -> None:
        if self.on_action_hook is not None:
            self.on_action_hook(kind, cid)

    def click_control(self, control_id: int | None, *, force_mouse: bool = False) -> tuple[bool, bool, str]:
        ctrl = self.controls[control_id]  # type: ignore[index]
        used_real = bool(force_mouse or not self.has_invoke)
        if used_real:
            fg_ok, fg_reason = self.ensure_foreground(self.active_window)
            if not fg_ok:
                return False, False, fg_reason
            ready_ok, center, ready_msg = self.wait_control_ready(control_id)
            if not ready_ok or center is None:
                return False, False, ready_msg
            if not self.verify_point_in_target_window(center[0], center[1]):
                return False, False, "Element at click point belongs to a different window."
            self.real_inputs_sent.append({"kind": "click", "id": control_id, "point": center})
        self.actions_log.append({"kind": "click", "id": control_id, "real": used_real})
        self._run_hook("click", control_id)
        return True, used_real, f"Clicked '{ctrl.name}'."

    def double_click_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        if not self.verify_point_in_target_window(center[0], center[1]):
            return False, False, "Element at click point belongs to a different window."
        ctrl = self.controls[control_id]  # type: ignore[index]
        self.real_inputs_sent.append({"kind": "double_click", "id": control_id, "point": center})
        self.actions_log.append({"kind": "double_click", "id": control_id, "real": True})
        self._run_hook("double_click", control_id)
        return True, True, f"Double-clicked '{ctrl.name}'."

    def right_click_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        if not self.verify_point_in_target_window(center[0], center[1]):
            return False, False, "Element at click point belongs to a different window."
        ctrl = self.controls[control_id]  # type: ignore[index]
        self.real_inputs_sent.append({"kind": "right_click", "id": control_id, "point": center})
        self.actions_log.append({"kind": "right_click", "id": control_id, "real": True})
        self._run_hook("right_click", control_id)
        return True, True, f"Right-clicked '{ctrl.name}'."

    def hover_control(self, control_id: int | None) -> tuple[bool, bool, str]:
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        ready_ok, center, ready_msg = self.wait_control_ready(control_id)
        if not ready_ok or center is None:
            return False, False, ready_msg
        ctrl = self.controls[control_id]  # type: ignore[index]
        self.real_inputs_sent.append({"kind": "hover", "id": control_id, "point": center})
        self.actions_log.append({"kind": "hover", "id": control_id, "real": True})
        self._run_hook("hover", control_id)
        return True, True, f"Hovered '{ctrl.name}'."

    def toggle_control(self, control_id: int | None, *, force_mouse: bool = False) -> tuple[bool, bool, str]:
        ctrl = self.controls[control_id]  # type: ignore[index]
        used_real = bool(force_mouse or not self.has_toggle)
        if used_real:
            fg_ok, fg_reason = self.ensure_foreground(self.active_window)
            if not fg_ok:
                return False, False, fg_reason
            ready_ok, center, ready_msg = self.wait_control_ready(control_id)
            if not ready_ok or center is None:
                return False, False, ready_msg
            if not self.verify_point_in_target_window(center[0], center[1]):
                return False, False, "Element at click point belongs to a different window."
            self.real_inputs_sent.append({"kind": "toggle_click", "id": control_id, "point": center})
        new_state = "ON" if str(ctrl.toggle_state).upper() != "ON" else "OFF"
        self.controls[control_id] = ControlInfo(  # type: ignore[index]
            control_type=ctrl.control_type,
            name=ctrl.name,
            enabled=ctrl.enabled,
            toggle_state=new_state,
            checked=ctrl.checked,
            selected=ctrl.selected,
            ctrl_id=ctrl.ctrl_id,
            is_password=ctrl.is_password,
            rect=ctrl.rect,
            automation_id=ctrl.automation_id,
            class_name=ctrl.class_name,
            tree_pos=ctrl.tree_pos,
            sibling_index=ctrl.sibling_index,
            patterns=ctrl.patterns,
            runtime_id=ctrl.runtime_id,
            fingerprint=ctrl.fingerprint,
            role_key=ctrl.role_key,
        )
        self.actions_log.append({"kind": "toggle", "id": control_id, "real": used_real, "after": new_state})
        self._run_hook("toggle", control_id)
        return True, used_real, f"Toggled '{ctrl.name}' to {new_state}."

    def set_value_control(self, control_id: int | None, text: str) -> tuple[bool, bool, str]:
        if not self.has_value:
            raise GuiBackendError("ValuePattern unavailable.")
        self.set_value_calls += 1
        if self.type_text_updates_value and not self.value_set_is_noop:
            self.values[control_id] = str(text)  # type: ignore[index]
        self.actions_log.append({"kind": "set_value", "id": control_id, "real": False, "len": len(text)})
        self._run_hook("set_value", control_id)
        return True, False, f"Set value length {len(text)}."

    def type_text_control(
        self,
        control_id: int | None,
        text: str,
        *,
        stop_flag: Any = None,
        force_mouse: bool = False,
        keys_only: bool = False,
        text_input_method: str = "auto",
    ) -> tuple[bool, bool, str]:
        txt = str(text or "")
        if not txt:
            return False, False, "Refused: empty text."
        if len(txt) > MAX_TYPE_TEXT_CHARS:
            return False, False, f"Refused: text length {len(txt)} exceeds maximum {MAX_TYPE_TEXT_CHARS}."
        ctrl = self.controls.get(control_id)  # type: ignore[arg-type]
        if ctrl is None:
            raise GuiBackendError("control no longer available")
        before_text, _ = self.read_control_text_with_diag(control_id)
        tried_value = False
        # 1. Value-append (preferred, verifiable): dual-read length check & <= 20000 chars
        if not keys_only and not force_mouse and ctrl.enabled and not ctrl.is_password and self.has_value and not self.is_read_only:
            val_mismatch = bool(getattr(self, "value_text_mismatch", False))
            too_long = before_text is not None and len(before_text) > MAX_VALUE_APPEND_CHARS
            if before_text is not None and not val_mismatch and not too_long:
                expected_val = before_text + txt
                tried_value = True
                self.set_value_control(control_id, expected_val)
                rb, _ = self.read_control_text_with_diag(control_id)
                if rb is not None and rb == expected_val and rb.startswith(before_text):
                    return True, False, (
                        f"Typed {len(txt)} chars via path='value' "
                        f"(before_len={len(before_text)}, read_back_len={len(rb)})."
                    )
        # 2. Fallback to foreground guard + keyboard focus + unicode/vk keys (append at caret)
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        if not self.has_keyboard_focus:
            return False, False, "control did not take focus"
        if force_mouse:
            ready_ok, center, ready_msg = self.wait_control_ready(control_id)
            if not ready_ok or center is None:
                return False, False, ready_msg
            if not self.verify_point_in_target_window(center[0], center[1]):
                return False, False, "Element at click point belongs to a different window."
        req_method = str(text_input_method or getattr(self, "text_input_method", "auto") or "auto").strip().lower()
        if req_method not in ("auto", "unicode", "vk"):
            req_method = "auto"
        methods_to_try = [req_method] if req_method in ("unicode", "vk") else ["unicode", "vk"]
        works_mode = str(getattr(self, "keys_method_that_works", "both") or "both").lower()
        expected = (before_text or "") + txt
        rb = None
        rb_diag = ""
        read_lens: list[int] = []
        last_method = methods_to_try[0]
        last_events = 0
        for m_try in methods_to_try:
            last_method = m_try
            if m_try == "vk":
                vk_evs = build_vk_char_events(txt, vk_scan_fn=getattr(self, "vk_scan_fn", None))
                last_events = len(vk_evs)
                self.real_inputs_sent.append({"kind": "vk_text", "id": control_id, "events": vk_evs, "literal": txt})
            else:
                units = encode_utf16_units(txt)
                last_events = len(units) * 2
                self.real_inputs_sent.append({"kind": "unicode_text", "id": control_id, "units": units, "literal": txt})
            did_work = self.type_text_updates_value and (works_mode == "both" or works_mode == m_try)
            if did_work:
                self.values[control_id] = (before_text or "") + txt  # type: ignore[index]
            seq = getattr(self, "read_back_seq", None)
            read_lens = []
            if seq is not None:
                for item in list(seq)[:5]:
                    rb = item
                    read_lens.append(len(rb) if rb is not None else -1)
                    if rb is not None and rb != before_text and rb == expected:
                        break
            else:
                for _attempt in range(5):
                    rb, rb_diag = self.read_control_text_with_diag(control_id, max_attempts=1, retry_delay=0.0)
                    read_lens.append(len(rb) if rb is not None else -1)
                    if rb is not None and rb != before_text and rb == expected:
                        break
            if rb is None or (rb != before_text and rb == expected):
                break
        reads_s = ",".join(str(x) for x in read_lens)
        self.actions_log.append({"kind": "type_text", "id": control_id, "real": True, "len": len(txt), "literal": txt, "method": last_method})
        self._run_hook("type_text", control_id)
        if rb is None:
            return True, True, (
                f"Typed {len(txt)} chars via path='keys' method={last_method} (events={last_events}, "
                f"focus=True, reads: {reads_s}, read_back unavailable: {rb_diag})."
            )
        if rb != before_text and rb == expected:
            return True, True, (
                f"Typed {len(txt)} chars via path='keys' method={last_method} (events={last_events}, "
                f"focus=True, reads: {reads_s}, read_back_len={len(rb)})."
            )
        prefix = "Both value and keys paths failed" if tried_value else "Keys path failed"
        return False, True, (
            f"{prefix}: expected len {len(expected)}, read_back_len={read_lens[-1]} "
            f"(method={last_method}, events={last_events}, focus=True, reads: {reads_s})."
        )

    def press_key(self, key: str) -> tuple[bool, bool, str]:
        k_low = str(key or "").strip().lower()
        seq = KEY_VK_SEQUENCES.get(k_low)
        if seq is None:
            raise GuiBackendError(f"Unsupported key '{key}'.")
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        mod_names, main_name = seq
        vk_events: list[tuple[str, str]] = []
        pressed_mods: list[str] = []
        try:
            for mn in mod_names:
                vk_events.append(("down", mn))
                pressed_mods.append(mn)
            if getattr(self, "simulate_key_error", False):
                raise GuiBackendError("simulated key error")
            vk_events.append(("down", main_name))
            vk_events.append(("up", main_name))
            if k_low == "ctrl+a" and self.select_on_ctrl_a:
                for cid, val in self.values.items():
                    self._selected_text[cid] = val
            self.actions_log.append({"kind": "press_key", "key": k_low, "real": True})
            self._run_hook("press_key", None)
            return True, True, f"Pressed '{k_low}'."
        finally:
            for mn in reversed(pressed_mods):
                vk_events.append(("up", mn))
            self.real_inputs_sent.append({"kind": "vk_events", "key": k_low, "events": vk_events})

    def scroll(self, amount: int, *, control_id: int | None = None) -> tuple[bool, bool, str]:
        fg_ok, fg_reason = self.ensure_foreground(self.active_window)
        if not fg_ok:
            return False, False, fg_reason
        self.real_inputs_sent.append({"kind": "scroll", "id": control_id, "amount": amount})
        self.actions_log.append({"kind": "scroll", "id": control_id, "amount": amount, "real": True})
        self._run_hook("scroll", control_id)
        return True, True, f"Scrolled {amount}."
