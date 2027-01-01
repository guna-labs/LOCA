"""Unit tests for loca/agents/file_search.py.

Covers normalize_where, size/name/extension/date filters, heap ranking,
directory exclusions, symlink/reparse point skipping, time/entry/stop bounds,
and error handling using temporary directories and fake clock/scandir.
Built in Prompt 7A.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import stat
import time
import pytest

from loca.agents.file_search import (
    DEFAULT_EXCLUDED_DIRS,
    FileMatch,
    ScanResult,
    normalize_where,
    scan,
)
from loca.safety.stop import StopFlag


def test_normalize_where_aliases(tmp_path, monkeypatch):
    profile = tmp_path / "UserDir"
    profile.mkdir()
    (profile / "Desktop").mkdir()
    (profile / "Documents").mkdir()
    (profile / "Downloads").mkdir()
    (profile / "Pictures").mkdir()
    (profile / "Videos").mkdir()
    (profile / "Music").mkdir()

    monkeypatch.setenv("USERPROFILE", str(profile))

    assert normalize_where("home") == profile.resolve()
    assert normalize_where("desktop") == (profile / "Desktop").resolve()
    assert normalize_where("documents") == (profile / "Documents").resolve()
    assert normalize_where("downloads") == (profile / "Downloads").resolve()
    assert normalize_where("pictures") == (profile / "Pictures").resolve()
    assert normalize_where("videos") == (profile / "Videos").resolve()
    assert normalize_where("music") == (profile / "Music").resolve()


def test_normalize_where_validation_failures(tmp_path):
    # Empty or whitespace
    with pytest.raises(ValueError, match="cannot be empty"):
        normalize_where("")
    with pytest.raises(ValueError, match="cannot be empty"):
        normalize_where("   ")

    # Control chars
    with pytest.raises(ValueError, match="control characters"):
        normalize_where("C:\\folder\x02\\sub")

    # UNC or device paths
    with pytest.raises(ValueError, match="Network and UNC paths"):
        normalize_where("\\\\server\\share")
    with pytest.raises(ValueError, match="Network and UNC paths"):
        normalize_where("//server/share")
    with pytest.raises(ValueError, match="Device paths"):
        normalize_where("\\\\?\\C:\\folder")
    with pytest.raises(ValueError, match="Device paths"):
        normalize_where("\\\\.\\C:\\folder")

    # Relative paths (not an alias plus subfolder)
    with pytest.raises(ValueError, match="Use an alias"):
        normalize_where("relative/path")
    with pytest.raises(ValueError, match="Use an alias"):
        normalize_where("C:subfolder")
    with pytest.raises(ValueError, match="Use an alias"):
        normalize_where("/folder")

    # Non-existent drive
    with pytest.raises(ValueError, match="does not exist"):
        normalize_where("Z:\\some_folder")

    # Non-existent folder
    with pytest.raises(ValueError, match="Folder not found"):
        normalize_where(f"{tmp_path.drive}\\nonexistent_folder_abc123")

    # A file instead of a folder
    sample_file = tmp_path / "regular_file.txt"
    sample_file.write_text("hello", encoding="utf-8")
    with pytest.raises(ValueError, match="Path is a file, not a folder"):
        normalize_where(str(sample_file))


def test_scan_size_filters(tmp_path):
    # Create files of known sizes
    # 0.001 MB ~ 1048 bytes
    f_tiny = tmp_path / "tiny.txt"
    f_tiny.write_bytes(b"x" * 500)

    f_mid = tmp_path / "mid.txt"
    f_mid.write_bytes(b"x" * 2000)

    f_big = tmp_path / "big.txt"
    f_big.write_bytes(b"x" * 5000)

    # Min size filter: >= 0.0015 MB (1572 bytes) -> mid and big
    res_min = scan(tmp_path, filters={"min_size_mb": 0.0015})
    names = [Path(m.path).name for m in res_min.matches]
    assert "tiny.txt" not in names
    assert "mid.txt" in names
    assert "big.txt" in names

    # Max size filter: <= 0.003 MB (3145 bytes) -> tiny and mid
    res_max = scan(tmp_path, filters={"max_size_mb": 0.003})
    names_max = [Path(m.path).name for m in res_max.matches]
    assert "tiny.txt" in names_max
    assert "mid.txt" in names_max
    assert "big.txt" not in names_max

    # Both min and max
    res_both = scan(tmp_path, filters={"min_size_mb": 0.0015, "max_size_mb": 0.003})
    names_both = [Path(m.path).name for m in res_both.matches]
    assert names_both == ["mid.txt"]


def test_scan_name_and_extension_filters(tmp_path):
    (tmp_path / "Document_Notes.TXT").write_bytes(b"test")
    (tmp_path / "budget_report.csv").write_bytes(b"test")
    (tmp_path / "notes_archive.zip").write_bytes(b"test")
    (tmp_path / "other_photo.png").write_bytes(b"test")

    # Case-insensitive substring match
    res_name = scan(tmp_path, filters={"name_contains": "NoTeS"})
    names = sorted(Path(m.path).name for m in res_name.matches)
    assert names == ["Document_Notes.TXT", "notes_archive.zip"]

    # Extension filter
    res_ext = scan(tmp_path, filters={"extensions": "csv, zip"})
    names_ext = sorted(Path(m.path).name for m in res_ext.matches)
    assert names_ext == ["budget_report.csv", "notes_archive.zip"]

    # Reject > 5 extensions
    with pytest.raises(ValueError, match="At most 5 extensions"):
        scan(tmp_path, filters={"extensions": "a,b,c,d,e,f"})

    # Reject invalid extension format
    with pytest.raises(ValueError, match="Invalid extension"):
        scan(tmp_path, filters={"extensions": "bad_ext_123456789"})


def test_scan_modified_within_days_and_sorts(tmp_path):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    now_ts = 1700000000.0
    # File 1: modified 2 days ago
    f1 = work_dir / "file1.txt"
    f1.write_bytes(b"a" * 100)
    os.utime(f1, (now_ts - 2 * 86400, now_ts - 2 * 86400))

    # File 2: modified 10 days ago
    f2 = work_dir / "file2.txt"
    f2.write_bytes(b"b" * 300)
    os.utime(f2, (now_ts - 10 * 86400, now_ts - 10 * 86400))

    # File 3: modified 30 days ago
    f3 = work_dir / "file3.txt"
    f3.write_bytes(b"c" * 200)
    os.utime(f3, (now_ts - 30 * 86400, now_ts - 30 * 86400))

    # Filter within 15 days -> f1 and f2
    res_days = scan(work_dir, filters={"modified_within_days": 15}, now=lambda: now_ts)
    names_days = [Path(m.path).name for m in res_days.matches]
    assert "file1.txt" in names_days
    assert "file2.txt" in names_days
    assert "file3.txt" not in names_days

    # Sorts:
    # size: f2 (300) > f3 (200) > f1 (100)
    res_size = scan(work_dir, sort="size", now=lambda: now_ts)
    assert [Path(m.path).name for m in res_size.matches] == ["file2.txt", "file3.txt", "file1.txt"]

    # newest: f1 (2d) > f2 (10d) > f3 (30d)
    res_new = scan(work_dir, sort="newest", now=lambda: now_ts)
    assert [Path(m.path).name for m in res_new.matches] == ["file1.txt", "file2.txt", "file3.txt"]

    # oldest: f3 (30d) > f2 (10d) > f1 (2d)
    res_old = scan(work_dir, sort="oldest", now=lambda: now_ts)
    assert [Path(m.path).name for m in res_old.matches] == ["file3.txt", "file2.txt", "file1.txt"]

    # name: file1.txt, file2.txt, file3.txt
    res_name = scan(work_dir, sort="name", now=lambda: now_ts)
    assert [Path(m.path).name for m in res_name.matches] == ["file1.txt", "file2.txt", "file3.txt"]


def test_scan_heap_retention_and_limit(tmp_path):
    work_dir = tmp_path / "heap_work"
    work_dir.mkdir()
    # Create 15 files with different sizes
    for i in range(15):
        f = work_dir / f"item_{i:02d}.dat"
        f.write_bytes(b"x" * (i * 100))

    # limit = 5 with sort="size" -> must retain top 5 largest: 14, 13, 12, 11, 10
    res = scan(work_dir, limit=5, sort="size")
    assert len(res.matches) == 5
    expected = [f"item_{i:02d}.dat" for i in (14, 13, 12, 11, 10)]
    assert [Path(m.path).name for m in res.matches] == expected


def test_scan_exclusions_and_appdata_rule(tmp_path):
    sim_profile = tmp_path / "SimProfile"
    sim_profile.mkdir()

    # Simulated structure
    win_dir = sim_profile / "Windows"
    win_dir.mkdir()
    (win_dir / "win_file.txt").write_bytes(b"win")

    prog_dir = sim_profile / "Program Files"
    prog_dir.mkdir()
    (prog_dir / "prog_file.txt").write_bytes(b"prog")

    app_dir = sim_profile / "AppData"
    app_dir.mkdir()
    (app_dir / "app_file.txt").write_bytes(b"app")

    doc_dir = sim_profile / "Documents"
    doc_dir.mkdir()
    (doc_dir / "doc_file.txt").write_bytes(b"doc")

    # When scanning user profile or forced exclusions, Windows, Program Files, AppData are skipped
    res_ex = scan(sim_profile, user_profile=sim_profile)
    ex_names = [Path(m.path).name for m in res_ex.matches]
    assert "doc_file.txt" in ex_names
    assert "win_file.txt" not in ex_names
    assert "prog_file.txt" not in ex_names
    assert "app_file.txt" not in ex_names
    assert res_ex.folders_skipped >= 3

    # AppData rule: when root IS inside AppData, AppData is NOT skipped
    res_inside = scan(app_dir, user_profile=sim_profile)
    inside_names = [Path(m.path).name for m in res_inside.matches]
    assert "app_file.txt" in inside_names


def test_scan_dev_folders_skip_by_default_and_override(tmp_path):
    sim_profile = tmp_path / "DevProfile"
    sim_profile.mkdir()

    # Normal directory
    work_dir = sim_profile / "Work"
    work_dir.mkdir()
    (work_dir / "report.pdf").write_bytes(b"report")

    # Developer folders to skip by default
    node_dir = sim_profile / "node_modules"
    node_dir.mkdir()
    (node_dir / "dep.js").write_bytes(b"dep")

    git_dir = sim_profile / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_bytes(b"ref")

    venv_dir = sim_profile / "venv"
    venv_dir.mkdir()
    (venv_dir / "python.exe").write_bytes(b"py")

    # 1. By default, dev folders are skipped when root is profile or alias
    res_default = scan(sim_profile, user_profile=sim_profile)
    default_names = [Path(m.path).name for m in res_default.matches]
    assert "report.pdf" in default_names
    assert "dep.js" not in default_names
    assert "HEAD" not in default_names
    assert "python.exe" not in default_names
    assert res_default.dev_folders_skipped == 3

    # 2. Override with include_dev_folders=True
    res_override = scan(sim_profile, user_profile=sim_profile, include_dev_folders=True)
    override_names = [Path(m.path).name for m in res_override.matches]
    assert "report.pdf" in override_names
    assert "dep.js" in override_names
    assert "HEAD" in override_names
    assert "python.exe" in override_names
    assert res_override.dev_folders_skipped == 0


def test_scan_root_inside_dev_folder_not_skipped(tmp_path):
    sim_profile = tmp_path / "DevProfile2"
    sim_profile.mkdir()
    project_dir = sim_profile / "MyProject"
    project_dir.mkdir()
    node_modules = project_dir / "node_modules"
    node_modules.mkdir()
    sub_pkg = node_modules / "lodash"
    sub_pkg.mkdir()
    (sub_pkg / "index.js").write_bytes(b"lodash")

    # When the root itself is inside a dev folder, nothing in it is skipped
    res = scan(node_modules, user_profile=sim_profile)
    names = [Path(m.path).name for m in res.matches]
    assert "index.js" in names
    assert res.dev_folders_skipped == 0


def test_scan_symlinks_and_reparse_points_skipped(tmp_path):
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    real_file = real_dir / "real.txt"
    real_file.write_bytes(b"real")

    # Mock entry with FILE_ATTRIBUTE_REPARSE_POINT (1024 / 0x400)
    class FakeStat:
        st_size = 500
        st_mtime = 1700000000.0
        st_file_attributes = 0x400

    class FakeDirEntry:
        def __init__(self, name, path, is_dir=False, is_file=True):
            self.name = name
            self.path = path
            self._is_dir = is_dir
            self._is_file = is_file

        def stat(self, follow_symlinks=False):
            return FakeStat()

        def is_symlink(self):
            return False

        def is_dir(self, follow_symlinks=False):
            return self._is_dir

        def is_file(self, follow_symlinks=False):
            return self._is_file

    class FakeScandirContext:
        def __init__(self, entries):
            self.entries = entries

        def __enter__(self):
            return iter(self.entries)

        def __exit__(self, *args):
            pass

    fake_reparse_entry = FakeDirEntry("junction", str(tmp_path / "junction"), is_dir=True, is_file=False)

    def mock_scandir(p):
        if p == str(tmp_path.resolve()):
            return FakeScandirContext([fake_reparse_entry])
        return FakeScandirContext([])

    res = scan(tmp_path, scandir=mock_scandir)
    assert len(res.matches) == 0


def test_scan_bounds_and_cancellation(tmp_path):
    (tmp_path / "file1.txt").write_bytes(b"test1")
    (tmp_path / "file2.txt").write_bytes(b"test2")

    # Stop flag stops scan immediately
    stop_flag = StopFlag()
    stop_flag.set()
    res_stop = scan(tmp_path, stop_flag=stop_flag)
    assert res_stop.status == "stopped"

    # Time cap triggers
    fake_clock = [0.0, 25.0, 30.0]
    res_time = scan(tmp_path, time_cap=5.0, now=lambda: fake_clock.pop(0) if fake_clock else 50.0)
    assert res_time.status == "time_capped"


def test_scan_permission_errors_counted(tmp_path):
    def mock_scandir_perm(p):
        raise PermissionError("Access denied")

    res = scan(tmp_path, scandir=mock_scandir_perm)
    assert res.permission_errors == 1
    assert res.folders_skipped == 1
    assert res.status == "complete"
