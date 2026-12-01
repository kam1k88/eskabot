"""Менеджер модели: единственный экземпляр движка на всё приложение.

Отвечает за: выбор устройства (с понятной диагностикой при недоступной CUDA
и опциональным откатом на CPU), потокобезопасный вызов распознавания
и единый формат результата.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from src.stt_engine import SttEngine

logger = logging.getLogger(__name__)


class ModelLoadError(RuntimeError):
    """Модель не удалось загрузить — приложение не должно стартовать."""


class TranscriptionError(RuntimeError):
    """Ошибка распознавания при обработке конкретного файла."""


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str | None
    duration: float | None


class ModelManager:
    """Держит загруженную модель и сериализует доступ к инференсу."""

    def __init__(self, engine: SttEngine, device: str, fallback_to_cpu: bool = True) -> None:
        self._engine = engine
        self._requested_device = device
        self._fallback_to_cpu = fallback_to_cpu
        self._lock = threading.Lock()  # один инференс одновременно на модель
        self._loaded = False

    @property
    def engine_name(self) -> str:
        return self._engine.name

    @property
    def device_in_use(self) -> str:
        return self._engine.device_in_use

    def load(self, models_dir: Path) -> None:
        """Загружает модель один раз при старте приложения."""
        device = self._resolve_device()
        try:
            self._engine.load(device, models_dir)
        except Exception as exc:
            raise ModelLoadError(str(exc)) from exc
        self._loaded = True
        logger.info(
            "Модель загружена: engine=%s device=%s (запрошено: %s)",
            self._engine.name, self._engine.device_in_use, self._requested_device,
        )

    def _resolve_device(self) -> str:
        if self._requested_device != "cuda":
            return "cpu"
        if self._engine.cuda_available():
            return "cuda"
        if self._fallback_to_cpu:
            logger.warning(
                "Запрошено WHISPER_DEVICE=cuda, но CUDA недоступна для движка '%s'. "
                "WHISPER_FALLBACK_CPU=true — переключаюсь на CPU. Инструкции по CUDA: README.md.",
                self._engine.name,
            )
            return "cpu"
        raise ModelLoadError(
            "WHISPER_DEVICE=cuda, но CUDA недоступна для движка "
            f"'{self._engine.name}'. Установите драйвер NVIDIA и CUDA-совместимые "
            "библиотеки (см. README, раздел «CPU/GPU режимы») либо установите "
            "WHISPER_DEVICE=cpu. Автопереключение отключено (WHISPER_FALLBACK_CPU=false)."
        )

    def transcribe(self, wav_path: Path, duration_sec: float | None = None) -> TranscriptionResult:
        """Распознаёт файл; потокобезопасно (общий lock на модель)."""
        if not self._loaded:
            raise TranscriptionError("Модель не загружена")
        with self._lock:
            try:
                text = self._engine.transcribe(wav_path, duration_sec or 0.0)
            except Exception as exc:
                raise TranscriptionError(str(exc)) from exc
        return TranscriptionResult(text=text, language=None, duration=duration_sec)
