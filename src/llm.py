"""Локальный LLM-переводчик через Ollama (qwen2.5 и др.), EN→RU с ИБ-глоссарием.

Работает по HTTP с Ollama (OLLAMA_HOST), длинный текст режется на части по
границам предложений. Никаких облачных API — только локальный инференс.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass

from src.glossary_ib import FEW_SHOT_EXAMPLES, GLOSSARY_LINES

logger = logging.getLogger(__name__)

CHUNK_CHARS = 1200  # меньше = меньше риска переполнения контекста

SYSTEM_PROMPT = """You are a professional literary translator of non-fiction books \
from English to Russian. Translate the user's text into Russian.

CRITICAL: Output ONLY Russian (Cyrillic) text. NEVER output Chinese characters, \
Japanese, Korean, or any non-Cyrillic script. NEVER leave Latin letters in the \
output: transliterate ALL proper names, brands, organizations and abbreviations \
into Russian transcription (Jones → Джонс, Lloyd's → Ллойдс, Chicago → Чикаго, \
Merck → Мерк, FDA → ФДА, NIST → НИСТ). If you cannot translate a word, \
transliterate it into Cyrillic.

Rules:
- Output ONLY the Russian translation. No comments, no original text.
- Never skip or summarize content — translate EVERY sentence.
- Keep the author's style; expand idioms naturally; keep numbers and facts exact.
- Strictly follow the terminology glossary below.
- Keep phone numbers, years and clock time as digits with their original
  grouping (8-499-123-45-67, 2017, 14:30) — they are expanded for speech later.

Glossary (EN -> RU):
{glossary}"""

# Детектор CJK-иероглифов в выводе (qwen иногда падает в китайский)
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


@dataclass(frozen=True)
class OllamaConfig:
    host: str
    model: str
    timeout: int = 300


class TranslationError(RuntimeError):
    """Ошибка локального перевода (Ollama недоступна/ответила некорректно)."""


class OllamaTranslator:
    def __init__(self, config: OllamaConfig) -> None:
        self._config = config
        examples = "\n\n".join(
            f"English: {en}\nRussian: {ru}" for en, ru in FEW_SHOT_EXAMPLES
        )
        self._system = SYSTEM_PROMPT.format(glossary="\n".join(GLOSSARY_LINES))
        self._system += "\n\nReference translations (style examples):\n" + examples

    # ------------------------------------------------------------------
    # Публичное API
    # ------------------------------------------------------------------

    def ping(self) -> bool:
        """Проверяет доступность Ollama и модели."""
        try:
            tags = self._request("/api/tags", payload=None, timeout=10)
            models = [m.get("name", "") for m in tags.get("models", [])]
            base = self._config.model.split(":")[0]
            ok = any(m == self._config.model or m.startswith(base + ":") for m in models)
            if not ok:
                logger.warning("Ollama доступна, но модель %s не найдена: %s",
                               self._config.model, models)
            return ok
        except Exception as exc:
            logger.warning("Ollama недоступна (%s): %s", self._config.host, exc)
            return False

    def translate(self, text: str, on_progress=None) -> str:
        """Переводит произвольный EN-текст (с разбиением на части, параллельно)."""
        text = (text or "").strip()
        if not text:
            return ""
        chunks = split_into_chunks(text, CHUNK_CHARS)
        total = len(chunks)
        parts: list[str | None] = [None] * total
        done_count = [0]
        lock = threading.Lock()

        def worker(index: int, chunk: str) -> None:
            result = self._translate_chunk(chunk)
            parts[index] = result
            with lock:
                done_count[0] += 1
                if on_progress:
                    on_progress(total, done_count[0])

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda pair: worker(pair[0], pair[1]), enumerate(chunks)))
        return join_translations([p for p in parts if p])

    # ------------------------------------------------------------------
    # Внутреннее
    # ------------------------------------------------------------------

    def _translate_chunk(self, chunk: str) -> str:
        payload = {
            "model": self._config.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": self._system},
                {"role": "user", "content": chunk},
            ],
            "options": {
                "temperature": 0.1,
                "num_predict": 4096,
                "num_ctx": 8192,
                "repeat_penalty": 1.1,
            },
        }
        try:
            response = self._request("/api/chat", payload, timeout=self._config.timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TranslationError(
                f"Ollama недоступна по адресу {self._config.host}: {exc}. "
                "Запустите Ollama и проверьте OLLAMA_HOST в .env."
            ) from exc
        content = (response.get("message") or {}).get("content")
        if not content or not str(content).strip():
            raise TranslationError(f"Ollama вернула пустой ответ: {str(response)[:200]}")
        result = self._strip_preamble(str(content).strip())

        # qwen иногда падает в китайский — детектим и переспрашиваем
        if CJK_RE.search(result):
            logger.warning("CJK в выводе (%d зн.) — перезапрос", len(result))
            retry_payload = dict(payload)
            retry_payload["messages"] = [
                {"role": "system", "content": self._system},
                {"role": "user", "content": chunk + "\n\nIMPORTANT: Respond ONLY in Russian Cyrillic text. No Chinese/Japanese/Korean characters."},
            ]
            retry_payload["options"]["temperature"] = 0.0
            try:
                retry_resp = self._request("/api/chat", retry_payload, timeout=self._config.timeout)
                retry_content = (retry_resp.get("message") or {}).get("content", "")
                retry_result = self._strip_preamble(str(retry_content).strip())
                if retry_result and not CJK_RE.search(retry_result):
                    return retry_result
            except Exception:
                pass
            # Если и retry с CJK — вычищаем иероглифы
            logger.warning("Retry тоже с CJK — вычищаем")
            result = CJK_RE.sub("", result)

        return result

    @staticmethod
    def _strip_preamble(text: str) -> str:
        """Qwen иногда добавляет 'Russian:'/'Перевод:' — срезаем такие префиксы."""
        for prefix in ("Russian:", " russian:", "Перевод:", "перевод:"):
            if text.lower().startswith(prefix.lower()):
                text = text[len(prefix):].strip()
                break
        # Обрезаем возможный хвост «English: ...» (модель продолжила диалог)
        tail = re.search(r"\n\s*(English|Перевод текста|Примечания?)\s*:", text)
        if tail:
            text = text[: tail.start()].rstrip()
        return text.strip().strip('"')

    def _request(self, path: str, payload: dict | None, timeout: int) -> dict:
        url = self._config.host.rstrip("/") + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        # Локальный хост — никогда не через прокси
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))


def split_into_chunks(text: str, limit: int) -> list[str]:
    """Режет текст по абзацам/словам без потери содержимого, ≤ limit символов."""

    def hard_split(piece: str) -> list[str]:
        """Пословное разбиение сверхдлинного фрагмента (без обрезки хвоста)."""
        parts: list[str] = []
        while len(piece) > limit:
            window = piece[:limit]
            cut = window.rfind(" ")
            cut = cut if cut > limit // 2 else limit
            parts.append(piece[:cut].rstrip())
            piece = piece[cut:].lstrip()
        if piece:
            parts.append(piece)
        return parts

    chunks: list[str] = []
    current = ""
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        pieces = [paragraph] if len(paragraph) <= limit else hard_split(paragraph)
        for piece in pieces:
            candidate = (current + "\n" + piece).strip() if current else piece
            if len(candidate) > limit and current:
                chunks.append(current)
                current = piece
            else:
                current = candidate
    if current:
        chunks.append(current)
    return chunks


def join_translations(parts: list[str]) -> str:
    """Склеивает переводы частей, избегая дублей на стыках."""
    result = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if not result:
            result = part
        elif result.rstrip().endswith(part[:40]) and len(part) > 40:
            continue  # модель повторила конец предыдущей части
        else:
            result += "\n" + part
    return result.strip()
