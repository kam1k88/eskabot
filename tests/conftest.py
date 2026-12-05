"""Общие фикстуры тестов: путь к корню проекта и настройки по умолчанию."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from config import Settings

USER_ID = 111
CHANNEL_ID = -1002003004000


@pytest.fixture(autouse=True)
def isolated_chat_history(tmp_path: Path, monkeypatch) -> None:
    """История чата в тестах — временный файл.

    BotApplication иначе открыл бы боевой data/chat_history.jsonl: тесты
    читали бы реальную переписку, а записи из хендлеров попадали бы в неё."""
    from src import telegram_handler as th

    monkeypatch.setattr(th, "HISTORY_PATH", tmp_path / "data" / "chat_history.jsonl")


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    """Валидные настройки с временными директориями (без .env и секретов)."""
    return Settings(
        bot_token="1234567890:TESTTOKEN1234567890123456789012",
        allowed_user_ids=frozenset({USER_ID}),
        allowed_chat_ids=frozenset({CHANNEL_ID}),
        telegram_proxy=None,
        allow_group_admins=False,
        telegram_api_id=None,
        telegram_api_hash=None,
        telethon_session=tmp_path / "secrets" / "uploader.session",
        stt_engine="whisper",
        whisper_model="small",
        whisper_compute_type="int8",
        whisper_language="ru",
        gigaam_model="v3_e2e_rnnt",
        device="cpu",
        fallback_cpu=True,
        max_audio_duration_sec=600,
        max_file_size_mb=19,
        max_concurrent_tasks=1,
        queue_max_size=20,
        dedup_ttl_minutes=60,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        log_level="INFO",
        temp_dir=tmp_path / "temp",
        log_dir=tmp_path / "logs",
        models_dir=tmp_path / "models",
        ollama_host="http://127.0.0.1:11501",
        ollama_model="qwen2.5:7b",
        ollama_vision_model="",
        tts_enabled=True,
        tts_python=tmp_path / "tts" / "python.exe",
        tts_home=tmp_path / "tts-home",
        hf_home=tmp_path / "hf-home",
        voices_dir=tmp_path / "voices",
        silero_speaker="xenia",
        translate_auto_tts=True,
        max_translate_chars=60000,
        max_tts_chars=25000,
    )
