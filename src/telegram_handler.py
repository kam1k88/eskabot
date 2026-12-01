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

import logging
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import telebot
from telebot.apihelper import ApiTelegramException

from config import Settings
from src.audio_processor import AudioTooLargeError, AudioTooLongError, FFmpegError
from src.model_manager import TranscriptionResult
from src.security import AccessControl, MessageDeduplicator
from src.transcription import (
    DownloadedAudio,
    TelegramAudioSource,
    TelegramDownloadError,
    TranscriptionService,
)

logger = logging.getLogger(__name__)

MSG_HELP = (
    "Я локальный распознаватель голосовых сообщений — весь инференс идёт на "
    "этом компьютере, без облачных сервисов.\n\n"
    "Как использовать:\n"
    "1. Ответьте (reply) на голосовое сообщение или аудиофайл командой "
    "/transcribe\n"
    "2. Дождитесь ответа с расшифровкой\n\n"
    "Поддерживаются: голосовые OGG/Opus, MP3, WAV, M4A и аудиофайлы-документы "
    "до {size_mb} МБ и длительностью до {minutes} мин.\n\n"
    "Также можно просто отправить мне голосовое сообщение в личку — "
    "я расшифрую его без команды."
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

# Лимит Telegram на одно сообщение — 4096 символов; держим запас
SEND_CHUNK_LIMIT = 4000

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


@dataclass(frozen=True)
class TranscribeJob:
    """Задача в очереди: только метаданные, без аудио в памяти."""

    chat_id: int
    target_message_id: int
    status_message_id: Optional[int]
    source: TelegramAudioSource
    dedup_key: tuple[int, int]
    requester: str


class BotApplication:
    """Собирает TeleBot, обработчики и очередь задач распознавания."""

    def __init__(
        self,
        settings: Settings,
        access: AccessControl,
        dedup: MessageDeduplicator,
        transcription: TranscriptionService,
        bot: Optional[telebot.TeleBot] = None,
    ) -> None:
        self._settings = settings
        self._access = access
        self._dedup = dedup
        self._transcription = transcription
        self._bot = bot if bot is not None else telebot.TeleBot(settings.bot_token)
        self._queue: "queue.Queue[Optional[TranscribeJob]]" = queue.Queue(
            maxsize=settings.queue_max_size
        )
        self._workers: list[threading.Thread] = []
        self._stop_event = threading.Event()
        self._register_handlers()

    # ------------------------------------------------------------------
    # Регистрация обработчиков
    # ------------------------------------------------------------------

    def _register_handlers(self) -> None:
        bot = self._bot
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
        logger.info("Обработчики зарегистрированы (message + channel_post)")

    @staticmethod
    def _is_transcribe_command(message: object) -> bool:
        text = (getattr(message, "text", None) or "").strip()
        if not text.startswith("/"):
            return False
        head = text.split()[0].lower()  # '/transcribe' или '/transcribe@bot'
        return head.split("@")[0] == "/transcribe"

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

    def _send_status(self, chat_id: int, reply_to: int) -> Optional[int]:
        try:
            status = self._bot.send_message(
                chat_id, STATUS_STARTED, reply_to_message_id=reply_to
            )
            return getattr(status, "message_id", None)
        except ApiTelegramException as exc:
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
                self._process(job)
            except Exception:  # страховка: воркер не должен умирать
                logger.exception("Критическая ошибка воркера")
            finally:
                self._queue.task_done()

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
            self._update_status(job, STATUS_DONE if sent else "⚠️ Не удалось отправить ответ")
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

    def _stage_updater(self, job: TranscribeJob) -> Callable[[str], None]:
        def on_stage(stage: str) -> None:
            text = STATUS_STAGES.get(stage)
            if text:
                self._update_status(job, text)

        return on_stage

    # ------------------------------------------------------------------
    # Отправка сообщений
    # ------------------------------------------------------------------

    def _update_status(self, job: TranscribeJob, text: str) -> None:
        if job.status_message_id is None:
            return
        try:
            self._bot.edit_message_text(
                text, chat_id=job.chat_id, message_id=job.status_message_id
            )
        except ApiTelegramException as exc:
            # Например, нет права редактировать свои посты в канале — не критично
            logger.debug("Не удалось обновить статус: %s", exc)

    def _fail(self, job: TranscribeJob, text: str) -> None:
        if job.status_message_id is not None:
            try:
                self._bot.edit_message_text(
                    text, chat_id=job.chat_id, message_id=job.status_message_id
                )
                return
            except ApiTelegramException:
                pass
        self._safe_send(job.chat_id, text, reply_to=job.target_message_id)

    def _send_result(self, chat_id: int, reply_to: Optional[int], text: str) -> bool:
        """Отправляет расшифровку ответом на исходное сообщение (с разбиением)."""
        all_sent = True
        chunks = split_message(text)
        for index, chunk in enumerate(chunks):
            reply_id: Optional[int] = reply_to if index == 0 else None
            try:
                self._bot.send_message(chat_id, chunk, reply_to_message_id=reply_id)
                continue
            except ApiTelegramException as exc:
                logger.warning(
                    "Не удалось отправить часть %d/%d (reply=%s): %s",
                    index + 1, len(chunks), reply_id, exc,
                )
            if reply_id is not None:
                # Исходное сообщение могли удалить — пробуем без ответа на него
                try:
                    self._bot.send_message(chat_id, chunk)
                    continue
                except ApiTelegramException as exc:
                    logger.error("Повторная отправка без reply не удалась: %s", exc)
            all_sent = False
        return all_sent

    def _safe_send(self, chat_id: int, text: str, reply_to: Optional[int] = None) -> None:
        try:
            self._bot.send_message(chat_id, text, reply_to_message_id=reply_to)
        except ApiTelegramException as exc:
            logger.error("Не удалось отправить сообщение в chat=%s: %s", chat_id, exc)

    def _format_result(self, result: TranscriptionResult) -> str:
        duration = format_duration(result.duration)
        header = f"{RESULT_HEADER} ({duration}):" if duration != "—" else f"{RESULT_HEADER}:"
        body = (result.text or "").strip() or RESULT_EMPTY
        return f"{header}\n\n{body}"

    def _help_text(self) -> str:
        return MSG_HELP.format(
            size_mb=self._settings.max_file_size_mb,
            minutes=round(self._settings.max_audio_duration_sec / 60),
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
