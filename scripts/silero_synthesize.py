"""Синтез русской речи Silero v5 (CPU, автоударения и живая интонация).

Используется для «дикторской» озвучки (голоса не клонируются).
Запуск в .venv-tts:
    python scripts/silero_synthesize.py --text in.txt --out out.mp3 [--speaker xenia]

Голоса: xenia, eugene, aidar, baya, kseniya (v5_6_ru).
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CHUNK_CHARS = 220  # apply_tts ограничен ~930 символами; режем предложения


# Транслитерация латиницы для Silero v5_ru (a→а, b→б, c→ц, …)
LATIN_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "абцдефгхийклмнопкрстуввхуз" "АБЦДЕФГХИЙКЛМНОПКРСТУВВХУЗ",
)


def sanitize_for_silero(text: str) -> str:
    """Silero v5_ru принимает только кириллицу и базовую пунктуацию.

    Латиницу транслитерируем (остатки брендов/имён), прочие экзотические
    символы выбрасываем. Ударение U+0301 (комбинируемый акут) сохраняем —
    v5_6 умеет явные ударения поверх автоударений.
    """
    translated = text.translate(LATIN_MAP)
    allowed = "абвгдежзийклмнопрстуфхцчшщъыьэюяёАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯЁ\u0301"
    cleaned = "".join(
        ch if (ch in allowed or ch.isdigit() or ch in " .,!?;:-()«»—…\n") else " "
        for ch in translated
    )
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def split_sentences(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    chunks: list[str] = []
    current = ""
    for paragraph in text.splitlines():
        paragraph = paragraph.strip()
        if not paragraph:
            if current:
                chunks.append(current)
                current = ""
            continue
        for sentence in re.split(r"(?<=[.!?…])\s+", paragraph):
            candidate = (current + " " + sentence).strip() if current else sentence
            if len(candidate) > limit and current:
                chunks.append(current)
                current = sentence[:limit]
            else:
                current = candidate
    if current:
        chunks.append(current)
    return [c for c in chunks if c.strip()]


def run_ffmpeg(args: list[str]) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + args
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg: {result.stderr[-300:]}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--text", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--speaker", default="xenia")
    parser.add_argument("--device", default="auto", help="auto | cpu | cuda (auto = GPU, если есть)")
    args = parser.parse_args()

    text = Path(args.text).read_text(encoding="utf-8").strip()
    if not text:
        print("ERROR: пустой текст")
        return 1
    chunks = split_sentences(text)
    print(f"CHUNKS={len(chunks)}", flush=True)

    from silero import silero_tts
    import soundfile as sf
    import torch

    model, _ = silero_tts(language="ru", speaker="v5_6_ru")
    if args.device == "cuda" or (args.device == "auto" and torch.cuda.is_available()):
        model.to("cuda")  # ~x18 быстрее CPU на RTX-классе
        print("DEVICE=cuda", flush=True)
    else:
        torch.set_num_threads(max(2, torch.get_num_threads() or 4))
        print("DEVICE=cpu", flush=True)

    with tempfile.TemporaryDirectory(prefix="silero_") as tmp:
        tmp_path = Path(tmp)
        # Паузы: 0.25 с между предложениями одного абзаца, 0.7 с между абзацами —
        # «повествование дышит», важные места не склеиваются
        import subprocess as _sp

        def silence(seconds: float) -> Path:
            out = tmp_path / f"sil_{int(seconds * 1000):04d}.wav"
            _sp.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", str(seconds), str(out)],
                check=True, capture_output=True,
            )
            return out

        pause_short = silence(0.25)
        pause_long = silence(0.7)

        wav_files: list[Path] = []
        prev_paragraph_end = True
        for index, chunk in enumerate(chunks, start=1):
            out_wav = tmp_path / f"chunk_{index:05d}.wav"
            text_in = sanitize_for_silero(chunk)
            try:
                audio = model.apply_tts(text=text_in, speaker=args.speaker, sample_rate=48000)
            except ValueError:
                # Таблицы цифр и обрывки без букв вслух не читаются — пропускаем.
                # Иначе чистим всё некириллическое и пробуем ещё раз; не выходим.
                import re as _re

                cleaned = _re.sub(r"[^абвгдежзийклмнопрстуфхцчшщъыьэюяё .,!?-]", " ", text_in)
                cleaned = _re.sub(r"\s+", " ", cleaned).strip()
                letters = sum(ch.isalpha() for ch in cleaned)
                if letters < 5:
                    print(f"SKIP chunk {index}: нет слов (таблица/цифры)", flush=True)
                    continue
                try:
                    audio = model.apply_tts(text=cleaned, speaker=args.speaker, sample_rate=48000)
                except ValueError:
                    print(f"SKIP chunk {index}: модель отказалась: {cleaned[:80]!r}", flush=True)
                    continue
            sf.write(str(out_wav), audio.numpy(), 48000)
            if wav_files:
                wav_files.append(pause_long if prev_paragraph_end else pause_short)
            wav_files.append(out_wav)
            prev_paragraph_end = chunk.endswith((".", "!", "?"))
            print(f"DONE {index}/{len(chunks)}", flush=True)

        listing = tmp_path / "list.txt"
        listing.write_text("\n".join(f"file '{w.as_posix()}'" for w in wav_files), encoding="utf-8")
        joined = tmp_path / "joined.wav"
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
        run_ffmpeg(["-i", str(joined), "-ar", "44100", "-ac", "1", "-b:a", "48k", str(args.out)])

    print(f"OK {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
