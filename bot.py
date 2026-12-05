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
from src.llm import OllamaConfig, OllamaTranslator
from src.logger import setup_logging
from src.model_manager import ModelLoadError, ModelManager
from src.security import AccessControl, MessageDeduplicator
from src.stt_engine import create_engine
from src.telegram_handler import BotApplication
from src.transcription import TranscriptionService
from src.tts_service import TtsService

logger = logging.getLogger(__name__)


def _ensure_ollama(host: str) -> bool:
    """Поднимает `ollama serve` (detached), если сервис не отвечает.

    После перезагрузки машины detached-Ollama умирает, а автозапуска нет —
    бот остаётся без переводчика. Лечим: сами стартуем сервис на месте.
    Возвращает True, если сервис был поднят нами.
    """
    import shutil
    import urllib.request

    # Поднимать имеет смысл только свой локальный сервис
    hostport = host.replace("http://", "").replace("https://", "").rstrip("/")
    if not (hostport.startswith("127.0.0.1") or hostport.startswith("localhost")):
        return False
    try:  # уже отвечает — трогать не надо (отдельно от «модель не найдена»)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{hostport}/api/tags", timeout=3):
            return False
    except OSError:
        pass  # сервис лежит — поднимаем
    exe = shutil.which("ollama") or str(
        Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe"
    )
    if not Path(exe).exists():
        logger.warning("Ollama не найдена (%s) — поднять не смогу", exe)
        return False
    try:
        import os
        import subprocess

        popen_kwargs: dict = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        else:  # POSIX: своя сессия вместо виндовых флагов
            popen_kwargs["start_new_session"] = True
        subprocess.Popen(
            [exe, "serve"],
            env={**os.environ, "OLLAMA_HOST": hostport},
            **popen_kwargs,
        )
        logger.info("Ollama лежала — подняли detached на %s", hostport)
        return True
    except Exception as exc:
        logger.warning("Не удалось поднять Ollama: %s", exc)
        return False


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
    translator = OllamaTranslator(OllamaConfig(
        settings.ollama_host, settings.ollama_model,
        vision_model=settings.ollama_vision_model,
    ))
    if not translator.ping() and _ensure_ollama(settings.ollama_host):
        import time as _time

        for _ in range(10):  # даём сервису подняться (~20 с максимум)
            if translator.ping():
                break
            _time.sleep(2)
    if not translator.ping():
        logger.warning(
            "Ollama/модель %s недоступна по %s — /translate будет отвечать ошибкой "
            "до появления сервиса", settings.ollama_model, settings.ollama_host,
        )
    else:
        logger.info("Ollama/модель %s доступна", settings.ollama_model)
    tts = TtsService(
        tts_python=settings.tts_python,
        synth_script=ROOT / "scripts" / "tts_synthesize.py",
        voices_dir=settings.voices_dir,
        tts_home=settings.tts_home,
        hf_home=settings.hf_home,
        silero_script=ROOT / "scripts" / "silero_synthesize.py",
        silero_speaker=settings.silero_speaker,
        ollama_host=settings.ollama_host,
        ollama_model=settings.ollama_model,
    )
    if settings.tts_enabled and not tts.available():
        logger.warning("TTS-стек не найден (%s) — озвучка отключена", settings.tts_python)
    access = AccessControl(
        settings.allowed_user_ids, settings.allowed_chat_ids,
        allow_admins=settings.allow_group_admins,
    )
    from src.big_upload import BigUploader
    from src.history_fetch import HistoryFetcher

    big_uploader = BigUploader(
        settings.telegram_api_id, settings.telegram_api_hash, settings.telethon_session
    )
    if not big_uploader.available:
        logger.info(
            "Загрузчик больших файлов (>50 МБ одним куском) не настроен — "
            "для включения: TELEGRAM_API_ID/API_HASH в .env + scripts/telethon_login.py"
        )
    history_fetcher = HistoryFetcher(
        settings.telegram_api_id, settings.telegram_api_hash, settings.telethon_session
    )
    if history_fetcher.available:
        logger.info("Выгрузка истории для /last доступна (Telethon-сессия)")
    else:
        logger.info(
            "Выгрузка истории /last не настроена — /last видит только сообщения "
            "с момента запуска бота. Включение: TELEGRAM_API_ID/API_HASH в .env "
            "+ scripts/telethon_login.py"
        )
    dedup = MessageDeduplicator(ttl_seconds=settings.dedup_ttl_minutes * 60)
    app = BotApplication(
        settings=settings,
        access=access,
        dedup=dedup,
        transcription=service,
        translator=translator,
        tts=tts,
        audio=audio,
        big_uploader=big_uploader,
        history_fetcher=history_fetcher,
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
