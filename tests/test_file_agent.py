"""Unit and integration tests for loca/agents/file_agent.py.

Covers FileAgent tools (find_files, file_info, list_folder, reveal_result, open_result),
in-memory results retention, path re-validation, hard-coded extension deny list,
safety levels, disabled tool enforcement, RuleParser integration, and security scans.
Built in Prompt 7A.
"""

from datetime import datetime
import os
from pathlib import Path
import re
import pytest

from loca.agents.file_agent import FileAgent
from loca.agents.file_search import FileMatch, ScanResult
from loca.agents.launcher import LaunchError
from loca.core.models import Decision, Level, Result, ToolCall
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.utils.config import HARDCODED_DENY_EXTENSIONS, FilesConfig, Settings


def test_file_agent_descriptions_and_levels():
    agent = FileAgent()
    tools = agent.tools()
    assert len(tools) == 13

    levels = {t.name: t.level for t in tools}
    assert levels["find_files"] == Level.SAFE
    assert levels["file_info"] == Level.SAFE
    assert levels["list_folder"] == Level.SAFE
    assert levels["reveal_result"] == Level.CONTROLLED
    assert levels["open_result"] == Level.CONTROLLED
    assert levels["create_folder"] == Level.CONTROLLED
    assert levels["copy_result"] == Level.CONTROLLED
    assert levels["move_result"] == Level.CRITICAL
    assert levels["rename_result"] == Level.CRITICAL
    assert levels["delete_result"] == Level.CRITICAL
    assert levels["list_trash"] == Level.SAFE
    assert levels["restore_trash_item"] == Level.CONTROLLED
    assert levels["empty_trash"] == Level.CRITICAL

    for t in tools:
        assert len(t.description) >= 20, f"Tool {t.name} description under 20 chars"
        for p in t.params:
            assert len(p.description) >= 20, f"Tool {t.name} param {p.name} description under 20 chars"


def test_find_files_formatting_and_last_results(tmp_path):
    f1 = tmp_path / "big_archive.iso"
    f1.write_bytes(b"x" * (1024 * 1024 * 512))  # ~512 MB
    f2 = tmp_path / "document.pdf"
    f2.write_bytes(b"y" * (1024 * 1024 * 5))    # ~5 MB

    match1 = FileMatch(path=str(f1.resolve()), size=f1.stat().st_size, mtime=f1.stat().st_mtime)
    match2 = FileMatch(path=str(f2.resolve()), size=f2.stat().st_size, mtime=f2.stat().st_mtime)

    def fake_scanner(**kwargs):
        return ScanResult(
            matches=[match1, match2],
            entries_seen=120,
            folders_skipped=2,
            permission_errors=0,
            status="complete",
            elapsed_seconds=0.45,
        )

    agent = FileAgent(scanner=fake_scanner)
    res = agent.find_files(where=str(tmp_path))
    assert res.ok is True
    assert "1. 512.0 MB" in res.message or "1. 512 MB" in res.message
    assert "2. 5.0 MB" in res.message
    assert "Showing 2 of 2 matches." in res.message
    assert "Complete: scanned 120 entries in 0.5 s." in res.message
    assert "Say 'show result N in folder' or 'open result N'." in res.message

    # Verify last results list updated in memory
    assert agent.last_results() == [str(f1.resolve()), str(f2.resolve())]

    # Verify a new search replaces in-memory results
    def fake_scanner_empty(**kwargs):
        return ScanResult(
            matches=[],
            entries_seen=50,
            folders_skipped=0,
            permission_errors=0,
            status="complete",
            elapsed_seconds=0.1,
        )

    agent.scanner = fake_scanner_empty
    res_empty = agent.find_files(where=str(tmp_path))
    assert res_empty.ok is True
    assert "No matching files found." in res_empty.message
    assert agent.last_results() == []


def test_file_info_and_list_folder(tmp_path):
    agent = FileAgent()

    test_file = tmp_path / "sample.txt"
    test_file.write_text("Hello World", encoding="utf-8")
    sub_dir = tmp_path / "sub_folder"
    sub_dir.mkdir()

    # file_info on file
    res_f = agent.file_info(str(test_file.resolve()))
    assert res_f.ok is True
    assert "Type: file" in res_f.message
    assert "Size: 11 bytes" in res_f.message
    assert "Modified:" in res_f.message

    # file_info on folder
    res_d = agent.file_info(str(sub_dir.resolve()))
    assert res_d.ok is True
    assert "Type: folder" in res_d.message

    # file_info on missing
    res_missing = agent.file_info(str((tmp_path / "missing.txt").resolve()))
    assert res_missing.ok is False
    assert "does not exist" in res_missing.message

    # list_folder
    res_list = agent.list_folder(str(tmp_path.resolve()))
    assert res_list.ok is True
    assert f"Contents of {tmp_path.resolve()}" in res_list.message
    assert "[DIR]  sub_folder" in res_list.message
    assert "[FILE] sample.txt (11 B)" in res_list.message


def test_reveal_result_lifecycle(tmp_path):
    sample1 = tmp_path / "report.pdf"
    sample1.write_bytes(b"content1")
    sample2 = tmp_path / "deleted.pdf"
    sample2.write_bytes(b"content2")

    reveal_calls = []
    def fake_reveal(path):
        reveal_calls.append(path)

    agent = FileAgent(launcher_reveal=fake_reveal)

    # 1. No last list
    res_no_list = agent.reveal_result(n=1)
    assert res_no_list.ok is False
    assert "No search results available" in res_no_list.message

    # Populate results
    agent._last_results = [str(sample1.resolve()), str(sample2.resolve())]

    # 2. Out of range (0 or > len)
    res_out1 = agent.reveal_result(n=0)
    assert res_out1.ok is False
    assert "out of range" in res_out1.message

    res_out2 = agent.reveal_result(n=3)
    assert res_out2.ok is False
    assert "out of range" in res_out2.message

    # 3. Path deleted after scan
    sample2.unlink()
    res_del = agent.reveal_result(n=2)
    assert res_del.ok is False
    assert "file no longer exists" in res_del.message
    assert len(reveal_calls) == 0

    # 4. Success call
    res_ok = agent.reveal_result(n=1)
    assert res_ok.ok is True
    assert res_ok.needs_device_check is True
    assert "Showing 'report.pdf' (result 1) in its folder (needs verification on your device)." in res_ok.message
    assert reveal_calls == [str(sample1.resolve())]


def test_open_result_extension_safety(tmp_path):
    open_calls = []
    def fake_open(path):
        open_calls.append(path)

    # Settings allowed list: pdf, txt. Executable exe intentionally included in settings by user.
    from loca.utils.config import AppsConfig, BrainConfig, NetworkConfig, ToolsConfig
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
        tools=ToolsConfig(),
        apps=AppsConfig(),
        files=FilesConfig(
            excluded_dirs=("Windows",),
            open_allowed_extensions=("pdf", "txt", "exe"),  # exe maliciously or mistakenly added
        ),
    )

    agent = FileAgent(launcher_open=fake_open, settings=settings)

    pdf_file = tmp_path / "document.pdf"
    pdf_file.write_bytes(b"pdf")

    exe_file = tmp_path / "malicious.exe"
    exe_file.write_bytes(b"exe")

    disallowed_file = tmp_path / "image.raw"
    disallowed_file.write_bytes(b"raw")

    agent._last_results = [str(pdf_file.resolve()), str(exe_file.resolve()), str(disallowed_file.resolve())]

    # Success: allowed extension .pdf
    res_pdf = agent.open_result(n=1)
    assert res_pdf.ok is True
    assert res_pdf.needs_device_check is True
    assert "Opening 'document.pdf' (result 1) with its default application (needs verification on your device)." in res_pdf.message
    assert open_calls == [str(pdf_file.resolve())]

    # Blocked: hard-coded deny list wins over settings for .exe
    open_calls.clear()
    res_exe = agent.open_result(n=2)
    assert res_exe.ok is False
    assert "permanently blocked for safety" in res_exe.message
    assert len(open_calls) == 0

    # Blocked: disallowed extension not in open_allowed_extensions
    res_raw = agent.open_result(n=3)
    assert res_raw.ok is False
    assert "not in allowed extensions" in res_raw.message
    assert len(open_calls) == 0


def test_orchestrator_controlled_level_no_prompt(tmp_path):
    sample = tmp_path / "test.txt"
    sample.write_bytes(b"data")

    agent = FileAgent(launcher_reveal=lambda p: None, launcher_open=lambda p: None)
    agent._last_results = [str(sample.resolve())]

    reg = Registry()
    reg.register_agent(agent)

    # PermissionPolicy default confirm_controlled=False -> Decision.ALLOW
    policy = PermissionPolicy(confirm_controlled=False)
    orchestrator = Orchestrator(registry=reg, policy=policy, stop_flag=StopFlag())

    call_reveal = ToolCall(tool="reveal_result", args={"n": 1})
    result = orchestrator.execute(call_reveal)
    assert result.ok is True
    assert "Showing 'test.txt' (result 1) in its folder" in result.message


def test_rule_parser_file_phrases_round_trip():
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)

    parser = RuleParser(reg)
    assert parser.self_check() == []

    # Float placeholder followed by literal
    calls1 = parser.parse("find files larger than 205 mb")
    assert calls1 is not None and len(calls1) == 1
    assert calls1[0].tool == "find_files"
    assert calls1[0].args == {"min_size_mb": "205"}

    calls2 = parser.parse("find files bigger than 15.5 mb")
    assert calls2 is not None and len(calls2) == 1
    assert calls2[0].tool == "find_files"
    assert calls2[0].args == {"min_size_mb": "15.5"}

    # Name contains
    calls3 = parser.parse("find files named invoice")
    assert calls3 is not None and len(calls3) == 1
    assert calls3[0].tool == "find_files"
    assert calls3[0].args == {"name_contains": "invoice"}

    # Reveal result
    calls4 = parser.parse("show result 2 in folder")
    assert calls4 is not None and len(calls4) == 1
    assert calls4[0].tool == "reveal_result"
    assert calls4[0].args == {"n": "2"}

    # Open result
    calls5 = parser.parse("open result 1")
    assert calls5 is not None and len(calls5) == 1
    assert calls5[0].tool == "open_result"
    assert calls5[0].args == {"n": "1"}


def test_find_files_status_incomplete_banner_top_and_bottom(tmp_path):
    f1 = tmp_path / "file1.dat"
    f1.write_bytes(b"data1")
    match = FileMatch(path=str(f1.resolve()), size=5, mtime=1700000000.0)

    def fake_incomplete_scanner(**kwargs):
        return ScanResult(
            matches=[match],
            entries_seen=1234,
            folders_skipped=5,
            permission_errors=0,
            status="time_capped",
            elapsed_seconds=20.0,
            dev_folders_skipped=5,
        )

    agent = FileAgent(scanner=fake_incomplete_scanner)
    res = agent.find_files(where=str(tmp_path))
    assert res.ok is True
    lines = res.message.splitlines()

    expected_warning = (
        "INCOMPLETE RESULT: stopped after 20 seconds. "
        "Scanned 1,234 entries; larger files may exist in places not reached. "
        "Narrow the search or raise time_limit_seconds."
    )
    # FIRST line must be the incomplete banner
    assert lines[0] == expected_warning
    # The same warning must also be at the bottom (before the dev skip / instructions footer)
    assert expected_warning in lines[3:]
    assert "Skipped 5 developer folders (set include_dev_folders=yes to include them)." in res.message


def test_find_files_status_complete(tmp_path):
    f1 = tmp_path / "file1.dat"
    f1.write_bytes(b"data1")
    match = FileMatch(path=str(f1.resolve()), size=5, mtime=1700000000.0)

    def fake_complete_scanner(**kwargs):
        return ScanResult(
            matches=[match],
            entries_seen=45,
            folders_skipped=0,
            permission_errors=0,
            status="complete",
            elapsed_seconds=1.2,
            dev_folders_skipped=0,
        )

    agent = FileAgent(scanner=fake_complete_scanner)
    res = agent.find_files(where=str(tmp_path))
    assert res.ok is True
    assert "INCOMPLETE RESULT" not in res.message
    assert "Complete: scanned 45 entries in 1.2 s." in res.message


def test_time_limit_seconds_bounds_via_registry():
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)

    spec = reg.get("find_files")
    assert spec is not None

    # Bounds: 5 and 60 accepted
    args_5 = reg.validate_args(spec, {"time_limit_seconds": 5})
    assert args_5["time_limit_seconds"] == 5

    args_60 = reg.validate_args(spec, {"time_limit_seconds": 60})
    assert args_60["time_limit_seconds"] == 60

    # 4 is below minimum (5) -> rejected
    from loca.core.registry import ArgError
    with pytest.raises(ArgError, match="below minimum 5"):
        reg.validate_args(spec, {"time_limit_seconds": 4})

    # 61 is above maximum (60) -> rejected
    with pytest.raises(ArgError, match="exceeds maximum 60"):
        reg.validate_args(spec, {"time_limit_seconds": 61})


def test_list_folder_show_modes(tmp_path):
    agent = FileAgent()
    work = tmp_path / "work_list"
    work.mkdir()
    d1 = work / "folder_a"
    d1.mkdir()
    d2 = work / "folder_b"
    d2.mkdir()
    f1 = work / "file_1.txt"
    f1.write_bytes(b"hello")
    f2 = work / "file_2.log"
    f2.write_bytes(b"world")

    # show="all": folders first, then files
    res_all = agent.list_folder(str(work.resolve()), show="all")
    assert res_all.ok is True
    assert "(4 of 4 items):" in res_all.message
    assert "[DIR]  folder_a" in res_all.message
    assert "[FILE] file_1.txt" in res_all.message

    # show="files": only files
    res_files = agent.list_folder(str(work.resolve()), show="files")
    assert res_files.ok is True
    assert "(2 of 2 files):" in res_files.message
    assert "[FILE] file_1.txt" in res_files.message
    assert "[DIR]" not in res_files.message

    # show="folders": only folders
    res_folders = agent.list_folder(str(work.resolve()), show="folders")
    assert res_folders.ok is True
    assert "(2 of 2 folders):" in res_folders.message
    assert "[DIR]  folder_a" in res_folders.message
    assert "[FILE]" not in res_folders.message


def test_settings_dev_folders_validation():
    from loca.utils.config import ConfigError, validate_files_config, AppsConfig, BrainConfig, NetworkConfig, ToolsConfig

    # Non-list dev_folders raises ConfigError
    bad_settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
        tools=ToolsConfig(),
        apps=AppsConfig(),
        files=FilesConfig(
            excluded_dirs=("Windows",),
            open_allowed_extensions=("pdf",),
            dev_folders="not-a-list-or-tuple",  # type: ignore
        ),
    )
    with pytest.raises(ConfigError, match="files.dev_folders"):
        validate_files_config(bad_settings)

    # List with non-string elements raises ConfigError
    bad_settings_items = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
        tools=ToolsConfig(),
        apps=AppsConfig(),
        files=FilesConfig(
            excluded_dirs=("Windows",),
            open_allowed_extensions=("pdf",),
            dev_folders=("valid_folder", 12345),  # type: ignore
        ),
    )
    with pytest.raises(ConfigError, match="files.dev_folders"):
        validate_files_config(bad_settings_items)


def test_file_agent_messages_name_the_file(tmp_path):
    from loca.utils.config import AppsConfig, BrainConfig, NetworkConfig, ToolsConfig
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(True),
        tools=ToolsConfig(),
        apps=AppsConfig(),
        files=FilesConfig(
            excluded_dirs=("Windows",),
            open_allowed_extensions=("docx",),
        ),
    )

    f = tmp_path / "important_contract.docx"
    f.write_bytes(b"content")

    reveal_recorded = []
    open_recorded = []
    agent = FileAgent(
        launcher_reveal=lambda p: reveal_recorded.append(p),
        launcher_open=lambda p: open_recorded.append(p),
        settings=settings,
    )
    agent._last_results = [str(f.resolve())]

    res_reveal = agent.reveal_result(n=1)
    assert res_reveal.ok is True
    assert res_reveal.message == "Showing 'important_contract.docx' (result 1) in its folder (needs verification on your device)."

    res_open = agent.open_result(n=1)
    assert res_open.ok is True
    assert res_open.message == "Opening 'important_contract.docx' (result 1) with its default application (needs verification on your device)."


def test_security_scan_confinement():
    project_root = Path(__file__).resolve().parent.parent
    loca_dir = project_root / "loca"

    # 1. subprocess strictly in launcher.py or action_runner.py
    for py_file in loca_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8", errors="replace")
        rel = py_file.relative_to(project_root)
        if "subprocess" in text and rel not in (Path("loca/agents/launcher.py"), Path("loca/agents/action_runner.py")):
            pytest.fail(f"subprocess imported outside launcher.py and action_runner.py in {rel}")

    # 2. Banned functions: os.system, os.startfile, eval(, exec(, shell=True, winreg
    banned = ["os.system", "os.startfile", "eval(", "exec(", "shell=True", "winreg"]
    for py_file in loca_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8", errors="replace")
        rel = py_file.relative_to(project_root)
        for b in banned:
            assert b not in text, f"Banned pattern '{b}' found in {rel}"

    # 3. No open( for reading content in file_search.py, file_agent.py or file_ops.py
    for fname in ("file_search.py", "file_agent.py", "file_ops.py"):
        target_file = loca_dir / "agents" / fname
        assert target_file.exists()
        text = target_file.read_text(encoding="utf-8")
        assert not re.search(r"\bopen\(", text), f"Found open( call in {fname}"


def test_stale_result_detection(tmp_path):
    import time
    f = tmp_path / "stale_target.txt"
    f.write_bytes(b"initial data")
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    from loca.agents.file_agent import LastResultEntry
    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    ]

    # 1. Size change
    f.write_bytes(b"initial data modified with more bytes")
    res_size = agent.copy_result(n=1, to=str(dst_dir))
    assert res_size.ok is False
    assert "That file changed since the search. Run the search again." in res_size.message

    # Reset size and mtime
    f.write_bytes(b"initial data")
    st = f.stat()
    agent._last_results = [
        LastResultEntry(path=f, size=st.st_size, mtime_ns=st.st_mtime_ns, is_dir=False)
    ]

    # 2. mtime change
    new_mtime = time.time() + 100.0
    os.utime(f, (new_mtime, new_mtime))
    res_mtime = agent.move_result(n=1, to=str(dst_dir))
    assert res_mtime.ok is False
    assert "That file changed since the search. Run the search again." in res_mtime.message

    # 3. File deleted
    f.unlink()
    res_del = agent.rename_result(n=1, new_name="new.txt")
    assert res_del.ok is False
    assert "That file changed since the search. Run the search again." in res_del.message


def test_list_folder_populates_last_results_and_blocks_folders(tmp_path):
    work = tmp_path / "work_list_feed"
    work.mkdir()
    sub_dir = work / "alpha_dir"
    sub_dir.mkdir()
    sample_file = work / "beta_file.txt"
    sample_file.write_bytes(b"file content")
    dst = tmp_path / "dst_list"
    dst.mkdir()

    agent = FileAgent()
    res = agent.list_folder(str(work))
    assert res.ok is True
    assert len(agent._last_results) == 2

    # Folders are shown first: entry 1 is alpha_dir (is_dir=True), entry 2 is beta_file.txt (is_dir=False)
    assert agent._last_results[0].is_dir is True
    assert agent._last_results[0].path.name == "alpha_dir"
    assert agent._last_results[1].is_dir is False
    assert agent._last_results[1].path.name == "beta_file.txt"

    # Attempting to copy, move, or rename the folder result must be refused
    res_copy_dir = agent.copy_result(n=1, to=str(dst))
    assert res_copy_dir.ok is False
    assert "Only files can be copied, moved or renamed." in res_copy_dir.message

    res_move_dir = agent.move_result(n=1, to=str(dst))
    assert res_move_dir.ok is False
    assert "Only files can be copied, moved or renamed." in res_move_dir.message

    res_rename_dir = agent.rename_result(n=1, new_name="new_dir_name")
    assert res_rename_dir.ok is False
    assert "Only files can be copied, moved or renamed." in res_rename_dir.message

    # Operating on the file result succeeds
    res_copy_file = agent.copy_result(n=2, to=str(dst))
    assert res_copy_file.ok is True
    assert "Copied 'beta_file.txt'" in res_copy_file.message
    assert (dst / "beta_file.txt").exists()


def test_last_results_in_place_updates(tmp_path):
    work = tmp_path / "work_in_place"
    work.mkdir()
    f1 = work / "file1.txt"
    f1.write_bytes(b"data1")
    f2 = work / "file2.txt"
    f2.write_bytes(b"data2")
    dst = tmp_path / "dst_in_place"
    dst.mkdir()
    dst2 = tmp_path / "dst2_in_place"
    dst2.mkdir()

    from loca.agents.file_agent import LastResultEntry
    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f1, size=f1.stat().st_size, mtime_ns=f1.stat().st_mtime_ns, is_dir=False),
        LastResultEntry(path=f2, size=f2.stat().st_size, mtime_ns=f2.stat().st_mtime_ns, is_dir=False),
    ]

    # copy_result does NOT modify _last_results
    agent.copy_result(n=1, to=str(dst))
    assert agent._last_results[0].path == f1

    # move_result updates entry in place
    res_move = agent.move_result(n=1, to=str(dst2))
    assert res_move.ok is True
    assert agent._last_results[0].path == dst2 / "file1.txt"
    assert (dst2 / "file1.txt").exists()

    # rename_result updates entry in place
    res_rename = agent.rename_result(n=2, new_name="file2_renamed.txt")
    assert res_rename.ok is True
    assert agent._last_results[1].path == work / "file2_renamed.txt"
    assert (work / "file2_renamed.txt").exists()


def test_parser_case_preservation_for_rename():
    from loca.core.parser import RuleParser
    from loca.core.registry import Registry
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)
    parser = RuleParser(reg)

    calls = parser.parse("rename result 3 to Report_Final.PDF")
    assert calls is not None and len(calls) == 1
    assert calls[0].tool == "rename_result"
    assert calls[0].args["n"] == "3"
    assert calls[0].args["new_name"] == "Report_Final.PDF"

    calls2 = parser.parse("copy result 1 to MyCustomDestination")
    assert calls2 is not None and len(calls2) == 1
    assert calls2[0].tool == "copy_result"
    assert calls2[0].args["n"] == "1"
    assert calls2[0].args["to"] == "MyCustomDestination"


def test_shared_size_formatter_consistency(tmp_path):
    """Proves 1,968,000,000 bytes prints the same in the list, move confirmation, and describe text."""
    import time
    import unittest.mock
    from loca.agents.file_ops import format_size
    from loca.agents.file_agent import LastResultEntry
    formatted = format_size(1_968_000_000)
    assert formatted == "1.8 GB"

    agent = FileAgent()
    src_file = tmp_path / "large.iso"
    entry = LastResultEntry(path=src_file, size=1_968_000_000, mtime_ns=0, is_dir=False)
    agent._last_results = [entry]

    desc = agent._describe_move({"n": 1, "to": str(tmp_path)})
    assert desc is not None
    assert "(1.8 GB)" in desc

    desc_del = agent._describe_delete({"n": 1})
    assert desc_del is not None
    assert "(1.8 GB)" in desc_del

    from loca.agents.file_search import FileMatch, ScanResult
    mock_scan = ScanResult(
        matches=[FileMatch(str(src_file), 1_968_000_000, time.time())],
        entries_seen=1,
        folders_skipped=0,
        permission_errors=0,
        status="complete",
        total_matches=1,
    )
    agent = FileAgent(scanner=lambda **kwargs: mock_scan)
    res = agent.find_files(where="documents")
    assert res.ok is True
    assert "1.8 GB" in res.message
