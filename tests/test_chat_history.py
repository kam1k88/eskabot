"""Тесты истории чата для /last (src/chat_history.py)."""
from __future__ import annotations

import time

from src.chat_history import ChatHistory


def _make_history(tmp_path) -> ChatHistory:
    return ChatHistory(tmp_path / "history.jsonl")


def test_record_and_query_by_limit(tmp_path):
    history = _make_history(tmp_path)
    for i in range(10):
        history.record(-100, i, f"Автор {i}", "text", text=f"сообщение {i}")
    items = history.query(-100, limit=3)
    assert [e.message_id for e in items] == [7, 8, 9]
    assert items[-1].text == "сообщение 9"


def test_query_by_time_window(tmp_path):
    history = _make_history(tmp_path)
    now = time.time()
    history.record(-100, 1, "А", "text", text="старое", ts=now - 7200)
    history.record(-100, 2, "Б", "text", text="свежее", ts=now - 60)
    items = history.query(-100, since_ts=now - 3600)
    assert len(items) == 1
    assert items[0].text == "свежее"


def test_voice_transcript_cached_and_survives_reload(tmp_path):
    store = tmp_path / "history.jsonl"
    history = ChatHistory(store)
    history.record(-100, 5, "Аркадий", "voice", file_id="f1", duration=12)
    history.record_transcript(-100, 5, "привет это тест")

    assert history.transcript_of(-100, 5) == "привет это тест"

    reloaded = ChatHistory(store)  # перезапуск бота
    items = reloaded.query(-100)
    assert items[0].kind == "voice"
    assert items[0].file_id == "f1"
    assert items[0].transcript == "привет это тест"


def test_chats_are_isolated(tmp_path):
    history = _make_history(tmp_path)
    history.record(1, 1, "А", "text", text="личка")
    history.record(-100, 1, "Б", "text", text="группа")
    assert [e.text for e in history.query(1)] == ["личка"]
    assert [e.text for e in history.query(-100)] == ["группа"]


def test_ring_buffer_evicts_old(tmp_path):
    history = ChatHistory(tmp_path / "h.jsonl", max_records=3)
    for i in range(5):
        history.record(-100, i, "А", "text", text=f"t{i}")
    assert len(history) == 3
    assert [e.message_id for e in history.query(-100)] == [2, 3, 4]


def test_overwrite_preserves_transcript(tmp_path):
    """Перезапись (Telethon-докорм) не должна терять кэш расшифровки."""
    history = _make_history(tmp_path)
    history.record(-100, 7, "А", "voice", file_id="mtproto:7", duration=10, ts=1000.0)
    history.record_transcript(-100, 7, "уже расшифровано")
    # новый /last заново выгрузил то же сообщение из MTProto
    history.record(-100, 7, "А", "voice", file_id="mtproto:7", duration=10, ts=1000.0)
    assert history.transcript_of(-100, 7) == "уже расшифровано"


def test_rerecord_does_not_grow_file(tmp_path):
    store = tmp_path / "h.jsonl"
    history = ChatHistory(store)
    history.record(-100, 1, "А", "text", text="привет", ts=1000.0)
    lines_after_first = len(store.read_text(encoding="utf-8").splitlines())
    history.record(-100, 1, "А", "text", text="привет", ts=1000.0)  # повтор
    lines_after_second = len(store.read_text(encoding="utf-8").splitlines())
    assert lines_after_first == lines_after_second == 1


def test_has_duplicate_for_feed(tmp_path):
    history = _make_history(tmp_path)
    history.record(-100, 5, "Аркадий", "text", text="привет", ts=1700000000.0)
    assert history.has_duplicate(-100, "Аркадий", 1700000000.3, "text", text="привет")
    assert not history.has_duplicate(-100, "Аркадий", 1700000000.3, "text", text="другое")
    assert not history.has_duplicate(-100, "Саша", 1700000000.3, "text", text="привет")

    history.record(-100, 6, "Аркадий", "voice", duration=12.0, ts=1700000100.0)
    assert history.has_duplicate(-100, "Аркадий", 1700000100.2, "voice", duration=12.0)
    assert not history.has_duplicate(-100, "Аркадий", 1700000100.2, "voice", duration=99.0)
