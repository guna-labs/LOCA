"""Unit tests for change-tracking snapshot and backup tool."""

import argparse
import json
from pathlib import Path
import pytest
import shutil

from scripts import snapshot


def test_disk_space_check_refuses_under_one_gb(monkeypatch, tmp_path: Path):
    class FakeUsage:
        free = 500 * 1024 * 1024  # 500 MB (< 1 GB)
        total = 100 * 1024 * 1024 * 1024
        used = total - free

    monkeypatch.setattr(shutil, "disk_usage", lambda p: FakeUsage())

    with pytest.raises(SystemExit) as exc:
        snapshot.check_and_print_disk_space(tmp_path)
    assert exc.value.code == 1


def test_disk_space_check_passes_above_one_gb(monkeypatch, tmp_path: Path):
    class FakeUsage:
        free = 4 * 1024 * 1024 * 1024  # 4 GB
        total = 100 * 1024 * 1024 * 1024
        used = total - free

    monkeypatch.setattr(shutil, "disk_usage", lambda p: FakeUsage())
    free = snapshot.check_and_print_disk_space(tmp_path)
    assert free == 4 * 1024 * 1024 * 1024


def test_exclusions_always_and_zip(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".venv").mkdir()
    (proj / ".venv" / "pip.exe").write_text("x", encoding="utf-8")
    (proj / "__pycache__").mkdir()
    (proj / "__pycache__" / "c.pyc").write_text("x", encoding="utf-8")
    (proj / "test.log").write_text("log", encoding="utf-8")
    (proj / "data").mkdir()
    (proj / "data" / "loca.db").write_text("db", encoding="utf-8")
    (proj / "data" / "loca.db-wal").write_text("wal", encoding="utf-8")
    (proj / "data" / "loca.db-shm").write_text("shm", encoding="utf-8")
    (proj / "data" / "loca.db-journal").write_text("journal", encoding="utf-8")
    (proj / "valid.txt").write_text("valid", encoding="utf-8")

    manifest = snapshot.generate_manifest(proj)
    assert "valid.txt" in manifest
    assert ".venv/pip.exe" not in manifest
    assert "__pycache__/c.pyc" not in manifest
    assert "test.log" not in manifest
    assert "data/loca.db" not in manifest
    assert "data/loca.db-wal" not in manifest
    assert "data/loca.db-shm" not in manifest
    assert "data/loca.db-journal" not in manifest


def test_zip_pruning_keeps_five_newest(tmp_path: Path):
    backups_dir = tmp_path / "backups"
    backups_dir.mkdir()

    # Create 7 fake zip files
    for i in range(1, 8):
        f = backups_dir / f"backup_prompt_{i}.zip"
        f.write_text(f"content {i}", encoding="utf-8")
        # Ensure distinct timestamps
        current_time = 1000 + i * 10
        import os
        os.utime(f, (current_time, current_time))

    snapshot.prune_zips(backups_dir, keep=5)
    remaining = sorted(list(backups_dir.glob("backup_prompt_*.zip")))
    assert len(remaining) == 5
    # The two oldest (1 and 2) should have been pruned
    names = [r.name for r in remaining]
    assert "backup_prompt_1.zip" not in names
    assert "backup_prompt_2.zip" not in names
    assert "backup_prompt_7.zip" in names


def test_after_and_verify_cycle(monkeypatch, tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    backups = tmp_path / "loca-backups"
    manifests_dir = backups / "manifests"
    manifests_dir.mkdir(parents=True)

    monkeypatch.setattr(snapshot, "get_project_root", lambda: proj)
    monkeypatch.setattr(snapshot, "get_backup_dir", lambda p: backups)

    # Initial manifest before prompt: file_a exists, file_b exists
    file_a = proj / "file_a.txt"
    file_a.write_text("initial a", encoding="utf-8")
    file_b = proj / "file_b.txt"
    file_b.write_text("initial b", encoding="utf-8")

    before_manifest = snapshot.generate_manifest(proj)
    with open(manifests_dir / "manifest_before_1.json", "w", encoding="utf-8") as f:
        json.dump(before_manifest, f)

    # During prompt:
    # file_a is modified
    file_a.write_text("modified a", encoding="utf-8")
    # file_b is deleted
    file_b.unlink()
    # file_c is created
    file_c = proj / "file_c.txt"
    file_c.write_text("created c", encoding="utf-8")

    # Run after 1
    args_after = argparse.Namespace(prompt=1)
    snapshot.cmd_after(args_after)

    comp_file = manifests_dir / "comparison_1.json"
    assert comp_file.exists()
    with open(comp_file, "r", encoding="utf-8") as f:
        comp = json.load(f)

    assert comp["created"] == ["file_c.txt"]
    assert comp["modified"] == ["file_a.txt"]
    assert comp["deleted"] == ["file_b.txt"]

    # Test verify with mismatch
    docs_dir = proj / "docs"
    docs_dir.mkdir()
    changelog = docs_dir / "CHANGELOG.md"
    bad_cl_content = """# Changelog
## Prompt 1: Test (2026-11-14)
### Created
- wrong_file.txt :: wrong
### Modified
- none
### Deleted
- none
"""
    changelog.write_text(bad_cl_content, encoding="utf-8")

    args_verify = argparse.Namespace(prompt=1)
    with pytest.raises(SystemExit) as exc:
        snapshot.cmd_verify(args_verify)
    assert exc.value.code == 1

    # Test verify with matching changelog
    good_cl_content = """# Changelog
## Prompt 1: Test (2026-11-14)
### Created
- file_c.txt :: created c file
### Modified
- file_a.txt :: modified a file
### Deleted
- file_b.txt :: deleted b file
"""
    changelog.write_text(good_cl_content, encoding="utf-8")
    # Should not raise
    snapshot.cmd_verify(args_verify)


def test_prompt_id_validation():
    assert snapshot.validate_prompt_id("1") == "1"
    assert snapshot.validate_prompt_id("2B") == "2B"
    assert snapshot.validate_prompt_id("10") == "10"
    with pytest.raises(argparse.ArgumentTypeError):
        snapshot.validate_prompt_id("2b")
    with pytest.raises(argparse.ArgumentTypeError):
        snapshot.validate_prompt_id("abc")
    with pytest.raises(argparse.ArgumentTypeError):
        snapshot.validate_prompt_id("2BC")


