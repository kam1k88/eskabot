"""Тесты движков распознавания (faster-whisper и gigaam мокируются)."""
from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src import stt_engine as ste
from src.stt_engine import (
    GigaAMEngine,
    WhisperEngine,
    _extract_gigaam_text,
    create_engine,
)


class TestGigaamTextExtraction:
    def test_short_result_text(self):
        result = types.SimpleNamespace(text="Привет мир")
        assert _extract_gigaam_text(result) == "Привет мир"

    def test_longform_result_segments(self):
        result = types.SimpleNamespace(segments=[
            types.SimpleNamespace(text=" Первая часть. "),
            types.SimpleNamespace(text="Вторая часть."),
            types.SimpleNamespace(text=""),  # пустые сегменты отбрасываются
        ])
        assert _extract_gigaam_text(result) == "Первая часть. Вторая часть."

    def test_dual_head_dict_prefers_e2e(self):
        result = {
            "raw": types.SimpleNamespace(text="сырой текст"),
            "e2e": types.SimpleNamespace(text="Красивый текст с пунктуацией."),
        }
        assert _extract_gigaam_text(result) == "Красивый текст с пунктуацией."

    def test_dict_without_e2e_takes_first(self):
        result = {"x": types.SimpleNamespace(text="текст")}
        assert _extract_gigaam_text(result) == "текст"


class TestGigaAMEngine:
    @pytest.fixture()
    def engine(self):
        return GigaAMEngine("v3_e2e_rnnt")

    def test_load_passes_device_and_cache(self, engine, tmp_path, monkeypatch):
        recorded = {}
        fake_model = MagicMock()
        fake_gigaam = types.SimpleNamespace(
            load_model=lambda name, **kw: recorded.update(name=name, **kw) or fake_model
        )
        monkeypatch.setitem(sys.modules, "gigaam", fake_gigaam)
        engine.load("cuda", tmp_path)
        assert recorded["name"] == "v3_e2e_rnnt"
        assert recorded["device"] == "cuda"
        assert recorded["fp16_encoder"] is True
        assert recorded["download_root"] == str(tmp_path / "gigaam")
        assert engine.device_in_use == "cuda"

    def test_load_cpu_disables_fp16(self, engine, tmp_path, monkeypatch):
        recorded = {}
        fake_gigaam = types.SimpleNamespace(
            load_model=lambda name, **kw: recorded.update(**kw) or MagicMock()
        )
        monkeypatch.setitem(sys.modules, "gigaam", fake_gigaam)
        engine.load("cpu", tmp_path)
        assert recorded["fp16_encoder"] is False

    def test_short_audio_uses_transcribe(self, engine):
        engine._model = MagicMock()
        engine._model.transcribe.return_value = types.SimpleNamespace(text="короткий")
        assert engine.transcribe(Path("a.wav"), 10.0) == "короткий"
        engine._model.transcribe_longform.assert_not_called()

    def test_long_audio_uses_longform(self, engine):
        engine._model = MagicMock()
        engine._model.transcribe_longform.return_value = types.SimpleNamespace(segments=[
            types.SimpleNamespace(text="часть один."), types.SimpleNamespace(text="часть два."),
        ])
        assert engine.transcribe(Path("a.wav"), 120.0) == "часть один. часть два."
        engine._model.transcribe.assert_not_called()

    def test_transcribe_error_wrapped(self, engine):
        engine._model = MagicMock()
        engine._model.transcribe.side_effect = RuntimeError("kaboom")
        with pytest.raises(ste.SttEngineError, match="GigaAM"):
            engine.transcribe(Path("a.wav"), 10.0)

    def test_not_loaded_raises(self, engine):
        with pytest.raises(ste.SttEngineError, match="не загружена"):
            engine.transcribe(Path("a.wav"), 10.0)


class TestWhisperEngine:
    @pytest.fixture()
    def engine(self):
        return WhisperEngine(model_size="small", compute_type="int8", language="ru")

    def test_load_passes_params(self, engine, tmp_path, monkeypatch):
        recorded = {}
        fake_whisper = types.SimpleNamespace(
            WhisperModel=lambda size, **kw: recorded.update(size=size, **kw) or MagicMock()
        )
        monkeypatch.setitem(sys.modules, "faster_whisper", fake_whisper)
        engine.load("cpu", tmp_path)
        assert recorded["size"] == "small"
        assert recorded["device"] == "cpu"
        assert recorded["compute_type"] == "int8"
        assert recorded["download_root"] == str(tmp_path / "whisper")

    def test_transcribe_joins_segments(self, engine):
        engine._model = MagicMock()
        engine._model.transcribe.return_value = (
            iter([types.SimpleNamespace(text=" Привет "), types.SimpleNamespace(text="мир.")]),
            types.SimpleNamespace(language="ru", duration=3.0),
        )
        assert engine.transcribe(Path("a.wav"), 3.0) == "Привет мир."

    def test_transcribe_error_wrapped(self, engine):
        engine._model = MagicMock()
        engine._model.transcribe.side_effect = RuntimeError("ct2 error")
        with pytest.raises(ste.SttEngineError, match="whisper"):
            engine.transcribe(Path("a.wav"), 3.0)


class TestCreateEngine:
    def test_whisper_selected(self, settings):
        engine = create_engine(settings)
        assert isinstance(engine, WhisperEngine)

    def test_gigaam_selected(self, settings):
        object.__setattr__(settings, "stt_engine", "gigaam")
        assert isinstance(create_engine(settings), GigaAMEngine)
