"""Одноразовый вход аккаунта-загрузчика для файлов больше 50 МБ.

Использование:
    1. Получи API_ID и API_HASH на https://my.telegram.org
       (API development tools → Create new application)
    2. ВпишИ их в .env: TELEGRAM_API_ID и TELEGRAM_API_HASH
    3. Запусти: .venv\\Scripts\\python.exe scripts\\telethon_login.py
    4. Введи код подтверждения из Telegram (и пароль 2FA, если есть)

Сессия сохранится в secrets/uploader.session — дальше бот сам отправляет
большие файлы от твоего имени (до 2 ГБ).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402


async def main() -> int:
    settings = Settings.load()
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        print("Сначала заполни TELEGRAM_API_ID и TELEGRAM_API_HASH в .env")
        print("Получить: https://my.telegram.org → API development tools")
        return 1
    from telethon import TelegramClient

    session = str(settings.telethon_session)
    Path(session).parent.mkdir(parents=True, exist_ok=True)
    async with TelegramClient(session, settings.telegram_api_id, settings.telegram_api_hash) as client:
        me = await client.get_me()
        name = getattr(me, "first_name", "?")
        phone = getattr(me, "phone", "")
        print(f"✅ Вошли как {name} (+{phone}). Сессия: {session}")
        print("Теперь бот может отправлять файлы до 2 ГБ одним куском.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
