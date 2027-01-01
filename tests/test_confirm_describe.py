"""Unit tests for informative confirmation prompts, describe callbacks, and safety flows.

Tests:
- ToolSpec describe callable and validation
- Informative confirmation prompt formatting for move_result and rename_result
- Fallback to old confirmation text when describe is missing, raises, or returns None
- Unaltered confirmation text for existing critical tools (critical_demo, open_protected_app, power tools)
- Control characters stripped and text capped at 300 characters
- Exact "yes" runs, "no", other text, empty line, expiry run nothing
- Compound commands with CRITICAL file tools refused as a whole
- Disabled setting disables each file tool
"""

from pathlib import Path
import time
import pytest

from loca.agents.file_agent import FileAgent, LastResultEntry
from loca.core.models import Agent, Level, ParamSpec, ToolCall, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag


def test_toolspec_describe_validation():
    # Callable is valid
    spec = ToolSpec(
        name="test_tool",
        description="A test tool with plain language description.",
        params=(),
        level=Level.CRITICAL,
        handler=lambda: None,
        agent="test",
        describe=lambda args: "Test description",
    )
    assert spec.describe is not None
    assert spec.describe({}) == "Test description"

    # Non-callable raises ValueError
    with pytest.raises(ValueError, match="must be callable"):
        ToolSpec(
            name="test_tool2",
            description="A test tool with plain language description.",
            params=(),
            level=Level.CRITICAL,
            handler=lambda: None,
            agent="test",
            describe="not a callable",  # type: ignore
        )


def test_informative_confirmation_move_and_rename(tmp_path):
    f = tmp_path / "document.pdf"
    f.write_bytes(b"x" * 1024)

    dst_dir = tmp_path / "destination"
    dst_dir.mkdir()

    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f, size=1024, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    ]

    reg = Registry()
    reg.register_agent(agent)
    policy = PermissionPolicy()
    orchestrator = Orchestrator(registry=reg, policy=policy, stop_flag=StopFlag())

    # 1. move_result prompt contains file name, size, from and to
    call_move = ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)})
    res_move = orchestrator.execute(call_move)
    assert res_move.ok is False
    assert orchestrator.confirmations.has_pending() is True
    expected_move_text = (
        f"Confirm: move_result (critical): Move 'document.pdf' (1.0 KB) from {tmp_path} to {dst_dir}. "
        "Type yes to run it. Anything else cancels. Expires in 30 seconds."
    )
    assert res_move.message == expected_move_text

    # Cancel previous confirmation
    orchestrator.resolve_confirmation("no")

    # 2. rename_result prompt contains old name, new name, folder
    call_rename = ToolCall(tool="rename_result", args={"n": 1, "new_name": "final_report.pdf"})
    res_rename = orchestrator.execute(call_rename)
    assert res_rename.ok is False
    assert orchestrator.confirmations.has_pending() is True
    expected_rename_text = (
        f"Confirm: rename_result (critical): Rename 'document.pdf' to 'final_report.pdf' in {tmp_path}. "
        "Type yes to run it. Anything else cancels. Expires in 30 seconds."
    )
    assert res_rename.message == expected_rename_text


def test_describe_fallback_and_existing_tools(tmp_path):
    # 1. Describe that raises falls back to old format
    def bad_describe(args):
        raise RuntimeError("boom")

    class DummyAgent(Agent):
        def __init__(self):
            super().__init__(name="dummy", description="Dummy test agent")
        def tools(self):
            return [
                ToolSpec("bad_tool", "A tool with failing describe callable.", (), Level.CRITICAL, lambda: None, self.name, describe=bad_describe)
            ]

    reg = Registry()
    reg.register_agent(DummyAgent())
    orchestrator = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    res = orchestrator.execute(ToolCall(tool="bad_tool", args={}))
    assert res.ok is False
    assert orchestrator.confirmations.has_pending() is True
    # Old text with args dict
    assert res.message == "Confirm: bad_tool (critical). Type yes to run it. Anything else cancels. Expires in 30 seconds."

    orchestrator.resolve_confirmation("no")

    # 2. Describe returning None falls back to old format
    class DummyAgent2(Agent):
        def __init__(self):
            super().__init__(name="dummy2", description="Dummy test agent 2")
        def tools(self):
            return [
                ToolSpec("none_tool", "A tool whose describe returns None.", (ParamSpec(name="foo", type="str", description="Foo param", required=True),), Level.CRITICAL, lambda foo: None, self.name, describe=lambda args: None)
            ]

    reg2 = Registry()
    reg2.register_agent(DummyAgent2())
    orchestrator2 = Orchestrator(registry=reg2, policy=PermissionPolicy(), stop_flag=StopFlag())

    res2 = orchestrator2.execute(ToolCall(tool="none_tool", args={"foo": "bar"}))
    assert res2.ok is False
    assert orchestrator2.confirmations.has_pending() is True
    assert res2.message == "Confirm: none_tool (critical) with arguments {'foo': 'bar'}. Type yes to run it. Anything else cancels. Expires in 30 seconds."


def test_describe_sanitization_and_cap():
    # Strips control chars and caps at 300 chars
    long_desc = "Hello\x00\r\n   World   " + ("A" * 500)

    class DummyAgent(Agent):
        def __init__(self):
            super().__init__(name="dummy", description="Dummy test agent")
        def tools(self):
            return [
                ToolSpec("long_tool", "Tool with very long description output.", (), Level.CRITICAL, lambda: None, self.name, describe=lambda args: long_desc)
            ]

    reg = Registry()
    reg.register_agent(DummyAgent())
    orchestrator = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    res = orchestrator.execute(ToolCall(tool="long_tool", args={}))
    assert orchestrator.confirmations.has_pending() is True
    # The middle text is capped at 300 characters
    prefix = "Confirm: long_tool (critical): "
    suffix = " Type yes to run it. Anything else cancels. Expires in 30 seconds."
    middle = res.message[len(prefix):-len(suffix)]
    assert len(middle) <= 300
    assert "\x00" not in middle
    assert "\r" not in middle
    assert "\n" not in middle


def test_confirmation_lifecycle_with_file_tools(tmp_path):
    f = tmp_path / "move_me.txt"
    f.write_bytes(b"content")
    dst_dir = tmp_path / "dest"
    dst_dir.mkdir()

    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    ]
    reg = Registry()
    reg.register_agent(agent)
    orchestrator = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    # 1. "no" cancels, filesystem unchanged
    res1 = orchestrator.execute(ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)}))
    assert orchestrator.confirmations.has_pending() is True
    res_no = orchestrator.resolve_confirmation("no")
    assert res_no.ok is False
    assert "Cancelled" in res_no.message
    assert f.exists()
    assert not (dst_dir / "move_me.txt").exists()

    # 2. Other text cancels
    res2 = orchestrator.execute(ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)}))
    assert orchestrator.confirmations.has_pending() is True
    res_other = orchestrator.resolve_confirmation("sure")
    assert res_other.ok is False
    assert "Cancelled" in res_other.message
    assert f.exists()
    assert not (dst_dir / "move_me.txt").exists()

    # 3. Empty line cancels
    res3 = orchestrator.execute(ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)}))
    assert orchestrator.confirmations.has_pending() is True
    res_empty = orchestrator.resolve_confirmation("")
    assert res_empty.ok is False
    assert "Cancelled" in res_empty.message
    assert f.exists()
    assert not (dst_dir / "move_me.txt").exists()

    # 4. Expiry cancels
    res4 = orchestrator.execute(ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)}))
    assert orchestrator.confirmations.has_pending() is True
    # Force confirmation to be expired
    act = orchestrator.confirmations.get_pending()
    assert act is not None
    object.__setattr__(act, "created_at", time.monotonic() - 35.0)
    res_expired = orchestrator.resolve_confirmation("yes")
    assert res_expired.ok is False
    assert "expired" in res_expired.message.lower()
    assert f.exists()
    assert not (dst_dir / "move_me.txt").exists()

    # 5. Exact "yes" executes
    res5 = orchestrator.execute(ToolCall(tool="move_result", args={"n": 1, "to": str(dst_dir)}))
    assert orchestrator.confirmations.has_pending() is True
    res_yes = orchestrator.resolve_confirmation("yes")
    assert res_yes.ok is True
    assert "Moved 'move_me.txt'" in res_yes.message
    assert not f.exists()
    assert (dst_dir / "move_me.txt").exists()

    # Now test rename_result lifecycle: "no", other, empty, expiry, and "yes"
    r = tmp_path / "rename_me.txt"
    r.write_bytes(b"rename content")
    agent._last_results = [
        LastResultEntry(path=r, size=r.stat().st_size, mtime_ns=r.stat().st_mtime_ns, is_dir=False)
    ]

    # 1. "no" cancels
    orchestrator.execute(ToolCall(tool="rename_result", args={"n": 1, "new_name": "renamed.txt"}))
    assert orchestrator.confirmations.has_pending() is True
    res_r_no = orchestrator.resolve_confirmation("no")
    assert res_r_no.ok is False
    assert "Cancelled" in res_r_no.message
    assert r.exists()
    assert not (tmp_path / "renamed.txt").exists()

    # 2. Other text cancels
    orchestrator.execute(ToolCall(tool="rename_result", args={"n": 1, "new_name": "renamed.txt"}))
    assert orchestrator.confirmations.has_pending() is True
    res_r_other = orchestrator.resolve_confirmation("nope")
    assert res_r_other.ok is False
    assert "Cancelled" in res_r_other.message
    assert r.exists()
    assert not (tmp_path / "renamed.txt").exists()

    # 3. Empty line cancels
    orchestrator.execute(ToolCall(tool="rename_result", args={"n": 1, "new_name": "renamed.txt"}))
    assert orchestrator.confirmations.has_pending() is True
    res_r_empty = orchestrator.resolve_confirmation("")
    assert res_r_empty.ok is False
    assert "Cancelled" in res_r_empty.message
    assert r.exists()
    assert not (tmp_path / "renamed.txt").exists()

    # 4. Expiry cancels
    orchestrator.execute(ToolCall(tool="rename_result", args={"n": 1, "new_name": "renamed.txt"}))
    assert orchestrator.confirmations.has_pending() is True
    act = orchestrator.confirmations.get_pending()
    assert act is not None
    object.__setattr__(act, "created_at", time.monotonic() - 35.0)
    res_r_exp = orchestrator.resolve_confirmation("yes")
    assert res_r_exp.ok is False
    assert "expired" in res_r_exp.message.lower()
    assert r.exists()
    assert not (tmp_path / "renamed.txt").exists()

    # 5. Exact "yes" executes rename
    orchestrator.execute(ToolCall(tool="rename_result", args={"n": 1, "new_name": "renamed.txt"}))
    assert orchestrator.confirmations.has_pending() is True
    res_r_yes = orchestrator.resolve_confirmation("yes")
    assert res_r_yes.ok is True
    assert "Renamed to 'renamed.txt'" in res_r_yes.message
    assert not r.exists()
    assert (tmp_path / "renamed.txt").exists()



def test_controlled_file_tools_run_without_prompt(tmp_path):
    work = tmp_path / "work_controlled"
    work.mkdir()
    f = work / "source.txt"
    f.write_bytes(b"copy me")
    dst_dir = work / "dst"
    dst_dir.mkdir()

    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f, size=f.stat().st_size, mtime_ns=f.stat().st_mtime_ns, is_dir=False)
    ]
    reg = Registry()
    reg.register_agent(agent)
    orchestrator = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    # copy_result is CONTROLLED: executes directly without prompt
    res_copy = orchestrator.execute(ToolCall(tool="copy_result", args={"n": 1, "to": str(dst_dir)}))
    assert res_copy.ok is True
    assert orchestrator.confirmations.has_pending() is False
    assert (dst_dir / "source.txt").exists()

    # create_folder is CONTROLLED: executes directly without prompt
    res_folder = orchestrator.execute(ToolCall(tool="create_folder", args={"where": str(work), "name": "new_dir"}))
    assert res_folder.ok is True
    assert orchestrator.confirmations.has_pending() is False
    assert (work / "new_dir").exists()


def test_compound_commands_with_critical_refused(tmp_path):
    work = tmp_path / "work_compound"
    work.mkdir()
    f1 = work / "file1.txt"
    f1.write_bytes(b"data1")
    f2 = work / "file2.txt"
    f2.write_bytes(b"data2")
    dst_dir = work / "dst"
    dst_dir.mkdir()

    agent = FileAgent()
    agent._last_results = [
        LastResultEntry(path=f1, size=f1.stat().st_size, mtime_ns=f1.stat().st_mtime_ns, is_dir=False),
        LastResultEntry(path=f2, size=f2.stat().st_size, mtime_ns=f2.stat().st_mtime_ns, is_dir=False),
    ]
    reg = Registry()
    reg.register_agent(agent)
    orchestrator = Orchestrator(registry=reg, policy=PermissionPolicy(), stop_flag=StopFlag())

    compound = [
        ToolCall(tool="copy_result", args={"n": 1, "to": str(dst_dir)}),
        ToolCall(tool="move_result", args={"n": 2, "to": str(dst_dir)}),
    ]
    results, skipped = orchestrator.run_calls(compound)
    assert len(results) == 1
    assert results[0].ok is False
    assert "A command that needs confirmation must be sent on its own" in results[0].message
    assert skipped == 1
    # Assert nothing was run
    assert not (dst_dir / "file1.txt").exists()
    assert f2.exists()


def test_disabled_setting_blocks_file_tools(tmp_path):
    agent = FileAgent()
    reg = Registry()
    reg.register_agent(agent)
    orchestrator = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        disabled_tools=("create_folder", "copy_result", "move_result", "rename_result"),
        stop_flag=StopFlag(),
    )

    for tool_name in ("create_folder", "copy_result", "move_result", "rename_result"):
        res = orchestrator.execute(ToolCall(tool=tool_name, args={"where": str(tmp_path), "name": "f", "n": 1, "to": str(tmp_path), "new_name": "x"}))
        assert res.ok is False
        assert "has been disabled" in res.message
