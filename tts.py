"""
tts.py - reads Bella's English answers aloud.

- Privacy mode: Kokoro TTS on this laptop ("af_heart" voice).
- Online mode: Gemini's "Leda" voice, falling back automatically to Kokoro if Gemini
  hits a rate limit, times out, or is offline.
"""

import base64
import os

import ask
import kokoro_tts


def speak_result(text, settings):
    """Answer text in -> (WAV bytes or None, fallback note or None) out."""
    if not settings.get("tts_enabled", True):
        return None, None

    if settings.get("privacy_mode", True):
        return kokoro_tts.speak_local(text), None

    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if ask.is_gemini_paused() or not key:
        note = "Online limit reached, answered offline." if key else "Gemini key missing, answered offline."
        return kokoro_tts.speak_local(text), note

    try:
        from google import genai
        from google.genai import types
        ask.add_cloud_bytes(text[:600])
        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=8_000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        result = client.interactions.create(
            model=settings.get("tts_model", "gemini-3.8-flash-lite-tts"),
            input=text[:600],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": settings.get("tts_voice", "Leda")}]},
        )
        return base64.b64decode(result.output_audio.data), None
    except Exception as error:
        print(f"[Voice] Gemini voice failed, falling back offline: {type(error).__name__}: {str(error)[:150]}")
        if ask.is_limit_error(error):
            ask.pause_gemini()
        return kokoro_tts.speak_local(text), "Online limit reached, answered offline."


def speak(text, settings):
    """Backwards-compatible helper: returns WAV bytes or None."""
    audio, _ = speak_result(text, settings)
    return audio
