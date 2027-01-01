"""High-performance safe file scanner for LOCA.

Provides bounded, stop-aware filesystem scanning with memory-efficient
heap-based top-N ranking, path normalization, and exclusion filtering.
Pure Python standard library implementation.
No external process spawning and no code evaluation.
No file contents are ever read.
Built in Prompt 7A.
"""

from dataclasses import dataclass
import heapq
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Callable, Sequence

from loca.safety.stop import StopFlag

DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = (
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "$Recycle.Bin",
    "System Volume Information",
    "Recovery",
    "AppData",
)

DEFAULT_DEV_FOLDERS: tuple[str, ...] = (
    "site-packages",
    "node_modules",
    "venv",
    ".venv",
    "env",
    ".git",
    "__pycache__",
    ".gradle",
    ".m2",
    ".cache",
    "anaconda3",
    "miniconda3",
    ".conda",
    ".npm",
)

ALIAS_NAMES: frozenset[str] = frozenset({
    "home",
    "desktop",
    "documents",
    "downloads",
    "pictures",
    "videos",
    "music",
})

_FORBIDDEN_PATH_CHARS = set('"<>|*?')


@dataclass(frozen=True)
class FileMatch:
    path: str
    size: int
    mtime: float

    def __lt__(self, other: "FileMatch") -> bool:
        return self.path < other.path


@dataclass(frozen=True)
class ScanResult:
    matches: list[FileMatch]
    entries_seen: int
    folders_skipped: int
    permission_errors: int
    status: str  # "complete", "stopped", "time_capped", "entry_capped"
    elapsed_seconds: float = 0.0
    dev_folders_skipped: int = 0
    total_matches: int = 0


class _ReverseSortKey:
    """Wraps a string so that smaller strings compare greater than larger strings."""
    __slots__ = ("val",)

    def __init__(self, val: str):
        self.val = val

    def __lt__(self, other: "_ReverseSortKey") -> bool:
        return self.val > other.val

    def __gt__(self, other: "_ReverseSortKey") -> bool:
        return self.val < other.val

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, _ReverseSortKey) and self.val == other.val

    def __le__(self, other: "_ReverseSortKey") -> bool:
        return self.val >= other.val

    def __ge__(self, other: "_ReverseSortKey") -> bool:
        return self.val <= other.val


def normalize_where(
    text: str,
    user_profile: str | Path | None = None,
) -> Path:
    """Normalizes and validates a search folder alias or absolute fixed-drive path.

    Accepts aliases: home, desktop, documents, downloads, pictures, videos, music.
    Rejects UNC, device paths, relative paths, symlinks, and non-existent folders.
    """
    if not text or not isinstance(text, str):
        raise ValueError("Search folder path cannot be empty.")

    trimmed = text.strip()
    if not trimmed:
        raise ValueError("Search folder path cannot be empty.")

    for ch in trimmed:
        if ord(ch) < 32 or ord(ch) == 127:
            raise ValueError("Search folder contains invalid control characters.")

    if len(trimmed) > 500:
        raise ValueError("Search folder path exceeds maximum length of 500 characters.")

    # Check alias or alias plus subfolder
    parts = [p for p in re.split(r"[\\/]+", trimmed) if p]
    if parts and parts[0].lower() in ALIAS_NAMES:
        prof_str = str(user_profile) if user_profile is not None else os.environ.get("USERPROFILE", "")
        if not prof_str:
            raise ValueError(f"User profile folder is not available to resolve alias '{trimmed}'.")
        profile = Path(prof_str).resolve()

        alias_map = {
            "home": profile,
            "desktop": profile / "Desktop",
            "documents": profile / "Documents",
            "downloads": profile / "Downloads",
            "pictures": profile / "Pictures",
            "videos": profile / "Videos",
            "music": profile / "Music",
        }
        alias_base = alias_map[parts[0].lower()]
        target = alias_base
        for sub in parts[1:]:
            if sub in ("..", "."):
                raise ValueError(f"Parent directory traversal ('..') is not supported: '{trimmed}'")
            if sub.endswith(" ") or sub.endswith("."):
                raise ValueError(f"Folder name cannot end with a space or dot: '{sub}'")
            if any(ch in _FORBIDDEN_PATH_CHARS for ch in sub):
                raise ValueError(f"Folder name contains forbidden characters: '{sub}'")
            stem = sub.split(".")[0].upper()
            if stem in ("CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"):
                raise ValueError(f"'{sub}' is a reserved Windows device name.")
            target = target / sub
        if not target.exists():
            raise ValueError(f"Folder does not exist: '{target}'")
        if not target.is_dir():
            raise ValueError(f"Path is not a directory: '{target}'")
        try:
            target.resolve().relative_to(alias_base.resolve())
        except (ValueError, RuntimeError):
            raise ValueError(f"Path escaped alias base folder: '{trimmed}'")
        if len(parts) > 1:
            from loca.agents.file_ops import check_protected_path, FileOpError
            try:
                check_protected_path(target)
            except FileOpError as e:
                raise ValueError(str(e))
        return target

    # Non-alias absolute path validation
    if trimmed.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        raise ValueError(f"Device paths are not supported: '{trimmed}'")

    if trimmed.startswith("\\\\") or trimmed.startswith("//"):
        raise ValueError(f"Network and UNC paths are not supported: '{trimmed}'")

    if not re.match(r"^[A-Za-z]:(?:[\\/].*)?$", trimmed):
        raise ValueError(
            "Use an alias (home, desktop, documents, downloads, pictures, videos, music), "
            "an alias with a subfolder such as documents\\reports, or a full path such as C:\\Users\\..."
        )

    drive_letter = trimmed[0].upper()
    drive_root = f"{drive_letter}:\\"
    if not os.path.exists(drive_root):
        raise ValueError(f"Drive '{drive_letter}:' does not exist on this system: '{trimmed}'")

    resolved = Path(trimmed).resolve()
    if not resolved.is_absolute():
        raise ValueError(f"Search folder must be an absolute path: '{trimmed}'")

    # Verify drive letter remained unchanged after resolve
    if not str(resolved).upper().startswith(f"{drive_letter}:\\"):
        raise ValueError(
            f"Path normalized to unexpected drive location: '{resolved}'"
        )

    if not resolved.exists():
        raise ValueError(f"Folder not found: '{trimmed}'")

    if not resolved.is_dir():
        raise ValueError(f"Path is a file, not a folder: '{trimmed}'")

    # Reparse point check on root directory
    try:
        st = resolved.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        if resolved.is_symlink() or (attrs & 0x400):  # stat.FILE_ATTRIBUTE_REPARSE_POINT
            raise ValueError(f"Cannot search symlink or junction folder: '{trimmed}'")
    except (PermissionError, OSError) as e:
        raise ValueError(f"Cannot access folder '{trimmed}': {e}")

    return resolved


def scan(
    root: str | Path,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
    sort: str = "size",
    time_cap: float = 20.0,
    stop_flag: StopFlag | None = None,
    now: Callable[[], float] = time.time,
    scandir: Callable[[str], Any] = os.scandir,
    excluded_dirs: Sequence[str] | None = None,
    user_profile: str | Path | None = None,
    force_exclude: bool = False,
    include_dev_folders: bool = False,
    dev_folders: Sequence[str] | None = None,
) -> ScanResult:
    """Performs a bounded, stop-aware filesystem scan returning top-N matching files.

    Args:
        root: Starting folder path (alias-resolved or verified absolute path).
        filters: Optional filter dictionary (min_size_mb, max_size_mb, name_contains,
                 extensions, modified_within_days).
        limit: Maximum results to return (1 to 100, default 20).
        sort: Sort mode ('size', 'newest', 'oldest', 'name').
        time_cap: Maximum scan duration in seconds (1 to 60, default 20).
        stop_flag: Optional StopFlag instance for cooperative cancellation.
        now: Timestamp provider (defaults to time.time).
        scandir: Directory iterator (defaults to os.scandir).
        excluded_dirs: Directory names to skip when scanning drive root or user profile.
        user_profile: Override for user profile directory (for testing).
        force_exclude: Force exclusion filtering even if not drive root or user profile.
        include_dev_folders: Whether to include developer/cache folders in search.
        dev_folders: Directory names recognized as developer/cache folders.

    Returns:
        ScanResult containing matches, statistics, and terminal status.
    """
    start_time = now()
    limit = max(1, min(int(limit), 100))
    time_cap_seconds = max(1.0, min(float(time_cap), 60.0))
    sort_mode = sort.lower().strip() if sort else "size"
    if sort_mode not in ("size", "newest", "oldest", "name"):
        sort_mode = "size"

    root_path = Path(root).resolve()
    filter_dict = filters if isinstance(filters, dict) else {}

    min_size_mb = filter_dict.get("min_size_mb")
    min_size_bytes = int(float(min_size_mb) * 1024 * 1024) if min_size_mb is not None else None

    max_size_mb = filter_dict.get("max_size_mb")
    max_size_bytes = int(float(max_size_mb) * 1024 * 1024) if max_size_mb is not None else None

    name_sub = filter_dict.get("name_contains")
    name_sub_lower = str(name_sub).strip().lower() if name_sub else None

    extensions = filter_dict.get("extensions")
    ext_set: set[str] | None = None
    if extensions:
        if isinstance(extensions, str):
            tokens = [e.strip().lstrip(".").lower() for e in extensions.split(",") if e.strip()]
        elif isinstance(extensions, (list, tuple, set)):
            tokens = [str(e).strip().lstrip(".").lower() for e in extensions if str(e).strip()]
        else:
            tokens = []
        if len(tokens) > 5:
            raise ValueError("At most 5 extensions may be specified.")
        for ext in tokens:
            if not (1 <= len(ext) <= 8 and ext.isalnum()):
                raise ValueError(
                    f"Invalid extension '{ext}'. Extensions must be 1 to 8 alphanumeric characters."
                )
        ext_set = set(tokens)

    days = filter_dict.get("modified_within_days")
    cutoff_mtime = (start_time - (float(days) * 86400.0)) if days is not None else None

    # Exclusion rules: root is drive root or user profile
    prof_str = str(user_profile) if user_profile is not None else os.environ.get("USERPROFILE", "")
    prof_resolved = Path(prof_str).resolve() if prof_str else None

    is_drive_root = (root_path == Path(root_path.anchor).resolve())
    is_user_profile = (prof_resolved is not None and root_path == prof_resolved)
    should_apply_exclusions = is_drive_root or is_user_profile or force_exclude

    if prof_resolved:
        prof_appdata = (prof_resolved / "AppData").resolve()
        is_inside_appdata = (root_path == prof_appdata or prof_appdata in root_path.parents)
    else:
        is_inside_appdata = False

    effective_excluded = set(
        d.lower() for d in (excluded_dirs if excluded_dirs is not None else DEFAULT_EXCLUDED_DIRS)
    )
    if is_inside_appdata:
        effective_excluded.discard("appdata")

    # Developer folder exclusion rules:
    alias_paths: set[Path] = set()
    if prof_resolved:
        alias_paths.add(prof_resolved)
        for alias_name in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"):
            alias_paths.add((prof_resolved / alias_name).resolve())

    is_alias_or_profile = (root_path in alias_paths)
    should_apply_dev_skip = (is_drive_root or is_alias_or_profile or force_exclude)

    effective_dev_folders = set(
        d.lower() for d in (dev_folders if dev_folders is not None else DEFAULT_DEV_FOLDERS)
    )
    # Check if root itself is inside a dev folder
    root_parts_lower = [p.name.lower() for p in (root_path, *root_path.parents) if p.name]
    is_inside_dev_folder = any(p in effective_dev_folders for p in root_parts_lower)

    can_skip_dev_folders = (
        should_apply_dev_skip
        and not is_inside_dev_folder
        and not include_dev_folders
    )

    heap: list[tuple[Any, Any, str, FileMatch]] = []
    entries_seen = 0
    folders_skipped = 0
    dev_folders_skipped = 0
    permission_errors = 0
    status = "complete"
    total_matches = 0

    stack: list[str] = [str(root_path)]

    while stack:
        if stop_flag is not None and getattr(stop_flag, "is_set", lambda: False)():
            status = "stopped"
            break

        if (now() - start_time) >= time_cap_seconds:
            status = "time_capped"
            break

        if entries_seen >= 1_000_000:
            status = "entry_capped"
            break

        current_dir = stack.pop()

        try:
            entries_iter = scandir(current_dir)
        except (PermissionError, OSError):
            permission_errors += 1
            folders_skipped += 1
            continue

        try:
            with entries_iter as it:
                for entry in it:
                    entries_seen += 1

                    if entries_seen % 500 == 0:
                        if stop_flag is not None and getattr(stop_flag, "is_set", lambda: False)():
                            status = "stopped"
                            break
                        if (now() - start_time) >= time_cap_seconds:
                            status = "time_capped"
                            break
                        if entries_seen >= 1_000_000:
                            status = "entry_capped"
                            break

                    try:
                        st = entry.stat(follow_symlinks=False)
                    except (PermissionError, OSError):
                        permission_errors += 1
                        continue

                    # Skip symlinks and junctions (reparse points)
                    attrs = getattr(st, "st_file_attributes", 0)
                    is_symlink = False
                    try:
                        is_symlink = entry.is_symlink()
                    except (PermissionError, OSError):
                        pass
                    if is_symlink or (attrs & 0x400):  # stat.FILE_ATTRIBUTE_REPARSE_POINT
                        continue

                    is_dir = False
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except (PermissionError, OSError):
                        pass

                    if is_dir:
                        dname_lower = entry.name.lower()
                        if dname_lower == "loca-trash":
                            folders_skipped += 1
                            continue

                        if can_skip_dev_folders and dname_lower in effective_dev_folders:
                            dev_folders_skipped += 1
                            folders_skipped += 1
                            continue

                        if should_apply_exclusions:
                            if dname_lower in effective_excluded:
                                folders_skipped += 1
                                continue
                            if dname_lower == "appdata" and not is_inside_appdata:
                                folders_skipped += 1
                                continue
                        stack.append(entry.path)
                        continue

                    is_file = False
                    try:
                        is_file = entry.is_file(follow_symlinks=False)
                    except (PermissionError, OSError):
                        pass

                    if not is_file:
                        continue

                    # Apply size filters
                    fsize = st.st_size
                    if min_size_bytes is not None and fsize < min_size_bytes:
                        continue
                    if max_size_bytes is not None and fsize > max_size_bytes:
                        continue

                    # Apply name_contains filter (case-insensitive substring)
                    if name_sub_lower and name_sub_lower not in entry.name.lower():
                        continue

                    # Apply extensions filter
                    if ext_set is not None:
                        dot_idx = entry.name.rfind(".")
                        ext = entry.name[dot_idx + 1 :].lower() if dot_idx != -1 else ""
                        if ext not in ext_set:
                            continue

                    # Apply modified_within_days filter
                    fmtime = st.st_mtime
                    if cutoff_mtime is not None and fmtime < cutoff_mtime:
                        continue

                    # Match found - compute heap keys
                    total_matches += 1
                    match = FileMatch(path=entry.path, size=fsize, mtime=fmtime)
                    if sort_mode == "size":
                        key1 = fsize
                        key2 = fmtime
                    elif sort_mode == "newest":
                        key1 = fmtime
                        key2 = fsize
                    elif sort_mode == "oldest":
                        key1 = -fmtime
                        key2 = fsize
                    else:  # "name"
                        key1 = _ReverseSortKey(Path(entry.path).name.lower())
                        key2 = fmtime

                    item = (key1, key2, entry.path, match)
                    if len(heap) < limit:
                        heapq.heappush(heap, item)
                    elif item > heap[0]:
                        heapq.heappushpop(heap, item)

        except (PermissionError, OSError):
            permission_errors += 1
            folders_skipped += 1

    # Extract matches and sort in final presentation order
    raw_matches = [item[3] for item in heap]
    if sort_mode == "size":
        raw_matches.sort(key=lambda m: (-m.size, -m.mtime, m.path.lower()))
    elif sort_mode == "newest":
        raw_matches.sort(key=lambda m: (-m.mtime, -m.size, m.path.lower()))
    elif sort_mode == "oldest":
        raw_matches.sort(key=lambda m: (m.mtime, -m.size, m.path.lower()))
    else:  # "name"
        raw_matches.sort(key=lambda m: (Path(m.path).name.lower(), m.path.lower()))

    elapsed = round(now() - start_time, 2)
    return ScanResult(
        matches=raw_matches,
        entries_seen=entries_seen,
        folders_skipped=folders_skipped,
        permission_errors=permission_errors,
        status=status,
        elapsed_seconds=elapsed,
        dev_folders_skipped=dev_folders_skipped,
        total_matches=total_matches,
    )
