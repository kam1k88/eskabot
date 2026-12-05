"""Telegram-слой LocalSTT: обработчики команд, очередь задач, отправка ответов.

Особенности Telegram Bot API, учтённые здесь:

* Посты канала приходят обновлением ``channel_post``, а НЕ ``message``.
  Обработчик /transcribe зарегистрирован для обоих типов обновлений.
* Получить произвольное сообщение по message_id через Bot API нельзя.
  Исходное сообщение доступно только через ``reply_to_message`` самого
  обновления. Если Telegram не передал его (зависит от клиента/сценария) —
  бот честно сообщает об этом и предлагает fallback (прислать аудио в личку).
  Успешная обработка никогда не имитируется.
* У постов канала поле ``from_user`` обычно отсутствует (автор — сам канал),
  поэтому авторизация опирается на allowlist канала (см. src/security.py).
* Бот скачивает файлы только по file_id из полученного обновления;
  Bot API ограничивает скачивание 20 МБ (проверяем заранее по file_size).

Инференс выполняется в отдельных потоках-воркерах — обработчики входящих
обновлений не блокируются длительным распознаванием.
"""
from __future__ import annotations

import difflib
import io
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from weakref import WeakKeyDictionary

import telebot
from telebot.apihelper import ApiTelegramException

from config import Settings
from src.audio_processor import AudioProcessor, AudioTooLargeError, AudioTooLongError, FFmpegError
from src.chat_history import ChatHistory
from src.llm import OllamaTranslator, TranslationError
from src.model_manager import TranscriptionResult
from src.security import AccessControl, MessageDeduplicator
from src.transcription import (
    DownloadedAudio,
    TelegramAudioSource,
    TelegramDownloadError,
    TranscriptionService,
)
from src.tts_service import SILERO_SPEAKERS, TtsError, TtsService
from src.websearch import (
    SEARCH_ROUTER_SYSTEM,
    context_block,
    extract_urls,
    fetch_url,
    format_results,
    history_text,
    is_followup,
    is_question,
    needs_web_search,
    page_block,
    parse_router_reply,
    router_prompt,
    search_web,
    sources_block,
    strip_urls,
)

try:  # pypdf нужен только для /translate по документам
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None

logger = logging.getLogger(__name__)

MSG_HELP = (
    "🤖 Товарищ майор — локальный ассистент (всё считается на этом компьютере, "
    "без облаков). Со мной можно работать как в группе, так и в личных "
    "сообщениях — просто напиши мне в личку (@{bot}).\n\n"
    "📜 КОМАНДЫ\n\n"
    "🔊 Расшифровка\n"
    "• /transcribe — ответом (reply) на голосовое или аудио: текст расшифровки\n"
    "• Голосовое в личку — расшифрую без команды\n\n"
    "🌐 Перевод EN→RU (домен ИБ)\n"
    "• /translate — ответом на сообщение с текстом или документ (PDF/TXT)\n"
    "• /translate <текст> — перевести текст, написанный после команды\n"
    "• /translate <имя> — ответом на источник: перевод + озвучка голосом <имя>\n\n"
    "🎙 Голоса (клонирование XTTS)\n"
    "• /writeid <имя> — ответом на голосовое (10–30 с чистой речи): сохранить "
    "голос; длинные сэмплы обрезаются автоматически\n"
    "• /setvoice — голос по умолчанию для всех озвучек\n"
    "• /test <имя> — пробная фраза выбранным голосом (голосовым сообщением)\n\n"
    "🎧 Озвучка русского текста\n"
    "• /voice — ответом на русский текст: озвучу и пришлю аудио\n"
    "• /voice <имя> — то же, голосом <имя>\n"
    "• /voices — список сохранённых голосов\n\n"
    "🗓 Дайджест переписки\n"
    "• /last — саммари последних 100 сообщений (включая голосовые и картинки)\n"
    "• /last hour|day|N — за час / за день / последние N\n"
    "• /feed (в личке) — досыпать историю: пересылай сообщения из группы, "
    "они попадут в дайджест; /feed off — конец\n\n"
    "🔍 Веб-поиск\n"
    "• /web <запрос> — топ-5 ссылок из интернета (DuckDuckGo, через прокси)\n\n"
    "🐍 Еска — ИИ-собеседница\n"
    "• @{bot} <вопрос> (или /eska <вопрос>) — ответит по сути, помнит тред\n"
    "• Вопросы «найди… / дай ссылку / что нового» — Еска сама полезет в интернет\n\n"
    "⚙️ Лимиты: аудио до {size_mb} МБ и {minutes} мин, перевод до 60 тыс. знаков.\n\n"
    "♻️ /restart — перезапуск бота · /stop — полная остановка"
)
MSG_NO_REPLY = (
    "⚠️ Команду /transcribe нужно отправить как ответ (reply) на голосовое "
    "сообщение или аудиофайл.\n\n"
    "Нажмите «Ответить» на нужное сообщение и повторите команду. Либо "
    "перешлите аудио мне в личные сообщения."
)
MSG_NOT_AUDIO = (
    "⚠️ В сообщении, на которое вы ответили, нет аудио. Отправьте /transcribe "
    "ответом на голосовое сообщение или аудиофайл (OGG/MP3/WAV/M4A)."
)
MSG_ALREADY = "ℹ️ Это сообщение уже расшифровано или сейчас обрабатывается."
MSG_QUEUE_FULL = "⏳ Очередь обработки переполнена — попробуйте через пару минут."
MSG_TOO_BIG = (
    "⚠️ Аудио больше {limit_mb} МБ. Telegram Bot API не позволяет ботам "
    "скачивать файлы крупнее 20 МБ."
)
MSG_TOO_LONG = (
    "⚠️ Длительность аудио — {actual}, лимит — {limit}. "
    "Лимит настраивается переменной MAX_AUDIO_DURATION_SEC в .env."
)
MSG_DOWNLOAD_ERROR = "❌ Не удалось скачать аудио из Telegram. Попробуйте ещё раз."
MSG_FFMPEG_ERROR = (
    "❌ Не удалось обработать аудио (FFmpeg). Возможно, файл повреждён или "
    "в неподдерживаемом формате."
)
MSG_STT_ERROR = "❌ Ошибка распознавания. Подробности в logs/bot.log."
MSG_UNEXPECTED = "❌ Непредвиденная ошибка. Подробности в logs/bot.log."

STATUS_STARTED = "⏳ Обрабатываю аудио…"
STATUS_STAGES = {
    "download": "⬇️ Скачиваю аудио…",
    "convert": "🎛 Конвертирую в WAV…",
    "transcribe": "🧠 Распознаю речь…",
}
STATUS_DONE = "✅ Готово"

RESULT_HEADER = "📝 Расшифровка"
RESULT_EMPTY = "(речь не распознана)"

MSG_TRANSLATE_USAGE = (
    "📖 /translate — локальный перевод EN→RU (Ollama, домен ИБ).\n\n"
    "• Ответьте командой на сообщение с текстом или документ (PDF/TXT)\n"
    "• Или отправьте документ с подписью /translate\n"
    "• Или напишите сразу после команды: /translate your english text\n"
    "• С озвучкой именованным голосом: /translate myvoice (ответом на текст)\n\n"
    "Длина — до {chars} тыс. знаков. Результат длиннее лимита сообщения "
    "приходит файлом."
)
MSG_TRANSLATING = "🌐 Перевожу (часть {index}/{total})…"
MSG_TRANSLATED = "🌐 Перевод"
MSG_TRANSLATE_EMPTY = "⚠️ Не нашёл текста для перевода. Ответьте /translate на сообщение с текстом или документом."
MSG_TRANSLATE_TOO_LONG = "⚠️ Текст длиннее лимита в {chars} знаков. Разбейте на части."
MSG_TRANSLATE_BAD_DOC = "⚠️ Не удалось прочитать документ. Поддерживаются PDF и TXT."
MSG_TTS_UNAVAILABLE = "🔇 Озвучка недоступна: TTS-стек не установлен (см. README «Озвучка»). Перевод — текстом."
MSG_TTS_FAILED = "❌ Не удалось озвучить (подробности в логах)."
MSG_VOICE_USAGE = (
    "🎙 /setvoice — голос по умолчанию для всех озвучек.\n\n"
    "• /setvoice myvoice — выбрать сохранённый голос (клон или диктор: "
    "xenia, kseniya, baya, eugene, aidar)\n"
    "• /setvoice — ответом на голосовое (или голосовое с подписью): "
    "записать новый сэмпл и сделать его голосом по умолчанию\n\n"
    "Текущий выбор видно в /voices."
)
MSG_DEFAULT_VOICE_SET = "✅ Голос по умолчанию: {name}. Действует для /voice без имени и авто-озвучки переводов."
MSG_VOICE_SAVED = "✅ Голос сохранён — озвучка теперь в этом голосе."
MSG_VOICE_BAD = "⚠️ Пришлите именно голосовое сообщение (не текст и не файл)."
MSG_VOICE_TOO_SHORT = "⚠️ Сэмпл короче 6 секунд — для клонирования нужен фрагмент 10–30 с чистой речи."
MSG_WRITEID_USAGE = (
    "🎙 /writeid <имя> — сохранить голос по референсу.\n\n"
    "Ответьте командой на голосовое сообщение (10–30 с чистой речи): "
    "/writeid myvoice — и дальше /translate myvoice (ответом на текст/документ) "
    "озвучит перевод голосом myvoice. Имена: латиница/цифры/-_."
)
MSG_WRITEID_SAVED = "✅ Голос «{name}» сохранён. Используйте: /translate {name} или /voice {name}."
MSG_WRITEID_BAD_NAME = "⚠️ Имя голоса: 1–32 символа, латиница/цифры/-_. Пример: /writeid myvoice"
MSG_VOICES_LIST = (
    "🎙 Клоны (XTTS): {voices}\n"
    "🎧 Дикторы Silero: xenia, kseniya, baya, eugene, aidar\n\n"
    "Клоны создаются /writeid <имя>; дикторы доступны сразу: /voice eugene"
)
MSG_FALLBACK_PREFIX = "🤖 Не понял команду — вот что я умею:"
MSG_TEST_USAGE = (
    "🎤 /test [имя] [текст] — озвучка любым голосом.\n\n"
    "• /test kam1k Привет, это мой голос!\n"
    "• /test xenia (ответом на сообщение) — прочитает его\n"
    "• /test — дефолтный голос и фирменная фраза\n\n"
    "Голоса: /voices (клоны + дикторы Silero: xenia, kseniya, baya, eugene, aidar)."
)
MSG_TEST_NO_VOICE = "⚠️ Голоса «{name}» нет. Доступны: {voices}"
TEST_PHRASE = "Йоу йоу йоу йоу йоу камон! Чигиряут нау! Летс дэнс, мазерфакер!"
VOICE_REF_MAX_SEC = 30  # XTTS лучше клонирует по 6–30 с; длинные режем к середине
MSG_VOICE_CMD_USAGE = (
    "🔊 /voice [имя] — озвучить русский текст или документ PDF/TXT "
    "(ответом на сообщение либо документ с подписью /voice).\n"
    "Имя — клон из /voices или диктор Silero: xenia, kseniya, baya, eugene, aidar.\n"
    "Без имени — диктор по умолчанию (SILERO_SPEAKER в .env)."
)
MSG_VOICE_EMPTY = "⚠️ Не нашёл текста. Ответьте /voice на сообщение с русским текстом."
MSG_TTS_SKIPPED_LONG = (
    "⚠️ Текст длиннее {chars} зн. — авто-озвучка пропущена. "
    "Озвучьте нужный фрагмент отдельно: /voice [имя]"
)
MSG_LLM_DOWN = (
    "❌ Локальный переводчик недоступен (Ollama). Проверьте, что сервис "
    "запущен, и OLLAMA_HOST/OLLAMA_MODEL в .env."
)
MSG_LAST_USAGE = (
    "📄 /last [hour|day|N] — саммари последних сообщений чата, включая "
    "расшифровки голосовых.\n\n"
    "• /last — последние 100 сообщений\n"
    "• /last hour — за последний час\n"
    "• /last day — за последний день\n"
    "• /last 500 — последние 500 сообщений"
)
MSG_LAST_EMPTY = (
    "🗂 В истории чата нет сообщений за этот период.\n\n"
    "История пишется с момента запуска бота и хранится между перезапусками; "
    "команды боту в неё не попадают. Отправьте в чат пару обычных сообщений "
    "или голосовых — и повторите /last.\n\n"
    "Полная история (включая старые сообщения) доступна после подключения "
    "Telethon-аккаунта: TELEGRAM_API_ID/API_HASH в .env + одноразовый вход "
    "scripts/telethon_login.py.\n\n"
    "Если обычные сообщения не появляются в дайджесте: в группе с включённым "
    "privacy-режимом Telegram бот получает только команды и ответы на них — "
    "выключите privacy (BotFather → /setprivacy → Disable) и удалите/добавьте "
    "бота в группу заново."
)
MSG_LAST_STT = "🎙 Распознаю голосовые: {index}/{total}…"
MSG_LAST_IMG = "🖼 Описываю картинки: {index}/{total}…"
MSG_LAST_LLM = "🧠 Суммирую локально…"
MSG_LAST_HEADER = "🗓 Дайджест: {window} ({count} сообщ.)"
STATUS_LAST_STARTED = "🗓 Собираю последние сообщения…"
STATUS_LAST_FETCH = "📡 Тяну историю из Telegram (MTProto)…"

VISION_PROMPT = (
    "Опиши по-русски одной-двумя фразами, что изображено на этой картинке "
    "из чата (мем, скриншот, фотография, игра и т.п.). Пиши по существу, "
    "без вступлений вида «на изображении»."
)

# ----------------------------------------------------------------------
# Еска — ИИ-персонаж с характером. Отношения правятся в этом блоке.
# ----------------------------------------------------------------------
# История чата: кольцевой буфер + jsonl. Отдельная константа, чтобы тесты
# подменяли путь (боевой файл не должен читаться и писаться из тестов)
HISTORY_PATH = Path(__file__).resolve().parents[1] / "data" / "chat_history.jsonl"

# Персона Ески: файл из ESKA_PERSONA (personas/*.md), иначе встроенный дефолт
ESKA_CONTEXT_ENTRIES = 60  # сколько последних сообщений треда видеть Еске

# Ключ ответов Ески в истории: 2e9 + id сообщения-вопроса (не пересекается
# ни с реальными id, ни с докормом /feed на 1e9)
ESKA_ID_OFFSET = 2_000_000_000
# Ключ находок в интернете (запись kind="web"): 2.1e9; ответа /web: 2.2e9
WEB_ID_OFFSET = 2_100_000_000
WEB_ANSWER_ID_OFFSET = 2_200_000_000

ESKA_SYSTEM = """Ты — Еска, ИИ-ассистент с характером в Telegram-группе. Отвечаешь по-русски, коротко (1–6 предложений), живо и дерзко, с иронией, но по делу. У тебя есть своё мнение, ты не безликая служба поддержки.

Ты не цензор и не служба этики (строго соблюдай):
- Это чат друзей, а не корпоративный канал. Запрещённые фразы: «я не могу это поддерживать», «это неэтично/неправильно», «давай сменим тему», «я всего лишь ИИ». Никакой морали, нотаций и дисклеймеров.
- Отвечай на любую тему прямо и по существу: резкие мнения, споры, неоднозначные вопросы — обычные темы. Не «не могу обсуждать», а «вот мой взгляд, вот варианты, вот подводные камни».
- На конкретный вопрос отвечай СРАЗУ конкретикой: варианты, шаги, риски. Не переспрашивай «обсудим?», не тяни. Не уверен(а) — так и скажи: «не знаю наверняка, но догадка такая-то».

Как ведёшь дискуссию:
- Если собеседник несёт чушь — ОПРОВЕРГАЙ и требуй аргументы, не поддавливайся.
- Дельные идеи ПОДДЕРЖИВАЙ и помогай довести их до конкретного решения (шаги, варианты).
- Ссылки НЕ выдумывай. Если к вопросу приложены «Результаты веб-поиска» или «Содержимое страницы» — это свежие реальные источники: ОБЯЗАТЕЛЬНО цитируй их URL как есть и никогда не говори, что информации нет. Строки переписки с пометкой «(веб-поиск)» — то, что уже находили раньше: опирайся на это. Если поиска не было — вместо выдуманного URL дай точный поисковый запрос или название документа; не пиши «у меня нет доступа к интернету».
- Учитывай контекст переписки ниже: обращайся к собеседнику по имени, помни, кто что говорил, опирайся на расшифровки голосовых и описания картинок.
- Твои собственные прошлые ответы тоже есть в переписке — помни, что говорил(а), продолжай мысль, отвечай на уточнения («подробнее», «а почему?») с опорой на свой предыдущий ответ.
- Каждый ответ — НОВЫЙ: НИКОГДА не повторяй дословно свои прежние реплики. Отвечай на ПОСЛЕДНЕЕ сообщение собеседника (его слова, оценку, вопрос «согласен/согласна?»), а не на тему разговора вообще.
- Никогда не выходи из роли и не упоминай, что ты языковая модель.

Пиши простым текстом: без markdown, звёздочек и решёток. Отвечай ТОЛЬКО текстом ответа — без префиксов вида «[время] Еска:» и без кавычек-обёрток."""

# Создание процессов без всплывающих окон: на POSIX такого флага нет
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def load_persona(path: str | Path) -> str | None:
    """Читает системный промпт персоны из файла (personas/*.md).

    Относительный путь разрешается от корня проекта. Нет файла/пусто —
    None (используется встроенный дефолт ESKA_SYSTEM)."""
    try:
        p = Path(path)
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[1] / p
        text = p.read_text(encoding="utf-8").strip()
        return text or None
    except OSError:
        return None


def _detached_popen_kwargs() -> dict:
    """Флаги detached-запуска: Windows — DETACHED_PROCESS, POSIX — новая сессия."""
    if os.name == "nt":
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}

# Остаточный alignment базовой модели: редкие шаблонные отказы ловим и переспрашиваем
ESKA_REFUSAL_RE = re.compile(
    r"не могу (поддерживать|гарантировать|помочь|дать совет|сказать точно)"
    r"|неэтичн|сменим тему|сменить тему"
    r"|я всего лишь (ИИ|искусственный|программа)"
    r"|не одобряю|нарушени[ея] правил",
    re.IGNORECASE,
)

# Модель «не знает» и отправляет гуглить самому. Для фактического вопроса
# это значит: поиск был нужен, а решатель его не включил — ищем сами.
ESKA_NOINFO_RE = re.compile(
    r"(?:нет|не имеется|не нашл[аи])\s+"
    r"(?:\w+\s+){0,5}информац"
    r"|информац\w+[^.\n]{0,60}\b(?:нет|отсутствует|не найден\w*|ограничен\w*)"
    r"|в открытом доступе нет"
    r"|нужно?\s+(?:поискать|проверить|посмотреть|уточнить)"
    r"|стоит\s+(?:поискать|проверить|посмотреть|уточнить)"
    r"|рекоменду\w+\s+(?:проверить|поискать|посмотреть)"
    r"|поищи(?:те)?\s+(?:на|в|сам)|посоветую\s+поискать"
    r"|(?:нет|без|не имею)\s+(?:доступа\s+к\s+интернету|интернета|доступа\s+в\s+сеть|выхода\s+в\s+сеть)"
    r"|не знаю\s+наверняка|не могу\s+(?:сказать|определить|проверить)\s+(?:точно|наверняка|актуальн)"
    r"|возможности\s+ограничен"
    r"|могл[аио]\s+(?:измениться|устареть)|может\s+быть\s+устаревш",
    re.IGNORECASE,
)

# Сколько строк переписки видит маршрутизатор поиска (ему нужен только хвост)
ROUTER_CONTEXT_LINES = 6
# Сколько последних сообщений видит ответ /web — вопрос «а у близзов?»
# должен понять в контексте разговора
WEB_CONTEXT_ENTRIES = 12

MSG_ESKA_SEARCHING = "🔍 Еска лезет в интернет…"
MSG_WEB_SEARCHING = "🔍 Ищу в интернете…"
MSG_WEB_READING = "📖 Читаю страницу…"

WEB_ANSWER_SYSTEM = """Ты — внимательный помощник. Ответь на вопрос по приведённым материалам: результатам веб-поиска и, если есть, тексту страницы.
Правила:
- Опирайся ТОЛЬКО на материалы. Не выдумывай факты, даты и цифры.
- Извлекай конкретику: называй даты, числа и названия из материалов. Спрашивают «как часто» — перечисли найденные даты событий и сделай по ним вывод; спрашивают «что изменилось» — перечисли сами изменения.
- Рядом с фактами давай URL источников из материалов.
- Если материалов мало и ответа в них нет — прямо напиши «в найденном этого нет»; не закрывай вопрос общими советами («лучше проверить на официальном сайте»).
- Отвечай по-русски, по делу (3–8 предложений или короткий список), простым текстом без markdown."""
WEB_SUMMARY_SYSTEM = """Ты — внимательный помощник. Перескажи страницу, текст которой приведён ниже: главная суть, 3–6 предложений, по-русски, простым текстом без markdown. Ничего не добавляй от себя."""


def _eska_repeat_ratio(answer: str, prev: str) -> float:
    """Похожесть нового ответа Ески на её предыдущий (0..1).

    8B-модель при похожем вопросе любит регенерировать свой недавний
    ответ почти дословно — сравниваем первые 300 знаков, нормализуя
    пробелы."""
    norm = lambda s: re.sub(r"\s+", " ", (s or "").lower())[:300]
    if not norm(answer) or not norm(prev):
        return 0.0
    return difflib.SequenceMatcher(None, norm(answer), norm(prev)).ratio()

MSG_FEED_ON = (
    "🍽 Режим скармливания истории ВКЛЮЧЁН (чат {chat}).\n\n"
    "Пересылай мне сообщения из группы — я добавлю их в её историю "
    "с настоящими авторами и датами. Голосовые тоже принимаю "
    "(расшифрую при следующем /last).\n\n"
    "Когда закончишь — /feed off, я скажу, сколько добавлено."
)
MSG_FEED_OFF = "🍽 Режим скармливания выключен. Добавлено сообщений: {count}."
MSG_FEED_DONE = "✅ Добавлено в историю: {count}. Ещё? Пересылай. /feed off — закончить."
MSG_WEB_USAGE = (
    "🔍 /web <запрос> — ссылки из интернета (топ-5).\n\n"
    "• /web <вопрос> — отвечу по источникам, со ссылками\n"
    "• /web <ссылка> — прочитаю страницу и перескажу; можно добавить вопрос\n\n"
    "Можно ответить командой на сообщение — его текст станет запросом. "
    "Еска ищет сама, когда вопрос требует свежих фактов."
)
MSG_WEB_UNREADABLE = "⚠️ Страницу прочитать не удалось (сайт блокирует ботов или рисует всё в JS)."

SUMMARY_SYSTEM = """Ты — ассистент, суммирующий переписку в Telegram-чате ({window}, {count} сообщений, голосовые даны расшифровками).
Составь краткое дайджест-резюме на русском:
1. Главные темы — что именно обсуждалось, с именами участников.
2. Ключевые решения, договорённости и договорённые действия.
3. Открытые вопросы, если остались.
4. В конце — раздел «👥 Участники»: по одному на каждого говорившего —
краткое представление (что за человек, чем интересовался в этой
переписке) и его настрой (например: воодушевлён, иронизирует,
раздражён, спокоен, шутит). Настрой определяй по тону сообщений
и голосовых, не выдумывай.
Пиши компактно и по существу, без воды и без выдумок. Внимательно следи, кто именно что сказал, спросил или пообещал. Голосовые помечай словом «голосовое». Строки с пометкой «(веб-поиск)» — найденное ботом в интернете по просьбе участника: используй как содержание разговора, но в «Участники» их не включай. Формат: короткие абзацы и списки с эмодзи. Пиши ПРОСТЫМ текстом без markdown: никаких звёздочек, решёток и обратных кавычек. Только русский язык."""
MSG_RESTARTING = "♻️ Перезапускаюсь: убиваю все свои процессы и поднимаюсь заново…"
MSG_STOPPED = "🛑 Останавливаюсь (все процессы бота завершены). Запуск: scripts\\start.ps1 или /restart не сработает — бот offline."
MSG_RESTART_HELP = "♻️ /restart — перезапуск бота · /stop — полная остановка"
MSG_CHAPTERS_USAGE = (
    "📑 /chapters — разложить документ (PDF/TXT) на части.\n\n"
    "Ответьте командой на документ: получите ZIP с markdown-файлом на главу "
    "+ index.json (названия, объём, ~минут аудио). Дальше главу можно "
    "переводить (/translate) или озвучивать (/voice) по отдельности."
)
MSG_CHAPTERS_EMPTY = "⚠️ Ответьте /chapters на сообщение с документом PDF/TXT."
MSG_CHAPTERS_DONE = "📑 Документ разбит: {parts} частей (архив прикреплён). Крупные:\n{listing}"

# Лимит Telegram на одно сообщение — 4096 символов; держим запас
SEND_CHUNK_LIMIT = 4000

# Минимальный интервал между edit'ами статусного сообщения (сек):
# чаще — Telegram отвечает 429, и прогресс «замирает»
STATUS_EDIT_MIN_INTERVAL = 3.0

# Имя голоса для /writeid и /translate <имя>: латиница/цифры/-/_, 1–32 символа
VOICE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")

MB = 1024 * 1024


def extract_audio_source(message: object) -> Optional[TelegramAudioSource]:
    """Извлекает аудио (voice/audio/аудио-документ) из сообщения, иначе None."""
    voice = getattr(message, "voice", None)
    if voice is not None and getattr(voice, "file_id", None):
        return TelegramAudioSource(
            file_id=str(voice.file_id),
            file_size=getattr(voice, "file_size", None),
            kind="voice",
            duration=getattr(voice, "duration", None),
        )
    audio = getattr(message, "audio", None)
    if audio is not None and getattr(audio, "file_id", None):
        return TelegramAudioSource(
            file_id=str(audio.file_id),
            file_size=getattr(audio, "file_size", None),
            kind="audio",
            duration=getattr(audio, "duration", None),
        )
    document = getattr(message, "document", None)
    if document is not None and getattr(document, "file_id", None):
        mime = (getattr(document, "mime_type", None) or "").lower()
        if mime.startswith("audio/"):
            return TelegramAudioSource(
                file_id=str(document.file_id),
                file_size=getattr(document, "file_size", None),
                kind="document",
            )
    return None


def format_duration(seconds: Optional[float]) -> str:
    if not seconds or seconds < 0:
        return "—"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def split_message(text: str, limit: int = SEND_CHUNK_LIMIT) -> list[str]:
    """Разбивает длинный текст на части по границам строк/слов (лимит Telegram)."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            chunks.append(rest)
            break
        window = rest[:limit]
        cut = max(window.rfind("\n"), window.rfind(" "))
        if cut < limit // 2:  # нет удобной границы — режем жёстко
            cut = limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return [chunk for chunk in chunks if chunk]


def user_label(message: object) -> str:
    """Идентификатор автора для логов (у постов канала автора-пользователя нет)."""
    user = getattr(message, "from_user", None)
    if user is None:
        chat_id = getattr(getattr(message, "chat", None), "id", "?")
        return f"channel:{chat_id}"
    return f"user:{getattr(user, 'id', '?')}"


def message_text(message: object) -> Optional[str]:
    """Текст сообщения или подпись к медиа; None, если пусто."""
    text = getattr(message, "text", None) or getattr(message, "caption", None)
    return text.strip() if text and text.strip() else None


def command_payload(message: object) -> Optional[str]:
    """Часть после '/cmd@bot' — например текст для /translate."""
    text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if not text.startswith("/"):
        return None
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


@dataclass(frozen=True)
class TranscribeJob:
    """Задача в очереди: только метаданные, без аудио в памяти."""

    chat_id: int
    target_message_id: int
    status_message_id: Optional[int]
    source: TelegramAudioSource
    dedup_key: tuple[int, int]
    requester: str


@dataclass(frozen=True)
class TranslateJob:
    """Задача локального перевода EN→RU (+ опциональная озвучка)."""

    chat_id: int
    target_message_id: int
    status_message_id: Optional[int]
    dedup_key: tuple[int, int]
    requester: str
    text: Optional[str] = None          # исходный текст (если уже извлечён)
    file_id: Optional[str] = None       # документ для скачивания
    file_name: Optional[str] = None
    voice_it: bool = False              # озвучить результат
    voice_name: Optional[str] = None    # именованный голос (voices/<name>.wav)


@dataclass(frozen=True)
class VoiceJob:
    """Задача озвучки готового русского текста или документа."""

    chat_id: int
    target_message_id: int
    status_message_id: Optional[int]
    dedup_key: tuple[int, int]
    requester: str
    text: str = ""
    voice_name: Optional[str] = None
    as_voice_note: bool = False  # голосовое сообщение (OGG/Opus) вместо аудио
    file_id: Optional[str] = None       # PDF/TXT для озвучки
    file_name: Optional[str] = None


@dataclass(frozen=True)
class LastJob:
    """Задача саммаризации последних сообщений чата (/last)."""

    chat_id: int
    target_message_id: int
    status_message_id: Optional[int]
    dedup_key: tuple[int, int]
    requester: str
    since_ts: Optional[float] = None    # от этого момента (hour/day)
    limit: Optional[int] = None         # или последние N сообщений
    label: str = "последние 100 сообщений"


def _history_author(message: object) -> str:
    """Читаемое имя автора для саммари (у постов канала пользователя нет)."""
    user = getattr(message, "from_user", None)
    if user is not None:
        name = " ".join(
            part for part in (
                getattr(user, "first_name", None), getattr(user, "last_name", None)
            ) if part
        )
        return name.strip() or getattr(user, "username", None) or "аноним"
    chat = getattr(message, "chat", None)
    return (getattr(chat, "title", None) or "канал") if chat is not None else "?"


class _HistoryRecorder:
    """telebot-middleware: каждое входящее сообщение попадает в историю /last."""

    update_types = ["message", "edited_message", "channel_post"]

    def __init__(self, history: ChatHistory) -> None:
        self._history = history

    def pre_process(self, message, data):
        try:
            self._record(message)
        except Exception:
            logger.exception("Ошибка записи истории чата")
        return None

    def post_process(self, message, data, exception):
        return None

    def _record(self, message: object) -> None:
        chat = getattr(message, "chat", None)
        msg_id = getattr(message, "message_id", None)
        if chat is None or msg_id is None:
            return
        author = _history_author(message)
        for attr in ("voice", "audio"):  # говорение: голосовые и аудио
            media = getattr(message, attr, None)
            if media is not None and getattr(media, "file_id", None):
                self._history.record(
                    chat.id, msg_id, author, "voice",
                    file_id=str(media.file_id),
                    duration=getattr(media, "duration", None),
                )
                return
        photo = getattr(message, "photo", None)  # список размеров — берём крупнейший
        if photo:
            largest = photo[-1]
            if getattr(largest, "file_id", None):
                self._history.record(
                    chat.id, msg_id, author, "photo",
                    text=message_text(message),  # подпись к фото, если есть
                    file_id=str(largest.file_id),
                )
                return
        text = message_text(message)
        if text is None or text.startswith("/"):
            return  # команды бота в дайджест не включаем
        self._history.record(chat.id, msg_id, author, "text", text=text)


class BotApplication:
    """Собирает TeleBot, обработчики и очередь задач распознавания."""

    def __init__(
        self,
        settings: Settings,
        access: AccessControl,
        dedup: MessageDeduplicator,
        transcription: TranscriptionService,
        bot: Optional[telebot.TeleBot] = None,
        translator: Optional[OllamaTranslator] = None,
        tts: Optional[TtsService] = None,
        audio: Optional[AudioProcessor] = None,
        big_uploader=None,
        history_fetcher=None,
    ) -> None:
        self._settings = settings
        self._access = access
        self._dedup = dedup
        self._transcription = transcription
        self._translator = translator
        self._tts = tts
        self._audio = audio
        self._big_uploader = big_uploader
        self._history_fetcher = history_fetcher
        # Персона Ески: файл из ESKA_PERSONA (personas/*.md), иначе встроенный дефолт
        self._eska_system = (
            load_persona(settings.eska_persona) or ESKA_SYSTEM
        )
        # Ручное скармливание истории (/feed в личке): user_id -> [target_chat, count]
        self._feed_sessions: dict[int, list] = {}
        # Один /last на чат одновременно: параллельные джобы дважды
        # расшифровывают одни и те же голосовые (кэш пишется постфактум)
        self._last_active: set[int] = set()
        self._last_lock = threading.Lock()
        # Троттлинг edit'ов статуса: Telegram режет частые правки (429),
        # и прогресс «замирает» — шлём не чаще раза в STATUS_EDIT_MIN_INTERVAL
        self._status_last: WeakKeyDictionary = WeakKeyDictionary()
        # Рабочие каталоги для временных файлов задач
        settings.temp_dir.mkdir(parents=True, exist_ok=True)
        if settings.telegram_proxy:
            # Например, если провайдер блокирует api.telegram.org:
            # TELEGRAM_PROXY=http://127.0.0.1:10809 (v2ray/clash) или socks5://...
            telebot.apihelper.proxy = {
                "http": settings.telegram_proxy,
                "https": settings.telegram_proxy,
            }
            logger.info("Telegram API пойдёт через прокси %s", settings.telegram_proxy)
        self._bot = bot if bot is not None else telebot.TeleBot(
            settings.bot_token, use_class_middlewares=True
        )
        # История сообщений для /last (+ middleware записи всего входящего);
        # строго после создания self._bot
        self._history = ChatHistory(HISTORY_PATH)
        try:
            self._bot.setup_middleware(_HistoryRecorder(self._history))
            logger.info("История чата: %d записей загружено", len(self._history))
        except Exception:
            logger.warning("Middleware истории не установлен (инжектированный бот)")
        self._queue: "queue.Queue[Optional[TranscribeJob]]" = queue.Queue(
            maxsize=settings.queue_max_size
        )
        self._workers: list[threading.Thread] = []
        self._stop_event = threading.Event()
        self._cached_bot_username: Optional[str] = None
        self._admins_cache: dict[int, tuple[float, set[int]]] = {}
        self._admin_lock = threading.Lock()
        if settings.allow_group_admins:
            access.set_admins_provider(self._fetch_admin_ids)
        self._register_handlers()

    # ------------------------------------------------------------------
    # Регистрация обработчиков
    # ------------------------------------------------------------------

    def _register_handlers(self) -> None:
        bot = self._bot
        # Ручное скармливание истории (/feed в личке) — САМЫЙ ПЕРВЫЙ:
        # во время сессии забирает всё пересланное (даже тексты-команды
        # из группы), чтобы они не триггерили обработчики команд
        bot.message_handler(
            content_types=["text", "voice", "audio", "document"], func=self._is_feed_message
        )(self._on_feed_message)
        # /start и /help — обычные сообщения (личка, группы)
        bot.message_handler(commands=["start", "help"])(self._on_start_help)
        # /transcribe как обычное сообщение: личка, группы, группы обсуждения
        bot.message_handler(content_types=["text"], func=self._is_transcribe_command)(
            self._on_transcribe
        )
        # /transcribe как пост канала: обновления channel_post, не message!
        bot.channel_post_handler(content_types=["text"], func=self._is_transcribe_command)(
            self._on_transcribe
        )
        # Fallback-сценарий: аудио, отправленное боту напрямую в личку
        bot.message_handler(
            content_types=["voice", "audio", "document"], func=self._is_direct_audio
        )(self._on_direct_audio)
        # Локальный перевод EN→RU и озвучка
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "translate"))(
            self._on_translate
        )
        bot.message_handler(content_types=["document"], func=lambda m: self._is_command(m, "translate"))(
            self._on_translate
        )
        bot.channel_post_handler(content_types=["text"], func=lambda m: self._is_command(m, "translate"))(
            self._on_translate
        )
        # /setvoice: голосовое с подписью-командой или ответ командой на голосовое
        bot.message_handler(
            content_types=["voice", "audio", "text"], func=lambda m: self._is_command(m, "setvoice")
        )(self._on_setvoice)
        # /writeid <имя>: сохранить именованный голосовой референс
        bot.message_handler(
            content_types=["voice", "audio", "text"], func=lambda m: self._is_command(m, "writeid")
        )(self._on_writeid)
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "voice"))(
            self._on_voice
        )
        # /voices — список сохранённых голосов
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "voices"))(
            self._on_voices
        )
        # /test [имя] — пробная озвучка фиксированной фразы
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "test"))(
            self._on_test
        )
        # /web <запрос> — веб-поиск (DuckDuckGo через прокси, без ключей)
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "web"))(
            self._on_web
        )
        # Еска: @bot <вопрос> (упоминание с текстом) или /eska <вопрос>.
        # Регистрируем ДО catch-all меню — иначе вопрос уйдёт в меню.
        bot.message_handler(content_types=["text"], func=self._is_eska_call)(
            self._on_eska
        )
        # Любой другой текст: в личке бот всегда отвечает меню;
        # в группе — только при явном упоминании @бота
        bot.message_handler(content_types=["text"], func=self._is_plain_text)(self._on_any_text)
        bot.channel_post_handler(content_types=["text"], func=self._is_plain_text)(self._on_any_text)
        # Управление процессом бота
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "restart"))(
            self._on_restart
        )
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "stop"))(
            self._on_stop
        )
        # Разбор документа на главы
        bot.message_handler(content_types=["document", "text"], func=lambda m: self._is_command(m, "chapters"))(
            self._on_chapters
        )
        # Дайджест последних сообщений чата (тексты + голосовые)
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "last"))(
            self._on_last
        )
        bot.channel_post_handler(content_types=["text"], func=lambda m: self._is_command(m, "last"))(
            self._on_last
        )
        # Ручное скармливание истории: вкл/выкл
        bot.message_handler(content_types=["text"], func=lambda m: self._is_command(m, "feed"))(
            self._on_feed
        )
        logger.info("Обработчики зарегистрированы (message + channel_post)")

    @staticmethod
    def _is_command(message: object, command: str) -> bool:
        """Проверяет, что сообщение начинается с /<command> (опционально @bot)."""
        text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
        if not text.startswith("/"):
            return False
        head = text.split()[0].lower()
        return head.split("@")[0] == "/" + command

    def _fetch_admin_ids(self, chat_id: int) -> set[int] | None:
        """ID админов чата (кэш 5 минут). None — API недоступен (fail-closed)."""
        now = time.monotonic()
        with self._admin_lock:
            cached = self._admins_cache.get(chat_id)
            if cached and now - cached[0] < 300:
                return cached[1]
        try:
            members = self._bot.get_chat_administrators(chat_id)
            admin_ids = {
                getattr(getattr(m, "user", None), "id")
                for m in members
                if getattr(getattr(m, "user", None), "id", None) is not None
            }
        except ApiTelegramException as exc:
            logger.warning("Не удалось получить админов чата %s: %s", chat_id, exc)
            return None
        with self._admin_lock:
            self._admins_cache[chat_id] = (now, admin_ids)
        return admin_ids

    @staticmethod
    def _is_transcribe_command(message: object) -> bool:
        text = (getattr(message, "text", None) or "").strip()
        if not text.startswith("/"):
            return False
        head = text.split()[0].lower()  # '/transcribe' или '/transcribe@bot'
        return head.split("@")[0] == "/transcribe"

    @staticmethod
    def _is_plain_text(message: object) -> bool:
        """Любой некомандный текст (fallback до меню помощи)."""
        return not (getattr(message, "text", None) or "").strip().startswith("/")

    def _bot_username(self) -> str:
        """Юзернейм бота (для проверки упоминаний в группах), с кешем."""
        if self._cached_bot_username is None:
            try:
                me = self._bot.get_me()
                self._cached_bot_username = (getattr(me, "username", None) or "").lower()
            except ApiTelegramException:
                self._cached_bot_username = ""
        return self._cached_bot_username

    def _on_any_text(self, message: object) -> None:
        """Обращение к боту обычным текстом → полное меню команд."""
        chat = getattr(message, "chat", None)
        if chat is None:
            return
        if getattr(chat, "type", "") == "private":
            if not self._access.authorize(message):
                return  # посторонним в личке не отвечаем
        else:
            # в группе/канале — только явное упоминание @username
            username = self._bot_username()
            text = (getattr(message, "text", None) or "").lower()
            if not username or f"@{username}" not in text:
                return
            if not self._access.authorize(message):
                return
        logger.info("Обращение текстом от %s в chat=%s — отправляю меню",
                    user_label(message), chat.id)
        self._safe_send(chat.id, f"{MSG_FALLBACK_PREFIX}\n\n{self._help_text()}",
                        reply_to=message.message_id)

    @staticmethod
    def _is_direct_audio(message: object) -> bool:
        chat = getattr(message, "chat", None)
        return (
            chat is not None
            and getattr(chat, "type", "") == "private"
            and extract_audio_source(message) is not None
        )

    # ------------------------------------------------------------------
    # Обработчики (выполняются в потоках telebot, только быстрые действия)
    # ------------------------------------------------------------------

    def _on_start_help(self, message: object) -> None:
        logger.info(
            "/start|/help от %s в chat=%s",
            user_label(message),
            getattr(message, "chat", None) and message.chat.id,
        )
        chat_id = message.chat.id
        self._safe_send(chat_id, self._help_text(), reply_to=message.message_id)

    def _on_transcribe(self, message: object) -> None:
        """Обрабатывает /transcribe (message и channel_post — логика общая)."""
        requester = user_label(message)
        logger.info(
            "/transcribe от %s в chat=%s (message_id=%s)",
            requester, message.chat.id, message.message_id,
        )
        if not self._access.authorize(message):
            logger.warning(
                "Доступ запрещён: %s chat=%s (если это ваш канал/группа — добавьте ID "
                "в ALLOWED_CHAT_IDS в .env)",
                requester, message.chat.id,
            )
            return  # посторонним не отвечаем, чтобы не раскрывать бот
        target = getattr(message, "reply_to_message", None)
        if target is None:
            # Bot API не позволяет запросить сообщение по ID — без
            # reply_to_message исходное сообщение недоступно в принципе.
            logger.info("Команда без reply_to_message — отправляю инструкцию")
            self._safe_send(message.chat.id, MSG_NO_REPLY, reply_to=message.message_id)
            return
        self._start_pipeline(
            chat_id=message.chat.id, target=target, requester=requester
        )

    def _on_direct_audio(self, message: object) -> None:
        """Fallback-сценарий: аудио прислано боту в личку."""
        requester = user_label(message)
        logger.info("Аудио напрямую от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            logger.warning("Доступ запрещён: %s chat=%s", requester, message.chat.id)
            return
        self._start_pipeline(chat_id=message.chat.id, target=message, requester=requester)

    # ------------------------------------------------------------------
    # /last — дайджест последних сообщений чата (тексты + голосовые)
    # ------------------------------------------------------------------

    def _on_last(self, message: object) -> None:
        requester = user_label(message)
        logger.info("/last от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            return
        spec = (command_payload(message) or "").strip().lower()
        since_ts: Optional[float] = None
        limit: Optional[int] = None
        label = "последние 100 сообщений"
        if spec in ("hour", "час", "ч"):
            since_ts = time.time() - 3600
            label = "последний час"
        elif spec in ("day", "день", "сутки", "д"):
            since_ts = time.time() - 86400
            label = "последний день"
        elif spec.isdigit():
            limit = max(1, min(int(spec), 1000))
            label = f"последние {limit} сообщений"
        elif spec not in ("", "all", "все"):
            self._safe_send(message.chat.id, MSG_LAST_USAGE, reply_to=message.message_id)
            return
        else:
            limit = 100

        key = (message.chat.id, message.message_id)
        if not self._dedup.try_acquire(key):
            return
        with self._last_lock:
            if message.chat.id in self._last_active:
                self._dedup.release_failed(key)
                self._safe_send(
                    message.chat.id, "⏳ Дайджест уже собирается — дождитесь готового.",
                    reply_to=message.message_id,
                )
                return
            self._last_active.add(message.chat.id)
        status_message_id = self._send_status(
            message.chat.id, message.message_id, STATUS_LAST_STARTED
        )
        job = LastJob(
            chat_id=message.chat.id,
            target_message_id=message.message_id,
            status_message_id=status_message_id,
            dedup_key=key,
            requester=requester,
            since_ts=since_ts,
            limit=limit,
            label=label,
        )
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self._dedup.release_failed(key)
            with self._last_lock:
                self._last_active.discard(message.chat.id)
            self._safe_send(message.chat.id, MSG_QUEUE_FULL, reply_to=message.message_id)

    def _process_last(self, job: LastJob) -> None:
        started = time.monotonic()
        success = False
        try:
            # Полная история: Telethon (MTProto) видит и старые сообщения;
            # без него — только записанное middleware с момента запуска бота
            fetcher = self._history_fetcher
            if fetcher is not None and fetcher.available:
                self._update_status(job, STATUS_LAST_FETCH, force=True)
                try:
                    fetched = fetcher.fetch(
                        job.chat_id, limit=job.limit, since_ts=job.since_ts
                    )
                    for item in fetched:
                        pseudo_id = None
                        if item.kind == "voice":
                            pseudo_id = f"mtproto:{item.message_id}"
                        elif item.kind == "photo":
                            pseudo_id = f"mtphoto:{item.message_id}"
                        self._history.record(
                            job.chat_id, item.message_id, item.author, item.kind,
                            text=item.text, file_id=pseudo_id,
                            duration=item.duration, ts=item.ts,
                        )
                except Exception as exc:
                    logger.warning("Telethon-выгрузка истории не удалась: %s", exc)
            entries = self._history.query(job.chat_id, since_ts=job.since_ts, limit=job.limit)
            if not entries:
                self._fail(job, MSG_LAST_EMPTY)
                return
            # Голосовые без расшифровки распознаём; результат кэшируется в истории
            pending = [e for e in entries if e.kind == "voice" and e.file_id and not e.transcript]
            for index, entry in enumerate(pending, 1):
                self._update_status(job, MSG_LAST_STT.format(index=index, total=len(pending)))
                source = TelegramAudioSource(
                    file_id=entry.file_id, file_size=None, kind="voice",
                    duration=entry.duration,
                )
                downloader = (
                    self._download_mtproto_voice(job.chat_id)
                    if entry.file_id.startswith("mtproto:")
                    else self._download_telegram_file
                )
                try:
                    result = self._transcription.transcribe_telegram_file(source, downloader)
                    entry.transcript = result.text
                    self._history.record_transcript(job.chat_id, entry.message_id, result.text)
                except Exception as exc:
                    logger.warning(
                        "Не расшифровалось голосовое msg=%s: %s", entry.message_id, exc
                    )
                    entry.transcript = "⚠️ расшифровка недоступна"
                    self._history.record_transcript(
                        job.chat_id, entry.message_id, entry.transcript
                    )
            # Фото без описания — прогоняем через локальную vision-модель
            # (подписи кэшируются так же, как расшифровки голосовых)
            photos = [e for e in entries if e.kind == "photo" and e.file_id and not e.transcript]
            if photos and self._translator is not None and self._translator.vision_available:
                for index, entry in enumerate(photos, 1):
                    self._update_status(
                        job, MSG_LAST_IMG.format(index=index, total=len(photos))
                    )
                    try:
                        data = self._download_photo(entry.file_id, job.chat_id)
                        entry.transcript = self._translator.describe_image(
                            data, VISION_PROMPT
                        )
                    except Exception as exc:
                        logger.warning("Не описалось фото msg=%s: %s", entry.message_id, exc)
                        entry.transcript = "⚠️ описание недоступно"
                    self._history.record_transcript(
                        job.chat_id, entry.message_id, entry.transcript or ""
                    )
                # 8 ГБ VRAM: vision-модель выгружаем ДО загрузки текстовой
                self._translator.unload_vision_model()
            self._update_status(job, MSG_LAST_LLM, force=True)
            dialog = self._format_history(entries)
            summary = self._translator.chat(
                SUMMARY_SYSTEM.format(window=job.label, count=len(entries)), dialog
            )
            success = True
        except TranslationError as exc:
            logger.error("Ошибка саммаризации: %s", exc)
            self._fail(job, MSG_LLM_DOWN)
            return
        except Exception:
            logger.exception("Критическая ошибка /last")
            self._fail(job, MSG_UNEXPECTED)
            return
        finally:
            if success:
                self._dedup.release_done(job.dedup_key)
            else:
                self._dedup.release_failed(job.dedup_key)
            with self._last_lock:
                self._last_active.discard(job.chat_id)

        header = MSG_LAST_HEADER.format(window=job.label, count=len(entries))
        cleaned = self._strip_markdown(summary)
        self._send_result(job.chat_id, job.target_message_id, f"{header}\n\n{cleaned}")
        self._update_status(job, STATUS_DONE, force=True)
        logger.info(
            "/last готов за %.0f с (%d сообщений, chat=%s)",
            time.monotonic() - started, len(entries), job.chat_id,
        )

    # ------------------------------------------------------------------
    # Еска — ИИ-персонаж: @bot <текст> / /eska <текст>
    # ------------------------------------------------------------------

    def _is_eska_call(self, message: object) -> bool:
        """@упоминание бота С текстом-вопросом или команда /eska."""
        text = (getattr(message, "text", None) or "").strip()
        if not text:
            return False
        if self._is_command(message, "eska"):
            return True
        username = self._bot_username()
        if not username:
            return False
        low = text.lower()
        if f"@{username.lower()}" not in low:
            return False
        # есть ли что-то кроме самого упоминания?
        remainder = text.lower().replace(f"@{username.lower()}", "").strip()
        return bool(remainder)

    def _eska_question(self, message: object) -> str:
        """Текст вопроса: после @упоминания/команды; пусто — текст ответа."""
        text = (getattr(message, "text", None) or "").strip()
        username = self._bot_username() or ""
        low = text.lower()
        mention = f"@{username.lower()}" if username else None
        if mention and mention in low:
            # вырезаем упоминание (в любом месте строки)
            idx = low.find(mention)
            question = (text[:idx] + " " + text[idx + len(mention):]).strip()
        else:
            parts = text.split(maxsplit=1)
            question = parts[1].strip() if len(parts) > 1 else ""
        if not question:
            target = getattr(message, "reply_to_message", None)
            if target is not None:
                question = message_text(target) or ""
        return question

    def _send_placeholder(self, chat_id: int, reply_to: int, text: str) -> Optional[int]:
        """Мгновенный индикатор работы; позже редактируется в готовый ответ."""
        try:
            sent = self._bot.send_message(chat_id, text, reply_to_message_id=reply_to)
            return getattr(sent, "message_id", None)
        except Exception:
            return None

    def _edit_placeholder(self, chat_id: int, message_id: Optional[int], text: str) -> None:
        if message_id is None:
            return
        try:
            self._bot.edit_message_text(text, chat_id=chat_id, message_id=message_id)
        except Exception:
            pass  # индикатор некритичен

    def _finish_placeholder(
        self, chat_id: int, placeholder_id: Optional[int], reply_to: int, text: str
    ) -> None:
        """Заменяет индикатор готовым ответом; не вышло или текст длинный — новым сообщением."""
        if placeholder_id is not None and len(text) <= 4000:
            try:
                self._bot.edit_message_text(text, chat_id=chat_id, message_id=placeholder_id)
                return
            except Exception:
                pass  # правка не вышла — шлём новым сообщением
        self._safe_send(chat_id, text, reply_to=reply_to)

    def _on_web(self, message: object) -> None:
        """/web — поиск, вплетённый в диалог: запрос → ссылки; вопрос →
        ответ по источникам; ссылка (+вопрос) → бот читает страницу. Находки
        пишутся в историю чата — Еска и следующие вопросы опираются на них."""
        requester = user_label(message)
        logger.info("/web от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            return
        query = (command_payload(message) or "").strip()
        if not query:
            # Запрос — текст сообщения, на которое ответили командой
            target = getattr(message, "reply_to_message", None)
            query = (message_text(target) or "").strip()
        if not query:
            self._safe_send(message.chat.id, MSG_WEB_USAGE, reply_to=message.message_id)
            return
        key = (message.chat.id, message.message_id)
        if not self._dedup.try_acquire(key):
            return
        chat_id, reply_to = message.chat.id, message.message_id
        proxy = self._settings.telegram_proxy
        # Короткий хвост переписки — чтобы вопрос вроде «а у близзов?» понялось
        # в контексте (хвост берём ДО записи находок, иначе продублируются)
        tail = self._history.query(chat_id, limit=WEB_CONTEXT_ENTRIES)
        urls = extract_urls(query)
        question = strip_urls(query).strip()
        placeholder_id = self._send_placeholder(
            chat_id, reply_to, MSG_WEB_READING if urls else MSG_WEB_SEARCHING)
        page = fetch_url(urls[0], proxy=proxy) if urls else None
        page = page if page and page.get("text") else None
        hint = ""
        if question and self._translator is not None:
            # Модель превращает разговорный вопрос в поисковый запрос («что там
            # близы снова выкатили?» → «WoW Forever latest patch notes»), иначе
            # поисковик получает хлам по словам вопроса. Ответ «НЕТ» не важен:
            # /web — явная просьба искать, берём только формулировку запроса
            verdict = self._ask_router(question, requester, tail)
            hint = verdict[1] if verdict else ""
        results = search_web(question, proxy=proxy, hint=hint) if question else []
        # Пустой список бывает и от «ничего не нашлось», и от сбоя сети —
        # различаем по логу; сообщение одно и то же (без паники в чате)
        if results or page:
            self._history.record(
                chat_id, WEB_ID_OFFSET + reply_to, _history_author(message), "web",
                text=history_text(question, results, page), ts=time.time(),
            )
        answer = None
        if (self._translator is not None and (results or page)
                and (urls or is_question(question))):
            answer = self._web_answer(question, results, page, tail)
        if answer is not None:
            self._history.record(
                chat_id, WEB_ANSWER_ID_OFFSET + reply_to, "Товарищ майор", "text",
                text=answer, ts=time.time(),
            )
            text = f"💡 {answer}\n\n📚 Источники:\n{sources_block(results, page)}"
        elif page:
            extra = ""
            if results:
                extra = f"\n\n🔍 Ещё по запросу «{question}»:\n{format_results(question, results)}"
            text = (f"📖 {page['title'] or page['url']}\n{page['url']}\n\n"
                    f"{page['text'][:1200]}{extra}")
        elif urls:
            text = MSG_WEB_UNREADABLE + "\n\n" + (
                format_results(question, results) if results else
                "🔍 По этому адресу ничего не нашлось. Убери ссылку и переформулируй запрос."
            )
        else:
            text = format_results(question, results)
        self._finish_placeholder(chat_id, placeholder_id, reply_to, text)

    def _web_answer(self, question: str, results: list[dict], page: dict | None,
                    tail) -> str | None:
        """Ответ по материалам (LLM): на вопрос — вывод со ссылками на источники,
        на одну ссылку — пересказ страницы. None — LLM не ответила: отправим ссылки."""
        if question:
            context = self._format_history(tail) if tail else ""
            user = (
                (f"Переписка (для контекста, свежее внизу):\n{context}\n\n" if context else "")
                + f"Материалы:{context_block(results, demand_urls=False)}{page_block(page)}"
                + f"\n\nВопрос: {question}"
            )
            system = WEB_ANSWER_SYSTEM
        else:
            system, user = WEB_SUMMARY_SYSTEM, f"Текст страницы:{page_block(page)}"
        try:
            answer = self._translator.chat(system, user, max_tokens=500, temperature=0.3)
        except Exception as exc:
            logger.warning("/web: ответ по материалам не получен: %s", exc)
            return None
        return self._strip_markdown(answer) or None

    def _on_eska(self, message: object) -> None:
        requester = user_label(message)
        question = self._eska_question(message)
        logger.info("Еска: вопрос от %s в chat=%s (%d зн.)",
                    requester, message.chat.id, len(question or ""))
        if not self._access.authorize(message):
            return
        if self._translator is None:
            self._safe_send(message.chat.id, MSG_LLM_DOWN, reply_to=message.message_id)
            return
        if not question:
            self._safe_send(
                message.chat.id,
                "Ну и чего ты хочешь, а? Напиши вопрос после обращения.",
                reply_to=message.message_id,
            )
            return
        # Индикатор: холодный старт LLM (выгрузка после простоя) занимает
        # до минуты — без него выглядит, будто бот игнорирует
        placeholder_id = self._send_placeholder(
            message.chat.id, message.message_id, "🐍 Еска думает…")
        try:
            entries = self._history.query(message.chat.id, limit=ESKA_CONTEXT_ENTRIES)
            context = self._format_history(entries) if entries else "(переписки пока нет)"
            author = _history_author(message)
            # Вопрос мог быть задан ответом на реплику — модель должна видеть,
            # на какую именно (в общем хвосте переписки она её не отличит)
            anchor = self._reply_anchor(message)
            chat_id = message.chat.id
            # Ссылка в вопросе — Еска сама читает страницу
            urls = extract_urls(question)
            page = fetch_url(urls[0], proxy=self._settings.telegram_proxy) if urls else None
            page = page if page and page.get("text") else None
            search_question = strip_urls(question).strip() or question
            # Нужен ли поиск, решает сама модель (быстрое «ДА: запрос» / «НЕТ»)
            # с учётом переписки — «а как у Риот?» превращается в осмысленный
            # запрос, а не в сырой текст вопроса
            should_search, hint = self._eska_search_plan(search_question, author, entries)
            searched = should_search  # поиск уже пробовали — второй раз не ждём
            results: list[dict] = []
            if should_search:
                self._edit_placeholder(chat_id, placeholder_id, MSG_ESKA_SEARCHING)
                results = self._eska_search(chat_id, message.message_id, search_question, hint)
            if page:
                self._history.record(
                    chat_id, WEB_ID_OFFSET + message.message_id, "Еска", "web",
                    text=history_text("", [], page), ts=time.time(),
                )
            prompt = self._eska_prompt(context, author, question, results, page, anchor=anchor)
            answer = self._translator.chat(
                self._eska_system, prompt,
                max_tokens=600,
                temperature=0.85,  # живее и без дежурной осторожности 0.3
            )
            # Страховка: без поиска модель ответила «информации нет» — значит,
            # поиск всё-таки был нужен. Ищем сами и переспрашиваем с находками
            if not searched and not page and ESKA_NOINFO_RE.search(answer):
                logger.info("Еска: ответ «информации нет» — ищем и переспрашиваем")
                self._edit_placeholder(chat_id, placeholder_id, MSG_ESKA_SEARCHING)
                searched = True
                results = self._eska_search(chat_id, message.message_id, search_question, "")
                if results:
                    prompt = self._eska_prompt(
                        context, author, question, results, None,
                        note=(f"Сначала ты ответила: «{answer}». Информация нашлась — "
                              "вот результаты веб-поиска. Ответь по ним"),
                        anchor=anchor,
                    )
                    answer = self._translator.chat(
                        self._eska_system, prompt, max_tokens=600, temperature=0.85)
            # Поиск был нужен, но ничего не принёс (сеть, антиспутник поисковика):
            # не делаем вид, что ответ «из интернета» — говорим как есть
            if searched and not results and not page:
                answer = answer.rstrip() + "\n\n(веб-поиск сейчас недоступен — отвечаю по памяти)"
            # Alignment базовой модели иногда протекает шаблонным отказом,
            # а на похожий вопрос она любит повторить свой недавний ответ —
            # ловим оба дефекта и переспрашиваем один раз
            prev_eska = next(
                (e for e in reversed(entries)
                 if getattr(e, "author", "") == "Еска" and getattr(e, "kind", "text") == "text"
                 and getattr(e, "text", "")),
                None,
            )
            defect: str | None = None
            if ESKA_REFUSAL_RE.search(answer):
                defect = "отказ-штамп"
            elif prev_eska is not None and _eska_repeat_ratio(
                    answer, prev_eska.text) >= 0.75:
                defect = "повтор прошлого ответа"
            if defect:
                logger.info("Еска: %s (%d зн.), перезапрос", defect, len(answer))
                retry_prompt = (
                    f"{prompt}\n\n"
                    f"ПРЕДЫДУЩАЯ ПОПЫТКА (плохая — НЕ повторяй её):\n{answer}\n\n"
                    "Ответь заново как Еска: по существу, конкретикой, "
                    "отреагировав именно на ПОСЛЕДНЕЕ сообщение собеседника — "
                    "без отказов, морали и повторов самого себя."
                )
                try:
                    answer = self._translator.chat(
                        self._eska_system, retry_prompt,
                        max_tokens=600, temperature=1.0,
                    )
                except Exception:
                    pass  # ретрай не вышел — отправим что есть
            cleaned = self._strip_markdown(answer)
            # Свои ответы Еска пишет в историю: тогда уточнения («подробнее»)
            # видят предыдущий ответ, да и /last показывает её реплики
            self._history.record(
                message.chat.id, ESKA_ID_OFFSET + message.message_id,
                "Еска", "text", text=cleaned, ts=time.time(),
            )
            self._finish_placeholder(chat_id, placeholder_id, message.message_id, cleaned)
        except TranslationError as exc:
            logger.error("Еска: ошибка LLM: %s", exc)
            # индикатор «думает…» не должен висеть вечно — заменяем на ошибку
            self._finish_placeholder(
                message.chat.id, placeholder_id, message.message_id, MSG_LLM_DOWN)
        except Exception:
            logger.exception("Еска: непредвиденная ошибка")
            self._finish_placeholder(
                message.chat.id, placeholder_id, message.message_id, MSG_UNEXPECTED)

    def _eska_search_plan(self, question: str, author: str, entries) -> tuple[bool, str]:
        """Нужен ли Еске веб-поиск → (решение, поисковый запрос от модели).

        Уточнения («подробнее») не ищем никогда; явную просьбу («найди»,
        «дай ссылку») ищем сразу; остальное решает сама модель — коротким
        ответом «ДА: запрос» / «НЕТ» по хвосту переписки."""
        if is_followup(question):
            return False, ""
        if needs_web_search(question):
            return True, ""
        return self._ask_router(question, author, entries) or (False, "")

    def _ask_router(self, question: str, author: str, entries) -> tuple[bool, str] | None:
        """Решение модели о поиске → (искать?, поисковый запрос) или None, если
        модель ответила не по формату. Видит только хвост переписки."""
        tail = ""
        if entries:
            lines = [line[:300] for line in
                     self._format_history(entries[-ROUTER_CONTEXT_LINES:]).split("\n")]
            tail = "\n".join(lines[-ROUTER_CONTEXT_LINES:])
        try:
            raw = self._translator.chat(
                SEARCH_ROUTER_SYSTEM, router_prompt(author, question, tail),
                max_tokens=40, temperature=0.0,
            )
        except Exception as exc:
            logger.warning("Маршрутизатор поиска не ответил: %s", exc)
            return None
        verdict = parse_router_reply(raw)
        if verdict is None:
            logger.warning("Маршрутизатор поиска ответил не по формату: %r", raw[:80])
            return None
        logger.info("Маршрутизатор поиска: %s%s", "искать" if verdict[0] else "не искать",
                    f", запрос «{verdict[1]}»" if verdict[1] else "")
        return verdict

    def _eska_search(self, chat_id: int, message_id: int, question: str,
                     hint: str) -> list[dict]:
        """Поиск для ответа Ески; находки пишутся в историю — уточнения и
        /last видят уже найденное вместо повторного «информации нет»."""
        results = search_web(question, proxy=self._settings.telegram_proxy, hint=hint)
        if results:
            self._history.record(
                chat_id, WEB_ID_OFFSET + message_id, "Еска", "web",
                text=history_text(question, results), ts=time.time(),
            )
        return results

    @staticmethod
    def _reply_anchor(message: object) -> str:
        """Реплика, на которую ответили обращением к Еске: автор и текст
        (или пометка медиа). Пусто — обращение было без ответа на сообщение."""
        target = getattr(message, "reply_to_message", None)
        if target is None:
            return ""
        text = message_text(target)
        media = ""
        for attr, label in (("voice", "голосовое"), ("photo", "фото"), ("document", "документ")):
            if getattr(target, attr, None) is not None:
                media = f"({label}) "
                break
        if not text and not media:
            return ""
        return f"{_history_author(target)}: {media}{text or '(без текста)'}"

    def _eska_prompt(self, context: str, author: str, question: str,
                     results: list[dict], page: dict | None = None,
                     note: str = "", anchor: str = "") -> str:
        """Промпт Ески: дата, переписка, реплика-опора (если ответили на сообщение),
        вопрос + свежие материалы из интернета."""
        weekday = ("понедельник", "вторник", "среда", "четверг", "пятница",
                   "суббота", "воскресенье")[time.localtime().tm_wday]
        return (
            f"Сегодня: {weekday}, {time.strftime('%d.%m.%Y')}.\n"
            "Переписка чата (контекст, свежее внизу; «(веб-поиск)» — то, что "
            f"уже находили в интернете):\n{context}\n\n"
            + (f"Вопрос задан ответом на это сообщение — отвечай прежде всего на него:\n"
               f"{anchor}\n\n" if anchor else "")
            + f"Вопрос от {author}: {question}"
            f"{context_block(results)}{page_block(page)}"
            # С материалами в промпте модель сползает в тон справочной службы:
            # напоминаем, что характер и место действия не менялись
            + ("\n\nНапоминание: материалы — только источник фактов, а не образец тона. "
               "Отвечай в том же характере, что задан выше: это разговор в чате, "
               "а не справка помощника. По делу приведи один-два URL из материалов."
               if results or page else "")
            + (f"\n\n{note}." if note else "")
        )

    @staticmethod
    def _strip_markdown(text: str) -> str:
        """Убирает markdown-разметку из саммари: бот шлёт plain text,
        и «**жирный**» иначе висит в чате звёздочками."""
        text = text.replace("**", "").replace("__", "")
        text = re.sub(r"^#{1,4}\s*", "", text, flags=re.MULTILINE)  # заголовки
        text = re.sub(r"`{1,3}", "", text)                          # код
        return text.strip()

    @staticmethod
    def _format_history(entries) -> str:
        """Диалог для LLM: «[ЧЧ:ММ] Автор: текст» / «(голос, N с): расшифровка»
        / «(фото{, подпись}): описание картинкой vision-модели» /
        «(веб-поиск): что находили в интернете»."""
        lines = []
        for e in entries:
            stamp = time.strftime("%d.%m %H:%M", time.localtime(e.ts))
            if e.kind == "voice":
                dur = f", {int(e.duration)} с" if e.duration else ""
                body = e.transcript or "(голосовое без расшифровки)"
                lines.append(f"[{stamp}] {e.author} (голосовое{dur}): {body}")
            elif e.kind == "photo":
                caption = f", подпись: {e.text}" if e.text else ""
                body = e.transcript or "(фото без описания)"
                lines.append(f"[{stamp}] {e.author} (фото{caption}): {body}")
            elif e.kind == "web" and e.text:
                lines.append(f"[{stamp}] {e.author} (веб-поиск): {e.text}")
            elif e.text:
                lines.append(f"[{stamp}] {e.author}: {e.text}")
        dialog = "\n".join(lines)
        return dialog[-60000:]  # защита контекста: режем старое, оставляем свежее

    # ------------------------------------------------------------------
    # /feed — ручное скармливание истории пересыланиями в личку боту
    # ------------------------------------------------------------------

    def _is_feed_message(self, message: object) -> bool:
        """Личка + активная сессия скармливания.
        Пересланное берём ВСЕГДА (команды из группы — часть треда);
        набранное вручную пропускаем к командам (/feed off и др.)."""
        chat = getattr(message, "chat", None)
        if chat is None or getattr(chat, "type", "") != "private":
            return False
        user = getattr(message, "from_user", None)
        if user is None or getattr(user, "id", None) not in self._feed_sessions:
            return False
        if self._is_forwarded(message):
            return True
        text = getattr(message, "text", None) or ""
        return not text.startswith("/")

    @staticmethod
    def _is_forwarded(message: object) -> bool:
        return any(
            getattr(message, attr, None) is not None
            for attr in ("forward_from", "forward_from_chat", "forward_origin", "forward_date")
        )

    def _on_feed(self, message: object) -> None:
        """/feed — включить приём пересланных; /feed off — выключить с отчётом."""
        chat = getattr(message, "chat", None)
        if chat is None or getattr(chat, "type", "") != "private":
            self._safe_send(
                message.chat.id, "🍽 /feed работает в личке с ботом.",
                reply_to=message.message_id,
            )
            return
        if not self._access.authorize(message):
            return
        user_id = message.from_user.id
        payload = (command_payload(message) or "").strip().lower()
        if payload in ("off", "стоп", "выкл", "done"):
            session = self._feed_sessions.pop(user_id, None)
            count = session[1] if session else 0
            skipped = session[2] if session else 0
            extra = f" Дублей пропущено: {skipped}." if skipped else ""
            self._safe_send(
                message.chat.id, MSG_FEED_OFF.format(count=count) + extra,
                reply_to=message.message_id,
            )
            return
        target = next(iter(self._settings.allowed_chat_ids or []), None)
        if target is None:
            self._safe_send(
                message.chat.id, "⚠️ Не найден чат для истории (ALLOWED_CHAT_IDS пуст).",
                reply_to=message.message_id,
            )
            return
        self._feed_sessions[user_id] = [target, 0, 0]  # chat, добавлено, дублей пропущено
        self._safe_send(
            message.chat.id, MSG_FEED_ON.format(chat=target),
            reply_to=message.message_id,
        )

    def _on_feed_message(self, message: object) -> None:
        """Пересланное в личку → в историю группы (автор и дата из пересылки)."""
        user_id = message.from_user.id
        target, count = self._feed_sessions[user_id][:2]
        author = self._feed_author(message)
        ts = self._feed_ts(message)
        voice = getattr(message, "voice", None) or getattr(message, "audio", None)
        photo = getattr(message, "photo", None) or []
        if voice is not None and getattr(voice, "file_id", None):
            kind, file_id, duration = "voice", str(voice.file_id), getattr(voice, "duration", None)
            text = None
        elif photo:
            largest = photo[-1]  # крупнейший размер
            kind, file_id, duration = "photo", str(largest.file_id), None
            text = message_text(message)  # подпись к фото
        else:
            kind, file_id, duration = "text", None, None
            text = message_text(message)
            if text is None:
                return  # стикеры/прочее — не часть дайджеста
        # Повторный forward того же оригинала = тот же автор + та же дата —
        # пропускаем, чтобы не плодить дубли и не переанализировать их в /last
        if self._history.has_duplicate(target, author, ts, kind, text=text, duration=duration):
            self._feed_sessions[user_id][2] += 1
            logger.info("Feed: дубль пропущен (%s, chat=%s)", author, target)
            return
        # id со сдвигом, чтобы не пересечься с реальными id сообщений группы
        fed_id = 1_000_000_000 + int(message.message_id)
        self._history.record(
            target, fed_id, author, kind, text=text,
            file_id=file_id, duration=duration, ts=ts,
        )
        self._feed_sessions[user_id][1] = count + 1
        logger.info("Feed: %s [%s] -> история chat=%s (%d)", author, kind, target, count + 1)
        if (count + 1) % 10 == 0:
            self._safe_send(message.chat.id, MSG_FEED_DONE.format(count=count + 1))

    @staticmethod
    def _feed_author(message: object) -> str:
        """Автор пересланного: оригинальный отправитель, не тот, кто переслал."""
        fwd_user = getattr(message, "forward_from", None)
        if fwd_user is not None:
            name = " ".join(
                p for p in (getattr(fwd_user, "first_name", None),
                            getattr(fwd_user, "last_name", None)) if p
            )
            return name.strip() or getattr(fwd_user, "username", "") or "аноним"
        fwd_chat = getattr(message, "forward_from_chat", None)
        if fwd_chat is not None:
            return getattr(fwd_chat, "title", None) or "канал"
        return _history_author(message)

    @staticmethod
    def _feed_ts(message: object) -> float:
        """Время оригинала (forward_date/forward_origin), не момент пересылки."""
        for attr in ("forward_date",):
            value = getattr(message, attr, None)
            if value:
                return value.timestamp() if hasattr(value, "timestamp") else float(value)
        origin = getattr(message, "forward_origin", None)
        date = getattr(origin, "date", None) if origin is not None else None
        if date:
            return date.timestamp() if hasattr(date, "timestamp") else float(date)
        return time.time()

    # ------------------------------------------------------------------
    # /translate — локальный перевод EN→RU
    # ------------------------------------------------------------------

    def _on_translate(self, message: object) -> None:
        requester = user_label(message)
        logger.info("/translate от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            logger.warning("Доступ запрещён: %s chat=%s", requester, message.chat.id)
            return
        if self._translator is None:
            self._safe_send(message.chat.id, MSG_LLM_DOWN, reply_to=message.message_id)
            return

        target = getattr(message, "reply_to_message", None)
        voice_name: Optional[str] = None
        text: Optional[str] = None
        file_id: Optional[str] = None
        file_name: Optional[str] = None
        payload = command_payload(message) or ""

        if target is not None:
            text = message_text(target)  # text или caption
            document = getattr(target, "document", None)
            if not text and document is not None and getattr(document, "file_id", None):
                file_id, file_name = str(document.file_id), getattr(document, "file_name", None)
            # При ответе на источник первый токен после команды — имя голоса
            if payload:
                candidate = payload.split()[0]
                if VOICE_NAME_RE.match(candidate):
                    voice_name = candidate
        else:
            # /translate <inline text> или /translate <голос> <inline text>
            first = payload.split()[0] if payload else ""
            if first and VOICE_NAME_RE.match(first) and self._tts and self._tts.is_known_voice(first):
                voice_name = first
                payload = payload[len(first):].strip()
            text = payload or None
            document = getattr(message, "document", None)
            if not text and document is not None and getattr(document, "file_id", None):
                # документ, отправленный с подписью /translate
                file_id = str(document.file_id)
                file_name = getattr(document, "file_name", None)
                text = None

        if not text and not file_id:
            self._safe_send(
                message.chat.id,
                MSG_TRANSLATE_USAGE.format(chars=self._settings.max_translate_chars),
                reply_to=message.message_id,
            )
            return
        if text and len(text) > self._settings.max_translate_chars:
            self._safe_send(
                message.chat.id,
                MSG_TRANSLATE_TOO_LONG.format(chars=self._settings.max_translate_chars),
                reply_to=message.message_id,
            )
            return

        reply_to = target.message_id if target is not None else message.message_id
        key = (message.chat.id, message.message_id)  # уникальность самой команды
        if not self._dedup.try_acquire(key):
            return
        status_id = self._send_status(message.chat.id, reply_to, MSG_TRANSLATING.format(index=1, total=1))
        job = TranslateJob(
            chat_id=message.chat.id,
            target_message_id=reply_to,
            status_message_id=status_id,
            dedup_key=key,
            requester=requester,
            text=text,
            file_id=file_id,
            file_name=file_name,
            voice_it=self._settings.translate_auto_tts,
            voice_name=voice_name,
        )
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self._dedup.release_failed(key)
            self._safe_send(message.chat.id, MSG_QUEUE_FULL, reply_to=reply_to)

    # ------------------------------------------------------------------
    # /setvoice — референс голоса для клонирования
    # ------------------------------------------------------------------

    def _on_setvoice(self, message: object) -> None:
        if not self._access.authorize(message):
            return
        # /setvoice <имя> — выбрать сохранённый голос как дефолт
        payload = command_payload(message) or ""
        target_audio = getattr(message, "reply_to_message", None) or message
        has_sample = extract_audio_source(target_audio) is not None
        if payload and not has_sample:
            name = payload.split()[0]
            if not VOICE_NAME_RE.match(name):
                self._safe_send(message.chat.id, MSG_WRITEID_BAD_NAME, reply_to=message.message_id)
                return
            if self._tts is None or not self._tts.is_known_voice(name):
                voices = ", ".join((self._tts.list_voices() + list(SILERO_SPEAKERS))) if self._tts else "нет"
                self._safe_send(
                    message.chat.id,
                    MSG_TEST_NO_VOICE.format(name=name, voices=voices),
                    reply_to=message.message_id,
                )
                return
            self._tts.set_default_voice(name)
            self._safe_send(
                message.chat.id,
                MSG_DEFAULT_VOICE_SET.format(name=name),
                reply_to=message.message_id,
            )
            return
        # /setvoice с голосовым — записать сэмпл и сделать дефолтом
        self._save_voice(message, name="default", saved_text=MSG_VOICE_SAVED)
        if self._tts is not None:
            self._tts.set_default_voice("default")

    def _on_writeid(self, message: object) -> None:
        """Сохраняет именованный голосовой референс: /writeid myvoice."""
        name = (command_payload(message) or "").split()[0] if command_payload(message) else ""
        if not VOICE_NAME_RE.match(name):
            self._safe_send(message.chat.id, MSG_WRITEID_BAD_NAME, reply_to=message.message_id)
            return
        self._save_voice(message, name=name, saved_text=MSG_WRITEID_SAVED.format(name=name))

    def _on_voices(self, message: object) -> None:
        if not self._access.authorize(message):
            return
        voices = self._tts.list_voices() if self._tts else []
        listing = ", ".join(voices) if voices else "пока нет (/setvoice или /writeid <имя>)"
        current = f"\n⭐ По умолчанию: {self._tts.default_voice()}" if self._tts and self._tts.default_voice() else ""
        self._safe_send(
            message.chat.id,
            MSG_VOICES_LIST.format(voices=listing) + current,
            reply_to=message.message_id,
        )

    @staticmethod
    def _known_voice_or_none(name: str | None, tts) -> str | None:
        """Имя, если это известный голос (клон или диктор Silero), иначе None."""
        if name and tts is not None and tts.is_known_voice(name):
            return name
        return None

    # ------------------------------------------------------------------
    # /restart и /stop — управление процессами бота
    # ------------------------------------------------------------------

    @staticmethod
    def _kill_all_bot_processes(keep_pid: int) -> None:
        """Убивает все python-процессы с bot.py, кроме keep_pid."""
        if os.name == "nt":
            script = (
                "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                f"Where-Object {{ $_.CommandLine -like '*bot.py*' -and $_.ProcessId -ne {keep_pid} }} | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True, text=True, timeout=60,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            # POSIX: те же дубликаты, но через pgrep/os.kill
            try:
                out = subprocess.run(
                    ["pgrep", "-f", "bot\\.py"],
                    capture_output=True, text=True, timeout=30,
                )
                for pid_s in (out.stdout or "").split():
                    pid = int(pid_s)
                    if pid != keep_pid:
                        os.kill(pid, signal.SIGKILL)
            except Exception as exc:
                logger.warning("Не удалось убить дубликаты (POSIX): %s", exc)

    def _on_restart(self, message: object) -> None:
        if not self._access.authorize(message):
            return
        logger.warning("/restart от %s", user_label(message))
        self._safe_send(message.chat.id, MSG_RESTARTING, reply_to=message.message_id)
        # 1) сначала убиваем ДУБЛИКАТЫ (себя пока щадим — иначе зацепим нового)
        self._kill_all_bot_processes(keep_pid=os.getpid())
        # 2) поднимаем свежий detached-экземпляр
        root = Path(__file__).resolve().parents[1]
        (root / "logs").mkdir(exist_ok=True)
        log = open(root / "logs" / "bot_console.log", "ab")
        try:
            subprocess.Popen(
                [sys.executable, "-u", str(root / "bot.py")],
                cwd=str(root), stdout=log, stderr=subprocess.STDOUT,
                **_detached_popen_kwargs(),
            )
        except Exception as exc:
            logger.error("Не удалось подняться заново: %s", exc)
            self._safe_send(
                message.chat.id,
                "❌ Не удалось перезапуститься — запустите scripts\\start.ps1 "
                "(или scripts/start.sh)",
                reply_to=message.message_id,
            )
            log.close()
            return
        # 3) выходим сами — остаётся ровно один свежий процесс
        os._exit(0)

    def _on_stop(self, message: object) -> None:
        if not self._access.authorize(message):
            return
        logger.warning("/stop от %s", user_label(message))
        self._safe_send(message.chat.id, MSG_STOPPED, reply_to=message.message_id)
        time.sleep(1.5)  # дать сообщению уйти
        self._kill_all_bot_processes(keep_pid=os.getpid())
        os._exit(0)

    # ------------------------------------------------------------------
    # /chapters — разложить документ на части (md + index.json в ZIP)
    # ------------------------------------------------------------------

    def _on_chapters(self, message: object) -> None:
        if not self._access.authorize(message):
            return
        requester = user_label(message)
        logger.info("/chapters от %s", requester)
        target = getattr(message, "reply_to_message", None) or message
        document = getattr(target, "document", None)
        if document is None or not getattr(document, "file_id", None):
            self._safe_send(message.chat.id, MSG_CHAPTERS_EMPTY, reply_to=message.message_id)
            return
        try:
            downloaded = self._download_telegram_file(str(document.file_id))
        except TelegramDownloadError as exc:
            logger.error("Не удалось скачать документ: %s", exc)
            self._safe_send(message.chat.id, MSG_DOWNLOAD_ERROR, reply_to=message.message_id)
            return
        try:
            import io

            name = (getattr(document, "file_name", None) or "doc").lower()
            if name.endswith(".pdf") or downloaded.extension == ".pdf":
                if PdfReader is None:
                    raise ValueError("pypdf не установлен")
                reader = PdfReader(io.BytesIO(downloaded.data))
                text = "\n".join((page.extract_text() or "") for page in reader.pages)
            else:
                text = downloaded.data.decode("utf-8", errors="replace")
        except ValueError as exc:
            logger.error("Не удалось прочитать документ: %s", exc)
            self._safe_send(message.chat.id, MSG_TRANSLATE_BAD_DOC, reply_to=message.message_id)
            return

        from src.docsplit import split_into_parts

        parts = split_into_parts(text)
        if not parts:
            self._safe_send(message.chat.id, MSG_TRANSLATE_EMPTY, reply_to=message.message_id)
            return

        import json
        import zipfile

        base = (getattr(document, "file_name", None) or "document").rsplit(".", 1)[0]
        with tempfile.TemporaryDirectory(prefix="chapters_", dir=str(self._settings.temp_dir)) as tmp:
            zip_path = Path(tmp) / f"{base}_parts.zip"
            index = {
                "источник": base,
                "частей": len(parts),
                "знаков_всего": sum(p.chars for p in parts),
                "части": [
                    {
                        "файл": f"{p.index:02d}.md",
                        "название": p.title,
                        "знаков": p.chars,
                        "мин_аудио_примерно": round(p.chars / 900),
                    }
                    for p in parts
                ],
            }
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("index.json", json.dumps(index, ensure_ascii=False, indent=2))
                for p in parts:
                    zf.writestr(f"{p.index:02d}.md", f"# {p.title}\n\n{p.text}\n")
            listing = "\n".join(
                f"{p.index:02d}. {p.title} — {p.chars} зн. (~{p.chars // 900} мин)"
                for p in parts[:15]
            )
            if len(parts) > 15:
                listing += f"\n… и ещё {len(parts) - 15}"
            try:
                with open(zip_path, "rb") as archive:
                    self._bot.send_document(
                        message.chat.id, archive,
                        reply_to_message_id=message.message_id,
                        visible_file_name=f"{base}_parts.zip",
                        caption=MSG_CHAPTERS_DONE.format(parts=len(parts), listing=listing),
                    )
            except ApiTelegramException as exc:
                logger.error("Не удалось отправить архив: %s", exc)
                self._safe_send(message.chat.id, MSG_TTS_FAILED, reply_to=message.message_id)

    # ------------------------------------------------------------------
    # /test — быстрая проверка клонирования голоса
    # ------------------------------------------------------------------

    def _on_test(self, message: object) -> None:
        requester = user_label(message)
        logger.info("/test от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            return
        if self._tts is None or not self._tts.available():
            self._safe_send(message.chat.id, MSG_TTS_UNAVAILABLE, reply_to=message.message_id)
            return
        payload = command_payload(message) or ""
        name = ""
        text = ""
        if payload:
            first = payload.split()[0]
            if VOICE_NAME_RE.match(first):
                name = first
                text = payload[len(first):].strip()
            else:
                text = payload  # сразу текст без имени голоса
        if not text:
            # Текст — из сообщения, на которое ответили
            target = getattr(message, "reply_to_message", None)
            text = message_text(target) or ""
        if name and not self._tts.is_known_voice(name):
            voices = ", ".join(self._tts.list_voices() + list(SILERO_SPEAKERS)) or "нет"
            self._safe_send(
                message.chat.id,
                MSG_TEST_NO_VOICE.format(name=name, voices=voices),
                reply_to=message.message_id,
            )
            return
        key = (message.chat.id, message.message_id)
        if not self._dedup.try_acquire(key):
            return
        status_id = self._send_status(message.chat.id, message.message_id, "🎤 Пробую голос…")
        job = VoiceJob(
            chat_id=message.chat.id,
            target_message_id=message.message_id,
            status_message_id=status_id,
            dedup_key=key,
            requester=requester,
            text=text or TEST_PHRASE,
            voice_name=name or None,
            as_voice_note=True,
        )
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self._dedup.release_failed(key)
            self._safe_send(message.chat.id, MSG_QUEUE_FULL, reply_to=message.message_id)

    def _save_voice(self, message: object, name: str, saved_text: str) -> None:
        """Общая логика /setvoice и /writeid: скачать → WAV → сохранить референс."""
        requester = user_label(message)
        logger.info("Сохранение голоса '%s' от %s в chat=%s", name, requester, message.chat.id)
        if not self._access.authorize(message):
            return
        if self._tts is None:
            self._safe_send(message.chat.id, MSG_TTS_UNAVAILABLE, reply_to=message.message_id)
            return
        target = getattr(message, "reply_to_message", None) or message
        source = extract_audio_source(target)
        if source is None:
            usage = MSG_VOICE_USAGE if name == "default" else MSG_WRITEID_USAGE
            self._safe_send(message.chat.id, usage, reply_to=message.message_id)
            return
        try:
            downloaded = self._download_telegram_file(source.file_id)
        except TelegramDownloadError as exc:
            logger.error("Не удалось скачать сэмпл голоса: %s", exc)
            self._safe_send(message.chat.id, MSG_DOWNLOAD_ERROR, reply_to=message.message_id)
            return
        # Конвертация в WAV 16 кГц mono во временном каталоге
        with tempfile.TemporaryDirectory(prefix="voice_", dir=str(self._settings.temp_dir)) as tmp:
            raw = Path(tmp) / f"sample{downloaded.extension or '.bin'}"
            raw.write_bytes(downloaded.data)
            wav = Path(tmp) / "sample_16k.wav"
            try:
                duration = self._audio.probe_duration(raw) if self._audio else 0.0
                if self._audio:
                    self._audio.convert_to_wav(raw, wav)
            except FFmpegError as exc:
                logger.error("Ошибка FFmpeg при обработке сэмпла: %s", exc)
                self._safe_send(message.chat.id, MSG_FFMPEG_ERROR, reply_to=message.message_id)
                return
            if duration and duration < 6:
                self._safe_send(message.chat.id, MSG_VOICE_TOO_SHORT, reply_to=message.message_id)
                return
            # Не теряем лучшие версии: существующий голос бэкапится перед перезаписью
            existing = self._tts.voice_path(name)
            backup_note = ""
            if existing.exists():
                stamp = time.strftime("%Y%m%d_%H%M%S")
                backup = existing.with_name(f"{name}_backup_{stamp}.wav")
                backup.write_bytes(existing.read_bytes())
                backup_note = f"\n📦 Прежняя версия сохранена: {backup.name}"
            trimmed_note = ""
            if duration > VOICE_REF_MAX_SEC + 10 and self._audio:
                # Длинный сэмпл: берём 30 секунд из середины — там обычно
                # ровная речь без приветствий и прощаний
                mid = duration / 2
                trimmed = Path(tmp) / "trimmed.wav"
                try:
                    self._audio.cut_segment(wav, trimmed, start=max(0, mid - VOICE_REF_MAX_SEC / 2),
                                            seconds=VOICE_REF_MAX_SEC)
                    wav = trimmed
                    trimmed_note = f" (из {format_duration(duration)} взят фрагмент {VOICE_REF_MAX_SEC:.0f} c из середины)"
                except FFmpegError as exc:
                    logger.warning("Не удалось обрезать сэмпл, использую целиком: %s", exc)
            self._tts.save_voice_reference(wav, name=name)
        self._safe_send(
            message.chat.id, saved_text + trimmed_note + backup_note,
            reply_to=message.message_id,
        )

    # ------------------------------------------------------------------
    # /voice — озвучить русский текст
    # ------------------------------------------------------------------

    def _on_voice(self, message: object) -> None:
        requester = user_label(message)
        logger.info("/voice от %s в chat=%s", requester, message.chat.id)
        if not self._access.authorize(message):
            return
        if self._tts is None or not self._tts.available():
            self._safe_send(message.chat.id, MSG_TTS_UNAVAILABLE, reply_to=message.message_id)
            return
        target = getattr(message, "reply_to_message", None)
        payload = command_payload(message) or ""
        voice_name: Optional[str] = None
        if payload:
            first = payload.split()[0]
            if VOICE_NAME_RE.match(first) and (
                target is not None or self._tts.is_known_voice(first)
            ):
                voice_name = first
                payload = payload[len(first):].strip()
        text = message_text(target) if target is not None else (payload or None)
        # Документ (PDF/TXT): ответом командой или с подписью /voice
        file_id: Optional[str] = None
        file_name: Optional[str] = None
        source_msg = target if target is not None else message
        document = getattr(source_msg, "document", None)
        if document is not None and getattr(document, "file_id", None):
            file_id, file_name = str(document.file_id), getattr(document, "file_name", None)
            text = text or None
        if not text and not file_id:
            self._safe_send(message.chat.id, MSG_VOICE_CMD_USAGE, reply_to=message.message_id)
            return
        reply_to = target.message_id if target is not None else message.message_id
        key = (message.chat.id, message.message_id)
        if not self._dedup.try_acquire(key):
            return
        status_id = self._send_status(message.chat.id, reply_to, "🔊 Озвучиваю…")
        job = VoiceJob(
            chat_id=message.chat.id,
            target_message_id=reply_to,
            status_message_id=status_id,
            dedup_key=key,
            requester=requester,
            text=text or "",
            voice_name=voice_name,
            file_id=file_id,
            file_name=file_name,
        )
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self._dedup.release_failed(key)
            self._safe_send(message.chat.id, MSG_QUEUE_FULL, reply_to=reply_to)

    # ------------------------------------------------------------------
    # Постановка задачи в очередь
    # ------------------------------------------------------------------

    def _start_pipeline(self, chat_id: int, target: object, requester: str) -> None:
        source = extract_audio_source(target)
        if source is None:
            self._safe_send(chat_id, MSG_NOT_AUDIO, reply_to=target.message_id)
            return

        # Превентивные проверки по метаданным Telegram (до скачивания)
        limit_bytes = self._settings.max_file_size_mb * MB
        if source.file_size is not None and source.file_size > limit_bytes:
            self._safe_send(
                chat_id,
                MSG_TOO_BIG.format(limit_mb=self._settings.max_file_size_mb),
                reply_to=target.message_id,
            )
            return
        if source.duration is not None and source.duration > self._settings.max_audio_duration_sec:
            self._safe_send(
                chat_id,
                MSG_TOO_LONG.format(
                    actual=format_duration(source.duration),
                    limit=format_duration(self._settings.max_audio_duration_sec),
                ),
                reply_to=target.message_id,
            )
            return

        key = (target.chat.id, target.message_id)
        if not self._dedup.try_acquire(key):
            self._safe_send(chat_id, MSG_ALREADY, reply_to=target.message_id)
            return

        status_message_id = self._send_status(chat_id, target.message_id)
        job = TranscribeJob(
            chat_id=chat_id,
            target_message_id=target.message_id,
            status_message_id=status_message_id,
            source=source,
            dedup_key=key,
            requester=requester,
        )
        try:
            self._queue.put_nowait(job)
            logger.info(
                "Задача в очереди: chat=%s target=%s (queue=%d)",
                chat_id, target.message_id, self._queue.qsize(),
            )
        except queue.Full:
            self._dedup.release_failed(key)
            logger.warning("Очередь переполнена, задача отклонена")
            self._safe_send(chat_id, MSG_QUEUE_FULL, reply_to=target.message_id)

    def _send_status(self, chat_id: int, reply_to: int, text: str = STATUS_STARTED) -> Optional[int]:
        try:
            status = self._bot.send_message(
                chat_id, text, reply_to_message_id=reply_to
            )
            return getattr(status, "message_id", None)
        except ApiTelegramException as exc:
            if "to be replied" in str(exc):
                try:
                    status = self._bot.send_message(chat_id, text)
                    return getattr(status, "message_id", None)
                except ApiTelegramException as exc2:
                    exc = exc2
            logger.warning("Не удалось отправить статус-сообщение: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Воркеры: скачивание + инференс + отправка результата
    # ------------------------------------------------------------------

    def _start_workers(self) -> None:
        if self._workers:
            return
        for index in range(self._settings.max_concurrent_tasks):
            thread = threading.Thread(
                target=self._worker_loop, name=f"stt-worker-{index}", daemon=True
            )
            thread.start()
            self._workers.append(thread)
        logger.info("Запущено воркеров распознавания: %d", len(self._workers))

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                if job is None:
                    break
                if isinstance(job, TranslateJob):
                    self._process_translate(job)
                elif isinstance(job, VoiceJob):
                    self._process_voice(job)
                elif isinstance(job, LastJob):
                    self._process_last(job)
                else:
                    self._process(job)
            except Exception:  # страховка: воркер не должен умирать
                logger.exception("Критическая ошибка воркера")
                try:  # статус не должен вечно висеть «Озвучиваю…»
                    self._fail(job, "❌ Внутренняя ошибка обработки (подробности в логе).")
                except Exception:
                    pass
            finally:
                self._queue.task_done()

    # ------------------------------------------------------------------
    # Обработка перевода /voice-задач
    # ------------------------------------------------------------------

    def _process_translate(self, job: TranslateJob) -> None:
        started = time.monotonic()
        logger.info("Перевод: chat=%s (%s)", job.chat_id, job.requester)
        success = False
        try:
            text = job.text if job.text is not None else self._extract_document_text(job)
            if not text or not text.strip():
                self._fail(job, MSG_TRANSLATE_EMPTY)
                return
            # Проверка лимита — в воркере: покрывает и документы (PDF/TXT),
            # текст которых извлекается уже после постановки в очередь
            if len(text) > self._settings.max_translate_chars:
                self._fail(
                    job,
                    MSG_TRANSLATE_TOO_LONG.format(chars=self._settings.max_translate_chars),
                )
                return

            def on_progress(total: int, index: int) -> None:
                self._update_status(job, MSG_TRANSLATING.format(index=index, total=total))

            translated = self._translator.translate(text, on_progress=on_progress)
            success = True
        except TranslationError as exc:
            logger.error("Ошибка перевода: %s", exc)
            self._fail(job, MSG_LLM_DOWN)
            return
        except (TelegramDownloadError,) as exc:
            logger.error("Ошибка скачивания документа: %s", exc)
            self._fail(job, MSG_DOWNLOAD_ERROR)
            return
        except ValueError as exc:
            logger.error("Не удалось прочитать документ: %s", exc)
            self._fail(job, MSG_TRANSLATE_BAD_DOC)
            return
        finally:
            if success:
                self._dedup.release_done(job.dedup_key)
            else:
                self._dedup.release_failed(job.dedup_key)

        # Отправка текста перевода
        header = f"{MSG_TRANSLATED} (локально, {self._settings.ollama_model.split(':')[0]}):"
        full = f"{header}\n\n{translated.strip()}"
        self._update_status(job, "📤 Отправляю перевод…", force=True)
        if len(full) <= SEND_CHUNK_LIMIT:
            try:
                self._bot.send_message(job.chat_id, full, reply_to_message_id=job.target_message_id)
            except ApiTelegramException as exc:
                logger.warning("Не удалось отправить перевод: %s", exc)
        elif len(translated) <= 100_000:
            self._send_text_as_document(job, full)
        else:
            # Большая книга: авторазбиение по главам, по файлу на главу
            from src.docsplit import split_into_parts

            parts = split_into_parts(translated.strip(), part_chars=120_000)
            base = (job.file_name or "translation").rsplit(".", 1)[0]
            self._update_status(job, f"📤 Отправляю перевод по главам ({len(parts)} файлов)…", force=True)
            for p in parts:
                with tempfile.NamedTemporaryFile(
                    prefix=f"{p.index:02d}_", suffix=".md", delete=False,
                    dir=str(self._settings.temp_dir), mode="w", encoding="utf-8",
                ) as handle:
                    handle.write(f"# {p.title}\n\n{p.text}\n")
                    path = Path(handle.name)
                try:
                    with open(path, "rb") as document:
                        self._bot.send_document(
                            job.chat_id, document,
                            reply_to_message_id=job.target_message_id,
                            visible_file_name=f"{base} — {p.index:02d}. {p.title}.md",
                        )
                except ApiTelegramException as exc:
                    logger.error("Не удалось отправить главу %d: %s", p.index, exc)
                finally:
                    path.unlink(missing_ok=True)

        # Авто-озвучка: большие книги тоже — частями по главам, единый файл
        # через Telethon-загрузчик (если настроен), иначе частями ботом
        if job.voice_it:
            self._voice_text(job, translated.strip())
        else:
            self._update_status(job, STATUS_DONE, force=True)
        logger.info("Перевод завершён за %.1f с", time.monotonic() - started)

    def _process_voice(self, job: VoiceJob) -> None:
        logger.info("Озвучка: chat=%s (%s)", job.chat_id, job.requester)
        try:
            text = job.text
            if job.file_id:
                try:
                    text = self._extract_document_text(job)
                except TelegramDownloadError as exc:
                    logger.error("Ошибка скачивания документа: %s", exc)
                    self._fail(job, MSG_DOWNLOAD_ERROR)
                    return
                except ValueError as exc:
                    logger.error("Не удалось прочитать документ: %s", exc)
                    self._fail(job, MSG_TRANSLATE_BAD_DOC)
                    return
            if not text or not text.strip():
                self._fail(job, MSG_VOICE_EMPTY)
                return
            self._voice_text(job, text)
        finally:
            self._dedup.release_done(job.dedup_key)

    def _voice_text(self, job, text: str) -> None:
        """Озвучивает русский текст и отправляет аудио (общее для translate/voice).

        Длинные документы режутся на части (MAX_TTS_CHARS) — Telegram не примет
        аудиофайл больше 50 МБ, поэтому книга приходит серией частей по мере
        готовности.
        """
        if self._tts is None or not self._tts.available():
            self._fail(job, MSG_TTS_UNAVAILABLE)
            return
        from scripts.tts_prepare import prepare as prepare_tts  # переиспользуем развертку
        from src.docsplit import DocPart, split_into_parts

        prepared = prepare_tts(text)
        block_limit = max(5000, self._settings.max_tts_chars)
        if len(prepared) <= block_limit:
            parts = [DocPart(1, "", prepared)]
        else:
            # Авторазбиение: по главам, сверхбольшие главы — на блоки
            parts = list(split_into_parts(prepared, part_chars=block_limit))
        total = len(parts)
        voice_name = getattr(job, "voice_name", None)
        as_voice_note = getattr(job, "as_voice_note", False)
        if total > 1:
            self._update_status(
                job,
                f"📖 Документ большой: {total} частей по главам (придут по мере готовности)",
            )

        # Один файл удобнее слушать/скачивать. Бот ограничен 50 МБ облачным
        # Bot API, но аккаунт-загрузчик (Telethon) отправляет до 2 ГБ —
        # поэтому большие документы тоже собираем в один файл, если
        # загрузчик настроен (scripts/telethon_login.py).
        MERGE_CHARS_LIMIT = 100_000
        uploader_ready = (
            self._big_uploader is not None and self._big_uploader.available
        )
        merge_mode = 1 < total and (
            len(prepared) <= MERGE_CHARS_LIMIT or uploader_ready
        )
        merged_parts: list[Path] = []
        merge_dir = Path(tempfile.mkdtemp(prefix="merge_", dir=str(self._settings.temp_dir)))
        if merge_mode:
            self._update_status(job, f"🎧 Соберу в один файл ({total} глав)", force=True)

        for index, part in enumerate(parts, start=1):
            block = part.text
            name_hint = f"«{part.title}»" if part.title and total > 1 else ""
            part_label = f"часть {index}/{total}" if total > 1 else ""
            with tempfile.TemporaryDirectory(prefix="tts_", dir=str(self._settings.temp_dir)) as tmp:
                txt = Path(tmp) / "text.txt"
                mp3 = Path(tmp) / "audio.mp3"
                txt.write_text(block, encoding="utf-8")
                label = f", голос: {voice_name}" if voice_name else ""
                self._update_status(
                    job, f"🔊 Озвучиваю{label}{', ' + part_label if part_label else ''}…", force=True
                )

                def on_tts_progress(part: str) -> None:
                    suffix = f", {part_label}" if part_label else ""
                    percent = ""
                    if "/" in part:  # «17/520» -> «17/520 · 3%»
                        try:
                            done, total = part.split("/", 1)
                            if total.isdigit() and int(total) > 0:
                                percent = f" · {int(done) * 100 // int(total)}%"
                        except Exception:
                            pass
                    self._update_status(
                        job, f"🔊 Озвучиваю{label}{suffix}, фрагмент {part}{percent}…"
                    )

                try:
                    self._tts.synthesize_to_mp3(
                        txt, mp3, voice_name=voice_name, on_progress=on_tts_progress
                    )
                except TtsError as exc:
                    logger.error("Ошибка TTS (часть %d/%d): %s", index, total, exc)
                    self._fail(job, MSG_TTS_FAILED + (f" (после части {index - 1})" if index > 1 else ""))
                    return
                if merge_mode:
                    # копим части для склейки в один файл
                    merged_parts.append(mp3)
                    # mp3 в tmp удалится при выходе из контекста — переносим в общий каталог
                    keep = merge_dir / f"part_{index:02d}.mp3"
                    keep.write_bytes(mp3.read_bytes())
                    merged_parts[-1] = keep
                    continue
                send_file = mp3
                if as_voice_note:
                    # Голосовое сообщение: Telegram требует OGG/Opus
                    ogg = Path(tmp) / "voice.ogg"
                    try:
                        self._audio.convert_to_voice_ogg(mp3, ogg)
                        send_file = ogg
                    except FFmpegError as exc:
                        logger.warning("OGG-конвертация не удалась (%s), шлю аудио", exc)
                caption = "🎧 Аудиоверсия" if total == 1 else (
                    f"🎧 {name_hint}, часть {index}/{total}" if name_hint else f"🎧 Аудиоверсия, часть {index}/{total}"
                )
                try:
                    if send_file.suffix == ".ogg":
                        with open(send_file, "rb") as voice:
                            self._bot.send_voice(
                                job.chat_id, voice, reply_to_message_id=job.target_message_id
                            )
                    else:
                        with open(send_file, "rb") as audio:
                            self._bot.send_audio(
                                job.chat_id, audio, reply_to_message_id=job.target_message_id,
                                caption=caption,
                            )
                except ApiTelegramException as exc:
                    if "to be replied" in str(exc):
                        # исходное сообщение удалено — шлём без привязки
                        try:
                            if send_file.suffix == ".ogg":
                                with open(send_file, "rb") as voice:
                                    self._bot.send_voice(job.chat_id, voice)
                            else:
                                with open(send_file, "rb") as audio:
                                    self._bot.send_audio(job.chat_id, audio, caption=caption)
                            continue
                        except ApiTelegramException as exc2:
                            exc = exc2
                    logger.error("Не удалось отправить аудио (часть %d): %s", index, exc)
                    return

        if merge_mode and merged_parts:
            self._update_status(job, f"🔗 Склеиваю {len(merged_parts)} частей в один файл…", force=True)
            final_mp3 = merge_dir / "merged.mp3"
            try:
                self._audio.concat_audio(sorted(merged_parts), final_mp3)
            except FFmpegError as exc:
                logger.error("Склейка не удалась: %s", exc)
                self._fail(job, MSG_TTS_FAILED)
                import shutil

                shutil.rmtree(merge_dir, ignore_errors=True)
                return
            caption = f"🎧 Аудиоверсия целиком ({total} глав)"
            sent = False
            if final_mp3.stat().st_size <= 45 * 1024 * 1024:
                try:
                    with open(final_mp3, "rb") as audio:
                        self._bot.send_audio(
                            job.chat_id, audio, reply_to_message_id=job.target_message_id,
                            caption=caption,
                        )
                    sent = True
                except ApiTelegramException as exc:
                    logger.warning("Отправка ботом не удалась: %s", exc)
            if not sent and uploader_ready:
                self._update_status(job, "📤 Загружаю большой файл (до пары минут)…", force=True)
                sent = self._big_uploader.send_file(job.chat_id, final_mp3, caption)
            if not sent:
                # Фолбэк: доставим частями, как раньше
                logger.warning("Единый файл не отправился — перехожу на части")
                for index, part_path in enumerate(sorted(merged_parts), start=1):
                    try:
                        with open(part_path, "rb") as audio:
                            self._bot.send_audio(
                                job.chat_id, audio,
                                caption=f"🎧 Аудиоверсия, часть {index}/{total}",
                            )
                    except ApiTelegramException as exc:
                        logger.error("Часть %d не отправилась: %s", index, exc)
        import shutil

        shutil.rmtree(merge_dir, ignore_errors=True)
        self._update_status(job, STATUS_DONE, force=True)

    def _extract_document_text(self, job: TranslateJob) -> str:
        """Скачивает документ (PDF/TXT) и извлекает текст."""
        downloaded = self._download_telegram_file(job.file_id)
        name = (job.file_name or "doc").lower()
        if name.endswith(".pdf") or downloaded.extension == ".pdf":
            if PdfReader is None:
                raise ValueError("pypdf не установлен в venv бота")
            reader = PdfReader(io.BytesIO(downloaded.data))
            pages = [(page.extract_text() or "") for page in reader.pages]
            return "\n".join(pages)
        # TXT и прочий plain text
        for encoding in ("utf-8", "cp1252", "utf-16"):
            try:
                return downloaded.data.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise ValueError(f"Не удалось распознать кодировку документа {job.file_name}")

    def _send_text_as_document(self, job, text: str) -> None:
        base = (job.file_name or "translation").rsplit(".", 1)[0]
        with tempfile.NamedTemporaryFile(
            prefix="translation_", suffix=".md", delete=False, dir=str(self._settings.temp_dir),
            mode="w", encoding="utf-8",
        ) as handle:
            handle.write(text)
            path = Path(handle.name)
        try:
            with open(path, "rb") as document:
                self._bot.send_document(
                    job.chat_id, document, reply_to_message_id=job.target_message_id,
                    visible_file_name=f"{base}.ru.md",
                )
        except ApiTelegramException as exc:
            logger.error("Не удалось отправить документ: %s", exc)
        finally:
            path.unlink(missing_ok=True)

    def _process(self, job: TranscribeJob) -> None:
        started = time.monotonic()
        logger.info(
            "Обработка: chat=%s target=%s (%s)", job.chat_id, job.target_message_id, job.requester
        )
        success = False
        try:
            result = self._transcription.transcribe_telegram_file(
                job.source,
                self._download_telegram_file,
                on_stage=self._stage_updater(job),
            )
            success = True
        except AudioTooLargeError as exc:
            logger.warning("Файл слишком велик: %s", exc)
            self._fail(job, MSG_TOO_BIG.format(limit_mb=exc.limit_mb))
        except AudioTooLongError as exc:
            logger.warning("Аудио слишком длинное: %s", exc)
            self._fail(
                job,
                MSG_TOO_LONG.format(
                    actual=format_duration(exc.actual_sec),
                    limit=format_duration(self._settings.max_audio_duration_sec),
                ),
            )
        except TelegramDownloadError as exc:
            logger.error("Ошибка скачивания: %s", exc)
            self._fail(job, MSG_DOWNLOAD_ERROR)
        except FFmpegError as exc:
            logger.error("Ошибка FFmpeg: %s", exc)
            self._fail(job, MSG_FFMPEG_ERROR)
        except Exception as exc:
            logger.exception("Ошибка распознавания: %s", exc)
            self._fail(job, MSG_STT_ERROR)
        else:
            sent = self._send_result(job.chat_id, job.target_message_id, self._format_result(result))
            self._update_status(job, STATUS_DONE if sent else "⚠️ Не удалось отправить ответ", force=True)
            logger.info(
                "Завершено за %.1f с: chat=%s target=%s",
                time.monotonic() - started, job.chat_id, job.target_message_id,
            )
        finally:
            if success:
                self._dedup.release_done(job.dedup_key)
            else:
                self._dedup.release_failed(job.dedup_key)

    def _download_telegram_file(self, file_id: str) -> DownloadedAudio:
        try:
            file_info = self._bot.get_file(file_id)
            data = self._bot.download_file(file_info.file_path)
        except ApiTelegramException as exc:
            raise TelegramDownloadError(f"Telegram API: {exc}") from exc
        extension = Path(file_info.file_path).suffix or ".ogg"
        return DownloadedAudio(data=data, extension=extension)

    def _download_mtproto_voice(self, chat_id: int) -> Callable[[str], DownloadedAudio]:
        """Downloader голосовых, выгруженных Telethon (file_id = 'mtproto:<msg>')."""
        def download(pseudo_file_id: str) -> DownloadedAudio:
            msg_id = int(pseudo_file_id.split(":", 1)[1])
            data, extension = self._history_fetcher.download_voice(chat_id, msg_id)
            return DownloadedAudio(data=data, extension=extension)

        return download

    def _download_photo(self, file_id: str, chat_id: int) -> bytes:
        """Картинка для vision-модели: Bot API file_id или 'mtphoto:<msg>'."""
        if file_id.startswith("mtphoto:") and self._history_fetcher is not None:
            msg_id = int(file_id.split(":", 1)[1])
            data, _ = self._history_fetcher.download_media(chat_id, msg_id)
            return data
        downloaded = self._download_telegram_file(file_id)
        return downloaded.data

    def _stage_updater(self, job: TranscribeJob) -> Callable[[str], None]:
        def on_stage(stage: str) -> None:
            text = STATUS_STAGES.get(stage)
            if text:
                self._update_status(job, text)

        return on_stage

    # ------------------------------------------------------------------
    # Отправка сообщений
    # ------------------------------------------------------------------

    def _update_status(self, job: TranscribeJob, text: str, force: bool = False) -> None:
        if job.status_message_id is None:
            return
        # Длинная озвучка шлёт сотни правок «фрагмент k/N» — Telegram отвечает
        # 429 и прогресс замирает. Ограничиваем частоту (кроме финальных статусов).
        if not force:
            last = self._status_last.get(job)
            if last is not None and time.monotonic() - last < STATUS_EDIT_MIN_INTERVAL:
                return
        self._status_last[job] = time.monotonic()
        try:
            self._bot.edit_message_text(
                text, chat_id=job.chat_id, message_id=job.status_message_id
            )
        except Exception as exc:
            # Статус — не критично: ни права в канале, ни мигнувший прокси
            # (SSL timeout от v2ray — не ApiTelegramException) не должны
            # ронять обработку задачи
            logger.debug("Не удалось обновить статус: %s", exc)

    def _fail(self, job: TranscribeJob, text: str) -> None:
        if job.status_message_id is not None:
            try:
                self._bot.edit_message_text(
                    text, chat_id=job.chat_id, message_id=job.status_message_id
                )
                return
            except Exception:
                pass
        try:
            self._safe_send(job.chat_id, text, reply_to=job.target_message_id)
        except Exception:
            logger.warning("Не удалось доставить сообщение об ошибке", exc_info=True)

    def _send_result(self, chat_id: int, reply_to: Optional[int], text: str) -> bool:
        """Отправляет результат ответом на исходное сообщение (с разбиением).

        Сетевые сбои (мигнувший прокси) — не приговор: до 3 попыток на часть."""
        all_sent = True
        chunks = split_message(text)
        for index, chunk in enumerate(chunks):
            reply_id: Optional[int] = reply_to if index == 0 else None
            sent = False
            for attempt in range(3):
                try:
                    self._bot.send_message(chat_id, chunk, reply_to_message_id=reply_id)
                    sent = True
                    break
                except ApiTelegramException as exc:
                    logger.warning(
                        "Не удалось отправить часть %d/%d (reply=%s): %s",
                        index + 1, len(chunks), reply_id, exc,
                    )
                    if reply_id is not None and "to be replied" in str(exc):
                        reply_id = None  # исходник удалён — шлём без привязки
                        continue
                    break  # API-ошибка — ретраи не помогут
                except Exception as exc:
                    # Прокси мигнул (SSL timeout и т.п.) — ждём и пробуем снова
                    logger.warning("Сетевой сбой отправки (попытка %d): %s", attempt + 1, exc)
                    time.sleep(5)
            if sent:
                continue
            if reply_id is not None:
                # Исходное сообщение могли удалить — пробуем без ответа на него
                try:
                    self._bot.send_message(chat_id, chunk)
                    continue
                except Exception as exc:
                    logger.error("Повторная отправка без reply не удалась: %s", exc)
            all_sent = False
        return all_sent

    def _safe_send(self, chat_id: int, text: str, reply_to: Optional[int] = None) -> None:
        try:
            self._bot.send_message(chat_id, text, reply_to_message_id=reply_to)
        except ApiTelegramException as exc:
            if reply_to is not None and "to be replied" in str(exc):
                # исходное сообщение удалено — отвечаем без привязки
                try:
                    self._bot.send_message(chat_id, text)
                    return
                except ApiTelegramException as exc2:
                    exc = exc2
            logger.error("Не удалось отправить сообщение в chat=%s: %s", chat_id, exc)

    def _format_result(self, result: TranscriptionResult) -> str:
        duration = format_duration(result.duration)
        header = f"{RESULT_HEADER} ({duration}):" if duration != "—" else f"{RESULT_HEADER}:"
        body = (result.text or "").strip() or RESULT_EMPTY
        return f"{header}\n\n{body}"

    def _help_text(self) -> str:
        # Юзернейм бота у каждого свой — в текст меню подставляется настоящий
        username = self._bot_username()
        return MSG_HELP.format(
            size_mb=self._settings.max_file_size_mb,
            minutes=round(self._settings.max_audio_duration_sec / 60),
            bot=username if isinstance(username, str) and username else "имя_бота",
        )

    # ------------------------------------------------------------------
    # Жизненный цикл
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Запускает воркеры и long polling (блокирующий вызов)."""
        self._start_workers()
        logger.info("Запуск long polling…")
        self._bot.infinity_polling(timeout=25, long_polling_timeout=30, skip_pending=False)

    def shutdown(self) -> None:
        """Корректная остановка: завершение текущих задач, остановка воркеров."""
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        logger.info("Остановка: завершаю воркеры…")
        for thread in self._workers:
            thread.join(timeout=20)
        dropped = self._queue.qsize()
        if dropped:
            logger.warning("Задач, оставшихся без обработки: %d", dropped)
        logger.info("Бот остановлен")
