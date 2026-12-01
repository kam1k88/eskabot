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
    """Делит текст документа на части по заголовкам глав (или по объёму)."""
    text = text.strip()
    if not text:
        return []

    matches = list(CHAPTER_RE.finditer(text))
    # Отбрасываем «главы» в конце строк (это не заголовки, а текст)
    matches = [m for m in matches if m.start() == 0 or text[m.start() - 1] == "\n"]

    parts: list[DocPart] = []
    if matches and len(matches) >= 2:
        if matches[0].start() > 0:
            parts.append(DocPart(0, "Вступление", text[: matches[0].start()].strip()))
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            title = m.group(0).strip()[:80]
            parts.append(DocPart(i + 1, title, text[m.start():end].strip()))
    else:
        # Глав не нашли — режем по объёму для озвучки/перевода частями
        from src.llm import split_into_chunks

        blocks = split_into_chunks(text, part_chars)
        parts = [DocPart(i + 1, f"Часть {i + 1}", b) for i, b in enumerate(blocks)]

    # Нумеруем заново, выкидывая пустые
    result = [p for p in parts if p.text]
    return [DocPart(i, p.title, p.text) for i, p in enumerate(result, start=1)]
