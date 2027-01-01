"""Safe file deletion via LOCA's own per-drive trash with manifest-based recovery.

Prompt 7D: Soft delete (move into per-drive trash with atomic manifest tracking),
listing, restoration, and explicit permanent emptying.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import secrets
import shutil
from typing import Any, Sequence

from loca.agents.file_ops import (
    FileOpError,
    check_protected_path,
    format_size,
    is_subpath,
    resolve_folder,
)

_GLOBAL_TRASH_OVERRIDE: Path | None = None


def set_trash_override(root: Path | None) -> None:
    """Sets a global trash root override for test isolation."""
    global _GLOBAL_TRASH_OVERRIDE
    _GLOBAL_TRASH_OVERRIDE = root.resolve() if root is not None else None


def get_trash_override() -> Path | None:
    """Returns the current global trash root override, if any."""
    return _GLOBAL_TRASH_OVERRIDE


class TrashError(Exception):
    """Raised for any failure or safety refusal during trash operations."""
    pass


@dataclass(frozen=True)
class TrashItem:
    """Represents an item stored in or found within a LOCA trash folder."""
    id: str
    original_path: str
    trash_name: str
    size: int
    mtime_ns: int
    deleted_at: str
    status: str  # "moving", "stored", "orphan"
    trash_root: Path

    @property
    def name(self) -> str:
        if self.original_path:
            return Path(self.original_path).name
        if "__" in self.trash_name:
            return self.trash_name.split("__", 1)[1]
        return self.trash_name


def trash_root_for(
    path: str | Path,
    user_profile: str | Path | None = None,
    trash_root_override: Path | None = None,
) -> Path:
    """Returns the trash folder location for the drive containing path.

    System drive uses the user profile: <profile>/LOCA-Trash.
    Other fixed drives use: <drive>:/LOCA-Trash.
    """
    if trash_root_override is not None:
        return trash_root_override.resolve()
    if _GLOBAL_TRASH_OVERRIDE is not None:
        return _GLOBAL_TRASH_OVERRIDE.resolve()

    p = Path(path).resolve()
    drive = p.drive.upper() if p.drive else "C:"
    sys_drive = os.environ.get("SystemDrive", "C:").upper()

    if drive.rstrip("\\") == sys_drive.rstrip("\\"):
        prof_str = str(user_profile) if user_profile is not None else os.environ.get("USERPROFILE", "")
        if not prof_str:
            prof_str = str(Path.home())
        return (Path(prof_str).resolve() / "LOCA-Trash").resolve()
    return Path(f"{drive}\\LOCA-Trash").resolve()


class TrashManager:
    """Manages LOCA's per-drive soft-delete trash folders and manifests."""

    def __init__(
        self,
        trash_root_override: Path | None = None,
        user_profile: str | Path | None = None,
    ) -> None:
        self.trash_root_override = trash_root_override.resolve() if trash_root_override is not None else None
        self.user_profile = user_profile

    def get_trash_root(self, path: str | Path) -> Path:
        """Determines the appropriate trash root for a file path."""
        return trash_root_for(
            path,
            user_profile=self.user_profile,
            trash_root_override=self.trash_root_override,
        )

    def get_all_trash_roots(self) -> list[Path]:
        """Discovers all possible trash folder roots across fixed drives."""
        if self.trash_root_override is not None:
            return [self.trash_root_override]
        if _GLOBAL_TRASH_OVERRIDE is not None:
            return [_GLOBAL_TRASH_OVERRIDE]

        roots: list[Path] = []
        # System drive / user profile trash
        prof_trash = trash_root_for("C:\\", user_profile=self.user_profile)
        roots.append(prof_trash)

        # Other fixed drives
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            if os.path.exists(drive):
                root = Path(f"{letter}:\\LOCA-Trash").resolve()
                if root != prof_trash and root not in roots:
                    roots.append(root)

        return roots

    def read_manifest(self, trash_root: Path) -> list[dict[str, Any]]:
        """Reads the trash manifest atomically, preserving corrupt manifests."""
        manifest_file = trash_root / "manifest.json"
        if not manifest_file.exists():
            return []

        try:
            content = manifest_file.read_text(encoding="utf-8")
            if not content.strip():
                return []
            data = json.loads(content)
            if not isinstance(data, list):
                raise ValueError("Manifest data is not a list")
            return data
        except Exception:
            # Corrupt manifest: rename to manifest.corrupt-<timestamp>.json and start fresh
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            corrupt_file = trash_root / f"manifest.corrupt-{ts}.json"
            try:
                os.replace(manifest_file, corrupt_file)
            except OSError:
                pass
            return []

    def write_manifest_atomic(self, trash_root: Path, items: list[dict[str, Any]]) -> None:
        """Atomically writes the manifest to prevent partial writes on crash."""
        trash_root.mkdir(parents=True, exist_ok=True)
        manifest_file = trash_root / "manifest.json"
        tmp_file = trash_root / "manifest.json.tmp"
        tmp_file.write_text(json.dumps(items, indent=2), encoding="utf-8")
        os.replace(tmp_file, manifest_file)

    def delete(self, source_entry: Any) -> tuple[TrashItem, str]:
        """Safely moves a source file into LOCA's per-drive trash.

        Validations:
        - Stale detection (file must exist and match stored size and mtime_ns)
        - Files only (folders refused)
        - Protected locations check
        - Rejects hidden/system attributes
        - Rejects reparse points, symlinks, junctions
        - Checks full trash path length <= 240
        """
        source_path = Path(source_entry.path).resolve()
        if not source_path.exists():
            raise TrashError("That file changed since the search. Run the search again.")

        try:
            st = source_path.stat(follow_symlinks=False)
        except (PermissionError, OSError) as e:
            raise TrashError(f"Cannot access source file '{source_path.name}': {e}")

        # Folders refused
        if getattr(source_entry, "is_dir", False) or source_path.is_dir():
            raise TrashError("Only files can be deleted. Folders cannot be deleted.")

        # Stale check
        if st.st_size != getattr(source_entry, "size", -1) or getattr(st, "st_mtime_ns", 0) != getattr(source_entry, "mtime_ns", -1):
            raise TrashError("That file changed since the search. Run the search again.")

        # Protected locations check
        try:
            check_protected_path(source_path)
        except FileOpError as e:
            raise TrashError(str(e))

        # Hidden or system attribute check
        attrs = getattr(st, "st_file_attributes", 0)
        if (attrs & 0x02) or (attrs & 0x04):
            raise TrashError(f"Hidden and system files cannot be deleted: '{source_path.name}'")

        # Reparse point check
        if source_path.is_symlink() or (attrs & 0x400):
            raise TrashError(f"Symlinks and junctions cannot be deleted: '{source_path.name}'")

        # Length check
        if len(str(source_path)) > 240:
            raise TrashError(f"Path exceeds 240 characters: '{source_path}'")

        # Resolve trash root
        trash_root = self.get_trash_root(source_path)
        try:
            trash_root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise TrashError(f"Cannot create trash folder '{trash_root}': {e}")

        item_id = secrets.token_hex(4)
        trash_name = f"{item_id}__{source_path.name}"
        trash_path = trash_root / trash_name

        if len(str(trash_path)) > 240:
            raise TrashError(
                f"Trash path exceeds 240 characters ({len(str(trash_path))} chars): '{trash_path}'. "
                "Move or rename the file to a shorter name first."
            )

        # Manifest entry with status 'moving' FIRST
        items = self.read_manifest(trash_root)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        manifest_entry = {
            "id": item_id,
            "original_path": str(source_path),
            "trash_name": trash_name,
            "size": st.st_size,
            "mtime_ns": getattr(st, "st_mtime_ns", 0),
            "deleted_at": now_str,
            "status": "moving",
        }
        items.append(manifest_entry)
        self.write_manifest_atomic(trash_root, items)

        # Atomic os.replace into trash
        try:
            os.replace(source_path, trash_path)
        except Exception as e:
            # Reconcile on failure
            if trash_path.exists():
                manifest_entry["status"] = "stored"
                self.write_manifest_atomic(trash_root, items)
            else:
                items = [it for it in items if it.get("id") != item_id]
                self.write_manifest_atomic(trash_root, items)
            raise TrashError(f"Failed to move '{source_path.name}' to trash: {e}")

        # Verification
        if not trash_path.exists() or trash_path.stat().st_size != manifest_entry["size"] or source_path.exists():
            if trash_path.exists():
                manifest_entry["status"] = "stored"
                self.write_manifest_atomic(trash_root, items)
            else:
                items = [it for it in items if it.get("id") != item_id]
                self.write_manifest_atomic(trash_root, items)
            raise TrashError(f"Failed to verify file move to trash for '{source_path.name}'.")

        # Update status to 'stored'
        manifest_entry["status"] = "stored"
        self.write_manifest_atomic(trash_root, items)

        trash_item = TrashItem(
            id=item_id,
            original_path=str(source_path),
            trash_name=trash_name,
            size=manifest_entry["size"],
            mtime_ns=manifest_entry["mtime_ns"],
            deleted_at=now_str,
            status="stored",
            trash_root=trash_root,
        )
        msg = (
            f"Moved '{source_path.name}' ({format_size(manifest_entry['size'])}) to LOCA's trash. "
            "Say 'show trash' to restore it. (needs verification on your device)"
        )
        return trash_item, msg

    def list_items(self) -> list[TrashItem]:
        """Reads all trash manifests, repairs 'moving' entries, and gathers items."""
        result_items: list[TrashItem] = []
        roots = self.get_all_trash_roots()

        for trash_root in roots:
            if not trash_root.exists() or not trash_root.is_dir():
                continue

            items = self.read_manifest(trash_root)
            changed = False
            reconciled_items: list[dict[str, Any]] = []

            for entry in items:
                status = entry.get("status", "stored")
                trash_path = trash_root / entry.get("trash_name", "")
                if status == "moving":
                    if trash_path.exists() and trash_path.is_file():
                        entry["status"] = "stored"
                        reconciled_items.append(entry)
                        changed = True
                    else:
                        changed = True
                else:
                    if trash_path.exists() and trash_path.is_file():
                        reconciled_items.append(entry)
                    else:
                        # File was deleted externally, prune entry
                        changed = True

            if changed:
                self.write_manifest_atomic(trash_root, reconciled_items)

            for entry in reconciled_items:
                result_items.append(
                    TrashItem(
                        id=entry["id"],
                        original_path=entry["original_path"],
                        trash_name=entry["trash_name"],
                        size=entry["size"],
                        mtime_ns=entry["mtime_ns"],
                        deleted_at=entry["deleted_at"],
                        status="stored",
                        trash_root=trash_root,
                    )
                )

            # Discover orphan files
            known_names = set(entry["trash_name"] for entry in reconciled_items)
            try:
                for entry_de in os.scandir(trash_root):
                    if entry_de.is_file(follow_symlinks=False):
                        fname = entry_de.name
                        if fname in ("manifest.json", "manifest.tmp", "manifest.json.tmp"):
                            continue
                        if fname.startswith("manifest.corrupt"):
                            continue
                        if fname not in known_names:
                            try:
                                ost = entry_de.stat(follow_symlinks=False)
                                result_items.append(
                                    TrashItem(
                                        id="",
                                        original_path="",
                                        trash_name=fname,
                                        size=ost.st_size,
                                        mtime_ns=getattr(ost, "st_mtime_ns", 0),
                                        deleted_at="unknown",
                                        status="orphan",
                                        trash_root=trash_root,
                                    )
                                )
                            except OSError:
                                pass
            except OSError:
                pass

        return result_items

    def restore(self, item: TrashItem, to: str | None = None) -> str:
        """Restores a file from trash back to its original location or destination."""
        if item.status == "orphan":
            raise TrashError(
                f"Cannot restore '{item.name}': file has unknown origin and no recorded original location."
            )

        trash_file = item.trash_root / item.trash_name
        if not trash_file.exists():
            raise TrashError(f"Trash file '{item.trash_name}' does not exist on disk.")

        if to and str(to).strip():
            try:
                dest_dir = resolve_folder(str(to).strip(), user_profile=self.user_profile)
                check_protected_path(dest_dir)
            except FileOpError as e:
                raise TrashError(str(e))
        else:
            orig_path = Path(item.original_path)
            dest_dir = orig_path.parent
            if not dest_dir.exists() or not dest_dir.is_dir():
                raise TrashError(
                    f"Original folder '{dest_dir}' no longer exists. Restore with 'to' specifying a destination folder."
                )
            try:
                check_protected_path(dest_dir)
            except FileOpError as e:
                raise TrashError(str(e))

        dest_file = dest_dir / Path(item.original_path).name
        if dest_file.exists():
            raise TrashError(
                f"A file named '{dest_file.name}' already exists in '{dest_dir}'. "
                "Specify a different destination folder to avoid overwriting."
            )

        # Restore via atomic os.replace
        try:
            os.replace(trash_file, dest_file)
        except OSError as e:
            raise TrashError(f"Failed to restore '{dest_file.name}': {e}")

        # Verification
        if not dest_file.exists() or dest_file.stat().st_size != item.size or trash_file.exists():
            raise TrashError(f"Failed to verify restored file '{dest_file.name}'.")

        # Update manifest
        items = self.read_manifest(item.trash_root)
        items = [it for it in items if it.get("id") != item.id]
        self.write_manifest_atomic(item.trash_root, items)

        return f"Restored '{dest_file.name}' to {dest_dir} (needs verification on your device)."

    def empty(
        self,
        item: TrashItem | None = None,
        stop_flag: Any = None,
    ) -> tuple[int, int, list[str]]:
        """Permanently deletes one or all files from LOCA trash folders.

        Returns:
            Tuple of (deleted_count, freed_bytes, failed_files).
        """
        if item is not None:
            # Delete single item
            if item.status == "orphan":
                raise TrashError(
                    f"Cannot permanently delete '{item.name}': orphan files are never touched by empty."
                )

            trash_file = item.trash_root / item.trash_name
            resolved_root = item.trash_root.resolve()
            resolved_file = trash_file.resolve()

            # Security assertion: path must be inside trash folder
            if resolved_file.parent != resolved_root or not is_subpath(resolved_file, resolved_root):
                raise TrashError(f"Security violation: path escapes trash folder: '{trash_file}'")

            if resolved_file.name != item.trash_name:
                raise TrashError(
                    f"Security violation: file name does not match manifest entry: '{resolved_file.name}'"
                )

            try:
                os.remove(resolved_file)
            except OSError as e:
                raise TrashError(f"Failed to permanently remove '{item.name}': {e}")

            if resolved_file.exists():
                raise TrashError(f"Verification failed: '{item.name}' was not removed.")

            # Update manifest
            items = self.read_manifest(item.trash_root)
            items = [it for it in items if it.get("id") != item.id]
            self.write_manifest_atomic(item.trash_root, items)

            return 1, item.size, []

        # Empty ALL stored items
        deleted_count = 0
        freed_bytes = 0
        failed_files: list[str] = []
        roots = self.get_all_trash_roots()

        for trash_root in roots:
            if not trash_root.exists() or not trash_root.is_dir():
                continue

            items = self.read_manifest(trash_root)
            for entry in list(items):
                if stop_flag is not None and getattr(stop_flag, "is_set", lambda: False)():
                    break

                if entry.get("status") != "stored":
                    continue

                trash_name = entry.get("trash_name", "")
                trash_file = (trash_root / trash_name).resolve()
                resolved_root = trash_root.resolve()

                # Security assertion: path must be strictly inside trash folder
                if trash_file.parent != resolved_root or not is_subpath(trash_file, resolved_root):
                    raise TrashError(f"Security violation: path escapes trash folder: '{trash_file}'")

                try:
                    if trash_file.exists():
                        os.remove(trash_file)
                    if not trash_file.exists():
                        deleted_count += 1
                        freed_bytes += entry.get("size", 0)
                        # Update manifest after each file
                        current_items = self.read_manifest(trash_root)
                        current_items = [it for it in current_items if it.get("id") != entry.get("id")]
                        self.write_manifest_atomic(trash_root, current_items)
                    else:
                        failed_files.append(trash_name)
                except OSError:
                    failed_files.append(trash_name)

        return deleted_count, freed_bytes, failed_files
