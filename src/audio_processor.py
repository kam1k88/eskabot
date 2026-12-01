"""Аудио-конвейер: проверка лимитов, ffprobe (длительность), ffmpeg (WAV 16 кГц mono).

Всё распознавание работает с унифицированным входом — WAV 16 кГц моно,
в который конвертируются OGG/Opus (голосовые), MP3, M4A и прочие форматы.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# Не открывать консольные окна при запуске ffmpeg из GUI/сервиса Windows
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MB = 1024 * 1024


class AudioProcessingError(RuntimeError):
    """Базовая ошибка обработки аудио."""


class AudioTooLargeError(AudioProcessingError):
    def __init__(self, size_bytes: int, limit_mb: int) -> None:
        self.size_bytes = size_bytes
        self.limit_mb = limit_mb
        super().__init__(
            f"Размер файла {size_bytes / MB:.1f} МБ превышает лимит {limit_mb} МБ"
        )


class AudioTooLongError(AudioProcessingError):
    def __init__(self, actual_sec: float, limit_sec: int) -> None:
        self.actual_sec = actual_sec
        self.limit_sec = limit_sec
        super().__init__(f"Длительность {actual_sec:.0f} с превышает лимит {limit_sec} с")


class FFmpegError(AudioProcessingError):
    """Ошибка запуска/выполнения ffmpeg или ffprobe."""


class FFmpegProbeError(FFmpegError):
    pass


class FFmpegConvertError(FFmpegError):
    pass


class AudioProcessor:
    def __init__(
        self,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        max_duration_sec: int = 600,
        max_file_size_mb: int = 19,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.max_duration_sec = max_duration_sec
        self.max_file_size_mb = max_file_size_mb

    @property
    def _max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * MB

    def validate_size(self, size_bytes: int | None) -> None:
        """Проверяет размер; None (неизвестен) — пропускает."""
        if size_bytes is None:
            return
        if size_bytes > self._max_file_size_bytes:
            raise AudioTooLargeError(size_bytes, self.max_file_size_mb)

    def probe_duration(self, audio_path: Path) -> float:
        """Возвращает длительность аудио в секундах (через ffprobe)."""
        cmd = [
            self.ffprobe_path, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ]
        result = self._run(cmd, timeout=60, what="ffprobe")
        raw = (result.stdout or "").strip().splitlines()[0] if (result.stdout or "").strip() else ""
        try:
            return float(raw)
        except ValueError as exc:
            raise FFmpegProbeError(
                f"ffprobe не смог определить длительность ({raw or 'пустой вывод'}); "
                f"stderr: {(result.stderr or '').strip()[-300:]}"
            ) from exc

    def convert_to_wav(self, src: Path, dst: Path) -> None:
        """Конвертирует аудио в WAV 16 кГц моно (без видео)."""
        cmd = [
            self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src),
            "-vn", "-ac", "1", "-ar", "16000",
            "-f", "wav", str(dst),
        ]
        self._run(cmd, timeout=600, what="ffmpeg")

    def prepare_audio(self, src: Path, work_dir: Path) -> tuple[Path, float]:
        """Проверяет длительность и конвертирует файл. Возвращает (wav, длительность)."""
        duration = self.probe_duration(src)
        if duration > self.max_duration_sec:
            raise AudioTooLongError(duration, self.max_duration_sec)
        dst = work_dir / "audio_16k_mono.wav"
        self.convert_to_wav(src, dst)
        if not dst.exists() or dst.stat().st_size == 0:
            raise FFmpegConvertError("ffmpeg не создал выходной файл")
        logger.debug("Аудио подготовлено: %s (%.1f с)", dst.name, duration)
        return dst, duration

    def convert_to_voice_ogg(self, src: Path, dst: Path) -> None:
        """Конвертирует аудио в OGG/Opus — формат голосовых сообщений Telegram."""
        cmd = [
            self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-c:a", "libopus", "-b:a", "48k", "-ar", "48000",
            "-application", "voip", str(dst),
        ]
        self._run(cmd, timeout=300, what="ffmpeg")

    def cut_segment(self, src: Path, dst: Path, start: float, seconds: float) -> None:
        """Вырезает фрагмент аудио (для референсов голоса XTTS)."""
        cmd = [
            self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start:.2f}", "-t", f"{seconds:.2f}", "-i", str(src),
            "-c", "copy", str(dst),
        ]
        self._run(cmd, timeout=120, what="ffmpeg")

    def concat_audio(self, sources: list[Path], dst: Path) -> None:
        """Склеивает аудиофайлы в один (concat-демуксер, без перекодирования)."""
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8"
        ) as listing:
            listing.write("\n".join(f"file '{p.as_posix()}'" for p in sources))
            list_path = Path(listing.name)
        try:
            cmd = [
                self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(list_path),
                "-c", "copy", str(dst),
            ]
            self._run(cmd, timeout=1800, what="ffmpeg")
        finally:
            list_path.unlink(missing_ok=True)

    def _run(self, cmd: list[str], timeout: int, what: str) -> subprocess.CompletedProcess:
        logger.debug("Запуск: %s", " ".join(cmd))
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise FFmpegError(
                f"{what} не найден ('{cmd[0]}'). Установите FFmpeg и/или проверьте "
                f"переменные FFMPEG_PATH/FFPROBE_PATH в .env."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise FFmpegError(f"{what} превысил таймаут {timeout} с") from exc
        if result.returncode != 0:
            tail = (result.stderr or result.stdout or "").strip()[-300:]
            if what == "ffprobe":
                raise FFmpegProbeError(f"ffprobe завершился с кодом {result.returncode}: {tail}")
            raise FFmpegConvertError(f"ffmpeg завершился с кодом {result.returncode}: {tail}")
        return result
