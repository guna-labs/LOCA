"""Change-tracking and backup tool for LOCA without git.

Manages before/after manifests, zip backups, free disk space checks,
and CHANGELOG.md verification. Built for Prompt 1.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import zipfile

ONE_GB_BYTES = 1024 * 1024 * 1024


def validate_prompt_id(val: str) -> str:
    s = str(val).strip()
    if not re.match(r"^\d+[A-Z]?$", s):
        raise argparse.ArgumentTypeError(
            f"Prompt ID must be digits optionally followed by one uppercase letter, got '{val}'."
        )
    return s


def get_project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def get_backup_dir(project_root: Path) -> Path:
    backup_dir = project_root.parent / "loca-backups"
    return backup_dir


def check_and_print_disk_space(target_path: Path, min_bytes: int = ONE_GB_BYTES) -> int:
    check_target = target_path if target_path.exists() else target_path.parent
    while not check_target.exists() and check_target != check_target.parent:
        check_target = check_target.parent
    try:
        usage = shutil.disk_usage(check_target)
    except Exception as e:
        print(f"Error checking disk space on {check_target}: {e}", file=sys.stderr)
        sys.exit(1)
    free_gb = usage.free / (1024 ** 3)
    print(f"Disk space on backup drive ({check_target.anchor}): {free_gb:.2f} GB free")
    if usage.free < min_bytes:
        print(
            f"ERROR: Insufficient disk space ({free_gb:.2f} GB free). "
            f"At least 1.00 GB free is required to write backups.",
            file=sys.stderr,
        )
        sys.exit(1)
    return usage.free


def should_exclude_always(rel_path_str: str) -> bool:
    normalized = rel_path_str.replace("\\", "/")
    parts = normalized.split("/")
    for part in parts:
        if part in (".venv", "__pycache__", ".pytest_cache"):
            return True
    if normalized.endswith(".log"):
        return True
    if normalized.endswith((".db", ".db-wal", ".db-shm", ".db-journal")):
        return True
    return False


def should_exclude_from_zip(rel_path_str: str) -> bool:
    if should_exclude_always(rel_path_str):
        return True
    normalized = rel_path_str.replace("\\", "/")
    if normalized == ".env" or normalized.endswith("/.env"):
        return True
    if normalized.startswith("data/private/"):
        if not normalized.endswith(".gitkeep"):
            return True
    return False


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def generate_manifest(project_root: Path) -> dict:
    manifest = {}
    excluded_count = 0
    for root, dirs, files in os.walk(project_root):
        rel_root = Path(root).relative_to(project_root)
        rel_root_str = str(rel_root).replace("\\", "/")
        if rel_root_str != "." and should_exclude_always(rel_root_str):
            dirs.clear()
            excluded_count += len(files)
            continue

        dirs_to_remove = [d for d in dirs if should_exclude_always(f"{rel_root_str}/{d}" if rel_root_str != "." else d)]
        for d in dirs_to_remove:
            dirs.remove(d)
            excluded_count += 1

        for f in files:
            full_path = Path(root) / f
            rel_path = full_path.relative_to(project_root)
            rel_path_str = str(rel_path).replace("\\", "/")
            if should_exclude_always(rel_path_str):
                excluded_count += 1
                continue
            manifest[rel_path_str] = {
                "size": full_path.stat().st_size,
                "sha256": compute_sha256(full_path),
            }
    print(f"Manifest created with {len(manifest)} files ({excluded_count} excluded paths).")
    return manifest


def prune_zips(backups_dir: Path, keep: int = 5):
    zips = sorted(backups_dir.glob("backup_prompt_*.zip"), key=lambda p: p.stat().st_mtime)
    if len(zips) > keep:
        to_delete = zips[:-keep]
        for z in to_delete:
            try:
                z.unlink()
                print(f"Pruned older backup: {z.name}")
            except Exception as e:
                print(f"Warning: Could not prune {z}: {e}", file=sys.stderr)


def cmd_before(args):
    prompt_num = args.prompt
    project_root = get_project_root()
    backup_dir = get_backup_dir(project_root)
    manifests_dir = backup_dir / "manifests"
    backups_dir = backup_dir / "backups"

    try:
        manifests_dir.mkdir(parents=True, exist_ok=True)
        backups_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        print(f"ERROR: Cannot write to backup folder '{backup_dir}': {e}", file=sys.stderr)
        sys.exit(1)

    manifest_file = manifests_dir / f"manifest_before_{prompt_num}.json"

    if args.empty:
        manifest = {}
        with open(manifest_file, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        print(f"Empty manifest written: {manifest_file}")
        return

    check_and_print_disk_space(backups_dir)

    manifest = generate_manifest(project_root)
    with open(manifest_file, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(f"Manifest written: {manifest_file}")

    zip_file = backups_dir / f"backup_prompt_{prompt_num}.zip"
    zip_excluded = []
    with zipfile.ZipFile(zip_file, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(project_root):
            rel_root = Path(root).relative_to(project_root)
            rel_root_str = str(rel_root).replace("\\", "/")
            if rel_root_str != "." and should_exclude_always(rel_root_str):
                dirs.clear()
                continue
            dirs_to_remove = [d for d in dirs if should_exclude_always(f"{rel_root_str}/{d}" if rel_root_str != "." else d)]
            for d in dirs_to_remove:
                dirs.remove(d)

            for f in files:
                full_path = Path(root) / f
                rel_path = full_path.relative_to(project_root)
                rel_path_str = str(rel_path).replace("\\", "/")
                if should_exclude_from_zip(rel_path_str):
                    zip_excluded.append(rel_path_str)
                    continue
                zf.write(full_path, arcname=rel_path_str)

    print(f"Zip backup written: {zip_file}")
    if zip_excluded:
        print(f"Excluded from zip ({len(zip_excluded)} files): {', '.join(zip_excluded[:5])}{'...' if len(zip_excluded) > 5 else ''}")

    prune_zips(backups_dir, keep=5)


def cmd_after(args):
    prompt_num = args.prompt
    project_root = get_project_root()
    backup_dir = get_backup_dir(project_root)
    manifests_dir = backup_dir / "manifests"

    before_file = manifests_dir / f"manifest_before_{prompt_num}.json"
    if not before_file.exists():
        print(f"ERROR: Missing before manifest: {before_file}", file=sys.stderr)
        sys.exit(1)

    with open(before_file, "r", encoding="utf-8") as f:
        before_manifest = json.load(f)

    after_manifest = generate_manifest(project_root)
    after_file = manifests_dir / f"manifest_after_{prompt_num}.json"
    with open(after_file, "w", encoding="utf-8") as f:
        json.dump(after_manifest, f, indent=2)
    print(f"After manifest written: {after_file}")

    created = []
    modified = []
    deleted = []

    for path, meta in after_manifest.items():
        if path == "docs/CHANGELOG.md":
            continue
        if path not in before_manifest:
            created.append(path)
        elif before_manifest[path]["sha256"] != meta["sha256"]:
            modified.append(path)

    for path in before_manifest.keys():
        if path == "docs/CHANGELOG.md":
            continue
        if path not in after_manifest:
            deleted.append(path)

    created.sort()
    modified.sort()
    deleted.sort()

    comparison = {
        "prompt": prompt_num,
        "created": created,
        "modified": modified,
        "deleted": deleted,
    }
    comp_file = manifests_dir / f"comparison_{prompt_num}.json"
    with open(comp_file, "w", encoding="utf-8") as f:
        json.dump(comparison, f, indent=2)

    print(f"\n=== Comparison for Prompt {prompt_num} ===")
    print("CREATED:")
    if created:
        for p in created:
            print(f"  - {p}")
    else:
        print("  - none")

    print("MODIFIED:")
    if modified:
        for p in modified:
            print(f"  - {p}")
    else:
        print("  - none")

    print("DELETED:")
    if deleted:
        for p in deleted:
            print(f"  - {p}")
    else:
        print("  - none")


def parse_changelog_prompt(changelog_path: Path, prompt_num: int) -> dict:
    if not changelog_path.exists():
        print(f"ERROR: Missing changelog file: {changelog_path}", file=sys.stderr)
        sys.exit(1)

    text = changelog_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    target_heading = f"## Prompt {prompt_num}:"
    found = False
    prompt_lines = []

    for line in lines:
        if line.startswith("## Prompt "):
            if line.startswith(target_heading):
                found = True
            elif found:
                break
            continue
        if found:
            prompt_lines.append(line)

    if not found:
        print(f"ERROR: Missing changelog entry for Prompt {prompt_num} in {changelog_path}", file=sys.stderr)
        sys.exit(1)

    current_section = None
    result = {"created": [], "modified": [], "deleted": []}

    for line in prompt_lines:
        trimmed = line.strip()
        if trimmed.startswith("### Created"):
            current_section = "created"
        elif trimmed.startswith("### Modified"):
            current_section = "modified"
        elif trimmed.startswith("### Deleted"):
            current_section = "deleted"
        elif trimmed.startswith("### "):
            current_section = None
        elif current_section and trimmed.startswith("- "):
            item = trimmed[2:].strip()
            if item.lower() == "none":
                continue
            path_part = item.split("::")[0].strip()
            path_part = path_part.replace("\\", "/")
            if path_part:
                result[current_section].append(path_part)

    for k in result:
        result[k].sort()
    return result


def cmd_verify(args):
    prompt_num = args.prompt
    project_root = get_project_root()
    backup_dir = get_backup_dir(project_root)
    manifests_dir = backup_dir / "manifests"
    comp_file = manifests_dir / f"comparison_{prompt_num}.json"

    if not comp_file.exists():
        print(f"ERROR: Missing comparison file: {comp_file}. Run 'after {prompt_num}' first.", file=sys.stderr)
        sys.exit(1)

    with open(comp_file, "r", encoding="utf-8") as f:
        comparison = json.load(f)

    changelog_path = project_root / "docs" / "CHANGELOG.md"
    cl_parsed = parse_changelog_prompt(changelog_path, prompt_num)

    mismatches = []
    for section in ("created", "modified", "deleted"):
        manifest_list = sorted(comparison.get(section, []))
        cl_list = sorted(cl_parsed.get(section, []))
        if manifest_list != cl_list:
            mismatches.append(
                f"Section '{section}' mismatch:\n"
                f"  Manifest:  {manifest_list}\n"
                f"  Changelog: {cl_list}"
            )

    if mismatches:
        print(f"FAILED: CHANGELOG.md does not match manifest comparison for Prompt {prompt_num}:", file=sys.stderr)
        for m in mismatches:
            print(m, file=sys.stderr)
        sys.exit(1)

    print(f"PASSED: CHANGELOG.md matches manifest comparison for Prompt {prompt_num}")


def main():
    parser = argparse.ArgumentParser(description="LOCA change tracking and backup tool")
    subparsers = parser.add_subparsers(dest="command", required=True)

    before_p = subparsers.add_parser("before", help="Create baseline manifest and zip backup")
    before_p.add_argument("prompt", type=validate_prompt_id, help="Prompt ID (e.g. 1, 2B)")
    before_p.add_argument("--empty", action="store_true", help="Create empty manifest and no zip (Prompt 1 only)")

    after_p = subparsers.add_parser("after", help="Create post-step manifest and compare")
    after_p.add_argument("prompt", type=validate_prompt_id, help="Prompt ID (e.g. 1, 2B)")

    verify_p = subparsers.add_parser("verify", help="Verify changelog matches manifest comparison")
    verify_p.add_argument("prompt", type=validate_prompt_id, help="Prompt ID (e.g. 1, 2B)")

    args = parser.parse_args()
    if args.command == "before":
        cmd_before(args)
    elif args.command == "after":
        cmd_after(args)
    elif args.command == "verify":
        cmd_verify(args)


if __name__ == "__main__":
    main()

