"""Конфигурация приложения LocalSTT.

Загружает переменные из .env (лежит рядом с этим файлом), валидирует их и
возвращает неизменяемый объект Settings. Секреты в логи не попадают:
у поля bot_token отключён repr, а логгер дополнительно вырезает токен.

Переменные окружения имеют приоритет над значениями из .env.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent


class ConfigError(RuntimeError):
    """Конфигурация неполная или некорректна — приложение не должно стартовать."""


_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_SUPPORTED_ENGINES = frozenset({"whisper", "gigaam"})
_SUPPORTED_MODELS = frozenset({
    "tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3",
    "tiny.en", "base.en", "small.en", "medium.en",
    "distil-small.en", "distil-medium.en", "distil-large-v3",
})
_SUPPORTED_DEVICES = frozenset({"cpu", "cuda"})
_SUPPORTED_COMPUTE_TYPES = frozenset({"int8", "int8_float16", "float16", "float32"})
_SUPPORTED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _parse_ids(raw: str | None, field_name: str) -> frozenset[int]:
    """Разбирает список числовых ID через запятую ('111, 222, -100...')."""
    ids: set[int] = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not re.fullmatch(r"-?\d+", part):
            raise ConfigError(
                f"{field_name}: значение '{part}' не является числовым Telegram ID."
            )
        ids.add(int(part))
    return frozenset(ids)


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "да"}


def _parse_int(raw: str | None, default: int, low: int, high: int, name: str) -> int:
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ConfigError(f"{name}='{raw.strip()}' не является целым числом.") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name}={value} вне допустимого диапазона [{low}, {high}].")
    return value


def _resolve_dir(base: Path, raw: str | None, default_name: str) -> Path:
    path = Path(raw.strip()) if raw and raw.strip() else base / default_name
    return path if path.is_absolute() else base / path


@dataclass(frozen=True)
class Settings:
    """Иммутабельная конфигурация приложения."""

    bot_token: str = field(repr=False)
    allowed_user_ids: frozenset[int]
    allowed_chat_ids: frozenset[int]
    telegram_proxy: str | None
    allow_group_admins: bool
    telegram_api_id: int | None
    telegram_api_hash: str | None
    telethon_session: Path

    # Движок распознавания: whisper | gigaam
    stt_engine: str
    whisper_model: str
    whisper_compute_type: str
    whisper_language: str | None
    gigaam_model: str

    # Устройство и отказоустойчивость (применимы к любому движку)
    device: str
    fallback_cpu: bool

    # Ограничения и очередь
    max_audio_duration_sec: int
    max_file_size_mb: int
    max_concurrent_tasks: int
    queue_max_size: int
    dedup_ttl_minutes: int

    # Пути и внешние утилиты
    ffmpeg_path: str
    ffprobe_path: str
    log_level: str
    temp_dir: Path
    log_dir: Path
    models_dir: Path

    # Локальный LLM (Ollama) — перевод и TTS (XTTS-v2 в отдельном venv)
    ollama_host: str
    ollama_model: str
    ollama_vision_model: str  # "" = подписи к фото выключены
    tts_enabled: bool
    tts_python: Path
    tts_home: Path
    hf_home: Path | None
    voices_dir: Path
    silero_speaker: str
    translate_auto_tts: bool
    max_translate_chars: int
    max_tts_chars: int

    # Персона ИИ-собеседницы: путь к файлу промпта (personas/*.md);
    # пусто — встроенный нейтральный дефолт
    eska_persona: str = ""

    @classmethod
    def load(cls, env_file: str | Path | None = None) -> "Settings":
        """Читает .env (по умолчанию — рядом с config.py) и валидирует настройки."""
        path = Path(env_file) if env_file is not None else ROOT_DIR / ".env"
        # dotenv_values не мутирует os.environ — поведение детерминировано.
        values: dict[str, str | None] = dict(dotenv_values(str(path))) if path.exists() else {}
        source: dict[str, str] = {k: v for k, v in {**os.environ, **values}.items() if v is not None}

        def env(key: str, default: str = "") -> str:
            return source.get(key, default).strip()

        token = env("BOT_TOKEN")
        if not token:
            raise ConfigError(
                "BOT_TOKEN не задан. Скопируйте .env.example в .env и укажите токен от @BotFather."
            )
        if not _TOKEN_RE.match(token):
            raise ConfigError(
                "BOT_TOKEN не похож на токен от @BotFather (ожидается формат '<число>:<строка>')."
            )

        users = _parse_ids(source.get("ALLOWED_USER_IDS"), "ALLOWED_USER_IDS")
        if not users:
            raise ConfigError(
                "ALLOWED_USER_IDS пуст. Укажите хотя бы один числовой Telegram User ID "
                "через запятую (свой ID можно узнать у @userinfobot)."
            )
        # Может быть пустым: тогда бот работает только в личных чатах с разрешёнными
        # пользователями, каналы/группы отклоняются (fail-closed).
        chats = _parse_ids(source.get("ALLOWED_CHAT_IDS"), "ALLOWED_CHAT_IDS")

        engine = env("STT_ENGINE", "whisper").lower()
        if engine not in _SUPPORTED_ENGINES:
            raise ConfigError(f"STT_ENGINE='{engine}' не поддерживается. Доступно: whisper, gigaam.")

        device = env("WHISPER_DEVICE", "cpu").lower()
        if device not in _SUPPORTED_DEVICES:
            raise ConfigError(f"WHISPER_DEVICE='{device}' не поддерживается. Доступно: cpu, cuda.")
        compute = env("WHISPER_COMPUTE_TYPE", "int8" if device == "cpu" else "float16").lower()
        if compute not in _SUPPORTED_COMPUTE_TYPES:
            raise ConfigError(
                f"WHISPER_COMPUTE_TYPE='{compute}' не поддерживается. "
                f"Доступно: {sorted(_SUPPORTED_COMPUTE_TYPES)}."
            )

        whisper_model = env("WHISPER_MODEL", "small").lower()
        if whisper_model not in _SUPPORTED_MODELS:
            raise ConfigError(
                f"WHISPER_MODEL='{whisper_model}' не поддерживается. "
                f"Доступно: {sorted(_SUPPORTED_MODELS)}."
            )

        settings = cls(
            bot_token=token,
            allowed_user_ids=users,
            allowed_chat_ids=chats,
            telegram_proxy=env("TELEGRAM_PROXY") or None,
            allow_group_admins=_parse_bool(source.get("ALLOW_GROUP_ADMINS"), default=False),
            telegram_api_id=int(source["TELEGRAM_API_ID"]) if (source.get("TELEGRAM_API_ID") or "").strip().isdigit() else None,
            telegram_api_hash=env("TELEGRAM_API_HASH") or None,
            telethon_session=_resolve_dir(ROOT_DIR, source.get("TELETHON_SESSION"), "secrets/uploader.session"),
            stt_engine=engine,
            whisper_model=whisper_model,
            whisper_compute_type=compute,
            whisper_language=env("WHISPER_LANGUAGE", "ru") or None,
            gigaam_model=env("GIGAAM_MODEL", "v3_e2e_rnnt"),
            device=device,
            fallback_cpu=_parse_bool(source.get("WHISPER_FALLBACK_CPU"), default=True),
            max_audio_duration_sec=_parse_int(
                source.get("MAX_AUDIO_DURATION_SEC"), 600, 10, 86400, "MAX_AUDIO_DURATION_SEC"
            ),
            max_file_size_mb=_parse_int(source.get("MAX_FILE_SIZE_MB"), 19, 1, 20, "MAX_FILE_SIZE_MB"),
            max_concurrent_tasks=_parse_int(source.get("MAX_CONCURRENT_TASKS"), 1, 1, 8, "MAX_CONCURRENT_TASKS"),
            queue_max_size=_parse_int(source.get("QUEUE_MAX_SIZE"), 20, 1, 1000, "QUEUE_MAX_SIZE"),
            dedup_ttl_minutes=_parse_int(source.get("DEDUP_TTL_MINUTES"), 60, 1, 1440, "DEDUP_TTL_MINUTES"),
            ffmpeg_path=env("FFMPEG_PATH", "ffmpeg") or "ffmpeg",
            ffprobe_path=env("FFPROBE_PATH", "ffprobe") or "ffprobe",
            log_level=env("LOG_LEVEL", "INFO").upper() or "INFO",
            temp_dir=_resolve_dir(ROOT_DIR, source.get("TEMP_DIR"), "temp"),
            log_dir=_resolve_dir(ROOT_DIR, source.get("LOG_DIR"), "logs"),
            models_dir=_resolve_dir(ROOT_DIR, source.get("MODELS_DIR"), "models"),
            ollama_host=env("OLLAMA_HOST", "http://127.0.0.1:11434"),  # стандартный порт Ollama
            ollama_model=env("OLLAMA_MODEL", "qwen2.5:7b"),
            ollama_vision_model=env("OLLAMA_VISION_MODEL", ""),
            tts_enabled=_parse_bool(source.get("TTS_ENABLED"), default=True),
            tts_python=_resolve_dir(ROOT_DIR, source.get("TTS_PYTHON"), ".venv-tts/Scripts/python.exe"),
            tts_home=_resolve_dir(ROOT_DIR, source.get("TTS_HOME"), "models/coqui-tts"),
            hf_home=_resolve_dir(ROOT_DIR, source.get("HF_HOME"), "") if (source.get("HF_HOME") or "").strip() else None,
            voices_dir=_resolve_dir(ROOT_DIR, source.get("VOICES_DIR"), "voices"),
            silero_speaker=env("SILERO_SPEAKER", "xenia") or "xenia",
            translate_auto_tts=_parse_bool(source.get("TRANSLATE_AUTO_TTS"), default=True),
            max_translate_chars=_parse_int(source.get("MAX_TRANSLATE_CHARS"), 60000, 200, 2000000, "MAX_TRANSLATE_CHARS"),
            max_tts_chars=_parse_int(source.get("MAX_TTS_CHARS"), 25000, 200, 2000000, "MAX_TTS_CHARS"),
            eska_persona=env("ESKA_PERSONA", "personas/default.md"),
        )
        if settings.log_level not in _SUPPORTED_LOG_LEVELS:
            raise ConfigError(f"LOG_LEVEL='{settings.log_level}' не поддерживается.")
        settings.ensure_dirs()
        return settings

    def ensure_dirs(self) -> None:
        """Создаёт рабочие директории (temp/logs/models), если их нет."""
        for directory in (self.temp_dir, self.log_dir, self.models_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def safe_summary(self) -> str:
        """Строка для логов без секретов."""
        chats = sorted(self.allowed_chat_ids) or "нет (только личные чаты)"
        if self.stt_engine == "gigaam":
            model_info = self.gigaam_model
        else:
            model_info = f"{self.whisper_model}/{self.whisper_compute_type}"
        return (
            f"engine={self.stt_engine} model={model_info} device={self.device} "
            f"language={self.whisper_language or 'auto'} "
            f"users={sorted(self.allowed_user_ids)} chats={chats} "
            f"proxy={'да' if self.telegram_proxy else 'нет'}"
        )
