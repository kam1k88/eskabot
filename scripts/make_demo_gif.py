"""Генерирует демо-GIF для README — анимация работы бота в стилизованном Telegram-чате.

Реальная запись экрана не нужна: демо описывается сценарием SCENES ниже
(сообщения, эффекты печати, индикатор «печатает», прогресс озвучки).
Запуск:

    .venv\\Scripts\\python.exe scripts\\make_demo_gif.py            # Windows
    .venv/bin/python scripts/make_demo_gif.py                      # Linux

Результат: docs/assets/demo.gif (~640px, 8 fps, ~20 с). Шрифты — системные
(Windows: segoeui/arial; Linux: DejaVuSans), кириллица поддерживается.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

# ----------------------------------------------------------------------
# Палитра (тёмная тема Telegram)
# ----------------------------------------------------------------------
BG_COLOR = (14, 22, 33)          # фон чата
HEADER_BG = (23, 33, 43)         # шапка
BUBBLE_IN = (24, 37, 51)         # входящее сообщение
BUBBLE_OUT = (43, 82, 120)       # исходящее (пользователь)
TEXT_MAIN = (255, 255, 255)
TEXT_DIM = (126, 144, 162)       # время, подписи
ACCENT = (86, 170, 255)          # ссылка, прогресс
OK_GREEN = (80, 200, 120)

WIDTH, HEIGHT = 640, 560
BUBBLE_MAX_W = 430
BUBBLE_PAD = 12
LINE_H = 24
RADIUS = 16

FPS = 8

# ----------------------------------------------------------------------
# Сценарий демо: список сообщений и анимаций
# ----------------------------------------------------------------------
SCENES = [
    # 1. Голосовое от пользователя -> расшифровка
    {"kind": "hold", "msg": {"side": "out", "voice": "0:07"}, "frames": 10},
    {"kind": "type_out", "msg": {"side": "in", "text":
        "📝 Расшифровка: итак, новый патч опять порезал реген маны, "
        "танки в ярости, хилы пустые…", "label": "товарищ майор"}, "cps": 3},
    # 2. Вопрос Еске с веб-поиском
    {"kind": "type_out", "msg": {"side": "out", "text":
        "@eska117bot найди свежий патчноут WoW"}, "cps": 4},
    {"kind": "typing", "frames": 10},
    {"kind": "type_out", "msg": {"side": "in", "text":
        "Еска: Держи, нашла в интернете: wowhead.com/ru/patch-11-1 — "
        "реген маны порезали на 15%, хилы в панике. Классика близзов.",
        "label": "Еска"}, "cps": 4},
    # 3. Озвучка текста
    {"kind": "type_out", "msg": {"side": "out", "text": "/voice kam1k3"}, "cps": 5},
    {"kind": "progress", "frames": 16},
    {"kind": "hold", "msg": {"side": "in", "audio": "chapter_01.mp3 · 3:42",
                             "label": "товарищ майор"}, "frames": 14},
]

# ----------------------------------------------------------------------
# Шрифты
# ----------------------------------------------------------------------

def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont
    candidates = (
        ["segoeuib.ttf", "segoeui.ttf", "arialbd.ttf", "arial.ttf"]
        if bold else
        ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"]
    )
    from pathlib import Path as P
    bases = [P("C:/Windows/Fonts"), P("/usr/share/fonts/truetype/dejavu"),
             P("/usr/share/fonts")]
    for base in bases:
        for name in candidates:
            f = base / name
            if f.exists():
                return ImageFont.truetype(str(f), size)
    return ImageFont.load_default()


def demo_fonts():
    return {
        "text": _load_font(19),
        "bold": _load_font(19, bold=True),
        "small": _load_font(15),
        "header": _load_font(20, bold=True),
    }

# ----------------------------------------------------------------------
# Отрисовка
# ----------------------------------------------------------------------

def _wrap(draw, text, font, max_w):
    """Перенос текста по словам под ширину пузыря. Возвращает список строк."""
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_w - 2 * BUBBLE_PAD:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _bubble_rect(draw, x, y, w, h, color):
    draw.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS, fill=color)


def _draw_header(draw, fonts):
    draw.rectangle((0, 0, WIDTH, 52), fill=HEADER_BG)
    draw.ellipse((16, 10, 46, 40), fill=BUBBLE_OUT)
    draw.text((24, 14), "М", font=fonts["header"], fill=TEXT_MAIN)
    draw.text((56, 15), "Товарищ майор", font=fonts["header"], fill=TEXT_MAIN)
    draw.text((56 + draw.textlength("Товарищ майор", font=fonts["header"]) + 8, 20),
              "bot", font=fonts["small"], fill=TEXT_DIM)


def _draw_voice_bubble(draw, fonts, x, y, side, duration, progress=1.0):
    """Пузырь голосового: кнопка play + вейвформа + длительность."""
    w, h = 220, 48
    color = BUBBLE_OUT if side == "out" else BUBBLE_IN
    _bubble_rect(draw, x, y, w, h, color)
    cx, cy = x + 26, y + h // 2
    draw.ellipse((cx - 13, cy - 13, cx + 13, cy + 13),
                 fill=ACCENT if side == "out" else (60, 80, 100))
    draw.polygon(((cx - 4, cy - 6), (cx - 4, cy + 6), (cx + 7, cy)), fill="white")
    # вейвформа: 24 столбика, залитые по progress
    import math
    bx = x + 52
    for i in range(24):
        amp = 6 + 10 * abs(math.sin(i * 0.9))
        filled = (i + 1) / 24 <= progress
        col = (255, 255, 255) if filled else (120, 140, 160)
        draw.rectangle((bx + i * 6, cy - amp // 2, bx + i * 6 + 3, cy + amp // 2), fill=col)
    draw.text((x + w - 38, y + h - 20), duration, font=fonts["small"], fill=(255, 255, 255))
    return w, h


def _draw_audio_bubble(draw, fonts, x, y, name):
    """Пузырь аудиофайла (результат /voice)."""
    w, h = 260, 52
    _bubble_rect(draw, x, y, w, h, BUBBLE_IN)
    # «иконка» файла
    draw.rounded_rectangle((x + 10, y + 12, x + 46, y + 40), radius=6, fill=ACCENT)
    draw.text((x + 18, y + 17), "MP3", font=fonts["small"], fill="white")
    draw.text((x + 56, y + 16), name, font=fonts["bold"], fill=TEXT_MAIN)
    return w, h


def _draw_progress_bubble(draw, fonts, x, y, frac):
    """Статус озвучки: «🎧 Озвучиваю… NN%» + полоса."""
    import math
    w, h = 300, 58
    _bubble_rect(draw, x, y, w, h, BUBBLE_IN)
    draw.text((x + BUBBLE_PAD, y + 8), f"🎧 Озвучиваю… {int(frac * 100)}%",
              font=fonts["text"], fill=TEXT_MAIN)
    bar_x, bar_y, bar_w = x + BUBBLE_PAD, y + 38, w - 2 * BUBBLE_PAD
    draw.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + 8), radius=4,
                           fill=(50, 65, 82))
    draw.rounded_rectangle((bar_x, bar_y, bar_x + max(8, int(bar_w * frac)), bar_y + 8),
                           radius=4, fill=OK_GREEN)
    # псевдо-«пульс» GPU
    for i in range(3):
        t = frac * 20
        amp = 4 + 4 * abs(math.sin(t + i))
        draw.ellipse((bar_x + bar_w - 60 + i * 14, bar_y - amp,
                      bar_x + bar_w - 52 + i * 14, bar_y + amp), fill=OK_GREEN)
    return w, h


def _draw_typing(draw, fonts, x, y, frame_idx):
    """Индикатор «печатает…» — три прыгающие точки."""
    w, h = 90, 44
    _bubble_rect(draw, x, y, w, h, BUBBLE_IN)
    for i in range(3):
        dy = [0, -5, 0][(frame_idx // 2 + i) % 3]
        cx = x + 24 + i * 20
        draw.ellipse((cx - 5, y + 22 + dy, cx + 5, y + 32 + dy), fill=TEXT_DIM)
    return w, h


def _message_height(draw, fonts, msg):
    if "voice" in msg:
        return 48 + 8
    if "audio" in msg:
        return 52 + 8
    lines = _wrap(draw, msg["text"], fonts["text"], BUBBLE_MAX_W)
    return len(lines) * LINE_H + 2 * BUBBLE_PAD - 6 + 6


def _draw_message(draw, fonts, x_right_side, y, msg, visible_chars=None):
    """Рисует сообщение; visible_chars обрезает текст (эффект печати)."""
    side = msg["side"]
    if "voice" in msg:
        w = 220
        x = x_right_side - w if side == "out" else 14
        _draw_voice_bubble(draw, fonts, x, y, side, msg["voice"])
        return
    if "audio" in msg:
        w = 260
        x = 14 if side == "in" else x_right_side - w
        _draw_audio_bubble(draw, fonts, x, y, msg["audio"])
        return
    text = msg["text"]
    if visible_chars is not None:
        text = text[:visible_chars]
    lines = _wrap(draw, text, fonts["text"], BUBBLE_MAX_W)
    w = max(60, int(max(draw.textlength(l, font=fonts["text"]) for l in lines))
            + 2 * BUBBLE_PAD) if lines else 60
    h = len(lines) * LINE_H + 2 * BUBBLE_PAD - 6
    x = x_right_side - w if side == "out" else 14
    color = BUBBLE_OUT if side == "out" else BUBBLE_IN
    _bubble_rect(draw, x, y, w, h, color)
    ty = y + BUBBLE_PAD - 4
    for line in lines:
        draw.text((x + BUBBLE_PAD, ty), line, font=fonts["text"], fill=TEXT_MAIN)
        ty += LINE_H
    # подпись автора (для входящих) и время
    if side == "in" and msg.get("label"):
        draw.text((x + BUBBLE_PAD, y - 18), msg["label"],
                  font=fonts["small"], fill=ACCENT if msg["label"] == "Еска" else TEXT_DIM)
    draw.text((x + w - 42, y + h - 16), msg.get("_time", "12:00"),
              font=fonts["small"], fill=TEXT_DIM)


def _render_frame(layout, fonts, frame_idx):
    """Кадр: шапка + все видимые элементы layout."""
    img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
    draw = ImageDraw.Draw(img)
    _draw_header(draw, fonts)
    y = 68
    right = WIDTH - 14
    for item in layout:
        if item["kind"] == "typing":
            _draw_typing(draw, fonts, 14, y, frame_idx)
            y += 52
        elif item["kind"] == "progress":
            _draw_progress_bubble(draw, fonts, 14, y, item["frac"])
            y += 66
        else:
            _draw_message(draw, fonts, right, y, item["msg"],
                          visible_chars=item.get("chars"))
            y += _message_height(draw, fonts, item["msg"]) + 10
    draw.text((14, HEIGHT - 22),
              "eskabot — локальный Telegram-ассистент (текст+голос+картинки+ИИ)",
              font=fonts["small"], fill=TEXT_DIM)
    return img


def build_frames(fonts):
    """Разворачивает SCENES в покадровый layout (окно сообщений)."""
    messages = []   # накопленные сообщения (уезжают вверх при переполнении)
    frames = []
    minute = 0

    for scene in SCENES:
        kind = scene["kind"]
        if kind in ("hold", "type_out"):
            minute += 1
            scene["msg"]["_time"] = f"12:{minute:02d}"
        if kind == "hold":
            messages.append({"kind": "msg", "msg": scene["msg"], "chars": None})
            for _ in range(scene["frames"]):
                frames.append(list(messages))
        elif kind == "type_out":
            text = scene["msg"]["text"]
            chars_per_frame = scene.get("cps", 3)
            n = 0
            total = len(text)
            while n < total:
                n = min(total, n + chars_per_frame)
                staged = messages + [{"kind": "msg", "msg": scene["msg"], "chars": n}]
                frames.append(staged)
            messages.append({"kind": "msg", "msg": scene["msg"], "chars": None})
            frames.append(list(messages))
        elif kind == "typing":
            for i in range(scene["frames"]):
                frames.append(list(messages) + [{"kind": "typing"}])
        elif kind == "progress":
            for i in range(scene["frames"]):
                frac = (i + 1) / scene["frames"]
                staged = messages + [{"kind": "progress", "frac": frac}]
                frames.append(staged)
    # хвост: финальный кадр чуть подольше
    frames.extend([frames[-1]] * 8)

    # окно: если не влезает — показываем последние сообщения
    # (запас снизу — подпись-футер и воздух)
    max_h = HEIGHT - 84
    windowed = []
    for layout in frames:
        while len(layout) > 1:
            h = 68 + sum(70 if it["kind"] == "msg" else 60 for it in layout)
            if h <= max_h:
                break
            layout = layout[1:]
        windowed.append(layout)
    return windowed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="docs/assets/demo.gif")
    ap.add_argument("--sample-frame", type=int, default=None, metavar="N",
                    help="вместо GIF сохранить кадр N в docs/assets/frame_N.png (отладка вида)")
    args = ap.parse_args()

    fonts = demo_fonts()
    frames = build_frames(fonts)
    print(f"кадров: {len(frames)} (~{len(frames) / FPS:.0f} с при {FPS} fps)")

    if args.sample_frame is not None:
        idx = max(0, min(len(frames) - 1, args.sample_frame))
        out_png = Path(f"docs/assets/frame_{idx}.png")
        out_png.parent.mkdir(parents=True, exist_ok=True)
        _render_frame(frames[idx], fonts, idx).save(out_png)
        print("кадр сохранён:", out_png)
        return 0

    images = [_render_frame(f, fonts, i).quantize(colors=128, method=Image.MEDIANCUT)
              for i, f in enumerate(frames)]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(out, save_all=True, append_images=images[1:],
                   duration=int(1000 / FPS), loop=0, optimize=True)
    size_mb = out.stat().st_size / 1024 / 1024
    print(f"готово: {out} ({size_mb:.1f} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
