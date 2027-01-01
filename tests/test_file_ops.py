"""Unit tests for loca/agents/file_ops.py.

Tests:
- Name rules (forbidden characters, reserved device names, length limits, extensions)
- Protected location checks for sources and destinations
- File operations: copy, move, rename, create_folder
- Disk space check, chunked copy, stop flag cancellation, temp file cleanup
- Verification after mutation
- Security constraints: no banned functions, no open( reading file contents
"""

from collections import namedtuple
import os
from pathlib import Path
import re
import tempfile
import pytest

from loca.agents import file_ops
from loca.agents.file_ops import FileOpError
from loca.safety.stop import StopFlag


def test_validate_name_length():
    # 1 to 100 characters allowed
    assert file_ops.validate_name("a") == "a"
    assert file_ops.validate_name("x" * 100) == "x" * 100

    with pytest.raises(FileOpError, match="cannot be empty"):
        file_ops.validate_name("")

    with pytest.raises(FileOpError, match="cannot be empty"):
        file_ops.validate_name("   ")

    with pytest.raises(FileOpError, match="exceeds maximum allowed length"):
        file_ops.validate_name("x" * 101)


def test_validate_name_forbidden_characters():
    for ch in '<>:"/\\|?*':
        with pytest.raises(FileOpError, match="invalid character"):
            file_ops.validate_name(f"bad{ch}name")

    # Control characters
    for code in (0, 10, 13, 27, 31):
        with pytest.raises(FileOpError, match="invalid character"):
            file_ops.validate_name(f"bad{chr(code)}name")


def test_validate_name_trailing_dot_or_space():
    with pytest.raises(FileOpError, match="cannot end with a period or space"):
        file_ops.validate_name("name.")
    with pytest.raises(FileOpError, match="cannot end with a period or space"):
        file_ops.validate_name("name ")
    with pytest.raises(FileOpError, match="cannot be '.' or '..'"):
        file_ops.validate_name(".")
    with pytest.raises(FileOpError, match="cannot be '.' or '..'"):
        file_ops.validate_name("..")


def test_validate_name_reserved_device_names():
    reserved = ["CON", "prn", "Aux", "nul", "COM1", "com9", "LPT1", "lpt9"]
    for r in reserved:
        # Without extension
        with pytest.raises(FileOpError, match="reserved Windows device name"):
            file_ops.validate_name(r)
        # With extension
        with pytest.raises(FileOpError, match="reserved Windows device name"):
            file_ops.validate_name(f"{r}.txt")
        with pytest.raises(FileOpError, match="reserved Windows device name"):
            file_ops.validate_name(f"{r}.tar.gz")


def test_validate_name_rename_extensions():
    # Omitted extension preserves source extension
    assert file_ops.validate_name("new_report", is_rename=True, source_ext=".pdf") == "new_report.pdf"
    assert file_ops.validate_name("new_report.txt", is_rename=True, source_ext=".txt") == "new_report.txt"

    # Non-executable extension change is allowed
    assert file_ops.validate_name("notes.md", is_rename=True, source_ext=".txt") == "notes.md"

    # Executable / script extension change is forbidden
    for bad_ext in ("exe", "bat", "cmd", "ps1", "vbs", "js", "reg", "dll", "msi"):
        with pytest.raises(FileOpError, match="executable and script extensions are forbidden"):
            file_ops.validate_name(f"evil.{bad_ext}", is_rename=True, source_ext=".txt")

    # Renaming a file that was ALREADY an executable keeps the same extension
    assert file_ops.validate_name("installer_v2.exe", is_rename=True, source_ext=".exe") == "installer_v2.exe"


def test_check_protected_path_lengths_and_devices():
    with pytest.raises(FileOpError, match="exceeds maximum allowed length"):
        file_ops.check_protected_path("C:\\" + ("a" * 240))

    with pytest.raises(FileOpError, match="Device paths are not supported"):
        file_ops.check_protected_path("\\\\?\\C:\\Windows")

    with pytest.raises(FileOpError, match="Network and UNC paths are not supported"):
        file_ops.check_protected_path("\\\\server\\share\\file.txt")


def test_check_protected_locations(tmp_path):
    # Drive root
    drive_root = Path(tmp_path.anchor)
    with pytest.raises(FileOpError, match="Cannot modify drive root"):
        file_ops.check_protected_path(drive_root)

    # User profile root
    user_home = Path.home().resolve()
    with pytest.raises(FileOpError, match="Cannot modify user profile root"):
        file_ops.check_protected_path(user_home)

    # Project root
    project_root = Path(__file__).resolve().parent.parent
    with pytest.raises(FileOpError, match="Cannot modify files inside the LOCA project folder"):
        file_ops.check_protected_path(project_root)
    with pytest.raises(FileOpError, match="Cannot modify files inside the LOCA project folder"):
        file_ops.check_protected_path(project_root / "loca" / "core" / "models.py")

    # Backups folder
    backups_dir = (project_root.parent / "loca-backups").resolve()
    with pytest.raises(FileOpError, match="Cannot modify files inside the backups folder"):
        file_ops.check_protected_path(backups_dir)

    # Windows directory
    sys_root = Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve()
    with pytest.raises(FileOpError, match="Cannot modify Windows system location"):
        file_ops.check_protected_path(sys_root)
    with pytest.raises(FileOpError, match="Cannot modify Windows system location"):
        file_ops.check_protected_path(sys_root / "System32" / "calc.exe")

    # Program Files
    prog_files = Path(os.environ.get("ProgramFiles", "C:\\Program Files")).resolve()
    with pytest.raises(FileOpError, match="Cannot modify Program Files"):
        file_ops.check_protected_path(prog_files)

    # Configured protected path
    custom_prot = tmp_path / "custom_protected"
    custom_prot.mkdir()
    with pytest.raises(FileOpError, match="Cannot modify configured protected location"):
        file_ops.check_protected_path(custom_prot, protected_paths=[str(custom_prot)])
    with pytest.raises(FileOpError, match="Cannot modify configured protected location"):
        file_ops.check_protected_path(custom_prot / "sub", protected_paths=[str(custom_prot)])


def test_copy_file_normal_and_overwrite_refusal(tmp_path):
    src = tmp_path / "source.txt"
    src.write_bytes(b"hello world copy test")

    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    # Normal copy
    dest_file, size, elapsed = file_ops.copy(src, dst_dir)
    assert dest_file.exists()
    assert dest_file.read_bytes() == b"hello world copy test"
    assert size == len(b"hello world copy test")
    assert elapsed > 0
    assert src.exists()  # Source untouched

    # Overwrite refusal
    with pytest.raises(FileOpError, match="already exists in '.*', nothing copied"):
        file_ops.copy(src, dst_dir)


def test_copy_insufficient_disk_space(tmp_path, monkeypatch):
    src = tmp_path / "source.txt"
    src.write_bytes(b"data")
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    # Mock disk_usage to return small free space
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(file_ops.shutil, "disk_usage", lambda path: Usage(1000000, 900000, 100))

    with pytest.raises(FileOpError, match="Insufficient disk space on destination drive"):
        file_ops.copy(src, dst_dir)


def test_copy_stop_flag_cleans_temp_file(tmp_path):
    src = tmp_path / "source.dat"
    src.write_bytes(b"x" * (1024 * 1024 * 2))  # 2 MB

    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    stop = StopFlag()
    stop.set()  # Cancelled before / during copy

    with pytest.raises(FileOpError, match="Operation stopped by user"):
        file_ops.copy(src, dst_dir, stop_flag=stop)

    # Assert neither part file nor final file exists
    assert not (dst_dir / "source.dat").exists()
    assert not (dst_dir / "source.dat.loca-part").exists()


def test_move_file_normal_and_overwrite_refusal(tmp_path):
    src = tmp_path / "to_move.txt"
    src.write_bytes(b"payload for move")

    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    dest_file, size = file_ops.move(src, dst_dir)
    assert dest_file.exists()
    assert dest_file.read_bytes() == b"payload for move"
    assert size == len(b"payload for move")
    assert not src.exists()  # Source is gone

    # Attempting to move another file with the same name refuses overwrite
    src2 = tmp_path / "to_move.txt"
    src2.write_bytes(b"another payload")
    with pytest.raises(FileOpError, match="already exists in '.*', nothing moved"):
        file_ops.move(src2, dst_dir)
    assert src2.exists()


def test_rename_file_normal_and_overwrite_refusal(tmp_path):
    src = tmp_path / "original.txt"
    src.write_bytes(b"rename content")

    dest_file = file_ops.rename(src, "renamed.txt")
    assert dest_file.exists()
    assert dest_file.name == "renamed.txt"
    assert not src.exists()

    # Refuse if target exists
    target_existing = tmp_path / "existing.txt"
    target_existing.write_bytes(b"exists")
    with pytest.raises(FileOpError, match="already exists in that folder"):
        file_ops.rename(dest_file, "existing.txt")


def test_create_folder(tmp_path):
    parent = tmp_path / "work"
    parent.mkdir()

    # Normal creation
    f = file_ops.create_folder(parent, "subfolder")
    assert f.exists()
    assert f.is_dir()

    # Refuse existing
    with pytest.raises(FileOpError, match="Folder already exists"):
        file_ops.create_folder(parent, "subfolder")

    # Refuse invalid name
    with pytest.raises(FileOpError, match="reserved Windows device name"):
        file_ops.create_folder(parent, "CON")


def test_directories_as_sources_refused(tmp_path):
    src_dir = tmp_path / "folder_source"
    src_dir.mkdir()
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    with pytest.raises(FileOpError, match="Only files can be copied"):
        file_ops.copy(src_dir, dst_dir)

    with pytest.raises(FileOpError, match="Only files can be moved"):
        file_ops.move(src_dir, dst_dir)

    with pytest.raises(FileOpError, match="Only files can be renamed"):
        file_ops.rename(src_dir, "new_folder")


def test_security_constraints():
    root = Path(__file__).resolve().parent.parent
    loca_dir = root / "loca"

    # 1. subprocess strictly confined to launcher.py or action_runner.py
    for py_file in loca_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8", errors="replace")
        rel = py_file.relative_to(root)
        if "subprocess" in text and rel not in (Path("loca/agents/launcher.py"), Path("loca/agents/action_runner.py")):
            pytest.fail(f"subprocess found outside launcher.py and action_runner.py in {rel}")

    # 2. Banned patterns
    banned = ["os.system", "os.startfile", "eval(", "exec(", "shell=True", "winreg"]
    for py_file in loca_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8", errors="replace")
        rel = py_file.relative_to(root)
        for b in banned:
            assert b not in text, f"Banned pattern '{b}' found in {rel}"

    # 3. No open( reading file contents in file_ops.py or file_agent.py
    for fname in ("file_ops.py", "file_agent.py", "file_search.py"):
        target_file = loca_dir / "agents" / fname
        assert target_file.exists()
        text = target_file.read_text(encoding="utf-8")
        assert not re.search(r"\bopen\(", text), f"Found open( call in {fname}"
