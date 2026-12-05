"""Графический конструктор демо: стилизованный Telegram-чат (тёмная тема).

Реальные скриншоты в публичный репозиторий не годятся — в них личные данные
группы. Поэтому демо и примеры для README рисуются кодом: пузыри сообщений,
голосовые, файлы, статусы бота, полоса ввода. Здесь — только «кисточки»
(палитра, шрифты, элементы ленты, режиссёр кадров); сценарии лежат в
make_demo_gif.py (анимации) и make_examples.py (статичные PNG).

Эмодзи в текстах не рисуем: в системных шрифтах они превращаются в квадраты.
"""
from __future__ import annotations

import copy
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# ----------------------------------------------------------------------
# Палитра (тёмная тема Telegram)
# ----------------------------------------------------------------------
BG_COLOR = (14, 22, 33)          # фон чата
HEADER_BG = (23, 33, 47)         # шапка и полоса ввода
FIELD_BG = (24, 37, 51)          # поле ввода
BUBBLE_IN = (24, 37, 51)         # входящее сообщение
BUBBLE_OUT = (43, 82, 120)       # исходящее (пользователь)
TEXT_MAIN = (255, 255, 255)
TEXT_DIM = (126, 144, 162)       # время, подписи
ACCENT = (86, 170, 255)          # ссылки, автор бота, прогресс
OK_GREEN = (80, 200, 120)
PDF_RED = (226, 84, 84)
CARD_BG = (28, 46, 70)           # карточка шага
RESULT_BG = (20, 48, 40)         # карточка-итог
END_BG = (10, 16, 25)            # финальный титр

# Цвета имён отправителей — как в Telegram, у каждого свой
NAME_COLORS = [ACCENT, (255, 171, 64), (126, 200, 126), (232, 132, 189), (120, 200, 230)]

WIDTH, HEIGHT = 560, 800         # кадр «телефонного» формата
HEADER_H = 52
INPUT_H = 64
SIDE_PAD = 12
ITEM_GAP = 8
RADIUS = 16
PAD = 12
LINE_H = 24
SMALL_H = 18
TIME_W = 70                      # место под время и галочки в последней строке


SPECIAL_NAMES = {"Товарищ майор": ACCENT, "Еска": (232, 132, 189)}  # узнаваемые имена — свой цвет


def name_color(name: str):
    if name in SPECIAL_NAMES:
        return SPECIAL_NAMES[name]
    return NAME_COLORS[sum(map(ord, name)) % (len(NAME_COLORS) - 1) + 1]


# ----------------------------------------------------------------------
# Шрифты
# ----------------------------------------------------------------------
def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = (["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold
                  else ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"])
    bases = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"),
             Path("/usr/share/fonts")]
    for base in bases:
        for name in candidates:
            if (base / name).exists():
                return ImageFont.truetype(str(base / name), size)
    return ImageFont.load_default()


def demo_fonts() -> dict:
    return {
        "text": _load_font(19),
        "bold": _load_font(19, bold=True),
        "small": _load_font(14),
        "small_bold": _load_font(14, bold=True),
        "sub": _load_font(15),
        "header": _load_font(17, bold=True),
        "title": _load_font(21, bold=True),
        "hero": _load_font(40, bold=True),
    }


def _split_word(word: str, font, max_w: float) -> list[str]:
    """Слово длиннее строки (имя файла без пробелов) режем по знакам."""
    parts, cur = [], ""
    for ch in word:
        if cur and font.getlength(cur + ch) > max_w:
            parts.append(cur)
            cur = ch
        else:
            cur += ch
    return parts or [""]


def wrap(text: str, font, max_w: float) -> list[str]:
    """Перенос по словам под заданную ширину; пустые абзацы сохраняет."""
    lines: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            if not word:
                continue
            if font.getlength(word) > max_w:
                if cur:
                    lines.append(cur)
                lines.extend(_split_word(word, font, max_w))
                cur = ""
                continue
            trial = f"{cur} {word}".strip()
            if not cur or font.getlength(trial) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


class Metrics:
    """Ширина сцены и шрифты — всё, что нужно элементам для расчёта размеров."""

    def __init__(self, fonts: dict, width: int = WIDTH, height: int = HEIGHT):
        self.fonts = fonts
        self.width = width
        self.height = height
        self.bubble_max_w = int(width * 0.78)
        self.card_w = width - 2 * SIDE_PAD


# ----------------------------------------------------------------------
# Элементы ленты. Каждый умеет считать свою высоту и рисовать себя.
# ----------------------------------------------------------------------
class Item:
    gap_after = ITEM_GAP

    def height(self, m: Metrics) -> int:  # pragma: no cover - абстракция
        raise NotImplementedError

    def draw(self, d: ImageDraw.ImageDraw, m: Metrics, y: int, tick: int) -> None:
        raise NotImplementedError

    def _x(self, m: Metrics, w: int, side: str) -> int:
        return m.width - SIDE_PAD - w if side == "out" else SIDE_PAD


def _label_h(item) -> int:
    """Высота подписей над пузырём: «переслано от…» и/или имя автора."""
    height = SMALL_H + 2 if getattr(item, "forward", "") else 0
    return height + (SMALL_H + 2 if item.side == "in" and item.name else 0)


def _draw_labels(d: ImageDraw.ImageDraw, m: Metrics, item, x: int, w: int, y: int) -> int:
    """Рисует подписи над пузырём; возвращает координату, где начинается пузырь."""
    if getattr(item, "forward", ""):
        d.text((x + w - PAD + 3, y), item.forward, font=m.fonts["small"],
               fill=TEXT_DIM, anchor="ra")
        y += SMALL_H + 2
    if item.side == "in" and item.name:
        d.text((x + PAD - 3, y), item.name, font=m.fonts["small_bold"],
               fill=name_color(item.name))
        y += SMALL_H + 2
    return y


def _draw_checks(d: ImageDraw.ImageDraw, x: int, y: int, color) -> None:
    """Две галочки «прочитано» (как у исходящих в Telegram)."""
    for dx in (0, 9):
        d.line([(x + dx, y + 6), (x + dx + 4, y + 10), (x + dx + 11, y + 2)],
               fill=color, width=2)


class Text(Item):
    """Текстовое сообщение: подпись автора, «в ответ на», время, эффект печати."""

    def __init__(self, side: str, text: str, name: str | None = None,
                 time: str | None = None, reply: tuple[str, str] | None = None,
                 check: bool = False, chars: int | None = None, forward: str = ""):
        self.side, self.text, self.name, self.time = side, text, name, time
        self.reply = reply          # (автор, описание) — цитата над текстом
        self.check = check          # зелёная галочка перед текстом («Готово»)
        self.chars = chars          # сколько знаков уже напечатано (None — всё)
        self.forward = forward      # «Переслано от …» — пересланное сообщение

    def lines(self, m: Metrics) -> list[str]:
        text = self.text if self.chars is None else self.text[:self.chars]
        return wrap(text, m.fonts["text"], m.bubble_max_w - 2 * PAD - TIME_W - 26)

    def size(self, m: Metrics) -> tuple[int, int]:
        lines = self.lines(m)
        widths = [m.fonts["text"].getlength(line) for line in lines] or [0.0]
        indent = 26 if self.check else 0
        w = int(max(widths[-1] + TIME_W, max(widths[:-1] if len(widths) > 1 else [0.0])))
        w = max(w, 60) + 2 * PAD + indent
        if self.forward:  # подпись пересылки не должна быть шире пузыря
            w = max(w, int(m.fonts["small"].getlength(self.forward)) + 2 * PAD)
        h = len(lines) * LINE_H + 2 * PAD - 6 + (2 * SMALL_H + 8 if self.reply else 0)
        return w, h

    def height(self, m: Metrics) -> int:
        return _label_h(self) + self.size(m)[1]

    def draw(self, d, m, y, tick) -> None:
        w, h = self.size(m)
        x = self._x(m, w, self.side)
        y = _draw_labels(d, m, self, x, w, y)
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS,
                            fill=BUBBLE_OUT if self.side == "out" else BUBBLE_IN)
        ty = y + PAD - 3
        if self.reply:
            d.rectangle((x + PAD, ty + 2, x + PAD + 3, ty + 2 * SMALL_H - 5), fill=ACCENT)
            d.text((x + PAD + 10, ty), self.reply[0], font=m.fonts["small_bold"], fill=ACCENT)
            d.text((x + PAD + 10, ty + SMALL_H), self.reply[1],
                   font=m.fonts["small"], fill=TEXT_DIM)
            ty += 2 * SMALL_H + 8
        if self.check:
            cx, cy = x + PAD + 9, ty + 10
            d.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), fill=OK_GREEN)
            d.line([(cx - 4, cy), (cx - 1, cy + 4), (cx + 5, cy - 4)],
                   fill=(10, 40, 26), width=2)
        for line in self.lines(m):
            d.text((x + PAD + (26 if self.check else 0), ty), line,
                   font=m.fonts["text"], fill=TEXT_MAIN)
            ty += LINE_H
        right = x + w - PAD
        if self.time:
            tw = m.fonts["small"].getlength(self.time)
            d.text((right - tw, y + h - SMALL_H - 1), self.time,
                   font=m.fonts["small"], fill=TEXT_DIM)
            right -= tw + 4
        if self.side == "out":
            _draw_checks(d, right - 21, y + h - 17, ACCENT)


class Voice(Item):
    """Голосовое сообщение: кнопка play, вейвформа, длительность."""
    W, H, BARS = 220, 44, 17

    def __init__(self, side: str, duration: str, name: str | None = None,
                 selected: bool = False, forward: str = ""):
        self.side, self.duration, self.name = side, duration, name
        self.selected = selected        # обведено — «выделили, чтобы ответить»
        self.forward = forward          # «Переслано от …»

    def height(self, m: Metrics) -> int:
        return _label_h(self) + self.H

    def draw(self, d, m, y, tick) -> None:
        x = self._x(m, self.W, self.side)
        y = _draw_labels(d, m, self, x, self.W, y)
        color = BUBBLE_OUT if self.side == "out" else BUBBLE_IN
        d.rounded_rectangle((x, y, x + self.W, y + self.H), radius=RADIUS,
                            fill=color, outline=ACCENT if self.selected else None,
                            width=2)
        cx, cy = x + 26, y + self.H // 2
        d.ellipse((cx - 13, cy - 13, cx + 13, cy + 13), fill=ACCENT if self.side == "out" else (70, 92, 116))
        d.polygon(((cx - 4, cy - 6), (cx - 4, cy + 6), (cx + 7, cy)), fill="white")
        for i in range(self.BARS):  # вейвформа: высоты «зашиты», чтобы не мерцала
            amp = 5 + 11 * abs(((i * 7) % 11) / 11 - 0.5) * 2
            bx = x + 48 + i * 6
            d.rectangle((bx, cy - amp // 2, bx + 3, cy + amp // 2),
                        fill=(255, 255, 255) if i < 10 else (120, 140, 160))
        d.text((x + self.W - PAD, cy), self.duration, font=m.fonts["text"],
               fill=TEXT_MAIN, anchor="rm")
        if self.selected:    # галочка выделения — справа от пузыря
            bx, by = x + self.W + 16, cy
            d.ellipse((bx - 10, by - 10, bx + 10, by + 10), fill=OK_GREEN)
            d.line([(bx - 4, by), (bx - 1, by + 4), (bx + 5, by - 4)], fill=(10, 40, 26), width=2)


class File(Item):
    """Документ или аудиофайл: цветная иконка, имя, описание, подпись."""

    def __init__(self, side: str, kind: str, name: str, meta: str,
                 caption: str = "", name_label: str | None = None, time: str | None = None):
        assert kind in ("pdf", "mp3")
        self.side, self.kind, self.name, self.meta = side, kind, name, meta
        self.caption, self.name_label, self.time = caption, name_label, time

    def _name_lines(self, m: Metrics) -> list[str]:
        max_w = m.bubble_max_w - 2 * PAD - 52
        lines = wrap(self.name, m.fonts["bold"], max_w)
        if len(lines) > 2:  # длинное имя обрезаем многоточием
            second = lines[1]
            while m.fonts["bold"].getlength(second + "…") > max_w:
                second = second[:-1]
            lines = [lines[0], second + "…"]
        return lines

    def _caption_lines(self, m: Metrics) -> list[str]:
        return wrap(self.caption, m.fonts["text"], m.bubble_max_w - 2 * PAD) if self.caption else []

    def height(self, m: Metrics) -> int:
        block = max(48, len(self._name_lines(m)) * LINE_H + SMALL_H + 2)
        h = block + 2 * PAD - 4 + len(self._caption_lines(m)) * LINE_H
        return _label_h(self) + h

    def draw(self, d, m, y, tick) -> None:
        w = m.bubble_max_w
        nl, cl = self._name_lines(m), self._caption_lines(m)
        block = max(48, len(nl) * LINE_H + SMALL_H + 2)
        h = block + 2 * PAD - 4 + len(cl) * LINE_H
        x = self._x(m, w, self.side)
        if self.side == "in" and self.name_label:
            d.text((x + PAD - 3, y), self.name_label, font=m.fonts["small_bold"],
                   fill=name_color(self.name_label))
            y += SMALL_H + 2
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS,
                            fill=BUBBLE_OUT if self.side == "out" else BUBBLE_IN)
        d.rounded_rectangle((x + PAD, y + PAD - 2, x + PAD + 40, y + PAD + 46),
                            radius=8, fill=PDF_RED if self.kind == "pdf" else ACCENT)
        tag = "PDF" if self.kind == "pdf" else "MP3"
        d.text((x + PAD + 20, y + PAD + 22), tag, font=m.fonts["small_bold"],
               fill="white", anchor="mm")
        ty = y + PAD - 3
        for line in nl:
            d.text((x + PAD + 52, ty), line, font=m.fonts["bold"], fill=TEXT_MAIN)
            ty += LINE_H
        d.text((x + PAD + 52, ty + 2), self.meta, font=m.fonts["small"], fill=TEXT_DIM)
        ty = y + PAD - 3 + block + 2
        for line in cl:
            d.text((x + PAD, ty), line, font=m.fonts["text"], fill=TEXT_MAIN)
            ty += LINE_H
        if self.time:
            d.text((x + w - PAD, y + h - SMALL_H - 1), self.time,
                   font=m.fonts["small"], fill=TEXT_DIM, anchor="ra")


class Status(Item):
    """Статус бота («Перевожу (часть 203/520)…»): кружок-«думает», опционально полоса."""

    def __init__(self, text: str, progress: float | None = None):
        self.text, self.progress = text, progress

    def lines(self, m: Metrics) -> list[str]:
        return wrap(self.text, m.fonts["text"], m.bubble_max_w - 2 * PAD - 34)

    def height(self, m: Metrics) -> int:
        return (SMALL_H + 2) + len(self.lines(m)) * LINE_H + 2 * PAD - 6 + (18 if self.progress is not None else 0)

    def draw(self, d, m, y, tick) -> None:
        lines = self.lines(m)
        font = m.fonts["text"]
        w = int(max(font.getlength(line) for line in lines)) + 2 * PAD + 34
        h = self.height(m) - (SMALL_H + 2)
        x = SIDE_PAD
        d.text((x + PAD - 3, y), "Товарищ майор", font=m.fonts["small_bold"], fill=ACCENT)
        y += SMALL_H + 2
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS, fill=BUBBLE_IN)
        for i in range(3):  # «думает»: три точки по кругу
            on = (tick // 3 + i) % 3 == 0
            r = 5 if on else 3
            d.ellipse((x + PAD + 4 + i * 11 - r, y + PAD + 6 - r,
                       x + PAD + 4 + i * 11 + r, y + PAD + 6 + r),
                      fill=TEXT_MAIN if on else (92, 112, 132))
        ty = y + PAD - 3
        for line in lines:
            d.text((x + PAD + 34, ty), line, font=font, fill=TEXT_DIM)
            ty += LINE_H
        if self.progress is not None:
            bx, by, bw = x + PAD, y + h - 16, w - 2 * PAD
            d.rounded_rectangle((bx, by, bx + bw, by + 6), radius=3, fill=(50, 65, 82))
            d.rounded_rectangle((bx, by, bx + max(6, int(bw * self.progress)), by + 6),
                                radius=3, fill=OK_GREEN)


class Step(Item):
    """Карточка шага сценария: «ШАГ 1 ИЗ 4», заголовок, подзаголовок."""

    gap_after = 14

    def __init__(self, num: int, total: int, title: str, subtitle: str):
        self.num, self.total, self.title, self.subtitle = num, total, title, subtitle

    def _sub_lines(self, m: Metrics) -> list[str]:
        return wrap(self.subtitle, m.fonts["sub"], m.card_w - 2 * PAD - 8)

    def height(self, m: Metrics) -> int:
        return 2 * PAD + SMALL_H + 4 + 28 + len(self._sub_lines(m)) * 21

    def draw(self, d, m, y, tick) -> None:
        w, h = m.card_w, self.height(m)
        x = SIDE_PAD
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS, fill=CARD_BG)
        d.rounded_rectangle((x, y, x + 4, y + h), radius=2, fill=ACCENT)
        ty = y + PAD
        d.text((x + PAD + 4, ty), f"ШАГ {self.num} ИЗ {self.total}",
               font=m.fonts["small_bold"], fill=ACCENT)
        ty += SMALL_H + 4
        d.text((x + PAD + 4, ty), self.title, font=m.fonts["title"], fill=TEXT_MAIN)
        ty += 28
        for line in self._sub_lines(m):
            d.text((x + PAD + 4, ty), line, font=m.fonts["sub"], fill=TEXT_DIM)
            ty += 21


class Digest(Item):
    """Ответ /last: структурированный дайджест; visible — сколько строк уже показано."""

    def __init__(self, lines: list[tuple[str, str]], time: str = "", visible: float | None = None):
        self.lines, self.time, self.visible = lines, time, visible

    def _shown(self) -> list[tuple[str, str]]:
        return self.lines if self.visible is None else self.lines[:int(self.visible)]

    def _layout(self, m: Metrics) -> list[tuple[str, str, object]]:
        """Строки дайджеста после переноса: (текст, стиль, шрифт)."""
        shown = self._shown()
        timed = bool(self.time) and (self.visible is None or self.visible >= len(self.lines))
        rows = []
        for index, (text, style) in enumerate(shown):
            if style == "gap":
                rows.append(("", style, None))
                continue
            font = m.fonts["small_bold"] if style == "head" else (
                m.fonts["bold"] if style == "title" else m.fonts["text"])
            last = timed and index == len(shown) - 1   # под время — запас справа
            for line in wrap(text, font, m.bubble_max_w - 2 * PAD - (TIME_W if last else 0)):
                rows.append((line, style, font))
        return rows

    def height(self, m: Metrics) -> int:
        rows = self._layout(m)
        if not rows:
            return 0
        return (SMALL_H + 2) + sum(LINE_H if style != "gap" else 8 for _, style, _ in rows) + 2 * PAD - 4

    def draw(self, d, m, y, tick) -> None:
        rows = self._layout(m)
        if not rows:
            return
        w, h = m.bubble_max_w, self.height(m) - (SMALL_H + 2)
        x = SIDE_PAD
        d.text((x + PAD - 3, y), "Товарищ майор", font=m.fonts["small_bold"], fill=ACCENT)
        y += SMALL_H + 2
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS, fill=BUBBLE_IN)
        ty = y + PAD - 3
        for text, style, font in rows:
            if style == "gap":
                ty += 8
                continue
            d.text((x + PAD, ty), text, font=font, fill=ACCENT if style == "head" else TEXT_MAIN)
            ty += LINE_H
        if self.visible is None or self.visible >= len(self.lines):
            d.text((x + w - PAD, y + h - SMALL_H - 1), self.time,
                   font=m.fonts["small"], fill=TEXT_DIM, anchor="ra")


class Result(Item):
    """Карточка-итог: крупная цифра и подпись (финал истории)."""

    gap_after = 14

    def __init__(self, value: str, label: str, sub: str = ""):
        self.value, self.label, self.sub = value, label, sub

    def height(self, m: Metrics) -> int:
        return 2 * 14 + 44 + 24 + (SMALL_H + 2 if self.sub else 0)

    def draw(self, d, m, y, tick) -> None:
        w, h = m.card_w, self.height(m)
        x = SIDE_PAD
        d.rounded_rectangle((x, y, x + w, y + h), radius=RADIUS, fill=RESULT_BG)
        ty = y + 14
        d.text((x + 16, ty), self.value, font=m.fonts["hero"], fill=OK_GREEN)
        ty += 44
        d.text((x + 16, ty), self.label, font=m.fonts["text"], fill=TEXT_MAIN)
        ty += 24
        if self.sub:
            d.text((x + 16, ty), self.sub, font=m.fonts["small"], fill=TEXT_DIM)


# ----------------------------------------------------------------------
# Сцена целиком: шапка, лента с прокруткой, полоса ввода
# ----------------------------------------------------------------------
def total_height(items, m: Metrics) -> int:
    return sum(item.height(m) + item.gap_after for item in items)


def draw_header(d: ImageDraw.ImageDraw, m: Metrics, title: str, subtitle: str,
                bot: bool = False) -> None:
    d.rectangle((0, 0, m.width, HEADER_H), fill=HEADER_BG)
    if bot:  # личка с самим ботом — его аватар
        d.ellipse((14, 11, 46, 43), fill=BUBBLE_OUT)
        d.text((30, 27), "М", font=m.fonts["header"], fill=TEXT_MAIN, anchor="mm")
    else:     # группа — аватар-заглушка
        d.ellipse((14, 11, 46, 43), fill=(58, 82, 110))
        for i in range(3):
            d.ellipse((22 + i * 7, 25, 26 + i * 7, 29), fill=TEXT_MAIN)
    d.text((56, 8), title, font=m.fonts["header"], fill=TEXT_MAIN)
    d.text((56, 30), subtitle, font=m.fonts["small"], fill=TEXT_DIM)


def draw_input(d: ImageDraw.ImageDraw, m: Metrics, text: str, tick: int) -> None:
    """Полоса ввода: печатается команда, рядом кнопка отправки."""
    top = m.height - INPUT_H
    d.rectangle((0, top, m.width, m.height), fill=HEADER_BG)
    d.rounded_rectangle((SIDE_PAD, top + 10, m.width - 54, top + 54), radius=18, fill=FIELD_BG)
    if text:
        d.text((SIDE_PAD + 14, top + 22), text, font=m.fonts["text"], fill=TEXT_MAIN)
        if (tick // 12) % 2 == 0:  # курсор мигает
            cx = SIDE_PAD + 16 + m.fonts["text"].getlength(text)
            d.rectangle((cx, top + 22, cx + 2, top + 42), fill=ACCENT)
    else:
        d.text((SIDE_PAD + 14, top + 23), "Написать сообщение…", font=m.fonts["text"], fill=TEXT_DIM)
    cx, cy = m.width - 32, top + 32
    d.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), fill=ACCENT if text else FIELD_BG)
    ink = (12, 30, 52) if text else TEXT_DIM
    d.polygon(((cx - 8, cy + 7), (cx + 9, cy - 9), (cx + 1, cy + 8)), fill=ink)
    d.polygon(((cx + 1, cy + 8), (cx + 9, cy - 9), (cx + 4, cy + 2)), fill=ink)


def render_chat(items, offset: float, input_text: str, tick: int, m: Metrics,
                title: str, subtitle: str, bot: bool = False) -> Image.Image:
    img = Image.new("RGB", (m.width, m.height), BG_COLOR)
    d = ImageDraw.Draw(img)
    y = HEADER_H + 6 - offset
    for item in items:
        h = item.height(m)
        if y + h >= -40 and y <= m.height:
            item.draw(d, m, y, tick)
        y += h + item.gap_after
    draw_header(d, m, title, subtitle, bot)   # шапка и полоса ввода закрывают «уехавшее»
    draw_input(d, m, input_text, tick)
    return img


def render_end(m: Metrics, title: str, lines: list[str], url: str,
               label: str = "Открытый код") -> Image.Image:
    """Финальный титр: аватар бота, заголовок, суть, адрес репозитория — по центру."""
    img = Image.new("RGB", (m.width, m.height), END_BG)
    d = ImageDraw.Draw(img)
    text_w = m.card_w - 48
    x = SIDE_PAD + 24
    title_rows = wrap(title, m.fonts["title"], text_w)
    body = [wrap(line, m.fonts["text"], text_w) for line in lines]
    block = (58 + len(title_rows) * 30 + 16
             + sum(len(rows) * LINE_H + 10 for rows in body) + 22 + SMALL_H + 30)
    y = (m.height - block) // 2
    d.ellipse((x, y, x + 46, y + 46), fill=BUBBLE_OUT)
    d.text((x + 23, y + 23), "М", font=m.fonts["title"], fill=TEXT_MAIN, anchor="mm")
    y += 58
    for row in title_rows:
        d.text((x, y), row, font=m.fonts["title"], fill=TEXT_MAIN)
        y += 30
    y += 16
    for rows in body:
        for row in rows:
            d.text((x, y), row, font=m.fonts["text"], fill=TEXT_DIM)
            y += LINE_H
        y += 10
    y += 12
    d.line((x, y, x + text_w, y), fill=(40, 56, 76), width=1)
    y += 20
    d.text((x, y), label, font=m.fonts["small"], fill=TEXT_DIM)
    y += SMALL_H + 4
    d.text((x, y), url, font=m.fonts["bold"], fill=ACCENT)
    return img


def render_still(items, width: int = WIDTH, title: str = "Наш чат",
                 subtitle: str = "5 участников") -> Image.Image:
    """Статичный кадр без полосы ввода — для примеров в README."""
    m = Metrics(demo_fonts(), width, 0)
    m.height = HEADER_H + 6 + total_height(items, m) + 8
    img = Image.new("RGB", (m.width, m.height), BG_COLOR)
    d = ImageDraw.Draw(img)
    y = HEADER_H + 6
    for item in items:
        item.draw(d, m, y, 0)
        y += item.height(m) + item.gap_after
    draw_header(d, m, title, subtitle)
    return img


# ----------------------------------------------------------------------
# Режиссёр: история как последовательность действий, кадры — снимки состояния
# ----------------------------------------------------------------------
class Director:
    """Действия сценария (печать команды, статус, ответ) складываются в журнал
    из тиков; рендер выборки тиков даёт GIF или видео с любой частотой кадров.

    Лента сама подъезжает вверх, как в настоящем чате: прокрутка каждый тик
    тянется к «низу переписки»."""

    def __init__(self, tps: int = 25, width: int = WIDTH, height: int = HEIGHT,
                 title: str = "Наш чат", subtitle: str = "5 участников"):
        self.tps, self.width, self.height, self.title, self.subtitle = (
            tps, width, height, title, subtitle)
        self.m = Metrics(demo_fonts(), width, height)
        self.items: list[Item] = []
        self.input = ""
        self.offset = 0.0
        self.tick = 0
        self.bot = False         # шапка лички с ботом, а не группы
        # («chat», items, offset, input, tick, title, subtitle, bot) | («end», …)
        self.log: list = []
        self._status: Status | None = None

    # -- состояние -------------------------------------------------------
    @property
    def view_h(self) -> int:
        return self.height - HEADER_H - INPUT_H - 6

    def _target(self) -> float:
        return max(0.0, total_height(self.items, self.m) - self.view_h)

    def snap(self) -> None:
        target = self._target()
        step = (target - self.offset) * 0.3
        if abs(step) < 0.75:
            self.offset = target
        else:
            self.offset += step
        self.log.append(("chat", tuple(copy.copy(it) for it in self.items),
                         self.offset, self.input, self.tick,
                         self.title, self.subtitle, self.bot))
        self.tick += 1

    def wait(self, seconds: float) -> None:
        for _ in range(max(1, round(seconds * self.tps))):
            self.snap()

    def switch(self, title: str | None = None, subtitle: str | None = None,
               bot: bool | None = None, pause: float = 0.6) -> None:
        """Другой чат: пустая лента и новая шапка (например, личка с ботом)."""
        self.items, self.offset, self.input, self._status = [], 0.0, "", None
        if title is not None:
            self.title = title
        if subtitle is not None:
            self.subtitle = subtitle
        if bot is not None:
            self.bot = bot
        self.wait(pause)

    # -- действия --------------------------------------------------------
    def add(self, item: Item, pause: float = 0.25) -> None:
        self.items.append(item)
        self.wait(pause)

    def type_input(self, text: str, cps: float = 12) -> None:
        per_char = max(1, round(self.tps / cps))
        for n in range(1, len(text) + 1):
            self.input = text[:n]
            for _ in range(per_char):
                self.snap()
        self.wait(0.2)

    def send(self, item: Item) -> None:
        self.input = ""
        self.items.append(item)
        self._status = None
        self.wait(0.35)

    def select(self, item: Item, pause: float = 0.7) -> None:
        item.selected = True
        self.wait(pause)

    def status(self, text: str, seconds: float = 0.8, progress: float | None = None) -> None:
        """Задаёт текст статуса бота (сообщение-«думает» живёт до Готово)."""
        if self._status is None:
            self._status = Status(text)
            self.items.append(self._status)
        self._status.text, self._status.progress = text, progress
        self.wait(seconds)

    def status_done(self, hold: float = 0.45) -> None:
        """Статус превращается в «Готово» и остаётся в ленте — как у бота."""
        if self._status is None:
            return
        index = self.items.index(self._status)
        self.items[index] = Text("in", "Готово", name="Товарищ майор", check=True)
        self._status = None
        self.wait(hold)

    def say(self, text: str, name: str = "Товарищ майор", cps: float = 70,
            time: str | None = None, reply: tuple[str, str] | None = None,
            check: bool = False, hold: float = 0.6) -> Text:
        """Ответ бота, «печатающийся» по знакам."""
        item = Text("in", text, name=name, time=time, reply=reply, check=check, chars=0)
        self.items.append(item)
        t = 0
        while item.chars < len(text):
            t += 1
            item.chars = min(len(text), int(t * cps / self.tps))
            self.snap()
        item.chars = None
        self.wait(hold)
        return item

    def show(self, item: Item, seconds: float = 0.6) -> None:
        """Добавляет готовый элемент без анимации."""
        self._status = None
        self.items.append(item)
        self.wait(seconds)

    def end_card(self, title: str, lines: list[str], url: str, seconds: float = 4.0) -> None:
        """Финальный титр: проявляется поверх последнего кадра и висит."""
        last = self.log[-1]
        base = render_chat(last[1], last[2], last[3], last[4], self.m, last[5], last[6], last[7])
        card = render_end(self.m, title, lines, url)
        fade = round(0.5 * self.tps)
        for i in range(fade):
            self.log.append(("end", base, card, (i + 1) / fade))
        for _ in range(round(seconds * self.tps)):   # титр висит
            self.log.append(("end", base, card, 1.0))

    # -- рендер ----------------------------------------------------------
    def duration(self) -> float:
        return len(self.log) / self.tps

    def frame_indices(self, fps: float) -> list[int]:
        count = int(len(self.log) * fps / self.tps) + 1
        seen, indices = set(), []
        for i in range(count):
            idx = min(len(self.log) - 1, round(i * self.tps / fps))
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)
        return indices

    def render(self, index: int) -> Image.Image:
        entry = self.log[index]
        if entry[0] == "end":
            return Image.blend(entry[1], entry[2], entry[3])
        _, items, offset, input_text, tick, title, subtitle, bot = entry
        return render_chat(items, offset, input_text, tick, self.m, title, subtitle, bot)
