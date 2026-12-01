"""Загрузка файлов больше 50 МБ одним куском (аккаунт-загрузчик Telethon).

Облачный Bot API ограничивает бота 50 МБ, но аккаунт пользователя может
загружать до 2 ГБ. Один раз выполняется вход (scripts/telethon_login.py),
сессия хранится в secrets/, дальше отправка идёт без участия человека.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class BigUploader:
    """Отправка больших файлов в Telegram через MTProto (Telethon)."""

    def __init__(self, api_id: int | None, api_hash: str | None, session_path: Path) -> None:
        self._api_id = api_id
        self._api_hash = api_hash
        self._session = Path(session_path)

    @property
    def available(self) -> bool:
        """Готов к работе: ключи заданы и выполнен одноразовый вход."""
        return (
            bool(self._api_id)
            and bool(self._api_hash)
            and self._session.with_suffix(".session").exists()
        )

    def send_file(self, chat_id: int, path: Path, caption: str = "") -> bool:
        """Отправляет файл (до 2 ГБ) в чат. True при успехе."""
        if not self.available:
            return False

        async def _send() -> None:
            from telethon import TelegramClient

            async with TelegramClient(
                str(self._session), self._api_id, self._api_hash
            ) as client:
                await client.send_file(chat_id, path, caption=caption[:1000] or None)

        try:
            asyncio.run(_send())
            logger.info("BigUploader: отправлен %s (%d МБ) в chat=%s",
                        path.name, path.stat().st_size // 1024 // 1024, chat_id)
            return True
        except Exception as exc:
            logger.error("BigUploader: ошибка отправки %s: %s", path.name, exc)
            return False
