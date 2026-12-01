# 🤖 Товарищ майор — локальный Telegram-ассистент (ASR + Перевод + Озвучка)

Telegram-бот, который **целиком работает на твоём компьютере**: расшифровывает голосовые, переводит книги с английского на русский с ИБ-терминологией и озвучивает любые текста — готовыми дикторами или клонами голосов. Никаких облачных сервисов — только локальные модели (faster-whisper, Ollama qwen2.5, Silero v5, XTTS-v2).

Проверено на: Windows 11, Ryzen 5 7400F, 16 ГБ RAM, RTX 4060 8 ГБ.

---

## Возможности

### 🔊 Расшифровка речи (ASR)
- `/transcribe` ответом на голосовое/аудио — текст расшифровки ответом на исходное сообщение
- Голосовое в личку боту — расшифровка без команды
- faster-whisper (small/int8/CPU, старт <1 c с локального кеша); движки подключаемые (`STT_ENGINE=whisper|gigaam`)
- Форматы: OGG/Opus, MP3, WAV, M4A; лимиты — 20 МБ (лимит Bot API) и настраиваемая длительность

### 🌐 Локальный перевод EN→RU (домен ИБ)
- `/translate` ответом на текст/PDF/TXT — перевод через **Ollama qwen2.5:7b** с ИБ-глоссарием (поверхность атаки, андеррайтинг, перестрахование, CRQ…) и few-shot примерами
- `/translate <текст>` — перевод строки прямо в команде
- `/translate <имя голоса>` — перевод **+ озвучка выбранным голосом**
- Целые книги: ~780 тыс. знаков за ~40 минут, результат приходит **по главам** (.md)
- Авторазбиение документов по главам (`Глава/Chapter/Часть/PART`), без отдельной команды

### 🎧 Озвучка (TTS) — гибрид двух движков
| | Silero v5.6 (дикторы) | XTTS-v2 (клоны) |
|---|---|---|
| Голоса | xenia, kseniya, baya, eugene, aidar | любые, с 10–30 c сэмпла |
| Сильное | эталонный русский, автоударения, интонация | твой тембр и манера речи |
| Железо | CPU/GPU (×18 realtime) | GPU |

- `/voice [имя]` (ответом на текст **или PDF/TXT**) — озвучка документа
- `/writeid <имя>` (ответом на голосовое) — сохранить клон; длинные сэмплы автообрезаются до 30 c из середины; **перезапись создаёт бэкап** `<имя>_backup_<дата>.wav`
- `/setvoice <имя>` — голос по умолчанию (персистентно); `/setvoice` с голосовым — записать сэмпл как дефолт
- `/test [имя] [любой текст]` — быстрая проба голосом (приходит голосовым сообщением)
- `/voices` — библиотека голосов + текущий дефолт

**Нормализация текста перед любым синтезом** (оба движка получают одинаковый вход):
- аббревиатуры и бренды → русская транскрипция (NIST→НИСТ, Lloyd's→Ллойдс); остатки латиницы — автотранслитерация;
- срезаются: титул/оглавление/«Выходные сведения» в начале, предметный указатель в конце, ссылки, цифровые таблицы;
- интонация: `:` и `…` → пауза; ударения U+0301 (понимает Silero, для XTTS вырезаются);
- паузы между предложениями (0.25 c) и абзацами (0.7 c) — в обоих движках, включая клоны.

### 📦 Единый файл любого размера
- Документы ≤100 тыс. знаков — озвучка собирается в **один mp3** автоматически
- Большие книги — тоже одним файлом: **аккаунт-загрузчик Telethon** отправляет до 2 ГБ от твоего имени (облачный Bot API ограничивает бота 50 МБ)
- Настройка (один раз): ключи с my.telegram.org → `.env` → `.venv\Scripts\python.exe scripts\telethon_login.py`

### 🛠 Управление
- `/restart` — убить все свои процессы-дубликаты и подняться заново (лечит конфликты 409)
- `/stop` — полная остановка до ручного запуска
- Любой текст в личке или @упоминание в группе — полное меню команд
- **Админы разрешённых групп** пользуются ботом автоматически (в группе и личке; список админов берётся из Telegram с кэшем 5 мин, `ALLOW_GROUP_ADMINS`)

---

## Установка (Windows 11)

Требуется: Python 3.11+, FFmpeg в PATH, NVIDIA GPU (опционально, для скорости), ~10 ГБ на диске.

```powershell
git clone <этот-репозиторий> && cd eskabot
powershell -ExecutionPolicy Bypass -File scripts\install.ps1     # venv + зависимости + проверка FFmpeg
copy .env.example .env                                          # и заполни (см. ниже)
powershell -ExecutionPolicy Bypass -File scripts\check_environment.ps1
```

**Telegram**: создай бота у @BotFather (`/newbot`), добавь в группу админом (достаточно «Публикации сообщений»). Свой User ID — у @userinfobot; ID группы бот напишет в лог при первом посте.

**Озвучка (TTS-стек)** — отдельный venv:
```powershell
python -m venv .venv-tts
.venv-tts\Scripts\pip install -r requirements-tts.txt
```
Проверенная связка: torch 2.x +cu126, coqui-tts 0.28, **transformers==4.57.1 ровно** (5.x ломает XTTS), numpy<2, silero.

**Ollama (перевод)**: поставь [Ollama](https://ollama.com), модели положи на несистемный диск (`OLLAMA_MODELS`), затем `ollama pull qwen2.5:7b`. В `.env` укажи `OLLAMA_HOST` (порт смотри в настройках приложения Ollama).

## Запуск

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

Бот пишет логи в `logs/bot.log` (ротация). Для автозапуска — Task Scheduler (триггер «При входе в систему», действие — `start.ps1`, в настройках включи перезапуск при сбое).

## Конфигурация (.env)

| Переменная | По умолчанию | Описание |
|---|---|---|
| `BOT_TOKEN` | — | токен от @BotFather |
| `ALLOWED_USER_IDS` | — | пользовательские ID через запятую (обязательно) |
| `ALLOWED_CHAT_IDS` | — | ID групп/каналов; пусто — только личка |
| `ALLOW_GROUP_ADMINS` | `false` | админы разрешённых групп получают доступ автоматически |
| `TELEGRAM_PROXY` | — | прокси для Bot API (например `http://127.0.0.1:10809`) |
| `STT_ENGINE` | `whisper` | `whisper` \| `gigaam` |
| `WHISPER_MODEL / _DEVICE / _COMPUTE_TYPE / _LANGUAGE` | small / cpu / int8 / ru | параметры распознавания |
| `GIGAAM_MODEL` | `v3_e2e_rnnt` | модель GigaAM (с пунктуацией) |
| `OLLAMA_HOST / OLLAMA_MODEL` | 127.0.0.1:11434 / qwen2.5:7b | локальный переводчик |
| `SILERO_SPEAKER` | `xenia` | диктор по умолчанию |
| `TTS_PYTHON / TTS_HOME / HF_HOME` | — | venv TTS и кеши моделей (держи вне C:) |
| `VOICES_DIR` | `voices` | библиотека клонов |
| `MAX_TRANSLATE_CHARS` | 60000 | лимит входного текста перевода |
| `MAX_TTS_CHARS` | 80000 | размер части озвучки длинных книг |
| `TELEGRAM_API_ID / _HASH` | — | ключи my.telegram.org для загрузчика >50 МБ |
| Полный список | | см. `.env.example` с комментариями |

## Структура проекта

```
eskabot/
├── bot.py                  # точка входа
├── config.py               # валидация .env → Settings
├── src/
│   ├── telegram_handler.py # команды, очередь задач, доставка результатов
│   ├── transcription.py    # конвейер ASR: скачивание → ffmpeg → модель
│   ├── audio_processor.py  # ffprobe/ffmpeg: лимиты, WAV 16k, OGG/Opus, склейка
│   ├── model_manager.py    # единственная загрузка модели, device/fallback
│   ├── stt_engine.py       # движки ASR: WhisperEngine, GigaAMEngine
│   ├── llm.py              # переводчик Ollama: глоссарий, чанкование без потерь
│   ├── glossary_ib.py      # ИБ-глоссарий + few-shot
│   ├── tts_service.py      # маршрутизация Silero/XTTS, голоса, дефолт
│   ├── docsplit.py         # разбор документов на главы
│   ├── big_upload.py       # загрузчик >50 МБ (Telethon)
│   ├── security.py         # allowlist + админы групп, дедупликация
│   └── logger.py           # ротация логов + вырезание токена
├── scripts/
│   ├── install/start/check_environment.ps1
│   ├── tts_prepare.py      # нормализация текста к озвучке
│   ├── tts_synthesize.py   # XTTS-v2 (клоны)
│   ├── silero_synthesize.py# Silero v5 (дикторы)
│   ├── book_to_audio.py    # книга → аудио (частями/одним файлом, локально)
│   ├── telethon_login.py   # одноразовый вход загрузчика
│   ├── check_config.py, e2e_smoke.py
├── tests/                  # 155 pytest (Telegram/модели мокируются)
├── translate_work/         # рабочие файлы переводов/озвучки (gitignored)
├── voices/                 # клоны голосов (gitignored)
└── temp/ logs/ models/     # рабочие каталоги (gitignored)
```

## Тесты

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest
```
155 тестов: команды и `channel_post`, авторизация (allowlist + админы), ошибки скачивания/FFmpeg/моделей, очистка временных файлов, дедупликация, разбивка длинных текстов, выбор движка и fallback устройства, склейка, скрипты синтеза.

## Решение типичных проблем

| Симптом | Решение |
|---|---|
| Бот молчит | `/restart` (лечит дубликаты-409); лог — `logs/bot.log` |
| «Локальный переводчик недоступен» | запусти приложение Ollama; проверь `OLLAMA_HOST`/`OLLAMA_MODEL` |
| «TTS-стек не установлен» | собери `.venv-tts` по `requirements-tts.txt` (transformers==4.57.1!) |
| XTTS-клон звучит плоско | возьми более живой референс; для длинных текстов лучше диктор |
| Файл >50 МБ не отправляется | настрой Telethon-загрузчик (см. выше) |
| Модели заполняют C: | `MODELS_DIR`, `HF_HOME`, `TTS_HOME`, `OLLAMA_MODELS` — укажи другой диск |
| api.telegram.org недоступен | `TELEGRAM_PROXY` (v2ray/clash) |
| PowerShell-скрипты не запускаются | `powershell -ExecutionPolicy Bypass -File …` |

## Лицензии и приватность

Токен и сессии — только в `.env`/`secrets/` (gitignored). Аудио и тексты не покидают машину: распознавание, перевод и синтез — локальные. XTTS-v2 — CPML (некоммерческое), Silero — CC-NC-BY, faster-whisper — MIT, GigaAM — MIT, qwen2.5 — лицензия Alibaba.
