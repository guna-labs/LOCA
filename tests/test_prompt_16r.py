"""Tests for Prompt 16R: CLI GUI consent prompt for --gui-demo and --gui-dump-menu."""

import json
import threading
from pathlib import Path

import pytest

from loca.__main__ import ensure_gui_consent_cli
from loca.agents.gui_actions import GUI_DISABLED_MESSAGE
from loca.utils.consent import ConsentStore, GUI_CONSENT_TEXT, GUI_CONSENT_VERSION


@pytest.mark.parametrize("reply", ["yes", "YES "])
def test_cli_consent_yes_grants_records_and_continues(tmp_path: Path, reply: str):
    store = ConsentStore(tmp_path / "consent.json")
    outs: list[str] = []
    prompts: list[str] = []

    def fake_in(p: str) -> str:
        prompts.append(p)
        return reply

    ok, rc = ensure_gui_consent_cli(store, gui_actions_enabled=True, input_fn=fake_in, output_fn=outs.append)
    assert ok is True and rc == 0
    assert prompts == ["confirm (yes/no)> "]
    assert outs[0] == GUI_CONSENT_TEXT
    assert outs[-1] == "GUI actions consent granted."
    assert store.has_gui_consent(GUI_CONSENT_VERSION) is True


@pytest.mark.parametrize("reply", ["no", "y", "", "yes please"])
def test_cli_consent_non_yes_refuses_and_leaves_store_empty(tmp_path: Path, reply: str):
    store = ConsentStore(tmp_path / "consent.json")
    outs: list[str] = []
    ok, rc = ensure_gui_consent_cli(store, gui_actions_enabled=True, input_fn=lambda _p: reply, output_fn=outs.append)
    assert ok is False and rc != 0
    assert outs[-1] == "GUI consent not granted. Nothing was done."
    assert store.has_gui_consent() is False
    assert not store.consent_file.exists()


@pytest.mark.parametrize("exc_cls", [EOFError, KeyboardInterrupt])
def test_cli_consent_eof_and_interrupt_do_not_grant(tmp_path: Path, exc_cls):
    store = ConsentStore(tmp_path / "consent.json")
    outs: list[str] = []

    def raise_in(_p: str) -> str:
        raise exc_cls()

    ok, rc = ensure_gui_consent_cli(store, gui_actions_enabled=True, input_fn=raise_in, output_fn=outs.append)
    assert ok is False and rc != 0
    assert outs[-1] == "GUI consent not granted. Nothing was done."
    assert store.has_gui_consent() is False


def test_cli_consent_timeout_does_not_grant(tmp_path: Path):
    store = ConsentStore(tmp_path / "consent.json")
    outs: list[str] = []
    release = threading.Event()

    def hanging_in(_p: str) -> str:
        release.wait(timeout=5.0)
        return "yes"

    try:
        ok, rc = ensure_gui_consent_cli(
            store,
            gui_actions_enabled=True,
            input_fn=hanging_in,
            output_fn=outs.append,
            timeout_seconds=0.05,
        )
        assert ok is False and rc != 0
        assert outs[-1] == "GUI consent not granted. Nothing was done."
        assert store.has_gui_consent() is False
    finally:
        release.set()


def test_cli_consent_already_granted_disabled_and_version_bump(tmp_path: Path):
    # Disabled: prints existing off message, never prompts
    store_off = ConsentStore(tmp_path / "off.json")
    outs_off: list[str] = []
    called = [False]

    def fail_if_called(_p: str) -> str:
        called[0] = True
        return "yes"

    ok_off, rc_off = ensure_gui_consent_cli(store_off, gui_actions_enabled=False, input_fn=fail_if_called, output_fn=outs_off.append)
    assert ok_off is False and rc_off != 0
    assert outs_off == [GUI_DISABLED_MESSAGE]
    assert called[0] is False

    # Already granted: no prompt shown
    store_ok = ConsentStore(tmp_path / "ok.json")
    store_ok.grant_gui_consent(GUI_CONSENT_VERSION)
    outs_ok: list[str] = []
    ok_g, rc_g = ensure_gui_consent_cli(store_ok, gui_actions_enabled=True, input_fn=fail_if_called, output_fn=outs_ok.append)
    assert ok_g is True and rc_g == 0
    assert outs_ok == []
    assert called[0] is False

    # Version bump: prompts again
    saved = json.loads(store_ok.consent_file.read_text(encoding="utf-8"))
    saved["gui_actions"]["version"] = GUI_CONSENT_VERSION - 1
    store_ok.consent_file.write_text(json.dumps(saved), encoding="utf-8")
    outs_bump: list[str] = []
    prompts_bump: list[str] = []

    def bump_in(p: str) -> str:
        prompts_bump.append(p)
        return "yes"

    ok_b, rc_b = ensure_gui_consent_cli(store_ok, gui_actions_enabled=True, input_fn=bump_in, output_fn=outs_bump.append)
    assert ok_b is True and rc_b == 0
    assert prompts_bump == ["confirm (yes/no)> "]
    assert store_ok.has_gui_consent(GUI_CONSENT_VERSION) is True
