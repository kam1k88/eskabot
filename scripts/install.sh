#!/usr/bin/env bash
# Установка основного окружения eskabot (Linux/macOS).
# TTS-стек (XTTS/Silero) ставится отдельно: см. README, раздел «Установка».
set -euo pipefail
cd "$(dirname "$0")/.."

echo "==> Проверяем python3"
command -v python3 >/dev/null || { echo "ОШИБКА: python3 не найден в PATH"; exit 1; }
python3 --version

echo "==> Проверяем FFmpeg"
command -v ffmpeg >/dev/null || { echo "ОШИБКА: ffmpeg не найден (apt install ffmpeg)"; exit 1; }
ffmpeg -version | head -n1

echo "==> Создаём venv и ставим зависимости"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "==> Готово. Дальше:"
echo "    cp .env.example .env   # и заполни BOT_TOKEN / ALLOWED_USER_IDS"
echo "    bash scripts/start.sh"
