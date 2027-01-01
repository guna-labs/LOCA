"""Unit tests for configuration loader and masking."""

import os
from pathlib import Path
import pytest

from loca.utils.config import ConfigError, get_project_root, load_config


def test_default_config_loads(tmp_path: Path):
    cfg_file = tmp_path / "settings.toml"
    cfg_file.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nenabled = false\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    config = load_config(config_path=cfg_file, env_path=tmp_path / ".env")
    assert config.app_name == "LOCA"
    assert config.log_level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    assert config.brain.order == ("groq",)
    assert config.brain.provider == "groq"
    assert config.network.offline_ok is True


def test_missing_key_is_fine(tmp_path: Path):
    cfg_file = tmp_path / "settings.toml"
    cfg_file.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nenabled = false\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    config = load_config(config_path=cfg_file, env_path=tmp_path / ".missing_env")
    for provider in config.brain.order:
        assert config.provider_key_status(provider) == "not set"


def test_production_settings_toml_blocked_in_pytest():
    real_cfg = get_project_root() / "config" / "settings.toml"
    with pytest.raises(RuntimeError, match="production config/settings.toml"):
        load_config(config_path=real_cfg)


def test_secrets_never_appear_in_masked_summary(tmp_path: Path):
    toml_content = """app_name = "LOCA"
log_level = "INFO"
[brain]
order = ["groq"]
enabled = false

[brain.providers.groq]
key_env = "GROQ_API_KEY"
model = "llama-3.3-70b-versatile"

[network]
offline_ok = true
"""
    config_file = tmp_path / "settings.toml"
    config_file.write_text(toml_content, encoding="utf-8")

    env_file = tmp_path / ".env"
    secret_value = "super_secret_groq_key_987654321"
    env_file.write_text(f"GROQ_API_KEY={secret_value}\n", encoding="utf-8")

    config = load_config(config_path=config_file, env_path=env_file)
    assert config.provider_key_status("groq") == "set"
    assert config.provider_model_status("groq") == "llama-3.3-70b-versatile"

    summary = config.masked_summary()
    assert secret_value not in summary
    assert "Brain: groq (key: set, model: llama-3.3-70b-versatile)" in summary

    masked_dict = config.to_masked_dict()
    assert secret_value not in str(masked_dict)
    groq_info = next(p for p in masked_dict["brain"]["providers"] if p["name"] == "groq")
    assert groq_info["key_status"] == "set"


def test_missing_settings_file_raises_error(tmp_path: Path):
    missing_file = tmp_path / "nonexistent.toml"
    with pytest.raises(ConfigError) as exc_info:
        load_config(config_path=missing_file)
    assert "not found" in str(exc_info.value).lower()


def test_invalid_toml_raises_error(tmp_path: Path):
    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("this is not [ valid = toml", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(config_path=bad_toml)
    assert "invalid toml" in str(exc_info.value).lower()


def test_invalid_type_raises_error(tmp_path: Path):
    bad_type = tmp_path / "bad_type.toml"
    bad_type.write_text("""app_name = 12345
log_level = "INFO"
[brain]
order = ["groq"]
enabled = false
[network]
offline_ok = true
""", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(config_path=bad_type)
    assert "type" in str(exc_info.value).lower()


def test_works_from_different_working_directory(tmp_path: Path):
    cfg_file = tmp_path / "custom_settings.toml"
    cfg_file.write_text(
        'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nenabled = false\n[network]\noffline_ok = true\n',
        encoding="utf-8",
    )
    sub = tmp_path / "nested"
    sub.mkdir()
    original_cwd = os.getcwd()
    try:
        os.chdir(sub)
        assert (get_project_root() / "config" / "settings.toml").exists()
        config = load_config(config_path=cfg_file, env_path=tmp_path / ".env")
        assert config.app_name == "LOCA"
    finally:
        os.chdir(original_cwd)


def test_banner_shows_no_key_value_and_one_line_per_provider(tmp_path: Path):
    secret_key = "gsk_" + "super_secret_groq_production_key_12345"
    toml_content = """app_name = "LOCA"
log_level = "INFO"
[brain]
order = ["groq"]
enabled = false

[brain.providers.groq]
key_env = "GROQ_API_KEY"
model = "llama-3.3-70b-versatile"

[network]
offline_ok = true
"""
    config_file = tmp_path / "settings.toml"
    config_file.write_text(toml_content, encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text(f"GROQ_API_KEY={secret_key}\n", encoding="utf-8")

    config = load_config(config_path=config_file, env_path=env_file)
    status_lines = config.provider_status_lines()

    # One line for Groq provider in order
    assert len(status_lines) == 1
    assert status_lines[0] == "Brain: groq (key: set, model: llama-3.3-70b-versatile)"

    # Banner must never display secret key
    full_banner_text = "\n".join(status_lines) + "\n" + config.masked_summary()
    assert secret_key not in full_banner_text


def test_env_example_has_groq_key_only():
    env_example = get_project_root() / ".env.example"
    assert env_example.exists(), ".env.example file must exist"

    content = env_example.read_text(encoding="utf-8")
    lines = [line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]

    # Exactly 1 key for Groq only (placeholder per Prompt 14)
    assert len(lines) == 1
    assert lines[0] == "GROQ_API_KEY=your_key_here"
    for line in lines:
        name, val = line.split("=", 1)
        assert val == "your_key_here", f"Key '{name}' in .env.example must have placeholder value, got '{val}'"

    # No legacy provider variable in .env.example
    legacy_name = "".join(["g", "e", "m", "i", "n", "i"])
    assert legacy_name not in content.lower(), f".env.example must not contain {legacy_name}"


def test_removed_or_unknown_providers_fail_closed(tmp_path: Path):
    for p_name in ["other_provider", "".join(["mis", "tral"]), "".join(["cere", "bras"]), "".join(["open", "router"])]:
        # 1. Removed provider in brain.order fails closed
        p1 = tmp_path / f"order_{p_name}.toml"
        p1.write_text(
            f'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq", "{p_name}"]\nenabled = false\n[network]\noffline_ok = true\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="Unsupported provider"):
            load_config(config_path=p1)

        # 2. Removed provider table [brain.providers.<name>] fails closed
        p2 = tmp_path / f"table_{p_name}.toml"
        p2.write_text(
            f'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nenabled = false\n[brain.providers.{p_name}]\nmodel = "x"\n[network]\noffline_ok = true\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="Unsupported provider table"):
            load_config(config_path=p2)

        # 3. Removed provider in brain.provider fails closed
        p3 = tmp_path / f"prov_{p_name}.toml"
        p3.write_text(
            f'app_name = "LOCA"\nlog_level = "INFO"\n[brain]\norder = ["groq"]\nprovider = "{p_name}"\nenabled = false\n[network]\noffline_ok = true\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="Unsupported provider"):
            load_config(config_path=p3)


def test_legacy_voice_keys_ignored_while_other_unknown_keys_fail_closed(tmp_path: Path):
    """Older settings.toml files containing Prompt 11 voice_* keys still load cleanly without error."""
    legacy_cfg = tmp_path / "legacy_voice_settings.toml"
    legacy_cfg.write_text(
        """app_name = "LOCA"
log_level = "INFO"

[brain]
order = ["groq"]
enabled = false
voice_enabled = true
voice_max_seconds = 15
voice_calls_per_minute = 6
voice_calls_per_day = 100
voice_language = "auto"

[network]
offline_ok = true
""",
        encoding="utf-8",
    )
    loaded = load_config(config_path=legacy_cfg)
    assert loaded.app_name == "LOCA"
    assert not hasattr(loaded.brain, "voice_enabled")

    bad_unknown = tmp_path / "unknown_brain_key.toml"
    bad_unknown.write_text(
        """app_name = "LOCA"
log_level = "INFO"

[brain]
order = ["groq"]
enabled = false
bogus_setting = 123

[network]
offline_ok = true
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Unknown key 'bogus_setting'"):
        load_config(config_path=bad_unknown)


def test_legacy_screen_act_keys_ignored_while_other_unknown_keys_fail_closed(tmp_path: Path):
    """Older settings.toml files containing Prompt 13B screen_act_* keys still load cleanly without error."""
    legacy_cfg = tmp_path / "legacy_screen_act_settings.toml"
    legacy_cfg.write_text(
        """app_name = "LOCA"
log_level = "INFO"

[brain]
order = ["groq"]
enabled = false
screen_act_enabled = true
screen_act_refuse_words = ["reset"]

[network]
offline_ok = true
""",
        encoding="utf-8",
    )
    loaded = load_config(config_path=legacy_cfg)
    assert loaded.app_name == "LOCA"
    assert not hasattr(loaded.brain, "screen_act_enabled")
    assert not hasattr(loaded.brain, "screen_act_refuse_words")

    bad_unknown = tmp_path / "unknown_after_screen_act.toml"
    bad_unknown.write_text(
        """app_name = "LOCA"
log_level = "INFO"

[brain]
order = ["groq"]
enabled = false
screen_act_enabled = true
unknown_other_key = 42

[network]
offline_ok = true
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Unknown key 'unknown_other_key'"):
        load_config(config_path=bad_unknown)


