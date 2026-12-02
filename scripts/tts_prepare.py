"""Подготовка русского текста к озвучке (TTS-скрипт, «дикция как сценарий»).

Использование:
    python scripts/tts_prepare.py translate_work/ch1_ru_final.md translate_work/ch1_tts_script.txt

Что делает:
- вырезает раздел «Примечания» и сноски [N];
- чистит markdown (заголовки, разметку, таблицы);
- разворачивает аббревиатуры и латиницу в произносимый русский
  (CISO → «С-И-С-О», Lloyd's of London → «Ллойдс оф Лондон», FDA → «эф-ди-эй»);
- телефоны прописывает по группам, как читают вслух (+7 916 123-45-67 →
  «плюс семь девятьсот шестнадцать сто двадцать три сорок пять шестьдесят семь»);
- годы — порядковыми словами (2017 → «две тысячи семнадцатый»);
- время — как диктуют (14:30 → «четырнадцать тридцать»);
- проценты переводит в слова.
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
    ("OK", "окей"),
    ("IT", "ай-ти"),
    # Кириллические аббревиатуры, которые TTS прочитал бы слитно
    ("ФДА", "эф-ди-эй"),
    ("ГААП", "гаап"),
]

# ----------------------------------------------------------------------
# Числа словами (количественные и порядковые) — для TTS цифры читаются
# ненадёжно, прописываем сами.
# ----------------------------------------------------------------------
_DIGIT_WORDS = ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_M = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_F = ("", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_TEENS = ("десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
          "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать")
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят",
         "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот",
             "шестьсот", "семьсот", "восемьсот", "девятьсот")


def _under_hundred(n: int, feminine: bool = False) -> str:
    if n == 0:
        return ""
    if 10 <= n < 20:
        return _TEENS[n - 10]
    tens, ones = divmod(n, 10)
    parts = []
    if tens:
        parts.append(_TENS[tens])
    if ones:
        parts.append(_ONES_F[ones] if feminine else _ONES_M[ones])
    return " ".join(parts)


def _under_thousand(n: int, feminine: bool = False) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(_HUNDREDS[hundreds])
    tail = _under_hundred(rest, feminine)
    if tail:
        parts.append(tail)
    return " ".join(parts)


def num_to_words(n: int) -> str:
    """Количественное числительное (0..999 999)."""
    if n == 0:
        return "ноль"
    thousands, rest = divmod(n, 1000)
    parts: list[str] = []
    if thousands:
        t_ones, t_tens = thousands % 10, thousands % 100
        if t_ones == 1 and t_tens != 11:
            prefix = "" if thousands == 1 else _under_thousand(thousands, feminine=True) + " "
            parts.append(prefix + "тысяча")
        elif 2 <= t_ones <= 4 and not 12 <= t_tens <= 14:
            parts.append(_under_thousand(thousands, feminine=True) + " тысячи")
        else:
            parts.append(_under_thousand(thousands, feminine=True) + " тысяч")
    tail = _under_thousand(rest)
    if tail:
        parts.append(tail)
    return " ".join(parts)


# Порядковые 1..99 (мужской род, как у «год»)
_ORDINALS_1_19 = ("первый", "второй", "третий", "четвёртый", "пятый", "шестой",
                  "седьмой", "восьмой", "девятый", "десятый", "одиннадцатый",
                  "двенадцатый", "тринадцатый", "четырнадцатый", "пятнадцатый",
                  "шестнадцатый", "семнадцатый", "восемнадцатый", "девятнадцатый",
                  "двадцатый")
_TENS_ORDINALS = {2: "двадцатый", 3: "тридцатый", 4: "сороковой", 5: "пятидесятый",
                  6: "шестидесятый", 7: "семидесятый", 8: "восьмидесятый", 9: "девяностый"}


def _ordinal_2digits(n: int) -> str:
    """Порядковое 1..99: «семнадцатый», «двадцать первый», «девяносто третий»."""
    if n <= 20:
        return _ORDINALS_1_19[n - 1]
    tens, ones = divmod(n, 10)
    if ones == 0:
        return _TENS_ORDINALS[tens]
    return _TENS[tens] + " " + _ORDINALS_1_19[ones - 1]


def _year_ordinal(y: int) -> str:
    """Год порядковым: 1984 → «тысяча девятьсот восемьдесят четвёртый»,
    2017 → «две тысячи семнадцатый», 2000 → «двухтысячный»."""
    last2 = y % 100
    if y == 2000:
        return "двухтысячный"
    if 2001 <= y <= 2099:
        return "две тысячи " + _ordinal_2digits(last2)
    if 1100 <= y <= 1999:
        hundreds = (y - 1000) // 100
        prefix = "тысяча " + _HUNDREDS[hundreds]
        if last2 == 0:
            return {"тысяча девятьсот": "тысяча девятисотый"}.get(prefix, prefix)
        return prefix + " " + _ordinal_2digits(last2)
    return num_to_words(y)


def _ordinal_case(ordinal: str, case: str) -> str:
    """Склоняет последнее слово порядкового: им./род./предл."""
    head, _, last = ordinal.rpartition(" ")
    if case == "gen":  # ый→ого, ой→ого, ий→его
        for ending, new in (("ый", "ого"), ("ой", "ого"), ("ий", "его")):
            if last.endswith(ending):
                return (head + " " if head else "") + last[: -len(ending)] + new
    elif case == "prep":  # ый→ом, ой→ом, ий→ьем
        for ending, new in (("ый", "ом"), ("ой", "ом"), ("ий", "ьем")):
            if last.endswith(ending):
                return (head + " " if head else "") + last[: -len(ending)] + new
    return ordinal


# Десятилетия: «в 1990-х» → «в девяностых»
_DECADES = {1950: "пятьдесят", 1960: "шестьдесят", 1970: "семьдесят",
            1980: "восемьдесят", 1990: "девяносто", 2000: "двухтысяч",
            2010: "две тысячи десят", 2020: "двадцать двадцат"}


def _digit_words(n: str) -> str:
    return " ".join(_DIGIT_WORDS[int(d)] for d in n)


def _group_to_words(group: str) -> str:
    """Группа цифр телефона/серии как читают вслух: «790» → «семьсот девяносто»,
    «05» → «ноль пять», «45» → «сорок пять»."""
    if len(group) > 1 and group[0] == "0":  # ведущий ноль — по цифрам
        return _digit_words(group)
    return num_to_words(int(group))


TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):(\d{2})\b")
# Телефон: «+7 916 123-45-67», «8-499-123-45-67», сплошной 7+ цифр,
# либо группы цифр через дефис (не годы-диапазоны)
PHONE_RE = re.compile(r"\+\d[\d\- ()]{6,}\d|\b\d{7,}\b|\b\d+(?:-\d+)+\b")
YEAR_IN_CASE_RE = re.compile(r"([вкоснау]\s+)(1[5-9]\d\d|20\d\d)(\s+году\b)", re.IGNORECASE)
YEAR_WITH_GOD_RE = re.compile(r"\b(1[5-9]\d\d|20\d\d)(\s+год(?:а|у|ом)?\b)")
DECADE_RE = re.compile(r"\b(19[5-9]0|20[12]0)-х\b")
YEAR_RE = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")
PERCENT_RE = re.compile(r"(\d+)\s*%")

# Десятилетия: «в 1990-х» → «в девяностых»
DECADES = {1950: "пятидесятых", 1960: "шестидесятых", 1970: "семидесятых",
           1980: "восьмидесятых", 1990: "девяностых", 2000: "двухтысячных",
           2010: "две тысячи десятых", 2020: "двадцатых"}

# ----------------------------------------------------------------------
# Транслитерация остатков латиницы (бренды/имена, не покрытые SPEECH_SUBS)
# ----------------------------------------------------------------------
# Аббревиатуры читаются по названиям букв: FDA → «эф-ди-эй», IBM → «ай-би-эм»
_LATIN_LETTER_NAMES = {"a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф",
                       "g": "джи", "h": "эйч", "i": "ай", "j": "джей", "k": "кей", "l": "эл",
                       "m": "эм", "n": "эн", "o": "оу", "p": "пи", "q": "кью", "r": "ар",
                       "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл-ю", "x": "экс",
                       "y": "уай", "z": "зет"}
ABBR_RE = re.compile(r"\b[A-Z]{2,5}\b")
SINGLE_LETTER_RE = re.compile(r"\b([A-Za-z])\b")

# Диграфы дают осмысленную транскрипцию: Chicago → «Чикаго», а не «Цинаго»
_LATIN_DIGRAPH_MAP = {
    "sch": "ш", "tch": "ч", "ch": "ч", "sh": "ш", "zh": "ж", "kh": "х",
    "ph": "ф", "th": "т", "ck": "к", "qu": "кв", "ee": "и", "oo": "у",
    "ea": "и", "ou": "ау", "ai": "эй", "ay": "эй", "ey": "ей",
    "ja": "джа", "je": "дже", "ji": "джи", "jo": "джо", "ju": "джу",
    "ca": "ка", "co": "ко", "cu": "ку", "ci": "си", "cy": "сы",
    "ge": "дже", "gi": "джи",
}
_LATIN_SINGLE = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г",
                 "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н",
                 "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
                 "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з"}
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _abbr_to_letter_names(match: re.Match) -> str:
    return "-".join(_LATIN_LETTER_NAMES[c.lower()] for c in match.group(0))


def _translit_word(word: str) -> str:
    """Английское слово → русская транскрипция (Chicago → Чикаго, Jones → Джонес)."""
    lower = word.lower()
    parts: list[str] = []
    i = 0
    while i < len(word):
        for length in (3, 2, 1):
            chunk = lower[i:i + length]
            if len(chunk) == length and chunk in _LATIN_DIGRAPH_MAP:
                parts.append(_LATIN_DIGRAPH_MAP[chunk])
                i += length
                break
        else:
            parts.append(_LATIN_SINGLE.get(lower[i], lower[i]))
            i += 1
    result = "".join(parts)
    if word[0].isupper():
        result = result[:1].upper() + result[1:]
    return result


# ----------------------------------------------------------------------
# Обработчики чисел для подстановки в prepare()
# ----------------------------------------------------------------------
def _time_to_words(match: re.Match) -> str:
    """«14:30» → «четырнадцать тридцать», «9:05» → «девять ноль пять»."""
    hh, mm = int(match.group(1)), match.group(2)
    if mm == "00":
        return num_to_words(hh)
    if mm.startswith("0") or int(mm) < 10:
        return f"{num_to_words(hh)} ноль {num_to_words(int(mm))}"
    return f"{num_to_words(hh)} {num_to_words(int(mm))}"


def _phone_to_words(match: re.Match) -> str:
    """Телефон читается по группам, как записан: «+7 916 123-45-67» →
    «плюс семь, девятьсот шестнадцать, сто двадцать три, сорок пять,
    шестьдесят семь» — а не одним числом и не по одной цифре."""
    raw = match.group(0)
    # «1990-2000» — диапазон лет, не телефон
    if "-" in raw and all(len(g) == 4 for g in raw.split("-") if g):
        return raw
    plus = raw.startswith("+")
    groups = re.split(r"[\s\-()]+", raw.lstrip("+"))
    parts: list[str] = []
    for group in groups:
        if not group.isdigit():
            continue
        if len(group) > 4:  # длинный сплошной хвост — по цифрам
            parts.append(_digit_words(group))
        else:
            parts.append(_group_to_words(group))
    if not parts:
        return raw
    if plus:  # «плюс семь» читается слитно, без паузы
        return "плюс " + parts[0] + (", " + ", ".join(parts[1:]) if len(parts) > 1 else "")
    return ", ".join(parts)


def _year_in_case(match: re.Match) -> str:
    """«в 2017 году» → «в две тысячи семнадцатом году»."""
    return match.group(1) + _ordinal_case(_year_ordinal(int(match.group(2))), "prep") + match.group(3)


def _year_with_god(match: re.Match) -> str:
    """«2017 год» → «две тысячи семнадцатый год», «с 2017 года» → родительный."""
    year = int(match.group(1))
    tail = match.group(2)  # например « году»
    ending = tail.strip()[3:] if tail.strip().startswith("год") else ""
    case = {"у": "prep", "а": "gen"}.get(ending)
    ordinal = _ordinal_case(_year_ordinal(year), case) if case else _year_ordinal(year)
    return ordinal + tail


def _decade_to_words(match: re.Match) -> str:
    return DECADES.get(int(match.group(1)), match.group(0))


def _year_bare(match: re.Match) -> str:
    """Одинокий год — количественным: «в 2017» → «в две тысячи семнадцать»."""
    return num_to_words(int(match.group(1)))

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
        unit = "процент"
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        unit = "процента"
    else:
        unit = "процентов"
    return f"{num_to_words(n)} {unit}"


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

    # 2a. Английский текст (/voice на EN-документе): XTTS мультиязычен и читает
    # родной английский лучше, чем псевдо-русскую транслитерацию — правила
    # ниже только для русского, возвращаем лёгкую очистку
    latin = len(re.findall(r"[A-Za-z]", text))
    cyrillic = len(re.findall(r"[а-яёА-ЯЁ]", text))
    if latin > cyrillic:
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"

    # 2b. Числа, которые читаются особо — прописываем словами ДО остальных
    # замен (двоеточие ещё на месте, важно для времени)
    text = TIME_RE.sub(_time_to_words, text)
    text = PHONE_RE.sub(_phone_to_words, text)
    text = YEAR_IN_CASE_RE.sub(_year_in_case, text)
    text = YEAR_WITH_GOD_RE.sub(_year_with_god, text)
    text = DECADE_RE.sub(_decade_to_words, text)
    text = YEAR_RE.sub(_year_bare, text)

    # 3. Разворачиваем латиницу/аббревиатуры (длинные замены — первыми)
    for src, dst in SPEECH_SUBS:
        text = re.sub(re.escape(src), dst, text)

    # 3b. Остатки латиницы: аббревиатуры — по названиям букв (FDA → эф-ди-эй),
    # одиночные буквы тоже; остальное — транскрипция с диграфами
    # (не озвучивать «unknown» молчанием)
    text = ABBR_RE.sub(_abbr_to_letter_names, text)
    text = SINGLE_LETTER_RE.sub(lambda m: _LATIN_LETTER_NAMES[m.group(1).lower()], text)
    text = LATIN_WORD_RE.sub(lambda m: _translit_word(m.group(0)), text)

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
