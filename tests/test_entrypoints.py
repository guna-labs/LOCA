"""Entry-point smoke tests for LOCA dev commands using REAL config from settings.example.toml (Prompt 18B)."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

import loca.__main__ as main_mod
from loca.agents.gui_backend import FakeGuiBackend
from loca.core.llm_client import BrainResult
from loca.core.quota import QuotaGuard, build_provider_and_quota
from loca.utils.config import load_config
from loca.utils.consent import ConsentStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_TOML = PROJECT_ROOT / "config" / "settings.example.toml"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "ui"


def _load_real_config(tmp_path: Path, *, screen_on: bool = True, gui_on: bool = True):
    env_file = tmp_path / "empty.env"
    env_file.write_text("", encoding="utf-8")
    cfg = load_config(config_path=EXAMPLE_TOML, env_path=env_file)
    new_brain = replace(
        cfg.brain,
        screen_control_enabled=screen_on,
        gui_actions_enabled=gui_on,
    )
    return replace(cfg, brain=new_brain)


def test_real_config_factory_builds_provider_and_quota_without_attribute_error(tmp_path: Path) -> None:
    cfg = _load_real_config(tmp_path)
    prov, qg = build_provider_and_quota(cfg, usage_file=tmp_path / "usage.json")
    assert prov is not None
    assert isinstance(qg, QuotaGuard)
    assert qg.max_calls_per_minute == cfg.brain.providers["groq"].max_calls_per_minute
    assert qg.max_tokens_per_minute == cfg.brain.providers["groq"].max_tokens_per_minute


def test_run_agent_demo_uses_shared_factory_and_never_hand_reads_brain_quota() -> None:
    src = Path(main_mod.__file__).read_text(encoding="utf-8")
    assert "config.brain.max_calls_per_minute" not in src
    assert "config.brain.max_calls_per_day" not in src
    assert "config.brain.max_tokens_per_minute" not in src
    assert "config.brain.max_tokens_per_day" not in src
    assert "build_provider_and_quota(" in src


def test_agent_demo_dry_run_and_act_through_real_main_argparse(tmp_path: Path) -> None:
    cfg = _load_real_config(tmp_path, screen_on=True, gui_on=True)
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_screen_consent()
    store.grant_gui_consent()
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    tc = next(c for c in be.controls.values() if c.class_name == "ToggleSwitch")
    reply_seq = [
        '{"action":"observe","window":0}',
        json.dumps({"action": "toggle", "id": tc.ctrl_id, "expect": "ON", "final": True}),
    ]

    def _fake_build(settings, usage_file=None):
        qg = QuotaGuard(usage_file=tmp_path / "usage.json")
        idx = {"i": 0}
        class _Prov:
            def answer_text(self, *_a, **_kw):
                t = reply_seq[min(idx["i"], len(reply_seq) - 1)]
                idx["i"] += 1
                return BrainResult(ok=True, text=t, tokens_used=110, prompt_tokens=90)
        return _Prov(), qg

    with (
        patch.object(main_mod, "load_config", return_value=cfg),
        patch("loca.core.quota.build_provider_and_quota", side_effect=_fake_build),
        patch("loca.agents.gui_backend.GuiBackend", return_value=be),
        patch("loca.utils.consent.ConsentStore", return_value=store),
        patch("sys.argv", ["loca", "--agent-demo", "toggle item"]),
    ):
        rc_dry = main_mod.main(lock_path=tmp_path / "loca.lock")
    assert rc_dry == 0
    assert be.actions_log == []

    # --act through real main() argparse
    with (
        patch.object(main_mod, "load_config", return_value=cfg),
        patch("loca.core.quota.build_provider_and_quota", side_effect=_fake_build),
        patch("loca.agents.gui_backend.GuiBackend", return_value=be),
        patch("loca.utils.consent.ConsentStore", return_value=store),
        patch("builtins.input", return_value="no"),
        patch("sys.argv", ["loca", "--agent-demo", "toggle item", "--act"]),
    ):
        rc_act = main_mod.main(lock_path=tmp_path / "loca.lock")
    assert rc_act == 0
    assert len(be.actions_log) >= 1


def test_agent_demo_print_prompt_zero_calls_zero_quota_no_secrets(tmp_path: Path) -> None:
    cfg = _load_real_config(tmp_path, screen_on=True, gui_on=True)
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_screen_consent()
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")
    lines: list[str] = []
    called = {"factory": 0}

    def _boom_factory(*_a, **_kw):
        called["factory"] += 1
        raise AssertionError("factory/model must not be called for --print-prompt")

    with patch("loca.core.quota.build_provider_and_quota", side_effect=_boom_factory):
        rc = main_mod.run_agent_demo(
            "toggle item",
            cfg,
            print_prompt=True,
            backend=be,
            consent_store=store,
            output_fn=lines.append,
            log_path=tmp_path / "agent_log.jsonl",
        )
    assert rc == 0
    assert called["factory"] == 0
    assert be.actions_log == []
    joined = "\n".join(lines)
    assert "<untrusted_screen_data>" in joined
    assert "estimated_tokens=" in joined
    assert "controls=" in joined
    assert "model_calls=0" in joined
    assert "quota_reserved=0" in joined
    assert "Authorization" not in joined
    assert ".env" not in joined


def test_agent_demo_consent_refusal_and_missing_screen_consent(tmp_path: Path) -> None:
    cfg = _load_real_config(tmp_path, screen_on=True, gui_on=True)
    empty_store = ConsentStore(tmp_path / "empty_consent.json")
    lines1: list[str] = []
    rc1 = main_mod.run_agent_demo(
        "toggle item",
        cfg,
        consent_store=empty_store,
        output_fn=lines1.append,
    )
    assert rc1 == 1
    assert any("no_screen_consent" in ln for ln in lines1)

    screen_only = ConsentStore(tmp_path / "screen_only.json")
    screen_only.grant_screen_consent()
    lines2: list[str] = []
    rc2 = main_mod.run_agent_demo(
        "toggle item",
        cfg,
        act=True,
        consent_store=screen_only,
        input_fn=lambda _p: "no",
        output_fn=lines2.append,
    )
    assert rc2 == 1
    assert any("consent not granted" in ln.lower() for ln in lines2)


def test_agent_demo_unavailable_provider_and_secret_exception_isolation(tmp_path: Path) -> None:
    cfg = _load_real_config(tmp_path, screen_on=True, gui_on=True)
    store = ConsentStore(tmp_path / "consent.json")
    store.grant_screen_consent()
    be = FakeGuiBackend.from_fixture(FIXTURES_DIR / "display_night_light.json")

    lines_np: list[str] = []
    with patch("loca.core.quota.build_provider_and_quota", return_value=(None, QuotaGuard(usage_file=tmp_path / "u.json"))):
        rc_np = main_mod.run_agent_demo(
            "toggle item",
            cfg,
            backend=be,
            consent_store=store,
            output_fn=lines_np.append,
            log_path=tmp_path / "l.jsonl",
        )
    assert rc_np == 1
    assert any("AI provider unavailable:" in ln for ln in lines_np)

    # Unexpected exception containing SECRET: console prints class name only; SECRET only in temp error file
    err_file = tmp_path / "last_agent_error.txt"
    lines_err: list[str] = []
    with patch("loca.core.gui_loop.run_gui_loop", side_effect=RuntimeError("SECRET_AGENT_ERR_TOKEN")):
        rc_err = main_mod.run_agent_demo(
            "toggle item",
            cfg,
            backend=be,
            provider=object(),
            quota_guard=QuotaGuard(usage_file=tmp_path / "u2.json"),
            consent_store=store,
            output_fn=lines_err.append,
            error_log_path=err_file,
        )
    assert rc_err == 1
    joined = "\n".join(lines_err)
    assert "agent demo error: RuntimeError" in joined
    assert "SECRET" not in joined
    assert err_file.exists()
    assert "SECRET_AGENT_ERR_TOKEN" in err_file.read_text(encoding="utf-8")
