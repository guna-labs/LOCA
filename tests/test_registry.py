"""Unit tests for tool registry, specifications, and argument validation."""

import pytest

from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.registry import ArgError, Registry


def dummy_handler(**kwargs) -> Result:
    return Result(ok=True, message="dummy")


class DummyAgent(Agent):
    def __init__(self, name: str = "dummy", tools_list=None):
        super().__init__(name=name, description="Dummy test agent")
        self._tools = tools_list or []

    def tools(self):
        return self._tools


def test_paramspec_validation_errors():
    # Bad name
    with pytest.raises(ValueError):
        ParamSpec(name="bad-name", type="int", description="test")

    # Bad type
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="invalid_type", description="test")

    # Choice without choices
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="choice", description="test", choices=None)
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="choice", description="test", choices=())

    # Non-choice defining choices
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="int", description="test", choices=("a", "b"))

    # Minimum above maximum
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="int", description="test", minimum=100, maximum=50)

    # Min/max on non-numeric type
    with pytest.raises(ValueError):
        ParamSpec(name="test", type="str", description="test", minimum=0)


def test_toolspec_validation_errors():
    # Bad name
    with pytest.raises(ValueError):
        ToolSpec(name="BadName", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="test")
    with pytest.raises(ValueError):
        ToolSpec(name="1tool", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="test")

    # Missing/invalid level
    with pytest.raises(ValueError):
        ToolSpec(name="tool", description="d", params=(), level="safe", handler=dummy_handler, agent="test")

    # Non-callable handler
    with pytest.raises(ValueError):
        ToolSpec(name="tool", description="d", params=(), level=Level.SAFE, handler="not_callable", agent="test")

    # Non-ParamSpec in params
    with pytest.raises(ValueError):
        ToolSpec(name="tool", description="d", params=("not_param",), level=Level.SAFE, handler=dummy_handler, agent="test")


def test_registry_duplicate_rejection():
    reg = Registry()
    t1 = ToolSpec(name="tool_one", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="agent1")
    agent1 = DummyAgent("agent1", [t1])
    reg.register_agent(agent1)

    # Duplicate agent
    with pytest.raises(ValueError):
        reg.register_agent(agent1)

    # Duplicate tool name across agents
    t2 = ToolSpec(name="tool_one", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="agent2")
    agent2 = DummyAgent("agent2", [t2])
    with pytest.raises(ValueError):
        reg.register_agent(agent2)


def test_registry_retrieval_and_close_matches():
    reg = Registry()
    t1 = ToolSpec(name="brightness_set", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="sys")
    t2 = ToolSpec(name="volume_set", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="sys")
    reg.register_agent(DummyAgent("sys", [t1, t2]))

    assert reg.get("brightness_set") == t1
    assert reg.get("nonexistent") is None
    assert [t.name for t in reg.tools()] == ["brightness_set", "volume_set"]
    assert len(reg.by_agent("sys")) == 2

    matches = reg.close_matches("brightnes_set")
    assert "brightness_set" in matches


def test_declarations_content():
    reg = Registry()
    p1 = ParamSpec(name="count", type="int", description="Number of items", required=True, minimum=1, maximum=10)
    p2 = ParamSpec(name="mode", type="choice", description="Mode", required=False, default="fast", choices=("fast", "slow"))
    t = ToolSpec(name="sample_tool", description="Sample", params=(p1, p2), level=Level.SAFE, handler=dummy_handler, agent="test")
    reg.register_agent(DummyAgent("test", [t]))

    decls = reg.declarations()
    assert len(decls) == 1
    decl = decls[0]
    assert decl["name"] == "sample_tool"
    assert decl["level"] == "safe"
    assert decl["parameters"]["required"] == ["count"]
    props = decl["parameters"]["properties"]
    assert props["count"]["type"] == "integer"
    assert props["count"]["minimum"] == 1
    assert props["count"]["maximum"] == 10
    assert props["mode"]["type"] == "string"
    assert props["mode"]["enum"] == ["fast", "slow"]


def test_coercion_rules():
    reg = Registry()
    p_int = ParamSpec(name="val_int", type="int", description="i", minimum=0, maximum=100)
    p_float = ParamSpec(name="val_float", type="float", description="f", minimum=0.0, maximum=100.0)
    p_bool = ParamSpec(name="val_bool", type="bool", description="b")
    p_str = ParamSpec(name="val_str", type="str", description="s")
    p_choice = ParamSpec(name="val_choice", type="choice", description="c", choices=("Low", "High"))

    tool = ToolSpec(
        name="test_tool",
        description="d",
        params=(p_int, p_float, p_bool, p_str, p_choice),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="test",
    )

    # Accepted values
    cleaned = reg.validate_args(tool, {
        "val_int": "60",
        "val_float": "42.5",
        "val_bool": "yes",
        "val_str": "  hello  ",
        "val_choice": "low",
    })
    assert cleaned["val_int"] == 60
    assert cleaned["val_float"] == 42.5
    assert cleaned["val_bool"] is True
    assert cleaned["val_str"] == "hello"
    assert cleaned["val_choice"] == "Low"

    cleaned2 = reg.validate_args(tool, {
        "val_int": 0,
        "val_float": 100,
        "val_bool": "off",
        "val_str": "valid string",
        "val_choice": "HIGH",
    })
    assert cleaned2["val_int"] == 0
    assert cleaned2["val_float"] == 100.0
    assert cleaned2["val_bool"] is False
    assert cleaned2["val_choice"] == "High"

    # Rejected int values
    for bad_int in ("60.5", True, "abc", 101, -1):
        with pytest.raises(ArgError):
            reg.validate_args(tool, {"val_int": bad_int, "val_float": 1.0, "val_bool": True, "val_str": "a", "val_choice": "Low"})

    # Rejected float values
    for bad_float in (True, "abc", 100.5, -0.1):
        with pytest.raises(ArgError):
            reg.validate_args(tool, {"val_int": 5, "val_float": bad_float, "val_bool": True, "val_str": "a", "val_choice": "Low"})

    # Rejected bool values
    for bad_bool in ("maybe", 2, "hello", 10):
        with pytest.raises(ArgError):
            reg.validate_args(tool, {"val_int": 5, "val_float": 1.0, "val_bool": bad_bool, "val_str": "a", "val_choice": "Low"})

    # Rejected str values
    for bad_str in ("", "   ", "a" * 501, "bad\0str"):
        with pytest.raises(ArgError):
            reg.validate_args(tool, {"val_int": 5, "val_float": 1.0, "val_bool": True, "val_str": bad_str, "val_choice": "Low"})

    # Rejected choice values
    for bad_choice in ("medium", "none", 123):
        with pytest.raises(ArgError):
            reg.validate_args(tool, {"val_int": 5, "val_float": 1.0, "val_bool": True, "val_str": "a", "val_choice": bad_choice})

    # Unknown argument rejected
    with pytest.raises(ArgError) as exc:
        reg.validate_args(tool, {"val_int": 5, "val_float": 1.0, "val_bool": True, "val_str": "a", "val_choice": "Low", "extra": 1})
    assert "unknown argument 'extra'" in str(exc.value).lower()


def test_toolspec_phrase_validation_rules():
    p_sec = ParamSpec(name="seconds", type="int", description="s", required=True, minimum=1, maximum=30)
    p_opt = ParamSpec(name="note", type="str", description="n", required=False, default="")
    p_str1 = ParamSpec(name="src", type="str", description="s1")
    p_str2 = ParamSpec(name="dst", type="str", description="s2")
    p_bool = ParamSpec(name="flag", type="bool", description="b")

    # 1. Valid phrases accepted
    t_valid = ToolSpec(
        name="wait_tool",
        description="d",
        params=(p_sec,),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="test",
        phrases=("wait {seconds} seconds", "wait {seconds}"),
    )
    assert len(t_valid.phrases) == 2

    # 2. Rejection: non-string phrase
    with pytest.raises(ValueError, match="must be a string"):
        ToolSpec(name="t1", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=(123,))

    # 3. Rejection: length < 1 or > 100
    with pytest.raises(ValueError, match="between 1 and 100 characters"):
        ToolSpec(name="t2", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("",))
    with pytest.raises(ValueError, match="between 1 and 100 characters"):
        ToolSpec(name="t3", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("a" * 101,))

    # 4. Rejection: uppercase letters
    with pytest.raises(ValueError, match="invalid characters"):
        ToolSpec(name="t4", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("Wait {seconds} seconds",))

    # 5. Rejection: punctuation outside placeholders
    for bad_punct in ("wait {seconds} seconds.", "wait-for {seconds}", "wait {seconds}!", "wait, {seconds}"):
        with pytest.raises(ValueError, match="invalid characters"):
            ToolSpec(name="t5", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=(bad_punct,))

    # 6. Rejection: double spaces and leading/trailing whitespace
    for bad_space in ("wait  {seconds} seconds", " wait {seconds}", "wait {seconds} "):
        with pytest.raises(ValueError, match="single spaces only"):
            ToolSpec(name="t6", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=(bad_space,))

    # 7. Rejection: unknown placeholder
    with pytest.raises(ValueError, match="not a parameter of tool"):
        ToolSpec(name="t7", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait {minutes} seconds",))

    # 8. Rejection: empty or malformed placeholder braces
    with pytest.raises(ValueError, match="malformed"):
        ToolSpec(name="t8a", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait {seconds",))
    with pytest.raises(ValueError, match="malformed"):
        ToolSpec(name="t8b", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait {{seconds}}",))
    with pytest.raises(ValueError, match="empty placeholder"):
        ToolSpec(name="t8c", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait {} seconds",))

    # 9. Rejection: placeholder repeated in same phrase
    with pytest.raises(ValueError, match="appears more than once"):
        ToolSpec(name="t9", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait {seconds} or {seconds}",))

    # 10. Rejection: missing required parameter without default
    with pytest.raises(ValueError, match="missing required parameter"):
        ToolSpec(name="t10", description="d", params=(p_sec,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("wait now",))

    # 11. Rejection: more than one str placeholder
    with pytest.raises(ValueError, match="at most 1 is allowed"):
        ToolSpec(name="t11", description="d", params=(p_str1, p_str2), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("copy {src} to {dst}",))

    # 12. Rejection: bool placeholder rejected ("not supported in phrases yet")
    with pytest.raises(ValueError, match="not supported in phrases yet"):
        ToolSpec(name="t12", description="d", params=(p_bool,), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("toggle {flag}",))

    # 13. Rejection: duplicate phrase in same tool
    with pytest.raises(ValueError, match="Duplicate phrase"):
        ToolSpec(name="t13", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=("ping", "ping"))

    # 14. Rejection: phrase starting with console command
    for cmd in ("exit", "quit", "help", "tools", "run", "history", "stop"):
        with pytest.raises(ValueError, match="cannot begin with console command"):
            ToolSpec(name=f"t14_{cmd}", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="test", phrases=(f"{cmd} me",))


def test_registry_phrase_conflict_and_declarations_exclusion():
    reg = Registry()
    t1 = ToolSpec(
        name="tool_a",
        description="d",
        params=(),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="agent_a",
        phrases=("ping", "check status"),
    )
    reg.register_agent(DummyAgent("agent_a", [t1]))

    # Conflicting phrase in another tool
    t2 = ToolSpec(
        name="tool_b",
        description="d",
        params=(),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="agent_b",
        phrases=("check status",),
    )
    with pytest.raises(ValueError, match="conflicts with existing phrase"):
        reg.register_agent(DummyAgent("agent_b", [t2]))

    # all_phrases listing
    all_p = reg.all_phrases()
    assert ("ping", "tool_a") in all_p
    assert ("check status", "tool_a") in all_p

    # declarations() does NOT include phrases
    decls = reg.declarations()
    assert len(decls) == 1
    assert "phrases" not in decls[0]


def test_string_parameter_maximum_length_rules_and_ceiling():
    reg = Registry()

    t_default = ToolSpec(
        name="t_default",
        description="Tool with default 500-char string cap.",
        params=(
            ParamSpec(name="text", type="str", description="Default max"),
            ParamSpec(name="num", type="int", description="Numeric range", minimum=1, maximum=20000),
        ),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="a1",
    )
    t_custom = ToolSpec(
        name="t_custom",
        description="Tool with 4000-char string cap.",
        params=(ParamSpec(name="script", type="str", description="Long str", maximum=4000),),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="a1",
    )
    reg.register_agent(DummyAgent("a1", [t_default, t_custom]))

    # 1. Default 500 unchanged when maximum is None (500 accepted, 501 refused)
    ok_500 = reg.validate_args(t_default, {"text": "A" * 500, "num": 15000})
    assert len(ok_500["text"]) == 500
    assert ok_500["num"] == 15000
    with pytest.raises(ArgError, match="500 characters"):
        reg.validate_args(t_default, {"text": "A" * 501, "num": 15000})

    # Numeric parameter > 10,000 maximum works and still enforces numeric bounds
    with pytest.raises(ArgError, match="exceeds maximum 20000"):
        reg.validate_args(t_default, {"text": "ok", "num": 20001})

    # 2. Parameter with maximum=4000 accepts 4000 and refuses 4001 naming effective maximum
    ok_4000 = reg.validate_args(t_custom, {"script": "B" * 4000})
    assert len(ok_4000["script"]) == 4000
    with pytest.raises(ArgError, match="4000 characters"):
        reg.validate_args(t_custom, {"script": "B" * 4001})

    # 3. String parameter maximum above 10,000 is refused at construction and registration
    with pytest.raises(ValueError, match="10,000"):
        ParamSpec(name="blob", type="str", description="Too huge", maximum=10001)

    bypassed_param = ParamSpec(name="blob", type="str", description="Too huge", maximum=4000)
    object.__setattr__(bypassed_param, "maximum", 10001)
    t_too_high = ToolSpec(
        name="t_too_high",
        description="Tool exceeding 10,000 string cap.",
        params=(bypassed_param,),
        level=Level.SAFE,
        handler=dummy_handler,
        agent="a2",
    )
    with pytest.raises(ValueError, match="10,000"):
        reg.register_agent(DummyAgent("a2", [t_too_high]))

    # 4. ParamSpec validation for invalid str maximum, str minimum, bool/choice min/max
    for bad_max in (0, -5, True, 10.5):
        with pytest.raises(ValueError, match="positive integer"):
            ParamSpec(name="s", type="str", description="d", maximum=bad_max)
    with pytest.raises(ValueError, match="cannot define minimum"):
        ParamSpec(name="s", type="str", description="d", minimum=1)
    for t_other in ("bool", "choice"):
        kwargs = {"choices": ("a", "b")} if t_other == "choice" else {}
        with pytest.raises(ValueError, match="cannot define minimum or maximum"):
            ParamSpec(name="x", type=t_other, description="d", minimum=1, **kwargs)
        with pytest.raises(ValueError, match="cannot define minimum or maximum"):
            ParamSpec(name="x", type=t_other, description="d", maximum=5, **kwargs)

    # Numeric float behavior unchanged
    f_param = ParamSpec(name="f", type="float", description="Float", minimum=0.5, maximum=25000.5)
    assert f_param.maximum == 25000.5


