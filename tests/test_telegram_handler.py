"""Тесты Telegram-логики: команды, авторизация, ошибки, дедупликация, форматирование.

Telegram API полностью мокируется (MagicMock бота) — реальный токен не нужен.
"""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from src.audio_processor import AudioTooLongError, FFmpegConvertError
from src.model_manager import TranscriptionError, TranscriptionResult
from src.security import AccessControl, MessageDeduplicator
from src.telegram_handler import (
    BotApplication,
    ESKA_SYSTEM,
    _eska_repeat_ratio,
    extract_audio_source,
    format_duration,
    load_persona,
    split_message,
    user_label,
)
from src.transcription import TelegramAudioSource, TelegramDownloadError
from tests.conftest import CHANNEL_ID, USER_ID
from tests.fakes import FakeChat, FakeFile, FakeMessage, FakeUser

MB = 1024 * 1024


def make_app(settings, service=None, translator=None, tts=None, audio=None):
    bot = MagicMock()
    bot.send_message.return_value = MagicMock(message_id=999)
    access = AccessControl(settings.allowed_user_ids, settings.allowed_chat_ids)
    dedup = MessageDeduplicator(ttl_seconds=3600)
    app = BotApplication(
        settings=settings,
        access=access,
        dedup=dedup,
        transcription=service if service is not None else MagicMock(),
        bot=bot,
        translator=translator,
        tts=tts,
        audio=audio,
    )
    return app, bot


def voice_reply(
    text="/transcribe",
    *,
    chat_id=CHANNEL_ID,
    chat_type="channel",
    user=USER_ID,  # None — анонимный админ канала
    file_size=2048,
    duration=5,
    target_id=5,
):
    voice = FakeMessage(
        message_id=target_id,
        chat=FakeChat(id=chat_id, type=chat_type),
        from_user=None,
        voice=FakeFile(file_id="VOICE_FID", file_size=file_size, duration=duration),
    )
    command = FakeMessage(
        message_id=10,
        chat=FakeChat(id=chat_id, type=chat_type),
        from_user=FakeUser(id=user) if user is not None else None,
        text=text,
        reply_to_message=voice,
    )
    return command


def outgoing_texts(bot):
    """Все тексты, отправленные ботом (send_message + edit_message_text)."""
    texts = []
    for call in bot.send_message.call_args_list:
        texts.append(call.args[1] if len(call.args) > 1 else call.kwargs.get("text"))
    for call in bot.edit_message_text.call_args_list:
        texts.append(call.args[0] if call.args else call.kwargs.get("text"))
    return [t for t in texts if t]


class TestHandlerRegistration:
    def test_transcribe_registered_for_message_and_channel_post(self, settings):
        """Канал присылает channel_post, а не message — нужен ОБА обработчика."""
        _, bot = make_app(settings)
        assert bot.channel_post_handler.called, "нет обработчика channel_post"
        assert bot.message_handler.call_count >= 3  # start/help, transcribe, direct audio

    def test_is_transcribe_command_variants(self):
        for text in ("/transcribe", "/transcribe@my_bot", "/TRANSCRIBE", "/transcribe extra"):
            assert BotApplication._is_transcribe_command(FakeMessage(text=text)) is True
        for text in ("/start", "transcribe", "/tran", None):
            fake = FakeMessage(text=text)
            if text is None:
                fake.text = None
            assert BotApplication._is_transcribe_command(fake) is False


class TestTranscribeCommand:
    def test_reply_to_voice_enqueues_and_replies_to_original(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult(
            text="Сегодня мы обсудим результаты проекта", language="ru", duration=5.0
        )
        app, bot = make_app(settings, service)

        app._on_transcribe(voice_reply())
        assert app._queue.qsize() == 1
        job = app._queue.get_nowait()
        app._process(job)

        # Результат отправлен именно ответом на исходное сообщение (message_id=5)
        result_calls = [
            c for c in bot.send_message.call_args_list
            if "результаты проекта" in (c.args[1] if len(c.args) > 1 else "")
        ]
        assert result_calls, "расшифровка не отправлена"
        assert result_calls[0].kwargs.get("reply_to_message_id") == 5

    def test_channel_post_from_anonymous_admin_processed(self, settings):
        """Ответ админа в канале: from_user отсутствует, авторизация по allowlist канала."""
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("текст", None, 1.0)
        app, _ = make_app(settings, service)
        app._on_transcribe(voice_reply(user=None, chat_type="channel"))
        assert app._queue.qsize() == 1

    def test_no_reply_to_message_sends_instruction(self, settings):
        app, bot = make_app(settings)
        command = FakeMessage(
            message_id=10,
            chat=FakeChat(id=CHANNEL_ID, type="channel"),
            from_user=None,
            text="/transcribe",
            reply_to_message=None,
        )
        app._on_transcribe(command)
        assert app._queue.qsize() == 0
        texts = outgoing_texts(bot)
        assert any("reply" in t or "ответ" in t.lower() for t in texts)

    def test_reply_to_plain_text_sends_instruction(self, settings):
        app, bot = make_app(settings)
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="channel"),
            from_user=None, text="просто текст",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="channel"),
            from_user=None, text="/transcribe", reply_to_message=target,
        )
        app._on_transcribe(command)
        assert app._queue.qsize() == 0
        assert any("нет аудио" in t for t in outgoing_texts(bot))

    def test_wrong_chat_id_ignored_silently(self, settings):
        app, bot = make_app(settings)
        app._on_transcribe(voice_reply(chat_id=-100999))
        assert app._queue.qsize() == 0
        assert outgoing_texts(bot) == []  # посторонним не отвечаем

    def test_wrong_user_id_in_group_ignored(self, settings):
        app, bot = make_app(settings)
        app._on_transcribe(voice_reply(chat_type="supergroup", user=999))
        assert app._queue.qsize() == 0
        assert outgoing_texts(bot) == []

    def test_too_big_file_rejected_before_download(self, settings):
        app, bot = make_app(settings)
        app._on_transcribe(voice_reply(file_size=25 * MB))
        assert app._queue.qsize() == 0
        assert any("МБ" in t for t in outgoing_texts(bot))

    def test_too_long_duration_rejected_before_download(self, settings):
        app, bot = make_app(settings)
        app._on_transcribe(voice_reply(duration=3600))
        assert app._queue.qsize() == 0
        assert any("лимит" in t for t in outgoing_texts(bot))

    def test_status_message_sent_and_updated(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("ok", None, 1.0)
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())
        job = app._queue.get_nowait()
        app._process(job)
        sent = [c for c in bot.send_message.call_args_list if "Обрабатываю" in c.args[1]]
        assert sent, "статусное сообщение не отправлено"
        edits = [c for c in bot.edit_message_text.call_args_list if "Готово" in c.args[0]]
        assert edits, "финальный статус не выставлен"


class TestProcessingErrors:
    def _process_with(self, settings, service):
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())
        job = app._queue.get_nowait()
        app._process(job)
        return app, bot

    def test_download_error_reports_to_user(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.side_effect = TelegramDownloadError("timeout")
        _, bot = self._process_with(settings, service)
        assert any("скачать" in t for t in outgoing_texts(bot))

    def test_ffmpeg_error_reports_to_user(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.side_effect = FFmpegConvertError("exit 1")
        _, bot = self._process_with(settings, service)
        assert any("FFmpeg" in t for t in outgoing_texts(bot))

    def test_transcription_error_reports_to_user(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.side_effect = TranscriptionError("kaboom")
        _, bot = self._process_with(settings, service)
        assert any("распознавания" in t for t in outgoing_texts(bot))

    def test_duration_limit_error_reports_actual_and_limit(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.side_effect = AudioTooLongError(1200, 600)
        _, bot = self._process_with(settings, service)
        texts = outgoing_texts(bot)
        assert any("20:00" in t and "10:00" in t for t in texts)

    def test_error_releases_dedup_for_retry(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.side_effect = FFmpegConvertError("exit 1")
        app, _ = self._process_with(settings, service)
        # После ошибки сообщение можно обработать повторно
        app._on_transcribe(voice_reply())
        assert app._queue.qsize() == 1


class TestDedup:
    def test_double_command_processes_once(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("t", None, 1.0)
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())
        app._on_transcribe(voice_reply())  # повторная команда
        assert app._queue.qsize() == 1
        assert any("уже" in t.lower() for t in outgoing_texts(bot))

    def test_success_marks_message_done(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("t", None, 1.0)
        app, _ = make_app(settings, service)
        app._on_transcribe(voice_reply())
        app._process(app._queue.get_nowait())
        app._on_transcribe(voice_reply())  # после успеха повтор отклоняется
        assert app._queue.qsize() == 0


class TestDirectAudioFallback:
    def test_private_voice_transcribed_without_command(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("личное аудио", None, 2.0)
        app, bot = make_app(settings, service)
        message = FakeMessage(
            message_id=77,
            chat=FakeChat(id=USER_ID, type="private"),
            from_user=FakeUser(id=USER_ID),
            voice=FakeFile(file_id="P2P", file_size=1000, duration=2),
            content_type="voice",
        )
        app._on_direct_audio(message)
        assert app._queue.qsize() == 1
        app._process(app._queue.get_nowait())
        result_calls = [
            c for c in bot.send_message.call_args_list
            if "личное аудио" in (c.args[1] if len(c.args) > 1 else "")
        ]
        assert result_calls
        assert result_calls[0].kwargs.get("reply_to_message_id") == 77

    def test_stranger_private_voice_ignored(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            chat=FakeChat(id=999, type="private"),
            from_user=FakeUser(id=999),
            voice=FakeFile(),
            content_type="voice",
        )
        app._on_direct_audio(message)
        assert app._queue.qsize() == 0
        assert outgoing_texts(bot) == []


class TestLongTranscriptions:
    def test_long_text_split_into_chunks(self, settings):
        service = MagicMock()
        long_text = "слово " * 2000  # ~12 000 символов
        service.transcribe_telegram_file.return_value = TranscriptionResult(long_text, None, 600.0)
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())
        app._process(app._queue.get_nowait())
        chunks = [c for c in bot.send_message.call_args_list if "слово" in c.args[1]]
        assert len(chunks) >= 3
        assert all(len(c.args[1]) <= 4000 for c in chunks)
        # Ответом на исходное — только первая часть
        assert chunks[0].kwargs.get("reply_to_message_id") == 5
        assert chunks[1].kwargs.get("reply_to_message_id") is None

    def test_empty_result_reports_no_speech(self, settings):
        service = MagicMock()
        service.transcribe_telegram_file.return_value = TranscriptionResult("", None, 5.0)
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())
        app._process(app._queue.get_nowait())
        assert any("речь не распознана" in t for t in outgoing_texts(bot))


class TestHelpers:
    def test_load_persona_from_file(self, tmp_path):
        f = tmp_path / "p.md"
        f.write_text("Ты — тестовая персона.", encoding="utf-8")
        assert load_persona(f) == "Ты — тестовая персона."

    def test_load_persona_missing_or_empty_falls_back(self, tmp_path):
        assert load_persona(tmp_path / "nope.md") is None
        assert load_persona("") is None
        (tmp_path / "empty.md").write_text("   \n", encoding="utf-8")
        assert load_persona(tmp_path / "empty.md") is None

    def test_app_uses_persona_file(self, settings, tmp_path):
        f = tmp_path / "eska_test.md"
        f.write_text("Ты — Пёрсона Тест.", encoding="utf-8")
        app, _bot = make_app(replace(settings, eska_persona=str(f)))
        assert app._eska_system == "Ты — Пёрсона Тест."

    def test_app_defaults_to_builtin_persona(self, settings):
        app, _bot = make_app(settings)  # eska_persona="" в фикстуре
        assert app._eska_system == ESKA_SYSTEM

    def test_eska_repeat_ratio_flags_near_duplicate(self):
        """Сценарий из чата: Еска повторила свой прошлый ответ почти дословно."""
        prev = ("Нужно покопаться в форумах и мануалах по низкоуровневому "
                "программированию. Поищи информацию о хуках, работе с WinAPI напрямую.")
        again = ("Нужно покопаться в форумах и мануалах по низкоуровневому "
                 "программированию.\nПоищите в сети информацию о хуках, "
                 "работе с WinAPI напрямую, а не через стандартные библиотеки.")
        assert _eska_repeat_ratio(again, prev) >= 0.75

    def test_eska_repeat_ratio_passes_fresh_answer(self):
        prev = "Нужно покопаться в форумах и мануалах по низкоуровневому программированию."
        fresh = "Подтверждаю, Аркаша: близы — говно на палке, и их античит такая же паранойя."
        assert _eska_repeat_ratio(fresh, prev) < 0.75

    def test_eska_repeat_ratio_empty_is_safe(self):
        assert _eska_repeat_ratio("", "ответ") == 0.0
        assert _eska_repeat_ratio("ответ", "") == 0.0
        assert _eska_repeat_ratio("", "") == 0.0

    def test_extract_audio_source_variants(self):
        voice = FakeMessage(voice=FakeFile(file_id="V"))
        assert extract_audio_source(voice).kind == "voice"

        audio = FakeMessage(audio=FakeFile(file_id="A"), voice=None)
        assert extract_audio_source(audio).kind == "audio"

        audio_doc = FakeMessage(document=FakeFile(file_id="D", mime_type="audio/mpeg"))
        assert extract_audio_source(audio_doc).kind == "document"

        other_doc = FakeMessage(document=FakeFile(file_id="D", mime_type="application/pdf"))
        assert extract_audio_source(other_doc) is None

        plain = FakeMessage(text="привет")
        assert extract_audio_source(plain) is None

    def test_format_duration(self):
        assert format_duration(None) == "—"
        assert format_duration(0) == "—"
        assert format_duration(65.4) == "1:05"
        assert format_duration(3671) == "1:01:11"

    def test_split_message(self):
        assert split_message("короткий текст") == ["короткий текст"]
        text = "аб " * 3000
        chunks = split_message(text)
        assert all(len(c) <= 4000 for c in chunks)
        assert "".join(chunks).replace(" ", "") == text.replace(" ", "").replace("\n", "")

    def test_user_label(self):
        assert user_label(FakeMessage(from_user=FakeUser(id=5))) == "user:5"
        channel_msg = FakeMessage(from_user=None, chat=FakeChat(id=-100123))
        assert user_label(channel_msg) == "channel:-100123"

    def test_start_help_replies_with_instructions(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            chat=FakeChat(id=USER_ID, type="private"), from_user=FakeUser(id=USER_ID), text="/start"
        )
        app._on_start_help(message)
        assert any("transcribe" in t for t in outgoing_texts(bot))

    def test_help_mentions_the_bot_own_username(self, settings):
        """В меню — настоящий юзернейм бота, а не захардкоженный."""
        app, bot = make_app(settings)
        bot.get_me.return_value = MagicMock(username="My_Bot")
        app._on_start_help(FakeMessage(
            chat=FakeChat(id=USER_ID, type="private"), from_user=FakeUser(id=USER_ID), text="/help"
        ))
        texts = outgoing_texts(bot)
        assert any("@my_bot <вопрос>" in t for t in texts)
        assert not any("{" in t for t in texts), "незаполненный шаблон в меню"

    def test_help_survives_unknown_username(self, settings):
        """Юзернейм не добылся (сеть) — меню всё равно уходит, с заглушкой."""
        app, bot = make_app(settings)
        app._cached_bot_username = ""
        app._on_start_help(FakeMessage(
            chat=FakeChat(id=USER_ID, type="private"), from_user=FakeUser(id=USER_ID), text="/start"
        ))
        assert any("@имя_бота <вопрос>" in t for t in outgoing_texts(bot))


class TestWorkerQueue:
    def test_queue_full_rejects_politely(self, settings):
        """Очередь переполнена — бот вежливо отказывает, дедуп снимается."""
        object.__setattr__(settings, "queue_max_size", 1)
        service = MagicMock()
        app, bot = make_app(settings, service)
        app._on_transcribe(voice_reply())          # занимает единственное место
        # Вторая команда — на ДРУГОЕ сообщение (иначе сработал бы дедуп)
        app._on_transcribe(voice_reply(target_id=6))
        assert app._queue.qsize() == 1
        assert any("переполнена" in t for t in outgoing_texts(bot))

    def test_shutdown_is_idempotent(self, settings):
        app, _ = make_app(settings)
        app.shutdown()
        app.shutdown()  # не должно падать
