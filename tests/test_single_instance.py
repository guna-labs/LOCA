"""Unit tests for loca.utils.single_instance (Prompt 10 single-instance lock & confinement)."""

import ast
from pathlib import Path
import sys
import pytest

from loca.__main__ import main as loca_main
from loca.utils.single_instance import SingleInstanceLock


def test_single_instance_acquire_blocks_second_and_releases(tmp_path: Path):
    lock_file = tmp_path / "loca.lock"
    lock1 = SingleInstanceLock(lock_path=lock_file)
    lock2 = SingleInstanceLock(lock_path=lock_file)

    assert lock1.acquire() is True
    assert lock1.is_acquired is True
    assert lock_file.exists()

    # Second acquire on held lock fails cleanly without disturbing first lock
    assert lock2.acquire() is False
    assert lock2.is_acquired is False

    # Releasing first lock removes lock file cleanly and lets second acquire succeed
    lock1.release()
    assert lock1.is_acquired is False
    assert not lock_file.exists()

    assert lock2.acquire() is True
    lock2.release()
    assert not lock_file.exists()


def test_stale_lock_file_from_dead_process_does_not_block(tmp_path: Path):
    lock_file = tmp_path / "loca.lock"
    # Simulate crashed process leaving stale PID text on disk without OS kernel lock
    lock_file.write_text("999999\n", encoding="utf-8")

    lock = SingleInstanceLock(lock_path=lock_file)
    try:
        assert lock.acquire() is True
        assert lock.is_acquired is True
    finally:
        lock.release()


def test_second_tray_and_console_exit_zero_plainly_without_touching_data(tmp_path: Path, monkeypatch, capsys):
    import loca.__main__ as main_mod
    import loca.ui.console as console_mod
    import loca.ui.tray as tray_mod
    import loca.ui.window as window_mod

    lock_file = tmp_path / "loca.lock"
    holder = SingleInstanceLock(lock_path=lock_file)
    assert holder.acquire() is True

    def _forbid_backend(label: str):
        def _fail(*_a, **_kw):
            raise AssertionError(f"Real {label} backend must not be constructed when lock is held!")
        return _fail

    monkeypatch.setattr(main_mod, "Database", _forbid_backend("Database"))
    monkeypatch.setattr(main_mod, "build_app", _forbid_backend("build_app"))
    monkeypatch.setattr(window_mod, "LocaWindow", _forbid_backend("LocaWindow"))
    monkeypatch.setattr(tray_mod, "LocaTray", _forbid_backend("LocaTray"))
    monkeypatch.setattr(console_mod.Console, "start", _forbid_backend("Console.start"))

    try:
        for argv in (["loca", "--tray"], ["loca"]):
            monkeypatch.setattr(sys, "argv", argv)
            code = loca_main(lock_path=lock_file)
            assert code == 0
            out = capsys.readouterr().out
            assert "already running" in out.lower()
    finally:
        holder.release()


def test_single_instance_guard_fails_if_real_tray_or_window_constructed(tmp_path: Path, monkeypatch):
    import loca.__main__ as main_mod
    import loca.ui.tray as tray_mod
    import loca.ui.window as window_mod

    lock_file = tmp_path / "loca.lock"
    monkeypatch.setattr(SingleInstanceLock, "acquire", lambda _self: True)
    monkeypatch.setattr(main_mod, "Database", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        main_mod,
        "build_app",
        lambda **_kw: (
            type("_Orch", (), {"confirmations": None, "has_pending": lambda s: False, "request_stop": lambda s: None})(),
            None,
            type("_Con", (), {"output_fn": None})(),
            None,
        ),
    )

    def _fail_real_ui(*_a, **_kw):
        raise AssertionError("Real window/tray backend must never be constructed in pytest!")

    monkeypatch.setattr(window_mod, "LocaWindow", _fail_real_ui)
    monkeypatch.setattr(tray_mod, "LocaTray", _fail_real_ui)
    monkeypatch.setattr(sys, "argv", ["loca", "--tray"])

    with pytest.raises(AssertionError, match="Real window/tray backend must never be constructed"):
        loca_main(lock_path=lock_file)


def test_msvcrt_confined_strictly_to_single_instance():
    root = Path(__file__).resolve().parent.parent / "loca"
    for py_file in root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        if py_file.name == "single_instance.py":
            assert "msvcrt" in imported
        else:
            assert "msvcrt" not in imported, f"msvcrt leaked into {py_file}"
