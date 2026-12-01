"""Тесты менеджера модели: единственная загрузка, выбор устройства, fallback."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.model_manager import ModelLoadError, ModelManager, TranscriptionError


class FakeEngine:
    name = "fake"

    def __init__(self, cuda: bool = False, fail_load: bool = False, fail_transcribe: bool = False):
        self._cuda = cuda
        self._fail_load = fail_load
        self._fail_transcribe = fail_transcribe
        self.load_calls: list[tuple[str, Path]] = []
        self.device_in_use = "cpu"

    def cuda_available(self) -> bool:
        return self._cuda

    def load(self, device: str, models_dir: Path) -> None:
        if self._fail_load:
            raise RuntimeError("не удалось скачать чекпоинт")
        self.load_calls.append((device, models_dir))
        self.device_in_use = device

    def transcribe(self, wav_path: Path, duration_sec: float) -> str:
        if self._fail_transcribe:
            raise RuntimeError("инференс упал")
        return "расшифровка"


class TestLoad:
    def test_loads_once_on_cpu(self, tmp_path):
        engine = FakeEngine(cuda=False)
        manager = ModelManager(engine, device="cpu")
        manager.load(tmp_path)
        assert engine.load_calls == [("cpu", tmp_path)]
        assert manager.device_in_use == "cpu"
        assert manager.engine_name == "fake"

    def test_cuda_requested_and_available(self, tmp_path):
        engine = FakeEngine(cuda=True)
        manager = ModelManager(engine, device="cuda")
        manager.load(tmp_path)
        assert engine.load_calls[0][0] == "cuda"

    def test_cuda_unavailable_falls_back_to_cpu(self, tmp_path, caplog):
        engine = FakeEngine(cuda=False)
        manager = ModelManager(engine, device="cuda", fallback_to_cpu=True)
        manager.load(tmp_path)
        assert engine.load_calls[0][0] == "cpu"
        assert any("CUDA недоступна" in r.message for r in caplog.records)

    def test_cuda_unavailable_no_fallback_raises(self, tmp_path):
        engine = FakeEngine(cuda=False)
        manager = ModelManager(engine, device="cuda", fallback_to_cpu=False)
        with pytest.raises(ModelLoadError, match="CUDA"):
            manager.load(tmp_path)
        assert engine.load_calls == []  # модель не загружалась вовсе

    def test_engine_load_failure_wrapped(self, tmp_path):
        manager = ModelManager(FakeEngine(fail_load=True), device="cpu")
        with pytest.raises(ModelLoadError, match="чекпоинт"):
            manager.load(tmp_path)


class TestTranscribe:
    def test_returns_result_with_duration(self, tmp_path):
        manager = ModelManager(FakeEngine(), device="cpu")
        manager.load(tmp_path)
        result = manager.transcribe(Path("x.wav"), duration_sec=12.5)
        assert result.text == "расшифровка"
        assert result.duration == 12.5

    def test_not_loaded_raises(self):
        manager = ModelManager(FakeEngine(), device="cpu")
        with pytest.raises(TranscriptionError, match="не загружена"):
            manager.transcribe(Path("x.wav"))

    def test_engine_error_wrapped(self, tmp_path):
        manager = ModelManager(FakeEngine(fail_transcribe=True), device="cpu")
        manager.load(tmp_path)
        with pytest.raises(TranscriptionError, match="инференс"):
            manager.transcribe(Path("x.wav"), 5.0)

    def test_model_manager_with_real_whisper_engine_fake_module(self, tmp_path, monkeypatch):
        """Интеграционная проверка: ModelManager + WhisperEngine с моком faster-whisper."""
        import sys
        import types

        recorded = {}

        def fake_transcribe(path, language=None, vad_filter=False):
            recorded["language"] = language
            return (
                iter([types.SimpleNamespace(text="реальный текст")]),
                types.SimpleNamespace(language="ru", duration=2.0),
            )

        fake_model = MagicMock()
        fake_model.transcribe.side_effect = fake_transcribe
        fake_whisper = types.SimpleNamespace(
            WhisperModel=lambda size, **kw: recorded.update(size=size, **kw) or fake_model
        )
        monkeypatch.setitem(sys.modules, "faster_whisper", fake_whisper)

        from src.stt_engine import WhisperEngine

        manager = ModelManager(
            WhisperEngine(model_size="small", compute_type="int8", language="ru"),
            device="cpu",
        )
        manager.load(tmp_path)
        result = manager.transcribe(Path("x.wav"), duration_sec=2.0)
        assert result.text == "реальный текст"
        assert recorded["language"] == "ru"
        assert recorded["device"] == "cpu"
