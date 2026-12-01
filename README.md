# LocalSTT — локальный распознаватель голосовых сообщений Telegram

Telegram-бот, который расшифровывает голосовые сообщения и аудиофайлы **полностью на вашем компьютере**. Никаких облачных STT (Google Speech, OpenAI API и т.п.) — только локальные модели.

## Основной сценарий

1. В канале опубликовано голосовое сообщение.
2. Пользователь нажимает «Ответить» (reply) на него и отправляет `/transcribe`.
3. Бот определяет исходное сообщение через `reply_to_message`, скачивает аудио,
   распознаёт локально и **публикует расшифровку ответом на исходное сообщение**:

```
🎤 Голосовое сообщение            ← пост в канале
   ↳ /transcribe                  ← ответ пользователя
      ↳ 📝 Расшифровка (0:42):    ← ответ бота на исходное сообщение
         Сегодня мы обсудим результаты проекта...
```

Fallback-сценарий: отправьте голосовое сообщение боту **в личные сообщения** —
он расшифрует его без команды.

## Движки распознавания (на выбор, оба локальные)

| | faster-whisper (по умолчанию) | GigaAM (СберDevices, MIT) |
|---|---|---|
| Качество на русском | среднее (WER ~19–20 у large-v3) | **заметно выше** (WER ~7–10 у v3)* |
| Пунктуация/регистр | нет — сырой текст | **есть у e2e-версий** |
| Языки | 90+ | v3/v4 — русский; есть multilingual-версии |
| Зависимости | CTranslate2 (лёгкий) | PyTorch ≥2.6 (~2+ ГБ) |
| Установка | `requirements.txt` | `requirements-gigaam.txt` (git) |
| Рекомендация | отладка сценария, многоязычность | русский язык как основная цель |

\* WER — по бенчмаркам авторов GigaAM-v3 (habr.com/ru/articles/, salute-developers/GigaAM).
Проверяйте на своих данных.

RTX 4060 8 ГБ хватает обоим с запасом (модели ~220M параметров ≈ whisper-small).

---

## Архитектура

```
Обновление Telegram (message / channel_post)
   │
   ▼
telegram_handler.py ──► проверка прав (security.py: allowlist юзеров/чатов)
   │                     дедупликация (защита от повторов)
   │                     быстрые проверки (тип аудио, размер, длительность)
   ▼
очередь задач (метаданные, без аудио в памяти) ──► воркеры (N штук)
   │
   ▼
transcription.py ──► скачивание (Bot API, ≤20 МБ)
   │                 изолированный временный каталог на запрос
   ▼
audio_processor.py ─► ffprobe: длительность + лимиты
   │                 ffmpeg: конвертация в WAV 16 кГц mono
   ▼
model_manager.py ──► модель загружена ОДИН раз при старте
   │                 (stt_engine.py: WhisperEngine | GigaAMEngine)
   ▼
ответ в чат reply-ом на исходное сообщение (+ разбивка длинных текстов)
```

### Структура проекта

```
LocalSTT/
├── bot.py                  # точка входа: конфиг → логи → модель → polling
├── config.py               # загрузка/валидация .env (Settings)
├── requirements.txt        # стек по умолчанию (faster-whisper)
├── requirements-gigaam.txt # стек GigaAM (PyTorch + git-пакет)
├── requirements-dev.txt    # + pytest
├── .env.example            # шаблон конфигурации
├── src/
│   ├── telegram_handler.py # обработчики message/channel_post, очередь, ответы
│   ├── transcription.py    # конвейер одного файла + очистка temp
│   ├── audio_processor.py  # ffprobe/ffmpeg, лимиты размера/длительности
│   ├── model_manager.py    # единственная загрузка модели, device/fallback
│   ├── stt_engine.py       # движки: WhisperEngine, GigaAMEngine
│   ├── security.py         # allowlist, дедупликация
│   └── logger.py           # ротация логов + вырезание токена
├── temp/                   # временные файлы (изолированы на запрос, чистятся)
├── logs/                   # bot.log с ротацией
├── models/                 # кеш моделей (whisper/, gigaam/)
├── scripts/
│   ├── install.ps1         # установка (-GigaAM, -CudaTorch)
│   ├── start.ps1           # запуск
│   ├── check_environment.ps1
│   ├── check_config.py     # валидация .env (для скрипта выше)
│   └── e2e_smoke.py        # локальный E2E-тест конвейера без Telegram
└── tests/                  # 100 pytest-тестов (Telegram/модели мокируются)
```

---

## Системные требования

- Windows 11, Python **3.11+**, FFmpeg в PATH
- Диск: ~1 ГБ (модель small ≈ 460 МБ + зависимости); GigaAM — больше (PyTorch)
- Проверено на конфигурации: Ryzen 5 7400F, 16 ГБ RAM, RTX 4060 8 ГБ
  (CPU int8: RTF ≈ 0.1–0.3 у tiny — real-time с многократным запасом)

## Установка (Windows 11)

```powershell
# 1) распакуйте/склонируйте репозиторий, откройте PowerShell в его корне
powershell -ExecutionPolicy Bypass -File scripts\install.ps1

# 2) (опционально) движок GigaAM — точнее на русском:
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -GigaAM
#    для GPU-сборки torch (большая загрузка):
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -GigaAM -CudaTorch
```

Скрипт: находит Python 3.11+, создаёт `.venv`, ставит зависимости, проверяет
FFmpeg, создаёт `temp/ logs/ models/`, копирует `.env.example` → `.env`.

### Настройка FFmpeg

```powershell
winget install Gyan.FFmpeg
# проверка:
ffmpeg -version
```
Или скачайте с https://www.gyan.dev/ffmpeg/builds/ и добавьте `bin` в PATH,
либо укажите пути в `.env` (`FFMPEG_PATH`, `FFPROBE_PATH`).

## Настройка Telegram

### BotFather

1. В Telegram: [@BotFather](https://t.me/BotFather) → `/newbot`
2. Имя и username (должен оканчиваться на `bot`) → получите **токен**
3. (опционально) `/setmycommands` → добавьте `transcribe — расшифровать аудио`
4. Токен → `.env`, строка `BOT_TOKEN=...` (никому не показывайте, в git не попадает)

### Добавление бота в канал (минимальные права)

1. Канал → **Управление каналом → Администраторы → Добавить администратора**
2. Добавьте бота, включите **только** право «Публикация сообщений»
   (Post Messages). Этого достаточно: и для получения постов канала, и для
   отправки расшифровок. Полные права не нужны.

### Как узнать свои ID (для allowlist)

- **User ID**: напишите [@userinfobot](https://t.me/userinfobot) — он ответит вашим ID.
- **Chat ID канала**: добавьте бота админом, опубликуйте в канале любой пост и
  ответьте на него `/transcribe` — бот запишет в `logs/bot.log` строку
  `Доступ запрещён: ... chat=-100XXXXXXXXXX` — это и есть ID канала
  (отрицательный, начинается с -100). Внесите его в `ALLOWED_CHAT_IDS`.

## Конфигурация .env

| Переменная | По умолчанию | Описание |
|---|---|---|
| `BOT_TOKEN` | — (обязателен) | токен от @BotFather |
| `ALLOWED_USER_IDS` | — (обязателен) | числовые User ID через запятую |
| `ALLOWED_CHAT_IDS` | пусто | ID каналов/групп; пусто — только личные чаты |
| `STT_ENGINE` | `whisper` | `whisper` \| `gigaam` |
| `WHISPER_MODEL` | `small` | tiny, base, small, medium, large-v3 |
| `WHISPER_COMPUTE_TYPE` | `int8` | int8 (CPU), float16 (GPU), int8_float16, float32 |
| `WHISPER_LANGUAGE` | `ru` | язык речи; пусто — автоопределение |
| `GIGAAM_MODEL` | `v3_e2e_rnnt` | v3_rnnt, v3_ctc, v3_e2e_ctc, v4_rnnt, … |
| `WHISPER_DEVICE` | `cpu` | `cpu` \| `cuda` (движку GigaAM тоже) |
| `WHISPER_FALLBACK_CPU` | `true` | автооткат на CPU, если CUDA недоступна |
| `MAX_AUDIO_DURATION_SEC` | `600` | лимит длительности аудио |
| `MAX_FILE_SIZE_MB` | `19` | лимит размера (Bot API жёстко режет на 20) |
| `MAX_CONCURRENT_TASKS` | `1` | параллельных распознаваний |
| `QUEUE_MAX_SIZE` | `20` | ёмкость очереди задач |
| `DEDUP_TTL_MINUTES` | `60` | сколько помнить обработанные сообщения |
| `FFMPEG_PATH`/`FFPROBE_PATH` | `ffmpeg`/`ffprobe` | пути к утилитам |
| `TEMP_DIR`/`LOG_DIR`/`MODELS_DIR` | temp/logs/models | рабочие директории |
| `LOG_LEVEL` | `INFO` | DEBUG, INFO, WARNING, ERROR |

## CPU/GPU режимы

**Рекомендуемый порядок** — сначала убедиться, что весь сценарий (Telegram +
аудио) работает на CPU, и только потом включать GPU: так ошибки Telegram и
конвертации не смешиваются с проблемами CUDA.

1. **CPU INT8 (отладка, по умолчанию)**: `.env` как в шаблоне
   (`WHISPER_DEVICE=cpu`, `WHISPER_COMPUTE_TYPE=int8`).
2. **Проверка CUDA**:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\check_environment.ps1
   ```
   Скрипт покажет GPU и наличие CUDA для whisper (ctranslate2) и GigaAM (torch).
3. **Whisper на GPU** (`WHISPER_DEVICE=cuda`, `WHISPER_COMPUTE_TYPE=float16`):
   CTranslate2 требует **cuDNN 9** для CUDA 12:
   - установите драйвер NVIDIA (уже есть) и [cuDNN 9 for CUDA 12](https://developer.nvidia.com/cudnn)
     ( zip-архив: DLL-ки `cudnn*.dll` → в папку бота или в PATH);
   - проверка: `python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"`
     должно вывести `1`;
   - если CUDA не подхватится, бот с `WHISPER_FALLBACK_CPU=true` честно
     предупредит в логе и продолжит на CPU.
4. **GigaAM на GPU**: при установке `-CudaTorch` ставится CUDA-сборка torch —
   дополнительных библиотек не требует, только драйвер.

**Не считайте GPU-режим работающим, пока не увидите в логе** строку
`Модель загружена: engine=... device=cuda` и быстрый инференс.

## Запуск и остановка

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

Остановка: `Ctrl+C` в окне (корректно завершатся текущие задачи, воркеры, логи).
Коды выхода: `0` — штатно, `2` — проблема конфигурации, `3` — не загрузилась модель.

Локальная проверка конвейера без Telegram (реальные ffmpeg+whisper):

```powershell
.venv\Scripts\python.exe scripts\e2e_smoke.py путь\к\аудио.wav [язык]
```

## Автозапуск через Windows Task Scheduler

Компьютер должен быть включён и подключён к интернету (Telegram Desktop не нужен).

```powershell
schtasks /Create /TN "LocalSTT Bot" /SC ONLOGON /RL LIMITED /F /TR ^
  "powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'C:\путь\к\LocalSTT\scripts\start.ps1'"
```

Для автоматического перезапуска после аварийного завершения (через GUI):
`taskschd.msc` → задача → **Свойства → Параметры**:
- ✅ «Если сбой задачи, перезапускать каждые 1 минуту» (попыток: 10);
- снимите «Запускать только от батареи» для ноутбука;
- вкладка «Триггеры»: «При входе в систему» (ваш пользователь);
- вкладка «Действия»: `start.ps1` (он пробрасывает код выхода, поэтому Task
  Scheduler видит сбой и перезапускает).

Логи работы — `logs/bot.log` (ротация 5×5 МБ), история запусков — в журнале
задач Task Scheduler. Сам бот переживает обрывы сети (long polling с ретраями).

## Тесты

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest
```

100 тестов покрывают: команды и `channel_post`, отсутствие reply, не-аудио
сообщения, неверные Chat/User ID, ошибки скачивания/FFmpeg/распознавания,
очистку временных файлов, дедупликацию, разбиение длинных текстов, выбор и
fallback устройства, оба движка. Telegram API и модели мокируются — токен не нужен.

---

## Ограничения Telegram Bot API (учтены в коде)

1. **Посты канала — это `channel_post`, а не `message`.** Зарегистрированы
   обработчики обоих типов; логика `/transcribe` общая.
2. **Нет API «получить сообщение по ID».** Исходное сообщение доступно только
   через `reply_to_message` в самом обновлении. Если Telegram не передал его,
   бот не имитирует успех, а объясняет, как правильно, и предлагает fallback
   (переслать аудио в личку бота).
3. **У постов канала нет `from_user`** (автор — канал): авторизация выполняется
   по allowlist канала. В группах обсуждения проверяется и пользователь.
4. **Скачивание файлов ботом ограничено 20 МБ** — жёсткое ограничение Bot API;
   проверяется до скачивания по `file_size`.
5. **В группах с privacy mode** команды доставляются, но для надёжной работы в
   группе обсуждения канала добавьте бота админом или выключите privacy mode
   у @BotFather (`/setprivacy` → Disable).
6. Повторная обработка одного сообщения блокируется до перезапуска/TTL
   (`DEDUP_TTL_MINUTES`) — намеренно, чтобы не гонять инференс повторно.

### Статус проверки (что и как проверено)

| Компонент | Статус |
|---|---|
| pytest- suite (100 тестов, все модули) | ✅ пройдено |
| Зависимости на Python 3.12 (совместимо с 3.11) | ✅ устанавливаются |
| E2E: ffmpeg (WAV 44.1k + OGG/Opus) → faster-whisper tiny CPU int8 | ✅ проверено локально (RTF 0.1–0.3) |
| check_environment.ps1, bot.py (ошибки конфигурации) | ✅ проверено |
| Сценарий «ответ в канале + /transcribe» на живом Telegram Bot API | ⏳ требует вашего токена — чеклист ниже |
| CUDA-режим на RTX 4060 | ⏳ не проверялся — включайте после CPU-сценария |

Чеклист live-проверки канала (5 минут): заполняете `.env` (токен, свой User ID)
→ `start.ps1` → личка бота: `/start`, голосовое → расшифровка → добавить бота
админом канала → пост + `/transcribe` ответом → ID канала из лога → в
`ALLOWED_CHAT_IDS` → повторить в канале → включать `cuda`.

## Решение типичных проблем

| Симптом | Причина / решение |
|---|---|
| `Ошибка конфигурации: BOT_TOKEN не задан` | нет `.env` — заполните (install.ps1 создаёт из шаблона) |
| Бот молчит в канале | бот не админ ИЛИ ID канала не в `ALLOWED_CHAT_IDS` (смотрите `logs/bot.log` — там ID) |
| «Команду /transcribe нужно отправить как ответ» при ответе | клиент не передал `reply_to_message` — используйте свежее приложение Telegram; либо fallback: аудио в личку |
| `❌ Не удалось обработать аудио (FFmpeg)` | FFmpeg не в PATH / битый файл — `ffmpeg -version`, `FFMPEG_PATH` |
| `⚠️ Аудио больше 19 МБ` | лимит Bot API (20 МБ) на скачивание ботами |
| «CUDA недоступна … переключаюсь на CPU» | нет cuDNN 9 для CTranslate2 — см. «CPU/GPU режимы» |
| Медленно на CPU | модель tiny/base; или включите GPU; или GigaAM |
| Русский текст без пунктуации | это норма для whisper — `STT_ENGINE=gigaam`, `GIGAAM_MODEL=v3_e2e_rnnt` |
| Первый запуск «завис» | скачивается модель (small ≈ 460 МБ) — ждите, смотрите лог |
| Кириллица в консоли | скрипты в UTF-8 BOM; логи пишутся в UTF-8 (`logs/bot.log`) |

## Лицензия и данные

Распознавание полностью локальное: аудио не покидают ваш компьютер, временные
файлы удаляются после каждой задачи, токен хранится только в `.env` (gitignored)
и вырезается из логов. Модели скачиваются один раз: whisper — с HuggingFace,
GigaAM — с CDN СберDevices (MIT).

---

# Часть 2. Перевод и озвучка (локальные, без облака)

## Команды

| Команда | Что делает |
|---|---|
| `/translate` (ответом на текст/PDF/TXT) | перевод EN→RU через Ollama (qwen2.5) с ИБ-глоссарием |
| `/translate <текст>` | перевод текста, написанного сразу после команды |
| `/translate <имя>` (ответом на источник) | перевод + озвучка голосом `<имя>` |
| `/writeid <имя>` (ответом на голосовое) | сохранить голосовой референс (клонирование XTTS, zero-shot) |
| `/setvoice` | голос по умолчанию для всех озвучек |
| `/voice`, `/voice <имя>` (ответом на текст) | озвучить русский текст |
| `/voices` | список сохранённых голосов |

Озвучка — **клонирование по сэмплу** (не обучение): 10–30 с чистой речи без музыки.
Референсы хранятся в `voices/<имя>.wav`.

## Инфраструктура

- **Ollama** (перевод): модель qwen2.5:7b, каталог `E:\ai-models\ollama-models`
  (переменная OLLAMA_MODELS / настройки GUI). Проверка: `GET /api/tags`.
- **XTTS-v2** (озвучка): venv `.venv-tts` (requirements-tts.txt — проверенная
  связка: coqui-tts 0.28 + **transformers 4.57.1** — 5.x ломает XTTS; numpy<2;
  torch cu126). Веса в `HF_HOME=E:\ai-models\huggingface`.
- Сеть: `TELEGRAM_PROXY` для Bot API; для HuggingFace избегаем xet
  (`HF_HUB_DISABLE_XET=1`) и работаем оффлайн после первой загрузки
  (`HF_HUB_OFFLINE=1` выставляется сервисом автоматически).

## Известные особенности Windows-сети

- hf-xet и httpx2 периодически обрываются — большие файлы качать с
  `HF_HUB_DISABLE_XET=1`; при нестабильности качать curl-ом (curl стабилен).
- Кеш HuggingFace нельзя переносить robocopy (ломает symlink'и снапшотов) —
  только пере-скачивание или ручная пересборка снапшота.
