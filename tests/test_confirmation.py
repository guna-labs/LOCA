"""Unit tests for the confirmation manager."""

import time
import pytest

from loca.core.models import Decision, GateDecision, Level, ParamSpec, ToolCall, ToolSpec
from loca.safety.confirmation import ConfirmationManager, PendingAction, ResolveStatus


def sample_tool():
    return ToolSpec(name="critical_demo", description="Demo", params=(), level=Level.CRITICAL, handler=lambda: "done", agent="core")


def sample_call():
    return ToolCall(tool="critical_demo", args={})


def test_trimmed_case_insensitive_yes_confirms():
    mgr = ConfirmationManager(ttl_seconds=30)
    tool = sample_tool()
    call = sample_call()
    gate = GateDecision(decision=Decision.CONFIRM, reason="Needs review")

    for yes_input in ["yes", "YES", "  yes  ", "  YES  ", "Yes"]:
        mgr.request(tool, call, gate)
        status, act = mgr.resolve(yes_input)
        assert status == ResolveStatus.CONFIRMED
        assert act is not None
        assert not mgr.has_pending()


def test_non_yes_inputs_cancel():
    mgr = ConfirmationManager(ttl_seconds=30)
    for cancel_input in ["no", "NO", "  no  ", "y", "yep", "sure", "ok", "", "ping", "help", "history", "stop", "run ping"]:
        mgr.request(sample_tool(), sample_call(), GateDecision(decision=Decision.CONFIRM, reason="Test"))
        status, act = mgr.resolve(cancel_input)
        assert status == ResolveStatus.DENIED
        assert not mgr.has_pending()


def test_expiry():
    mgr = ConfirmationManager(ttl_seconds=0.1)
    mgr.request(sample_tool(), sample_call(), GateDecision(decision=Decision.CONFIRM, reason="Test"))
    assert mgr.has_pending()

    time.sleep(0.15)
    # Check expiry
    status, act = mgr.resolve("yes")
    assert status == ResolveStatus.EXPIRED
    assert not mgr.has_pending()


def test_single_slot_replacement():
    mgr = ConfirmationManager(ttl_seconds=30)
    mgr.request(sample_tool(), sample_call(), GateDecision(decision=Decision.CONFIRM, reason="First"))
    assert mgr.get_pending().gate.reason == "First"

    # Request second action - replaces the first
    tool2 = ToolSpec(name="ping", description="Ping", params=(), level=Level.SAFE, handler=lambda: "pong", agent="core")
    call2 = ToolCall(tool="ping", args={})
    mgr.request(tool2, call2, GateDecision(decision=Decision.CONFIRM, reason="Second"))

    pending = mgr.get_pending()
    assert pending.gate.reason == "Second"
    assert pending.tool_spec.name == "ping"


def test_double_resolve_fails_cleanly():
    mgr = ConfirmationManager(ttl_seconds=30)
    mgr.request(sample_tool(), sample_call(), GateDecision(decision=Decision.CONFIRM, reason="Test"))

    status, act = mgr.resolve("yes")
    assert status == ResolveStatus.CONFIRMED

    # Second resolve has no pending action
    status2, act2 = mgr.resolve("yes")
    assert status2 == ResolveStatus.NO_PENDING
    assert act2 is None


def test_cancellation_during_pending():
    mgr = ConfirmationManager(ttl_seconds=30)
    mgr.request(sample_tool(), sample_call(), GateDecision(decision=Decision.CONFIRM, reason="Test"))
    assert mgr.has_pending()

    cancelled = mgr.cancel_pending()
    assert cancelled is not None
    assert cancelled.tool_spec.name == "critical_demo"
    assert not mgr.has_pending()


def test_format_description_no_arguments():
    mgr = ConfirmationManager(ttl_seconds=30)
    tool = sample_tool()
    call = sample_call()
    action = mgr.request(tool, call, GateDecision(decision=Decision.CONFIRM, reason="Test"))
    msg = mgr.format_description(action, tool)
    assert msg == "Confirm: critical_demo (critical). Type yes to run it. Anything else cancels. Expires in 30 seconds."


def test_format_description_with_arguments():
    mgr = ConfirmationManager(ttl_seconds=45)
    p_level = ParamSpec(name="level", type="int", description="Volume level")
    tool = ToolSpec(name="set_volume", description="Set vol", params=(p_level,), level=Level.CONTROLLED, handler=lambda: None, agent="system")
    call = ToolCall(tool="set_volume", args={"level": 50})
    action = mgr.request(tool, call, GateDecision(decision=Decision.CONFIRM, reason="Test"))
    msg = mgr.format_description(action, tool)
    assert msg == "Confirm: set_volume (controlled) with arguments {'level': 50}. Type yes to run it. Anything else cancels. Expires in 45 seconds."


def test_format_description_with_sensitive_arguments():
    mgr = ConfirmationManager(ttl_seconds=20)
    p_secret = ParamSpec(name="password", type="str", description="Secret", sensitive=True)
    p_user = ParamSpec(name="user", type="str", description="User")
    tool = ToolSpec(name="auth_login", description="Auth", params=(p_secret, p_user), level=Level.CRITICAL, handler=lambda: None, agent="system")
    call = ToolCall(tool="auth_login", args={"password": "MySuperSecretPassword", "user": "alice"})
    action = mgr.request(tool, call, GateDecision(decision=Decision.CONFIRM, reason="Test"))
    msg = mgr.format_description(action, tool)
    assert "MySuperSecretPassword" not in msg
    assert "'password': '***'" in msg
    assert "'user': 'alice'" in msg
    assert msg == "Confirm: auth_login (critical) with arguments {'password': '***', 'user': 'alice'}. Type yes to run it. Anything else cancels. Expires in 20 seconds."
