"""Веб-поиск через DuckDuckGo (библиотека ddgs) — без API-ключей и облаков.

Используется командой /web и Еской: вопросы с маркерами «найди/ссылка/новости»
сначала уходят в поиск, топ-результаты попадают в промпт — бот отвечает
реальными ссылками. Выход в интернет идёт через тот же прокси, что и Telegram
(api.telegram.org напрямую недоступен). Любая сетевая ошибка — пустой
результат: поиск не должен ломать чат."""
from __future__ import annotations

import logging
import re
import time

logger = logging.getLogger(__name__)

MAX_RESULTS = 5
SEARCH_TIMEOUT_SEC = 20

# Маркеры, что вопросу нужен свежий веб-поиск (а не память модели).
# Специально узкие: лишний поиск — это −2 с и шум в промпте.
SEARCH_TRIGGER_RE = re.compile(
    r"найди|поищи|загугли|погугли|гугл в помощь"
    r"|ссылк|линк\b|\burl\b|источник"
    r"|новост|статью|статьи про"
    r"|что такое|кто так(ой|ая|ое|ие)"
    r"|актуальн|свеж|последн(ие|ая|ий) (новост|верс|данн|событи)"
    r"|курс (доллара|евро|рубля|валют|биткоин)|цен[аыу] на|сколько стоит"
    r"|вышел|выйдет|вышла|релиз|обновлени[ея]|патчноут",
    re.IGNORECASE,
)


def needs_web_search(question: str) -> bool:
    """Стоит ли вопрос веб-поиска (маркеры «найди/ссылка/новости/что такое»)."""
    return bool(SEARCH_TRIGGER_RE.search(question or ""))


def _clean_query(text: str) -> str:
    """Готовит запрос: срезает @упоминания, эмодзи-мусор, лишние пробелы."""
    text = re.sub(r"@\w+", " ", text or "")
    text = text.split("\n")[0]
    text = re.sub(r"\s+", " ", text).strip(" \t\"'«»")
    return text[:300].strip()


def _compact_query(text: str, max_words: int = 8) -> str:
    """Укороченный запасной запрос: без вводных кусков после тире, первые слова.

    DDG иногда не переваривает длинную разговорную фразу целиком —
    («найди X и скажи Y — и кстати Z»), тогда короткая суть выручает."""
    text = re.split(r"\s[—–]\s", text)[0]  # вводное после тире не ищем
    text = re.sub(r"[«»\"'?!.,;:]+", " ", text)
    words = re.sub(r"\s+", " ", text).strip().split()
    return " ".join(words[:max_words])


def search_web(query: str, proxy: str | None = None,
               max_results: int = MAX_RESULTS) -> list[dict]:
    """Топ результатов DDG: [{title, url, snippet}]. Любой сбой → [].

    Две попытки: полный запрос, затем укороченный — длинные разговорные
    фразы и мигания рейт-лимита DDG лечатся именно так."""
    cleaned = _clean_query(query)
    if not cleaned:
        return []
    from ddgs import DDGS

    def attempt(q: str) -> list[dict]:
        with DDGS(proxy=proxy, timeout=SEARCH_TIMEOUT_SEC) as ddgs:
            raw = list(ddgs.text(q, max_results=max_results))
        results: list[dict] = []
        for item in raw:
            title = str(item.get("title") or "").strip()
            url = str(item.get("href") or item.get("url") or "").strip()
            snippet = str(item.get("body") or "").strip()
            if title and url.startswith("http"):
                results.append({"title": title, "url": url, "snippet": snippet})
        return results

    compact = _compact_query(cleaned)
    for i, q in enumerate((cleaned, compact) if compact != cleaned else (cleaned,)):
        try:
            results = attempt(q)
        except Exception as exc:  # сеть/прокси/рейт-лимит — не роняем чат
            logger.warning("Веб-поиск не удался (попытка %d, «%s»): %s",
                           i + 1, q[:80], exc)
            time.sleep(1.5)
            continue
        if results:
            logger.info("Веб-поиск «%s»: %d результатов", q[:80], len(results))
            return results
    return []


def format_results(query: str, results: list[dict]) -> str:
    """Готовое сообщение для /web: список ссылок, plain text (URL кликабельны)."""
    if not results:
        return f"🔍 Ничего не нашлось по запросу: {query}"
    lines = [f"🔍 По запросу «{query}»:", ""]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   {r['url']}")
        if r["snippet"]:
            lines.append(f"   {r['snippet'][:200]}")
        lines.append("")
    return "\n".join(lines).rstrip()


def context_block(results: list[dict]) -> str:
    """Блок результатов для промпта Ески (свежие данные, можно цитировать)."""
    if not results:
        return ""
    lines = ["", "", "Результаты веб-поиска по вопросу. ОБЯЗАТЕЛЬНО приведи в "
             "ответе URL (один-два самых подходящих) прямо текстом, как они "
             "записаны ниже. Никаких других ссылок не выдумывай:"]
    for r in results:
        lines.append(f"- {r['title']}: {r['url']}")
        if r["snippet"]:
            lines.append(f"  {r['snippet'][:200]}")
    return "\n".join(lines)
