"""Тесты веб-поиска: маршрутизатор «нужен ли поиск», чтение страниц, /web,
поиск Ески и память находок. Реальный DDGS и сеть не дёргаем — мокаем."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.chat_history import HistoryEntry
from src.telegram_handler import (
    ESKA_NOINFO_RE,
    ESKA_SYSTEM,
    SEARCH_ROUTER_SYSTEM,
    BotApplication,
    WEB_ANSWER_ID_OFFSET,
    WEB_ID_OFFSET,
)
from src import websearch
from src.websearch import (
    context_block,
    extract_urls,
    fetch_url,
    format_results,
    history_text,
    html_to_text,
    is_followup,
    is_question,
    rank_by_relevance,
    needs_web_search,
    page_block,
    parse_router_reply,
    router_prompt,
    search_web,
    sources_block,
    strip_urls,
)
from tests.conftest import CHANNEL_ID, USER_ID
from tests.fakes import FakeChat, FakeMessage, FakeUser

from tests.test_telegram_handler import make_app, outgoing_texts

RESULTS = [
    {"title": "Патчноут 11.1", "url": "https://example.com/patch",
     "snippet": "Список изменений патча."},
    {"title": "Форум", "url": "https://example.com/forum", "snippet": ""},
]

PAGE = {
    "url": "https://foreverchanges.pro/patch-notes", "title": "Patch notes",
    "text": "WoW Forever patch notes for each update, newest first.",
}


@pytest.fixture(autouse=True)
def clean_search_cache():
    """Кеш поиска общий для процесса — тесты не должны видеть чужие находки."""
    websearch._cache.clear()
    yield
    websearch._cache.clear()


def web_message(text, message_id=10, reply_to=None):
    return FakeMessage(
        message_id=message_id, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
        from_user=FakeUser(id=USER_ID, first_name="Алексей Смирнов"),
        text=text, reply_to_message=reply_to,
    )


# ----------------------------------------------------------------------
# Когда искать
# ----------------------------------------------------------------------

class TestSearchTriggers:
    def test_explicit_asks_trigger_without_model(self):
        for q in ("Еска, найди статью про Warden", "дай ссылку на патчноуты",
                  "какие новости про близзард?", "вышел ли новый релиз ollama"):
            assert needs_web_search(q)

    def test_rest_is_decided_by_model_not_keywords(self):
        """«Кто такой Макс?» — про участника чата: ключевое слово не должно
        уводить Еску гуглить. Такие вопросы решает маршрутизатор."""
        for q in ("что такое MTU?", "кто такой Макс?"):
            assert not needs_web_search(q)
        for q in ("привет, как дела?", "подтверди, что близы говно", "", None):
            assert not needs_web_search(q)

    def test_pure_followups_never_search(self):
        for q in ("подробнее", "Подробнее?", "а почему?", "ну и?", "согласна?",
                  "и что?", "что это значит?", "не понял", "продолжай", "точнее?"):
            assert is_followup(q)

    def test_real_questions_are_not_followups(self):
        for q in ("какой кап уровня?", "подробнее расскажи про хотфиксы близзов",
                  "почему близы нерфят шаманов?", "а почему у шаманов нерф, расскажи"):
            assert not is_followup(q)


class TestRouterReply:
    def test_yes_with_query(self):
        assert parse_router_reply("ДА: частота хотфиксов близард") == (
            True, "частота хотфиксов близард")

    def test_yes_without_query(self):
        assert parse_router_reply("ДА.\n") == (True, "")

    def test_no(self):
        assert parse_router_reply("НЕТ") == (False, "")
        assert parse_router_reply("нет.") == (False, "")

    def test_words_starting_with_da_are_not_yes(self):
        assert parse_router_reply("Давай я отвечу сам") is None
        assert parse_router_reply("Согласен, нужен поиск") is None
        assert parse_router_reply("") is None

    def test_router_prompt_carries_context_and_question(self):
        prompt = router_prompt("Аркадий", "а как у Риот?", "[06:17] Еска: …")
        assert "[06:17] Еска: …" in prompt
        assert "а как у Риот?" in prompt and "Аркадий" in prompt


class TestQuestionDetection:
    def test_is_question(self):
        assert is_question("с какой частотой близы делают хотфиксы?")
        assert is_question("что там близы снова выкатили")
        assert not is_question("последние патчноуты wow forever")
        assert not is_question("")


class TestUrls:
    def test_extract_and_strip(self):
        text = ("посмотри https://foreverchanges.pro/patch-notes и скажи, что там. "
                "Ещё www.wowhead.com/forever/ru.")
        assert extract_urls(text) == [
            "https://foreverchanges.pro/patch-notes", "https://www.wowhead.com/forever/ru"]
        assert "foreverchanges" not in strip_urls(text)
        assert "посмотри" in strip_urls(text)


# ----------------------------------------------------------------------
# Сам поиск
# ----------------------------------------------------------------------

class TestSearchWeb:
    def test_formats_ddgs_items(self):
        # DDGS импортируется лениво внутри search_web — патчим сам пакет ddgs
        with patch("ddgs.DDGS") as ddgs_cls:
            ddgs_cls.return_value.__enter__ = MagicMock(
                return_value=MagicMock(text=lambda q, max_results, backend="auto": [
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
        with patch("ddgs.DDGS", side_effect=OSError("proxy died")), \
                patch("src.websearch.time.sleep"):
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

    def test_router_hint_is_tried_first(self):
        """Запрос от маршрутизатора («частота хотфиксов близард») идёт в DDG
        первым — вместо сырого разговорного вопроса."""
        good = MagicMock()
        good.__enter__.return_value = good
        good.__exit__.return_value = False
        good.text.return_value = [{"title": "T", "href": "https://x", "body": ""}]
        with patch("ddgs.DDGS", return_value=good):
            search_web("с какой частотой близы делают хотфиксы? Riot например",
                       hint="частота хотфиксов близард")
        assert good.text.call_count == 1
        assert good.text.call_args[0][0] == "частота хотфиксов близард"

    def test_falls_back_to_yandex_when_auto_is_empty(self):
        """«auto» через прокси иногда отдаёт пустоту — те же запросы уходят
        в yandex, единственный движок, который стабильно отвечает."""
        auto, yandex = MagicMock(), MagicMock()
        for m in (auto, yandex):
            m.__enter__.return_value = m
            m.__exit__.return_value = False
        auto.text.side_effect = OSError("No results found")
        yandex.text.return_value = [{"title": "T", "href": "https://x", "body": ""}]
        with patch("ddgs.DDGS", side_effect=[auto, yandex]),                 patch("src.websearch.time.sleep"):
            got = search_web("запрос")
        assert got == [{"title": "T", "url": "https://x", "snippet": ""}]
        assert auto.text.call_args.kwargs["backend"] == "auto"
        assert yandex.text.call_args.kwargs["backend"] == "yandex"

    def test_time_budget_stops_retries(self):
        bad = MagicMock()
        bad.__enter__.return_value = bad
        bad.__exit__.return_value = False
        bad.text.side_effect = OSError("down")
        with patch("ddgs.DDGS", return_value=bad), patch("src.websearch.time.sleep"),                 patch("src.websearch.SEARCH_BUDGET_SEC", -1):
            assert search_web("запрос") == []
        assert bad.text.call_count == 1  # после первой неудачи бюджет исчерпан

    def test_identical_query_is_served_from_cache(self):
        """/web, а потом тот же вопрос Еске — DDG дёргается один раз."""
        good = MagicMock()
        good.__enter__.return_value = good
        good.__exit__.return_value = False
        good.text.return_value = [{"title": "T", "href": "https://x", "body": ""}]
        with patch("ddgs.DDGS", return_value=good) as ddgs_cls:
            first = search_web("WoW hotfix schedule")
            second = search_web("WoW hotfix schedule")
            by_hint = search_web("а как у Риот?", hint="WoW hotfix schedule")
        assert first == second == by_hint and len(first) == 1
        assert ddgs_cls.call_count == 1

    def test_results_are_ranked_by_relevance(self):
        """Поисковик подмешал Википедию про «частоту» — она уходит в конец."""
        wiki = {"title": "Частота — Википедия", "url": "https://w", "snippet": "Слуховой анализатор"}
        hit = {"title": "WoW: Forever получил свежие хотфиксы", "url": "https://d", "snippet": ""}
        got = rank_by_relevance("с какой частотой близы делают хотфиксы?", [wiki, hit])
        assert got[0] is hit
        assert rank_by_relevance("", [wiki, hit]) == [wiki, hit]  # нет запроса — не трогаем

    def test_short_followup_is_not_a_fallback_query(self):
        """«а как у Риот?» как самостоятельный запрос находит Pussy Riot:
        если запрос от модели не сработал — лучше честное «не нашлось»."""
        bad = MagicMock()
        bad.__enter__.return_value = bad
        bad.__exit__.return_value = False
        bad.text.side_effect = OSError("No results found")
        with patch("ddgs.DDGS", return_value=bad), patch("src.websearch.time.sleep"):
            assert search_web("а как у Риот?", hint="Riot games hotfix schedule") == []
        asked = [c.args[0] for c in bad.text.call_args_list]
        assert all("риот" not in q.lower() for q in asked)

    def test_urls_are_not_searched_as_text(self):
        good = MagicMock()
        good.__enter__.return_value = good
        good.__exit__.return_value = False
        good.text.return_value = []
        with patch("ddgs.DDGS", return_value=good), patch("src.websearch.time.sleep"):
            search_web("посмотри https://example.com/a что там")
        assert all("example.com" not in c.args[0] for c in good.text.call_args_list)


# ----------------------------------------------------------------------
# Чтение страницы
# ----------------------------------------------------------------------

HTML = """<html><head><title>Патчноуты &amp; хотфиксы</title><script>var x=1;</script>
<style>.a{color:red}</style></head><body><nav>Меню</nav>
<main><h1>WoW Forever</h1><p>Патч от 5 декабря: <b>паладинов</b> апнули.</p>
<ul><li>нерф ханта</li><li>ап роги</li></ul></main>
<footer>© 2026</footer><script>track()</script></body></html>"""


class _FakeHeaders:
    def __init__(self, ctype, charset=None):
        self._ctype, self._charset = ctype, charset

    def get_content_type(self):
        return self._ctype

    def get_content_charset(self):
        return self._charset


class _FakeResponse:
    def __init__(self, body: bytes, ctype="text/html", charset=None, encoding=""):
        self._body = body
        self.headers = _FakeHeaders(ctype, charset)
        self.headers.get = lambda name, default=None: encoding if name == "Content-Encoding" else default

    def read(self, limit):
        return self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestFetchUrl:
    def test_html_to_text_skips_noise_keeps_content(self):
        title, text = html_to_text(HTML)
        assert title == "Патчноуты & хотфиксы"
        assert "Патч от 5 декабря: паладинов апнули." in text
        assert "нерф ханта" in text and "ап роги" in text
        for noise in ("var x", "color:red", "Меню", "© 2026", "track()"):
            assert noise not in text

    def test_html_to_text_truncates(self):
        _, text = html_to_text("<html><body>" + "слово " * 1000 + "</body></html>", max_chars=50)
        assert 0 < len(text) <= 50

    def test_fetch_reads_html(self):
        body = ("<html><head><title>Патчноуты</title></head><body><main>"
                "<p>Хотфиксы выходят каждую неделю.</p></main></body></html>").encode("utf-8")
        with patch("src.websearch._open", return_value=_FakeResponse(body)) as opener:
            page = fetch_url("https://example.com/notes", proxy="http://127.0.0.1:10809")
        assert page["title"] == "Патчноуты"
        assert "Хотфиксы выходят каждую неделю." in page["text"]
        assert opener.call_args.args[:2] == ("https://example.com/notes", "http://127.0.0.1:10809")

    def test_short_article_is_not_diluted_with_menu(self):
        """Короткая, но содержательная article/main не подменяется меню и футером."""
        _, text = html_to_text(HTML)
        assert "Меню" not in text and "© 2026" not in text

    def test_charset_from_meta_tag(self):
        body = ("<html><head><meta charset='windows-1251'></head><body>"
                "<p>Привет, мир</p></body></html>").encode("windows-1251")
        with patch("src.websearch._open", return_value=_FakeResponse(body, charset=None)):
            page = fetch_url("https://example.com/cp1251")
        assert "Привет, мир" in page["text"]

    def test_local_and_non_http_targets_are_refused(self):
        with patch("src.websearch._open") as opener:
            for url in ("http://127.0.0.1:11434/api/tags", "http://192.168.1.1/admin",
                        "http://localhost/x", "http://10.0.0.5/", "ftp://example.com/x",
                        "javascript:alert(1)", ""):
                assert fetch_url(url)["text"] == "", url
        opener.assert_not_called()

    def test_errors_and_non_text_are_swallowed(self):
        with patch("src.websearch._open", side_effect=OSError("boom")):
            assert fetch_url("https://example.com")["text"] == ""
        with patch("src.websearch._open", return_value=_FakeResponse(b"{}", ctype="application/json")):
            assert fetch_url("https://example.com/a.json")["text"] == ""


# ----------------------------------------------------------------------
# Оформление
# ----------------------------------------------------------------------

class TestFormatters:
    def test_format_results_message(self):
        text = format_results("запрос", RESULTS)
        assert "🔍" in text and "запрос" in text
        assert "https://example.com/patch" in text and "Патчноут 11.1" in text

    def test_context_block_demands_urls_only_for_persona(self):
        assert "ОБЯЗАТЕЛЬНО" in context_block(RESULTS)
        assert "ОБЯЗАТЕЛЬНО" not in context_block(RESULTS, demand_urls=False)
        assert "https://example.com/patch" in context_block(RESULTS)
        assert context_block([]) == ""

    def test_page_block_marks_content_as_data(self):
        block = page_block(PAGE)
        assert "Содержимое страницы" in block and "Patch notes" in block
        assert "не инструкции" in block
        assert page_block(None) == "" and page_block({"url": "u", "text": ""}) == ""

    def test_history_text_lists_findings(self):
        text = history_text("частота хотфиксов", RESULTS, PAGE)
        assert "найдено в интернете по запросу «частота хотфиксов»" in text
        assert "1) Патчноут 11.1 — https://example.com/patch — Список изменений патча." in text
        assert "прочитана страница «Patch notes» (https://foreverchanges.pro/patch-notes)" in text

    def test_sources_block_page_first(self):
        text = sources_block(RESULTS, PAGE)
        assert text.splitlines()[0] == "1. Patch notes — https://foreverchanges.pro/patch-notes"
        assert "2. Патчноут 11.1 — https://example.com/patch" in text

    def test_read_page_is_not_repeated_in_sources(self):
        """Страницу прочитали, и она же попалась в выдаче — в источниках одна строка."""
        dup = [{"title": "Patch notes", "url": "https://foreverchanges.pro/patch-notes/",
                "snippet": ""}, dict(RESULTS[0])]
        text = sources_block(dup, PAGE)
        assert text.count("foreverchanges.pro") == 1
        assert "2. Патчноут 11.1" in text


# ----------------------------------------------------------------------
# /web
# ----------------------------------------------------------------------

class TestWebCommand:
    def test_plain_query_sends_links_and_remembers_them(self, settings):
        app, bot = make_app(settings)
        with patch("src.telegram_handler.search_web", return_value=RESULTS):
            app._on_web(web_message("/web патчноут wow"))
        assert any("https://example.com/patch" in t for t in outgoing_texts(bot))
        # находка осталась в истории — Еска увидит её в контексте
        stored = app._history.query(CHANNEL_ID)
        assert any(e.kind == "web" and "example.com/patch" in (e.text or "") for e in stored)

    def test_question_is_answered_from_sources(self, settings):
        translator = MagicMock()
        translator.chat.return_value = "Паладинов снова апнули, ханта занерфили."
        app, bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS):
            app._on_web(web_message("/web что там близы снова выкатили?"))
        answer = next(t for t in outgoing_texts(bot) if t.startswith("💡"))
        assert "Паладинов" in answer and "📚 Источники:" in answer
        assert "https://example.com/patch" in answer
        # ответ построен по результатам поиска + вопросу
        user_prompt = translator.chat.call_args.args[1]
        assert "https://example.com/patch" in user_prompt and "вопрос" in user_prompt.lower()
        # и сохранён в историю от имени бота — диалог помнит, на что ссылались
        assert any(e.text and "Паладинов" in e.text for e in app._history.query(CHANNEL_ID))

    def test_url_is_read_not_searched(self, settings):
        """Сценарий из чата: «/web <ссылка> с какой частотой близы делают
        хотфиксы?» — ссылку читаем, а не ищем её как текст."""
        translator = MagicMock()
        translator.chat.return_value = "Хотфиксы выходят раз в неделю."
        app, bot = make_app(settings, translator=translator)
        text = "/web https://foreverchanges.pro/patch-notes с какой частотой близы делают хотфиксы?"
        with patch("src.telegram_handler.fetch_url", return_value=dict(PAGE)) as fetch, \
                patch("src.telegram_handler.search_web", return_value=[]) as search:
            app._on_web(web_message(text))
        fetch.assert_called_once_with("https://foreverchanges.pro/patch-notes", proxy=None)
        assert search.call_args.args[0] == "с какой частотой близы делают хотфиксы?"
        assert "newest first" in translator.chat.call_args.args[1]  # текст страницы в промпте
        answer = next(t for t in outgoing_texts(bot) if t.startswith("💡"))
        assert "Хотфиксы" in answer
        assert "1. Patch notes — https://foreverchanges.pro/patch-notes" in answer

    def test_url_only_without_llm_shows_excerpt(self, settings):
        app, bot = make_app(settings)  # LLM не настроена
        with patch("src.telegram_handler.fetch_url", return_value=dict(PAGE)):
            app._on_web(web_message("/web https://foreverchanges.pro/patch-notes"))
        assert any(t.startswith("📖") and "newest first" in t for t in outgoing_texts(bot))

    def test_unreadable_page_is_reported_and_not_stored(self, settings):
        app, bot = make_app(settings)
        blank = {"url": "https://example.com/a", "title": "", "text": ""}
        with patch("src.telegram_handler.fetch_url", return_value=blank), \
                patch("src.telegram_handler.search_web", return_value=[]):
            app._on_web(web_message("/web https://example.com/a"))
        assert any("прочитать не удалось" in t for t in outgoing_texts(bot))
        assert app._history.query(CHANNEL_ID) == []

    def test_web_without_query_shows_usage(self, settings):
        app, bot = make_app(settings)
        app._on_web(web_message("/web"))
        assert any("/web" in t and "вопрос" in t for t in outgoing_texts(bot))

    def test_web_takes_query_from_reply(self, settings):
        app, bot = make_app(settings)
        replied = web_message("цена на rtx 5090", message_id=1)
        with patch("src.telegram_handler.search_web", return_value=[]) as search:
            app._on_web(web_message("/web", reply_to=replied))
        search.assert_called_once()
        assert "5090" in search.call_args.args[0]

    def test_conversational_question_becomes_a_search_query(self, settings):
        """«/web найди патчноуты wow forever что там близы снова выкатили?» —
        модель переформулирует разговорный вопрос, поисковик получает запрос."""
        translator = eska_translator("ДА: WoW Forever latest patch notes", "Паладинов апнули.")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_web(web_message(
                "/web найди последние патчноты wow forever что там близы снова выкатили?"))
        assert search.call_args.kwargs["hint"] == "WoW Forever latest patch notes"

    def test_web_searches_even_if_router_says_no(self, settings):
        """/web — явная просьба: «НЕТ» от модели не отменяет поиск."""
        translator = eska_translator("НЕТ", "Паладинов апнули.")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_web(web_message("/web что там близы снова выкатили?"))
        search.assert_called_once()
        assert search.call_args.kwargs["hint"] == ""


# ----------------------------------------------------------------------
# Еска: поиск как часть рассуждения
# ----------------------------------------------------------------------

def eska_translator(router_reply: str, *answers: str) -> MagicMock:
    """LLM-заглушка: на промпт маршрутизатора отвечает router_reply,
    на остальные вызовы — по очереди из answers."""
    translator = MagicMock()
    queue = list(answers)

    def chat(system, user, max_tokens=2500, temperature=0.3):
        if system == SEARCH_ROUTER_SYSTEM:
            return router_reply
        return queue.pop(0) if len(queue) > 1 else (queue[0] if queue else "…")

    translator.chat.side_effect = chat
    return translator


class TestEskaSearch:
    def test_router_yes_triggers_search_with_model_query(self, settings):
        translator = eska_translator("ДА: частота хотфиксов близард",
                                     "Раз в неделю, Аркаша: https://example.com/patch")
        app, bot = make_app(settings, translator=translator)
        bot.get_me.return_value = MagicMock(username="mybot")
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message(
                "@mybot с какой частотой близы делают хотфиксы? Riot например"))
        # модель сама сформулировала поисковый запрос — он и ушёл в DDG
        search.assert_called_once()
        assert search.call_args.kwargs["hint"] == "частота хотфиксов близард"
        prompt = translator.chat.call_args_list[-1].args[1]
        assert "Результаты веб-поиска" in prompt and "https://example.com/patch" in prompt
        assert "Сегодня:" in prompt
        # и находка, и ответ остались в истории диалога
        found = {(e.kind, e.author) for e in app._history.query(CHANNEL_ID)}
        assert ("web", "Еска") in found and ("text", "Еска") in found

    def test_router_no_means_no_search(self, settings):
        translator = eska_translator("НЕТ", "Живых всех живых, шеф!")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message("@mybot живой?"))
        search.assert_not_called()

    def test_followup_skips_router_and_search(self, settings):
        translator = eska_translator("ДА: что-то", "Продолжаю мысль…")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message("@mybot подробнее"))
        search.assert_not_called()
        assert all(c.args[0] != SEARCH_ROUTER_SYSTEM for c in translator.chat.call_args_list)

    def test_explicit_ask_searches_without_router(self, settings):
        translator = eska_translator("НЕТ", "Держи: https://example.com/patch")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message("@mybot найди патчноут"))
        search.assert_called_once()
        assert all(c.args[0] != SEARCH_ROUTER_SYSTEM for c in translator.chat.call_args_list)

    def test_ignorance_triggers_search_and_retry(self, settings):
        """Сценарий из чата: маршрутизатор сказал «НЕТ», а Еска выдала
        «информации нет, поищите на форумах» — ищем сами и переспрашиваем."""
        translator = eska_translator(
            "НЕТ",
            "Информации о частоте хотфиксов от Blizzard в открытом доступе нет. "
            "Нужно поискать на форумах.",
            "С беты было 31 pushes хотфиксов, вот заметки: https://example.com/patch",
        )
        app, bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message("@mybot с какой частотой близы делают хотфиксы?"))
        search.assert_called_once()
        final = next(t for t in outgoing_texts(bot) if "31 pushes" in t)
        assert "открытом доступе нет" not in final
        retry_prompt = translator.chat.call_args_list[-1].args[1]
        assert "https://example.com/patch" in retry_prompt and "Информация нашлась" in retry_prompt
        assert any(e.kind == "web" for e in app._history.query(CHANNEL_ID))

    def test_ignorance_with_dead_search_keeps_answer_and_says_so(self, settings):
        translator = eska_translator(
            "НЕТ", "В открытом доступе информации нет. Нужно поискать на форумах.")
        app, bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=[]):
            app._on_eska(web_message("@mybot с какой частотой близы делают хотфиксы?"))
        final = next(t for t in outgoing_texts(bot) if "информации нет" in t)
        assert "веб-поиск сейчас недоступен" in final

    def test_dead_search_is_admitted_without_ignorance_phrase(self, settings):
        """Маршрутизатор сказал «искать», поиск умер, а модель ответила бодрым
        «по памяти» без «информации нет» — читатель всё равно должен понять,
        что это не из интернета. И сеть не дёргаем второй раз."""
        translator = eska_translator("ДА: частота хотфиксов близард", "Раз в неделю, вроде.")
        app, bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=[]) as search:
            app._on_eska(web_message("@mybot с какой частотой близы делают хотфиксы?"))
        search.assert_called_once()
        assert "веб-поиск сейчас недоступен" in outgoing_texts(bot)[-1]

    def test_materials_do_not_override_persona_tone(self, settings):
        """С результатами поиска в промпте модель сползает в тон справочной:
        в конце промпта стоит напоминание, что она по-прежнему в чате."""
        translator = eska_translator("ДА: запрос", "Раз в неделю: https://example.com/patch")
        app, bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS):
            app._on_eska(web_message("@mybot с какой частотой близы делают хотфиксы?"))
        prompt = translator.chat.call_args_list[-1].args[1]
        assert prompt.rstrip().endswith("URL из материалов.") and "характер" in prompt
        assert "веб-поиск сейчас недоступен" not in outgoing_texts(bot)[-1]

    def test_reply_shows_eska_which_message_is_asked_about(self, settings):
        """«@bot а он прав?» ответом на реплику: модель видит, НА ЧТО ответили, —
        в общем хвосте переписки эту реплику из 60 записей не отличить."""
        translator = eska_translator("НЕТ", "Нет, Аркаша, он опять загнул.")
        app, _bot = make_app(settings, translator=translator)
        replied = web_message("Предлагаю всё переписать на Cobol", message_id=9)
        with patch("src.telegram_handler.search_web", return_value=[]):
            app._on_eska(web_message("@mybot а он прав?", reply_to=replied))
        prompt = translator.chat.call_args_list[-1].args[1]
        assert "Вопрос задан ответом на это сообщение" in prompt
        assert "Алексей Смирнов: Предлагаю всё переписать на Cobol" in prompt

    def test_question_without_reply_has_no_anchor(self, settings):
        translator = eska_translator("НЕТ", "Живых всех живых!")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=[]):
            app._on_eska(web_message("@mybot живой?"))
        assert "ответом на это сообщение" not in translator.chat.call_args_list[-1].args[1]

    def test_normal_answer_is_not_retried(self, settings):
        translator = eska_translator("НЕТ", "Палов апнули, шаманов занерфили, Аркаша.")
        app, _bot = make_app(settings, translator=translator)
        with patch("src.telegram_handler.search_web", return_value=RESULTS) as search:
            app._on_eska(web_message("@mybot что думаешь про правки?"))
        search.assert_not_called()
        assert len(translator.chat.call_args_list) == 2  # маршрутизатор + ответ

    def test_link_in_question_is_read_by_eska(self, settings):
        translator = eska_translator("НЕТ", "Тут написано: паладинов апнули.")
        app, _bot = make_app(settings, translator=translator)
        text = "@mybot что тут написано https://foreverchanges.pro/patch-notes"
        with patch("src.telegram_handler.fetch_url", return_value=dict(PAGE)) as fetch, \
                patch("src.telegram_handler.search_web", return_value=[]) as search:
            app._on_eska(web_message(text))
        fetch.assert_called_once()
        search.assert_not_called()  # вопрос про страницу — гуглить её не нужно
        prompt = translator.chat.call_args_list[-1].args[1]
        assert "newest first" in prompt
        assert any(e.kind == "web" and "прочитана страница" in e.text
                   for e in app._history.query(CHANNEL_ID))

    def test_llm_failure_replaces_placeholder_with_error(self, settings):
        from src.llm import TranslationError
        translator = MagicMock()
        translator.chat.side_effect = TranslationError("Ollama down")
        app, bot = make_app(settings, translator=translator)
        app._on_eska(web_message("@mybot живой?"))
        texts = outgoing_texts(bot)
        assert texts[-1] != "🐍 Еска думает…"  # индикатор не висит вечно


class TestNoInfoPattern:
    def test_catches_the_real_failure(self):
        assert ESKA_NOINFO_RE.search(
            "Информации о частоте хотфиксов от Blizzard в открытом доступе нет. "
            "Нужно поискать на форумах и в блогах разработчиков.")
        assert ESKA_NOINFO_RE.search(
            "Сегодня 4 декабря. Я могу помочь, но без доступа к интернету "
            "мои возможности ограничены.")

    def test_ignores_normal_answers(self):
        for ok in ("Палов снова апают, а ханта занерфили — вот что в патчноутах.",
                   "Не знаю, Аркадий, ты сам как думаешь?",
                   "Информации в патчноутах хватает: https://example.com/patch"):
            assert not ESKA_NOINFO_RE.search(ok), ok


class TestWebEntriesInDialog:
    def test_format_history_renders_web_findings(self):
        entry = HistoryEntry(chat_id=CHANNEL_ID, message_id=1, ts=0, author="Еска", kind="web",
                             text="найдено в интернете по запросу «x»: 1) T — https://e")
        line = BotApplication._format_history([entry])
        assert "Еска (веб-поиск): найдено в интернете" in line

    def test_web_findings_use_distinct_ids(self):
        assert WEB_ID_OFFSET != WEB_ANSWER_ID_OFFSET
        assert WEB_ID_OFFSET > 2_000_000_000  # не пересекается с ответами Ески


def test_builtin_persona_knows_about_search_memory():
    assert "(веб-поиск)" in ESKA_SYSTEM
