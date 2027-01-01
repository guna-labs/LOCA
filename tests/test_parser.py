"""Unit tests for RuleParser, template matching, specificity, compounds, suggestions, and cleaning."""

import logging
import pytest

from loca.core.builtin_agent import CoreAgent
from loca.core.models import Agent, Level, ParamSpec, Result, ToolCall, ToolSpec
from loca.core.parser import RuleParser, clean_text, split_compound
from loca.core.registry import Registry
from loca.utils.config import BrainConfig, NetworkConfig, Settings


def dummy_handler(**kwargs) -> Result:
    return Result(ok=True, message="ok")


class FakeAgent(Agent):
    def __init__(self, name: str, tools_list: list[ToolSpec]):
        super().__init__(name=name, description="Fake agent")
        self._tools = tools_list

    def tools(self):
        return self._tools


@pytest.fixture
def core_parser() -> RuleParser:
    reg = Registry()
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(enabled=False), network=NetworkConfig(offline_ok=True))
    agent = CoreAgent(settings, reg)
    reg.register_agent(agent)
    return RuleParser(reg)


def test_parser_cleaning_and_fillers(core_parser: RuleParser):
    # Case insensitivity
    assert core_parser("Ping") == [ToolCall(tool="ping", args={}, source="parser", raw_text="Ping")]
    assert core_parser("PING") == [ToolCall(tool="ping", args={}, source="parser", raw_text="PING")]

    # Runs of spaces
    res = core_parser("wait   1    second")
    assert res == [ToolCall(tool="wait", args={"seconds": "1"}, source="parser", raw_text="wait   1    second")]

    # Trailing punctuation runs
    for punct in (".", "?", "!", "!?!", "..."):
        res = core_parser(f"ping{punct}")
        assert res == [ToolCall(tool="ping", args={}, source="parser", raw_text=f"ping{punct}")]

    # Leading fillers with optional commas
    fillers = ["loca", "please", "can you", "could you", "would you", "will you", "kindly"]
    for f in fillers:
        res = core_parser(f"{f} ping")
        assert res == [ToolCall(tool="ping", args={}, source="parser", raw_text=f"{f} ping")]
        res_comma = core_parser(f"{f}, ping")
        assert res_comma == [ToolCall(tool="ping", args={}, source="parser", raw_text=f"{f}, ping")]

    # Trailing filler ("please") with optional comma
    assert core_parser("ping please") == [ToolCall(tool="ping", args={}, source="parser", raw_text="ping please")]
    assert core_parser("ping, please") == [ToolCall(tool="ping", args={}, source="parser", raw_text="ping, please")]
    assert core_parser("ping, please!") == [ToolCall(tool="ping", args={}, source="parser", raw_text="ping, please!")]

    # Multiple leading fillers
    assert core_parser("loca, please, can you ping?") == [
        ToolCall(tool="ping", args={}, source="parser", raw_text="loca, please, can you ping?")
    ]


def test_parser_percent_cleaning():
    # Digits followed directly by % or space %
    assert clean_text("set brightness to 70%") == "set brightness to 70 percent"
    assert clean_text("volume 40 %") == "volume 40 percent"
    assert clean_text("70 percent") == "70 percent"
    # % elsewhere unchanged
    assert clean_text("%") == "%"
    assert clean_text("a % b") == "a % b"
    assert clean_text("%70") == "%70"


def test_parser_placeholder_types_and_case_preservation():
    p_int = ParamSpec(name="count", type="int", description="c", required=True)
    p_float = ParamSpec(name="ratio", type="float", description="r", required=True)
    p_choice = ParamSpec(name="mode", type="choice", description="m", required=True, choices=("fast", "slow"))
    p_str = ParamSpec(name="filename", type="str", description="f", required=True)

    t_int = ToolSpec(name="tool_int", description="d", params=(p_int,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("count {count}",))
    t_float = ToolSpec(name="tool_float", description="d", params=(p_float,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("ratio {ratio}",))
    t_choice = ToolSpec(name="tool_choice", description="d", params=(p_choice,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("set mode {mode}",))
    t_str = ToolSpec(name="tool_str", description="d", params=(p_str,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("open {filename}",))

    reg = Registry()
    reg.register_agent(FakeAgent("a", [t_int, t_float, t_choice, t_str]))
    parser = RuleParser(reg)

    # int: digits only
    assert parser("count 42") == [ToolCall(tool="tool_int", args={"count": "42"}, source="parser", raw_text="count 42")]
    assert parser("count abc") is None

    # float: optional decimal part
    assert parser("ratio 3.14") == [ToolCall(tool="tool_float", args={"ratio": "3.14"}, source="parser", raw_text="ratio 3.14")]
    assert parser("ratio 5") == [ToolCall(tool="tool_float", args={"ratio": "5"}, source="parser", raw_text="ratio 5")]

    # choice: case-insensitive match
    assert parser("set mode fast") == [ToolCall(tool="tool_choice", args={"mode": "fast"}, source="parser", raw_text="set mode fast")]
    assert parser("set mode SLOW") == [ToolCall(tool="tool_choice", args={"mode": "SLOW"}, source="parser", raw_text="set mode SLOW")]
    assert parser("set mode medium") is None

    # str: preserves casing and punctuation
    res_str = parser("open MyFile_v1.0.TXT")
    assert res_str == [ToolCall(tool="tool_str", args={"filename": "MyFile_v1.0.TXT"}, source="parser", raw_text="open MyFile_v1.0.TXT")]


def test_parser_quoted_str_values():
    p_str = ParamSpec(name="name", type="str", description="n")
    tool = ToolSpec(name="open_file", description="d", params=(p_str,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("open {name}",))
    reg = Registry()
    reg.register_agent(FakeAgent("a", [tool]))
    parser = RuleParser(reg)

    # Double quotes stripped
    res_dq = parser('open "C:\\My Folder\\document.txt"')
    assert res_dq == [ToolCall(tool="open_file", args={"name": "C:\\My Folder\\document.txt"}, source="parser", raw_text='open "C:\\My Folder\\document.txt"')]

    # Single quotes stripped
    res_sq = parser("open 'My Project Notes.txt'")
    assert res_sq == [ToolCall(tool="open_file", args={"name": "My Project Notes.txt"}, source="parser", raw_text="open 'My Project Notes.txt'")]


def test_parser_ranges_are_not_enforced_by_parser(core_parser: RuleParser):
    # Built-in wait param 'seconds' maximum is 30, but parser allows "99" as a string
    res = core_parser("wait 99 seconds")
    assert res == [ToolCall(tool="wait", args={"seconds": "99"}, source="parser", raw_text="wait 99 seconds")]


def test_parser_specificity_rule():
    p_str = ParamSpec(name="name", type="str", description="n")
    t1 = ToolSpec(name="open_generic", description="d", params=(p_str,), level=Level.SAFE, handler=dummy_handler, agent="a", phrases=("open {name}",))
    t2 = ToolSpec(name="open_display", description="d", params=(), level=Level.SAFE, handler=dummy_handler, agent="b", phrases=("open display settings",))

    reg = Registry()
    reg.register_agent(FakeAgent("a", [t1]))
    reg.register_agent(FakeAgent("b", [t2]))
    parser = RuleParser(reg)

    # "open display settings" matches both; t2 has specificity 19 vs t1 specificity 4
    res = parser("open display settings")
    assert res == [ToolCall(tool="open_display", args={}, source="parser", raw_text="open display settings")]

    # "open bluetooth settings" only matches t1
    res_gen = parser("open bluetooth settings")
    assert res_gen == [ToolCall(tool="open_generic", args={"name": "bluetooth settings"}, source="parser", raw_text="open bluetooth settings")]


def test_parser_ambiguity_different_tools_returns_none(caplog):
    p_str1 = ParamSpec(name="arg1", type="str", description="a1")
    p_str2 = ParamSpec(name="arg2", type="str", description="a2")
    # Both templates have literal "test " (specificity 4)
    t1 = ToolSpec(name="tool_alpha", description="d", params=(p_str1,), level=Level.SAFE, handler=dummy_handler, agent="alpha", phrases=("test {arg1}",))
    t2 = ToolSpec(name="tool_beta", description="d", params=(p_str2,), level=Level.SAFE, handler=dummy_handler, agent="beta", phrases=("test {arg2}",))

    reg = Registry()
    reg.register_agent(FakeAgent("alpha", [t1]))
    reg.register_agent(FakeAgent("beta", [t2]))
    parser = RuleParser(reg)

    with caplog.at_level(logging.WARNING):
        res = parser("test sample")
        assert res is None
        assert "Ambiguous command 'test sample'" in caplog.text
        assert "tool_alpha" in caplog.text and "tool_beta" in caplog.text


def test_parser_compound_commands(core_parser: RuleParser):
    # 2 parts with 'and'
    res2 = core_parser("ping and about")
    assert res2 == [
        ToolCall(tool="ping", args={}, source="parser", raw_text="ping and about"),
        ToolCall(tool="about", args={}, source="parser", raw_text="ping and about"),
    ]

    # 3 parts with commas and semicolons
    res3 = core_parser("ping, wait 1 second; about")
    assert res3 == [
        ToolCall(tool="ping", args={}, source="parser", raw_text="ping, wait 1 second; about"),
        ToolCall(tool="wait", args={"seconds": "1"}, source="parser", raw_text="ping, wait 1 second; about"),
        ToolCall(tool="about", args={}, source="parser", raw_text="ping, wait 1 second; about"),
    ]

    # 3 parts with 'and then' and 'then'
    res_then = core_parser("ping and then wait 1 second then about")
    assert res_then == [
        ToolCall(tool="ping", args={}, source="parser", raw_text="ping and then wait 1 second then about"),
        ToolCall(tool="wait", args={"seconds": "1"}, source="parser", raw_text="ping and then wait 1 second then about"),
        ToolCall(tool="about", args={}, source="parser", raw_text="ping and then wait 1 second then about"),
    ]

    # All-or-nothing: if any part fails, whole compound returns None
    assert core_parser("ping and unknownthing") is None

    # More than 3 parts returns None
    assert core_parser("ping and ping and ping and ping") is None

    # Separators inside quotes are not split
    p_str = ParamSpec(name="query", type="str", description="q")
    t_search = ToolSpec(name="search_tool", description="d", params=(p_str,), level=Level.SAFE, handler=dummy_handler, agent="s", phrases=("search {query}",))
    reg = Registry()
    reg.register_agent(FakeAgent("s", [t_search]))
    parser = RuleParser(reg)

    res_q = parser('search "cats and dogs"')
    assert res_q == [ToolCall(tool="search_tool", args={"query": "cats and dogs"}, source="parser", raw_text='search "cats and dogs"')]


def test_parser_limits_and_control_characters(core_parser: RuleParser):
    # Empty or whitespace only
    assert core_parser("") is None
    assert core_parser("   ") is None

    # Length limit: 301 characters returns None
    long_text = "a" * 301
    assert core_parser(long_text) is None

    # Control characters rejected
    for ch in ("\x00", "\x07", "\x08", "\x1b", "\x7f"):
        assert core_parser(f"ping{ch}") is None


def test_parser_robustness_on_garbage_and_unicode(core_parser: RuleParser):
    odd_inputs = [
        "   ",
        "!!!",
        "???",
        "...",
        ";;;",
        ",,,",
        "and then and then",
        "✨🚀🎉",
        "こんにちは",
        "مرحبا",
        "வணக்கம்",
        "\\x00\\xff\\xfe",
        "${env:PATH}",
        "SELECT * FROM users;",
        "rm -rf /",
        "../../../etc/passwd",
        "{{7*7}}",
        "*(.*?)+",
        '"unclosed quote',
        "'another unclosed",
        "''''''''",
        '""""""""',
        "wait             ",
        "about loca please now and then maybe",
    ]
    assert len(odd_inputs) >= 20

    for item in odd_inputs:
        # Must never raise an exception
        res = core_parser(item)
        assert res is None or isinstance(res, list)


def test_parser_suggest(core_parser: RuleParser):
    # Near-misses give suggestion hints
    sugg_ping = core_parser.suggest("pingg")
    assert sugg_ping == 'Did you mean: "ping"?'

    sugg_wait = core_parser.suggest("wait for tenseconds")
    assert sugg_wait is not None
    assert 'Did you mean: "wait for <seconds> seconds"?' in sugg_wait
    assert "(replace <seconds> with a real value)" in sugg_wait

    # Unrelated input returns None
    assert core_parser.suggest("unrelated query with completely different vocabulary") is None


def test_parser_near_misses_must_not_parse(core_parser: RuleParser):
    near_misses = [
        "ping pong",
        "wait",
        "wait for",
        "wait seconds",
        "wait ten seconds",
        "about loca please now",
    ]
    for nm in near_misses:
        assert core_parser(nm) is None, f"Expected '{nm}' to return None, got {core_parser(nm)}"


def test_parser_self_check_real_registry(core_parser: RuleParser):
    failures = core_parser.self_check()
    assert failures == []

