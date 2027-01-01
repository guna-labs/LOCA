"""Pytest configuration and test isolation fixtures."""

import dataclasses
import inspect
import logging
from pathlib import Path
import sys
import urllib.request
import pytest

from loca import __main__ as main_mod
from loca.agents import action_runner as action_runner_mod
from loca.core import brain as brain_mod
from loca.core import llm_client as llm_client_mod
from loca.core import quota as quota_mod
from loca.core import skills as skills_mod
from loca.storage import db as db_mod
from loca.utils import config as config_mod
from loca.utils import consent as consent_mod
from loca.utils import logger as loca_logger


@pytest.fixture(autouse=True)
def isolate_logging(tmp_path: Path):
    """Autouse fixture ensuring that pytest runs never write to the production logs/loca.log.

    Temporarily redirects the 'loca' logger to a temporary test directory and restores
    original handlers upon test completion.
    """
    logger = logging.getLogger("loca")
    original_handlers = list(logger.handlers)
    original_level = logger.level

    # Detach existing handlers
    logger.handlers.clear()

    # Re-initialize logger targeting isolated tmp_path
    loca_logger.setup_logger("loca", log_dir=tmp_path)

    try:
        yield
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers = original_handlers
        logger.setLevel(original_level)


@pytest.fixture(autouse=True)
def isolate_database(monkeypatch):
    """Autouse fixture ensuring that pytest runs never touch or create production data/loca.db."""
    orig_init = db_mod.Database.__init__

    def safe_init(self, db_path=None):
        if db_path is None:
            db_path = ":memory:"
        else:
            resolved = str(Path(db_path))
            if resolved in ("data/loca.db", "data\\loca.db") or Path(db_path).resolve() == Path("data/loca.db").resolve():
                raise RuntimeError("Test attempted to access production database data/loca.db!")
        orig_init(self, db_path)

    monkeypatch.setattr(db_mod.Database, "__init__", safe_init)


@pytest.fixture(autouse=True)
def isolate_consent_store(tmp_path: Path, monkeypatch):
    """Redirect default ConsentStore path to a temp file and seed cloud_notice_version for legacy tests."""
    isolated = tmp_path / "_isolated_consent.json"
    isolated.write_text(
        f'{{"cloud_notice_version": {consent_mod.CLOUD_NOTICE_VERSION}}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(consent_mod, "_default_consent_path", lambda: isolated)


@pytest.fixture(autouse=True)
def isolate_brain_and_network(tmp_path: Path, monkeypatch):
    """Autouse fixture ensuring tests never read real .env, write under data/, or make live HTTP calls."""
    real_root = config_mod.get_project_root().resolve()
    real_data_dir = (real_root / "data").resolve()
    real_env_path = (real_root / ".env").resolve()
    real_settings_path = (real_root / "config" / "settings.toml").resolve()

    default_test_settings = tmp_path / "_isolated_settings.toml"
    default_test_settings.write_text(
        'app_name = "LOCA"\n'
        'log_level = "INFO"\n\n'
        "[brain]\n"
        'order = ["groq"]\n'
        "enabled = false\n"
        'provider = "groq"\n\n'
        "[network]\n"
        "offline_ok = true\n",
        encoding="utf-8",
    )

    # (b) Remove GROQ_API_KEY from environment and block reading real .env or real config/settings.toml
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    orig_dotenv_values = config_mod.dotenv_values
    orig_load_config = config_mod.load_config

    def safe_dotenv_values(dotenv_path=None, *args, **kwargs):
        if dotenv_path is not None and Path(dotenv_path).resolve() == real_env_path:
            return {}
        return orig_dotenv_values(dotenv_path, *args, **kwargs)

    def safe_load_config(config_path=None, env_path=None):
        if config_path is None:
            effective_cfg = default_test_settings
        else:
            if Path(config_path).resolve() == real_settings_path:
                raise RuntimeError("Test attempted to load production config/settings.toml!")
            effective_cfg = config_path

        if env_path is None:
            effective_env = tmp_path / ".blocked_dotenv_in_tests"
        else:
            if Path(env_path).resolve() == real_env_path:
                raise RuntimeError("Test attempted to load production .env file!")
            effective_env = env_path
        return orig_load_config(config_path=effective_cfg, env_path=effective_env)

    monkeypatch.setattr(config_mod, "dotenv_values", safe_dotenv_values)
    for mod in list(sys.modules.values()):
        if mod is not None and getattr(mod, "load_config", None) is orig_load_config:
            monkeypatch.setattr(mod, "load_config", safe_load_config)

    # (a) Redirect QuotaGuard usage_file and Brain examples_file to tmp_path
    orig_quota_init = quota_mod.QuotaGuard.__init__
    orig_brain_init = brain_mod.Brain.__init__

    def _check_not_real_data(path_val: Path | str, label: str):
        resolved = Path(path_val).resolve()
        if resolved == real_data_dir or real_data_dir in resolved.parents:
            raise RuntimeError(f"Test attempted to write {label} inside production data/: {resolved}")

    def safe_quota_init(self, *args, **kwargs):
        sig = inspect.signature(orig_quota_init)
        bound = sig.bind_partial(self, *args, **kwargs)
        uf = bound.arguments.get("usage_file")
        if uf is None:
            bound.arguments["usage_file"] = tmp_path / "brain_usage.json"
        else:
            _check_not_real_data(uf, "QuotaGuard usage_file")
        orig_quota_init(*bound.args, **bound.kwargs)

    def safe_brain_init(self, *args, **kwargs):
        sig = inspect.signature(orig_brain_init)
        bound = sig.bind_partial(self, *args, **kwargs)
        ef = bound.arguments.get("examples_file")
        if ef is None:
            bound.arguments["examples_file"] = tmp_path / "brain_examples.jsonl"
        else:
            _check_not_real_data(ef, "Brain examples_file")
        orig_brain_init(*bound.args, **bound.kwargs)

    monkeypatch.setattr(quota_mod.QuotaGuard, "__init__", safe_quota_init)
    monkeypatch.setattr(brain_mod.Brain, "__init__", safe_brain_init)

    # Redirect SkillStore files and ActionRunner work_dir to tmp_path, and block real PowerShell
    orig_skills_init = skills_mod.SkillStore.__init__
    orig_runner_init = action_runner_mod.ActionRunner.__init__

    def safe_skills_init(self, *args, **kwargs):
        sig = inspect.signature(orig_skills_init)
        bound = sig.bind_partial(self, *args, **kwargs)
        sf = bound.arguments.get("skills_file")
        if sf is None:
            bound.arguments["skills_file"] = tmp_path / "lane_skills.jsonl"
        else:
            _check_not_real_data(sf, "SkillStore skills_file")
        lf = bound.arguments.get("log_file")
        if lf is None:
            bound.arguments["log_file"] = tmp_path / "lane_log.jsonl"
        else:
            _check_not_real_data(lf, "SkillStore log_file")
        orig_skills_init(*bound.args, **bound.kwargs)

    def _blocked_ps_popen(*args, **kwargs):
        pytest.fail("Accidental real PowerShell subprocess in test! Inject a fake popen_fn or ActionRunner.")

    def safe_runner_init(self, *args, **kwargs):
        sig = inspect.signature(orig_runner_init)
        bound = sig.bind_partial(self, *args, **kwargs)
        wd = bound.arguments.get("work_dir")
        if wd is None:
            bound.arguments["work_dir"] = tmp_path / "lane_work"
        else:
            _check_not_real_data(wd, "ActionRunner work_dir")
        if bound.arguments.get("popen_fn") is None:
            bound.arguments["popen_fn"] = _blocked_ps_popen
        orig_runner_init(*bound.args, **bound.kwargs)

    monkeypatch.setattr(skills_mod.SkillStore, "__init__", safe_skills_init)
    monkeypatch.setattr(action_runner_mod.ActionRunner, "__init__", safe_runner_init)

    # (c) Block real HTTP opener unless a fake opener_fn is explicitly injected
    def _blocked_http_opener(*args, **kwargs):
        pytest.fail("Accidental network HTTP call in test! Inject a fake opener_fn or FakeProvider.")

    orig_groq_init = llm_client_mod.GroqProvider.__init__

    def safe_groq_init(self, *args, **kwargs):
        sig = inspect.signature(orig_groq_init)
        bound = sig.bind_partial(self, *args, **kwargs)
        if bound.arguments.get("opener_fn") is None:
            bound.arguments["opener_fn"] = _blocked_http_opener
        orig_groq_init(*bound.args, **bound.kwargs)

    monkeypatch.setattr(llm_client_mod.GroqProvider, "__init__", safe_groq_init)
    monkeypatch.setattr(urllib.request, "urlopen", _blocked_http_opener)

    # (d) Default [brain] enabled to False in build_app unless caller passes explicit settings
    orig_build_app = main_mod.build_app

    def safe_build_app(*args, **kwargs):
        sig = inspect.signature(orig_build_app)
        bound = sig.bind_partial(*args, **kwargs)
        if bound.arguments.get("settings") is None:
            cfg = safe_load_config()
            disabled_brain = dataclasses.replace(cfg.brain, enabled=False)
            bound.arguments["settings"] = dataclasses.replace(cfg, brain=disabled_brain)
        return orig_build_app(*bound.args, **bound.kwargs)

    for mod in list(sys.modules.values()):
        if mod is not None and getattr(mod, "build_app", None) is orig_build_app:
            monkeypatch.setattr(mod, "build_app", safe_build_app)
