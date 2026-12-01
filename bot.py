"""Точка входа LocalSTT — локального распознавателя голосовых сообщений Telegram.

Порядок запуска: конфигурация → логирование → модель (один раз) → бот.
Коды выхода: 0 — штатная остановка, 2 — ошибка конфигурации, 3 — не загрузилась модель.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import ConfigError, Settings
from src.audio_processor import AudioProcessor
from src.logger import setup_logging
from src.model_manager import ModelLoadError, ModelManager
from src.security import AccessControl, MessageDeduplicator
from src.stt_engine import create_engine
from src.telegram_handler import BotApplication
from src.transcription import TranscriptionService

logger = logging.getLogger(__name__)


def main() -> int:
    try:
        settings = Settings.load()
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2

    setup_logging(settings.log_dir, settings.log_level, token=settings.bot_token)
    logger.info("LocalSTT запускается: %s", settings.safe_summary())

    # Модель инициализируется один раз и живёт до остановки приложения
    model = ModelManager(
        engine=create_engine(settings),
        device=settings.device,
        fallback_to_cpu=settings.fallback_cpu,
    )
    try:
        model.load(settings.models_dir)
    except ModelLoadError as exc:
        logger.error("Не удалось загрузить модель распознавания: %s", exc)
        return 3

    audio = AudioProcessor(
        ffmpeg_path=settings.ffmpeg_path,
        ffprobe_path=settings.ffprobe_path,
        max_duration_sec=settings.max_audio_duration_sec,
        max_file_size_mb=settings.max_file_size_mb,
    )
    service = TranscriptionService(
        audio_processor=audio, model_manager=model, temp_dir=settings.temp_dir
    )
    access = AccessControl(settings.allowed_user_ids, settings.allowed_chat_ids)
    dedup = MessageDeduplicator(ttl_seconds=settings.dedup_ttl_minutes * 60)
    app = BotApplication(
        settings=settings, access=access, dedup=dedup, transcription=service
    )

    try:
        app.run()
    except KeyboardInterrupt:
        logger.info("Получен сигнал остановки (Ctrl+C) — завершаю работу")
    finally:
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
