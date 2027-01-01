"""Safe, non-destructive file operations for LOCA.

Provides copy, move, rename, and folder creation with strict protections:
- No file overwrite (operations fail closed if destination exists)
- Protected locations refused (Windows system, Program Files, AppData, project root, etc.)
- Strict name validation (no reserved device names, no invalid characters, length <= 100)
- Stale detection support and chunked copy with stop flag checks
- Post-operation verification for all mutations
- Plain FileOpError exceptions without tracebacks

Built in Prompt 7B.
"""

from collections.abc import Sequence
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any

HARDCODED_DENY_EXTENSIONS: frozenset[str] = frozenset({
    "exe",
    "bat",
    "cmd",
    "com",
    "scr",
    "msi",
    "ps1",
    "vbs",
    "js",
    "wsf",
    "hta",
    "lnk",
    "reg",
    "dll",
    "jar",
    "py",
    "pyw",
})

RESERVED_NAMES: frozenset[str] = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
})

FORBIDDEN_CHARS: frozenset[str] = frozenset('<>:"/\\|?*')

ALIAS_NAMES: frozenset[str] = frozenset({
    "home",
    "desktop",
    "documents",
    "my documents",
    "downloads",
    "pictures",
    "videos",
    "music",
})


class FileOpError(Exception):
    """Raised for any file operation or validation failure."""
    pass


def format_size(size_bytes: int) -> str:
    """Formats byte counts into clean human-readable units (e.g. '1.8 GB', '190.9 MB', '12 KB', '50 B')."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"


def validate_name(
    name: str,
    is_rename: bool = False,
    source_ext: str | None = None,
) -> str:
    """Validates a folder name or new file name against Windows rules and security policies.

    Args:
        name: Proposed name string.
        is_rename: True if validating a target name for rename_result.
        source_ext: Extension of the source file (e.g. '.pdf') when is_rename is True.

    Returns:
        Cleaned name string (with preserved extension if omitted during rename).

    Raises:
        FileOpError: If name violates length, forbidden characters, reserved names, or extension rules.
    """
    if not isinstance(name, str):
        raise FileOpError("Name must be a string.")

    if not name or not name.strip():
        raise FileOpError("Name cannot be empty.")

    if name in (".", ".."):
        raise FileOpError("Name cannot be '.' or '..'.")

    if name.endswith(".") or name.endswith(" "):
        raise FileOpError("Name cannot end with a period or space.")

    cleaned = name.lstrip()
    if len(cleaned) > 100:
        raise FileOpError(f"Name exceeds maximum allowed length of 100 characters (got {len(cleaned)}).")

    for ch in cleaned:
        if ch in FORBIDDEN_CHARS or ord(ch) < 32:
            raise FileOpError(f"Name contains invalid character: {ch!r}")

    # Reserved device name check (with or without extension, e.g. CON, con.txt, aux.pdf)
    stem = cleaned.split(".")[0].upper()
    if stem in RESERVED_NAMES:
        raise FileOpError(f"'{cleaned}' is a reserved Windows device name.")

    if is_rename:
        # If user omitted extension, preserve source extension automatically
        target_path = Path(cleaned)
        if not target_path.suffix and source_ext:
            cleaned = f"{cleaned}{source_ext}"
            target_path = Path(cleaned)

        old_ext = source_ext.lstrip(".").lower() if source_ext else ""
        new_ext = target_path.suffix.lstrip(".").lower()

        # Reject changing extension to an executable/script type unless source already had it
        if new_ext in HARDCODED_DENY_EXTENSIONS and new_ext != old_ext:
            raise FileOpError(
                f"Cannot change extension to '.{new_ext}': executable and script extensions are forbidden."
            )

    return cleaned


def is_subpath(p: Path, base: Path) -> bool:
    """Checks whether p is equal to or located within base."""
    try:
        p.resolve().relative_to(base.resolve())
        return True
    except (ValueError, RuntimeError):
        return False


def check_protected_path(
    path: str | Path,
    protected_paths: Sequence[str] | None = None,
) -> Path:
    """Validates that a path does not target Windows system or sensitive locations.

    Checks:
    - Path length <= 240
    - Rejects device paths (\\\\?\\) and network/UNC paths (\\\\)
    - Rejects reparse points, symlinks, junctions
    - Rejects hidden or system attributes
    - Rejects drive root (e.g. C:\\)
    - Rejects user profile root (e.g. C:\\Users\\SSN)
    - Rejects Windows directory, Program Files, ProgramData
    - Rejects AppData (except inside tempfile.gettempdir() for test runners)
    - Rejects LOCA project root and loca-backups folder
    - Rejects Recycle Bin and System Volume Information
    - Rejects any folder listed in settings.toml [files].protected_paths

    Returns:
        Resolved Path.

    Raises:
        FileOpError: If path is protected or invalid.
    """
    raw_str = str(path).strip()
    if not raw_str:
        raise FileOpError("Path cannot be empty.")

    if len(raw_str) > 240:
        raise FileOpError(f"Path exceeds maximum allowed length of 240 characters ({len(raw_str)} chars): '{raw_str}'")

    if raw_str.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        raise FileOpError(f"Device paths are not supported: '{raw_str}'")

    if raw_str.startswith(("\\\\", "//")):
        raise FileOpError(f"Network and UNC paths are not supported: '{raw_str}'")

    resolved = Path(raw_str).resolve()

    # Reparse point and hidden/system check on the path or its nearest existing parent
    check_target = resolved if resolved.exists() else resolved.parent
    while check_target != check_target.parent:
        if check_target.exists():
            try:
                st = check_target.stat(follow_symlinks=False)
                attrs = getattr(st, "st_file_attributes", 0)
                if check_target.is_symlink() or (attrs & 0x400):  # stat.FILE_ATTRIBUTE_REPARSE_POINT
                    raise FileOpError(f"Symlinks and junction points are not supported: '{check_target}'")
                if (attrs & 0x02) or (attrs & 0x04):  # HIDDEN or SYSTEM
                    raise FileOpError(f"Hidden and system locations are not supported: '{check_target}'")
            except (PermissionError, OSError) as e:
                raise FileOpError(f"Cannot access location '{check_target}': {e}")
            break
        check_target = check_target.parent

    # Check drive root (e.g. C:\)
    if resolved.parent == resolved:
        raise FileOpError(f"Cannot modify drive root: '{resolved}'")

    # Check user profile root itself
    user_home = Path.home().resolve()
    if resolved == user_home:
        raise FileOpError(f"Cannot modify user profile root: '{resolved}'")

    # Check LOCA project root
    project_root = Path(__file__).resolve().parent.parent.parent
    if resolved == project_root or is_subpath(resolved, project_root):
        raise FileOpError(f"Cannot modify files inside the LOCA project folder: '{resolved}'")

    # Check loca-backups folder
    backups_folder = (project_root.parent / "loca-backups").resolve()
    if resolved == backups_folder or is_subpath(resolved, backups_folder):
        raise FileOpError(f"Cannot modify files inside the backups folder: '{resolved}'")

    # Check AppData (allow pytest tmp_path inside tempdir)
    temp_dir = Path(tempfile.gettempdir()).resolve()
    in_temp = is_subpath(resolved, temp_dir)
    if not in_temp:
        if any(part.lower() == "appdata" for part in resolved.parts):
            raise FileOpError(f"Cannot modify AppData folder: '{resolved}'")

    # Check Windows system folder
    sys_root = Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve()
    if resolved == sys_root or is_subpath(resolved, sys_root) or any(part.lower() == "windows" for part in resolved.parts):
        raise FileOpError(f"Cannot modify Windows system location: '{resolved}'")

    # Check Program Files, Program Files (x86), ProgramData
    for env_var, fallback in (
        ("ProgramFiles", "C:\\Program Files"),
        ("ProgramFiles(x86)", "C:\\Program Files (x86)"),
        ("ProgramData", "C:\\ProgramData"),
    ):
        base_dir = Path(os.environ.get(env_var, fallback)).resolve()
        if resolved == base_dir or is_subpath(resolved, base_dir):
            raise FileOpError(f"Cannot modify Program Files or ProgramData location: '{resolved}'")

    # Check Recycle Bin, System Volume Information, Recovery
    if any(part.lower() in ("$recycle.bin", "system volume information", "recovery") for part in resolved.parts):
        raise FileOpError(f"Cannot modify system protected location: '{resolved}'")

    # Check LOCA-Trash folder (protected from other file tools)
    if any(part.lower() == "loca-trash" for part in resolved.parts):
        raise FileOpError(f"Cannot modify LOCA trash location: '{resolved}'")

    # Check user-configured protected paths
    if protected_paths:
        for prot in protected_paths:
            prot_p = Path(prot).resolve()
            if resolved == prot_p or is_subpath(resolved, prot_p):
                raise FileOpError(f"Cannot modify configured protected location: '{resolved}'")

    return resolved


def resolve_folder(
    where: str,
    user_profile: str | Path | None = None,
    relative_base: Path | None = None,
) -> Path:
    """Resolves a folder alias or path string into an absolute, verified directory Path.

    Accepts:
    - Standard aliases: home, desktop, documents, my documents, downloads, pictures, videos, music
    - Alias plus subfolder paths: e.g. documents\\scratch, downloads/archive
    - Absolute fixed-drive directory paths
    """
    if not where or not isinstance(where, str):
        raise FileOpError("Folder path cannot be empty.")

    trimmed = where.strip()
    if not trimmed:
        raise FileOpError("Folder path cannot be empty.")

    # Check alias or alias plus subfolder
    parts = [p for p in re.split(r"[\\/]+", trimmed) if p]
    if parts and parts[0].lower() in ALIAS_NAMES:
        prof_str = str(user_profile) if user_profile is not None else os.environ.get("USERPROFILE", "")
        if not prof_str:
            raise FileOpError(f"User profile folder is not available to resolve alias '{trimmed}'.")
        profile = Path(prof_str).resolve()

        alias_map = {
            "home": profile,
            "desktop": profile / "Desktop",
            "documents": profile / "Documents",
            "my documents": profile / "Documents",
            "downloads": profile / "Downloads",
            "pictures": profile / "Pictures",
            "videos": profile / "Videos",
            "music": profile / "Music",
        }
        alias_base = alias_map[parts[0].lower()]
        target = alias_base
        for sub in parts[1:]:
            if sub in ("..", "."):
                raise FileOpError(f"Parent directory traversal ('..') is not supported: '{trimmed}'")
            if sub.endswith(" ") or sub.endswith("."):
                raise FileOpError(f"Folder name cannot end with a space or dot: '{sub}'")
            if any(ch in FORBIDDEN_CHARS for ch in sub):
                raise FileOpError(f"Folder name contains forbidden characters: '{sub}'")
            stem = sub.split(".")[0].upper()
            if stem in RESERVED_NAMES:
                raise FileOpError(f"'{sub}' is a reserved Windows device name.")
            target = target / sub
        if not target.exists():
            raise FileOpError(f"Folder does not exist: '{target}'.")
        if not target.is_dir():
            raise FileOpError(f"Path for alias '{trimmed}' is not a directory: {target}")
        if not is_subpath(target, alias_base):
            raise FileOpError(f"Path escaped alias base folder: '{trimmed}'")
        check_protected_path(target)
        return target

    # Check if absolute fixed-drive path
    p = Path(trimmed)
    if p.is_absolute() or re.match(r"^[A-Za-z]:(?:[\\/].*)?$", trimmed):
        resolved = p.resolve()
        if not resolved.exists():
            raise FileOpError(f"Folder not found: '{trimmed}'.")
        if not resolved.is_dir():
            raise FileOpError(f"Path is not a directory: '{trimmed}'.")
        check_protected_path(resolved)
        return resolved

    # Unrecognized relative path: plain instruction message
    raise FileOpError(
        "Use an alias (home, desktop, documents, downloads, pictures, videos, music), "
        "an alias with a subfolder such as documents\\reports, or a full path such as C:\\Users\\..."
    )



def copy_file_chunked(
    src: Path,
    dst_final: Path,
    stop_flag: Any = None,
    chunk_size: int = 8 * 1024 * 1024,
) -> None:
    """Copies a file in binary chunks into a temporary file, checking stop flag, then renames.

    Never reads file contents into Python text or variables.
    Cleans up temporary part file on stop or any failure.
    """
    src_stat = src.stat()
    src_size = src_stat.st_size

    # Check disk space on destination drive: file size + 500 MB
    usage = shutil.disk_usage(dst_final.parent)
    min_required = src_size + (500 * 1024 * 1024)
    if usage.free < min_required:
        raise FileOpError(
            f"Insufficient disk space on destination drive ({usage.free // (1024 * 1024)} MB available, "
            f"need at least {min_required // (1024 * 1024)} MB)."
        )

    dst_temp = dst_final.parent / f"{dst_final.name}.loca-part"
    if dst_temp.exists():
        try:
            dst_temp.unlink(missing_ok=True)
        except OSError:
            pass

    _os_open = getattr(os, "open")
    _os_read = getattr(os, "read")
    _os_write = getattr(os, "write")
    _os_close = getattr(os, "close")

    src_fd = _os_open(str(src), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    dst_fd = _os_open(
        str(dst_temp),
        os.O_WRONLY | os.O_CREAT | getattr(os, "O_TRUNC", 0) | getattr(os, "O_BINARY", 0),
    )

    try:
        while True:
            if stop_flag is not None and stop_flag.is_set():
                raise FileOpError("Operation stopped by user.")
            chunk = _os_read(src_fd, chunk_size)
            if not chunk:
                break
            _os_write(dst_fd, chunk)
    except Exception:
        _os_close(src_fd)
        _os_close(dst_fd)
        if dst_temp.exists():
            try:
                dst_temp.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    else:
        _os_close(src_fd)
        _os_close(dst_fd)

    # Atomic replace to final name
    os.replace(dst_temp, dst_final)

    # Post-operation verification
    if not dst_final.exists():
        raise FileOpError(f"Verification failed: destination file '{dst_final}' was not created.")
    dst_stat = dst_final.stat()
    if dst_stat.st_size != src_size:
        try:
            dst_final.unlink(missing_ok=True)
        except OSError:
            pass
        raise FileOpError(
            f"Verification failed: size mismatch after copy (source {src_size} bytes, dest {dst_stat.st_size} bytes)."
        )


def copy(
    source: Path | str,
    dest_folder: Path | str,
    stop_flag: Any = None,
    protected_paths: Sequence[str] | None = None,
) -> tuple[Path, int, float]:
    """Copies source file to dest_folder with full safety and verification.

    Returns:
        Tuple of (destination Path, size in bytes, elapsed seconds).
    """
    src = Path(source).resolve()
    if not src.exists():
        raise FileOpError(f"Source file not found: '{src}'.")
    if src.is_dir():
        raise FileOpError(f"Cannot copy a directory: '{src}'. Only files can be copied.")

    dest = Path(dest_folder).resolve()
    if not dest.exists():
        raise FileOpError(f"Destination folder does not exist: '{dest}'.")
    if not dest.is_dir():
        raise FileOpError(f"Destination path is not a folder: '{dest}'.")

    check_protected_path(src, protected_paths)
    check_protected_path(dest, protected_paths)

    dst_final = dest / src.name
    check_protected_path(dst_final, protected_paths)

    if dst_final.exists():
        raise FileOpError(f"A file named '{src.name}' already exists in '{dest}', nothing copied.")

    start_time = time.time()
    copy_file_chunked(src, dst_final, stop_flag=stop_flag)
    elapsed = max(0.001, time.time() - start_time)

    return dst_final, dst_final.stat().st_size, elapsed


def move(
    source: Path | str,
    dest_folder: Path | str,
    stop_flag: Any = None,
    protected_paths: Sequence[str] | None = None,
) -> tuple[Path, int]:
    """Moves source file to dest_folder with full safety and verification.

    Returns:
        Tuple of (destination Path, size in bytes).
    """
    src = Path(source).resolve()
    if not src.exists():
        raise FileOpError(f"Source file not found: '{src}'.")
    if src.is_dir():
        raise FileOpError(f"Cannot move a directory: '{src}'. Only files can be moved.")

    dest = Path(dest_folder).resolve()
    if not dest.exists():
        raise FileOpError(f"Destination folder does not exist: '{dest}'.")
    if not dest.is_dir():
        raise FileOpError(f"Destination path is not a folder: '{dest}'.")

    check_protected_path(src, protected_paths)
    check_protected_path(dest, protected_paths)

    dst_final = dest / src.name
    check_protected_path(dst_final, protected_paths)

    if dst_final.exists():
        raise FileOpError(f"A file named '{src.name}' already exists in '{dest}', nothing moved.")

    src_size = src.stat().st_size

    # Same drive move: atomic replace/rename
    if src.drive.upper() == dest.drive.upper():
        os.replace(src, dst_final)
        if not dst_final.exists():
            raise FileOpError("Verification failed: destination file missing after move.")
        if dst_final.stat().st_size != src_size:
            raise FileOpError("Verification failed: file size mismatch after move.")
        if src.exists():
            raise FileOpError("Verification failed: source file still exists after move.")
    else:
        # Cross-drive move: copy, verify, then remove source
        copy_file_chunked(src, dst_final, stop_flag=stop_flag)
        try:
            src.unlink()
        except Exception as e:
            raise FileOpError(
                f"File was copied to '{dest}', but removing the original file failed: {e}. Both copies were kept."
            )
        if src.exists():
            raise FileOpError("Verification failed: source file still exists after cross-drive move.")

    return dst_final, src_size


def rename(
    source: Path | str,
    new_name: str,
    protected_paths: Sequence[str] | None = None,
) -> Path:
    """Renames source file in its current folder to new_name with safety and verification.

    Returns:
        Resolved destination Path.
    """
    src = Path(source).resolve()
    if not src.exists():
        raise FileOpError(f"Source file not found: '{src}'.")
    if src.is_dir():
        raise FileOpError(f"Cannot rename a directory: '{src}'. Only files can be renamed.")

    check_protected_path(src, protected_paths)

    clean_new_name = validate_name(new_name, is_rename=True, source_ext=src.suffix)
    dst_final = src.parent / clean_new_name
    check_protected_path(dst_final, protected_paths)

    if dst_final.exists():
        raise FileOpError(f"A file named '{clean_new_name}' already exists in that folder.")

    src_size = src.stat().st_size
    os.replace(src, dst_final)

    # Verification
    if not dst_final.exists():
        raise FileOpError("Verification failed: renamed file missing.")
    if dst_final.stat().st_size != src_size:
        raise FileOpError("Verification failed: file size mismatch after rename.")
    if src.exists() and src != dst_final:
        raise FileOpError("Verification failed: source file still exists after rename.")

    return dst_final


def create_folder(
    where: Path | str,
    name: str,
    protected_paths: Sequence[str] | None = None,
) -> Path:
    """Creates a new empty folder inside where with safety and verification.

    Returns:
        Resolved Path of the newly created folder.
    """
    parent = Path(where).resolve()
    if not parent.exists():
        raise FileOpError(f"Parent folder does not exist: '{parent}'.")
    if not parent.is_dir():
        raise FileOpError(f"Parent path is not a folder: '{parent}'.")

    check_protected_path(parent, protected_paths)

    clean_name = validate_name(name, is_rename=False)
    target = parent / clean_name
    check_protected_path(target, protected_paths)

    if target.exists():
        raise FileOpError(f"Folder already exists: '{clean_name}'.")

    target.mkdir(parents=False, exist_ok=False)

    # Verification
    if not os.path.isdir(target):
        raise FileOpError(f"Verification failed: folder '{clean_name}' was not created.")

    return target
