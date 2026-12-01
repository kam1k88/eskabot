"""Тесты аудио-процессора (ffprobe/ffmpeg вызовы мокируются)."""
from __future__ import annotations

import subprocess

import pytest

from src import audio_processor as ap
from src.audio_processor import (
    AudioProcessor,
    AudioTooLargeError,
    AudioTooLongError,
    FFmpegConvertError,
    FFmpegError,
    FFmpegProbeError,
)

MB = 1024 * 1024


def completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture()
def processor():
    return AudioProcessor(max_duration_sec=600, max_file_size_mb=19)


@pytest.fixture()
def audio_file(tmp_path):
    path = tmp_path / "voice.ogg"
    path.write_bytes(b"OGGDATA")
    return path


class TestValidateSize:
    def test_over_limit_raises(self, processor):
        with pytest.raises(AudioTooLargeError):
            processor.validate_size(19 * MB + 1)

    def test_under_limit_ok(self, processor):
        processor.validate_size(19 * MB)

    def test_unknown_size_ok(self, processor):
        processor.validate_size(None)


class TestProbeDuration:
    def test_parses_duration(self, processor, audio_file, monkeypatch):
        monkeypatch.setattr(ap.subprocess, "run", lambda *a, **k: completed(stdout="12.50\n"))
        assert processor.probe_duration(audio_file) == 12.5

    def test_probe_failure_raises(self, processor, audio_file, monkeypatch):
        monkeypatch.setattr(ap.subprocess, "run", lambda *a, **k: completed(stderr="boom", returncode=1))
        with pytest.raises(FFmpegProbeError, match="кодом 1"):
            processor.probe_duration(audio_file)

    def test_na_duration_raises(self, processor, audio_file, monkeypatch):
        monkeypatch.setattr(ap.subprocess, "run", lambda *a, **k: completed(stdout="N/A\n"))
        with pytest.raises(FFmpegProbeError, match="длительность"):
            processor.probe_duration(audio_file)

    def test_missing_binary_raises(self, processor, audio_file, monkeypatch):
        def raise_fn(*args, **kwargs):
            raise FileNotFoundError("ffmpeg")

        monkeypatch.setattr(ap.subprocess, "run", raise_fn)
        with pytest.raises(FFmpegError, match="не найден"):
            processor.probe_duration(audio_file)


class TestPrepareAudio:
    def test_too_long_rejected_before_convert(self, processor, audio_file, monkeypatch):
        monkeypatch.setattr(ap.subprocess, "run", lambda *a, **k: completed(stdout="601.0\n"))
        with pytest.raises(AudioTooLongError):
            processor.prepare_audio(audio_file, audio_file.parent)

    def test_convert_failure_raises(self, processor, audio_file, monkeypatch):
        monkeypatch.setattr(ap.subprocess, "run", lambda *a, **k: completed(stdout="5.0\n"))
        # probe успешен, конвертация падает: второй вызов возвращает ошибку
        calls = {"n": 0}

        def fake_run(cmd, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return completed(stdout="5.0\n")
            return completed(stderr="Invalid data", returncode=1)

        monkeypatch.setattr(ap.subprocess, "run", fake_run)
        with pytest.raises(FFmpegConvertError, match="Invalid data"):
            processor.prepare_audio(audio_file, audio_file.parent)

    def test_successful_prepare(self, processor, audio_file, tmp_path, monkeypatch):
        def fake_run(cmd, **kwargs):
            if cmd[0] == "ffprobe":
                return completed(stdout="5.0\n")
            # ffmpeg: создаём «выходной» файл
            for arg in cmd:
                if str(arg).endswith(".wav"):
                    from pathlib import Path

                    Path(arg).write_bytes(b"RIFF")
            return completed()

        monkeypatch.setattr(ap.subprocess, "run", fake_run)
        wav, duration = processor.prepare_audio(audio_file, tmp_path)
        assert duration == 5.0
        assert wav.name == "audio_16k_mono.wav"
        assert wav.exists()

    def test_timeout_raises(self, processor, audio_file, monkeypatch):
        def raise_fn(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=600)

        monkeypatch.setattr(ap.subprocess, "run", raise_fn)
        with pytest.raises(FFmpegError, match="таймаут"):
            processor.prepare_audio(audio_file, audio_file.parent)
