"""Тесты веб-поиска (/web и авто-поиск Ески): маркеры, формат, сбои сети.

Реальный DDGS не дёргаем — мокаем.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.telegram_handler import BotApplication
from src.websearch import (
    _compact_query,
    context_block,
    format_results,
    needs_web_search,
    search_web,
)
from tests.conftest import CHANNEL_ID, USER_ID
from tests.fakes import FakeChat, FakeMessage, FakeUser

from tests.test_telegram_handler import make_app, outgoing_texts

RESULTS = [
    {"title": "Патчноут 11.1", "url": "https://example.com/patch",
     "snippet": "Список изменений патча."},
    {"title": "Форум", "url": "https://example.com/forum", "snippet": ""},
]


class TestNeedsWebSearch:
    def test_triggers_on_markers(self):
        assert needs_web_search("Еска, найди статью про Warden")
        assert needs_web_search("дай ссылку на патчноуты")
        assert needs_web_search("что такое MTU?")
        assert needs_web_search("какие новости про близзард?")
        assert needs_web_search("сколько стоит RTX 5090")
        assert needs_web_search("вышел ли новый релиз ollama")

    def test_no_markers_no_search(self):
        assert not needs_web_search("привет, как дела?")
        assert not needs_web_search("подтверди, что близы говно")
        assert not needs_web_search("")
        assert not needs_web_search(None)


class TestSearchWeb:
    def test_formats_ddgs_items(self):
        # DDGS импортируется лениво внутри search_web — патчим сам пакет ddgs
        with patch("ddgs.DDGS") as ddgs_cls:
            ddgs_cls.return_value.__enter__ = MagicMock(
                return_value=MagicMock(text=lambda q, max_results: [
                    {"title": "T", "href": "https://x", "body": "S"},
                    # битые элементы отбрасываются
                    {"title": "", "href": "https://y", "body": "S"},
                    {"title": "No url", "href": None, "body": ""},
                ])
            )
            ddgs_cls.return_value.__exit__ = MagicMock(return_value=False)
            got = search_web("запрос")
        assert got == [{"title": "T", "url": "https://x", "snippet": "S"}]

    def test_network_failure_returns_empty(self):
        with patch("ddgs.DDGS", side_effect=OSError("proxy died")):
            assert search_web("запрос") == []
        assert format_results("запрос", []) == "🔍 Ничего не нашлось по запросу: запрос"

    def test_empty_query_short_circuits(self):
        with patch("ddgs.DDGS") as ddgs_cls:
            assert search_web("   ") == []
            ddgs_cls.assert_not_called()

    def test_retry_with_compact_query(self):
        """Полный запрос упал («No results found» на разговорной фразе) —
        ретрай укороченным запросом вытаскивает результаты."""
        bad, good = MagicMock(), MagicMock()
        for m in (bad, good):
            m.__enter__.return_value = m
            m.__exit__.return_value = False
        bad.text.side_effect = OSError("No results found")
        good.text.return_value = [{"title": "T", "href": "https://x", "body": "S"}]
        with patch("ddgs.DDGS", side_effect=[bad, good]), \
                patch("src.websearch.time.sleep"):
            got = search_web(
                "найди свежий патчноут близзард и скажи, что там поломали — и кстати, продолжай")
        assert got == [{"title": "T", "url": "https://x", "snippet": "S"}]
        # ретрай ушёл КОРОТКИМ запросом, без вводной части после тире
        retried = good.text.call_args[0][0]
        assert "кстати" not in retried and "продолжай" not in retried

    def test_compact_query_cuts_aside_and_punctuation(self):
        q = _compact_query(
            "найди свежий патчноут близзард и скажи, что поломали — и кстати, продолжай")
        assert "кстати" not in q and "продолжай" not in q
        assert "патчноут" in q
        assert "," not in q


class TestFormatters:
    def test_format_results_message(self):
        text = format_results("запрос", RESULTS)
        assert "🔍" in text and "запрос" in text
        assert "https://example.com/patch" in text
        assert "Патчноут 11.1" in text

    def test_context_block_for_prompt(self):
        block = context_block(RESULTS)
        assert "Результаты веб-поиска" in block
        assert "https://example.com/patch" in block
        assert context_block([]) == ""


class TestWebCommand:
    def test_web_sends_formatted_results(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/web патчноут wow",
        )
        with patch("src.telegram_handler.search_web", return_value=RESULTS):
            app._on_web(message)
        texts = outgoing_texts(bot)
        assert any("https://example.com/patch" in t for t in texts)

    def test_web_without_query_shows_usage(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            message_id=11, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/web",
        )
        app._on_web(message)
        assert any("/web" in t and "запрос" in t for t in outgoing_texts(bot))

    def test_web_takes_query_from_reply(self, settings):
        app, bot = make_app(settings)
        replied = FakeMessage(
            message_id=1, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="ценa на rtx 5090",
        )
        message = FakeMessage(
            message_id=12, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/web",
            reply_to_message=replied,
        )
        with patch("src.telegram_handler.search_web", return_value=[]) as sw:
            app._on_web(message)
        sw.assert_called_once()
        assert "5090" in sw.call_args[0][0]
