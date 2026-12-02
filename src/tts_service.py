"""Обёртка бота над синтезом XTTS-v2 (subprocess в отдельном venv .venv-tts).

Проверка готовности TTS кэшируется: если стек не установлен, перевод
уходит текстом, а озвучка честно помечается как недоступная.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# С какого объёма текста гоняем XTTS в 2 параллельных процесса: длинные
# тексты синтезируются заметно быстрее, GPU не простаивает между чанками.
# Ниже порога накладные расходы загрузки модели перевешивают выгоду.
XTTS_PARALLEL_MIN_CHUNKS = 16


class TtsError(RuntimeError):
    """Ошибка синтеза речи."""


# Встроенные дикторы Silero v5_6_ru (для озвучки без клонирования)
SILERO_SPEAKERS: tuple[str, ...] = ("xenia", "kseniya", "baya", "eugene", "aidar")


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
        ollama_host: str | None = None,
        ollama_model: str | None = None,
    ) -> None:
        self._python = Path(tts_python)
        self._script = Path(synth_script)
        self._voices_dir = Path(voices_dir)
        self._tts_home = Path(tts_home) if tts_home else None
        self._hf_home = Path(hf_home) if hf_home else None
        self._silero_script = Path(silero_script) if silero_script else None
        self._silero_speaker = silero_speaker
        self._ollama_host = ollama_host
        self._ollama_model = ollama_model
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

    def is_known_voice(self, name: str) -> bool:
        """Именованный клон (voices/<имя>.wav) или встроенный диктор Silero."""
        return self.has_voice(name) or name in SILERO_SPEAKERS

    # ------------------------------------------------------------------
    # Голос по умолчанию (персистентно: voices/.default_voice)
    # ------------------------------------------------------------------

    @property
    def _default_marker(self) -> Path:
        return self._voices_dir / ".default_voice"

    def default_voice(self) -> str | None:
        """Имя голоса по умолчанию (None — SILERO_SPEAKER из .env)."""
        try:
            name = self._default_marker.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return name or None

    def set_default_voice(self, name: str | None) -> None:
        """Запоминает голос по умолчанию (name=None — сброс на .env)."""
        self._voices_dir.mkdir(parents=True, exist_ok=True)
        if name:
            self._default_marker.write_text(name, encoding="utf-8")
        else:
            self._default_marker.unlink(missing_ok=True)
        logger.info("Голос по умолчанию: %s", name or "(SILERO_SPEAKER из .env)")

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

    # ------------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        if self._tts_home:
            env["TTS_HOME"] = str(self._tts_home)
        if self._hf_home:
            # Кеш HuggingFace (веса XTTS ~2 ГБ) — вне системного диска
            env["HF_HOME"] = str(self._hf_home)
        env.setdefault("COQUI_TOS_AGREED", "1")  # CPML: некоммерческое использование
        env.setdefault("HF_HUB_DISABLE_XET", "1")  # xet-протокол нестабилен в этой сети
        env.setdefault("HF_HUB_OFFLINE", "1")  # модель уже в кеше HF_HOME
        return env

    def _unload_ollama(self) -> None:
        """Просит Ollama выгрузить модель (keep_alive=0): XTTS на 8 ГБ VRAM
        падает, если после перевода модель ещё держит видеопамять."""
        if not self._ollama_host or not self._ollama_model:
            return
        try:
            import json
            import urllib.request

            data = json.dumps({"model": self._ollama_model, "keep_alive": 0}).encode()
            req = urllib.request.Request(
                self._ollama_host.rstrip("/") + "/api/generate", data=data, method="POST"
            )
            req.add_header("Content-Type", "application/json")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=30):
                pass
            logger.info("Ollama: модель выгружена перед XTTS (VRAM свободна)")
        except Exception as exc:
            logger.debug("Ollama unload не удался (не критично): %s", exc)

    def _run_synthesis(
        self,
        cmd: list[str],
        on_done: Callable[[int, int], None] | None = None,
    ) -> list[str]:
        """Запускает tts-скрипт, парсит «DONE i/N» из stdout, возвращает хвост лога."""
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_CREATE_NO_WINDOW,
            env=self._env(),
        )
        last_lines: list[str] = []
        try:
            assert process.stdout is not None
            for line in process.stdout:
                line = line.strip()
                if not line:
                    continue
                last_lines.append(line)
                if line.startswith("DONE") and on_done:
                    # «DONE 17/520» -> прогресс в статусное сообщение
                    try:
                        done, total = line.split()[1].split("/")
                        on_done(int(done), int(total))
                    except Exception:
                        pass
            stderr = (process.stderr.read() or "") if process.stderr else ""
            returncode = process.wait(timeout=600)
        finally:
            if process.poll() is None:  # страховка от зависшего процесса
                process.kill()
        if returncode != 0:
            tail = " | ".join(last_lines[-3:]) or stderr[-300:]
            raise TtsError(f"Синтез завершился с кодом {returncode}: {tail}")
        return last_lines

    def _synth_xtts_parallel(
        self,
        text_file: Path,
        out_mp3: Path,
        voice: Path,
        total_chunks: int,
        on_progress: Callable[[str], None] | None,
    ) -> None:
        """Два параллельных процесса XTTS на половинах текста.

        Один процесс между чанками простаивает на CPU (токенизация/запись),
        GPU работает пилой; два сглаживают загрузку и удваивают throughput
        (проверено в book_to_audio: 2 воркера = ~99% GPU)."""
        import tempfile

        try:
            from scripts.tts_synthesize import split_sentences
        except Exception:  # бот запущен не из корня репо — фолбэк на одиночный
            logger.warning("Параллельный XTTS недоступен: нет split_sentences")
            cmd = [str(self._python), "-u", str(self._script),
                   "--text", str(text_file), "--out", str(out_mp3),
                   "--voice", str(voice)]
            self._run_synthesis(cmd)
            return

        text = text_file.read_text(encoding="utf-8")
        chunks = split_sentences(text)
        if len(chunks) < XTTS_PARALLEL_MIN_CHUNKS:
            cmd = [str(self._python), "-u", str(self._script),
                   "--text", str(text_file), "--out", str(out_mp3),
                   "--voice", str(voice)]
            self._run_synthesis(cmd)
            return

        self._unload_ollama()
        mid = len(chunks) // 2
        halves = ["\n".join(chunks[:mid]), "\n".join(chunks[mid:])]
        errors: list[Exception] = []
        done_counter = [0]
        lock = threading.Lock()

        def run_half(index: int, half_text: str) -> None:
            tmp = Path(tempfile.mkdtemp(prefix=f"xtts_p{index}_"))
            try:
                half_txt = tmp / "half.txt"
                half_mp3 = tmp / "half.mp3"
                half_txt.write_text(half_text, encoding="utf-8")
                cmd = [str(self._python), "-u", str(self._script),
                       "--text", str(half_txt), "--out", str(half_mp3),
                       "--voice", str(voice)]

                def on_done(_done: int, _total: int) -> None:
                    if on_progress is None:
                        return
                    with lock:
                        done_counter[0] += 1
                        on_progress(f"{done_counter[0]}/{len(chunks)}")

                self._run_synthesis(cmd, on_done=on_done)
                # переносим готовую половину в каталог результата
                target = out_mp3.parent / f"{out_mp3.stem}.half{index}.mp3"
                target.write_bytes(half_mp3.read_bytes())
            except Exception as exc:
                errors.append(exc)
            finally:
                import shutil

                shutil.rmtree(tmp, ignore_errors=True)

        logger.info("TTS: XTTS x2 процесса (%d чанков, по %d/%d)",
                    len(chunks), mid, len(chunks) - mid)
        threads = [threading.Thread(target=run_half, args=(i, half), daemon=True)
                   for i, half in enumerate(halves, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise TtsError(f"Параллельный синтез: {errors[0]}")

        half1 = out_mp3.parent / f"{out_mp3.stem}.half1.mp3"
        half2 = out_mp3.parent / f"{out_mp3.stem}.half2.mp3"
        listing = out_mp3.parent / f"{out_mp3.stem}.concat.txt"
        listing.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in (half1, half2)), encoding="utf-8"
        )
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out_mp3)],
            capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW,
        )
        half1.unlink(missing_ok=True)
        half2.unlink(missing_ok=True)
        listing.unlink(missing_ok=True)
        if r.returncode != 0 or not out_mp3.exists():
            raise TtsError(f"Склейка половин не удалась: {r.stderr[-200:]}")

    def synthesize_to_mp3(
        self,
        text_file: Path,
        out_mp3: Path,
        voice_name: str | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> Path:
        """Озвучивает текстовый файл в mp3 (блокирующий вызов).

        Маршрутизация:
        • voices/<имя>.wav существует — XTTS-v2 (клонирование, GPU;
          длинные тексты — 2 параллельных процесса);
        • имя — диктор Silero (xenia/eugene/…) или имени нет — Silero v5 (CPU);
        """
        if not self.available():
            raise TtsError("TTS-стек не установлен (нет .venv-tts)")

        # Голос по умолчанию: явное имя > персистентный выбор > SILERO_SPEAKER
        if voice_name is None:
            voice_name = self.default_voice()
        voice = self.voice_path(voice_name) if voice_name else None
        use_xtts = voice is not None and voice.exists()

        with self._lock:
            if use_xtts:
                engine = f"xtts/{voice_name}"
                logger.info("TTS: запускаю синтез (%s, движок: %s)", out_mp3.name, engine)
                self._synth_xtts_parallel(text_file, out_mp3, voice, 0, on_progress)
                last_lines: list[str] = ["OK"]
            else:
                if voice_name is not None and voice_name not in SILERO_SPEAKERS:
                    raise TtsError(
                        f"Голос '{voice_name}' не найден. Клоны: "
                        f"{', '.join(self.list_voices()) or '—'}. "
                        f"Дикторы Silero: {', '.join(SILERO_SPEAKERS)}."
                    )
                speaker = voice_name or self._silero_speaker
                engine = f"silero/{speaker}"
                logger.info("TTS: запускаю синтез (%s, движок: %s)", out_mp3.name, engine)
                cmd = [
                    str(self._python), "-u", str(self._silero_script),
                    "--text", str(text_file), "--out", str(out_mp3),
                    "--speaker", speaker,
                ]

                def _silero_done(done: int, total: int) -> None:
                    if on_progress:
                        on_progress(f"{done}/{total}")

                last_lines = self._run_synthesis(cmd, on_done=_silero_done)
        if not out_mp3.exists():
            raise TtsError("Синтез не создал выходной файл")
        progress = [line for line in last_lines if line.startswith(("DONE", "CHUNKS", "OK"))]
        logger.info("TTS: готово, движок %s (%s)", engine, "; ".join(progress[-2:]))
        return out_mp3
