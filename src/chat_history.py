"""История сообщений чата для /last: кольцевой буфер + jsonl на диске.

Бот записывает всё, что видит (тексты и голосовые); расшифровки голосовых
кэшируются и переживают перезапуск. Хранилище — data/chat_history.jsonl:
одна строка на событие ("m" — сообщение, "t" — расшифровка голосового).
При загрузке события "t" вживляются в соответствующие голосовые.

Ограничение Bot API: в группах с включённым privacy-режимом бот видит
только команды/ответы/упоминания — полная история накопится, только если
privacy выключен (BotFather → /setprivacy → Disable).
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

MAX_RECORDS = 5000  # кольцевой буфер в памяти (по всем чатам)


@dataclass
class HistoryEntry:
    chat_id: int
    message_id: int
    ts: float
    author: str
    kind: str  # "text" | "voice"
    text: str | None = None
    file_id: str | None = None
    duration: int | None = None
    transcript: str | None = field(default=None, repr=False)

    @property
    def key(self) -> tuple[int, int]:
        return (self.chat_id, self.message_id)


class ChatHistory:
    """Потокобезопасная история сообщений с персистентностью в jsonl."""

    def __init__(self, store_path: Path, max_records: int = MAX_RECORDS) -> None:
        self._store = Path(store_path)
        self._max = max_records
        self._lock = threading.Lock()
        self._entries: dict[tuple[int, int], HistoryEntry] = {}
        self._order: deque[tuple[int, int]] = deque()
        # open("a") не создаёт каталоги — без этого персистентность молча
        # не работала бы на свежей машине
        self._store.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    # ------------------------------------------------------------------
    # Запись
    # ------------------------------------------------------------------

    def record(
        self,
        chat_id: int,
        message_id: int,
        author: str,
        kind: str,
        text: str | None = None,
        file_id: str | None = None,
        duration: int | None = None,
        ts: float | None = None,
    ) -> None:
        entry = HistoryEntry(
            chat_id=chat_id, message_id=message_id, ts=ts or time.time(),
            author=author, kind=kind, text=text, file_id=file_id, duration=duration,
        )
        with self._lock:
            if self._put(entry):  # перезаписи не дописываем в jsonl
                self._append({
                    "e": "m", "chat": chat_id, "msg": message_id, "ts": entry.ts,
                    "author": author, "kind": kind, "text": text,
                    "file_id": file_id, "dur": duration,
                })

    def record_transcript(self, chat_id: int, message_id: int, text: str) -> None:
        """Кэширует расшифровку голосового (в памяти и на диске)."""
        with self._lock:
            entry = self._entries.get((chat_id, message_id))
            if entry is not None:
                entry.transcript = text
            self._append({"e": "t", "chat": chat_id, "msg": message_id, "text": text})

    # ------------------------------------------------------------------
    # Чтение
    # ------------------------------------------------------------------

    def query(
        self, chat_id: int, since_ts: float | None = None, limit: int | None = None
    ) -> list[HistoryEntry]:
        """Сообщения чата: всё с момента since_ts и/или последние limit штук.

        Сортировка по времени сообщения (ts): досылаемая вручную история
        (пересылания) может приходить не по порядку."""
        with self._lock:
            items = [self._entries[k] for k in self._order if k[0] == chat_id]
        items.sort(key=lambda e: e.ts)
        if since_ts is not None:
            items = [e for e in items if e.ts >= since_ts]
        if limit is not None:
            items = items[-limit:]
        return items

    def transcript_of(self, chat_id: int, message_id: int) -> str | None:
        with self._lock:
            entry = self._entries.get((chat_id, message_id))
            return entry.transcript if entry else None

    def has_duplicate(
        self, chat_id: int, author: str, ts: float, kind: str,
        text: str | None = None, duration: float | None = None,
    ) -> bool:
        """Есть ли уже запись с тем же автором/временем/содержимым.

        Для докорма пересыланиями: повторный forward того же оригинального
        сообщения несёт те же автора и forward_date — распознавать дубль."""
        target = round(ts)
        with self._lock:
            for key in self._order:
                if key[0] != chat_id:
                    continue
                e = self._entries[key]
                if e.author != author or round(e.ts) != target or e.kind != kind:
                    continue
                if kind == "voice":
                    if duration is None or e.duration is None:
                        return True
                    if abs(e.duration - duration) < 0.5:
                        return True
                elif (e.text or "") == (text or ""):
                    return True
        return False

    def __len__(self) -> int:
        with self._lock:
            return len(self._order)

    # ------------------------------------------------------------------
    # Внутреннее
    # ------------------------------------------------------------------

    def _put(self, entry: HistoryEntry) -> bool:
        """Кладёт запись; возвращает True, если она новая (не перезапись)."""
        key = entry.key
        existing = self._entries.get(key)
        if existing is not None:
            # Перезапись (Telethon-докорм, повторное событие) не должна
            # терять уже накопленное — прежде всего кэш расшифровок
            if entry.transcript is None:
                entry.transcript = existing.transcript
            if entry.text is None:
                entry.text = existing.text
            if entry.file_id is None:
                entry.file_id = existing.file_id
            if entry.duration is None:
                entry.duration = existing.duration
            self._entries[key] = entry
            return False
        self._order.append(key)
        while len(self._order) > self._max:
            self._entries.pop(self._order.popleft(), None)
        self._entries[key] = entry
        return True

    def _append(self, event: dict) -> None:
        try:
            with open(self._store, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass  # история — не критичные данные: диск недоступен, работаем в памяти

    def _load(self) -> None:
        if not self._store.exists():
            return
        try:
            with open(self._store, encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            return
        for line in lines[-self._max * 2:]:  # с запасом на события-расшифровки
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("e") == "m":
                entry = HistoryEntry(
                    chat_id=event["chat"], message_id=event["msg"], ts=event.get("ts", 0),
                    author=event.get("author", "?"), kind=event.get("kind", "text"),
                    text=event.get("text"), file_id=event.get("file_id"),
                    duration=event.get("dur"),
                )
                self._put(entry)
            elif event.get("e") == "t":
                entry = self._entries.get((event["chat"], event["msg"]))
                if entry is not None:
                    entry.transcript = event.get("text")
        # после ретро-загрузки буфер мог выйти за лимит
        while len(self._order) > self._max:
            self._entries.pop(self._order.popleft(), None)
