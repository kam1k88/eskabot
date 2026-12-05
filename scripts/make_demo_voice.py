"""Озвучивает демо-ролик и собирает MP4 с дорожкой диктора.

Реплики привязаны к карточкам шагов: история проигрывается тем же режиссёром,
что и в make_demo_gif.py, запоминается момент каждой карточки — и на него
кладётся синтез. Голос — любой установленный движок: Silero (диктор, по
умолчанию xenia) через scripts/silero_synthesize.py или XTTS-v2 (клон по
--voice либо встроенный диктор по --speaker) через scripts/tts_synthesize.py.

Запуск (интерпретатор — любой с Pillow; движок запускается своим):
    .venv\\Scripts\\python.exe scripts\\make_demo_voice.py --engine silero
    .venv\\Scripts\\python.exe scripts\\make_demo_voice.py --voice voices\\my.wav
    .venv\\Scripts\\python.exe scripts\\make_demo_voice.py --speaker "Ana Florence"
    .venv\\Scripts\\python.exe scripts\\make_demo_voice.py --engine silero --sample

Готовые реплики кешируются в temp/demo_voice — повторная сборка с тем же
голосом меняет только видео. Нужен ffmpeg в PATH.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from demo_kit import Director, Step
from make_demo_gif import REPO_URL, _raw_frames, story_full

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "temp" / "demo_voice"
VIDEO_FPS = 25
END_HOLD = 6.5          # финальный титр: минимум, при необходимости удлиняется
LEAD = 0.3              # пауза после появления карточки до первой фразы
GAP = 0.25              # пауза между репликами, если предыдущая ещё договаривает
OVERRUN = 3.0           # на сколько реплике разрешено заехать на следующую карточку

# Что говорит диктор на каждом шаге (команды — как их произносят вслух)
NARRATION = [
    "Голосовые — в текст. Отвечаешь командой «транскрайб» на любое голосовое — "
    "и получаешь расшифровку. Всё распознаётся локально.",
    "Пропустил день? Одна команда — и бот сам расшифрует голосовые, посмотрит "
    "картинки и свернёт переписку в короткий дайджест.",
    "Но главное — Еска. Персонаж с характером и просто ещё один участник чата. "
    "Пиши ей через собаку: она помнит, кто есть кто, и отвечает каждому по-своему. "
    "Поддержит, съязвит, напомнит, что решили. А по фактам сама лезет в интернет "
    "и отвечает ссылками.",
    "Всё то же самое работает и в личке — когда не хочется засорять общий чат. "
    "А пропущенный контекст докармливается пересылкой: включил «фид», переслал "
    "сообщения из группы, выключил — и они встали в историю с настоящими авторами "
    "и датами.",
    "Свой голос — по одному голосовому. Двадцать секунд чистой речи — и бот "
    "озвучит этим тембром любой текст.",
    "Хоть книгу на триста страниц: перевод, подготовка текста и десять часов аудио — "
    "твоим голосом, на одной видеокарте.",
    "Одна модель — на всю группу. Всё считается на твоём компьютере. Код открыт.",
]


class CueDirector(Director):
    """Режиссёр, который помнит, на какой секунде появилась каждая карточка."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.cues: list[tuple[int, float]] = []     # (номер реплики, секунда)

    def show(self, item, seconds: float = 0.6) -> None:
        if isinstance(item, Step):
            self.cues.append((item.num - 1, len(self.log) / self.tps))
        super().show(item, seconds)

    def end_card(self, title: str, lines: list[str], url: str, seconds: float = 4.0) -> None:
        self.cues.append((len(NARRATION) - 1, len(self.log) / self.tps))
        super().end_card(title, lines, url, seconds)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(cmd[:2])}: код {result.returncode}\n{result.stderr[-400:]}")
    return result


def probe_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)]).stdout.strip()
    return float(out)


def schedule(director: CueDirector, clips: list[Path]) -> list[tuple[float, float]]:
    """Когда стартует каждая реплика и нужно ли её ускорить.

    Реплика может немного заехать на следующую карточку (OVERRUN) — карточка
    висит секунды две, картинка ещё не сменилась. Старт следующей просто
    сдвигается, пока хватает запаса; он считается с конца. Ускорение — только
    если и это не помогло. Возвращает пары (секунда старта, темп).
    """
    starts = dict(director.cues)
    lengths = [probe_duration(clip) for clip in clips]
    latest = [float("inf")] * len(clips)       # до какой секунды можно тянуть реплику
    for index in range(len(clips) - 2, -1, -1):
        latest[index] = min(starts[index + 1] + OVERRUN,
                            latest[index + 1] - lengths[index + 1] - GAP)
    plan: list[tuple[float, float]] = []
    previous_end = 0.0
    for index, length in enumerate(lengths):
        start = max(starts[index] + LEAD, previous_end + GAP)
        room = latest[index] - start
        tempo = max(1.0, length / room) if room > 0 else 1.0
        plan.append((start, tempo))
        previous_end = start + length / tempo
    return plan


def story_end(director: CueDirector, clips: list[Path]) -> float:
    """Секунда, на которой диктор заканчивает последнюю реплику."""
    start, tempo = schedule(director, clips)[-1]
    return start + probe_duration(clips[-1]) / tempo


ENGINES = {"silero": "silero_synthesize.py", "xtts": "tts_synthesize.py"}


def synthesize(texts: list[str], python: Path, args: argparse.Namespace) -> list[Path]:
    """Синтезирует реплики по одной; готовые берёт из кеша (ключ — движок, голос, текст)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    voice = args.voice or args.speaker or "xenia"
    clips = []
    for number, text in enumerate(texts, start=1):
        key = hashlib.sha1(f"{args.engine}|{voice}|{text}".encode("utf-8")).hexdigest()[:10]
        clip = CACHE / f"{number}_{key}.mp3"
        if not clip.exists():
            source = CACHE / f"{number}_{key}.txt"
            source.write_text(text, encoding="utf-8")
            cmd = [str(python), str(ROOT / "scripts" / ENGINES[args.engine]),
                   "--text", str(source), "--out", str(clip)]
            if args.engine == "silero":
                cmd += ["--speaker", voice, "--device", "auto"]
            else:
                cmd += ["--bitrate", "128k"]
                cmd += ["--voice", args.voice] if args.voice else ["--speaker", args.speaker]
            print(f"синтез {number}/{len(texts)} ({args.engine}, {voice})…", flush=True)
            run(cmd)
        clips.append(clip)
    return clips


def save_voiced(director: CueDirector, clips: list[Path], out: Path) -> None:
    """Кадры — по конвейеру из режиссёра, реплики — со своих секунд, под лимитером."""
    plan = schedule(director, clips)
    filters, labels = [], []
    for index, (clip, (start, tempo)) in enumerate(zip(clips, plan)):
        if tempo > 1.0:
            print(f"  реплика {index + 1} перебирает следующую карточку — ускоряю ×{tempo:.2f}")
        chain = (f"[{index + 1}:a]aformat=sample_rates=44100:channel_layouts=mono,"
                 f"atempo={tempo:.4f},volume=1.2,adelay={round(start * 1000)}:all=1[a{index}]")
        filters.append(chain)
        labels.append(f"[a{index}]")
    filters.append("".join(labels)
                   + f"amix=inputs={len(clips)}:normalize=0:duration=longest,"
                     "alimiter=limit=0.95,apad[audio]")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{director.width}x{director.height}", "-r", str(VIDEO_FPS), "-i", "-"]
    for clip in clips:
        cmd += ["-i", str(clip)]
    cmd += ["-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[audio]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "slow",
            "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame in _raw_frames(director, VIDEO_FPS):
            proc.stdin.write(frame)
    except BrokenPipeError:
        pass
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg завершился с кодом {proc.returncode}")
    print(f"готово: {out} ({out.stat().st_size / 1024 / 1024:.1f} МБ, "
          f"{director.duration():.0f} с, реплик: {len(clips)})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", choices=sorted(ENGINES), default="xtts",
                    help="движок озвучки (по умолчанию xtts; silero — диктор xenia)")
    voice = ap.add_mutually_exclusive_group()
    voice.add_argument("--voice", help="XTTS: WAV-референс — озвучить клоном этого голоса")
    voice.add_argument("--speaker",
                       help="диктор: Silero (xenia, kseniya, baya, aidar, eugene) "
                            "или встроенный XTTS (Ana Florence, Tammy Grit…)")
    ap.add_argument("--python", default=None,
                    help="интерпретатор с движком (по умолчанию .venv-tts, если есть)")
    ap.add_argument("--out", default=str(ROOT / "translate_work" / "demo_voiced.mp4"),
                    help="куда сохранить MP4")
    ap.add_argument("--url", default=REPO_URL, help="адрес на финальном титре")
    ap.add_argument("--sample", action="store_true",
                    help="только реплики (без видео) — послушать голос")
    args = ap.parse_args()
    if args.engine == "xtts" and not (args.voice or args.speaker):
        ap.error("для xtts нужен --voice (клон) или --speaker (встроенный диктор)")

    tts_python = Path(args.python) if args.python else ROOT / ".venv-tts" / "Scripts" / "python.exe"
    if not tts_python.exists():
        tts_python = Path(sys.executable)
    clips = synthesize(NARRATION, tts_python, args)
    if args.sample:
        for number, clip in enumerate(clips, start=1):
            print(f"{number}. {clip} ({probe_duration(clip):.1f} с)")
        return 0

    # титр держится, пока диктор не закончит последнюю реплику (+ полсекунды)
    director = CueDirector(height=800)
    story_full(director, args.url, end_hold=END_HOLD)
    finish = story_end(director, clips) + 0.5
    if finish > director.duration():
        hold = END_HOLD + finish - director.duration()
        director = CueDirector(height=800)
        story_full(director, args.url, end_hold=hold)
    save_voiced(director, clips, Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
