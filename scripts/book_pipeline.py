"""Возобновляемый конвейер: большой EN PDF → txt-части → перевод → озвучка → Telegram.

В отличие от voice_book.py (всё в памяти), каждый этап пишет результат на диск
и при повторном запуске пропускает уже готовое — сбой на 15-й части не теряет
первые 14.

    python scripts/book_pipeline.py <input.pdf|txt> <chat_id> [голос] [опции]

Голос: клон XTTS из voices/ (kam1k3, kam1k, doomeeg…) или диктор Silero
(xenia, eugene…). Части переведённого текста лежат локально:
translate_work/books/<книга>/en|ru|tts|mp3/.

Опции:
    --stage split|translate|voice|send|all   (по умолчанию all)
    --parts "2,5-7"                          обработать только эти части
    --part-chars 80000                       размер части, знаков
    --no-send                                озвучить локально, не отправлять
    --force-voice                            переозвучить (игнор готовых mp3)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402
from src.llm import OllamaConfig, OllamaTranslator, TranslationError  # noqa: E402
from src.llm import split_into_chunks  # noqa: E402
from scripts.book_to_audio import synth_part  # noqa: E402
from scripts.tts_prepare import prepare as prepare_tts  # noqa: E402
from scripts.voice_book import extract_pdf  # noqa: E402

PART_CHARS = 80_000  # ~90 мин аудио ≈ 30–35 МБ mp3 — гарантированно под лимит ТГ
TG_MAX_BYTES = 48 * 1024 * 1024  # запас от лимита бота 50 МБ
XTTS_WORKERS = 1  # XTTS на 8 ГБ VRAM — по одному процессу
SILERO_WORKERS = 2


def normalize_pdf_text(text: str) -> str:
    """Чинит артефакты PDF: переносы «exam-\\nple» и жёсткие переносы строк."""
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # разрыв слова переносом
    paragraphs: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        # внутри абзаца PDF ломает строки — склеиваем в одну
        joined = re.sub(r"\s*\n\s*", " ", block).strip()
        if joined:
            paragraphs.append(joined)
    return "\n\n".join(paragraphs)


def parse_parts(spec: str) -> list[int]:
    result: list[int] = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if "-" in item:
            a, b = item.split("-")
            result.extend(range(int(a), int(b) + 1))
        else:
            result.append(int(item))
    return sorted(set(result))


def send_audio(settings: Settings, proxies: dict, chat_id: int,
               mp3: Path, caption: str) -> None:
    with open(mp3, "rb") as audio:
        for attempt in range(3):
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{settings.bot_token}/sendAudio",
                    data={"chat_id": chat_id, "caption": caption, "performer": "LocalSTT"},
                    files={"audio": (mp3.name, audio, "audio/mpeg")},
                    proxies=proxies, timeout=600,
                )
                if r.status_code == 200:
                    return
                print(f"   SEND HTTP {r.status_code}: {r.text[:120]}", flush=True)
            except Exception as exc:
                print(f"   SEND retry {attempt + 1}: {exc}", flush=True)
                time.sleep(10)
    raise RuntimeError(f"не отправилось: {mp3.name}")


def split_large_mp3(mp3: Path, max_bytes: int) -> list[Path]:
    """Режет mp3 на сегменты ≤ max_bytes (по фреймам, без перекодирования)."""
    if mp3.stat().st_size <= max_bytes:
        return [mp3]
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(mp3)],
        capture_output=True, text=True,
    )
    duration = float(probe.stdout.strip())
    n_seg = mp3.stat().st_size // max_bytes + 1
    seg_time = duration / n_seg * 0.98  # запас на неравномерный битрейт
    pattern = mp3.with_name(mp3.stem + "_seg%02d.mp3")
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(mp3),
         "-f", "segment", "-segment_time", f"{seg_time:.1f}", "-c", "copy", str(pattern)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg segment: {r.stderr[-200:]}")
    return sorted(p for p in pattern.parent.glob(mp3.stem + "_seg*.mp3"))


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__)
        return 1
    input_path = Path(args[0])
    chat_id = int(args[1])
    voice = args[2] if len(args) > 2 else "xenia"
    opts = [a for a in sys.argv[1:] if a.startswith("--")]

    stage = "all"
    for opt in opts:
        if opt.startswith("--stage="):
            stage = opt.split("=", 1)[1]
    parts_spec = next((o.split("=", 1)[1] for o in opts if o.startswith("--parts=")), "")
    part_chars = int(next((o.split("=", 1)[1] for o in opts if o.startswith("--part-chars=")), PART_CHARS))
    no_send = "--no-send" in opts or stage == "voice"
    force_voice = "--force-voice" in opts

    settings = Settings.load()
    proxies = {}
    if settings.telegram_proxy:
        proxies = {"https": settings.telegram_proxy, "http": settings.telegram_proxy}

    use_xtts = (ROOT / "voices" / f"{voice}.wav").exists()
    engine = "XTTS" if use_xtts else "Silero"
    book = input_path.stem[:40]
    work = ROOT / "translate_work" / "books" / book
    for sub in ("en", "ru", "tts", "mp3"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    print(f"BOOK={book}, голос={voice} ({engine}), chat={chat_id}, этап={stage}", flush=True)

    # ------------------------------------------------------------------
    # Этап 1: SPLIT — исходник → EN txt-части
    # ------------------------------------------------------------------
    marker = work / "en" / ".done"
    if stage in ("all", "split"):
        en_parts = sorted((work / "en").glob("part_*.en.txt"))
        if marker.exists() and en_parts and stage != "split":
            print(f"1. SPLIT: уже готово ({len(en_parts)} частей)", flush=True)
        else:
            print("1. SPLIT: извлекаю текст…", flush=True)
            for old in (work / "en").glob("part_*.en.txt"):
                old.unlink()  # чистим прошлый сплит (мог измениться размер частей)
            raw = extract_pdf(input_path) if input_path.suffix.lower() == ".pdf" \
                else input_path.read_text(encoding="utf-8")
            raw = normalize_pdf_text(raw)
            blocks = split_into_chunks(raw, part_chars)
            for i, block in enumerate(blocks, 1):
                (work / "en" / f"part_{i:02d}.en.txt").write_text(block, encoding="utf-8")
            marker.write_text(str(len(blocks)), encoding="utf-8")
            print(f"   {len(raw)} знаков -> {len(blocks)} частей", flush=True)

    en_parts = sorted((work / "en").glob("part_*.en.txt"))
    if not en_parts:
        print("Нет EN-частей — сначала этап split.", flush=True)
        return 1
    total = len(en_parts)
    wanted = parse_parts(parts_spec) if parts_spec else list(range(1, total + 1))
    todo = [i for i in wanted if 1 <= i <= total]

    # ------------------------------------------------------------------
    # Этап 2: TRANSLATE — поочерёдно, каждый RU txt на диск (сбой = продолжить)
    # ------------------------------------------------------------------
    if stage in ("all", "translate"):
        translator = OllamaTranslator(
            OllamaConfig(settings.ollama_host, settings.ollama_model)
        )
        if not translator.ping():
            print(f"   Ollama/модель {settings.ollama_model} недоступна по {settings.ollama_host}", flush=True)
            return 2
        t0 = time.monotonic()
        chars_done = 0
        pending = [i for i in todo if not (work / "ru" / f"part_{i:02d}.ru.txt").exists()]
        print(f"2. TRANSLATE: {len(todo)} частей, осталось {len(pending)} "
              f"(модель {settings.ollama_model})", flush=True)
        for n, i in enumerate([i for i in todo if i in pending], 1):
            src = (work / "en" / f"part_{i:02d}.en.txt").read_text(encoding="utf-8")
            try:
                ru = translator.translate(src)
            except TranslationError as exc:
                print(f"   Часть {i}: ОШИБКА перевода — {exc}\n"
                      f"   Готовые части сохранены, перезапустите скрипт для продолжения.", flush=True)
                return 2
            (work / "ru" / f"part_{i:02d}.ru.txt").write_text(ru, encoding="utf-8")
            chars_done += len(src)
            elapsed = max(time.monotonic() - t0, 1)
            eta = (len(pending) - n) * elapsed / n / 60
            print(f"   {n}/{len(pending)}: часть {i} готова ({len(ru)} зн.), "
                  f"{chars_done / elapsed:.0f} зн./с, ETA {eta:.0f} мин", flush=True)

    # ------------------------------------------------------------------
    # Этап 3: VOICE — RU txt → подготовка → mp3 (клон XTTS или Silero)
    # ------------------------------------------------------------------
    if stage in ("all", "voice"):
        print(f"3. VOICE: {len(todo)} частей, движок {engine}", flush=True)
        t0 = time.monotonic()
        for n, i in enumerate(todo, 1):
            mp3 = work / "mp3" / f"part_{i:02d}.{voice}.mp3"
            if mp3.exists() and not force_voice:
                continue
            ru_file = work / "ru" / f"part_{i:02d}.ru.txt"
            if not ru_file.exists():
                print(f"   Часть {i}: нет перевода — пропуск", flush=True)
                continue
            tts_txt = work / "tts" / f"part_{i:02d}.tts.txt"
            tts_txt.write_text(prepare_tts(ru_file.read_text(encoding="utf-8")), encoding="utf-8")
            try:
                elapsed = synth_part(settings, tts_txt, mp3, voice)
            except RuntimeError as exc:
                print(f"   Часть {i}: ОШИБКА синтеза — {exc}", flush=True)
                continue
            print(f"   {n}/{total}: часть {i} озвучена за {elapsed:.0f} с, "
                  f"{mp3.stat().st_size // 1024 // 1024} МБ", flush=True)

    # ------------------------------------------------------------------
    # Этап 4: SEND — по порядку, кусками ≤48 МБ, отметки в sent.json
    # ------------------------------------------------------------------
    if stage in ("all", "send") and not no_send:
        sent_file = work / f"sent_{chat_id}_{voice}.json"
        sent: list[int] = []
        if sent_file.exists():
            sent = json.loads(sent_file.read_text(encoding="utf-8"))
        print(f"4. SEND: {len(todo)} частей, уже отправлено {len(sent)}", flush=True)
        for i in todo:
            if i in sent:
                continue
            mp3 = work / "mp3" / f"part_{i:02d}.{voice}.mp3"
            if not mp3.exists():
                print(f"   Часть {i}: нет mp3 — пропуск", flush=True)
                continue
            segments = split_large_mp3(mp3, TG_MAX_BYTES)
            for k, seg in enumerate(segments, 1):
                cap = f"🎧 Часть {i}/{total} ({engine}, {voice})"
                if len(segments) > 1:
                    cap += f" · сегмент {k}/{len(segments)}"
                send_audio(settings, proxies, chat_id, seg, cap)
                print(f"   SEND часть {i} сегм. {k}/{len(segments)} "
                      f"({seg.stat().st_size // 1024 // 1024} МБ)", flush=True)
                if seg is not mp3:
                    seg.unlink(missing_ok=True)  # временные сегменты убираем
            sent.append(i)
            sent_file.write_text(json.dumps(sent), encoding="utf-8")
        print(f"   Отправка завершена (локальные файлы сохранены в {work / 'mp3'})", flush=True)

    print("✅ Готово.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
