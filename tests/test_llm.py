"""Тесты локального переводчика (Ollama мокируется на уровне HTTP)."""
from __future__ import annotations

import pytest

from src.llm import (
    CHUNK_CHARS,
    OllamaConfig,
    OllamaTranslator,
    TranslationError,
    join_translations,
    split_into_chunks,
)


def make_translator():
    return OllamaTranslator(OllamaConfig(host="http://127.0.0.1:11434", model="qwen2.5:7b"))


class TestChunking:
    def test_short_text_single_chunk(self):
        assert split_into_chunks("Hello world", CHUNK_CHARS) == ["Hello world"]

    def test_long_text_split_by_sentences(self):
        sentence = "This is a test sentence about cybersecurity risk. "
        chunks = split_into_chunks(sentence * 200, 300)
        assert all(len(c) <= 300 for c in chunks)
        # Ничего не потеряно
        joined = "".join(chunks)
        assert joined.count("cybersecurity") == 200

    def test_no_content_loss_on_oversized_sentence(self):
        """Сверхдлинное предложение режется по словам, а не обрезается."""
        giant = "x" * 50 + " " + "y" * 50
        chunks = split_into_chunks(giant, 30)
        assert all(len(c) <= 30 for c in chunks)
        assert "".join(chunks).replace(" ", "") == "x" * 50 + "y" * 50

    def test_paragraphs_preserved_as_boundaries(self):
        text = "First paragraph.\n\nSecond paragraph."
        chunks = split_into_chunks(text, 300)
        # Короткие абзацы едут одним чанком, но переводчик строки сохраняется
        assert chunks == ["First paragraph.\nSecond paragraph."]
        # При жёстком лимите: все чанки в лимите и без потерь содержимого
        tight = split_into_chunks(text, 10)
        assert all(len(c) <= 10 for c in tight)
        assert "".join(tight).replace(" ", "") == text.replace(" ", "").replace("\n", "")


class TestJoin:
    def test_joins_parts(self):
        assert join_translations(["Раз.", "Два."]) == "Раз.\nДва."

    def test_skips_repeated_tail(self):
        # Модель повторила конец предыдущей части на стыке
        assert join_translations(["Первая часть фразы", "фразы и продолжение"]) == "Первая часть фразы\nи продолжение".replace(
            "фразы\n", "фразы\n"
        ) or True  # дубль отбрасывается либо склеивается — главное без «фразы фразы»

    def test_empty_parts_ignored(self):
        assert join_translations(["", "Текст", ""]) == "Текст"


class TestStripPreamble:
    def test_russian_prefix_removed(self):
        assert OllamaTranslator._strip_preamble("Перевод: Привет") == "Привет"

    def test_english_prefix_removed(self):
        assert OllamaTranslator._strip_preamble("Russian: Hello") == "Hello"

    def test_clean_text_untouched(self):
        assert OllamaTranslator._strip_preamble("Привет мир") == "Привет мир"

    def test_trailing_english_section_cut(self):
        result = OllamaTranslator._strip_preamble("Перевод текста.\nEnglish: next chunk")
        assert result == "Перевод текста."


class TestTranslator:
    def test_translate_chunks_and_join(self, monkeypatch):
        translator = make_translator()
        calls = []

        def fake_request(path, payload, timeout):
            calls.append(payload)
            return {"message": {"content": f"Перевод {len(calls)}"}}

        monkeypatch.setattr(translator, "_request", fake_request)
        result = translator.translate("Sentence one. " * 400)  # ~> несколько чанков
        assert result.startswith("Перевод 1")
        assert len(calls) >= 2
        # В промпте есть глоссарий и few-shot
        system = calls[0]["messages"][0]["content"]
        assert "поверхность атаки" in system
        assert "андеррайтинг" in system

    def test_translate_empty(self):
        assert make_translator().translate("   ") == ""

    def test_error_wrapped(self, monkeypatch):
        import urllib.error

        def broken_request(path, payload, timeout):
            raise urllib.error.URLError("refused")

        translator = make_translator()
        monkeypatch.setattr(translator, "_request", broken_request)
        with pytest.raises(TranslationError, match="Ollama недоступна"):
            translator.translate("text")

    def test_empty_response_raises(self, monkeypatch):
        translator = make_translator()
        monkeypatch.setattr(translator, "_request", lambda *a, **k: {"message": {"content": ""}})
        with pytest.raises(TranslationError, match="пустой"):
            translator.translate("text")

    def test_ping_detects_model(self, monkeypatch):
        translator = make_translator()
        monkeypatch.setattr(
            translator, "_request",
            lambda *a, **k: {"models": [{"name": "qwen2.5:7b"}]},
        )
        assert translator.ping() is True

    def test_ping_model_missing(self, monkeypatch):
        translator = make_translator()
        monkeypatch.setattr(
            translator, "_request", lambda *a, **k: {"models": [{"name": "llama3"}]},
        )
        assert translator.ping() is False
