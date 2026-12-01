"""Авторизация команд и защита от повторной обработки сообщений."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)


class AccessControl:
    """Проверка доступа по allowlist'ам + опционально админам группы.

    Правила (fail-closed — всё неявно разрешённое запрещено):

    * личный чат (private): пользователь в ALLOWED_USER_IDS либо (при
      включённом allow_admins) является админом одной из разрешённых групп;
    * канал/группа: chat id в ALLOWED_CHAT_IDS. Пост от имени канала
      (from_user отсутствует) — доступ подтверждён allowlist'ом чата;
      если автор указан — он в ALLOWED_USER_IDS либо админ этого чата.
    """

    def __init__(
        self,
        allowed_user_ids: Iterable[int],
        allowed_chat_ids: Iterable[int],
        allow_admins: bool = False,
    ) -> None:
        self._user_ids = frozenset(int(uid) for uid in allowed_user_ids)
        self._chat_ids = frozenset(int(cid) for cid in allowed_chat_ids)
        self._allow_admins = allow_admins
        self._admins_provider = None  # Callable[[int], set[int] | None]

    def set_admins_provider(self, provider) -> None:
        """Подключает источник админов чата (Telegram API с кэшем)."""
        self._admins_provider = provider

    def _is_group_admin(self, chat_id: int, user_id: int) -> bool:
        if not self._allow_admins or self._admins_provider is None:
            return False
        admins = self._admins_provider(chat_id)
        return admins is not None and user_id in admins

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
        user = getattr(message, "from_user", None)
        if getattr(chat, "type", "") == "private":
            if self.is_user_allowed(user):
                return True
            # админ любой из разрешённых групп может писать боту лично
            user_id = getattr(user, "id", None)
            return any(
                self._is_group_admin(cid, user_id) for cid in self._chat_ids
            ) if user_id is not None else False
        if user is None:
            # Пост от имени канала (анонимный админ): доступ уже подтверждён
            # тем, что канал в allowlist.
            return True
        if self.is_user_allowed(user):
            return True
        user_id = getattr(user, "id", None)
        return user_id is not None and self._is_group_admin(chat.id, user_id)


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
