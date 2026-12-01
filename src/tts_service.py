"""Обёртка бота над синтезом XTTS-v2 (subprocess в отдельном venv .venv-tts).

Проверка готовности TTS кэшируется: если стек не установлен, перевод
уходит текстом, а озвучка честно помечается как недоступная.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class TtsError(RuntimeError):
    """Ошибка синтеза речи."""


class TtsService:
    """Синтез XTTS-v2 + библиотека именованных голосов (клонирование по сэмплу)."""

    def __init__(
        self,
        tts_python: Path,
        synth_script: Path,
        voices_dir: Path,
        tts_home: Path | None = None,
        hf_home: Path | None = None,
        silero_script: Path | None = None,
        silero_speaker: str = "xenia",
    ) -> None:
        self._python = Path(tts_python)
        self._script = Path(synth_script)
        self._voices_dir = Path(voices_dir)
        self._tts_home = Path(tts_home) if tts_home else None
        self._hf_home = Path(hf_home) if hf_home else None
        self._silero_script = Path(silero_script) if silero_script else None
        self._silero_speaker = silero_speaker
        self._availability: bool | None = None
        self._lock = threading.Lock()  # одна GPU-задача TTS одновременно
        self._voice_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Именованные голоса (XTTS клонирует тембр по референсу, zero-shot)
    # ------------------------------------------------------------------

    def voice_path(self, name: str = "default") -> Path:
        return self._voices_dir / f"{name}.wav"

    def has_voice(self, name: str) -> bool:
        return self.voice_path(name).exists()

    def list_voices(self) -> list[str]:
        if not self._voices_dir.exists():
            return []
        return sorted(p.stem for p in self._voices_dir.glob("*.wav"))

    def save_voice_reference(self, wav_path: Path, name: str = "default") -> int:
        """Сохраняет WAV-референс как голос с заданным именем."""
        with self._voice_lock:
            target = self.voice_path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = wav_path.read_bytes()
            target.write_bytes(data)
            logger.info("Сохранён референс голоса '%s': %s (%d байт)", name, target, len(data))
            return len(data)

    def available(self) -> bool:
        """Готов ли стек TTS (venv + скрипт). Результат кэшируется."""
        if self._availability is None:
            self._availability = (
                self._python.exists() and self._script.exists()
            )
            if not self._availability:
                logger.warning(
                    "TTS недоступен: нет %s или %s (см. README, раздел «Озвучка»)",
                    self._python, self._script,
                )
        return self._availability

    # ------------------------------------------------------------------

    def synthesize_to_mp3(self, text_file: Path, out_mp3: Path, voice_name: str | None = None) -> Path:
        """Озвучивает текстовый файл в mp3 (блокирующий вызов, до минут на главу).

        Маршрутизация: без имени голоса — Silero v5 (диктор, CPU, интонация);
        с именем — XTTS-v2 (клонирование по референсу voices/<имя>.wav, GPU).
        """
        if not self.available():
            raise TtsError("TTS-стек не установлен (нет .venv-tts)")

        use_silero = voice_name is None and self._silero_script is not None
        if use_silero:
            cmd = [
                str(self._python), "-u", str(self._silero_script),
                "--text", str(text_file), "--out", str(out_mp3),
                "--speaker", self._silero_speaker,
            ]
        else:
            cmd = [
                str(self._python), "-u", str(self._script),
                "--text", str(text_file), "--out", str(out_mp3),
            ]
            voice = self.voice_path(voice_name or "default")
            if voice.exists():
                cmd += ["--voice", str(voice)]
        with self._lock:
            logger.info(
                "TTS: запускаю синтез (%s, движок: %s)",
                out_mp3.name, "silero" if use_silero else f"xtts/{voice_name or 'default'}",
            )
            env = dict(os.environ)
            if self._tts_home:
                env["TTS_HOME"] = str(self._tts_home)
            if self._hf_home:
                # Кеш HuggingFace (веса XTTS ~2 ГБ) — вне системного диска
                env["HF_HOME"] = str(self._hf_home)
            env.setdefault("COQUI_TOS_AGREED", "1")  # CPML: некоммерческое использование
            env.setdefault("HF_HUB_DISABLE_XET", "1")  # xet-протокол нестабилен в этой сети
            env.setdefault("HF_HUB_OFFLINE", "1")  # модель уже в кеше HF_HOME
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                creationflags=_CREATE_NO_WINDOW,
                env=env,
            )
        stdout = (result.stdout or "").strip().splitlines()
        if result.returncode != 0:
            tail = " | ".join(stdout[-3:]) or (result.stderr or "")[-300:]
            raise TtsError(f"Синтез завершился с кодом {result.returncode}: {tail}")
        if not out_mp3.exists():
            raise TtsError("Синтез не создал выходной файл")
        progress = [line for line in stdout if line.startswith(("DONE", "CHUNKS"))]
        logger.info("TTS: готово (%s)", "; ".join(progress[-2:]))
        return out_mp3
