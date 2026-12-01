"""Авторизация команд и защита от повторной обработки сообщений."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Optional

logger = logging.getLogger(__name__)


class AccessControl:
    """Проверка доступа по allowlist'ам.

    Правила (fail-closed — всё неявно разрешённое запрещено):

    * личный чат (private): пользователь должен быть в ALLOWED_USER_IDS;
    * канал/группа: chat id должен быть в ALLOWED_CHAT_IDS. Посты в канале
      публикуются от имени самого канала (from_user отсутствует), поэтому
      доступ подтверждается allowlist'ом чата; если автор указан (группа
      обсуждения канала, неанонимный участник) — он также проверяется по
      ALLOWED_USER_IDS.
    """

    def __init__(self, allowed_user_ids: Iterable[int], allowed_chat_ids: Iterable[int]) -> None:
        self._user_ids = frozenset(int(uid) for uid in allowed_user_ids)
        self._chat_ids = frozenset(int(cid) for cid in allowed_chat_ids)

    def is_user_allowed(self, user: object) -> bool:
        user_id = getattr(user, "id", None)
        return user_id is not None and user_id in self._user_ids

    def is_chat_allowed(self, chat: object) -> bool:
        chat_type = getattr(chat, "type", "")
        chat_id = getattr(chat, "id", None)
        if chat_type == "private":
            return True  # авторизация по пользователю
        return chat_id in self._chat_ids

    def authorize(self, message: object) -> bool:
        """Можно ли обрабатывать команду из этого сообщения."""
        chat = getattr(message, "chat", None)
        if chat is None or not self.is_chat_allowed(chat):
            return False
        if getattr(chat, "type", "") == "private":
            return self.is_user_allowed(getattr(message, "from_user", None))
        user = getattr(message, "from_user", None)
        if user is None:
            # Пост от имени канала (анонимный админ): доступ уже подтверждён
            # тем, что канал в allowlist.
            return True
        return self.is_user_allowed(user)


class MessageDeduplicator:
    """Защита от повторной обработки одного сообщения.

    Ключ — пара (chat_id, message_id) исходного сообщения с аудио.
    Состояния: processing (в работе) и done (завершено, блокируется до TTL).
    При ошибке блокировка снимается, чтобы пользователь мог повторить попытку.
    """

    _PROCESSING = "processing"
    _DONE = "done"

    def __init__(self, ttl_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = max(1, int(ttl_seconds))
        self._clock = clock
        self._entries: dict[tuple[int, int], tuple[str, float]] = {}
        self._lock = threading.Lock()

    def try_acquire(self, key: tuple[int, int]) -> bool:
        """True, если сообщение ещё не обрабатывалось — и мы его захватили."""
        now = self._clock()
        with self._lock:
            self._prune(now)
            if key in self._entries:
                return False
            self._entries[key] = (self._PROCESSING, now)
            return True

    def release_failed(self, key: tuple[int, int]) -> None:
        """Снимает блокировку после ошибки — обработку можно повторить."""
        with self._lock:
            self._entries.pop(key, None)

    def release_done(self, key: tuple[int, int]) -> None:
        """Помечает сообщение обработанным (защита от повторов до истечения TTL)."""
        with self._lock:
            self._entries[key] = (self._DONE, self._clock())

    def _prune(self, now: float) -> None:
        stale = [k for k, (_, ts) in self._entries.items() if now - ts > self._ttl]
        for key in stale:
            del self._entries[key]
