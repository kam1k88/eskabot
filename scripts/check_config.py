"""Валидация .env для scripts/check_environment.ps1 (запускается из venv).

Код выхода: 0 — конфигурация валидна, 1 — ошибка (текст в stdout).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from config import ConfigError, Settings

try:
    settings = Settings.load()
except ConfigError as exc:
    print(f"CONFIG_ERROR: {exc}")
    raise SystemExit(1)

model = settings.gigaam_model if settings.stt_engine == "gigaam" else settings.whisper_model
print(
    f"engine={settings.stt_engine} model={model} device={settings.device} "
    f"users={len(settings.allowed_user_ids)} chats={len(settings.allowed_chat_ids)}"
)
