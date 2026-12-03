"""
voice.py - turns a spoken question into text, right here on the laptop.

Uses faster-whisper "small" (offline, cached locally) in English only.
Runs on the CPU (int8, about 2 s per question). On this laptop the GPU try always failed (missing CUDA
libraries) and only cost start-up time and a scary log line, so it is off: set TRY_GPU = True to test it again.
"""

import io
import os
import threading

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")   # Hide a harmless Windows download warning
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")          # Never send usage statistics to Hugging Face

TRY_GPU = False
_model = None
_model_device = None
_lock = threading.Lock()


def _load_whisper(model_name, device, compute_type):
    from faster_whisper import WhisperModel
    kwargs = {"device": device, "compute_type": compute_type}
    if device == "cpu":
        kwargs["cpu_threads"] = 8
    try:
        return WhisperModel(model_name, local_files_only=True, **kwargs)
    except Exception:
        return WhisperModel(model_name, **kwargs)


def _get_model(model_name, force_cpu=False):
    global _model, _model_device
    with _lock:
        if _model is None or (force_cpu and _model_device != "cpu"):
            print(f"[Voice] Loading {model_name} speech model...")
            if not force_cpu and TRY_GPU:
                try:
                    model = _load_whisper(model_name, device="cuda", compute_type="int8_float16")
                    # Verify CUDA runtime libraries (e.g. cublas) work before keeping it on GPU
                    model.detect_language(audio=np.zeros(16000, dtype=np.float32))
                    _model, _model_device = model, "cuda"
                    print(f"[Voice] Speech model ready (GPU int8_float16, {model_name}).")
                    return _model
                except Exception as error:
                    print(f"[Voice] GPU not usable for speech ({type(error).__name__}), using CPU int8 instead.")
            _model = _load_whisper(model_name, device="cpu", compute_type="int8")
            _model_device = "cpu"
            print(f"[Voice] Speech model ready (CPU int8, {model_name}).")
        return _model


def preload(model_name="small"):
    """Loads the model in the background when the website starts, so the first question is quick."""
    def load():
        try:
            _get_model(model_name)
        except Exception as error:
            print(f"[Voice] Could not load the speech model: {type(error).__name__}: {str(error)[:200]}")

    threading.Thread(target=load, daemon=True).start()


def _recording_to_sound_wave(audio_bytes):
    """Unpacks the browser's recording into the plain sound wave the speech AI expects:
    one channel, 16,000 samples per second, values between -1 and 1."""
    import av
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    pieces = []
    with av.open(io.BytesIO(audio_bytes)) as container:
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                pieces.append(converted.to_ndarray().reshape(-1))
        for converted in resampler.resample(None):          # Flush the last bit
            pieces.append(converted.to_ndarray().reshape(-1))
    if not pieces:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(pieces).astype(np.float32) / 32768.0


def transcribe(audio_bytes, model_name="small"):
    """Recording in, English text out."""
    sound_wave = _recording_to_sound_wave(audio_bytes)
    if sound_wave.size < 16000 * 0.3:                        # Less than a third of a second: nothing said
        return ""

    model = _get_model(model_name)
    try:
        segments, _ = model.transcribe(sound_wave, language="en", beam_size=1, vad_filter=True, without_timestamps=True)
        return " ".join(segment.text.strip() for segment in segments).strip()
    except RuntimeError as error:
        if _model_device == "cuda":
            print(f"[Voice] GPU out of memory ({str(error)[:120]}), switching speech model to CPU int8.")
            model = _get_model(model_name, force_cpu=True)
            segments, _ = model.transcribe(sound_wave, language="en", beam_size=1, vad_filter=True, without_timestamps=True)
            return " ".join(segment.text.strip() for segment in segments).strip()
        raise
