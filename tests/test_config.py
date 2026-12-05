"""Тесты загрузки и валидации конфигурации."""
from __future__ import annotations

import pytest

from config import ConfigError, Settings

ENV_KEYS = [
    "BOT_TOKEN", "ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS", "TELEGRAM_PROXY", "STT_ENGINE",
    "WHISPER_MODEL", "WHISPER_DEVICE", "WHISPER_COMPUTE_TYPE", "WHISPER_LANGUAGE",
    "WHISPER_FALLBACK_CPU", "GIGAAM_MODEL", "MAX_AUDIO_DURATION_SEC",
    "MAX_FILE_SIZE_MB", "MAX_CONCURRENT_TASKS", "QUEUE_MAX_SIZE",
    "DEDUP_TTL_MINUTES", "FFMPEG_PATH", "FFPROBE_PATH", "TEMP_DIR", "LOG_DIR",
    "MODELS_DIR", "LOG_LEVEL", "OLLAMA_HOST", "HF_HOME", "TTS_HOME",
]

VALID_ENV = """
BOT_TOKEN=1234567890:AAFtestTOKENtestTOKENtestTOKEN12
ALLOWED_USER_IDS=111, 222
ALLOWED_CHAT_IDS=-1001234567890
"""


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Изолирует тесты от реальных переменных окружения."""
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def write_env(tmp_path, content: str):
    path = tmp_path / ".env"
    path.write_text(content, encoding="utf-8")
    return path


def env_with(tmp_path, extra: str) -> Settings:
    return Settings.load(write_env(tmp_path, VALID_ENV + extra))


class TestValidConfig:
    def test_full_parse(self, tmp_path):
        s = env_with(tmp_path, """
STT_ENGINE=gigaam
GIGAAM_MODEL=v3_ctc
WHISPER_DEVICE=cuda
WHISPER_COMPUTE_TYPE=float16
WHISPER_LANGUAGE=
MAX_AUDIO_DURATION_SEC=1200
""")
        assert s.stt_engine == "gigaam"
        assert s.gigaam_model == "v3_ctc"
        assert s.device == "cuda"
        assert s.whisper_compute_type == "float16"
        assert s.whisper_language is None
        assert s.max_audio_duration_sec == 1200
        assert s.allowed_user_ids == frozenset({111, 222})
        assert s.allowed_chat_ids == frozenset({-1001234567890})

    def test_defaults(self, tmp_path):
        s = Settings.load(write_env(tmp_path, VALID_ENV))
        assert s.stt_engine == "whisper"
        assert s.whisper_model == "small"
        assert s.device == "cpu"
        assert s.whisper_compute_type == "int8"
        assert s.whisper_language == "ru"
        assert s.gigaam_model == "v3_e2e_rnnt"
        assert s.fallback_cpu is True
        assert s.max_file_size_mb == 19
        assert s.max_concurrent_tasks == 1
        assert s.queue_max_size == 20
        # Стандартный порт Ollama и кеш HF по умолчанию: личные настройки
        # автора (свой порт, свои диски) — не дефолт проекта
        assert s.ollama_host == "http://127.0.0.1:11434"
        assert s.hf_home is None
        # Рабочие директории создаются при загрузке
        assert s.temp_dir.exists() and s.log_dir.exists() and s.models_dir.exists()

    def test_missing_env_file_uses_defaults_for_dirs(self, tmp_path):
        s = Settings.load(write_env(tmp_path, VALID_ENV + f"\nTEMP_DIR={tmp_path}/t\nLOG_DIR={tmp_path}/l\nMODELS_DIR={tmp_path}/m"))
        assert s.temp_dir == tmp_path / "t"


class TestInvalidConfig:
    def test_missing_token(self, tmp_path):
        with pytest.raises(ConfigError, match="BOT_TOKEN"):
            Settings.load(write_env(tmp_path, "ALLOWED_USER_IDS=111\n"))

    def test_bad_token_format(self, tmp_path):
        with pytest.raises(ConfigError, match="токен"):
            Settings.load(write_env(tmp_path, "BOT_TOKEN=not-a-token\nALLOWED_USER_IDS=111\n"))

    def test_empty_user_allowlist(self, tmp_path):
        with pytest.raises(ConfigError, match="ALLOWED_USER_IDS"):
            Settings.load(write_env(tmp_path, "BOT_TOKEN=1234567890:AAFtestTOKENtestTOKENtestTOKEN12\n"))

    def test_non_numeric_user_id(self, tmp_path):
        with pytest.raises(ConfigError, match="не является числовым"):
            Settings.load(write_env(tmp_path, "BOT_TOKEN=1234567890:AAFtestTOKENtestTOKENtestTOKEN12\nALLOWED_USER_IDS=abc\n"))

    def test_bad_engine(self, tmp_path):
        with pytest.raises(ConfigError, match="STT_ENGINE"):
            env_with(tmp_path, "STT_ENGINE=google\n")

    def test_bad_device(self, tmp_path):
        with pytest.raises(ConfigError, match="WHISPER_DEVICE"):
            env_with(tmp_path, "WHISPER_DEVICE=tpu\n")

    def test_bad_whisper_model(self, tmp_path):
        with pytest.raises(ConfigError, match="WHISPER_MODEL"):
            env_with(tmp_path, "WHISPER_MODEL=huge\n")

    def test_bad_compute_type(self, tmp_path):
        with pytest.raises(ConfigError, match="WHISPER_COMPUTE_TYPE"):
            env_with(tmp_path, "WHISPER_COMPUTE_TYPE=int4\n")

    def test_bad_int_limit(self, tmp_path):
        with pytest.raises(ConfigError, match="целым числом"):
            env_with(tmp_path, "MAX_FILE_SIZE_MB=lots\n")

    def test_out_of_range_limit(self, tmp_path):
        with pytest.raises(ConfigError, match="диапазона"):
            env_with(tmp_path, "MAX_FILE_SIZE_MB=500\n")

    def test_empty_chat_allowlist_allowed(self, tmp_path):
        # Пустой ALLOWED_CHAT_IDS — не ошибка: только личные чаты
        s = Settings.load(write_env(
            tmp_path,
            "BOT_TOKEN=1234567890:AAFtestTOKENtestTOKENtestTOKEN12\nALLOWED_USER_IDS=111\n",
        ))
        assert s.allowed_chat_ids == frozenset()

    def test_token_never_in_repr(self, tmp_path):
        s = env_with(tmp_path, "")
        assert "AAFtest" not in repr(s)
        assert "AAFtest" not in s.safe_summary()

    def test_proxy_parsed_and_defaults_to_none(self, tmp_path):
        assert env_with(tmp_path, "").telegram_proxy is None
        assert env_with(tmp_path, "TELEGRAM_PROXY=http://127.0.0.1:10809\n").telegram_proxy == (
            "http://127.0.0.1:10809"
        )
