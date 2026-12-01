"""E2E-смоук локального конвейера: реальный ffmpeg + реальный faster-whisper.

Запускается вручную (scripts/e2e_smoke.py <audio>), не является тестом pytest:
  .venv\\Scripts\\python.exe scripts\\e2e_smoke.py C:\\path\\to\\audio.wav
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.audio_processor import AudioProcessor
from src.model_manager import ModelManager
from src.stt_engine import WhisperEngine


def main() -> int:
    if len(sys.argv) < 2:
        print("Использование: e2e_smoke.py <путь к аудио>")
        return 1
    source = Path(sys.argv[1])
    if not source.exists():
        print(f"Файл не найден: {source}")
        return 1

    work_dir = Path(ROOT / "temp" / "e2e_smoke")
    work_dir.mkdir(parents=True, exist_ok=True)

    audio = AudioProcessor(max_duration_sec=600, max_file_size_mb=19)
    language = sys.argv[2] if len(sys.argv) > 2 else None  # None — автоопределение
    engine = WhisperEngine(model_size="tiny", compute_type="int8", language=language)
    manager = ModelManager(engine, device="cpu", fallback_to_cpu=True)

    started = time.monotonic()
    manager.load(ROOT / "models")
    print(f"[1/3] Модель загружена за {time.monotonic() - started:.1f} с (device={manager.device_in_use})")

    started = time.monotonic()
    wav, duration = audio.prepare_audio(source, work_dir)
    print(f"[2/3] ffmpeg: {source.name} -> {wav.name} ({duration:.1f} с) за {time.monotonic() - started:.1f} с")

    started = time.monotonic()
    result = manager.transcribe(wav, duration_sec=duration)
    elapsed = time.monotonic() - started
    print(f"[3/3] Распознано за {elapsed:.1f} с (RTF={elapsed / max(duration, 0.1):.2f}):")
    print(f"      {result.text!r}")

    # Очистка временных файлов
    wav.unlink(missing_ok=True)
    print("Временные файлы удалены.")
    return 0 if result.text.strip() else 4


if __name__ == "__main__":
    raise SystemExit(main())
