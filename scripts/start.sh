#!/usr/bin/env bash
# Запуск бота detached (Linux/macOS): лог в logs/bot.log и logs/bot_console.log.
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p logs

if pgrep -f "bot\.py" >/dev/null 2>&1; then
  echo "Бот уже запущен (pgrep bot.py). Для перезапуска — /restart в чате."
  exit 0
fi

nohup .venv/bin/python -u bot.py >> logs/bot_console.log 2>&1 &
echo "Бот запущен (PID $!). Лог: logs/bot.log"
