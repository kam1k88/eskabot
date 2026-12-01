"""Тесты /translate, /setvoice и /voice (Ollama и TTS мокируются)."""
from __future__ import annotations

from unittest.mock import MagicMock

from src.telegram_handler import BotApplication, TranslateJob, VoiceJob
from src.transcription import DownloadedAudio
from tests.conftest import CHANNEL_ID, USER_ID
from tests.fakes import FakeChat, FakeFile, FakeMessage, FakeUser
from tests.test_telegram_handler import make_app, outgoing_texts, voice_reply


def make_translator_mock(text="Готовый перевод текста."):
    translator = MagicMock()
    translator.translate.return_value = text
    return translator


def make_tts_mock():
    tts = MagicMock()
    tts.available.return_value = True
    tts.has_custom_voice.return_value = False
    return tts


class TestTranslateCommand:
    def test_reply_to_english_text_enqueues_translate_job(self, settings):
        translator = make_translator_mock()
        app, bot = make_app(settings, translator=translator)
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="The attack surface is growing rapidly.",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/transcribe",
        )
        command.text = "/translate"
        command.reply_to_message = target
        app._on_translate(command)
        assert app._queue.qsize() == 1
        job = app._queue.get_nowait()
        assert isinstance(job, TranslateJob)
        assert job.text == "The attack surface is growing rapidly."

    def test_process_translate_sends_result_as_reply(self, settings):
        translator = make_translator_mock("Переведённый текст про риски.")
        app, bot = make_app(settings, translator=translator)
        job = TranslateJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=999,
            dedup_key=(CHANNEL_ID, 10), requester="user:1",
            text="Some english text", voice_it=False,
        )
        app._process_translate(job)
        translator.translate.assert_called_once()
        result_calls = [
            c for c in bot.send_message.call_args_list
            if "Переведённый текст" in (c.args[1] if len(c.args) > 1 else "")
        ]
        assert result_calls
        assert result_calls[0].kwargs.get("reply_to_message_id") == 5

    def test_long_translation_sent_as_document(self, settings):
        translator = make_translator_mock("Длинный перевод. " * 500)  # > 4000 знаков
        app, bot = make_app(settings, translator=translator)
        job = TranslateJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=999,
            dedup_key=(CHANNEL_ID, 11), requester="user:1",
            text="Long english text", voice_it=False,
        )
        app._process_translate(job)
        assert bot.send_document.called

    def test_translate_error_reports_llm_down(self, settings):
        from src.llm import TranslationError

        translator = make_translator_mock()
        translator.translate.side_effect = TranslationError("Ollama недоступна")
        app, bot = make_app(settings, translator=translator)
        job = TranslateJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=999,
            dedup_key=(CHANNEL_ID, 12), requester="user:1", text="text",
        )
        app._process_translate(job)
        assert any("Ollama" in t for t in outgoing_texts(bot))

    def test_translate_inline_payload(self, settings):
        translator = make_translator_mock()
        app, bot = make_app(settings, translator=translator)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID),
            text="/translate The risk is systemic.",
        )
        app._on_translate(command)
        job = app._queue.get_nowait()
        assert job.text == "The risk is systemic."

    def test_translate_without_source_shows_usage(self, settings):
        app, bot = make_app(settings, translator=make_translator_mock())
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/translate",
        )
        app._on_translate(command)
        assert app._queue.qsize() == 0
        assert any("/translate" in t for t in outgoing_texts(bot))

    def test_translate_document_job_downloads_and_extracts(self, settings):
        translator = make_translator_mock()
        app, bot = make_app(settings, translator=translator)
        bot.get_file.return_value = MagicMock(file_path="docs/file.txt")
        bot.download_file.return_value = "English text from file.".encode("utf-8")
        job = TranslateJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=None,
            dedup_key=(CHANNEL_ID, 13), requester="user:1",
            file_id="DOC1", file_name="chapter.txt",
        )
        app._process_translate(job)
        assert translator.translate.call_args.args[0] == "English text from file."


class TestSetVoice:
    def test_setvoice_saves_reference(self, settings, tmp_path):
        from pathlib import Path as P

        from src.audio_processor import AudioProcessor

        translator = make_translator_mock()
        tts = make_tts_mock()
        saved = {}
        tts.save_voice_reference.side_effect = lambda wav, name="default": saved.update(
            path=str(wav), data=P(wav).read_bytes(), name=name
        )
        audio = MagicMock(spec=AudioProcessor)
        audio.probe_duration.return_value = 15.0
        audio.convert_to_wav.side_effect = lambda src, dst: P(dst).write_bytes(b"RIFF16k")
        app, bot = make_app(settings, translator=translator, tts=tts, audio=audio)
        bot.get_file.return_value = MagicMock(file_path="voice/sample.ogg")
        bot.download_file.return_value = b"OGGDATA"
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID),
            voice=FakeFile(file_id="V1", duration=15), content_type="voice",
        )
        message.text = None
        message.caption = "/setvoice"
        app._on_setvoice(message)
        tts.save_voice_reference.assert_called_once()
        assert saved.get("data") == b"RIFF16k"
        assert any("сохранён" in t.lower() for t in outgoing_texts(bot))

    def test_writeid_saves_named_voice(self, settings):
        from pathlib import Path as P

        from src.audio_processor import AudioProcessor

        tts = make_tts_mock()
        saved = {}
        tts.save_voice_reference.side_effect = lambda wav, name="default": saved.update(
            name=name, data=P(wav).read_bytes()
        )
        audio = MagicMock(spec=AudioProcessor)
        audio.probe_duration.return_value = 15.0
        audio.convert_to_wav.side_effect = lambda src, dst: P(dst).write_bytes(b"WAV16K")
        app, bot = make_app(settings, tts=tts, audio=audio)
        bot.get_file.return_value = MagicMock(file_path="voice/doomeeg.ogg")
        bot.download_file.return_value = b"OGG"
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=222), voice=FakeFile(file_id="V2", duration=15),
            content_type="voice",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/writeid doomeeg",
            reply_to_message=target,
        )
        app._on_writeid(command)
        assert saved.get("name") == "doomeeg"
        assert saved.get("data") == b"WAV16K"
        assert any("doomeeg" in t for t in outgoing_texts(bot))

    def test_writeid_bad_name_rejected(self, settings):
        app, bot = make_app(settings, tts=make_tts_mock())
        command = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/writeid плохое имя!",
        )
        app._on_writeid(command)
        assert any("Имя голоса" in t for t in outgoing_texts(bot))

    def test_translate_with_voice_name(self, settings):
        translator = make_translator_mock("Перевод для озвучки.")
        tts = make_tts_mock()
        tts.has_voice.return_value = True
        app, bot = make_app(settings, translator=translator, tts=tts)
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="English source text.",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/translate doomeeg",
            reply_to_message=target,
        )
        app._on_translate(command)
        job = app._queue.get_nowait()
        assert job.voice_name == "doomeeg"
        assert job.text == "English source text."

    def test_setvoice_too_short_rejected(self, settings):
        from src.audio_processor import AudioProcessor

        tts = make_tts_mock()
        audio = MagicMock(spec=AudioProcessor)
        audio.probe_duration.return_value = 3.0  # слишком короткий сэмпл
        settings.temp_dir.mkdir(parents=True, exist_ok=True)
        app, bot = make_app(settings, tts=tts, audio=audio)
        bot.get_file.return_value = MagicMock(file_path="voice/s.ogg")
        bot.download_file.return_value = b"OGG"
        message = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID),
            voice=FakeFile(file_id="V1", duration=3), content_type="voice",
        )
        message.text = None
        message.caption = "/setvoice"
        app._on_setvoice(message)
        tts.save_voice_reference.assert_not_called()
        assert any("короче" in t for t in outgoing_texts(bot))

    def test_setvoice_without_voice_shows_usage(self, settings):
        app, bot = make_app(settings, tts=make_tts_mock())
        command = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/setvoice",
        )
        app._on_setvoice(command)
        assert any("/setvoice" in t for t in outgoing_texts(bot))


class TestVoiceCommand:
    def test_voice_replies_with_audio(self, settings):
        from pathlib import Path as P

        tts = make_tts_mock()
        tts.synthesize_to_mp3.side_effect = lambda txt, mp3, voice_name=None, on_progress=None: (
            P(mp3).write_bytes(b"MP3DATA"), mp3
        )[1]
        app, bot = make_app(settings, tts=tts)
        bot.send_audio.return_value = MagicMock(message_id=1000)
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="Привет, это тест озвучки.",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/voice",
            reply_to_message=target,
        )
        app._on_voice(command)
        job = app._queue.get_nowait()
        assert isinstance(job, VoiceJob)
        app._process_voice(job)
        tts.synthesize_to_mp3.assert_called_once()
        assert bot.send_audio.called
        assert bot.send_audio.call_args.kwargs.get("reply_to_message_id") == 5

    def test_voice_tts_failure_reports(self, settings):
        from src.tts_service import TtsError

        tts = make_tts_mock()
        tts.synthesize_to_mp3.side_effect = TtsError("упало")
        app, bot = make_app(settings, tts=tts)
        job = VoiceJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=None,
            dedup_key=(CHANNEL_ID, 20), requester="user:1", text="текст",
        )
        app._process_voice(job)
        assert any("озвучить" in t for t in outgoing_texts(bot))


class TestTestCommand:
    def test_test_enqueues_fixed_phrase_with_named_voice(self, settings):
        from src.telegram_handler import TEST_PHRASE

        tts = make_tts_mock()
        tts.has_voice.return_value = True
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/test doomeeg",
        )
        app._on_test(command)
        job = app._queue.get_nowait()
        assert isinstance(job, VoiceJob)
        assert job.voice_name == "doomeeg"
        assert job.text == TEST_PHRASE
        assert job.as_voice_note is True

    def test_test_unknown_voice_lists_available(self, settings):
        tts = make_tts_mock()
        tts.has_voice.return_value = False
        tts.is_known_voice.return_value = False  # ни клон, ни диктор Silero
        tts.list_voices.return_value = ["doomeeg"]
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/test ghost",
        )
        app._on_test(command)
        texts = outgoing_texts(bot)
        assert any("ghost" in t and "doomeeg" in t for t in texts)
        assert app._queue.qsize() == 0

    def test_test_silero_speaker_accepted(self, settings):
        tts = make_tts_mock()
        tts.is_known_voice.return_value = True  # eugene — диктор Silero
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/test eugene",
        )
        app._on_test(command)
        job = app._queue.get_nowait()
        assert job.voice_name == "eugene"

    def test_test_with_custom_text(self, settings):
        tts = make_tts_mock()
        tts.is_known_voice.return_value = True
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID),
            text="/test kam1k Привет! Это мой собственный текст для проверки.",
        )
        app._on_test(command)
        job = app._queue.get_nowait()
        assert job.voice_name == "kam1k"
        assert job.text == "Привет! Это мой собственный текст для проверки."

    def test_test_cyrillic_payload_is_text_not_name(self, settings):
        tts = make_tts_mock()
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/test Просто текст без имени",
        )
        app._on_test(command)
        job = app._queue.get_nowait()
        assert job.voice_name is None
        assert job.text == "Просто текст без имени"

    def test_test_reply_message_text(self, settings):
        tts = make_tts_mock()
        tts.is_known_voice.return_value = True
        app, bot = make_app(settings, tts=tts)
        target = FakeMessage(
            message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="Текст из сообщения-ответа.",
        )
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/test kam1k",
            reply_to_message=target,
        )
        app._on_test(command)
        job = app._queue.get_nowait()
        assert job.voice_name == "kam1k"
        assert job.text == "Текст из сообщения-ответа."


class TestSetDefaultVoice:
    def test_setvoice_by_name(self, settings):
        tts = make_tts_mock()
        tts.is_known_voice.return_value = True
        tts.list_voices.return_value = ["kam1k"]
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/setvoice kam1k",
        )
        app._on_setvoice(command)
        tts.set_default_voice.assert_called_once_with("kam1k")
        texts = outgoing_texts(bot)
        assert any("kam1k" in t and "по умолчанию" in t for t in texts)

    def test_setvoice_unknown_name_lists_available(self, settings):
        tts = make_tts_mock()
        tts.is_known_voice.return_value = False
        tts.list_voices.return_value = ["kam1k"]
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/setvoice ghost",
        )
        app._on_setvoice(command)
        tts.set_default_voice.assert_not_called()
        assert any("ghost" in t and "kam1k" in t for t in outgoing_texts(bot))

    def test_setvoice_with_sample_still_works(self, settings):
        """Голосовое с подписью /setvoice — старое поведение (сэмпл)."""
        from pathlib import Path as P

        from src.audio_processor import AudioProcessor

        tts = make_tts_mock()
        audio = MagicMock(spec=AudioProcessor)
        audio.probe_duration.return_value = 15.0
        audio.convert_to_wav.side_effect = lambda src, dst: P(dst).write_bytes(b"WAV")
        app, bot = make_app(settings, tts=tts, audio=audio)
        bot.get_file.return_value = MagicMock(file_path="voice/s.ogg")
        bot.download_file.return_value = b"OGG"
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID),
            voice=FakeFile(file_id="V1", duration=15), content_type="voice",
        )
        message.text = None
        message.caption = "/setvoice"
        app._on_setvoice(message)
        tts.save_voice_reference.assert_called_once()
        tts.set_default_voice.assert_called_once_with("default")

    def test_voices_shows_current_default(self, settings):
        tts = make_tts_mock()
        tts.list_voices.return_value = ["kam1k"]
        tts.default_voice.return_value = "kam1k"
        app, bot = make_app(settings, tts=tts)
        command = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="/voices",
        )
        app._on_voices(command)
        texts = outgoing_texts(bot)
        assert any("По умолчанию: kam1k" in t for t in texts)

    def test_voice_note_sent_as_voice(self, settings):
        from pathlib import Path as P

        from src.audio_processor import AudioProcessor

        tts = make_tts_mock()
        tts.synthesize_to_mp3.side_effect = lambda txt, mp3, voice_name=None, on_progress=None: (
            P(mp3).write_bytes(b"MP3"), mp3
        )[1]
        audio = MagicMock(spec=AudioProcessor)
        audio.convert_to_voice_ogg.side_effect = lambda src, dst: P(dst).write_bytes(b"OGG")
        app, bot = make_app(settings, tts=tts, audio=audio)
        job = VoiceJob(
            chat_id=CHANNEL_ID, target_message_id=10, status_message_id=None,
            dedup_key=(CHANNEL_ID, 30), requester="user:1",
            text="фраза", voice_name=None, as_voice_note=True,
        )
        app._process_voice(job)
        assert bot.send_voice.called
        assert not bot.send_audio.called


class TestFallbackMenu:
    def test_private_plain_text_gets_menu(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=USER_ID, type="private"),
            from_user=FakeUser(id=USER_ID), text="привет",
        )
        app._on_any_text(message)
        texts = outgoing_texts(bot)
        assert any("КОМАНДЫ" in t and "/transcribe" in t and "/translate" in t for t in texts)

    def test_group_text_without_mention_ignored(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="просто обсуждаем",
        )
        app._on_any_text(message)
        assert outgoing_texts(bot) == []

    def test_group_mention_gets_menu(self, settings):
        app, bot = make_app(settings)
        bot.get_me.return_value = MagicMock(username="eska117bot")
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
            from_user=FakeUser(id=USER_ID), text="@eska117bot что ты умеешь?",
        )
        app._on_any_text(message)
        texts = outgoing_texts(bot)
        assert any("КОМАНДЫ" in t for t in texts)

    def test_stranger_private_text_ignored(self, settings):
        app, bot = make_app(settings)
        message = FakeMessage(
            message_id=10, chat=FakeChat(id=999, type="private"),
            from_user=FakeUser(id=999), text="hi bot",
        )
        app._on_any_text(message)
        assert outgoing_texts(bot) == []

    def test_voice_pdf_document_flow(self, settings):
        import types
        from pathlib import Path as P

        from src import telegram_handler as th

        tts = make_tts_mock()
        captured: dict = {}

        def fake_synth(txt, mp3, voice_name=None, on_progress=None):
            captured["text"] = P(txt).read_text(encoding="utf-8")
            P(mp3).write_bytes(b"MP3")
            return mp3

        tts.synthesize_to_mp3.side_effect = fake_synth
        app, bot = make_app(settings, tts=tts)
        bot.get_file.return_value = MagicMock(file_path="doc/chapter.pdf")
        bot.download_file.return_value = b"PDFBYTES"

        class FakeReader:
            def __init__(self, stream):
                self.pages = [
                    types.SimpleNamespace(extract_text=lambda: "Русская глава для озвучки.")
                ]

        original = th.PdfReader
        th.PdfReader = FakeReader
        try:
            target = FakeMessage(
                message_id=5, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
                from_user=FakeUser(id=USER_ID),
                document=MagicMock(file_id="PDF1", file_name="chapter.pdf"),
                content_type="document",
            )
            command = FakeMessage(
                message_id=10, chat=FakeChat(id=CHANNEL_ID, type="supergroup"),
                from_user=FakeUser(id=USER_ID), text="/voice eugene",
                reply_to_message=target,
            )
            app._on_voice(command)
            job = app._queue.get_nowait()
            assert job.file_id == "PDF1"
            assert job.voice_name == "eugene"
            app._process_voice(job)
            tts.synthesize_to_mp3.assert_called_once()
            assert "Русская глава" in captured["text"]
        finally:
            th.PdfReader = original

    def test_voice_long_document_split_into_parts(self, settings):
        """Книга режется на части и приходит серией аудио с номерами."""
        from pathlib import Path as P

        tts = make_tts_mock()
        voiced_texts: list[str] = []

        def fake_synth(txt, mp3, voice_name=None, on_progress=None):
            voiced_texts.append(P(txt).read_text(encoding="utf-8"))
            P(mp3).write_bytes(b"MP3")
            return mp3

        tts.synthesize_to_mp3.side_effect = fake_synth
        app, bot = make_app(settings, tts=tts)
        job = VoiceJob(
            chat_id=CHANNEL_ID, target_message_id=5, status_message_id=None,
            dedup_key=(CHANNEL_ID, 40), requester="user:1",
            text="Абзац текста книги. " * 6000,  # ~120k знаков -> 2+ части
        )
        app._process_voice(job)
        assert tts.synthesize_to_mp3.call_count >= 2
        captions = [c.kwargs.get("caption") for c in bot.send_audio.call_args_list]
        assert any("часть 1/" in (c or "") for c in captions)
        assert any(f"часть {len(captions)}/" in (c or "") for c in captions)
        # Всё содержимое дошло (части покрывают весь текст)
        assert "".join(voiced_texts).count("книги") == 6000
