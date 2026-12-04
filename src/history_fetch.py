"""Выгрузка истории чата через MTProto (Telethon) для /last.

Bot API не умеет читать историю сообщений — только пользовательский
MTProto-клиент. Используется та же сессия, что и у загрузчика больших
файлов: TELEGRAM_API_ID/API_HASH в .env + одноразовый вход
`python scripts/telethon_login.py`.

Сессия общая с BigUploader: одновременно их лучше не дёргать (SQLite-lock).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

FETCH_HARD_CAP = 1000  # потолок выгрузки за один /last


@dataclass(frozen=True)
class FetchedMessage:
    message_id: int
    ts: float
    author: str
    kind: str        # "text" | "voice"
    text: str | None = None
    duration: float | None = None


class HistoryFetcher:
    """Чтение последних сообщений чата от имени аккаунта-пользователя."""

    def __init__(self, api_id: int | None, api_hash: str | None, session_path: Path) -> None:
        self._api_id = api_id
        self._api_hash = api_hash
        self._session = Path(session_path)

    @property
    def available(self) -> bool:
        """Готов ли fetcher: ключи в .env + сессия после telethon_login.py."""
        return (
            bool(self._api_id)
            and bool(self._api_hash)
            and self._session.with_suffix(".session").exists()
        )

    def fetch(
        self, chat_id: int, limit: int | None = None, since_ts: float | None = None
    ) -> list[FetchedMessage]:
        """Последние сообщения чата (свежие — в конце списка).

        limit — не больше N сообщений; since_ts — всё с этого момента
        (с потолком FETCH_HARD_CAP, чтобы не тащить всю переписку).
        """
        cap = min(limit or FETCH_HARD_CAP, FETCH_HARD_CAP)
        offset_date = (
            datetime.fromtimestamp(since_ts, tz=timezone.utc) if since_ts else None
        )
        return asyncio.run(self._fetch(chat_id, cap, offset_date))

    def download_voice(self, chat_id: int, message_id: int) -> tuple[bytes, str]:
        """Скачивает голосовое сообщение; возвращает (байты, расширение)."""
        return asyncio.run(self._download_media(chat_id, message_id, want="voice"))

    def download_media(self, chat_id: int, message_id: int) -> tuple[bytes, str]:
        """Скачивает медиа сообщения (фото и пр.); (байты, расширение)."""
        return asyncio.run(self._download_media(chat_id, message_id, want="any"))

    # ------------------------------------------------------------------
    # Внутреннее (async)
    # ------------------------------------------------------------------

    async def _client(self):
        from telethon import TelegramClient

        client = TelegramClient(str(self._session), self._api_id, self._api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise RuntimeError(
                "Telethon-сессия не авторизована (запустите scripts/telethon_login.py)"
            )
        return client

    async def _fetch(self, chat_id: int, cap: int, offset_date) -> list[FetchedMessage]:
        client = await self._client()
        try:
            entity = await client.get_entity(chat_id)  # bot-style ID работает
            names: dict[int, str] = {}
            raw: list[tuple[FetchedMessage, int | None]] = []
            async for msg in client.iter_messages(entity, limit=cap, offset_date=offset_date):
                item = self._to_item(msg, names)
                if item is not None:
                    raw.append((item, msg.sender_id))
            await self._resolve_names(client, names)
            result = [
                replace(item, author=names[sender_id]) if sender_id and names.get(sender_id)
                else item
                for item, sender_id in raw
            ]
            result.reverse()  # iter_messages идёт от свежих к старым
            logger.info("Telethon: выгружено %d сообщений из chat=%s", len(result), chat_id)
            return result
        finally:
            await client.disconnect()

    async def _resolve_names(self, client, names: dict[int, str]) -> None:
        """Дозаполняет словарь имён участников (id -> читаемое имя)."""
        for user_id in list(names):
            if names[user_id]:
                continue
            try:
                user = await client.get_entity(user_id)
                name = " ".join(
                    p for p in (getattr(user, "first_name", None),
                                getattr(user, "last_name", None)) if p
                )
                names[user_id] = name.strip() or getattr(user, "username", "") or "аноним"
            except Exception:
                names[user_id] = f"id{user_id}"

    @staticmethod
    def _to_item(msg, names: dict[int, str]) -> FetchedMessage | None:
        ts = msg.date.timestamp() if msg.date else 0.0
        sender_id = msg.sender_id
        if sender_id and sender_id not in names:
            names[sender_id] = ""  # заглушка, дозаполним пачкой в _resolve_names
        author = (
            names.get(sender_id) or "аноним" if sender_id
            else (getattr(getattr(msg, "chat", None), "title", None) or "канал")
        )

        voice = getattr(msg, "voice", None)
        text = (msg.message or "").strip()
        if voice is not None:
            return FetchedMessage(
                message_id=msg.id, ts=ts, author=author, kind="voice",
                duration=getattr(voice, "duration", None),
            )
        if getattr(msg, "photo", None) is not None:
            return FetchedMessage(
                message_id=msg.id, ts=ts, author=author, kind="photo", text=text or None,
            )
        if not text or text.startswith("/"):
            return None  # стикеры/сервисные/команды — не для дайджеста
        return FetchedMessage(message_id=msg.id, ts=ts, author=author, kind="text", text=text)

    async def _download_media(self, chat_id: int, message_id: int, want: str) -> tuple[bytes, str]:
        client = await self._client()
        try:
            msg = await client.get_messages(chat_id, ids=message_id)
            if msg is None:
                raise RuntimeError(f"сообщение {message_id} не найдено")
            if want == "voice" and msg.voice is None:
                raise RuntimeError(f"сообщение {message_id} без голосового")
            data = await client.download_media(msg, file=bytes)
            if not data:
                raise RuntimeError(f"медиа сообщения {message_id} не скачалось")
            if want == "voice":
                mime = getattr(msg.voice, "mime_type", "") or "audio/ogg"
                ext = ".ogg" if "ogg" in mime else (".mp3" if "mpeg" in mime else ".oga")
            else:
                ext = ".jpg"
            return data, ext
        finally:
            await client.disconnect()
