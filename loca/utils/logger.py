"""Logging utility for LOCA.

Provides console output and rotating file logging to logs/loca.log
with timestamps, size limits, and UTF-8 encoding. Built in Prompt 1.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from loca.utils.config import Settings, get_project_root, load_config

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup_logger(
    name: str = "loca",
    settings: Settings | None = None,
    log_dir: Path | None = None,
) -> logging.Logger:
    """Configures and returns a logger with console and rotating file handlers.

    Repeated calls for the same name update the level and never add duplicate handlers.
    """
    logger = logging.getLogger(name)

    if settings is None:
        try:
            settings = load_config()
            level_name = settings.log_level
        except Exception:
            level_name = "INFO"
    else:
        level_name = settings.log_level

    log_level = getattr(logging, level_name.upper(), logging.INFO)
    logger.setLevel(log_level)

    # Avoid adding duplicate handlers if already configured
    if logger.handlers:
        for handler in logger.handlers:
            handler.setLevel(log_level)
        return logger

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # Rotating file handler
    target_dir = log_dir if log_dir is not None else (get_project_root() / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "loca.log"

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,  # 1 MB
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    logger.propagate = False
    return logger


def silence_console_info(name: str = "loca"):
    """Raises the console StreamHandler to WARNING level without affecting file logging.

    Calling this multiple times is harmless.
    """
    logger = logging.getLogger(name)
    for handler in logger.handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            handler.setLevel(logging.WARNING)


