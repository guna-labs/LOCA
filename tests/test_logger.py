"""Unit tests for logger utility."""

import logging
from pathlib import Path

from loca.utils.logger import setup_logger, silence_console_info


def test_logger_creates_log_file(tmp_path: Path):
    logger = setup_logger("test_loca_file", log_dir=tmp_path)
    logger.info("Test log entry")

    log_file = tmp_path / "loca.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "Test log entry" in content


def test_no_duplicate_handlers_after_repeated_calls(tmp_path: Path):
    logger_name = "test_loca_duplicate"
    logger1 = setup_logger(logger_name, log_dir=tmp_path)
    handler_count_1 = len(logger1.handlers)

    logger2 = setup_logger(logger_name, log_dir=tmp_path)
    handler_count_2 = len(logger2.handlers)

    assert handler_count_1 == handler_count_2
    assert handler_count_1 == 2  # 1 console stream handler, 1 rotating file handler


def test_silence_console_info(tmp_path: Path):
    logger_name = "test_loca_silence"
    logger = setup_logger(logger_name, log_dir=tmp_path)
    # Initially both handlers at INFO
    stream_handlers = [h for h in logger.handlers if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)]
    file_handlers = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert stream_handlers[0].level == logging.INFO
    assert file_handlers[0].level == logging.INFO

    silence_console_info(logger_name)
    assert stream_handlers[0].level == logging.WARNING
    assert file_handlers[0].level == logging.INFO

    # Harmless when called twice
    silence_console_info(logger_name)
    assert stream_handlers[0].level == logging.WARNING
    assert file_handlers[0].level == logging.INFO


