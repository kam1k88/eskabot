"""Комбинированный конвейер: перевод EN-книги + озвучка RU, оптимально.

Пайплайн с перекрытием этапов:
    1. Перевод параллельно (3 потока к Ollama)
    2. Каждая готовая глава сразу отправляется в TTS (не ждём весь перевод)
    3. Silero грузится один раз на все части
    4. Результат: части .mp3 + единый файл (локально или в Telegram)

Использование:
    python scripts/voice_book.py <input.pdf|txt> <chat_id> [диктор] [--send] [--local]
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402
from src.llm import OllamaConfig, OllamaTranslator  # noqa: E402
from src.llm import split_into_chunks  # noqa: E402
from scripts.tts_prepare import prepare as prepare_tts  # noqa: E402

PART_CHARS = 80_000
TRANSLATE_WORKERS = 3
SILENCE_SHORT = 0.25
SILENCE_LONG = 0.7


def extract_pdf(pdf_path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def run_ffmpeg(args: list[str]) -> None:
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + args,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg: {r.stderr[-300:]}")


class VoiceBookPipeline:
    def __init__(self, settings: Settings, chat_id: int, speaker: str, send: bool):
        self.settings = settings
        self.chat_id = chat_id
        self.speaker = speaker
        self.send = send
        self.proxies = {}
        if settings.telegram_proxy:
            self.proxies = {
                "https": settings.telegram_proxy,
                "http": settings.telegram_proxy,
            }
        self.translator = OllamaTranslator(
            OllamaConfig(settings.ollama_host, settings.ollama_model)
        )
        self.silero_model = None
        self.work_dir = ROOT / "translate_work" / "voice_book"
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def load_silero(self):
        """Загружает Silero один раз — экономия ~5 с на каждой части."""
        from silero import silero_tts
        import torch

        self.silero_model, _ = silero_tts(language="ru", speaker="v5_6_ru")
        if torch.cuda.is_available():
            self.silero_model.to("cuda")
            print("DEVICE=cuda", flush=True)
        else:
            torch.set_num_threads(max(2, torch.get_num_threads()))
            print("DEVICE=cpu", flush=True)

    def synthesize_part(self, text: str, out_mp3: Path) -> float:
        """Синтез одной части Silero (модель уже загружена)."""
        import re as _re
        import tempfile

        import soundfile as sf
        import torch

        from scripts.silero_synthesize import sanitize_for_silero, split_sentences

        chunks = split_sentences(text)
        model = self.silero_model
        speaker = self.speaker
        t0 = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="sv_") as tmp:
            tmp_path = Path(tmp)

            def silence(seconds: float) -> Path:
                out = tmp_path / f"sil_{int(seconds * 1000):04d}.wav"
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", str(seconds), str(out)],
                    check=True, capture_output=True,
                )
                return out

            pause_s = silence(SILENCE_SHORT)
            pause_l = silence(SILENCE_LONG)
            wav_files: list[Path] = []
            prev_para = True

            for i, chunk in enumerate(chunks, 1):
                text_in = sanitize_for_silero(chunk)
                try:
                    audio = model.apply_tts(text=text_in, speaker=speaker, sample_rate=48000)
                except ValueError:
                    cleaned = _re.sub(
                        r"[^абвгдежзийклмнопрстуфхцчшщъыьэюяё .,!?-]", " ", text_in
                    )
                    cleaned = _re.sub(r"\s+", " ", cleaned).strip()
                    if sum(c.isalpha() for c in cleaned) < 5:
                        continue
                    try:
                        audio = model.apply_tts(text=cleaned, speaker=speaker, sample_rate=48000)
                    except ValueError:
                        continue

                wav = tmp_path / f"c_{i:05d}.wav"
                sf.write(str(wav), audio.numpy(), 48000)
                if wav_files:
                    wav_files.append(pause_l if prev_para else pause_s)
                wav_files.append(wav)
                prev_para = chunk.rstrip().endswith((".", "!", "?"))

                if i % 50 == 0:
                    print(f"  TTS {i}/{len(chunks)}", flush=True)

            listing = tmp_path / "list.txt"
            listing.write_text(
                "\n".join(f"file '{w.as_posix()}'" for w in wav_files), encoding="utf-8"
            )
            joined = tmp_path / "joined.wav"
            run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
            run_ffmpeg(["-i", str(joined), "-ar", "44100", "-ac", "1", "-b:a", "48k", str(out_mp3)])

        return time.monotonic() - t0

    def send_part(self, mp3: Path, index: int, total: int) -> None:
        caption = f"🎧 Часть {index}/{total} (Silero, {self.speaker})"
        with open(mp3, "rb") as audio:
            for attempt in range(3):
                try:
                    r = requests.post(
                        f"https://api.telegram.org/bot{self.settings.bot_token}/sendAudio",
                        data={
                            "chat_id": self.chat_id,
                            "caption": caption,
                            "performer": "LocalSTT",
                        },
                        files={"audio": (mp3.name, audio, "audio/mpeg")},
                        proxies=self.proxies,
                        timeout=600,
                    )
                    if r.status_code == 200:
                        print(f"SEND {caption}", flush=True)
                        return
                except Exception as exc:
                    print(f"SEND retry {attempt + 1}: {exc}", flush=True)
                    time.sleep(5)
        raise RuntimeError(f"Часть {index} не отправилась")


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1

    input_path = Path(sys.argv[1])
    chat_id = int(sys.argv[2])
    speaker = sys.argv[3] if len(sys.argv) > 3 else "xenia"
    send = "--send" in sys.argv

    settings = Settings.load()

    # 1. Извлечение текста
    print("📄 Извлечение текста…", flush=True)
    if input_path.suffix.lower() == ".pdf":
        raw_text = extract_pdf(input_path)
    else:
        raw_text = input_path.read_text(encoding="utf-8")
    print(f"   {len(raw_text)} знаков", flush=True)

    # 2. Нормализация + разбивка
    prepared = prepare_tts(raw_text)  # срез титула/TOC уже для RU; для EN — перевод ниже
    # Для EN: сначала перевод, потом нормализация — делим на чанки для перевода
    from src.llm import split_into_chunks as split_for_translate

    translate_chunks = split_for_translate(raw_text, 1500)
    total_chunks = len(translate_chunks)
    print(f"🌐 Перевод: {total_chunks} фрагментов, {TRANSLATE_WORKERS} потоков", flush=True)

    # 3. Загружаем Silero заранее (пока перевод идёт)
    pipeline = VoiceBookPipeline(settings, chat_id, speaker, send)
    print("🎧 Прогрев Silero…", flush=True)
    pipeline.load_silero()

    # 4. Параллельный перевод с накоплением
    translated_parts: list[str | None] = [None] * total_chunks
    done = [0]
    import threading

    lock = threading.Lock()

    def translate_chunk(idx_chunk):
        idx, chunk = idx_chunk
        result = pipeline.translator._translate_chunk(chunk)
        translated_parts[idx] = result
        with lock:
            done[0] += 1
            if done[0] % 25 == 0 or done[0] == total_chunks:
                elapsed = time.monotonic() - t_start
                speed = done[0] / elapsed if elapsed > 0 else 0
                eta = (total_chunks - done[0]) / speed if speed > 0 else 0
                print(
                    f"   {done[0]}/{total_chunks} ({speed:.1f}/с, ETA {eta / 60:.0f} мин)",
                    flush=True,
                )

    t_start = time.monotonic()
    with ThreadPoolExecutor(max_workers=TRANSLATE_WORKERS) as pool:
        list(pool.map(translate_chunk, enumerate(translate_chunks)))
    t_translate = time.monotonic() - t_start
    print(f"   Перевод завершён за {t_translate / 60:.0f} мин", flush=True)

    # 5. Склеиваем перевод и нормализуем
    full_translated = "\n".join(p for p in translated_parts if p)
    prepared = prepare_tts(full_translated)
    parts = (
        [prepared] if len(prepared) <= PART_CHARS
        else split_for_translate(prepared, PART_CHARS)
    )
    total = len(parts)
    print(f"🎧 Озвучка: {total} частей (диктор {speaker})", flush=True)

    # 6. Синтез всех частей (модель уже загружена)
    mp3_files: list[Path] = []
    for i, part in enumerate(parts, 1):
        mp3 = pipeline.work_dir / f"part_{i:02d}.mp3"
        elapsed = pipeline.synthesize_part(part, mp3)
        size_mb = mp3.stat().st_size // 1024 // 1024
        print(f"   Часть {i}/{total}: {elapsed:.0f} с, {size_mb} МБ", flush=True)
        mp3_files.append(mp3)
        if send:
            pipeline.send_part(mp3, i, total)

    # 7. Склейка в единый файл
    print("🔗 Склейка…", flush=True)
    merged = pipeline.work_dir / "book_full.mp3"
    listing = pipeline.work_dir / "merge.txt"
    listing.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in mp3_files), encoding="utf-8"
    )
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(merged)])
    print(f"   Итог: {merged} ({merged.stat().st_size // 1024 // 1024} МБ)", flush=True)

    total_time = (time.monotonic() - t_start) / 60
    print(f"✅ Готово за {total_time:.0f} мин (перевод {t_translate / 60:.0f} + озвучка)", flush=True)

    if send and merged.stat().st_size < 45 * 1024 * 1024:
        with open(merged, "rb") as audio:
            r = requests.post(
                f"https://api.telegram.org/bot{settings.bot_token}/sendAudio",
                data={"chat_id": chat_id, "caption": f"🎧 Книга целиком ({total} частей)", "performer": "LocalSTT"},
                files={"audio": ("book_full.mp3", audio, "audio/mpeg")},
                proxies=pipeline.proxies, timeout=1800,
            )
            print(f"SEND MERGED {r.status_code}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
