"""Настройка логирования: консоль + ротация файлов, скрытие токена бота."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


class TokenScrubber(logging.Filter):
    """Вырезает токен бота из текста записи лога (страховка от случайной утечки)."""

    def __init__(self, token: str | None) -> None:
        super().__init__()
        self._token = (token or "").strip()

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._token:
            return True
        try:
            text = record.getMessage()
        except Exception:  # некорректные args — не повод терять запись
            return True
        if self._token in text:
            record.msg = text.replace(self._token, "***TOKEN***")
            record.args = None
        return True


def setup_logging(log_dir: Path, level: str = "INFO", token: str | None = None) -> None:
    """Настраивает корневой логгер: вывод в консоль и в logs/bot.log с ротацией."""
    log_dir.mkdir(parents=True, exist_ok=True)

    # Консоль Windows по умолчанию не в UTF-8 — принудительно переключаем,
    # чтобы кириллица в сообщениях не превращалась в '?'
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

    root = logging.getLogger()
    root.setLevel(level.upper())
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"
    )
    scrubber = TokenScrubber(token)

    console = logging.StreamHandler(sys.stdout)
    file_handler = RotatingFileHandler(
        log_dir / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    for handler in (console, file_handler):
        handler.setFormatter(formatter)
        handler.addFilter(scrubber)
        root.addHandler(handler)

    # Сторонние библиотеки слишком болтливы в DEBUG
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("telebot").setLevel(logging.INFO)
