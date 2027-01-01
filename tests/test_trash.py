"""Comprehensive unit and integration tests for LOCA's trash manager and safe delete tools.

Prompt 7D: Tests for soft delete, atomic manifest tracking, crash recovery,
reconciliation, safe restoration, controlled/critical permissions, and permanent emptying.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import stat
import time
from typing import Any
import pytest

from loca.agents.file_agent import FileAgent, LastResultEntry
from loca.agents.file_ops import FileOpError, check_protected_path, resolve_folder
from loca.agents.file_search import normalize_where, scan
from loca.agents.trash import (
    TrashError,
    TrashItem,
    TrashManager,
    format_size,
    set_trash_override,
    trash_root_for,
)
from loca.core.models import Level, ToolCall
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag


@pytest.fixture(autouse=True)
def trash_isolation(tmp_path):
    """Isolates trash tests into tmp_path and restores override afterwards."""
    fake_trash = tmp_path / "LOCA-Trash"
    set_trash_override(fake_trash)
    yield fake_trash
    set_trash_override(None)


def test_delete_normal_flow_and_manifest(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "report.pdf"
    content = b"PDF data here"
    f.write_bytes(content)

    mgr = TrashManager(trash_root_override=tmp_path / "trash")
    st = f.stat()
    entry = LastResultEntry(path=f, size=st.st_size, mtime_ns=st.st_mtime_ns, is_dir=False)

    item, msg = mgr.delete(entry)

    assert not f.exists()
    assert (mgr.trash_root_override / item.trash_name).exists()
    assert (mgr.trash_root_override / item.trash_name).read_bytes() == content
    assert item.status == "stored"
    assert "Moved 'report.pdf'" in msg
    assert "to LOCA's trash" in msg

    # Manifest validation
    manifest_file = mgr.trash_root_override / "manifest.json"
    assert manifest_file.exists()
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert data[0]["id"] == item.id
    assert data[0]["trash_name"] == item.trash_name
    assert data[0]["status"] == "stored"
    assert data[0]["size"] == len(content)


def test_delete_stale_source_refused(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "doc.txt"
    f.write_bytes(b"v1")

    mgr = TrashManager(trash_root_override=tmp_path / "trash")
    entry = LastResultEntry(path=f, size=2, mtime_ns=f.stat().st_mtime_ns, is_dir=False)

    # Modify file externally
    f.write_bytes(b"v2 modified")

    with pytest.raises(TrashError, match="That file changed since the search"):
        mgr.delete(entry)

    assert f.exists()
    assert f.read_bytes() == b"v2 modified"


def test_delete_protected_and_invalid_sources_refused(tmp_path):
    mgr = TrashManager(trash_root_override=tmp_path / "trash")

    # Folder source refused
    d = tmp_path / "subfolder"
    d.mkdir()
    dir_entry = LastResultEntry(path=d, size=0, mtime_ns=0, is_dir=True)
    with pytest.raises(TrashError, match="Only files can be deleted"):
        mgr.delete(dir_entry)

    # Protected location (Windows directory)
    win_file = Path("C:\\Windows\\System32\\notepad.exe")
    if win_file.exists():
        st = win_file.stat()
        win_entry = LastResultEntry(path=win_file, size=st.st_size, mtime_ns=st.st_mtime_ns, is_dir=False)
        with pytest.raises(TrashError, match="Cannot modify"):
            mgr.delete(win_entry)


def test_delete_creation_failure_leaves_source_untouched(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "important.docx"
    f.write_bytes(b"critical data")

    mgr = TrashManager(trash_root_override=tmp_path / "trash")
    entry = LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)

    # Simulate mkdir failure
    def fake_mkdir(*args, **kwargs):
        raise OSError("Access denied to create folder")

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)

    with pytest.raises(TrashError, match="Cannot create trash folder"):
        mgr.delete(entry)

    # MUST assert source still exists intact!
    assert f.exists()
    assert f.read_bytes() == b"critical data"


def test_delete_failure_reconciles_cleanly(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "file.txt"
    f.write_bytes(b"content")

    mgr = TrashManager(trash_root_override=tmp_path / "trash")
    entry = LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)

    orig_replace = os.replace

    def fake_replace(src, dst):
        if "manifest.json" in str(dst):
            return orig_replace(src, dst)
        raise OSError("Simulated hardware error during move")

    monkeypatch.setattr(os, "replace", fake_replace)

    with pytest.raises(TrashError, match="Failed to move 'file.txt' to trash"):
        mgr.delete(entry)

    # Assert source is untouched
    assert f.exists()
    assert f.read_bytes() == b"content"

    # Manifest should NOT contain phantom entry
    items = mgr.read_manifest(mgr.trash_root_override)
    assert len(items) == 0


def test_list_items_repairs_moving_entries(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    # Case 1: moving entry whose file EXISTS in trash -> should repair to stored
    f_in_trash = trash_dir / "12345678__existing.txt"
    f_in_trash.write_bytes(b"in trash")
    entry_existing = {
        "id": "12345678",
        "original_path": str(tmp_path / "existing.txt"),
        "trash_name": "12345678__existing.txt",
        "size": len(b"in trash"),
        "mtime_ns": 1000,
        "deleted_at": "2026-11-18 10:00",
        "status": "moving",
    }

    # Case 2: moving entry whose file is MISSING -> should be pruned
    entry_missing = {
        "id": "abcdef01",
        "original_path": str(tmp_path / "missing.txt"),
        "trash_name": "abcdef01__missing.txt",
        "size": 50,
        "mtime_ns": 2000,
        "deleted_at": "2026-11-18 10:01",
        "status": "moving",
    }

    mgr.write_manifest_atomic(trash_dir, [entry_existing, entry_missing])

    items = mgr.list_items()
    assert len(items) == 1
    assert items[0].id == "12345678"
    assert items[0].status == "stored"

    # Verify manifest was updated on disk
    saved = mgr.read_manifest(trash_dir)
    assert len(saved) == 1
    assert saved[0]["id"] == "12345678"
    assert saved[0]["status"] == "stored"


def test_orphan_files_listed_as_unknown_origin_and_never_touched(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    # Stored item in manifest
    stored_file = trash_dir / "11112222__real.txt"
    stored_file.write_bytes(b"real")
    mgr.write_manifest_atomic(trash_dir, [{
        "id": "11112222",
        "original_path": str(tmp_path / "real.txt"),
        "trash_name": "11112222__real.txt",
        "size": 4,
        "mtime_ns": 1000,
        "deleted_at": "2026-11-18 10:00",
        "status": "stored",
    }])

    # Orphan file on disk not in manifest
    orphan = trash_dir / "mysterious_file.dat"
    orphan.write_bytes(b"orphan data")

    items = mgr.list_items()
    assert len(items) == 2
    orphan_items = [it for it in items if it.status == "orphan"]
    assert len(orphan_items) == 1
    assert orphan_items[0].trash_name == "mysterious_file.dat"

    # Restoring orphan is refused
    with pytest.raises(TrashError, match="unknown origin"):
        mgr.restore(orphan_items[0])

    # Emptying never touches orphan
    mgr.empty()
    assert not stored_file.exists()
    # Orphan MUST still exist!
    assert orphan.exists()
    assert orphan.read_bytes() == b"orphan data"


def test_corrupt_manifest_renamed_not_overwritten(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    manifest_file = trash_dir / "manifest.json"
    manifest_file.write_text("{corrupt-json-data!!", encoding="utf-8")

    items = mgr.read_manifest(trash_dir)
    assert items == []

    # Corrupt file must have been preserved as manifest.corrupt-<timestamp>.json
    corrupt_backups = list(trash_dir.glob("manifest.corrupt-*.json"))
    assert len(corrupt_backups) == 1
    assert corrupt_backups[0].read_text(encoding="utf-8") == "{corrupt-json-data!!"


def test_restore_original_and_custom_folder(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "notes.txt"
    f.write_bytes(b"my notes")

    trash_dir = tmp_path / "trash"
    mgr = TrashManager(trash_root_override=trash_dir)
    entry = LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    item, _ = mgr.delete(entry)

    # 1. Restore to original folder
    res_msg = mgr.restore(item)
    assert "Restored 'notes.txt'" in res_msg
    assert f.exists()
    assert f.read_bytes() == b"my notes"
    assert not (trash_dir / item.trash_name).exists()
    assert mgr.read_manifest(trash_dir) == []

    # 2. Delete again and restore to custom folder
    entry2 = LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    item2, _ = mgr.delete(entry2)
    alt_dir = tmp_path / "alt_dest"
    alt_dir.mkdir()

    res_alt = mgr.restore(item2, to=str(alt_dir))
    assert "Restored 'notes.txt'" in res_alt
    assert (alt_dir / "notes.txt").exists()
    assert (alt_dir / "notes.txt").read_bytes() == b"my notes"


def test_restore_refuses_overwrite_and_missing_folder(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "file.txt"
    f.write_bytes(b"version in trash")

    trash_dir = tmp_path / "trash"
    mgr = TrashManager(trash_root_override=trash_dir)
    entry = LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    item, _ = mgr.delete(entry)

    # Recreate file at original location
    f.write_bytes(b"new version created while in trash")

    with pytest.raises(TrashError, match="already exists"):
        mgr.restore(item)

    # File in original folder must be intact
    assert f.read_bytes() == b"new version created while in trash"
    # Trash item must still exist
    assert (trash_dir / item.trash_name).exists()


def test_empty_single_item_and_all(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    work = tmp_path / "work"
    work.mkdir()
    f1 = work / "a.txt"
    f1.write_bytes(b"a" * 100)
    f2 = work / "b.txt"
    f2.write_bytes(b"b" * 200)

    item1, _ = mgr.delete(LastResultEntry(f1, 100, f1.stat().st_mtime_ns, False))
    item2, _ = mgr.delete(LastResultEntry(f2, 200, f2.stat().st_mtime_ns, False))

    # Empty single item
    del_count, freed, failed = mgr.empty(item=item1)
    assert del_count == 1
    assert freed == 100
    assert not (trash_dir / item1.trash_name).exists()
    assert (trash_dir / item2.trash_name).exists()

    # Empty all remaining
    del_all, freed_all, failed_all = mgr.empty()
    assert del_all == 1
    assert freed_all == 200
    assert not (trash_dir / item2.trash_name).exists()
    assert len(mgr.read_manifest(trash_dir)) == 0


def test_empty_refuses_paths_outside_trash_folder(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    outside_file = tmp_path / "important_outside.txt"
    outside_file.write_bytes(b"do not delete")

    # Tampered manifest pointing outside trash folder
    tampered_entry = {
        "id": "tamper01",
        "original_path": str(outside_file),
        "trash_name": "../important_outside.txt",
        "size": len(b"do not delete"),
        "mtime_ns": 1000,
        "deleted_at": "2026-11-18 10:00",
        "status": "stored",
    }
    mgr.write_manifest_atomic(trash_dir, [tampered_entry])

    with pytest.raises(TrashError, match="Security violation: path escapes trash folder"):
        mgr.empty()

    # Outside file MUST remain intact!
    assert outside_file.exists()
    assert outside_file.read_bytes() == b"do not delete"


def test_empty_stops_cleanly_on_stop_flag(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)

    work = tmp_path / "work"
    work.mkdir()
    for i in range(5):
        f = work / f"file_{i}.txt"
        f.write_bytes(b"data")
        mgr.delete(LastResultEntry(f, 4, f.stat().st_mtime_ns, False))

    stop_flag = StopFlag()
    stop_flag.request_stop()

    count, freed, failed = mgr.empty(stop_flag=stop_flag)
    assert count == 0
    # Files remain in trash
    assert len(mgr.read_manifest(trash_dir)) == 5


def test_names_with_spaces_dots_brackets_and_duplicates(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f1 = work / "My File (1) [Final].tar.gz"
    f1.write_bytes(b"data1")

    mgr = TrashManager(trash_root_override=tmp_path / "trash")
    item1, _ = mgr.delete(LastResultEntry(f1, 5, f1.stat().st_mtime_ns, False))

    # Recreate same name
    f1.write_bytes(b"data2")
    item2, _ = mgr.delete(LastResultEntry(f1, 5, f1.stat().st_mtime_ns, False))

    # Different trash names and IDs
    assert item1.id != item2.id
    assert item1.trash_name != item2.trash_name
    assert item1.trash_name.endswith("__My File (1) [Final].tar.gz")
    assert item2.trash_name.endswith("__My File (1) [Final].tar.gz")


def test_orchestrator_confirmation_lifecycle_with_trash_tools(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    f = work / "delete_me.txt"
    f.write_bytes(b"secret bytes")

    trash_dir = tmp_path / "trash"
    mgr = TrashManager(trash_root_override=trash_dir)
    agent = FileAgent(trash_manager=mgr)
    agent._last_results = [LastResultEntry(f, 12, f.stat().st_mtime_ns, False)]

    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    # 1. "no" cancels delete_result, file remains
    res1 = orch.execute(ToolCall("delete_result", args={"n": 1}))
    assert orch.confirmations.has_pending() is True
    assert "Move 'delete_me.txt' (12 B)" in res1.message
    assert "You can restore it until the trash is emptied." in res1.message

    res_no = orch.resolve_confirmation("no")
    assert res_no.ok is False
    assert f.exists()
    assert len(mgr.list_items()) == 0

    # 2. Other text cancels
    orch.execute(ToolCall("delete_result", args={"n": 1}))
    orch.resolve_confirmation("nope")
    assert f.exists()

    # 3. Empty line cancels
    orch.execute(ToolCall("delete_result", args={"n": 1}))
    orch.resolve_confirmation("")
    assert f.exists()

    # 4. Expiry cancels
    orch.execute(ToolCall("delete_result", args={"n": 1}))
    act = orch.confirmations.get_pending()
    assert act is not None
    object.__setattr__(act, "created_at", time.monotonic() - 35.0)
    res_exp = orch.resolve_confirmation("yes")
    assert res_exp.ok is False
    assert f.exists()

    # 5. Exact "yes" executes delete_result
    orch.execute(ToolCall("delete_result", args={"n": 1}))
    res_yes = orch.resolve_confirmation("yes")
    assert res_yes.ok is True
    assert not f.exists()
    assert "Moved 'delete_me.txt' (12 B) to LOCA's trash" in res_yes.message

    # 6. list_trash is SAFE, runs without prompt
    res_list = orch.execute(ToolCall("list_trash", args={}))
    assert res_list.ok is True
    assert orch.confirmations.has_pending() is False
    assert "1. delete_me.txt  12 B" in res_list.message

    # 7. restore_trash_item is CONTROLLED, runs without prompt
    res_restore = orch.execute(ToolCall("restore_trash_item", args={"n": 1}))
    assert res_restore.ok is True
    assert orch.confirmations.has_pending() is False
    assert f.exists()

    # 8. empty_trash without n when trash is empty (Repair 7D-R)
    agent._last_trash_items = []
    res_empty_err = orch.execute(ToolCall("empty_trash", args={"n": 0}))
    assert orch.confirmations.has_pending() is True
    assert "LOCA's trash is empty. Nothing will be deleted." in res_empty_err.message
    res_empty_conf = orch.resolve_confirmation("yes")
    assert res_empty_conf.ok is True
    assert "The trash is already empty." in res_empty_conf.message

    # 9. empty_trash with n when no list_trash was run (Repair 7D-R)
    res_empty_n_err = orch.execute(ToolCall("empty_trash", args={"n": 1}))
    assert orch.confirmations.has_pending() is True
    assert "Item numbers come from 'show trash'. Run it first." in res_empty_n_err.message
    res_empty_n_conf = orch.resolve_confirmation("yes")
    assert res_empty_n_conf.ok is False
    assert "Run 'show trash' first." in res_empty_n_conf.message


def test_empty_trash_confirmations_with_and_without_n(tmp_path):
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir()
    mgr = TrashManager(trash_root_override=trash_dir)
    agent = FileAgent(trash_manager=mgr)

    work = tmp_path / "work"
    work.mkdir()
    f1 = work / "a.log"
    f1.write_bytes(b"a" * 1024)
    item1, _ = mgr.delete(LastResultEntry(f1, 1024, f1.stat().st_mtime_ns, False))

    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    # Populate trash list
    agent.list_trash()

    # With n=1
    res_single = orch.execute(ToolCall("empty_trash", args={"n": 1}))
    assert orch.confirmations.has_pending() is True
    assert "PERMANENTLY delete 'a.log' (1.0 KB) from LOCA's trash. This cannot be undone." in res_single.message
    orch.resolve_confirmation("no")

    # Without n (all items)
    res_all = orch.execute(ToolCall("empty_trash", args={"n": 0}))
    assert orch.confirmations.has_pending() is True
    assert "PERMANENTLY delete ALL 1 items (1.0 KB) from LOCA's trash. This cannot be undone." in res_all.message
    orch.resolve_confirmation("no")


def test_compound_commands_with_trash_tools_refused(tmp_path):
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    # delete_result in compound refused upfront
    results, skipped = orch.run_calls([
        ToolCall("list_trash", args={}),
        ToolCall("delete_result", args={"n": 1}),
    ])
    assert len(results) == 1
    assert results[0].ok is False
    assert "A command that needs confirmation must be sent on its own" in results[0].message
    assert skipped == 1

    # empty_trash in compound refused upfront
    results2, skipped2 = orch.run_calls([
        ToolCall("empty_trash", args={"n": 0}),
        ToolCall("list_trash", args={}),
    ])
    assert len(results2) == 1
    assert results2[0].ok is False
    assert "A command that needs confirmation must be sent on its own" in results2[0].message


def test_disabled_trash_tools_blocked(tmp_path):
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        disabled_tools=("delete_result", "list_trash", "restore_trash_item", "empty_trash"),
        stop_flag=StopFlag(),
    )

    for tool in ("delete_result", "list_trash", "restore_trash_item", "empty_trash"):
        res = orch.execute(ToolCall(tool, args={"n": 1, "to": ""}))
        assert res.ok is False
        assert "has been disabled" in res.message


def test_path_improvements_alias_plus_subfolder(tmp_path, monkeypatch):
    prof = tmp_path / "Profile"
    prof.mkdir()
    docs = prof / "Documents"
    docs.mkdir()
    scratch = docs / "scratch"
    scratch.mkdir()
    (scratch / "test.txt").write_bytes(b"hello")

    monkeypatch.setenv("USERPROFILE", str(prof))

    # 1. Alias plus subfolder with backslash
    resolved1 = normalize_where("documents\\scratch", user_profile=prof)
    assert resolved1 == scratch.resolve()

    # 2. Alias plus subfolder with forward slash
    resolved2 = normalize_where("documents/scratch", user_profile=prof)
    assert resolved2 == scratch.resolve()

    # 3. Traversal '..' refused
    with pytest.raises(ValueError, match="Parent directory traversal"):
        normalize_where("documents\\..\\scratch", user_profile=prof)

    # 4. Traversal without slash
    with pytest.raises(ValueError, match="Parent directory traversal"):
        normalize_where("documents/../Profile", user_profile=prof)

    # 5. Non-alias relative path gives plain message
    with pytest.raises(ValueError, match="Use an alias"):
        normalize_where("random\\folder", user_profile=prof)

    # 6. Protected subfolder refused (e.g. LOCA-Trash subfolder)
    trash_sub = docs / "LOCA-Trash"
    trash_sub.mkdir()
    with pytest.raises(ValueError, match="Cannot modify LOCA trash location"):
        normalize_where("documents\\LOCA-Trash", user_profile=prof)


def test_find_files_skips_loca_trash_folder(tmp_path):
    work = tmp_path / "search_root"
    work.mkdir()
    (work / "normal.txt").write_bytes(b"normal file")

    trash_sub = work / "LOCA-Trash"
    trash_sub.mkdir()
    (trash_sub / "trashed.txt").write_bytes(b"should be skipped")

    res = scan(root=work, force_exclude=True)
    paths = [m.path for m in res.matches]
    assert any("normal.txt" in p for p in paths)
    assert not any("trashed.txt" in p for p in paths)
    assert not any("LOCA-Trash" in p for p in paths)


def test_security_audit_confinement():
    project_root = Path(__file__).resolve().parent.parent
    loca_dir = project_root / "loca"
    py_files = list(loca_dir.rglob("*.py"))

    # 1. subprocess ONLY in launcher.py or action_runner.py
    for p in py_files:
        text = p.read_text(encoding="utf-8")
        if p.name not in ("launcher.py", "action_runner.py"):
            assert "subprocess" not in text, f"subprocess found in {p}"

    # 2. No os.system, os.startfile, eval(, exec(, shell=True, winreg, shutil.rmtree
    banned = [
        r"\bos\.system\b",
        r"\bos\.startfile\b",
        r"\beval\(",
        r"\bexec\(",
        r"shell\s*=\s*True",
        r"\bwinreg\b",
        r"\bshutil\.rmtree\b",
    ]
    import re
    for b in banned:
        for p in py_files:
            text = p.read_text(encoding="utf-8")
            assert not re.search(b, text), f"Banned pattern {b} found in {p}"

    # 3. os.remove / os.unlink ONLY in file_ops.py and trash.py
    allowed_remove_files = {"file_ops.py", "trash.py"}
    for p in py_files:
        text = p.read_text(encoding="utf-8")
        if p.name not in allowed_remove_files:
            assert not re.search(r"\bos\.(remove|unlink)\b", text), f"os.remove/unlink found in {p}"
