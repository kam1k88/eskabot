"""Движки распознавания речи за общим интерфейсом.

Поддержаны два локальных движка (никаких облачных STT):

* WhisperEngine — faster-whisper (CTranslate2): многоязычный, лёгкие
  зависимости, int8 на CPU / float16 на GPU;
* GigaAMEngine — GigaAM от СберDevices (salute-developers/GigaAM, MIT):
  заметно точнее на русском, e2e-версии выдают текст с пунктуацией;
  требует PyTorch и устанавливается из git-репозитория.

Тяжёлые импорты (faster_whisper, gigaam, torch) выполняются только внутри
load() — модуль можно импортировать и тестировать без этих пакетов.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from config import Settings

logger = logging.getLogger(__name__)

# Порог «короткого» аудио для GigaAM: transcribe() ограничен 30 секундами
GIGAAM_SHORT_AUDIO_SEC = 29.0


class SttEngineError(RuntimeError):
    """Ошибка движка распознавания."""


class SttEngine(ABC):
    """Интерфейс движка распознавания."""

    name: str = "abstract"

    @abstractmethod
    def cuda_available(self) -> bool:
        """Доступна ли CUDA для этого движка (проверка до загрузки модели)."""

    @abstractmethod
    def load(self, device: str, models_dir: Path) -> None:
        """Загружает модель (один раз за время жизни процесса)."""

    @abstractmethod
    def transcribe(self, wav_path: Path, duration_sec: float) -> str:
        """Распознаёт WAV 16 кГц mono и возвращает текст."""

    @property
    @abstractmethod
    def device_in_use(self) -> str:
        """Фактически используемое устройство ('cpu' / 'cuda')."""


def _find_local_whisper(whisper_cache: Path, model_size: str) -> Path | None:
    """Ищет скачанный snapshot модели в кеше HF (download_root)."""
    pattern = f"models--Systran--faster-whisper-{model_size}/snapshots/*/model.bin"
    matches = sorted(whisper_cache.glob(pattern))
    if matches and matches[0].stat().st_size > 10_000_000:
        return matches[0].parent
    return None


class WhisperEngine(SttEngine):
    """faster-whisper: модель, точность и язык задаются в .env."""

    name = "whisper"

    def __init__(self, model_size: str, compute_type: str, language: str | None) -> None:
        self._model_size = model_size
        self._compute_type = compute_type
        self._language = language
        self._model: Any = None
        self._device_in_use = "cpu"

    def cuda_available(self) -> bool:
        try:
            import ctranslate2

            return int(ctranslate2.get_cuda_device_count()) > 0
        except Exception as exc:
            logger.debug("Проверка CUDA через ctranslate2 не удалась: %s", exc)
            return False

    def load(self, device: str, models_dir: Path) -> None:
        from faster_whisper import WhisperModel  # отложенный тяжёлый импорт

        # Сначала ищем уже скачанную модель локально (кеш HF в download_root):
        # прямой путь к snapshot минует нестабильные сетевые проверки hf_hub.
        local = _find_local_whisper(models_dir / "whisper", self._model_size)
        model_ref = str(local) if local else self._model_size
        logger.info(
            "Загрузка faster-whisper: model=%s device=%s compute=%s (%s)",
            self._model_size, device, self._compute_type,
            "локальный кеш" if local else "скачать при необходимости",
        )
        try:
            self._model = WhisperModel(
                model_ref,
                device=device,
                compute_type=self._compute_type,
                download_root=str(models_dir / "whisper"),
            )
        except Exception as exc:
            raise SttEngineError(f"Не удалось загрузить whisper-модель '{self._model_size}': {exc}") from exc
        self._device_in_use = device

    def transcribe(self, wav_path: Path, duration_sec: float) -> str:
        if self._model is None:
            raise SttEngineError("Модель whisper не загружена")
        try:
            segments, info = self._model.transcribe(
                str(wav_path), language=self._language, vad_filter=True
            )
            parts = [segment.text.strip() for segment in segments]
        except Exception as exc:
            raise SttEngineError(f"Ошибка распознавания whisper: {exc}") from exc
        logger.debug(
            "Whisper: язык=%s длительность=%.1f с", getattr(info, "language", "?"), duration_sec
        )
        return " ".join(part for part in parts if part)

    @property
    def device_in_use(self) -> str:
        return self._device_in_use


def _extract_gigaam_text(result: Any) -> str:
    """Достаёт текст из результатов gigaam (коротких и длинных, одиночных и dual-head)."""
    if isinstance(result, dict):
        # Модели с двумя головками (v4): предпочитаем e2e — текст с пунктуацией
        for key in ("e2e", ""):
            if key in result:
                result = result[key]
                break
        else:
            result = next(iter(result.values()))
    segments = getattr(result, "segments", None)
    if segments is not None:
        return " ".join(
            seg.text.strip() for seg in segments if getattr(seg, "text", None) and seg.text.strip()
        )
    return str(getattr(result, "text", "") or "")


class GigaAMEngine(SttEngine):
    """GigaAM (salute-developers/GigaAM): SOTA-качество на русском языке."""

    name = "gigaam"

    def __init__(self, model_name: str) -> None:
        self._model_name = model_name
        self._model: Any = None
        self._device_in_use = "cpu"

    def cuda_available(self) -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception as exc:
            logger.debug("Проверка CUDA через torch не удалась: %s", exc)
            return False

    def load(self, device: str, models_dir: Path) -> None:
        import gigaam  # отложенный тяжёлый импорт (требует torch)

        logger.info(
            "Загрузка GigaAM: model=%s device=%s", self._model_name, device
        )
        try:
            self._model = gigaam.load_model(
                self._model_name,
                device=device,
                # fp16-энкодер имеет смысл только на GPU
                fp16_encoder=(device == "cuda"),
                download_root=str(models_dir / "gigaam"),
            )
        except Exception as exc:
            raise SttEngineError(
                f"Не удалось загрузить GigaAM-модель '{self._model_name}': {exc}. "
                f"Убедитесь, что установлен пакет gigaam (scripts/install.ps1 -GigaAM)."
            ) from exc
        self._device_in_use = device

    def transcribe(self, wav_path: Path, duration_sec: float) -> str:
        if self._model is None:
            raise SttEngineError("Модель GigaAM не загружена")
        try:
            if duration_sec > GIGAAM_SHORT_AUDIO_SEC:
                # transcribe_longform сам нарезает запись VAD-ом на сегменты
                result = self._model.transcribe_longform(str(wav_path))
            else:
                result = self._model.transcribe(str(wav_path))
        except Exception as exc:
            raise SttEngineError(f"Ошибка распознавания GigaAM: {exc}") from exc
        return _extract_gigaam_text(result)

    @property
    def device_in_use(self) -> str:
        return self._device_in_use


def create_engine(settings: Settings) -> SttEngine:
    """Фабрика движка по конфигурации."""
    if settings.stt_engine == "gigaam":
        return GigaAMEngine(settings.gigaam_model)
    return WhisperEngine(
        model_size=settings.whisper_model,
        compute_type=settings.whisper_compute_type,
        language=settings.whisper_language,
    )
