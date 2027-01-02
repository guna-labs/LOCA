"""Configuration loader for LOCA.

Loads settings.toml from project root, overlays optional .env configuration,
validates types and logging levels, and provides an immutable settings object
with a masked summary. Built in Prompt 1.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from typing import Any, Mapping

from dotenv import dotenv_values

VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class ConfigError(Exception):
    """Raised when configuration file is missing, invalid TOML, or contains type errors."""
    pass


DEFAULT_ORDER: tuple[str, ...] = ("groq",)
SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"groq"})


@dataclass(frozen=True)
class ProviderConfig:
    key_env: str = "GROQ_API_KEY"
    model: str = ""
    base_url: str = "https://api.groq.com/openai/v1"
    max_calls_per_minute: int = 8
    max_calls_per_day: int = 90
    max_tokens_per_minute: int = 7500
    max_tokens_per_day: int = 190000
    models: tuple[str, ...] = ()
    model_limits: dict[str, dict[str, int]] = None  # type: ignore

    def __post_init__(self):
        if self.model_limits is None:
            object.__setattr__(self, "model_limits", {})
        elif not isinstance(self.model_limits, dict):
            object.__setattr__(self, "model_limits", dict(self.model_limits))


DEFAULT_GROQ_PROVIDER = ProviderConfig()

DEFAULT_ANSWER_TOOLS: tuple[str, ...] = (
    "cpu_status",
    "ram_status",
    "disk_status",
    "battery_status",
    "top_processes",
    "why_slow",
    "check_internet",
    "network_info",
    "audio_status",
    "brightness_get",
)

FORBIDDEN_ANSWER_TOOLS: frozenset[str] = frozenset({
    "find_files",
    "list_folder",
    "file_info",
    "list_trash",
    "wifi_status",
    "check_site",
    "open_result",
    "reveal_result",
    "copy_result",
    "move_result",
    "rename_result",
    "delete_result",
    "empty_trash",
    "restore_trash_item",
    "run_change_action",
})

DEFAULT_ANSWER_MAX_OUTPUT_CHARS = 3000
MAX_ANSWER_MAX_OUTPUT_CHARS = 6000

DEFAULT_SCREEN_TITLE_APPS: tuple[str, ...] = (
    "Settings",
    "File Explorer",
    "Notepad",
    "Calculator",
)

# Browsers, mail clients, and chat apps are NEVER allowed in screen_title_apps.
FORBIDDEN_SCREEN_TITLE_APPS: frozenset[str] = frozenset({
    "chrome",
    "chrome.exe",
    "msedge",
    "msedge.exe",
    "edge",
    "firefox",
    "firefox.exe",
    "brave",
    "brave.exe",
    "opera",
    "opera.exe",
    "vivaldi",
    "vivaldi.exe",
    "arc",
    "arc.exe",
    "iexplore",
    "iexplore.exe",
    "safari",
    "waterfox",
    "librewolf",
    "tor",
    "tor.exe",
    "outlook",
    "outlook.exe",
    "olk",
    "olk.exe",
    "thunderbird",
    "thunderbird.exe",
    "hxmail",
    "hxmail.exe",
    "mail",
    "mailspring",
    "mailspring.exe",
    "whatsapp",
    "whatsapp.exe",
    "telegram",
    "telegram.exe",
    "discord",
    "discord.exe",
    "slack",
    "slack.exe",
    "teams",
    "teams.exe",
    "ms-teams",
    "ms-teams.exe",
    "signal",
    "signal.exe",
    "skype",
    "skype.exe",
    "zoom",
    "zoom.exe",
    "webex",
    "webex.exe",
    "element",
    "element.exe",
    "messenger",
})

CORE_SCREEN_BLOCKED_APPS: tuple[str, ...] = (
    "Code.exe",
    "Antigravity.exe",
    "WindowsTerminal.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "conhost.exe",
    "regedit.exe",
    "mmc.exe",
    "SecurityHealthSystray.exe",
    "SecHealthUI.exe",
    "Windows Security",
    "KeePass.exe",
    "KeePassXC.exe",
    "Bitwarden.exe",
    "1Password.exe",
    "LastPass.exe",
    "Dashlane.exe",
    "Enpass.exe",
    "RoboForm.exe",
    "NordPass.exe",
    "ProtonPass.exe",
)
DEFAULT_SCREEN_BLOCKED_APPS: tuple[str, ...] = CORE_SCREEN_BLOCKED_APPS


@dataclass(frozen=True)
class BrainConfig:
    order: tuple[str, ...] = DEFAULT_ORDER
    enabled: bool = False
    provider: str = "groq"
    timeout_seconds: float = 15.0
    declaration_mode: str = "compact"
    providers: dict[str, ProviderConfig] = None  # type: ignore
    answer_from_results: bool = False
    answer_max_output_chars: int = DEFAULT_ANSWER_MAX_OUTPUT_CHARS
    answer_tools: tuple[str, ...] = DEFAULT_ANSWER_TOOLS
    screen_control_enabled: bool = False
    screen_title_apps: tuple[str, ...] = DEFAULT_SCREEN_TITLE_APPS
    screen_blocked_apps: tuple[str, ...] = DEFAULT_SCREEN_BLOCKED_APPS
    screen_blocked_warning: str | None = None
    gui_actions_enabled: bool = False
    gui_input_mode: str = "auto"
    gui_text_input_method: str = "auto"
    tool_shortlist_enabled: bool = True
    tool_shortlist_size: int = 8
    allow_model_fallback: bool = True
    agent_allow_fallback: bool = True

    def __post_init__(self):
        if self.providers is None:
            provs = {p: ProviderConfig(key_env=f"{p.upper()}_API_KEY", model="") for p in self.order}
            object.__setattr__(self, "providers", provs)
        elif not isinstance(self.providers, dict):
            object.__setattr__(self, "providers", dict(self.providers))

    @property
    def model(self) -> str:
        prov = self.providers.get(self.provider)
        return prov.model if prov else ""


@dataclass(frozen=True)
class NetworkConfig:
    offline_ok: bool


DEFAULT_PROTECTED_APPS: tuple[str, ...] = (
    "command prompt",
    "cmd",
    "powershell",
    "windows powershell",
    "terminal",
    "windows terminal",
    "registry editor",
    "regedit",
    "windows script host",
    "wscript",
    "cscript",
    "mshta",
    "wsl",
    "bash",
    "ubuntu",
    "prompt",
    "git bash",
    "git cmd",
    "anaconda powershell prompt",
)


@dataclass(frozen=True)
class ToolsConfig:
    disabled: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppsConfig:
    protected: tuple[str, ...] = DEFAULT_PROTECTED_APPS


DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = (
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "$Recycle.Bin",
    "System Volume Information",
    "Recovery",
    "AppData",
)

DEFAULT_OPEN_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    "pdf",
    "txt",
    "md",
    "csv",
    "docx",
    "xlsx",
    "pptx",
    "png",
    "jpg",
    "jpeg",
    "gif",
    "bmp",
    "webp",
    "mp3",
    "wav",
    "mp4",
    "mkv",
    "avi",
    "mov",
    "zip",
)

DEFAULT_DEV_FOLDERS: tuple[str, ...] = (
    "site-packages",
    "node_modules",
    "venv",
    ".venv",
    "env",
    ".git",
    "__pycache__",
    ".gradle",
    ".m2",
    ".cache",
    "anaconda3",
    "miniconda3",
    ".conda",
    ".npm",
)

HARDCODED_DENY_EXTENSIONS: frozenset[str] = frozenset({
    "exe",
    "bat",
    "cmd",
    "com",
    "scr",
    "msi",
    "ps1",
    "vbs",
    "js",
    "wsf",
    "hta",
    "lnk",
    "reg",
    "dll",
    "jar",
    "py",
    "pyw",
})


@dataclass(frozen=True)
class FilesConfig:
    excluded_dirs: tuple[str, ...] = DEFAULT_EXCLUDED_DIRS
    open_allowed_extensions: tuple[str, ...] = DEFAULT_OPEN_ALLOWED_EXTENSIONS
    dev_folders: tuple[str, ...] = DEFAULT_DEV_FOLDERS
    protected_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class LaneConfig:
    enabled: bool = True
    timeout_seconds: float = 30.0
    extra_blocked: tuple[str, ...] = ()
    max_script_chars: int = 4000


@dataclass(frozen=True)
class Settings:
    app_name: str
    log_level: str
    brain: BrainConfig
    network: NetworkConfig
    tools: ToolsConfig = ToolsConfig()
    apps: AppsConfig = AppsConfig()
    files: FilesConfig = FilesConfig()
    lane: LaneConfig = LaneConfig()
    provider_keys: dict[str, str | None] = None  # type: ignore

    def __post_init__(self):
        if self.provider_keys is None:
            object.__setattr__(self, "provider_keys", {})

    def provider_key_status(self, provider_name: str) -> str:
        key = self.provider_keys.get(provider_name)
        return "set" if bool(key and key.strip()) else "not set"

    def provider_model_status(self, provider_name: str) -> str:
        prov = self.brain.providers.get(provider_name)
        if prov and prov.model and prov.model.strip():
            return prov.model.strip()
        return "not set"

    def banner_line(self) -> str:
        prov_name = self.brain.provider
        k_status = self.provider_key_status(prov_name)
        m_status = self.provider_model_status(prov_name)
        return f"Brain: {prov_name} (key: {k_status}, model: {m_status})"

    def provider_status_lines(self) -> list[str]:
        lines = []
        for p in self.brain.order:
            k = self.provider_key_status(p)
            m = self.provider_model_status(p)
            lines.append(f"Brain: {p} (key: {k}, model: {m})")
        return lines

    def to_masked_dict(self) -> dict[str, Any]:
        providers_info = []
        for p in self.brain.order:
            providers_info.append({
                "name": p,
                "key_status": self.provider_key_status(p),
                "model_status": self.provider_model_status(p),
            })
        return {
            "app_name": self.app_name,
            "log_level": self.log_level,
            "brain": {
                "provider": self.brain.provider,
                "model": self.brain.model,
                "enabled": self.brain.enabled,
                "declaration_mode": self.brain.declaration_mode,
                "timeout_seconds": self.brain.timeout_seconds,
                "providers": providers_info,
            },
            "network": {
                "offline_ok": self.network.offline_ok,
            },
            "tools": {
                "disabled": list(self.tools.disabled),
            },
        }

    def masked_summary(self) -> str:
        d = self.to_masked_dict()
        lines = [
            f"App Name: {d['app_name']}",
            f"Log Level: {d['log_level']}",
            *self.provider_status_lines(),
            f"Network Offline OK: {d['network']['offline_ok']}",
        ]
        return "\n".join(lines)


def get_project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _validate_type(value: Any, expected_type: type, field_name: str, file_path: Path):
    if not isinstance(value, expected_type) or (expected_type is int and isinstance(value, bool)):
        raise ConfigError(
            f"Type error in {file_path}: field '{field_name}' must be of type {expected_type.__name__}, got {type(value).__name__}."
        )


def _validate_int_range(value: Any, field_name: str, file_path: Path, *, minimum: int = 1, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or (maximum is not None and value > maximum):
        if maximum is not None:
            raise ConfigError(
                f"Type/range error in {file_path}: field '{field_name}' must be an integer between {minimum} and {maximum}."
            )
        raise ConfigError(
            f"Type/range error in {file_path}: field '{field_name}' must be an integer >= {minimum}."
        )
    return value


def load_config(
    config_path: Path | None = None,
    env_path: Path | None = None,
) -> Settings:
    root = get_project_root()
    toml_file = config_path if config_path is not None else (root / "config" / "settings.toml")
    dotenv_file = env_path if env_path is not None else (root / ".env")

    if not toml_file.exists():
        raise ConfigError(f"Configuration file not found: {toml_file}")

    try:
        with open(toml_file, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Invalid TOML in {toml_file}: {e}")
    except Exception as e:
        raise ConfigError(f"Error reading configuration file {toml_file}: {e}")

    # Validate root fields
    app_name = data.get("app_name", "LOCA")
    _validate_type(app_name, str, "app_name", toml_file)

    log_level = data.get("log_level", "INFO")
    _validate_type(log_level, str, "log_level", toml_file)
    normalized_log_level = log_level.upper()
    if normalized_log_level not in VALID_LOG_LEVELS:
        raise ConfigError(
            f"Invalid log_level in {toml_file}: '{log_level}'. Must be one of {sorted(VALID_LOG_LEVELS)}."
        )

    # Validate brain section (fail closed on bad types or unknown keys)
    brain_data = data.get("brain")
    if not isinstance(brain_data, dict):
        raise ConfigError(f"Missing or invalid [brain] section in {toml_file}.")

    allowed_brain_keys = {
        "order",
        "enabled",
        "provider",
        "timeout_seconds",
        "declaration_mode",
        "providers",
        "answer_from_results",
        "answer_max_output_chars",
        "answer_tools",
        "screen_control_enabled",
        "screen_title_apps",
        "screen_blocked_apps",
        "gui_actions_enabled",
        "gui_input_mode",
        "gui_text_input_method",
        "tool_shortlist_enabled",
        "tool_shortlist_size",
    }
    for k in brain_data:
        if k.startswith("voice_"):
            # Backward compatibility: ignore legacy voice_* settings in older settings.toml files.
            continue
        if k.startswith("screen_act_"):
            # Backward compatibility: ignore legacy Prompt 13B screen_act_* settings in settings.toml.
            continue
        if k not in allowed_brain_keys:
            raise ConfigError(f"Unknown key '{k}' in [brain] in {toml_file}.")

    raw_order = brain_data.get("order", list(DEFAULT_ORDER))
    if not isinstance(raw_order, list) or not all(isinstance(x, str) for x in raw_order):
        raise ConfigError(f"Type error in {toml_file}: field 'brain.order' must be a list of strings.")
    for p in raw_order:
        if p not in SUPPORTED_PROVIDERS:
            raise ConfigError(
                f"Unsupported provider '{p}' in 'brain.order' in {toml_file}. Only {sorted(SUPPORTED_PROVIDERS)} supported."
            )
    brain_order = tuple(raw_order)

    brain_enabled = brain_data.get("enabled", False)
    _validate_type(brain_enabled, bool, "brain.enabled", toml_file)

    brain_provider = brain_data.get("provider", "groq")
    _validate_type(brain_provider, str, "brain.provider", toml_file)
    if brain_provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"Unsupported provider '{brain_provider}' in 'brain.provider' in {toml_file}. Only {sorted(SUPPORTED_PROVIDERS)} supported."
        )

    raw_timeout = brain_data.get("timeout_seconds", 15)
    if not isinstance(raw_timeout, (int, float)) or raw_timeout <= 0:
        raise ConfigError(f"Type error in {toml_file}: field 'brain.timeout_seconds' must be a positive number.")
    timeout_seconds = float(raw_timeout)

    declaration_mode = brain_data.get("declaration_mode", "compact")
    _validate_type(declaration_mode, str, "brain.declaration_mode", toml_file)
    if declaration_mode not in ("compact", "full"):
        raise ConfigError(f"Invalid declaration_mode in {toml_file}: '{declaration_mode}'. Must be 'compact' or 'full'.")

    answer_from_results = brain_data.get("answer_from_results", False)
    _validate_type(answer_from_results, bool, "brain.answer_from_results", toml_file)

    raw_answer_max = brain_data.get("answer_max_output_chars", DEFAULT_ANSWER_MAX_OUTPUT_CHARS)
    if (
        isinstance(raw_answer_max, bool)
        or not isinstance(raw_answer_max, int)
        or raw_answer_max <= 0
        or raw_answer_max > MAX_ANSWER_MAX_OUTPUT_CHARS
    ):
        raise ConfigError(
            f"Type/range error in {toml_file}: field 'brain.answer_max_output_chars' must be an integer between 1 and {MAX_ANSWER_MAX_OUTPUT_CHARS}."
        )
    answer_max_output_chars = raw_answer_max

    raw_answer_tools = brain_data.get("answer_tools", list(DEFAULT_ANSWER_TOOLS))
    if not isinstance(raw_answer_tools, list) or not all(isinstance(x, str) and x.strip() for x in raw_answer_tools):
        raise ConfigError(
            f"Type error in {toml_file}: field 'brain.answer_tools' must be a list of non-empty strings."
        )
    for t_name in raw_answer_tools:
        if t_name.strip() in FORBIDDEN_ANSWER_TOOLS:
            raise ConfigError(
                f"Forbidden tool '{t_name}' in 'brain.answer_tools' in {toml_file}."
            )
    answer_tools = tuple(t_name.strip() for t_name in raw_answer_tools)

    screen_control_enabled = brain_data.get("screen_control_enabled", False)
    _validate_type(screen_control_enabled, bool, "brain.screen_control_enabled", toml_file)

    tool_shortlist_enabled = brain_data.get("tool_shortlist_enabled", True)
    _validate_type(tool_shortlist_enabled, bool, "brain.tool_shortlist_enabled", toml_file)

    raw_shortlist_size = brain_data.get("tool_shortlist_size", 8)
    if isinstance(raw_shortlist_size, bool) or not isinstance(raw_shortlist_size, int) or raw_shortlist_size < 1 or raw_shortlist_size > 100:
        raise ConfigError(
            f"Type/range error in {toml_file}: field 'brain.tool_shortlist_size' must be an integer between 1 and 100."
        )
    tool_shortlist_size = raw_shortlist_size

    raw_title_apps = brain_data.get("screen_title_apps", list(DEFAULT_SCREEN_TITLE_APPS))
    if not isinstance(raw_title_apps, list) or not all(isinstance(x, str) and x.strip() for x in raw_title_apps):
        raise ConfigError(
            f"Type error in {toml_file}: field 'brain.screen_title_apps' must be a list of non-empty strings."
        )
    cleaned_title_apps: list[str] = []
    for app_entry in raw_title_apps:
        app_clean = app_entry.strip()
        app_norm = app_clean.lower()
        app_stem = app_norm[:-4] if app_norm.endswith(".exe") else app_norm
        if app_norm in FORBIDDEN_SCREEN_TITLE_APPS or app_stem in FORBIDDEN_SCREEN_TITLE_APPS:
            raise ConfigError(
                f"Forbidden browser/mail/chat app '{app_clean}' in 'brain.screen_title_apps' in {toml_file}."
            )
        cleaned_title_apps.append(app_clean)
    screen_title_apps = tuple(dict.fromkeys(cleaned_title_apps))

    raw_blocked_apps = brain_data.get("screen_blocked_apps")
    screen_blocked_warning: str | None = None
    if raw_blocked_apps is None:
        screen_blocked_apps = DEFAULT_SCREEN_BLOCKED_APPS
    else:
        if not isinstance(raw_blocked_apps, list) or not all(isinstance(x, str) and x.strip() for x in raw_blocked_apps):
            raise ConfigError(
                f"Type error in {toml_file}: field 'brain.screen_blocked_apps' must be a list of non-empty strings."
            )
        user_blocked = [x.strip() for x in raw_blocked_apps]
        user_norms = set()
        for entry in user_blocked:
            low = entry.lower()
            user_norms.add(low)
            if low.endswith(".exe"):
                user_norms.add(low[:-4])
        missing_core: list[str] = []
        for core_item in CORE_SCREEN_BLOCKED_APPS:
            c_low = core_item.lower()
            c_stem = c_low[:-4] if c_low.endswith(".exe") else c_low
            if c_low not in user_norms and c_stem not in user_norms:
                missing_core.append(core_item)
        if missing_core:
            screen_blocked_warning = (
                "Warning: brain.screen_blocked_apps omitted core blocked defaults "
                f"({', '.join(missing_core)}); keeping core defaults active."
            )
            import logging as _logging

            _logging.getLogger("loca").warning(screen_blocked_warning)
        merged_blocked = list(CORE_SCREEN_BLOCKED_APPS)
        seen_blocked = {item.lower() for item in merged_blocked}
        for item in user_blocked:
            if item.lower() not in seen_blocked:
                seen_blocked.add(item.lower())
                merged_blocked.append(item)
        screen_blocked_apps = tuple(merged_blocked)

    providers_table = brain_data.get("providers", {})
    gui_actions_enabled = brain_data.get("gui_actions_enabled", False)
    _validate_type(gui_actions_enabled, bool, "brain.gui_actions_enabled", toml_file)

    gui_input_mode = brain_data.get("gui_input_mode", "auto")
    _validate_type(gui_input_mode, str, "brain.gui_input_mode", toml_file)
    if gui_input_mode not in ("auto", "mouse"):
        raise ConfigError(
            f"Invalid gui_input_mode in {toml_file}: '{gui_input_mode}'. Must be 'auto' or 'mouse'."
        )
    gui_text_input_method = brain_data.get("gui_text_input_method", "auto")
    _validate_type(gui_text_input_method, str, "brain.gui_text_input_method", toml_file)
    if gui_text_input_method not in ("auto", "unicode", "vk"):
        raise ConfigError(
            f"Invalid gui_text_input_method in {toml_file}: '{gui_text_input_method}'. Must be 'auto', 'unicode', or 'vk'."
        )
    allow_model_fallback = brain_data.get("allow_model_fallback", True)
    _validate_type(allow_model_fallback, bool, "brain.allow_model_fallback", toml_file)
    agent_allow_fallback = brain_data.get("agent_allow_fallback", True)
    _validate_type(agent_allow_fallback, bool, "brain.agent_allow_fallback", toml_file)
    if not isinstance(providers_table, dict):
        raise ConfigError(f"Type error in {toml_file}: section 'brain.providers' must be a table.")

    parsed_providers: dict[str, ProviderConfig] = {}
    for p in brain_order:
        parsed_providers[p] = ProviderConfig(key_env=f"{p.upper()}_API_KEY", model="")

    for prov_name, prov_dict in providers_table.items():
        if prov_name not in SUPPORTED_PROVIDERS:
            raise ConfigError(
                f"Unsupported provider table 'brain.providers.{prov_name}' in {toml_file}. Only {sorted(SUPPORTED_PROVIDERS)} supported."
            )
        if not isinstance(prov_dict, dict):
            raise ConfigError(f"Type error in {toml_file}: provider '{prov_name}' must be a table.")
        
        base_url = prov_dict.get("base_url", "https://api.groq.com/openai/v1")
        _validate_type(base_url, str, f"brain.providers.{prov_name}.base_url", toml_file)

        model = prov_dict.get("model", "")
        _validate_type(model, str, f"brain.providers.{prov_name}.model", toml_file)

        key_env = prov_dict.get("key_env", f"{prov_name.upper()}_API_KEY")
        _validate_type(key_env, str, f"brain.providers.{prov_name}.key_env", toml_file)

        max_cpm = prov_dict.get("max_calls_per_minute", 8)
        _validate_type(max_cpm, int, f"brain.providers.{prov_name}.max_calls_per_minute", toml_file)

        max_cpd = prov_dict.get("max_calls_per_day", 90)
        _validate_type(max_cpd, int, f"brain.providers.{prov_name}.max_calls_per_day", toml_file)

        max_tpm = prov_dict.get("max_tokens_per_minute", 7500)
        _validate_type(max_tpm, int, f"brain.providers.{prov_name}.max_tokens_per_minute", toml_file)

        max_tpd = prov_dict.get("max_tokens_per_day", 190000)
        _validate_type(max_tpd, int, f"brain.providers.{prov_name}.max_tokens_per_day", toml_file)

        raw_models = prov_dict.get("models")
        models_tuple: tuple[str, ...] = ()
        if raw_models is not None:
            if not isinstance(raw_models, list) or not all(isinstance(m, str) for m in raw_models):
                raise ConfigError(f"brain.providers.{prov_name}.models must be a list of strings in {toml_file}.")
            models_tuple = tuple(m.strip() for m in raw_models if m.strip())

        raw_mlimits = prov_dict.get("model_limits")
        model_limits_map: dict[str, dict[str, int]] = {}
        if isinstance(raw_mlimits, dict):
            for mname, mdict in raw_mlimits.items():
                if isinstance(mdict, dict):
                    clean_m: dict[str, int] = {}
                    for lk in ("max_calls_per_minute", "max_calls_per_day", "max_tokens_per_minute", "max_tokens_per_day"):
                        if lk in mdict and isinstance(mdict[lk], int) and not isinstance(mdict[lk], bool):
                            clean_m[lk] = int(mdict[lk])
                    if clean_m:
                        model_limits_map[str(mname).strip()] = clean_m

        parsed_providers[prov_name] = ProviderConfig(
            base_url=base_url,
            model=model,
            key_env=key_env,
            max_calls_per_minute=max_cpm,
            max_calls_per_day=max_cpd,
            max_tokens_per_minute=max_tpm,
            max_tokens_per_day=max_tpd,
            models=models_tuple,
            model_limits=model_limits_map,
        )

    # Validate network section
    network_data = data.get("network")
    if not isinstance(network_data, dict):
        raise ConfigError(f"Missing or invalid [network] section in {toml_file}.")

    offline_ok = network_data.get("offline_ok", True)
    _validate_type(offline_ok, bool, "network.offline_ok", toml_file)

    # Validate tools section
    tools_data = data.get("tools", {})
    if not isinstance(tools_data, dict):
        raise ConfigError(f"Type error in {toml_file}: section '[tools]' must be a table.")

    disabled_list = tools_data.get("disabled", [])
    if not isinstance(disabled_list, list) or not all(isinstance(x, str) for x in disabled_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'tools.disabled' must be a list of strings."
        )

    # Validate apps section
    apps_data = data.get("apps", {})
    if not isinstance(apps_data, dict):
        raise ConfigError(f"Type error in {toml_file}: section '[apps]' must be a table.")

    protected_list = apps_data.get("protected", list(DEFAULT_PROTECTED_APPS))
    if not isinstance(protected_list, list) or not all(isinstance(x, str) for x in protected_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'apps.protected' must be a list of strings."
        )

    # Validate files section
    files_data = data.get("files", {})
    if not isinstance(files_data, dict):
        raise ConfigError(f"Type error in {toml_file}: section '[files]' must be a table.")

    excluded_dirs_list = files_data.get("excluded_dirs", list(DEFAULT_EXCLUDED_DIRS))
    if not isinstance(excluded_dirs_list, list) or not all(isinstance(x, str) for x in excluded_dirs_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'files.excluded_dirs' must be a list of strings."
        )

    open_allowed_list = files_data.get("open_allowed_extensions", list(DEFAULT_OPEN_ALLOWED_EXTENSIONS))
    if not isinstance(open_allowed_list, list) or not all(isinstance(x, str) for x in open_allowed_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'files.open_allowed_extensions' must be a list of strings."
        )

    dev_folders_list = files_data.get("dev_folders", list(DEFAULT_DEV_FOLDERS))
    if not isinstance(dev_folders_list, list) or not all(isinstance(x, str) for x in dev_folders_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'files.dev_folders' must be a list of strings."
        )

    protected_paths_list = files_data.get("protected_paths", [])
    if not isinstance(protected_paths_list, list) or not all(isinstance(x, str) for x in protected_paths_list):
        raise ConfigError(
            f"Type error in {toml_file}: field 'files.protected_paths' must be a list of strings."
        )

    # Validate [lane] section (fail closed on bad types or unknown keys)
    lane_data = data.get("lane")
    if lane_data is None:
        lane_enabled = bool(brain_enabled)
        lane_timeout = 30.0
        lane_extra_blocked: list[str] = []
        lane_max_chars = 4000
    else:
        if not isinstance(lane_data, dict):
            raise ConfigError(f"Type error in {toml_file}: section '[lane]' must be a table.")
        allowed_lane_keys = {"enabled", "timeout_seconds", "extra_blocked", "max_script_chars"}
        for k in lane_data:
            if k not in allowed_lane_keys:
                raise ConfigError(f"Unknown key '{k}' in [lane] in {toml_file}.")
        lane_enabled = lane_data.get("enabled", bool(brain_enabled))
        _validate_type(lane_enabled, bool, "lane.enabled", toml_file)

        raw_lane_timeout = lane_data.get("timeout_seconds", 30)
        if (
            isinstance(raw_lane_timeout, bool)
            or not isinstance(raw_lane_timeout, (int, float))
            or raw_lane_timeout <= 0
            or raw_lane_timeout > 60
        ):
            raise ConfigError(
                f"Type/range error in {toml_file}: field 'lane.timeout_seconds' must be a number between 1 and 60."
            )
        lane_timeout = float(raw_lane_timeout)

        lane_extra_blocked = lane_data.get("extra_blocked", [])
        if not isinstance(lane_extra_blocked, list) or not all(isinstance(x, str) for x in lane_extra_blocked):
            raise ConfigError(
                f"Type error in {toml_file}: field 'lane.extra_blocked' must be a list of strings."
            )

        raw_max_chars = lane_data.get("max_script_chars", 4000)
        if isinstance(raw_max_chars, bool) or not isinstance(raw_max_chars, int) or raw_max_chars <= 0 or raw_max_chars > 4000:
            raise ConfigError(
                f"Type/range error in {toml_file}: field 'lane.max_script_chars' must be an integer between 1 and 4000."
            )
        lane_max_chars = raw_max_chars

    # Check .env if present (overlay without error if missing)
    dotenv_vals: dict[str, str | None] = {}
    if dotenv_file.exists():
        dotenv_vals = dotenv_values(dotenv_file)

    provider_keys: dict[str, str | None] = {}
    for prov_name, prov_cfg in parsed_providers.items():
        key_val = None
        if prov_cfg.key_env:
            key_val = dotenv_vals.get(prov_cfg.key_env)
            if not key_val:
                key_val = os.environ.get(prov_cfg.key_env)
        provider_keys[prov_name] = key_val if (key_val and key_val.strip()) else None

    return Settings(
        app_name=app_name,
        log_level=normalized_log_level,
        brain=BrainConfig(
            order=brain_order,
            enabled=brain_enabled,
            provider=brain_provider,
            timeout_seconds=timeout_seconds,
            declaration_mode=declaration_mode,
            providers=parsed_providers,
            answer_from_results=answer_from_results,
            answer_max_output_chars=answer_max_output_chars,
            answer_tools=answer_tools,
            screen_control_enabled=screen_control_enabled,
            screen_title_apps=screen_title_apps,
            screen_blocked_apps=screen_blocked_apps,
            screen_blocked_warning=screen_blocked_warning,
            gui_actions_enabled=gui_actions_enabled,
            gui_input_mode=gui_input_mode,
            gui_text_input_method=gui_text_input_method,
            tool_shortlist_enabled=tool_shortlist_enabled,
            tool_shortlist_size=tool_shortlist_size,
            allow_model_fallback=allow_model_fallback,
            agent_allow_fallback=agent_allow_fallback,
        ),
        network=NetworkConfig(
            offline_ok=offline_ok,
        ),
        tools=ToolsConfig(
            disabled=tuple(disabled_list),
        ),
        apps=AppsConfig(
            protected=tuple(protected_list),
        ),
        files=FilesConfig(
            excluded_dirs=tuple(excluded_dirs_list),
            open_allowed_extensions=tuple(open_allowed_list),
            dev_folders=tuple(dev_folders_list),
            protected_paths=tuple(protected_paths_list),
        ),
        lane=LaneConfig(
            enabled=lane_enabled,
            timeout_seconds=lane_timeout,
            extra_blocked=tuple(lane_extra_blocked),
            max_script_chars=lane_max_chars,
        ),
        provider_keys=provider_keys,
    )


def validate_tools_config(settings: Settings, registered_tool_names: Any) -> None:
    """Validates that all tool names in [tools].disabled exist in registered tools.

    Fails closed: typos or unknown tool names raise ConfigError to prevent leaving
    unintended tools enabled.
    """
    if not hasattr(settings, "tools") or settings.tools is None:
        return
    disabled = settings.tools.disabled
    if not isinstance(disabled, (list, tuple)):
        raise ConfigError("Field 'tools.disabled' must be a list of strings.")
    for x in disabled:
        if not isinstance(x, str):
            raise ConfigError(f"Elements in 'tools.disabled' must be a string, got {type(x).__name__}.")
    valid_names = set(registered_tool_names)
    for name in disabled:
        if name not in valid_names:
            raise ConfigError(f"settings: unknown tool '{name}' in [tools] disabled")


def validate_apps_config(settings: Settings) -> None:
    """Validates that [apps].protected is a list/tuple of strings."""
    if not hasattr(settings, "apps") or settings.apps is None:
        return
    protected = settings.apps.protected
    if not isinstance(protected, (list, tuple)):
        raise ConfigError("Field 'apps.protected' must be a list of strings.")
    for x in protected:
        if not isinstance(x, str):
            raise ConfigError(f"Elements in 'apps.protected' must be a string, got {type(x).__name__}.")


def validate_files_config(settings: Settings) -> None:
    """Validates that [files] settings are valid lists/tuples of strings."""
    if not hasattr(settings, "files") or settings.files is None:
        return
    excluded = settings.files.excluded_dirs
    if not isinstance(excluded, (list, tuple)):
        raise ConfigError("Field 'files.excluded_dirs' must be a list of strings.")
    for x in excluded:
        if not isinstance(x, str):
            raise ConfigError(f"Elements in 'files.excluded_dirs' must be a string, got {type(x).__name__}.")

    allowed = settings.files.open_allowed_extensions
    if not isinstance(allowed, (list, tuple)):
        raise ConfigError("Field 'files.open_allowed_extensions' must be a list of strings.")
    for x in allowed:
        if not isinstance(x, str):
            raise ConfigError(f"Elements in 'files.open_allowed_extensions' must be a string, got {type(x).__name__}.")

    dev = getattr(settings.files, "dev_folders", None)
    if dev is None or not isinstance(dev, (list, tuple)):
        raise ConfigError("Field 'files.dev_folders' must be a list of strings.")
    for x in dev:
        if not isinstance(x, str):
            raise ConfigError(f"Elements in 'files.dev_folders' must be a string, got {type(x).__name__}.")

    protected = getattr(settings.files, "protected_paths", None)
    if protected is not None:
        if not isinstance(protected, (list, tuple)):
            raise ConfigError("Field 'files.protected_paths' must be a list of strings.")
        for x in protected:
            if not isinstance(x, str):
                raise ConfigError(f"Elements in 'files.protected_paths' must be a string, got {type(x).__name__}.")



