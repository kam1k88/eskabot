"""Тесты конвейера распознавания: скачивание → конвертация → модель → очистка."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.audio_processor import AudioProcessor
from src.model_manager import ModelManager, TranscriptionResult
from src.transcription import (
    DownloadedAudio,
    TelegramAudioSource,
    TelegramDownloadError,
    TranscriptionService,
)


def make_service(tmp_path):
    audio = MagicMock(spec=AudioProcessor)
    model = MagicMock(spec=ModelManager)
    temp_root = tmp_path / "temp"
    service = TranscriptionService(
        audio_processor=audio, model_manager=model, temp_dir=temp_root
    )
    return service, audio, model, temp_root


def ok_prepare(src, work_dir):
    wav = work_dir / "audio_16k_mono.wav"
    wav.write_bytes(b"RIFF....")
    return wav, 7.5


class TestSuccessFlow:
    def test_full_pipeline(self, tmp_path):
        service, audio, model, temp_root = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.return_value = TranscriptionResult(text="итог", language=None, duration=7.5)

        result = service.transcribe_telegram_file(
            TelegramAudioSource(file_id="FID123", file_size=None, kind="voice"),
            lambda file_id: DownloadedAudio(data=b"AUDIOBYTES", extension=".ogg"),
        )

        assert result.text == "итог"
        # Файл записан и обработан
        audio.validate_size.assert_called_once_with(len(b"AUDIOBYTES"))
        audio.prepare_audio.assert_called_once()
        prepared_wav = audio.prepare_audio.call_args.args[0]
        assert prepared_wav.name == "source.ogg"
        model.transcribe.assert_called_once()
        assert model.transcribe.call_args.kwargs["duration_sec"] == 7.5

    def test_temp_files_removed_after_success(self, tmp_path):
        service, audio, model, temp_root = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.return_value = TranscriptionResult("t", None, 1.0)
        service.transcribe_telegram_file(
            TelegramAudioSource("F", None, "voice"), lambda _: DownloadedAudio(b"x", ".ogg")
        )
        assert list(temp_root.iterdir()) == []  # каталог задачи удалён

    def test_temp_files_removed_after_failure(self, tmp_path):
        service, audio, model, temp_root = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.side_effect = RuntimeError("инференс упал")
        with pytest.raises(Exception):
            service.transcribe_telegram_file(
                TelegramAudioSource("F", None, "voice"), lambda _: DownloadedAudio(b"x", ".ogg")
            )
        assert list(temp_root.iterdir()) == []

    def test_each_request_isolated_directory(self, tmp_path):
        service, audio, model, temp_root = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.return_value = TranscriptionResult("t", None, 1.0)
        seen_dirs = []

        def prepare(src, work_dir):
            seen_dirs.append(work_dir)
            return ok_prepare(src, work_dir)

        audio.prepare_audio.side_effect = prepare
        for _ in range(3):
            service.transcribe_telegram_file(
                TelegramAudioSource("F", None, "voice"), lambda _: DownloadedAudio(b"x", ".ogg")
            )
        assert len(set(seen_dirs)) == 3  # у каждого запроса свой каталог
        assert list(temp_root.iterdir()) == []


class TestDownload:
    def test_download_error_wrapped(self, tmp_path):
        service, _, _, temp_root = make_service(tmp_path)

        def broken_downloader(file_id):
            raise RuntimeError("ETELEGRAM 400 file is too big")

        with pytest.raises(TelegramDownloadError, match="скачать"):
            service.transcribe_telegram_file(TelegramAudioSource("F", None, "voice"), broken_downloader)
        assert list(temp_root.iterdir()) == []

    def test_size_validated_after_download(self, tmp_path):
        service, audio, _, _ = make_service(tmp_path)
        from src.audio_processor import AudioTooLargeError

        audio.validate_size.side_effect = AudioTooLargeError(30 * 1024 * 1024, 19)
        with pytest.raises(AudioTooLargeError):
            service.transcribe_telegram_file(
                TelegramAudioSource("F", None, "voice"), lambda _: DownloadedAudio(b"x" * 100, ".ogg")
            )


class TestStages:
    def test_stage_callbacks_in_order(self, tmp_path):
        service, audio, model, _ = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.return_value = TranscriptionResult("t", None, 1.0)
        on_stage = MagicMock()
        service.transcribe_telegram_file(
            TelegramAudioSource("F", None, "voice"),
            lambda _: DownloadedAudio(b"x", ".ogg"),
            on_stage=on_stage,
        )
        assert [call.args[0] for call in on_stage.call_args_list] == [
            "download", "convert", "transcribe",
        ]

    def test_broken_stage_callback_ignored(self, tmp_path):
        service, audio, model, _ = make_service(tmp_path)
        audio.prepare_audio.side_effect = ok_prepare
        model.transcribe.return_value = TranscriptionResult("t", None, 1.0)
        result = service.transcribe_telegram_file(
            TelegramAudioSource("F", None, "voice"),
            lambda _: DownloadedAudio(b"x", ".ogg"),
            on_stage=lambda stage: 1 / 0,  # сбой колбэка не должен ломать обработку
        )
        assert result.text == "t"
