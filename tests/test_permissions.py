"""Unit tests for the permission policy layer."""

import dataclasses
import pytest

from loca.core.models import Decision, Level, ToolSpec
from loca.safety.permissions import PermissionPolicy


def make_tool(name: str, level: Level) -> ToolSpec:
    return ToolSpec(name=name, description="Test", params=(), level=level, handler=lambda: None, agent="test")


def test_safe_level_allows():
    policy = PermissionPolicy()
    tool = make_tool("ping", Level.SAFE)
    gate = policy.check(tool)
    assert gate.decision == Decision.ALLOW
    assert gate.reason == ""


def test_controlled_level_allowed_by_default():
    policy = PermissionPolicy()
    tool = make_tool("set_volume", Level.CONTROLLED)
    gate = policy.check(tool)
    assert gate.decision == Decision.ALLOW
    assert gate.is_allowed is True


def test_controlled_level_confirms_when_enabled():
    policy = PermissionPolicy(confirm_controlled=True)
    tool = make_tool("set_volume", Level.CONTROLLED)
    gate = policy.check(tool)
    assert gate.decision == Decision.CONFIRM
    assert gate.needs_confirm is True
    assert "set_volume" in gate.reason


def test_critical_level_confirms_with_action_name():
    policy = PermissionPolicy()
    tool = make_tool("critical_demo", Level.CRITICAL)
    gate = policy.check(tool)
    assert gate.decision == Decision.CONFIRM
    assert gate.reason is not None
    assert "critical_demo" in gate.reason


def test_blocked_level_denies_with_reason():
    policy = PermissionPolicy()
    tool = make_tool("raw_powershell", Level.BLOCKED)
    gate = policy.check(tool)
    assert gate.decision == Decision.DENY
    assert gate.reason is not None


def test_unknown_or_invalid_level_fails_closed():
    policy = PermissionPolicy()
    gate = policy.check("not_a_toolspec")
    assert gate.decision == Decision.DENY


def test_decision_depends_only_on_spec_and_confirm_controlled():
    tool_safe = make_tool("ping", Level.SAFE)
    tool_ctrl = make_tool("vol", Level.CONTROLLED)
    tool_crit = make_tool("shut", Level.CRITICAL)

    p_default = PermissionPolicy(confirm_controlled=False)
    assert p_default.check(tool_safe).decision == Decision.ALLOW
    assert p_default.check(tool_ctrl).decision == Decision.ALLOW
    assert p_default.check(tool_crit).decision == Decision.CONFIRM

    p_confirm = PermissionPolicy(confirm_controlled=True)
    assert p_confirm.check(tool_safe).decision == Decision.ALLOW
    assert p_confirm.check(tool_ctrl).decision == Decision.CONFIRM
    assert p_confirm.check(tool_crit).decision == Decision.CONFIRM


def test_toolspec_is_immutable_cannot_change_level():
    tool = make_tool("crit", Level.CRITICAL)
    with pytest.raises(dataclasses.FrozenInstanceError):
        tool.level = Level.SAFE


def test_none_tool_spec_fails_closed():
    policy = PermissionPolicy()
    gate = policy.check(None)
    assert gate.decision == Decision.DENY
