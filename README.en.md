# 🤖 Eskabot (Comrade Major) is a local-first assistant with a single output for the entire Telegram group (text + voice + images + AI character).

[![CI](https://github.com/kam1k88/eskabot/actions/workflows/ci.yml/badge.svg)](https://github.com/kam1k88/eskabot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

🇷🇺 [Русская версия](README.md)

**Mirrors:** [GitHub](https://github.com/kam1k88/eskabot) · [GitVerse](https://gitverse.ru/kam1k/eskabot) · security reports — [SECURITY.md](SECURITY.md)

![bot demo: voice messages → /transcribe → /last day → /writeid (voice clone) → /translate on a 300-page PDF → 10 hours of audio in your own voice](docs/assets/demo.gif)

*Four steps from one chat's life (53 s): voice → text, a digest of the day, a voice clone from a single voice message, a 300-page book → 10 hours of audio in your own voice. The chat itself is in Russian.*

![bot demo: live conversation — people address Eska with @, she answers each one in her own way and runs a web search herself; then the bot DM: /transcribe, /last day, history backfill via /feed](docs/assets/demo_chat.gif)

*Live dialogue and the DM (51 s): people address Eska with `@` — she answers each person in her own way, remembers what the chat is about and goes to the web herself; then the same tools in the bot's DMs — `/transcribe`, `/last day`, backfilling the history by forwarding messages with `/feed`.*

▶️ [Voiced video — 2 minutes on YouTube](https://youtube.com/shorts/_Rt00YcRyT4): the same six steps, narrated by the local Silero speaker (Russian).

This is **not “a personal GPT for one user” — it's a shared runtime of one local LLM for the whole Telegram group**: everyone works through a single instance, so nobody pays separate cloud subscriptions or juggles browser tabs. One bot on your machine — and every group member gets:

- 🗓 **a summary of the whole chat** — `/last` folds the conversation into one answer: texts, voice messages and images together — topics, decisions, open questions;
- 🐍 **an AI persona** — “one more participant” in the conversation: like a GPT assistant, only shared and with a character — answers when addressed, remembers the thread, argues, jokes;
- 🎙 **voice messages** — transcription by a local whisper;
- 📝 **text and documents** — EN→RU translation with an infosec glossary, text-to-speech, including a clone of your own voice;
- 🖼 **images** — captioned by a local vision model (memes, screenshots, photos);
- 🌐 **the internet** — keyless web search when you ask for it.

All of it also works **in the bot's DMs** — the same features privately, without cluttering the group chat (for the owner, the allowlist and group admins). To give the bot the context it never saw, feed its history in three steps: send it `/feed` in DMs → forward messages from the group → close with `/feed off`. Forwarding — rather than copy-pasting text — keeps the author, date and attachments exactly as Telegram recorded them; everything lands in the history in chronological order, and duplicates are dropped.

Under the hood it is **not one smart LLM but a cascading agent for a home PC**: the orchestrating bot calls small specialized models one after another — whisper for speech, a vision model for images, a compact LLM for text and search, TTS for voice. Each is small, so the whole cascade runs on an ordinary home computer with a single 8 GB GPU.

**Everything runs locally.** No external APIs, no generation on someone else's servers: voice, images, chats and documents never leave your machine (local-first). The only thing that goes out is the text of a search query — and only when you ask for a search. Stack: faster-whisper, Ollama (YandexGPT-5-Lite + qwen2.5-vl), Silero v5, XTTS-v2, ddgs. Tested on: Windows 11, Ryzen 5 7400F, 16 GB RAM, RTX 4060 8 GB. Linux/macOS supported (see install scripts).

## 🧬 How it grew

Every feature answers a real request from the group, not a roadmap item:

1. **Voice transcription** — it started as a free (and better) alternative to the built-in one: local whisper, no limits, no subscriptions.
2. **A book into audio** — the group asked to translate a 300-page English infosec text into Russian and narrate it as an audiobook — in a voice cloned from a 20-second sample (XTTS).
3. **The `/last` digest** — for people who don't want to read/listen through 100+ new messages but need to grasp the current thread.
4. **Image captioning** — memes and screenshots stay part of the context: the whole conversation is understood, not just text.
5. **Eska** — “one more group member”: a shared friend with a configurable personality (`personas/*.md`) who can back a constructive argument, liven up a dying chat, or just banter.
6. **Web search** — so nobody googles alone anymore: a “find…” in the group chat puts everyone on the same page, links included.

## ⚡ Command cheat sheet

| Command | What it does |
|---|---|
| `/help` · `/start` | menu of all commands |
| `/transcribe` | transcribe a voice message / audio — reply to it |
| `/last [hour\|day\|N]` | chat digest: texts + voice + images |
| `/feed` → `/feed off` | backfill history by forwarding messages (bot DM) |
| `@yourbot <question>` or `/eska` | ask the AI persona (sassy, remembers the thread, no lectures) |
| `/web <query\|question\|URL>` | web search: links · a question — an answer from sources · a URL — reads the page |
| `/translate [voice]` | EN→RU translation of text/PDF/TXT; with a voice name — speak it too |
| `/voice [name]` | speak text or a document (cloned or stock voice) |
| `/writeid <name>` | save a voice clone from a 10–30 s sample |
| `/setvoice` · `/voices` · `/test [name]` | default voice · library · test phrase |
| `/chapters` | split a PDF/TXT into chapters (ZIP of markdown) |
| `/restart` · `/stop` | restart · full stop |

Without commands: voice in the bot DM → transcription; any text in DM (or a bare @mention in a group) → command menu.

**Two ways to talk.** Tools are invoked with slash commands — the full list is in `/help`. To talk to Eska as a participant of the conversation, without commands, address her with `@`:
- `@yourbot <question>` — an answer from context: Eska sees the last **60 messages** of the chat — texts, voice transcripts, image captions, web findings and her own past replies;
- `@yourbot <question>` **as a reply to a message** — the same, plus Eska explicitly sees the message you are asking about.

> ⚠️ The UI language of the bot itself is Russian; LLM output follows the persona file. PRs for localization are welcome.

---

## Features

### 📸 Stills from the demos

The demos are at the top of the README; here are three stills at a larger size:

| Voice transcription | `/last` digest | Eska in the group |
|---|---|---|
| ![transcription](docs/assets/example_transcribe.png) | ![digest](docs/assets/example_digest.png) | ![persona](docs/assets/example_persona.png) |

*(stylized examples based on real usage — no real names or screenshots; rebuilt with `python scripts/make_examples.py`, `python scripts/make_demo_gif.py`)*

### 🔊 Listens — speech-to-text (ASR)
- faster-whisper (small/int8/CPU, <1 s cold start from a local cache); pluggable engines (`STT_ENGINE=whisper|gigaam`)
- Formats: OGG/Opus, MP3, WAV, M4A; limits — 20 MB (Bot API) and a configurable duration

### 🖼 Sees — image captioning (vision)
- `OLLAMA_VISION_MODEL=qwen2.5vl:3b` (~3.2 GB, fits in 8 GB VRAM) — captions out of the box
- Auto-recovery from inference crashes (HTTP 500 on specific images): 8 px white pad + runner reload + retry
- VRAM management: the vision model is unloaded before the text model — they don't fit together

### 🗓 Remembers — chat digest `/last`
- `/last` — summary of the last 100 messages; `/last hour` / `/last day`; `/last 500` — last N (up to 1000)
- **Voice is transcribed**, **images are captioned** — both cached forever (re-runs don't re-analyze)
- The digest is built by a local LLM: key topics, decisions, open questions + a **“👥 Participants”** block with each speaker's mood inferred from tone
- History is recorded by middleware into `data/chat_history.jsonl` and survives restarts (5000-entry ring buffer)
- For full group history disable the bot's privacy mode: @BotFather → `/setprivacy` → Disable → re-add the bot
- `/feed` (bot DM) — **manual history backfill** in three steps: 1) send `/feed` — starts a session; 2) forward messages from the group (text, voice, photos, in batches) — by forwarding, not by copy-pasting text: this keeps the author, date and attachments; everything lands in the group's history in chronological order, duplicates are filtered; 3) send `/feed off` — the bot closes the session and reports how many were added and how many duplicates were skipped
- **Telethon (MTProto) export**: with my.telegram.org keys the bot reads the group's full old history too

### 🐍 Talks — Eska + web search
- In a group: **`@yourbot <text>`** (or `/eska <text>`) — the reply lands as a reply to your message. This is not a tool but a participant of the conversation: tools are invoked with slash commands (`/help`), `@` is for talking
- **How much context she sees**: the last 60 entries of the chat history — texts, voice transcripts, image captions, web search findings. If you address her **as a reply to a message**, she additionally gets that very message on its own — and answers exactly that
- **Thread memory**: the context includes recent messages (texts, voice transcripts, image captions) **including her own past replies** — follow-ups (“more details”) expand the previous answer; verbatim self-repetition is banned (similarity detector included)
- **No lectures, no canned refusals** — she argues, supports good ideas, helps find solutions
- **The persona is an external file**: `personas/*.md` wired via `ESKA_PERSONA` in `.env` (neutral `personas/default.md` by default). Write your own text — get your own character: favorites and foes, tone, debating style. `personas/eska.md` is a personal example (with made-up names). Name a file with real names `personas/<name>.local.md` — those never reach git
- **Eska decides herself whether a search is needed**: a quick call to the same LLM (~0.1–0.4 s) looks at the tail of the conversation and answers “YES: search query” / “NO” — so a follow-up like “and what about Riot?” becomes `Riot games hotfix schedule`, while “tell me more” never triggers a search. If she still says “no info”, the bot searches on its own and asks again
- **`/web` is search woven into the dialogue**: `/web <question>` — an answer from sources (dates, numbers, links), `/web <URL>` — the bot reads the whole page; findings are written into the chat history tagged “web search”, so Eska, the next `/web` and the `/last` digest build on what was already found instead of searching again
- `ddgs` (DuckDuckGo, no API keys) via `TELEGRAM_PROXY`: a fallback backend, a 15-minute cache, relevance ranking. A network failure is not hidden — Eska honestly adds “(web search is unavailable right now — answering from memory)”

### 🗣 Speaks — EN→RU translation (infosec domain)
- `/translate` replying to text/PDF/TXT — translation via **Ollama YandexGPT-5-Lite** (`yagpt-lite`) with an infosec glossary (attack surface, underwriting, reinsurance, CRQ…)
- `/translate <text>` — translate inline; `/translate <voice name>` — translate **+ speak**
- Latin-free output: names/brands/abbreviations are transliterated (Lloyd's → Ллойдс); phones/years/clock time stay digits — TTS expands them
- Whole books: ~780k chars in ~40 minutes, output **per chapter** (.md); automatic chapter splitting

### 🎧 Voices — two TTS engines
| | Silero v5.6 (stock voices) | XTTS-v2 (clones) |
|---|---|---|
| Voices | xenia, kseniya, baya, eugene, aidar | any, from a 10–30 s sample |
| Strength | reference-grade Russian, ×18 realtime | your timbre and manner |
| Hardware | CPU/GPU | GPU (long texts — 2 processes, ~3–4× realtime) |

- **Pre-synthesis normalization** (both engines): anglicisms/abbreviations → Russian transcription; **phones read group-wise the way people say them**; years as ordinals; clock time and percentages in words; title pages/TOCs/tables/links stripped; 0.25/0.7 s pauses
- English text is read in English (XTTS is multilingual)
- ≤100k chars — assembled into **one mp3** automatically; bigger books — a **Telethon uploader** up to 2 GB on your behalf (Bot API caps bots at 50 MB)
- `scripts/book_pipeline.py` — a resumable pipeline: EN PDF → txt parts → translation → XTTS/Silero → bot delivery in ≤48 MB chunks (a crash loses nothing)

### 🛠 Management & access
- `/restart` — kill duplicates and come back up; `/stop` — full stop
- **Admins of allowed groups** get access automatically (`ALLOW_GROUP_ADMINS`)
- The bot brings `ollama serve` back up after a machine reboot and survives proxy hiccups (send retries)

---

## Install

Requirements: Python 3.11+, FFmpeg in PATH, an NVIDIA GPU (optional), ≈17 GB of disk (≈11 GB of models + ≈5 GB for two Python environments; the pip cache adds ≈3 GB more). Windows and Linux/macOS.

**Windows:**
```powershell
git clone <this-repo> && cd eskabot
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
copy .env.example .env   # fill it in (see below)
```

**Linux/macOS:**
```bash
git clone <this-repo> && cd eskabot
bash scripts/install.sh
cp .env.example .env   # fill it in (see below)
```

**Telegram**: create a bot via @BotFather (`/newbot`), add it to your group; for full `/last` history disable privacy mode (`/setprivacy` → Disable → re-add). Your user ID — from @userinfobot.

**TTS stack** — a separate venv:
```bash
python -m venv .venv-tts
.venv-tts/bin/pip install -r requirements-tts.txt   # Windows: .venv-tts\Scripts\...
```
The proven combo: torch 2.x +cu126, coqui-tts 0.28, **transformers==4.57.1 exactly** (5.x breaks XTTS), numpy<2, silero.

**Ollama (the LLM part)**: install [Ollama](https://ollama.com) (set `OLLAMA_MODELS` if you need a custom model directory), then:
```bash
ollama pull hf.co/yandex/YandexGPT-5-Lite-8B-instruct-GGUF:Q4_K_M   # translator (translate/summarize/persona)
ollama create yagpt-lite -f scripts/yagpt-lite.Modelfile             # fixed chat template (required!)
ollama pull qwen2.5vl:3b                                             # vision captions
```
In `.env`: `OLLAMA_HOST`, `OLLAMA_MODEL=yagpt-lite`, `OLLAMA_VISION_MODEL=qwen2.5vl:3b`.

**Telethon (history + files >50 MB)**: keys from my.telegram.org → `.env` (`TELEGRAM_API_ID/HASH`) → run `scripts/telethon_login.py` once.

Web search needs nothing extra: `ddgs` comes from `requirements.txt`; you only need `TELEGRAM_PROXY` if api.telegram.org is blocked in your network.

## Run

```bash
bash scripts/start.sh          # Linux/macOS
powershell -ExecutionPolicy Bypass -File scripts\start.ps1   # Windows
```

Logs — `logs/bot.log`. For autostart: Task Scheduler (trigger “At log on”, action `start.ps1`) or a systemd unit on Linux.

## Configuration (.env)

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | — | token from @BotFather |
| `ALLOWED_USER_IDS` | — | user IDs, comma-separated (required) |
| `ALLOWED_CHAT_IDS` | — | group/channel IDs; empty = DM only |
| `ALLOW_GROUP_ADMINS` | `false` | admins of allowed groups get access automatically |
| `TELEGRAM_PROXY` | — | proxy for Bot API and web search (e.g. `http://127.0.0.1:10809`) |
| `STT_ENGINE` | `whisper` | `whisper` \| `gigaam` |
| `WHISPER_MODEL / _DEVICE / _COMPUTE_TYPE / _LANGUAGE` | small / cpu / int8 / ru | recognition settings |
| `OLLAMA_HOST / OLLAMA_MODEL` | 127.0.0.1:11434 / qwen2.5:7b | local LLM (translate/digest/persona) |
| `OLLAMA_VISION_MODEL` | — | vision model for captions (e.g. `qwen2.5vl:3b`); empty = off |
| `SILERO_SPEAKER` | `xenia` | default stock voice |
| `ESKA_PERSONA` | `personas/default.md` | AI persona file (your character = your .md) |
| `TTS_PYTHON / TTS_HOME / HF_HOME` | — | TTS venv and model caches (unset = default directories) |
| `VOICES_DIR` | `voices` | voice clone library |
| `MAX_TRANSLATE_CHARS` | 60000 | translation input limit |
| `MAX_TTS_CHARS` | 80000 | chunk size for long books |
| `TELEGRAM_API_ID / _HASH` | — | my.telegram.org keys: >50 MB uploader + `/last` history |
| Full list | | see `.env.example` with comments |

## Project structure

```
eskabot/
├── bot.py                  # entry point (+ auto-start of ollama serve)
├── config.py               # .env validation → Settings
├── personas/               # AI persona files (default.md — neutral, eska.md — sassy;
│                          #  yours = your own .md; private — *.local.md, not in git)
├── src/
│   ├── telegram_handler.py # commands, task queue, /last, /feed, the AI persona
│   ├── chat_history.py     # chat history: ring buffer + jsonl persistence
│   ├── history_fetch.py    # history export via MTProto (Telethon)
│   ├── transcription.py    # ASR pipeline: download → ffmpeg → model
│   ├── audio_processor.py  # ffprobe/ffmpeg: limits, WAV 16k, OGG/Opus, concat
│   ├── model_manager.py    # single model load, device/fallback
│   ├── stt_engine.py       # ASR engines: WhisperEngine, GigaAMEngine
│   ├── llm.py              # Ollama: translation, chat(), describe_image(), unloads
│   ├── glossary_ib.py      # infosec glossary + few-shot
│   ├── tts_service.py      # Silero/XTTS routing, parallel XTTS ×2
│   ├── websearch.py        # web search (ddgs): "is a search needed" router, page reading, cache
│   ├── docsplit.py         # documents → chapters
│   ├── big_upload.py       # >50 MB uploader (Telethon)
│   ├── security.py         # allowlist + group admins, deduplication
│   └── logger.py           # log rotation + token scrubbing
├── scripts/                # install/start (.ps1 + .sh), TTS synth, book pipeline, demo generators…
├── tests/                  # 234 pytest (Telegram/models mocked)
├── .github/workflows/ci.yml      # CI: GitHub Actions (3.11/3.12)
└── .gitverse/workflows/ci.yaml   # CI: GitVerse
```

## Tests

```bash
.venv/bin/python -m pip install -r requirements-dev.txt   # Windows: .venv\Scripts\...
.venv/bin/python -m pytest
```
182 tests: commands and `channel_post`, authorization, dedup and transcript caching, numbers/translit in tts_prepare, download/FFmpeg/model errors, network retries, web search (markers/format/failures), synthesis scripts.

## CI

Tests run automatically on every push — on both platforms:

- **GitHub Actions**: [.github/workflows/ci.yml](.github/workflows/ci.yml) — Python 3.11/3.12 matrix, pip cache, `pytest -q`
- **GitVerse CI**: [.gitverse/workflows/ci.yaml](.gitverse/workflows/ci.yaml) — system `python3`, venv, `pytest -q` (GitHub-compatible syntax, `.gitverse/workflows/`)

No CI secrets needed: all 234 tests mock Telegram, Ollama and search — the outside world is never touched.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Bot is silent | `/restart` (fixes duplicate-409); log — `logs/bot.log` |
| `/last` misses group messages | disable privacy: @BotFather → `/setprivacy` → Disable → re-add the bot |
| “Local translator unavailable” | the bot auto-starts `ollama serve`; check `OLLAMA_HOST`/`OLLAMA_MODEL` |
| “caption unavailable” card | some images crash inference — the bot retries with a pad; if frequent, try another `OLLAMA_VISION_MODEL` |
| “TTS stack not installed” | build `.venv-tts` per `requirements-tts.txt` (transformers==4.57.1!) |
| XTTS clone sounds flat | use a livelier reference; stock voices are better for long texts |
| `/web` or persona search finds nothing | check `TELEGRAM_PROXY`; DDG rate-limits bursts — retry in a minute |
| Files >50 MB / old history unavailable | set up Telethon keys (see above) |
| PowerShell scripts won't run | `powershell -ExecutionPolicy Bypass -File …` |

## ☕ Support the project

The project is non-commercial: no subscriptions, no paid features. If the bot proved useful, you can thank the author with any amount: [support via YooKassa](https://yookassa.ru/my/i/axPdrg8T9jo3/l) — open the link, enter the amount and your email, and YooKassa shows a QR code to pay from your bank app (the page is in Russian).

## License & privacy

**This repository's code is [MIT](LICENSE).**

Tokens and sessions live only in `.env`/`secrets/` (gitignored). Audio, images and text never leave the machine: recognition, vision, LLM and synthesis are local. The only outbound traffic is web search (DuckDuckGo via proxy) and Telegram itself.

**NOTICE — model licenses** (they concern the models, not this code): XTTS-v2 — CPML (non-commercial), Silero — CC-NC-BY, faster-whisper — MIT, GigaAM — MIT, qwen2.5(-vl) — Apache 2.0, YandexGPT-5-Lite — Yandex's license. Pick suitably licensed models for commercial use — the engines are pluggable.
