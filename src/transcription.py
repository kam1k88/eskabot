"""Конвейер распознавания одного файла: скачивание → конвертация → модель.

Каждый запрос работает в собственном временном каталоге (изоляция запросов,
никаких общих имён файлов), который удаляется при завершении — в том числе
при ошибке. Очередь хранит только метаданные (file_id), а не аудио.
"""
from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from src.audio_processor import AudioProcessor
from src.model_manager import ModelManager, TranscriptionResult

logger = logging.getLogger(__name__)


class TelegramDownloadError(RuntimeError):
    """Не удалось скачать файл через Telegram Bot API."""


@dataclass(frozen=True)
class TelegramAudioSource:
    """Описание аудио, извлечённого из сообщения Telegram."""

    file_id: str
    file_size: int | None
    kind: str  # voice | audio | document
    duration: float | None = None


@dataclass(frozen=True)
class DownloadedAudio:
    data: bytes
    extension: str


Downloader = Callable[[str], DownloadedAudio]


class TranscriptionService:
    """Полный цикл обработки одного аудиофайла Telegram."""

    def __init__(self, audio_processor: AudioProcessor, model_manager: ModelManager, temp_dir: Path) -> None:
        self._audio = audio_processor
        self._model = model_manager
        self._temp_dir = Path(temp_dir)
        self._temp_dir.mkdir(parents=True, exist_ok=True)

    def transcribe_telegram_file(
        self,
        source: TelegramAudioSource,
        downloader: Downloader,
        on_stage: Callable[[str], None] | None = None,
    ) -> TranscriptionResult:
        """Скачивает, конвертирует и распознаёт аудио; временные файлы удаляются."""
        stage = _safe_stage(on_stage)

        stage("download")
        try:
            downloaded = downloader(source.file_id)
        except Exception as exc:
            raise TelegramDownloadError(f"Не удалось скачать файл (file_id={source.file_id[:12]}…): {exc}") from exc

        # Проверяем фактический размер скачанных данных
        self._audio.validate_size(len(downloaded.data))

        with tempfile.TemporaryDirectory(prefix="stt_", dir=str(self._temp_dir)) as tmp:
            src = Path(tmp) / f"source{downloaded.extension or '.bin'}"
            src.write_bytes(downloaded.data)
            logger.info(
                "Аудио скачано: %d байт, kind=%s (каталог запроса изолирован)",
                len(downloaded.data), source.kind,
            )

            stage("convert")
            wav_path, duration = self._audio.prepare_audio(src, Path(tmp))

            stage("transcribe")
            return self._model.transcribe(wav_path, duration_sec=duration)


def _safe_stage(on_stage: Callable[[str], None] | None) -> Callable[[str], None]:
    """Оборачивает колбэк прогресса, чтобы его сбой не ломал обработку."""
    if on_stage is None:
        return lambda _stage: None

    def wrapped(stage: str) -> None:
        try:
            on_stage(stage)
        except Exception:
            logger.debug("on_stage(%s) вызвал исключение", stage, exc_info=True)

    return wrapped
