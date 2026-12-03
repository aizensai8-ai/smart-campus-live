"""
Checks for Bella's two voices: Rabbit (Kokoro on this laptop) and Turbo (the browser's own voice).
The Kokoro model is never loaded: its sound-making function is swapped for a fake one. Never touches .env or cameras.
"""

import sys
import threading
import time

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False

from fastapi.testclient import TestClient

_saved_argv = sys.argv[1:]
sys.argv = sys.argv[:1]
try:
    import app
finally:
    sys.argv = [sys.argv[0]] + _saved_argv
import kokoro_tts
import tts
from pathlib import Path  # noqa: E402
import staff  # noqa: E402
import tempfile as _tempfile  # noqa: E402
staff.use_file(Path(_tempfile.mkdtemp()) / "staff.json")   # never the real staff accounts: setup mode


def main():
    start = time.time()
    saved = (kokoro_tts.speak_local, kokoro_tts._get_kokoro, kokoro_tts.BUSY_WAIT_SECONDS, tts.speak_result, app.SETTINGS)
    laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 1))
    phone = TestClient(app.app, base_url="http://localhost:8000", client=("192.168.1.55", 1))
    try:
        # 1. Rabbit = Kokoro only, with a plain reason when it can't speak (the page shows it, never swaps voices)
        kokoro_tts.speak_local = lambda text: b"RIFFfake" if text.strip() else None
        res = phone.post("/api/speak", json={"text": "The library opens at nine.", "engine": "kokoro"})
        assert res.status_code == 200 and res.headers["content-type"] == "audio/wav" and res.content == b"RIFFfake"
        assert laptop.post("/api/speak", json={"text": "   ", "engine": "kokoro"}).status_code == 400

        def fails_with(error):
            def speak(text):
                raise error
            return speak
        for error, words in ((kokoro_tts.KokoroBusy("busy"), "busy"), (FileNotFoundError("x"), "not installed"),
                             (RuntimeError("x"), "could not make the sound")):
            kokoro_tts.speak_local = fails_with(error)
            res = laptop.post("/api/speak", json={"text": "Hello.", "engine": "kokoro"})
            assert res.status_code == 503 and words in res.json()["detail"] and "Rabbit voice" in res.json()["detail"], res.text
        app.SETTINGS = dict(saved[4], tts_enabled=False)
        res = laptop.post("/api/speak", json={"text": "Hello.", "engine": "kokoro"})
        assert res.status_code == 503 and "switched off" in res.json()["detail"]
        app.SETTINGS = saved[4]

        # Without "engine" the old path is unchanged (tts.speak_result)
        tts.speak_result = lambda text, settings: (b"RIFFold", None)
        assert laptop.post("/api/speak", json={"text": "Hello."}).content == b"RIFFold"

        # 2. One Kokoro sentence at a time: a second one waits, and gives up with KokoroBusy (many phones on Rabbit)
        kokoro_tts.speak_local = saved[0]
        kokoro_tts.BUSY_WAIT_SECONDS = 0.1
        kokoro_tts._get_kokoro = lambda: None
        assert kokoro_tts._speaking.acquire(timeout=1)
        try:
            kokoro_tts.speak_local("Hello.")
        except kokoro_tts.KokoroBusy:
            pass
        else:
            raise AssertionError("a second sentence did not wait for the first")
        finally:
            kokoro_tts._speaking.release()

        # 3. The page: the Rabbit / Turbo switch in the Ask card and in the Voice Orb window, remembered on the device;
        #    first visit picks Rabbit on the laptop and Turbo on phones
        for client, local in ((laptop, "true"), (phone, "false")):
            page = client.get("/").text
            assert page.count('data-voice-mode="rabbit"') == 2 and page.count('data-voice-mode="turbo"') == 2
            assert 'id="voice-problem"' in page and '"bella-voice-mode"' in page and 'engine: "kokoro"' in page
            assert f"const IS_LOCAL = {local};" in page
            assert "Leda voice" not in page
    finally:
        kokoro_tts.speak_local, kokoro_tts._get_kokoro, kokoro_tts.BUSY_WAIT_SECONDS, tts.speak_result, app.SETTINGS = saved
    assert threading.active_count() >= 1
    print(f"VOICE_MODES_TESTS_PASSED in {time.time() - start:.2f}s")


if __name__ == "__main__":
    main()
