"""Полная озвучка русской книги с доставкой частей в Telegram.

Локальный конвейер (бот остаётся свободным):
    python scripts/book_to_audio.py <текст.txt> <chat_id> [диктор] [старт_с_части]

Части озвучиваются параллельно (несколько процессов Silero на GPU),
а отправляются строго по порядку номеров.
"""
from __future__ import annotations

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
from src.llm import split_into_chunks  # noqa: E402
from scripts.tts_prepare import prepare as prepare_tts  # noqa: E402

PART_CHARS = 80_000
WORKERS = 2  # параллельных процессов синтеза (3+ конкурируют за VRAM и падают)


def synth_part(settings: Settings, txt: Path, mp3: Path, speaker: str) -> float:
    """Озвучивает одну часть; возвращает время синтеза в секундах.
    Клон-голос (XTTS) или диктор (Silero) — определяется по файлу в voices/.
    """
    voices_dir = ROOT / "voices"
    voice_file = voices_dir / f"{speaker}.wav"
    use_xtts = voice_file.exists()

    env = {
        **os.environ,
        "TTS_HOME": str(settings.tts_home),
        "HF_HOME": str(settings.hf_home or ""),
        "COQUI_TOS_AGREED": "1",
        "HF_HUB_DISABLE_XET": "1",
        "HF_HUB_OFFLINE": "1",
    }
    script = "tts_synthesize.py" if use_xtts else "silero_synthesize.py"
    cmd = [str(settings.tts_python), "-u", str(ROOT / "scripts" / script),
           "--text", str(txt), "--out", str(mp3)]
    if use_xtts:
        cmd += ["--voice", str(voice_file)]
    else:
        cmd += ["--speaker", speaker, "--device", "auto"]

    t0 = time.monotonic()
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=7200, env=env,
    )
    if result.returncode != 0 or not mp3.exists():
        raise RuntimeError(f"часть не собралась: {(result.stdout or '')[-150:]}{(result.stderr or '')[-150:]}")
    return time.monotonic() - t0


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    text_file, chat_id = Path(sys.argv[1]), int(sys.argv[2])
    speaker = sys.argv[3] if len(sys.argv) > 3 else "xenia"
    parts_arg = sys.argv[4] if len(sys.argv) > 4 else ""  # "5" или "4,5,7-9"
    merge = "--merge" in sys.argv  # склеить части в один файл
    keep_local = "--keep-local" in sys.argv  # только собрать локально, ничего не отправлять

    settings = Settings.load()
    proxies = {}
    if settings.telegram_proxy:
        proxies = {"https": settings.telegram_proxy, "http": settings.telegram_proxy}

    raw = text_file.read_text(encoding="utf-8")
    prepared = prepare_tts(raw)
    blocks = (
        [prepared] if len(prepared) <= PART_CHARS else split_into_chunks(prepared, PART_CHARS)
    )
    total = len(blocks)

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

    wanted = parse_parts(parts_arg) if parts_arg else list(range(1, total + 1))
    todo = [(i, blocks[i - 1]) for i in wanted if 1 <= i <= total]
    print(f"BOOK: {len(raw)} знаков -> {total} частей (диктор {speaker}), "
          f"делаем: {[i for i, _ in todo]}, воркеров {WORKERS}", flush=True)

    work = ROOT / "translate_work" / "book_parts"
    work.mkdir(parents=True, exist_ok=True)
    for i, block in todo:  # пишем тексты заранее
        (work / f"part_{i:02d}.txt").write_text(block, encoding="utf-8")

    done: dict[int, Path] = {}
    failed: list[int] = []
    started_all = time.monotonic()

    def worker(item: tuple[int, str]) -> None:
        index, _ = item
        txt = work / f"part_{index:02d}.txt"
        mp3 = work / f"part_{index:02d}.mp3"
        try:
            elapsed = synth_part(settings, txt, mp3, speaker)
            done[index] = mp3
            print(f"SYNTH {index}/{total}: {elapsed:.0f} c, {mp3.stat().st_size // 1024 // 1024} МБ", flush=True)
        except Exception as exc:
            failed.append(index)
            print(f"SYNTH {index} FAILED: {exc}", flush=True)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(worker, todo))

    if keep_local:
        import subprocess as _sp

        existing = [done[i] for i in sorted(done) if done.get(i) and done[i].exists()]
        merged = ROOT / "translate_work" / f"book_full_{speaker}.mp3"
        listing = work / "local_merge.txt"
        listing.write_text("\n".join(f"file '{p.as_posix()}'" for p in existing), encoding="utf-8")
        r = _sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(merged)],
                    capture_output=True, text=True)
        if r.returncode == 0:
            print(f"LOCAL MERGED: {merged} ({merged.stat().st_size // 1024 // 1024} МБ)", flush=True)
        else:
            print(f"MERGE FAILED: {r.stderr[-200:]}", flush=True)
        return 0 if r.returncode == 0 else 2

    # Отправка строго по порядку
    if merge and done:
        import subprocess as _sp

        merged = work / "merged.mp3"
        listing = work / "merge_list.txt"
        listing.write_text(
            "\n".join(f"file '{str(done[i]) if i in done else ''}'"
                      for i in sorted(done) if i in done and done[i].exists()),
            encoding="utf-8",
        )
        # только существующие части, по порядку
        existing = [done[i] for i in sorted(done) if done.get(i) and done[i].exists()]
        listing.write_text("\n".join(f"file '{p.as_posix()}'" for p in existing), encoding="utf-8")
        r = _sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(merged)],
                    capture_output=True, text=True)
        if r.returncode == 0 and merged.exists() and merged.stat().st_size < 45 * 1024 * 1024:
            size_mb = merged.stat().st_size // 1024 // 1024
            with open(merged, "rb") as audio:
                resp = requests.post(
                    f"https://api.telegram.org/bot{settings.bot_token}/sendAudio",
                    data={"chat_id": chat_id,
                          "caption": f"🎧 Книга одним файлом ({len(existing)} частей, {size_mb} МБ, Silero {speaker})",
                          "performer": "LocalSTT"},
                    files={"audio": ("book_full.mp3", audio, "audio/mpeg")},
                    proxies=proxies, timeout=1800,
                )
            print(f"SEND MERGED {resp.status_code} ({size_mb} МБ)", flush=True)
            for p in existing:
                p.unlink(missing_ok=True)
            print(f"DONE за {(time.monotonic() - started_all) / 60:.0f} мин (merge)", flush=True)
            return 0

    for index, _ in todo:
        mp3 = done.get(index)
        if mp3 is None:
            print(f"SEND {index} SKIPPED (не собралась)", flush=True)
            continue
        caption = f"🎧 Книга, часть {index}/{total} (Silero, {speaker})"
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
                        print(f"SEND 200 {caption}", flush=True)
                        break
                except Exception as exc:
                    print(f"SEND RETRY {attempt + 1}: {exc}", flush=True)
                    time.sleep(10)
        mp3.unlink(missing_ok=True)
        (work / f"part_{index:02d}.txt").unlink(missing_ok=True)

    print(f"DONE за {(time.monotonic() - started_all) / 60:.0f} мин; ошибок: {len(failed)}", flush=True)
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
