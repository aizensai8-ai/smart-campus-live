"""
test_public_limits.py - in-process FastAPI TestClient verification of public Wi-Fi limits.

No server, no cameras, no Ollama, no network, no .env access.
Run inside the project folder with (venv) active:
    python test_public_limits.py
"""

import json
import re
import tempfile
import time
import types
from pathlib import Path

import cv2
import dotenv
import numpy as np
from fastapi.testclient import TestClient

# Keep tests 100% isolated from .env (never reads .env).
dotenv.load_dotenv = lambda *args, **kwargs: False

import app  # noqa: E402
import esp32_alert  # noqa: E402
import feedback  # noqa: E402
import insights  # noqa: E402
import detector  # noqa: E402
import history  # noqa: E402
import notices  # noqa: E402


class FakeZone:
    def __init__(self, zone_id="library", name="Library"):
        self.id = zone_id
        self.name = name
        self.capacity = 5
        real_pixels = np.full((360, 640, 3), (220, 40, 210), dtype=np.uint8)
        ghost_pixels = detector.render_ghost_frame(640, 360, [(100, 60, 220, 300)])
        _, real_jpg = cv2.imencode(".jpg", real_pixels)
        _, ghost_jpg = cv2.imencode(".jpg", ghost_pixels)
        self._real = real_jpg.tobytes()
        self._ghost = ghost_jpg.tobytes()

    def get_jpeg(self, ghost_only=False):
        if ghost_only or app.SETTINGS.get("ghost_view", False):
            return self._ghost
        return self._real

    def status(self):
        return {
            "id": self.id,
            "name": self.name,
            "count": 1,
            "capacity": self.capacity,
            "percent": 20,
            "level": "low",
            "online": True,
            "fps": 15.0,
            "spot_mode": False,
            "spot_minutes": 0,
        }


def read_first_mjpeg_frame(client, path, headers=None):
    app.server = types.SimpleNamespace(should_exit=False)
    buf = bytearray()
    with client.stream("GET", path, headers=headers or {}) as resp:
        assert resp.status_code == 200, f"Unexpected status {resp.status_code} for {path}"
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            start = buf.find(b"\xff\xd8")
            end = buf.find(b"\xff\xd9", start + 2) if start != -1 else -1
            if start != -1 and end != -1:
                app.server.should_exit = True
                jpg = bytes(buf[start : end + 2])
                img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                assert img is not None, "Failed to decode streamed JPEG frame"
                return img
    raise AssertionError(f"No JPEG frame received from {path}")


def run_tests():
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        notices.use_file(tmp_dir / "notices_test.json")
        history.use_file(tmp_dir / "history_test.db")
        history.setup()
        feedback._file = lambda settings: tmp_dir / "feedback_test.json"   # never touch the real counts

        orig_zones = app.zones
        orig_server = app.server
        orig_privacy = app.SETTINGS.get("privacy_mode", True)
        orig_ghost = app.SETTINGS.get("ghost_view", False)

        app.zones = {"library": FakeZone()}
        app.SETTINGS["privacy_mode"] = True
        app.SETTINGS["ghost_view"] = False  # Laptop shows blurred pixels (Ghost switch OFF)

        # Call TestClient WITHOUT "with" so FastAPI lifespan (real cameras/Ollama) never starts.
        phone = TestClient(app.app, base_url="http://localhost:8000", client=("10.0.0.55", 50000))
        laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
        spoof = {"X-Forwarded-For": "127.0.0.1"}

        try:
            # Seed one notice from laptop so phone delete attempt has a valid target ID.
            r_post = laptop.post("/api/notices", json={"text": "Staff notice test"})
            assert r_post.status_code == 200, r_post.text
            notice_id = r_post.json()["notice"]["id"]

            # 1. Phone requesting /video/library directly must still receive Ghost frame (never real/blurred pixels).
            phone_img = read_first_mjpeg_frame(phone, "/video/library", headers=spoof)
            assert phone_img[:, :, 0].mean() < 45, f"Phone received non-ghost frame (blue={phone_img[:, :, 0].mean():.1f})"

            # Laptop keeps its current behaviour (blurred/local frame when ghost_view is False).
            laptop_img = read_first_mjpeg_frame(laptop, "/video/library")
            assert laptop_img[:, :, 0].mean() > 180, f"Laptop expected local frame (blue={laptop_img[:, :, 0].mean():.1f})"

            # 2. Phone calls to privacy, ghost, notice post/delete, and QR must all be refused (403).
            assert phone.post("/api/privacy", json={"on": False}, headers=spoof).status_code == 403
            assert app.SETTINGS["privacy_mode"] is True

            assert phone.post("/api/ghost", json={"on": False}, headers=spoof).status_code == 403
            assert app.SETTINGS["ghost_view"] is False

            assert phone.post("/api/notices", json={"text": "Injected"}, headers=spoof).status_code == 403
            assert len(notices.list_notices()) == 1

            assert phone.delete(f"/api/notices/{notice_id}", headers=spoof).status_code == 403
            assert len(notices.list_notices()) == 1

            assert phone.get("/api/qr", headers=spoof).status_code == 403
            assert phone.get("/api/eval", headers=spoof).status_code == 403
            assert phone.post("/api/eval", headers=spoof).status_code == 403

            # Thumbs up/down: phones may vote; only the laptop sees or resets the totals; only counts are stored
            assert phone.post("/api/feedback", json={"vote": "up", "kind": "answered"}, headers=spoof).status_code == 200
            assert phone.post("/api/feedback", json={"vote": "down", "kind": "refused"}, headers=spoof).status_code == 200
            assert phone.post("/api/feedback", json={"vote": "maybe", "kind": "answered"}, headers=spoof).status_code == 400
            assert phone.get("/api/feedback", headers=spoof).status_code == 403
            assert phone.delete("/api/feedback", headers=spoof).status_code == 403
            totals = laptop.get("/api/feedback").json()
            assert (totals["up"], totals["down"], totals["helpful_percent"]) == (1, 1, 50), totals
            saved = (tmp_dir / "feedback_test.json").read_text(encoding="utf-8")
            assert "192.168" not in saved and "10.0" not in saved and "question" not in saved, saved
            assert laptop.delete("/api/feedback").json()["total"] == 0

            # Buzzer card: laptop only (a phone must never beep it, change it or read the port)
            assert phone.get("/api/buzzer", headers=spoof).status_code == 403
            assert phone.post("/api/buzzer", json={"volume": 100, "relay": True}, headers=spoof).status_code == 403
            assert phone.post("/api/buzzer/test", json={"volume": 100}, headers=spoof).status_code == 403
            assert set(laptop.get("/api/buzzer").json()) == {"volume", "relay", "port"}
            # Relay stays still unless asked (no click), volume goes first, then the 3-second beep
            assert esp32_alert.alert_bytes(0.05) == b"R0\nV0.05\n2"
            assert esp32_alert.alert_bytes(150, relay=True) == b"R1\nV100\n2"
            assert esp32_alert.clamp_volume("nan") == esp32_alert.DEFAULT_VOLUME
            # Saving changes only the two buzzer lines; a file without them gets them added
            with tempfile.TemporaryDirectory() as tmp:
                original = app.SETTINGS_FILE.read_text(encoding="utf-8")
                copy = Path(tmp) / "settings.json"
                copy.write_text(original, encoding="utf-8")
                assert esp32_alert.save_to_settings(copy, "0.05", False) == {"volume": 0.05, "relay": False}
                after = copy.read_text(encoding="utf-8")
                changed = [line for line in after.splitlines() if line not in original.splitlines()]
                assert all('"buzzer_' in line for line in changed), changed
                assert json.loads(after)["buzzer_volume"] == 0.05 and json.loads(after)["buzzer_relay"] is False
                bare = Path(tmp) / "bare.json"
                bare.write_text('{\n  "site_name": "X"\n}\n', encoding="utf-8")
                esp32_alert.save_to_settings(bare, 0.5, True)
                assert json.loads(bare.read_text(encoding="utf-8")) == {"buzzer_relay": True, "buzzer_volume": 0.5, "site_name": "X"}

            # Office insights: laptop only; unanswered questions grouped by topic with a document to publish
            assert phone.get("/api/insights", headers=spoof).status_code == 403
            assert "topics" in laptop.get("/api/insights").json()
            sample = [{"question": q} for q in ("What is the fee for CSE?", "Is there a scholarship?", "What is the fee for CSE?",
                                                "Is there a gym?", "Who won IPL 2025?")]
            report = insights.build(sample)
            assert report["total"] == 5 and report["topics"][0]["topic"] == "Fees & scholarships", report
            assert report["topics"][0]["count"] == 3 and report["topics"][0]["examples"][0]["times"] == 2, report
            assert report["topics"][-1]["topic"] == insights.OTHER and report["topics"][-1]["suggest"] is None
            assert report["publish_next"]["answers"] == 3 and "Fee" in report["publish_next"]["document"]
            assert insights.topic_of("I want to see the principal") == "Staff & departments"

            # A guessed "no" about what the documents lack counts as "could not find" (logged for the office)
            assert app.rag.is_not_found("No, there is no scholarship mentioned in the college documents provided.")
            assert not app.rag.is_not_found("Dr. Venkatesh G K is the Head of Training and Placements.")
            assert not app.rag.is_not_found("You need at least 85% attendance in each course.")

            # 3. Phone status & HTML enforce ghost_view=True and hide restricted controls.
            st = phone.get("/api/status", headers=spoof).json()
            assert st["is_local"] is False and st["ghost_view"] is True

            # Whole page with every <script> block removed (only real, visible HTML is checked)
            phone_dom = re.sub(r"<script\b.*?</script>", "", phone.get("/", headers=spoof).text, flags=re.S)
            for blocked in ("privacy-switch", "ghost-switch", "notice-toggle", "notice-form", "notice-del", "phone-link-btn", "qr-overlay"):
                assert blocked not in phone_dom, f"Phone HTML exposed {blocked}"
            assert "is-ghost" in phone_dom

            # 4. Laptop keeps full local control and /api/qr resolves LAN/hotspot IP (never localhost when Wi-Fi is up).
            orig_addr = app.this_laptops_address
            try:
                app.this_laptops_address = lambda: "10.0.0.36"
                qr = laptop.get("/api/qr").json()
                assert qr["wifi_ready"] is True and qr["url"] == "http://10.0.0.36:8000", qr
            finally:
                app.this_laptops_address = orig_addr

            # 5. Any external IP (e.g. iPhone on a 10.x.x.x hotspot) is strictly locked to ghost_jpeg.
            iphone = TestClient(app.app, base_url="http://localhost:8000", client=("10.0.0.42", 50000))
            iphone_img = read_first_mjpeg_frame(iphone, "/video/library", headers=spoof)
            assert iphone_img[:, :, 0].mean() < 45, f"iPhone received non-ghost frame (blue={iphone_img[:, :, 0].mean():.1f})"
            assert iphone.get("/api/status", headers=spoof).json()["ghost_view"] is True

            assert laptop.post("/api/ghost", json={"on": True}).status_code == 200
            assert laptop.post("/api/privacy", json={"on": False}).status_code == 200
            assert laptop.delete(f"/api/notices/{notice_id}").status_code == 200
        finally:
            app.zones = orig_zones
            app.server = orig_server
            app.SETTINGS["privacy_mode"] = orig_privacy
            app.SETTINGS["ghost_view"] = orig_ghost

    elapsed = time.perf_counter() - t0
    print(f"SERVER_PUBLIC_LIMITS_TEST_PASSED in {elapsed:.2f}s")


if __name__ == "__main__":
    run_tests()
