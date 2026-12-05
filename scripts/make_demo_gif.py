"""Генерирует демо для README и Хабра: анимация работы бота в стилизованном
Telegram-чате. Реальная запись экрана не нужна (и не годится — в ней личные
данные группы): демо описывается сценариями ниже, а рисует их demo_kit.

Две истории:
  • promo — «прогревная», 4 шага по мотивам реального использования:
    голосовые → /transcribe → /last day → /writeid (клон голоса) →
    /translate на PDF в 300 страниц → 10 часов аудио своим голосом;
  • quick — короткая: расшифровка, вопрос Еске с веб-поиском, /voice.

Запуск (из любой папки):
    .venv\\Scripts\\python.exe scripts\\make_demo_gif.py              # оба GIF в docs/assets
    .venv\\Scripts\\python.exe scripts\\make_demo_gif.py --story promo --mp4 translate_work/habr/demo.mp4
    .venv\\Scripts\\python.exe scripts\\make_demo_gif.py --story promo --sample 4 12.5 30   # кадры на просмотр

Нужен ffmpeg в PATH (он и так обязателен боту): GIF и MP4 кодирует он,
принимая сырые кадры по конвейеру.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from demo_kit import Director, Digest, File, Result, Step, Text, Voice

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
GIF_FPS = 12.5                   # 80 мс на кадр — кратно десятимиллисекундному тику GIF
VIDEO_FPS = 25

BOT = "Товарищ майор"
# Адрес на финальном титре: цель проекта — GitVerse и РФ-контур, поэтому ведём туда
REPO_URL = "gitverse.ru/kam1k/eskabot"
BOOK = "How to Measure Anything in Cybersecurity Risk, 2nd Edition.pdf"


def story_promo(d: Director, url: str = REPO_URL) -> None:
    # 1. Куча голосовых — расшифровка по /transcribe
    d.show(Step(1, 4, "Голосовые — в текст",
                "За вечер в чате двадцать голосовых. Отвечаешь /transcribe "
                "на любое — получаешь расшифровку"), 1.1)
    long_voice = None
    for duration, name in (("3:31", "Участник 1"), ("1:51", "Участник 2"), ("1:20", "Участник 3"),
                           ("7:02", "Участник 1"), ("0:54", "Участник 2")):
        voice = Voice("in", duration, name=name)
        if duration == "7:02":
            long_voice = voice  # его и расшифруем
        d.add(voice, 0.3)
    d.add(Text("in", "Кто-нибудь дослушал его семь минут? О чём он?", name="Участник 3",
               time="20:02"), 0.6)
    d.select(long_voice)
    d.type_input("/transcribe")
    d.send(Text("out", "/transcribe", time="20:03", reply=("Участник 1", "Голосовое 7:02")))
    d.status("Обрабатываю аудио…", 1.2)
    d.status_done()
    d.say("Расшифровка (7:02):\n\nКороче, по поводу нового патча. Реген маны опять "
          "порезали, танки в ярости, хилы пустые. В пятницу собираемся в восемь, "
          "без опозданий. И фласки подорожали вдвое — берите заранее.",
          time="20:03", hold=1.3)

    # 2. Дайджест дня по /last
    d.show(Step(2, 4, "Дайджест вместо 400 сообщений",
                "Отвечиваешь /last day: бот сам расшифрует голосовые, посмотрит "
                "картинки и свернёт день в один ответ"), 1.8)
    d.add(Voice("in", "0:23", name="Участник 2"), 0.3)
    d.add(Voice("out", "1:01"), 0.3)
    d.add(Text("in", "Тогда в восемь. Отчёт скину картинкой", name="Участник 1",
               time="21:10"), 0.6)
    d.type_input("/last day")
    d.send(Text("out", "/last day", time="23:40"))
    d.status("Собираю последние сообщения…", 0.8)
    d.status("Распознаю голосовые: 2/4…", 0.8, progress=0.3)
    d.status("Описываю картинки: 1/1…", 0.8, progress=0.6)
    d.status("Суммирую локально…", 1.3, progress=0.95)
    d.status_done()
    lines = [
        ("Дайджест: последний день (37 сообщ.)", "title"),
        ("", "gap"),
        ("Главные темы:", "head"),
        ("• Новый патч: реген маны, танки и хилы", "item"),
        ("• Сбор в пятницу в 20:00, без опозданий", "item"),
        ("• Фласки подорожали вдвое — брать заранее", "item"),
        ("", "gap"),
        ("Решения и договорённости:", "head"),
        ("• Пятница, 20:00 — сбор", "item"),
        ("", "gap"),
        ("Открытые вопросы:", "head"),
        ("• Ждать хотфиксов или идти в данжи сейчас?", "item"),
    ]
    digest = Digest(lines, time="23:40", visible=1)
    d.show(digest, 0)
    for shown in range(2, len(lines) + 1):
        digest.visible = shown
        d.wait(0.11)
    digest.visible = None
    d.wait(1.7)

    # 3. Клон голоса по /writeid
    d.show(Step(3, 4, "Свой голос — по одному голосовому",
                "Ответь /writeid на свою голосовую: бот запомнит тембр и сможет "
                "озвучивать им любой текст"), 1.8)
    d.add(Voice("out", "0:22"), 0.8)
    d.type_input("/writeid myvoice")
    d.send(Text("out", "/writeid myvoice", time="20:10", reply=("Вы", "Голосовое 0:22")))
    d.wait(0.7)
    d.say("Голос «myvoice» сохранён. Используйте: /translate myvoice или /voice myvoice.",
          check=True, time="20:10", hold=0.8)
    d.type_input("/test myvoice")
    d.send(Text("out", "/test myvoice", time="20:11"))
    d.status("Пробую голос…", 1.1)
    d.status_done()
    d.add(Voice("in", "0:06", name=BOT), 1.5)

    # 4. Книга на 300 страниц → аудио своим голосом
    d.show(Step(4, 4, "Книга на 300 страниц — аудио твоим голосом",
                "Ответь /translate myvoice на PDF: перевод, подготовка текста, "
                "озвучка клоном"), 1.9)
    d.add(File("out", "pdf", BOOK, "308 страниц", time="20:15"), 1.0)
    d.type_input("/translate myvoice")
    d.send(Text("out", "/translate myvoice", time="20:16", reply=("Вы", "Документ")))
    for part, done in ((12, 0.02), (137, 0.26), (288, 0.55), (451, 0.87), (519, 0.99)):
        d.status(f"Перевожу (часть {part}/520)…", 0.55, progress=done)
    for fragment, percent in ((17, 3), (240, 46), (519, 99)):
        d.status(f"Озвучиваю, голос: myvoice, фрагмент {fragment}/520 · {percent}%…",
                 0.7, progress=percent / 100)
    d.status_done()
    # цифры — из реального прогона: 786 545 знаков → 10 частей, ~10 часов аудио
    audio = "How to Measure Anything in Cybersecurity Risk (RU).mp3"
    for number, duration in enumerate(("1:01:14", "1:00:52", "1:02:30"), 1):
        d.add(File("in", "mp3", audio, f"MP3 · {duration}", name_label=BOT,
                   caption=f"Аудиоверсия, часть {number}/10"), 0.45)
    d.show(Result("10:12:40", "аудио — голосом myvoice",
                  "308 страниц: перевод, подготовка текста и озвучка — на одной видеокарте"), 2.4)
    d.end_card("Одна LLM — на всю группу",
               ["Голосовые → текст · дайджест дня · клон голоса · аудиокниги · веб-поиск",
                "Всё считается на твоём компьютере. Без облаков и API-ключей."],
               url)


def story_quick(d: Director) -> None:
    d.add(Voice("out", "0:07"), 0.8)
    d.status("Обрабатываю аудио…", 0.9)
    d.status_done()
    d.say("Расшифровка (0:07): Опять реген маны порезали, хилы пустые. Что за люди, а?",
          hold=0.8)
    d.type_input("@eska117bot что там близзы в этот раз порезали? дай ссылку")
    d.send(Text("out", "@eska117bot что там близзы в этот раз порезали? дай ссылку", time="20:04"))
    d.status("Еска думает…", 0.6)
    d.status("Еска лезет в интернет…", 1.0)
    d.say("Держи, нашла в интернете: wowhead.com/ru/patch-11-1 — реген маны порезали "
          "на 15%, хилы в панике. Классика близзов.", time="20:04", hold=0.9)
    d.type_input("/voice")
    d.send(Text("out", "/voice", time="20:05"))
    d.status("Озвучиваю…", 1.1, progress=0.6)
    d.status_done()
    d.add(File("in", "mp3", "ответ_eski.mp3", "MP3 · 0:14", name_label=BOT), 1.8)


STORIES = {"promo": story_promo, "quick": story_quick}
OUTPUTS = {"promo": "demo.gif", "quick": "demo_quick.gif"}
HEIGHTS = {"promo": 800, "quick": 560}   # короткой истории не нужен высокий кадр


# ----------------------------------------------------------------------
# Кодирование: сырые кадры по конвейеру → ffmpeg (GIF с общей палитрой / MP4)
# ----------------------------------------------------------------------
def _raw_frames(director: Director, fps: float):
    for index in director.frame_indices(fps):
        yield director.render(index).tobytes()


def _encode(director: Director, fps: float, ffmpeg_args: list[str], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{director.width}x{director.height}", "-r", str(fps), "-i", "-",
           *ffmpeg_args, str(out)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    except FileNotFoundError:
        raise SystemExit("ffmpeg не найден в PATH — он нужен для сборки демо")
    assert proc.stdin is not None
    try:
        for frame in _raw_frames(director, fps):
            proc.stdin.write(frame)
    except BrokenPipeError:
        pass
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg завершился с кодом {proc.returncode}")
    print(f"готово: {out} ({out.stat().st_size / 1024 / 1024:.1f} МБ, "
          f"{director.duration():.0f} с, {fps} кадр/с)")


def save_gif(director: Director, out: Path, fps: float = GIF_FPS) -> None:
    # Общая палитра на весь ролик и без дизеринга: шум в кадрах раздувает GIF
    # в разы, а плоские заливки и текст и так читаются
    filters = ("split[frames][for_palette];"
               "[for_palette]palettegen=max_colors=200:stats_mode=full[palette];"
               "[frames][palette]paletteuse=dither=none")
    _encode(director, fps, ["-vf", filters, "-loop", "0"], out)


def save_mp4(director: Director, out: Path, fps: float = VIDEO_FPS) -> None:
    _encode(director, fps, ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
                            "-preset", "slow", "-movflags", "+faststart"], out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--story", choices=[*STORIES, "all"], default="all")
    ap.add_argument("--gif", metavar="PATH", help="куда сохранить GIF (по умолчанию docs/assets)")
    ap.add_argument("--mp4", metavar="PATH", help="дополнительно сохранить MP4 (для Хабра)")
    ap.add_argument("--fps", type=float, default=None, help="частота кадров GIF (по умолчанию 12.5)")
    ap.add_argument("--url", default=REPO_URL,
                    help="адрес репозитория на финальном титре промо-ролика "
                         "(по умолчанию GitVerse)")
    ap.add_argument("--sample", type=float, nargs="*", metavar="СЕК",
                    help="вместо ролика сохранить кадры на указанных секундах "
                         "(temp/demo_frames/<история>_<секунда>.png)")
    args = ap.parse_args()

    names = list(STORIES) if args.story == "all" else [args.story]
    for name in names:
        director = Director(height=HEIGHTS[name])
        if name == "promo":
            story_promo(director, args.url)
        else:
            STORIES[name](director)
        print(f"[{name}] {director.duration():.1f} с, {len(director.log)} тиков")
        if args.sample is not None:
            folder = ROOT / "temp" / "demo_frames"
            folder.mkdir(parents=True, exist_ok=True)
            for second in args.sample or [director.duration() / 2]:
                index = min(len(director.log) - 1, round(second * director.tps))
                out = folder / f"{name}_{second:g}.png"
                director.render(index).save(out)
                print("кадр:", out.relative_to(ROOT))
            continue
        if args.gif:
            save_gif(director, Path(args.gif), args.fps or GIF_FPS)
        elif args.gif != "":  # --gif "" — GIF не нужен (собираем только --mp4)
            save_gif(director, ASSETS / OUTPUTS[name], args.fps or GIF_FPS)
        if args.mp4:
            save_mp4(director, Path(args.mp4))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
