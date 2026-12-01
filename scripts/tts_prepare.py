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

PERCENT_RE = re.compile(r"(\d+)\s+%")

# Автотранслитерация остатков латиницы (бренды/имена, не покрытые SPEECH_SUBS)
LATIN_TRANSLIT = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "абцдефгхийклмнопкрстуввхузАБЦДЕФГХИЙКЛМНОПКРСТУВВХУЗ",
)
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")

# Ссылки (не озвучиваются)
URL_RE = re.compile(
    r"(https?://\S+|www\.\S+|[A-Za-z0-9.-]+\.(?:com|ru|org|net|io|ai|dev|gov|edu)(?:/\S*)?)",
    re.IGNORECASE,
)

# Строка-«таблица»: >=4 токенов, из которых половина+ — чистые числа
def _looks_like_table_line(line: str) -> bool:
    tokens = [t for t in re.split(r"[\s,;|]+", line.strip()) if t]
    if len(tokens) < 4:
        return False
    numeric = sum(1 for t in tokens if re.fullmatch(r"[\d.,%]+", t))
    return numeric * 2 >= len(tokens)


def strip_links_and_tables(text: str) -> str:
    """Убирает URL и строки-таблицы (цифровые ряды) — вслух не читаются."""
    cleaned = URL_RE.sub(" ", text)
    kept_lines = []
    for line in cleaned.splitlines():
        if _looks_like_table_line(line):
            continue
        kept_lines.append(line)
    return "\n".join(kept_lines)

# Признаки оглавления: строка «Содержание/Оглавление» или куча коротких строк,
# заканчивающихся номером страницы
TOC_TITLE_RE = re.compile(r"^\s*(содержание|оглавление|contents)\s*$", re.IGNORECASE)
TOC_ENTRY_RE = re.compile(r"^\s*.{1,90}\s\d{1,4}\s*$")
INDEX_TITLE_RE = re.compile(r"^\s*(предметный указатель|алфавитный указатель|index)\s*$", re.IGNORECASE)


def strip_front_matter(text: str) -> str:
    """Убирает титул, выходные сведения и оглавление до начала текста.

    Стратегия: находим заголовок «Содержание/Оглавление» (или полосу
    строк-оглавлений в начале), затем — первый содержательный абзац
    СРАЗУ за оглавлением (не дальше 60 строк). Колонтитулы внутри
    текста игнорируем: они повторяются по всей книге.
    """
    lines = text.splitlines()
    head = lines[: min(len(lines), 800)]
    toc_title_at = next((i for i, l in enumerate(head) if TOC_TITLE_RE.match(l.strip())), None)

    if toc_title_at is not None:
        start = toc_title_at + 1
    else:
        # Без заголовка: полоса >=6 строк-оглавлений в первых 800 строках
        run = 0
        start = None
        for i, line in enumerate(head):
            s = line.strip()
            if s and TOC_ENTRY_RE.match(s) and len(s) < 92:
                run += 1
                if run >= 6:
                    start = i - 5
                    break
            elif s:
                run = 0
        if start is None:
            return text

    # Потребляем блок оглавления. Пункты могут занимать несколько строк
    # («…модели\nриска\n49»), поэтому блок заканчивается лишь тогда, когда
    # после последней записи-оглавления идёт 6+ строк текста без новых записей
    last_entry = -1
    run = 0
    for i in range(start, min(start + 200, len(lines))):
        stripped = lines[i].strip()
        if not stripped:
            continue
        if TOC_ENTRY_RE.match(stripped) and len(stripped) < 92:
            last_entry = i
            run = 0
        else:
            run += 1
            if run >= 6 and last_entry >= 0:
                break
    if last_entry >= 0:
        cut = last_entry + 1
        while cut < len(lines) and (
            not lines[cut].strip() or TOC_TITLE_RE.match(lines[cut].strip())
        ):
            cut += 1
        if cut < len(lines):
            return "\n".join(lines[cut:]).strip()
    return text


def strip_trailing_index(text: str) -> str:
    """Убирает предметный указатель в конце книги (строки с номерами страниц)."""
    lines = text.splitlines()
    for i in range(len(lines) - 1, max(len(lines) - 400, -1), -1):
        if INDEX_TITLE_RE.match(lines[i].strip()):
            tail = "\n".join(lines[i + 1:])
            entries = sum(1 for l in tail.splitlines() if TOC_ENTRY_RE.match(l))
            if entries >= 10:  # после заголовка действительно указатель
                return "\n".join(lines[:i]).strip()
    return text


def _percent_to_words(match: re.Match) -> str:
    n = int(match.group(1))
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} процент"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} процента"
    return f"{n} процентов"


def prepare(raw: str) -> str:
    # 0. Убираем титул/оглавление в начале и предметный указатель в конце
    raw = strip_trailing_index(strip_front_matter(raw))
    # 0b. Ссылки и таблицы вслух не читаются
    raw = strip_links_and_tables(raw)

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

    # 3b. Остатки латиницы — автотранслитерация (не озвучивать «unknown» молчанием)
    text = LATIN_WORD_RE.sub(lambda m: m.group(0).translate(LATIN_TRANSLIT), text)

    # 3c. Интонационная нормализация: двоеточие — пауза-запятая,
    # многоточие в середине — тоже пауза (v5_6 читает по знакам)
    text = text.replace(":", ", ").replace("…", ", ")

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
