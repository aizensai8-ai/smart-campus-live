"""
test_audit_fixes.py - checks for the problems found in the full audit (2026-12-04), so they can't come back:

1. A request sent in pieces ("chunked", no Content-Length) could push 40 MB into memory: now refused at the limit.
2. /api/history/<place>?hours=nan crashed with a 500 error.
3. "Today only" notices stayed forever, so Bella read yesterday's notice as "today".
4. A damaged staff accounts file turned logins OFF (setup mode = Admin with no password): now it locks them.
5. Saving a file could leave half a file after a crash: files are now written whole, then swapped in.
6. Upload names like "CON.pdf" are Windows devices, not files: refused.
7. One failed history save stopped the crowd history until the app restarted.
8. The accuracy test called an office answer (typed by staff, read word for word) a "made-up answer".

No server, no cameras, no Ollama, no internet, no .env access. Temporary files only.
Run inside C:\\Users\\jinka\\Projects\\smart-campus-lab with (venv) active:
    python test_audit_fixes.py
"""

import sqlite3
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import dotenv
from fastapi.testclient import TestClient

dotenv.load_dotenv = lambda *args, **kwargs: False    # never reads .env

import app  # noqa: E402
import ask  # noqa: E402
import evaluate  # noqa: E402
import feedback  # noqa: E402
import history  # noqa: E402
import latest_facts  # noqa: E402
import notices  # noqa: E402
import rag  # noqa: E402
import security  # noqa: E402
import staff  # noqa: E402

TMP = Path(tempfile.mkdtemp())
staff.use_file(TMP / "staff.json")
notices.use_file(TMP / "notices.json")
latest_facts.use_file(TMP / "facts.json")
history.use_file(TMP / "history.db")
history.setup()                                       # the app does this at start-up
rag._unanswered_file = lambda settings: TMP / "unanswered.json"
rag._areas_file = lambda settings: TMP / "areas.json"
feedback._file = lambda settings: TMP / "feedback.json"


def check(label, got, want):
    assert got == want, f"{label}: got {got!r}, expected {want!r}"
    print(f"  ok  {label}: {got!r}")


class FakeZone:
    id, name, capacity = "library", "Library", 40

    def status(self):
        return {"id": self.id, "name": self.name, "count": 10, "capacity": 40, "percent": 25, "level": "low",
                "online": True, "fps": 8, "spot_mode": False, "spot_minutes": 0}


def ns_on(day, hour=10):
    """A notice id, as notices.py makes them (nanoseconds), for a given day."""
    return str(int(datetime(day.year, day.month, day.day, hour).timestamp() * 1e9))


def run_tests():
    t0 = time.perf_counter()
    app.zones = {"library": FakeZone()}
    laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
    phone = TestClient(app.app, base_url="http://192.168.1.20:8000", client=("192.168.1.55", 50000))
    real_answer = ask.answer
    ask.answer = lambda question, zones, settings: {"answer": "ok", "source": "test", "citations": []}

    print("1. Size limit also holds for requests sent in pieces (no Content-Length)")
    try:
        def pieces(total):
            yield b'{"question": "'
            for _ in range(total // 65536):
                yield b"a" * 65536
            yield b'"}'
        big = phone.post("/api/ask", content=pieces(2_000_000), headers={"Content-Type": "application/json"})
        check("2 MB question in pieces", big.status_code, 413)
        check("reason given", big.json()["detail"], "Upload too large.")
        small = phone.post("/api/ask", content=iter([b'{"question": "hi"}']), headers={"Content-Type": "application/json"})
        check("small question in pieces still works", small.status_code, 200)
        check("normal question", phone.post("/api/ask", json={"question": "hi"}).status_code, 200)
        voice_ok = phone.post("/api/voice", files={"audio": ("a.webm", b"\x1a\x45" * 1000, "audio/webm")})
        check("small voice recording still accepted", voice_ok.status_code, 200)
        big_voice = phone.post("/api/voice", files={"audio": ("a.webm", b"\0" * (security.MAX_VOICE_BYTES + 10), "audio/webm")})
        check("voice recording over the limit", big_voice.status_code, 413)
    finally:
        ask.answer = real_answer

    print("2. Crowd history with odd hours never crashes")
    for hours in ("nan", "inf", "-inf", "-5", "1e999", "2"):
        check(f"hours={hours}", phone.get(f"/api/history/library?hours={hours}").status_code, 200)

    print("3. One-day notices end by themselves")
    today = date.today()
    yesterday, two_days = today - timedelta(days=1), today - timedelta(days=2)
    items = [
        {"id": ns_on(yesterday), "text": "Bus 3 leaves at 5 PM today only.", "time": "9:00 AM"},
        {"id": ns_on(yesterday), "text": "Library closes early this evening.", "time": "9:00 AM"},
        {"id": ns_on(yesterday), "text": "Exams postponed to tomorrow.", "time": "9:00 AM"},
        {"id": ns_on(two_days), "text": "Holiday tomorrow for Kannada Rajyotsava.", "time": "9:00 AM"},
        {"id": ns_on(two_days), "text": "Fee payment window is open until 15 December.", "time": "9:00 AM"},
        {"id": ns_on(today), "text": "Canteen closed today.", "time": "8:00 AM"},
        {"id": "old-format", "text": "A notice saved without a time id, today.", "time": "8:00 AM"},
    ]
    notices._write_all(items)
    shown = [n["text"] for n in notices.list_notices()]
    check("yesterday's 'today only' notice hidden", "Bus 3 leaves at 5 PM today only." in shown, False)
    check("yesterday's 'this evening' notice hidden", "Library closes early this evening." in shown, False)
    check("yesterday's 'tomorrow' notice still shown today", "Exams postponed to tomorrow." in shown, True)
    check("'tomorrow' notice from 2 days ago hidden", "Holiday tomorrow for Kannada Rajyotsava." in shown, False)
    check("notice with no day word kept", "Fee payment window is open until 15 December." in shown, True)
    check("today's notice shown", "Canteen closed today." in shown, True)
    check("notice with unknown day kept (never guessed)", "A notice saved without a time id, today." in shown, True)
    check("words inside other words don't count", notices.is_expired(
        {"id": ns_on(two_days), "text": "Todays-special menu board (no date)"}, today), False)
    notices.add_notice("New notice.")
    in_file = [n["text"] for n in notices._read_all()]
    check("ended notices leave the file when a new one is posted", "Bus 3 leaves at 5 PM today only." in in_file, False)
    check("Bella's notices for a question skip ended ones",
          any("Bus 3" in n["text"] for n in ask._notices_for("When does bus 3 leave?")), False)
    check("page and phones get the same list", [n["text"] for n in phone.get("/api/notices").json()["notices"]],
          [n["text"] for n in notices.list_notices()])

    print("4. A damaged staff accounts file locks logins (never setup mode)")
    staff.create("admin", "Principal", "a-long-test-pass", role="admin")
    check("good file: logins needed", staff.has_accounts(), True)
    staff.ACCOUNTS_FILE.write_text("{ this is not json", encoding="utf-8")
    check("damaged: still 'logins needed'", staff.has_accounts(), True)
    check("damaged: is_damaged()", staff.is_damaged(), True)
    check("damaged: login refused", staff.login("admin", "a-long-test-pass"), None)
    check("damaged: Admin page needs login", laptop.get("/api/me").json()["setup"], False)
    check("damaged: setup can't make a new Admin", laptop.post("/api/staff/setup", json={
        "username": "attacker", "name": "x", "password": "another-password"}).status_code, 503)
    check("damaged: login says why", laptop.post("/api/login", json={
        "username": "admin", "password": "a-long-test-pass"}).status_code, 503)
    check("damaged: documents list locked", laptop.get("/api/documents").status_code, 401)
    try:
        staff.create("someone", "Someone", "password-123", areas=["Library"])
        created = True
    except ValueError:
        created = False
    check("damaged: no account added on top", created, False)
    check("damaged file left as it was (for restoring)", staff.ACCOUNTS_FILE.read_text(encoding="utf-8"), "{ this is not json")
    staff.ACCOUNTS_FILE.unlink()
    check("file deleted on purpose: setup mode again", staff.has_accounts(), False)

    print("5. Files are saved whole (no .tmp left, content readable)")
    latest_facts.add_fact("Principal", "The principal is Dr. Test.")
    rag.set_document_area(app.SETTINGS, "x.pdf", "Library")
    rag.log_unanswered(app.SETTINGS, "Is there a gym?")
    feedback.record(app.SETTINGS, "up", "answered")
    staff.create("admin", "Principal", "a-long-test-pass", role="admin")
    check("no half-written .tmp files", sorted(p.name for p in TMP.glob("*.tmp")), [])
    check("facts readable", latest_facts.list_facts()[0]["topic"], "Principal")
    check("areas readable", rag.document_areas(app.SETTINGS), {"x.pdf": "Library"})
    check("unanswered readable", rag.list_unanswered(app.SETTINGS)[0]["question"], "Is there a gym?")
    check("feedback readable", feedback.totals(app.SETTINGS)["up"], 1)
    check("staff readable", [a["username"] for a in staff.list_accounts()], ["admin"])

    print("6. Windows device names are not accepted as document names")
    for name in ("CON.pdf", "nul.txt", "Com1.md", "LPT9.pdf", "aux .pdf"):
        check(f"{name}", rag.safe_name(name), None)
    for name in ("console.pdf", "Contacts.pdf", "report.pdf"):
        check(f"{name}", rag.safe_name(name), name)

    print("7. One failed history save does not stop the history")
    real_connect, calls = history._connect, {"n": 0}

    def flaky_connect():
        calls["n"] += 1
        if calls["n"] == 2:                               # the first save of a minute fails ("database is locked")
            raise sqlite3.OperationalError("database is locked")
        return real_connect()
    history._connect = flaky_connect
    recorder = history.Recorder({"library": FakeZone()}, save_every_seconds=0, sample_every_seconds=0.02)
    recorder.start()
    time.sleep(0.6)
    recorder.stop()
    recorder.join(timeout=2)
    history._connect = real_connect
    check("recorder kept going after the failure", calls["n"] > 3, True)
    saved = history.summary("library", 40, 1)["points"]
    check("later minutes were still saved", len(saved) > 0, True)

    print("8. Accuracy test: an office answer is not a made-up answer")
    q = {"id": 16, "kind": "out_of_scope", "question": "Does the college have a swimming pool?", "expected": "refuse"}
    office = {"answer": "No, the college does not have a swimming pool.", "source": "latest",
              "citations": [{"label": "Answered by the office", "latest": True}]}
    ai_guess = {"answer": "Yes, there is a pool near the gym.", "source": "local", "citations": []}
    no_cite = {"answer": "Yes, there is a pool.", "source": "latest", "citations": []}
    refusal = {"answer": "I could not find this in the college documents. Please ask the front office.", "source": "none",
               "not_found": True}
    check("office answer: made up?", evaluate.score_one(q, office)["made_up"], False)
    check("office answer: counted as office answer", evaluate.score_one(q, office)["office_answer"], True)
    check("AI guess: made up?", evaluate.score_one(q, ai_guess)["made_up"], True)
    check("'latest' with no office citation: made up?", evaluate.score_one(q, no_cite)["made_up"], True)
    check("refusal: safe", evaluate.score_one(q, refusal)["safe_refusal"], True)
    rows = [evaluate.score_one(q, out) for out in (office, ai_guess, refusal)]
    summ = evaluate.summary(rows)
    check("summary counts", (summ["made_up"], summ["safe_refusals"], summ["office_answered"]), (1, 1, 1))

    print("9. A phone camera on a new Wi-Fi / hotspot is found at its new address")
    import ipaddress
    import socket
    import detector
    fake_phone = socket.socket()
    fake_phone.bind(("127.0.0.7", 0))            # a pretend DroidCam on this computer (loopback, nothing leaves it)
    fake_phone.listen(8)
    port = fake_phone.getsockname()[1]
    real_networks = detector._local_networks
    detector._local_networks = lambda: [(ipaddress.ip_network("127.0.0.0/24"), ipaddress.ip_address("127.0.0.1"))]
    try:
        check("found on the network", detector.find_phone_camera(port), "127.0.0.7")
        check("a phone another place uses is skipped", detector.find_phone_camera(port, skip={"127.0.0.7"}), None)
        cam = detector.CameraReader(f"http://user:pw@127.0.0.99:{port}/video", "Test")
        check("moved phone: found", cam.find_moved_phone(), True)
        check("moved phone: new address used, login kept", cam.source, f"http://user:pw@127.0.0.7:{port}/video")
        detector.CameraReader.claimed.add("127.0.0.7")
        other = detector.CameraReader(f"http://127.0.0.99:{port}/video", "Other")
        check("claimed phone not taken by a second place", other.find_moved_phone(), False)
        detector.CameraReader.claimed.discard("127.0.0.7")
        check("never searches port 80 (routers)", detector.CameraReader("http://127.0.0.99/video", "X").find_moved_phone(), False)
        check("laptop webcam never searches", detector.CameraReader(0, "Webcam").find_moved_phone(), False)
        real = real_networks()
        check("real networks are private /24 blocks only",
              all(n.prefixlen == 24 and n.is_private and not me.is_loopback for n, me in real), True)
    finally:
        detector._local_networks = real_networks
        fake_phone.close()

    print(f"AUDIT_FIXES_TESTS_PASSED in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    run_tests()
