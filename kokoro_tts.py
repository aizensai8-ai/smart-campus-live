"""
kokoro_tts.py - reads Bella's offline answers aloud on this laptop using Kokoro-ONNX.

Runs 100% offline on the CPU (leaving the graphics card free for YOLO and Ollama),
using the "af_heart" female voice (English) and bundled espeakng-loader.
Microsoft ONNX Runtime telemetry is switched off before any session starts.
"""

import io
import os
import threading
import wave
from pathlib import Path

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import onnxruntime as ort

ort.disable_telemetry_events()

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
MODEL_FILE = MODELS_DIR / "kokoro-v1.0.onnx"
VOICES_FILE = MODELS_DIR / "voices-v1.0.bin"
DEFAULT_VOICE = "af_heart"

_kokoro = None
_lock = threading.Lock()
_speaking = threading.Semaphore(1)     # one sentence at a time: many phones on Rabbit voice must not swamp the CPU
BUSY_WAIT_SECONDS = 8


class KokoroBusy(RuntimeError):
    """Another sentence kept Kokoro busy for longer than BUSY_WAIT_SECONDS."""


def _get_kokoro():
    global _kokoro
    with _lock:
        if _kokoro is None:
            if not MODEL_FILE.exists() or not VOICES_FILE.exists():
                raise FileNotFoundError(
                    f"Kokoro model files not found in {MODELS_DIR} "
                    "(expected kokoro-v1.0.onnx and voices-v1.0.bin)"
                )
            from kokoro_onnx import Kokoro

            ort.disable_telemetry_events()
            session = ort.InferenceSession(str(MODEL_FILE), providers=["CPUExecutionProvider"])
            _kokoro = Kokoro.from_session(session, str(VOICES_FILE))
            print("[Voice] Kokoro offline voice ready (CPU, af_heart).")
        return _kokoro


def preload():
    """Loads Kokoro in the background at startup so the first spoken answer is fast."""
    def load():
        try:
            _get_kokoro()
            speak_local("Hello.")          # the first sound is always slower: make it now, not for a judge
        except Exception as error:
            print(f"[Voice] Kokoro not loaded (will use browser voice): {type(error).__name__}: {str(error)[:200]}")

    threading.Thread(target=load, daemon=True).start()


def speak_local(text, voice=DEFAULT_VOICE, speed=1.0, lang="en-us"):
    """English text in, WAV audio bytes out (100% offline on CPU)."""
    clean = (text or "").strip()[:600]
    if not clean:
        return None
    kokoro = _get_kokoro()
    if not _speaking.acquire(timeout=BUSY_WAIT_SECONDS):
        raise KokoroBusy("Kokoro is busy with other answers")
    try:
        samples, sample_rate = kokoro.create(clean, voice=voice, speed=speed, lang=lang)
    finally:
        _speaking.release()
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return buf.getvalue()
