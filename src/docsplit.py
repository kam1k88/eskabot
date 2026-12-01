"""Разбор документа на части (главы) для перевода/озвучки по частям.

Используется командой /chapters: PDF/TXT -> набор markdown-файлов по главам
+ index.json. Если заголовки глав не найдены — режем по объёму.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Заголовки глав: «Глава 1», «ГЛАВА XIV», «Chapter 5», «Часть II», «PART 3»
CHAPTER_RE = re.compile(
    r"^\s*(?:Глава|ГЛАВА|Chapter|CHAPTER|Часть|ЧАСТЬ|PART)\s*"
    r"(?:[IVXLCDM]+|\d+)?\s*.{0,80}$",
    re.MULTILINE,
)

PREFERRED_PART_CHARS = 80_000  # fallback-размер части, если глав не нашли


@dataclass(frozen=True)
class DocPart:
    index: int
    title: str
    text: str

    @property
    def chars(self) -> int:
        return len(self.text)


def split_into_parts(text: str, part_chars: int = PREFERRED_PART_CHARS) -> list[DocPart]:
    """Делит текст документа на части по заголовкам глав (или по объёму).

    Сверхбольшие главы дополнительно режутся на блоки по part_chars
    («Глава N — часть 2»).
    """
    text = text.strip()
    if not text:
        return []

    matches = list(CHAPTER_RE.finditer(text))
    # Отбрасываем «главы» в конце строк (это не заголовки, а текст)
    matches = [m for m in matches if m.start() == 0 or text[m.start() - 1] == "\n"]

    raw: list[DocPart] = []
    if matches and len(matches) >= 2:
        if matches[0].start() > 0:
            raw.append(DocPart(0, "Вступление", text[: matches[0].start()].strip()))
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            title = m.group(0).strip()[:80]
            raw.append(DocPart(i + 1, title, text[m.start():end].strip()))
    else:
        raw = [DocPart(1, "Документ", text)]

    # Подрезаем гигантские части до part_chars
    from src.llm import split_into_chunks

    parts: list[DocPart] = []
    for p in raw:
        if not p.text:
            continue
        if p.chars <= part_chars:
            parts.append(p)
        else:
            blocks = split_into_chunks(p.text, part_chars)
            for j, b in enumerate(blocks, start=1):
                title = p.title if len(blocks) == 1 else f"{p.title} — часть {j}"
                parts.append(DocPart(0, title, b))

    return [DocPart(i, p.title, p.text) for i, p in enumerate(parts, start=1)]
