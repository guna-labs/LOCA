"""File agent providing safe, bounded file search and inspection tools.

Provides find_files, file_info, list_folder, reveal_result, and open_result.
All tools are strictly read-only apart from launching Explorer or a default app
through the process launcher with shell=False.
No file contents are ever read. In-memory results are retained across searches.
Built in Prompt 7A.
"""

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import shutil
import stat
import time
from typing import Any, Callable, Sequence

from loca.agents import file_ops
from loca.agents import file_search
from loca.agents import launcher
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.safety.stop import StopFlag
from loca.utils.config import HARDCODED_DENY_EXTENSIONS, Settings


@dataclass
class LastResultEntry:
    path: Path
    size: int
    mtime_ns: int
    is_dir: bool = False


_format_size = file_ops.format_size


class FileAgent(Agent):
    """Agent providing safe, parameterized file searching, metadata inspection, and reveal tools."""

    def __init__(
        self,
        scanner: Callable[..., Any] | None = None,
        launcher_reveal: Callable[..., Any] | None = None,
        launcher_open: Callable[..., Any] | None = None,
        settings: Settings | None = None,
        stop_flag: StopFlag | None = None,
        trash_manager: Any | None = None,
    ):
        super().__init__(
            name="files",
            description="Provides safe, bounded file searching, metadata inspection, and directory listing.",
        )
        self.scanner = scanner or file_search.scan
        self.launcher_reveal = launcher_reveal or launcher.reveal
        self.launcher_open = launcher_open or launcher.open_default
        self.settings = settings
        self.stop_flag = stop_flag
        self._last_results: list[LastResultEntry] = []
        self._last_where: Path | None = None
        if trash_manager is not None:
            self.trash_manager = trash_manager
        else:
            from loca.agents.trash import TrashManager
            self.trash_manager = TrashManager()
        self._last_trash_items: list[Any] = []

    def last_results(self) -> list[str]:
        """Returns a copy of the current in-memory search results list as strings."""
        return [str(e.path if isinstance(e, LastResultEntry) else e) for e in self._last_results]

    def tools(self) -> Sequence[ToolSpec]:
        return (
            ToolSpec(
                name="find_files",
                description="Lists up to limit (max 100) matching files by size, name, ext, or date; partial list only, not an exhaustive count.",
                level=Level.SAFE,
                handler=self.find_files,
                agent=self.name,
                phrases=(
                    "find files larger than {min_size_mb} mb",
                    "find files bigger than {min_size_mb} mb",
                    "find files over {min_size_mb} mb",
                    "find files named {name_contains}",
                    "find file {name_contains}",
                    "search files for {name_contains}",
                ),
                params=(
                    ParamSpec(
                        name="where",
                        type="str",
                        description="Folder alias or absolute drive path to search within.",
                        required=False,
                        default="home",
                    ),
                    ParamSpec(
                        name="min_size_mb",
                        type="float",
                        description="Minimum file size in megabytes to include in results.",
                        required=False,
                        default=None,
                        minimum=0.0,
                        maximum=10000000.0,
                    ),
                    ParamSpec(
                        name="max_size_mb",
                        type="float",
                        description="Maximum file size in megabytes to include in results.",
                        required=False,
                        default=None,
                        minimum=0.0,
                        maximum=10000000.0,
                    ),
                    ParamSpec(
                        name="name_contains",
                        type="str",
                        description="Substring that must be present in the file name.",
                        required=False,
                        default=None,
                    ),
                    ParamSpec(
                        name="extensions",
                        type="str",
                        description="Comma-separated file extensions to include in search.",
                        required=False,
                        default=None,
                    ),
                    ParamSpec(
                        name="modified_within_days",
                        type="int",
                        description="Include files modified within this number of days.",
                        required=False,
                        default=None,
                        minimum=1,
                        maximum=3650,
                    ),
                    ParamSpec(
                        name="limit",
                        type="int",
                        description="Maximum number of file results to return and display.",
                        required=False,
                        default=20,
                        minimum=1,
                        maximum=100,
                    ),
                    ParamSpec(
                        name="sort",
                        type="choice",
                        description="Sort order for file results: size, newest, oldest, name.",
                        required=False,
                        default="size",
                        choices=("size", "newest", "oldest", "name"),
                    ),
                    ParamSpec(
                        name="time_limit_seconds",
                        type="int",
                        description="Maximum duration in seconds to scan before stopping.",
                        required=False,
                        default=20,
                        minimum=5,
                        maximum=60,
                    ),
                    ParamSpec(
                        name="include_dev_folders",
                        type="choice",
                        description="Whether to include developer folders: 'no' (default) or 'yes'.",
                        required=False,
                        default="no",
                        choices=("no", "yes"),
                    ),
                ),
            ),
            ToolSpec(
                name="file_info",
                description="Inspects and reports file or folder metadata including size and timestamps.",
                level=Level.SAFE,
                handler=self.file_info,
                agent=self.name,
                phrases=(),
                params=(
                    ParamSpec(
                        name="path",
                        type="str",
                        description="Absolute file or folder path to inspect metadata for.",
                        required=True,
                    ),
                ),
            ),
            ToolSpec(
                name="list_folder",
                description="Lists up to limit (max 100) immediate folder entries with types and sizes; truncated if the folder contains more.",
                level=Level.SAFE,
                handler=self.list_folder,
                agent=self.name,
                phrases=(),
                params=(
                    ParamSpec(
                        name="path",
                        type="str",
                        description="Absolute folder path whose immediate contents to list.",
                        required=True,
                    ),
                    ParamSpec(
                        name="limit",
                        type="int",
                        description="Maximum number of directory entries to return and list.",
                        required=False,
                        default=30,
                        minimum=1,
                        maximum=100,
                    ),
                    ParamSpec(
                        name="show",
                        type="choice",
                        description="Specifies which items to display: 'all' (default), 'files', or 'folders'.",
                        required=False,
                        default="all",
                        choices=("all", "files", "folders"),
                    ),
                ),
            ),
            ToolSpec(
                name="reveal_result",
                description="Reveals the specified search result number in Windows File Explorer.",
                level=Level.CONTROLLED,
                handler=self.reveal_result,
                agent=self.name,
                phrases=(
                    "show result {n} in folder",
                    "show result {n} in its folder",
                    "where is result {n}",
                ),
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result to reveal.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                ),
            ),
            ToolSpec(
                name="open_result",
                description="Opens the specified search result number with its default application.",
                level=Level.CONTROLLED,
                handler=self.open_result,
                agent=self.name,
                phrases=(
                    "open result {n}",
                ),
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result to open.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                ),
            ),
            ToolSpec(
                name="create_folder",
                description="Creates a new empty folder at the specified parent directory path.",
                level=Level.CONTROLLED,
                handler=self.create_folder,
                agent=self.name,
                phrases=(),
                params=(
                    ParamSpec(
                        name="where",
                        type="str",
                        description="Parent folder alias or absolute directory path to create within.",
                        required=True,
                    ),
                    ParamSpec(
                        name="name",
                        type="str",
                        description="Name of the new folder to create inside the parent directory.",
                        required=True,
                    ),
                ),
            ),
            ToolSpec(
                name="copy_result",
                description="Copies a file from search results to a specified destination directory.",
                level=Level.CONTROLLED,
                handler=self.copy_result,
                agent=self.name,
                phrases=(
                    "copy result {n} to {to}",
                ),
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result file to copy.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                    ParamSpec(
                        name="to",
                        type="str",
                        description="Destination folder alias or absolute directory path.",
                        required=True,
                    ),
                ),
            ),
            ToolSpec(
                name="move_result",
                description="Moves a file from search results to a specified destination directory.",
                level=Level.CRITICAL,
                handler=self.move_result,
                agent=self.name,
                phrases=(
                    "move result {n} to {to}",
                ),
                describe=self._describe_move,
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result file to move.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                    ParamSpec(
                        name="to",
                        type="str",
                        description="Destination folder alias or absolute directory path.",
                        required=True,
                    ),
                ),
            ),
            ToolSpec(
                name="rename_result",
                description="Renames a file from search results to a new name in its current directory.",
                level=Level.CRITICAL,
                handler=self.rename_result,
                agent=self.name,
                phrases=(
                    "rename result {n} to {new_name}",
                ),
                describe=self._describe_rename,
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result file to rename.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                    ParamSpec(
                        name="new_name",
                        type="str",
                        description="New name for the file, with or without preserving extension.",
                        required=True,
                    ),
                ),
            ),
            ToolSpec(
                name="delete_result",
                description="Moves a search result file to LOCA's trash folder for safe recoverable deletion.",
                level=Level.CRITICAL,
                handler=self.delete_result,
                agent=self.name,
                phrases=(
                    "delete result {n}",
                    "remove result {n}",
                ),
                describe=self._describe_delete,
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the search result file to move to trash.",
                        required=True,
                        minimum=1,
                        maximum=100,
                    ),
                ),
            ),
            ToolSpec(
                name="list_trash",
                description="Lists all recoverable files currently stored in LOCA's trash folders.",
                level=Level.SAFE,
                handler=self.list_trash,
                agent=self.name,
                phrases=(
                    "show trash",
                    "list trash",
                    "show the trash",
                ),
                params=(),
            ),
            ToolSpec(
                name="restore_trash_item",
                description="Restores a file from LOCA's trash folder back to its original location or a new folder.",
                level=Level.CONTROLLED,
                handler=self.restore_trash_item,
                agent=self.name,
                phrases=(
                    "restore item {n}",
                    "restore trash item {n}",
                ),
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="The 1-based index number of the trash item to restore from the last trash listing.",
                        required=True,
                        minimum=1,
                        maximum=1000,
                    ),
                    ParamSpec(
                        name="to",
                        type="str",
                        description="Optional destination folder alias or directory path to restore the file into.",
                        required=False,
                        default=None,
                    ),
                ),
            ),
            ToolSpec(
                name="empty_trash",
                description="Permanently deletes one or all files from LOCA's trash folder, freeing disk space.",
                level=Level.CRITICAL,
                handler=self.empty_trash,
                agent=self.name,
                phrases=(
                    "empty trash",
                    "empty the trash",
                    "empty trash item {n}",
                    "permanently delete item {n}",
                ),
                describe=self._describe_empty,
                params=(
                    ParamSpec(
                        name="n",
                        type="int",
                        description="Optional 1-based index number of a single trash item to permanently remove.",
                        required=False,
                        default=0,
                        minimum=0,
                        maximum=1000,
                    ),
                ),
            ),
        )

    def find_files(
        self,
        where: str = "home",
        min_size_mb: float | None = None,
        max_size_mb: float | None = None,
        name_contains: str | None = None,
        extensions: str | None = None,
        modified_within_days: int | None = None,
        limit: int = 20,
        sort: str = "size",
        time_limit_seconds: int = 20,
        include_dev_folders: str = "no",
    ) -> Result:
        """Searches for files under a specified folder applying size, name, extension, and date filters."""
        try:
            root_path = file_search.normalize_where(where)
        except ValueError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to resolve search folder: {e}")

        # If a size filter is given and sort was not explicitly changed from default, keep size
        effective_sort = sort or ("size" if (min_size_mb is not None or max_size_mb is not None) else "size")

        filters = {
            "min_size_mb": min_size_mb,
            "max_size_mb": max_size_mb,
            "name_contains": name_contains,
            "extensions": extensions,
            "modified_within_days": modified_within_days,
        }

        include_dev = (
            str(include_dev_folders).strip().lower() == "yes"
            if isinstance(include_dev_folders, str)
            else bool(include_dev_folders)
        )

        excluded = None
        dev_dirs = None
        if self.settings and hasattr(self.settings, "files") and self.settings.files:
            excluded = self.settings.files.excluded_dirs
            dev_dirs = getattr(self.settings.files, "dev_folders", None)

        try:
            scan_res = self.scanner(
                root=root_path,
                filters=filters,
                limit=limit,
                sort=effective_sort,
                time_cap=float(time_limit_seconds),
                stop_flag=self.stop_flag,
                excluded_dirs=excluded,
                include_dev_folders=include_dev,
                dev_folders=dev_dirs,
            )
        except TypeError:
            scan_res = self.scanner(
                root=root_path,
                filters=filters,
                limit=limit,
                sort=effective_sort,
                time_cap=float(time_limit_seconds),
                stop_flag=self.stop_flag,
                excluded_dirs=excluded,
            )
        except ValueError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"File scan failed: {e}")

        # Update in-memory results list
        new_results: list[LastResultEntry] = []
        for m in scan_res.matches:
            mp = Path(m.path)
            try:
                st = mp.stat()
                mtime_ns = getattr(st, "st_mtime_ns", int(m.mtime * 1e9))
                size = st.st_size
            except OSError:
                mtime_ns = int(m.mtime * 1e9)
                size = m.size
            new_results.append(
                LastResultEntry(path=mp, size=size, mtime_ns=mtime_ns, is_dir=False)
            )
        self._last_results = new_results
        self._last_where = root_path

        is_incomplete = scan_res.status in ("time_capped", "entry_capped", "stopped")
        elapsed = getattr(scan_res, "elapsed_seconds", 0.0)
        n_secs = int(round(elapsed)) if elapsed >= 1.0 else int(time_limit_seconds)
        incomplete_banner = (
            f"INCOMPLETE RESULT: stopped after {n_secs} seconds. "
            f"Scanned {scan_res.entries_seen:,} entries; larger files may exist in places not reached. "
            f"Narrow the search or raise time_limit_seconds."
        )
        complete_line = f"Complete: scanned {scan_res.entries_seen:,} entries in {elapsed:.1f} s."
        dev_skipped = getattr(scan_res, "dev_folders_skipped", 0)
        dev_skipped_line = (
            f"Skipped {dev_skipped} developer folders (set include_dev_folders=yes to include them)."
            if dev_skipped > 0
            else None
        )

        if not scan_res.matches:
            lines = []
            if is_incomplete:
                lines.append(incomplete_banner)
            lines.append("No matching files found.")
            if is_incomplete:
                lines.append(incomplete_banner)
            else:
                lines.append(complete_line)
            if dev_skipped_line:
                lines.append(dev_skipped_line)
            return Result(ok=True, message="\n".join(lines))

        lines = []
        if is_incomplete:
            lines.append(incomplete_banner)

        for i, m in enumerate(scan_res.matches, start=1):
            size_str = _format_size(m.size)
            date_str = datetime.fromtimestamp(m.mtime).strftime("%Y-%m-%d")
            lines.append(f"{i}. {size_str}  {date_str}  {m.path}")

        match_count = len(scan_res.matches)
        total_count = getattr(scan_res, "total_matches", 0) or match_count
        lines.append(f"Showing {match_count} of {total_count} matches.")

        if is_incomplete:
            lines.append(incomplete_banner)
        else:
            lines.append(complete_line)

        if dev_skipped_line:
            lines.append(dev_skipped_line)

        lines.append("Say 'show result N in folder' or 'open result N'.")

        return Result(ok=True, message="\n".join(lines))

    def file_info(self, path: str) -> Result:
        """Inspects and returns metadata for an existing file or directory."""
        if not path or not isinstance(path, str):
            return Result(ok=False, message="File path cannot be empty.")

        trimmed = path.strip()
        p = Path(trimmed)
        if not p.is_absolute():
            return Result(ok=False, message=f"Path must be an absolute path: '{trimmed}'.")

        if not p.exists():
            return Result(ok=False, message=f"Path does not exist: '{trimmed}'.")

        try:
            st = p.stat(follow_symlinks=False)
            is_dir = p.is_dir()
            ftype = "folder" if is_dir else "file"
            size_bytes = st.st_size if not is_dir else 0
            size_str = _format_size(size_bytes) if not is_dir else "-"
            mtime_str = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            ctime_str = datetime.fromtimestamp(st.st_ctime).strftime("%Y-%m-%d %H:%M:%S")
            parent_str = str(p.parent)

            msg = (
                f"Path: {p}\n"
                f"Type: {ftype}\n"
                f"Size: {size_bytes:,} bytes ({size_str})\n"
                f"Modified: {mtime_str}\n"
                f"Created: {ctime_str}\n"
                f"Parent: {parent_str}"
            )
            return Result(ok=True, message=msg)
        except Exception as e:
            return Result(ok=False, message=f"Failed to read file info for '{trimmed}': {e}")

    def list_folder(self, path: str, limit: int = 30, show: str = "all") -> Result:
        """Lists the immediate directory contents with types and sizes, folders first."""
        if not path or not isinstance(path, str):
            return Result(ok=False, message="Folder path cannot be empty.")

        trimmed = path.strip()
        p = Path(trimmed)
        if not p.is_absolute():
            return Result(ok=False, message=f"Path must be an absolute path: '{trimmed}'.")

        if not p.exists():
            return Result(ok=False, message=f"Folder not found: '{trimmed}'.")
        if not p.is_dir():
            return Result(ok=False, message=f"Path is not a folder: '{trimmed}'.")

        folders: list[str] = []
        files: list[tuple[str, int]] = []

        try:
            with os.scandir(p) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(entry.name)
                        else:
                            files.append((entry.name, st.st_size))
                    except (PermissionError, OSError):
                        continue
        except (PermissionError, OSError) as e:
            return Result(ok=False, message=f"Cannot read folder '{trimmed}': {e}")
        except Exception as e:
            return Result(ok=False, message=f"Error reading folder '{trimmed}': {e}")

        show_mode = show.lower().strip() if isinstance(show, str) else "all"
        if show_mode not in ("all", "files", "folders"):
            show_mode = "all"

        folders.sort(key=str.lower)
        files.sort(key=lambda x: x[0].lower())

        all_items: list[str] = []
        if show_mode in ("all", "folders"):
            for folder_name in folders:
                all_items.append(f"[DIR]  {folder_name}")
        if show_mode in ("all", "files"):
            for file_name, file_size in files:
                all_items.append(f"[FILE] {file_name} ({_format_size(file_size)})")

        total_count = len(all_items)
        shown_items = all_items[:limit]

        # Update in-memory last results with shown entries (files and folders)
        ordered_entries: list[LastResultEntry] = []
        if show_mode in ("all", "folders"):
            for folder_name in folders:
                folder_path = p / folder_name
                try:
                    st = folder_path.stat(follow_symlinks=False)
                    mtime_ns = getattr(st, "st_mtime_ns", 0)
                except OSError:
                    mtime_ns = 0
                ordered_entries.append(
                    LastResultEntry(path=folder_path, size=0, mtime_ns=mtime_ns, is_dir=True)
                )
        if show_mode in ("all", "files"):
            for file_name, file_size in files:
                file_path = p / file_name
                try:
                    st = file_path.stat(follow_symlinks=False)
                    mtime_ns = getattr(st, "st_mtime_ns", 0)
                except OSError:
                    mtime_ns = 0
                ordered_entries.append(
                    LastResultEntry(path=file_path, size=file_size, mtime_ns=mtime_ns, is_dir=False)
                )

        self._last_results = ordered_entries[:limit]
        self._last_where = p

        kind_label = "items" if show_mode == "all" else ("files" if show_mode == "files" else "folders")
        kind_noun = "item" if show_mode == "all" else ("file" if show_mode == "files" else "folder")

        lines = [f"Contents of {p} ({len(shown_items)} of {total_count} {kind_label}):"]
        lines.extend(shown_items)
        if len(shown_items) < total_count:
            lines.append(f"... and {total_count - len(shown_items)} more {kind_noun}(s).")

        return Result(ok=True, message="\n".join(lines))

    def _validate_result_index(self, n: int) -> tuple[bool, str, str]:
        """Validates index n against last results, returning (ok, path, error_msg)."""
        if not self._last_results:
            return False, "", "No search results available. Run a file search first."

        if n < 1 or n > len(self._last_results):
            return (
                False,
                "",
                f"Result index {n} is out of range. Last search had {len(self._last_results)} results.",
            )

        target_entry = self._last_results[n - 1]
        target_path = str(target_entry.path if isinstance(target_entry, LastResultEntry) else target_entry)

        # Re-validate target path: must exist, be absolute fixed drive, no forbidden characters
        try:
            p = Path(target_path)
            if not p.exists():
                return False, target_path, f"Cannot access result {n}: file no longer exists at '{target_path}'."
            if not p.is_absolute():
                return False, target_path, f"Result {n} path is not absolute: '{target_path}'."
            # Forbidden character check
            if any(ch in target_path for ch in '"<>|*?'):
                return False, target_path, f"Result {n} path contains forbidden characters: '{target_path}'."
            for ch in target_path:
                if ord(ch) < 32 or ord(ch) == 127:
                    return False, target_path, f"Result {n} path contains control characters: '{target_path}'."
        except Exception as e:
            return False, target_path, f"Failed to re-validate result {n} path: {e}"

        return True, target_path, ""

    def reveal_result(self, n: int) -> Result:
        """Reveals search result number n in Windows File Explorer with the item selected."""
        ok, target_path, err_msg = self._validate_result_index(n)
        if not ok:
            return Result(ok=False, message=err_msg)

        p = Path(target_path)
        try:
            self.launcher_reveal(target_path)
            return Result(
                ok=True,
                message=f"Showing '{p.name}' (result {n}) in its folder (needs verification on your device).",
                needs_device_check=True,
            )
        except launcher.LaunchError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to reveal result {n}: {e}")

    def open_result(self, n: int) -> Result:
        """Opens search result number n with its default application through explorer.exe."""
        ok, target_path, err_msg = self._validate_result_index(n)
        if not ok:
            return Result(ok=False, message=err_msg)

        p = Path(target_path)
        ext = p.suffix.lstrip(".").lower()

        # Hard-coded deny list check (always wins over settings)
        if ext in HARDCODED_DENY_EXTENSIONS:
            return Result(
                ok=False,
                message=f"Cannot open '{p.name}': executable and script files (.{ext}) are permanently blocked for safety.",
            )

        # Settings whitelist check
        allowed_extensions: set[str] = set()
        if self.settings and hasattr(self.settings, "files") and self.settings.files:
            allowed_extensions = {
                e.lower().lstrip(".") for e in self.settings.files.open_allowed_extensions
            }

        if ext not in allowed_extensions:
            return Result(
                ok=False,
                message=f"Cannot open '{p.name}': file type '.{ext}' is not in allowed extensions.",
            )

        try:
            self.launcher_open(target_path)
            return Result(
                ok=True,
                message=f"Opening '{p.name}' (result {n}) with its default application (needs verification on your device).",
                needs_device_check=True,
            )
        except launcher.LaunchError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to open result {n}: {e}")

    def _get_source_result(
        self,
        n: Any,
        op_name: str = "copied, moved or renamed",
    ) -> tuple[LastResultEntry | None, Result | None]:
        """Validates index n and disk state, returning (entry, None) or (None, error_result)."""
        if not self._last_results:
            return None, Result(ok=False, message="No search results available. Run find_files first.")
        try:
            n_int = int(n)
        except (ValueError, TypeError):
            return None, Result(ok=False, message=f"Result index must be an integer, got {n!r}.")

        if n_int < 1 or n_int > len(self._last_results):
            return None, Result(
                ok=False,
                message=f"Result index {n_int} is out of range. Last search had {len(self._last_results)} results.",
            )

        raw_entry = self._last_results[n_int - 1]
        if isinstance(raw_entry, LastResultEntry):
            entry = raw_entry
        else:
            p = Path(str(raw_entry))
            st = p.stat() if p.exists() else None
            entry = LastResultEntry(
                path=p,
                size=st.st_size if st else 0,
                mtime_ns=getattr(st, "st_mtime_ns", 0) if st else 0,
                is_dir=p.is_dir() if p.exists() else False,
            )

        if entry.is_dir:
            return None, Result(ok=False, message=f"Only files can be {op_name}.")

        if not entry.path.exists():
            return None, Result(ok=False, message="That file changed since the search. Run the search again.")

        try:
            st = entry.path.stat(follow_symlinks=False)
        except (PermissionError, OSError):
            return None, Result(ok=False, message="That file changed since the search. Run the search again.")

        if stat.S_ISDIR(st.st_mode):
            return None, Result(ok=False, message=f"Only files can be {op_name}.")

        if st.st_size != entry.size or getattr(st, "st_mtime_ns", 0) != entry.mtime_ns:
            return None, Result(ok=False, message="That file changed since the search. Run the search again.")

        return entry, None

    def _describe_delete(self, args: dict[str, Any]) -> str | None:
        """Describes a delete_result operation for confirmation prompts without modifying state."""
        try:
            n_raw = args.get("n")
            if n_raw is None:
                return None
            n = int(n_raw)
            if not self._last_results or n < 1 or n > len(self._last_results):
                return None
            raw_entry = self._last_results[n - 1]
            if isinstance(raw_entry, LastResultEntry):
                entry = raw_entry
            else:
                p = Path(str(raw_entry))
                st = p.stat() if p.exists() else None
                entry = LastResultEntry(
                    path=p,
                    size=st.st_size if st else 0,
                    mtime_ns=getattr(st, "st_mtime_ns", 0) if st else 0,
                    is_dir=p.is_dir() if p.exists() else False,
                )
            if entry.is_dir:
                return None
            size_str = _format_size(entry.size)
            folder = str(entry.path.parent)
            return f"Move '{entry.path.name}' ({size_str}) from {folder} to LOCA's trash. You can restore it until the trash is emptied."
        except Exception:
            return None

    def _describe_empty(self, args: dict[str, Any]) -> str | None:
        """Describes an empty_trash operation for confirmation prompts without modifying state."""
        try:
            n_raw = args.get("n")
            if n_raw is not None and str(n_raw).strip() and str(n_raw).strip() != "0":
                n = int(n_raw)
                if not self._last_trash_items:
                    return "Item numbers come from 'show trash'. Run it first."
                if not (1 <= n <= len(self._last_trash_items)):
                    return None
                item = self._last_trash_items[n - 1]
                size_str = _format_size(item.size)
                return f"PERMANENTLY delete '{item.name}' ({size_str}) from LOCA's trash. This cannot be undone."
            else:
                live_items = self.trash_manager.list_items()
                if not live_items:
                    return "LOCA's trash is empty. Nothing will be deleted."
                count = len(live_items)
                total_size = sum(it.size for it in live_items)
                size_str = _format_size(total_size)
                return f"PERMANENTLY delete ALL {count} items ({size_str}) from LOCA's trash. This cannot be undone."
        except Exception:
            return None

    def _describe_move(self, args: dict[str, Any]) -> str | None:
        """Describes a move_result operation for confirmation prompts without modifying state."""
        try:
            n_raw = args.get("n")
            if n_raw is None:
                return None
            n = int(n_raw)
            if not self._last_results or n < 1 or n > len(self._last_results):
                return None
            raw_entry = self._last_results[n - 1]
            if isinstance(raw_entry, LastResultEntry):
                entry = raw_entry
            else:
                p = Path(str(raw_entry))
                st = p.stat() if p.exists() else None
                entry = LastResultEntry(
                    path=p,
                    size=st.st_size if st else 0,
                    mtime_ns=getattr(st, "st_mtime_ns", 0) if st else 0,
                    is_dir=p.is_dir() if p.exists() else False,
                )
            if entry.is_dir:
                return None
            to_raw = args.get("to")
            if not to_raw or not isinstance(to_raw, str):
                return None
            try:
                dest = file_ops.resolve_folder(to_raw, relative_base=entry.path.parent)
            except Exception:
                dest = to_raw
            return f"Move '{entry.path.name}' ({_format_size(entry.size)}) from {entry.path.parent} to {dest}."
        except Exception:
            return None

    def _describe_rename(self, args: dict[str, Any]) -> str | None:
        """Describes a rename_result operation for confirmation prompts without modifying state."""
        try:
            n_raw = args.get("n")
            if n_raw is None:
                return None
            n = int(n_raw)
            if not self._last_results or n < 1 or n > len(self._last_results):
                return None
            raw_entry = self._last_results[n - 1]
            if isinstance(raw_entry, LastResultEntry):
                entry = raw_entry
            else:
                p = Path(str(raw_entry))
                st = p.stat() if p.exists() else None
                entry = LastResultEntry(
                    path=p,
                    size=st.st_size if st else 0,
                    mtime_ns=getattr(st, "st_mtime_ns", 0) if st else 0,
                    is_dir=p.is_dir() if p.exists() else False,
                )
            if entry.is_dir:
                return None
            new_name_raw = args.get("new_name")
            if not new_name_raw or not isinstance(new_name_raw, str):
                return None
            clean = new_name_raw.strip()
            if not Path(clean).suffix and entry.path.suffix:
                clean = f"{clean}{entry.path.suffix}"
            return f"Rename '{entry.path.name}' to '{clean}' in {entry.path.parent}."
        except Exception:
            return None

    def create_folder(self, where: str, name: str) -> Result:
        """Creates a new empty folder at the specified parent directory."""
        try:
            prot = self.settings.files.protected_paths if (self.settings and self.settings.files) else ()
            resolved_where = file_ops.resolve_folder(where, relative_base=self._last_where)
            target = file_ops.create_folder(resolved_where, name, protected_paths=prot)
            return Result(
                ok=True,
                message=f"Created folder '{name}' in {resolved_where} (needs verification on your device).",
                needs_device_check=True,
            )
        except file_ops.FileOpError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to create folder: {e}")

    def copy_result(self, n: int, to: str) -> Result:
        """Copies search result number n to the specified destination directory."""
        entry, err = self._get_source_result(n)
        if err is not None:
            return err
        assert entry is not None
        try:
            prot = self.settings.files.protected_paths if (self.settings and self.settings.files) else ()
            resolved_to = file_ops.resolve_folder(to, relative_base=entry.path.parent)
            dst, size, elapsed = file_ops.copy(
                entry.path,
                resolved_to,
                stop_flag=self.stop_flag,
                protected_paths=prot,
            )
            return Result(
                ok=True,
                message=f"Copied '{entry.path.name}' ({_format_size(size)}) to {resolved_to} in {elapsed:.1f} s (needs verification on your device).",
                needs_device_check=True,
            )
        except file_ops.FileOpError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to copy file: {e}")

    def move_result(self, n: int, to: str) -> Result:
        """Moves search result number n to the specified destination directory."""
        entry, err = self._get_source_result(n)
        if err is not None:
            return err
        assert entry is not None
        try:
            prot = self.settings.files.protected_paths if (self.settings and self.settings.files) else ()
            resolved_to = file_ops.resolve_folder(to, relative_base=entry.path.parent)
            dst, size = file_ops.move(
                entry.path,
                resolved_to,
                stop_flag=self.stop_flag,
                protected_paths=prot,
            )
            # Update last results in-place
            n_int = int(n)
            st = dst.stat()
            self._last_results[n_int - 1] = LastResultEntry(
                path=dst,
                size=size,
                mtime_ns=getattr(st, "st_mtime_ns", 0),
                is_dir=False,
            )
            return Result(
                ok=True,
                message=f"Moved '{entry.path.name}' to {resolved_to} (needs verification on your device).",
                needs_device_check=True,
            )
        except file_ops.FileOpError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to move file: {e}")

    def rename_result(self, n: int, new_name: str) -> Result:
        """Renames search result number n in its current directory."""
        entry, err = self._get_source_result(n)
        if err is not None:
            return err
        assert entry is not None
        try:
            prot = self.settings.files.protected_paths if (self.settings and self.settings.files) else ()
            dst = file_ops.rename(
                entry.path,
                new_name,
                protected_paths=prot,
            )
            # Update last results in-place
            n_int = int(n)
            st = dst.stat()
            self._last_results[n_int - 1] = LastResultEntry(
                path=dst,
                size=st.st_size,
                mtime_ns=getattr(st, "st_mtime_ns", 0),
                is_dir=False,
            )
            return Result(
                ok=True,
                message=f"Renamed to '{dst.name}' (needs verification on your device).",
                needs_device_check=True,
            )
        except file_ops.FileOpError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to rename file: {e}")

    def delete_result(self, n: int) -> Result:
        """Moves search result number n to LOCA's trash folder."""
        entry, err = self._get_source_result(n, op_name="deleted. Folders cannot be deleted")
        if err is not None:
            return err
        assert entry is not None
        from loca.agents.trash import TrashError
        try:
            trash_item, msg = self.trash_manager.delete(entry)
            n_int = int(n)
            self._last_results[n_int - 1] = LastResultEntry(
                path=trash_item.trash_root / trash_item.trash_name,
                size=trash_item.size,
                mtime_ns=trash_item.mtime_ns,
                is_dir=False,
            )
            self._last_trash_items = self.trash_manager.list_items()
            return Result(ok=True, message=msg, needs_device_check=True)
        except (TrashError, file_ops.FileOpError) as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to move file to trash: {e}")

    def list_trash(self) -> Result:
        """Lists all files currently stored across LOCA's trash folders."""
        from loca.agents.trash import TrashError
        try:
            items = self.trash_manager.list_items()
            self._last_trash_items = items
            drive = os.environ.get("SystemDrive", "C:")
            if not drive.endswith("\\"):
                drive = f"{drive}\\"
            free_gb = shutil.disk_usage(drive).free / (1024 ** 3)

            if not items:
                return Result(
                    ok=True,
                    message=f"Trash is empty. Total: 0 items (0 B). Free space on {drive}: {free_gb:.2f} GB free.",
                )

            lines = []
            total_bytes = 0
            for idx, item in enumerate(items, start=1):
                size_str = _format_size(item.size)
                total_bytes += item.size
                if item.status == "orphan":
                    lines.append(f"{idx}. {item.trash_name}  {size_str}  unknown origin  in {item.trash_root}")
                else:
                    orig_parent = str(Path(item.original_path).parent)
                    lines.append(f"{idx}. {item.name}  {size_str}  deleted {item.deleted_at}  from {orig_parent}")

            lines.append(
                f"Total: {len(items)} item{'s' if len(items) != 1 else ''} ({_format_size(total_bytes)}). Free space on {drive}: {free_gb:.2f} GB."
            )
            return Result(ok=True, message="\n".join(lines))
        except TrashError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to list trash: {e}")

    def restore_trash_item(self, n: int, to: str | None = None) -> Result:
        """Restores a file from trash back to its original location or specified destination."""
        if not self._last_trash_items:
            return Result(ok=False, message="Run 'show trash' first.")

        try:
            n_int = int(n)
        except (ValueError, TypeError):
            return Result(ok=False, message=f"Invalid trash item number '{n}'.")

        if not (1 <= n_int <= len(self._last_trash_items)):
            return Result(
                ok=False,
                message=f"Invalid trash item number {n_int}. Say 'show trash' to see available items.",
            )

        item = self._last_trash_items[n_int - 1]
        from loca.agents.trash import TrashError
        try:
            msg = self.trash_manager.restore(item, to=to)
            self._last_trash_items = [it for it in self._last_trash_items if it.id != item.id]

            dest_folder = file_ops.resolve_folder(to) if to and str(to).strip() else Path(item.original_path).parent
            dest_file = dest_folder / Path(item.original_path).name
            for i, lr in enumerate(self._last_results):
                if isinstance(lr, LastResultEntry) and lr.path == (item.trash_root / item.trash_name):
                    self._last_results[i] = LastResultEntry(
                        path=dest_file,
                        size=item.size,
                        mtime_ns=item.mtime_ns,
                        is_dir=False,
                    )

            return Result(ok=True, message=msg, needs_device_check=True)
        except (TrashError, file_ops.FileOpError) as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to restore file: {e}")

    def empty_trash(self, n: int = 0) -> Result:
        """Permanently deletes one or all files from LOCA's trash folders."""
        target_item = None
        if n is not None and int(n) > 0:
            if not self._last_trash_items:
                return Result(ok=False, message="Run 'show trash' first.")
            idx = int(n)
            if not (1 <= idx <= len(self._last_trash_items)):
                return Result(
                    ok=False,
                    message=f"Invalid trash item number {idx}. Say 'show trash' to see available items.",
                )
            target_item = self._last_trash_items[idx - 1]
        else:
            live_items = self.trash_manager.list_items()
            if not live_items:
                return Result(ok=True, message="The trash is already empty.")

        from loca.agents.trash import TrashError
        try:
            deleted_count, freed_bytes, failed_files = self.trash_manager.empty(
                item=target_item,
                stop_flag=self.stop_flag,
            )
            if target_item is not None:
                self._last_trash_items = [it for it in self._last_trash_items if it.id != target_item.id]
                msg = f"Permanently deleted '{target_item.name}' ({_format_size(target_item.size)}) from trash. Freed {_format_size(freed_bytes)}."
            else:
                self._last_trash_items = self.trash_manager.list_items()
                if failed_files:
                    msg = (
                        f"Emptied trash: permanently deleted {deleted_count} file{'s' if deleted_count != 1 else ''}. "
                        f"Freed {_format_size(freed_bytes)}. {len(failed_files)} file{'s' if len(failed_files) != 1 else ''} could not be removed."
                    )
                else:
                    msg = f"Emptied trash: permanently deleted {deleted_count} file{'s' if deleted_count != 1 else ''}. Freed {_format_size(freed_bytes)}."
            return Result(ok=True, message=msg)
        except (TrashError, file_ops.FileOpError) as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            return Result(ok=False, message=f"Failed to empty trash: {e}")
