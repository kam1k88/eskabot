"""Синтез русской речи XTTS-v2 (запускается в .venv-tts, отдельной от бота).

Использование:
    python scripts/tts_synthesize.py --text in.txt --out out.mp3 [--voice ref.wav]
        [--speaker "Ana Florence"] [--lang ru]

Особенности:
- текст режется на предложения (по ~220 знаков — оптимум качества XTTS);
- голос клонируется по референсу --voice (WAV 16 кГц, 10–30 с);
- без --voice используется встроенный диктор --speaker;
- чанки склеиваются ffmpeg-ом в итоговый mp3.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CHUNK_CHARS = 220
SAMPLE_RATE = 24024  # родная частота XTTS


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
    parser.add_argument("--text", required=True, help="файл с текстом (utf-8)")
    parser.add_argument("--out", required=True, help="итоговый mp3")
    parser.add_argument("--voice", default=None, help="WAV-референс для клонирования голоса")
    parser.add_argument("--speaker", default="Ana Florence", help="встроенный диктор XTTS")
    parser.add_argument("--lang", default="ru")
    args = parser.parse_args()

    text = Path(args.text).read_text(encoding="utf-8").strip()
    if not text:
        print("ERROR: пустой текст")
        return 1
    chunks = split_sentences(text)
    print(f"CHUNKS={len(chunks)}", flush=True)

    from TTS.api import TTS  # тяжёлый импорт — после парсинга аргументов

    # torchcodec (torchaudio на torch>=2.9) не находит FFmpeg-DLL на Windows —
    # подменяем загрузку референс-аудио на soundfile+scipy, без потери качества.
    try:
        import torch
        import TTS.tts.models.xtts as xtts_module
        from math import gcd
        from scipy.signal import resample_poly
        import soundfile as sf

        def _load_audio_soundfile(audiopath, sampling_rate):
            audio, lsr = sf.read(str(audiopath), dtype="float32", always_2d=True)
            audio = audio.mean(axis=1)
            if lsr != sampling_rate:
                g = gcd(int(lsr), int(sampling_rate))
                audio = resample_poly(audio, sampling_rate // g, lsr // g).astype("float32")
            return torch.from_numpy(audio).unsqueeze(0)

        xtts_module.load_audio = _load_audio_soundfile
        print("AUDIO LOADER: soundfile (patched)", flush=True)
    except Exception as exc:  # pragma: no cover
        print(f"AUDIO LOADER: штатный torchaudio ({exc})", flush=True)

    tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2")
    tts.to("cuda" if _cuda() else "cpu")

    with tempfile.TemporaryDirectory(prefix="xtts_") as tmp:
        tmp_path = Path(tmp)
        wav_files: list[Path] = []
        # Паузы как в Silero: 0.25 с между предложениями, 0.7 с между абзацами
        import subprocess as _sp

        def silence(seconds: float) -> Path:
            out = tmp_path / f"sil_{int(seconds * 1000):04d}.wav"
            _sp.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "anullsrc=r=24024:cl=mono", "-t", str(seconds), str(out)],
                check=True, capture_output=True,
            )
            return out

        pause_short = silence(0.25)
        pause_long = silence(0.7)
        prev_paragraph_end = True

        for index, chunk in enumerate(chunks, start=1):
            out_wav = tmp_path / f"chunk_{index:05d}.wav"
            # XTTS не понимает явные ударения U+0301 — вырезаем (в отличие от Silero)
            chunk_text = chunk.replace("\u0301", "")
            try:
                if args.voice and Path(args.voice).exists():
                    tts.tts_to_file(
                        text=chunk_text, language=args.lang,
                        speaker_wav=str(args.voice), file_path=str(out_wav),
                    )
                else:
                    tts.tts_to_file(
                        text=chunk_text, language=args.lang,
                        speaker=args.speaker, file_path=str(out_wav),
                    )
            except Exception as exc:
                print(f"ERROR в чанке {index}/{len(chunks)}: {exc}", flush=True)
                raise
            if wav_files:
                wav_files.append(pause_long if prev_paragraph_end else pause_short)
            wav_files.append(out_wav)
            prev_paragraph_end = chunk.rstrip().endswith((".", "!", "?"))
            print(f"DONE {index}/{len(chunks)}", flush=True)

        # Склейка чанков -> единый wav -> mp3
        listing = tmp_path / "list.txt"
        listing.write_text(
            "\n".join(f"file '{w.as_posix()}'" for w in wav_files), encoding="utf-8"
        )
        joined = tmp_path / "joined.wav"
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
        run_ffmpeg(["-i", str(joined), "-ar", "44100", "-ac", "1", "-b:a", "48k", str(args.out)])

    print(f"OK {args.out}", flush=True)
    return 0


def _cuda() -> bool:
    try:
        import torch

        return torch.cuda.is_available()
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
