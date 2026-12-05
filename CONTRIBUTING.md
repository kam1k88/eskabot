# Контрибьютинг / Contributing

**RU (кратко):**
- Форкай → ветка `feature/...` → PR в `master`. Коммиты — на русском или английском, главное — по делу.
- Перед PR: `.venv/Scripts/python.exe -m pytest -q` (или `.venv/bin/…` на Linux) — все тесты должны быть зелёными (CI гоняет их автоматически).
- Новая фича = тесты к ней. Всё внешнее (Telegram, Ollama, поиск) мокируется — см. `tests/fakes.py`.
- Секреты (токены, api-ключи) — только в `.env`, никогда в коде и в коммитах.
- Баг-репорты — по шаблону issue (лог из `logs/bot.log` без токена, версия Python, ОС).
- Общаемся по [Кодексу поведения](CODE_OF_CONDUCT.md). Об уязвимостях — не в публичный issue, а как написано в [SECURITY.md](SECURITY.md).

**EN (TL;DR):** fork → `feature/*` branch → PR to `master`; keep `pytest -q` green (CI enforces it); new features need tests; no secrets in code; bug reports via the issue template with a sanitized `logs/bot.log` excerpt, Python version and OS. Follow the [Code of Conduct](CODE_OF_CONDUCT.md); report vulnerabilities via [SECURITY.md](SECURITY.md), not in public issues.
