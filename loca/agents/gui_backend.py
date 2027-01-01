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
import os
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


@dataclass(frozen=True)
class WindowInfo:
    title: str
    process_name: str
    window_class: str
    title_visible: bool = True


@dataclass(frozen=True)
class ControlInfo:
    control_type: str
    name: str
    enabled: bool
    toggle_state: str | None = None
    checked: bool | None = None
    selected: bool | None = None
    ctrl_id: int | None = None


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

    def _extract_control_info(self, node: Any) -> tuple[ControlInfo | None, bool]:
        """Reads control metadata safely; returns (ControlInfo | None, is_named_control)."""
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

        # Toggle detection uses Toggle capability regardless of ControlType
        toggle_state: str | None = None
        pre_toggle = self._safe_prop(node, "toggle_state", None)
        if pre_toggle is not None:
            toggle_state = _toggle_state_label(pre_toggle)
        else:
            get_tp = getattr(node, "GetTogglePattern", None)
            if callable(get_tp):
                try:
                    tp = get_tp()
                    if tp is not None:
                        toggle_state = _toggle_state_label(getattr(tp, "ToggleState", None))
                except Exception:
                    pass

        checked: bool | None = None
        selected: bool | None = None
        pre_checked = self._safe_prop(node, "checked", None)
        if pre_checked is not None:
            checked = bool(pre_checked)
        pre_selected = self._safe_prop(node, "selected", None)
        if pre_selected is not None:
            selected = bool(pre_selected)
        else:
            get_sel = getattr(node, "GetSelectionItemPattern", None)
            if callable(get_sel):
                try:
                    sp = get_sel()
                    if sp is not None:
                        selected = bool(getattr(sp, "IsSelected", False))
                except Exception:
                    pass

        return (
            ControlInfo(
                control_type=norm_type,
                name=name_cut,
                enabled=enabled,
                toggle_state=toggle_state,
                checked=checked,
                selected=selected,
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
            queue: deque[Any] = deque()
            try:
                for ch in win_ctrl.GetChildren() or []:
                    queue.append(ch)
            except PermissionError:
                return ReadWindowResult(ok=False, error="Cannot read this window (secure or elevated window).")
            except Exception as e:
                if "access" in str(e).lower() or "denied" in str(e).lower():
                    return ReadWindowResult(ok=False, error="Cannot read this window (secure or elevated window).")

            visited = 0
            idx = 0
            while queue and visited < MAX_TREE_VISIT:
                node = queue.popleft()
                visited += 1
                info, is_named = self._extract_control_info(node)
                if info is not None and is_named:
                    all_named.append((idx, info))
                    idx += 1
                try:
                    for ch in node.GetChildren() or []:
                        queue.append(ch)
                except Exception:
                    continue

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
                (item for item in candidates_meta if item[0] not in forced_positions),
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
            for idx, (_pos, ctrl, _tgl, _inter, _gs) in enumerate(selected_items, start=1):
                numbered = ControlInfo(
                    control_type=ctrl.control_type,
                    name=ctrl.name,
                    enabled=ctrl.enabled,
                    toggle_state=ctrl.toggle_state,
                    checked=ctrl.checked,
                    selected=ctrl.selected,
                    ctrl_id=idx,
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
            )

        return self._run_in_uia_context(_do)
