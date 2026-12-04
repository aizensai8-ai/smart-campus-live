"""
test_public_link.py - checks the "public door" used by the Cloudflare internet link (P7).

Phones outside the college Wi-Fi reach the app through a tunnel that connects to port 8001 from this laptop
(127.0.0.1). These tests prove that such a visitor is NEVER treated as "this laptop": no Admin, no staff
login, no QR, no video, no debug tools. They also check the host rules, the per-phone limit, gzip, and the
tunnel helper (public_link.py) with a fake cloudflared.

No server, no cameras, no Ollama, no internet, no cloudflared, no .env access.
Run inside C:\\Users\\jinka\\Projects\\smart-campus-lab with (venv) active:
    python test_public_link.py
"""

import gzip
import tempfile
import time
from pathlib import Path

import dotenv
from fastapi.testclient import TestClient

dotenv.load_dotenv = lambda *args, **kwargs: False    # never reads .env

import app  # noqa: E402
import ask  # noqa: E402
import notices  # noqa: E402
import public_link  # noqa: E402
import security  # noqa: E402
import staff  # noqa: E402

TMP = Path(tempfile.mkdtemp())
staff.use_file(TMP / "staff.json")                    # never the real staff accounts
notices.use_file(TMP / "notices.json")
TUNNEL = "https://quiet-river-1234.trycloudflare.com"


class FakeZone:
    id, name, capacity = "library", "Library", 40

    def status(self):
        return {"id": self.id, "name": self.name, "count": 10, "capacity": 40, "percent": 25, "level": "low",
                "online": True, "fps": 8, "spot_mode": False, "spot_minutes": 0}

    def get_jpeg(self, ghost_only=True):
        return b"\xff\xd8x\xff\xd9"


def visitor(ip="203.0.113.7"):
    """A phone on the internet: cloudflared connects from 127.0.0.1 to the public door, with CF-Connecting-IP."""
    client = TestClient(app.app, base_url=f"http://quiet-river-1234.trycloudflare.com:{app.PUBLIC_PORT}",
                        client=("127.0.0.1", 50000))
    client.headers.update({"CF-Connecting-IP": ip, "Origin": TUNNEL,
                           "Host": "quiet-river-1234.trycloudflare.com"})   # as cloudflared sends it (no port)
    return client


def check(label, got, want):
    assert got == want, f"{label}: got {got}, expected {want}"
    print(f"  ok  {label}: {got}")


def run_tests():
    t0 = time.perf_counter()
    app.zones = {"library": FakeZone()}
    app.LIVE_CROWD = True
    laptop = TestClient(app.app, base_url=f"http://localhost:{app.PORT}", client=("127.0.0.1", 50000))
    wifi_phone = TestClient(app.app, base_url=f"http://192.168.1.20:{app.PORT}", client=("192.168.1.55", 50000))
    phone = visitor()

    print("1. The laptop and Wi-Fi phones work exactly as before")
    check("laptop /admin", laptop.get("/admin").status_code, 200)
    check("laptop is_local", laptop.get("/api/notices").json()["is_local"], True)
    check("Wi-Fi phone is_local", wifi_phone.get("/api/notices").json()["is_local"], False)
    check("Wi-Fi phone gets ghost video", wifi_phone.get("/api/status").json()["ghost_view"], True)
    page = laptop.get("/").text
    check("laptop page has the video", 'src="/video/library"' in page, True)
    check("laptop page has the share switch", 'id="share-switch"' in page, True)

    print("2. A visitor through the tunnel is never 'this laptop' (even though it connects from 127.0.0.1)")
    check("visitor is_local", phone.get("/api/notices").json()["is_local"], False)
    spoof = visitor("127.0.0.1")
    check("visitor faking CF-Connecting-IP 127.0.0.1", spoof.get("/api/notices").json()["is_local"], False)
    check("visitor dashboard", phone.get("/").status_code, 200)
    page = phone.get("/").text
    check("visitor page has no video", "/video/" in page.split("<script")[0], False)
    check("visitor page says count only", "Video stays on campus" in page, True)
    check("visitor page has no QR dialog", 'id="qr-overlay"' in page, False)
    check("visitor page polls slowly", "const IS_PUBLIC = true;" in page, True)
    for path in ("/admin", "/api/me", "/api/qr", "/api/public_link", "/video/library", "/api/staff"):
        check(f"visitor GET {path}", phone.get(path).status_code, 404)
    for path in ("/api/facts", "/api/unanswered", "/api/documents", "/api/feedback", "/api/insights"):
        check(f"visitor GET {path}", phone.get(path).status_code, 403)
    check("visitor login", phone.post("/api/login", json={"username": "a", "password": "b"}).status_code, 404)
    check("visitor staff setup", phone.post("/api/staff/setup", json={"username": "a", "name": "a",
                                                                      "password": "b"}).status_code, 404)
    check("visitor turns link off", phone.post("/api/public_link", json={"on": False}).status_code, 404)
    check("visitor privacy switch", phone.post("/api/privacy", json={"on": False}).status_code, 404)
    check("visitor ghost switch", phone.post("/api/ghost", json={"on": False}).status_code, 404)
    check("visitor debug count", phone.post("/debug/set_count?zone=library&n=0").status_code, 404)
    check("visitor posts a notice", phone.post("/api/notices", json={"text": "fake"}).status_code, 403)
    check("visitor still sees live counts", phone.get("/api/status").json()["zones"][0]["count"], 10)

    print("3. Host rules: each door answers only to its own names")
    lan_host = TestClient(app.app, base_url=f"http://localhost:{app.PUBLIC_PORT}", client=("127.0.0.1", 50000))
    check("public door with Host localhost", lan_host.get("/").status_code, 400)
    evil = TestClient(app.app, base_url=f"http://evil.example:{app.PUBLIC_PORT}", client=("127.0.0.1", 50000))
    check("public door with a made-up name", evil.get("/").status_code, 400)
    tunnel_on_wifi = TestClient(app.app, base_url=f"http://quiet-river-1234.trycloudflare.com:{app.PORT}",
                                client=("192.168.1.55", 50000))
    check("Wi-Fi door with the tunnel name", tunnel_on_wifi.get("/").status_code, 400)
    cross = visitor()
    cross.headers["Origin"] = "https://evil.example"
    check("cross-site POST through the tunnel", cross.post("/api/ask", json={"question": "hi"}).status_code, 403)

    print("4. Per-phone limit uses the real phone address from Cloudflare")
    real_answer = ask.answer
    ask.answer = lambda question, zones, settings: {"answer": "ok", "source": "test", "citations": []}
    try:
        busy = visitor("198.51.100.9")
        codes = [busy.post("/api/ask", json={"question": "q"}).status_code for _ in range(security.LIMIT_PER_MINUTE + 1)]
        check("same phone, 31st question in a minute", codes[-1], 429)
        check("same phone, first 30 questions", set(codes[:-1]), {200})
        check("another phone at the same time", visitor("198.51.100.10").post("/api/ask", json={"question": "q"}).status_code, 200)
    finally:
        ask.answer = real_answer

    print("5. Less mobile data: gzip and cached page files on the public door only")
    reply = phone.get("/", headers={"Accept-Encoding": "gzip"})
    check("visitor page gzip", reply.headers.get("content-encoding"), "gzip")
    check("laptop page gzip", laptop.get("/", headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding"), None)
    check("visitor style.css cache", phone.get("/static/style.css").headers.get("cache-control"), "public, max-age=3600")
    check("laptop style.css cache", laptop.get("/static/style.css").headers.get("cache-control"), None)
    check("safe headers still on", phone.get("/").headers.get("x-frame-options"), "DENY")

    print("6. The QR shows the https link once the tunnel is on")
    real_status = public_link.status
    try:
        public_link.status = lambda: {"status": "on", "url": TUNNEL, "error": "", "installed": True}
        check("QR link (tunnel on)", laptop.get("/api/qr").json()["url"], TUNNEL)
        public_link.status = lambda: {"status": "starting", "url": TUNNEL, "error": "", "installed": True}
        check("QR link while still checking", laptop.get("/api/qr").json()["url"].startswith("https://"), False)
    finally:
        public_link.status = real_status

    print("7. Tunnel helper with a fake cloudflared (no internet)")
    real_find, real_reachable, real_sleep = public_link.find_cloudflared, public_link._reachable, public_link.time.sleep
    real_confirm = public_link._confirm
    try:
        public_link.find_cloudflared = lambda: None
        check("not installed", public_link.start(app.PUBLIC_PORT)["status"], "error")
        check("not installed flag", public_link.status()["installed"], False)

        class FakeProc:
            def __init__(self, lines):
                self.stderr, self.done = iter(lines), False

            def poll(self):
                return 0 if self.done else None

            def wait(self, timeout=None):
                self.done = True

        public_link.find_cloudflared = lambda: "cloudflared"
        public_link.time.sleep = lambda s: None
        public_link._reachable = lambda url: True
        checks_started = []
        public_link._confirm = lambda proc, url: checks_started.append(url)
        lines = ["INF Requesting new quick Tunnel on trycloudflare.com...",
                 f"INF |  {TUNNEL}                                 |",
                 "INF Registered tunnel connection connIndex=0",
                 "INF Registered tunnel connection connIndex=1",
                 'ERR Connection terminated error="timeout"']
        proc = FakeProc(lines)
        public_link._proc = proc
        public_link._state.update(status="starting", url="", error="")
        public_link._watch(proc)                           # reads the lines, then the fake process ends
        public_link._confirm = real_confirm
        check("address picked out of cloudflared's messages", checks_started, [TUNNEL])
        check("tunnel ended before the check -> error", public_link._state["status"], "error")
        check("error message kept", public_link._state["error"], 'Connection terminated error="timeout"')

        proc2 = FakeProc([])                               # cloudflared that could not reach Cloudflare at all
        public_link._proc = proc2
        public_link._state.update(status="starting", url="", error="")
        public_link._watch(proc2)
        check("no internet -> error shown", public_link._state["status"], "error")

        class LiveProc(FakeProc):                         # stays running: the link check turns it "on"
            def poll(self):
                return None
        proc3 = LiveProc([])
        public_link._proc = proc3
        public_link._state.update(status="starting", url=TUNNEL, error="")
        public_link._confirm(proc3, TUNNEL)
        check("link check passed -> on", public_link._state["status"], "on")
        public_link._state.update(status="starting")
        public_link._proc = None                           # turned off while checking: never shows "on"
        public_link._confirm(proc3, TUNNEL)
        check("turned off while checking -> never shows on", public_link._state["status"], "starting")
    finally:
        public_link.find_cloudflared, public_link._reachable = real_find, real_reachable
        public_link._confirm = real_confirm
        public_link.time.sleep = real_sleep
        public_link._proc = None
        public_link._state.update(status="off", url="", error="")

    print(f"PUBLIC_LINK_TEST_PASSED in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    run_tests()
