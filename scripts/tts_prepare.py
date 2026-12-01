"""Подготовка русского текста к озвучке (TTS-скрипт, «дикция как сценарий»).

Использование:
    python scripts/tts_prepare.py translate_work/ch1_ru_final.md translate_work/ch1_tts_script.txt

Что делает:
- вырезает раздел «Примечания» и сноски [N];
- чистит markdown (заголовки, разметку, таблицы);
- разворачивает аббревиатуры и латиницу в произносимый русский
  (CISO → «С-И-С-О», Lloyd's of London → «Ллойдс оф Лондон» и т.д.);
- проценты и годы переводит в слова.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Произносимые замены: что слышит слушатель аудиокниги
SPEECH_SUBS: list[tuple[str, str]] = [
    # Компании и бренды
    ("Lloyd’s of London", "Ллойдс оф Лондон"),
    ("Lloyd's of London", "Ллойдс оф Лондон"),
    ("Lloyd’s", "Ллойдс"),
    ("Lloyd's", "Ллойдс"),
    ("McKinsey", "Маккинзи"),
    ("PwC", "Пи-у-Си"),
    ("SolarWinds", "СоларВиндс"),
    ("NotPetya", "НотПетя"),
    ("Petya", "Петя"),
    ("Orion", "Орион"),
    ("Target", "Таргет"),
    ("Merck", "Мерк"),
    ("Chubb", "Чабб"),
    ("Anthem", "Энтем"),
    ("Sony", "Сони"),
    ("Resilience", "Резилиенс"),
    ("Zoom", "Зум"),
    ("Webex", "Вебекс"),
    ("Teams", "Тимс"),
    ("Fortune 500", "Форчун-500"),
    ("Fortune 100", "Форчун-100"),
    ("Forbes", "Форбс"),
    ("Deloitte", "Делойт"),
    # Аббревиатуры
    ("CISO", "С-И-С-О"),
    ("CRO", "С-Эр-О"),
    ("CEO", "С-Е-О"),
    ("CFO", "С-Эф-О"),
    ("NIST", "НИСТ"),
    ("ISO", "ИСО"),
    ("MITRE", "МИТРЕ"),
    ("MITRE.org", "МИТРЕ"),
    ("OWASP", "ОВАСП"),
    ("CVSS", "Си-Ви-Эс-Эс"),
    ("CRQ", "Си-Эр-Кью"),
    ("NAIC", "Эн-Эй-Ай-Си"),
    ("SIEM", "СИЕМ"),
    ("COVID", "ковид"),
    ("IoT-устройства", "устройства интернета вещей"),
    ("IoT", "интернет вещей"),
    ("VP", "ви-пи"),
    ("SVP", "эс-ви-пи"),
    ("C-level", "си-левел"),
    ("HVAC", "отопления и вентиляции"),
]

PERCENT_RE = re.compile(r"(\d+)\s*%")


def _percent_to_words(match: re.Match) -> str:
    n = int(match.group(1))
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} процент"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} процента"
    return f"{n} процентов"


def prepare(raw: str) -> str:
    # 1. Отрезаем примечания (библиография не озвучивается)
    raw = re.split(r"\n##\s*Примечания\b", raw)[0]

    # 2. Markdown -> plain
    lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):          # таблицы (матрица рисков)
            continue
        if stripped.startswith("#"):          # заголовки — читаем как обычный текст
            stripped = stripped.lstrip("# ").strip()
            if stripped:
                lines.append(stripped + ".")
            continue
        if stripped.startswith(">"):          # цитаты/эпиграфы — как обычный текст
            stripped = stripped.lstrip("> ").strip()
        lines.append(stripped)
    text = "\n".join(lines)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)     # **жирный**
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", text)  # *курсив*
    text = re.sub(r"\[(\d+(?:,\s*\d+)*)\]", "", text)  # сноски [12] / [3, 4]
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)       # пробел перед знаком препинания
    text = text.replace("«", "").replace("»", "")      # кавычки-ёлочки молча
    text = re.sub(r"\((курсив наш|фрагмент)\)", "", text, flags=re.IGNORECASE)

    # 3. Разворачиваем латиницу/аббревиатуры (длинные замены — первыми)
    for src, dst in SPEECH_SUBS:
        text = re.sub(re.escape(src), dst, text)

    # 4. Проценты словами (XTTS знак % в русском не читает)
    text = PERCENT_RE.sub(_percent_to_words, text)

    # 5. Нормализуем пунктуацию и пробелы
    text = text.replace("—", ", ").replace(";", ".")
    text = re.sub(r",\s*,", ",", text)          # двойные запятые после тире
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?, ?", ", ", text)
    text = re.sub(r"(?m)^[,\s]+", "", text)     # строка, начинающаяся с запятой
    text = re.sub(r"\n{3,}", "\n\n", text)

    # 6. Выбрасываем строки, целиком состоящие из латиницы/мусора (заголовки-дубли)
    cleaned_lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            cleaned_lines.append("")
            continue
        cyr = len(re.findall(r"[а-яёА-ЯЁ]", s))
        if cyr == 0 and re.search(r"[A-Za-z]", s) and len(s) < 60:
            continue  # чисто латинская строка — оглавление/шапка
        cleaned_lines.append(s)
    return "\n".join(cleaned_lines).strip() + "\n"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 1
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    result = prepare(src.read_text(encoding="utf-8"))
    dst.write_text(result, encoding="utf-8")
    print(f"OK: {dst} ({len(result.split())} слов, {len(result)} знаков)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
