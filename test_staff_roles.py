"""
Checks for staff logins and areas: the Admin changes everything and hands out areas; a staff member changes only
items in their own areas (facts, office answers, documents, own notices). Uses temporary files and a temporary
documents folder: real accounts, facts and documents are never touched. Never touches .env, cameras or Ollama.
"""

import json
from pathlib import Path
import sys
import tempfile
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
import latest_facts
import notices
import rag
import staff

from test_rag import tiny_pdf  # noqa: E402

PDF = tiny_pdf(["Bus 3 goes to Mulbagal at 4:30 PM."])


def client(host="127.0.0.1"):
    return TestClient(app.app, base_url="http://localhost:8000", client=(host, 1))


def login(c, username, password):
    res = c.post("/api/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return c


def main():
    start = time.time()
    tmp = Path(tempfile.mkdtemp())
    (tmp / "docs").mkdir()
    saved = (staff.ACCOUNTS_FILE, latest_facts.FACTS_FILE, notices.NOTICE_FILE, rag.rebuild, rag._unanswered_file,
             rag._areas_file, app.SETTINGS, staff.PBKDF2_ROUNDS)
    try:
        staff.use_file(tmp / "staff.json")
        latest_facts.use_file(tmp / "facts.json")
        notices.use_file(tmp / "notices.json")
        rag.rebuild = lambda s, wait=False: None
        rag._unanswered_file = lambda s: tmp / "unanswered.json"
        rag._areas_file = lambda s: tmp / "areas.json"
        app.SETTINGS = dict(saved[6], documents_dir=str(tmp / "docs"))
        staff.PBKDF2_ROUNDS = 1000          # fast in tests; the real app uses 200 000
        pw = {"admin": "admin-pass-123", "bus": "bus-pass-123", "hod": "hod-pass-123"}

        # 1. Setup mode (no accounts): the laptop works as before; phones are still refused
        laptop, phone = client(), client("192.168.1.55")
        me = laptop.get("/api/me").json()
        assert me["setup"] and me["user"]["role"] == "admin"
        assert laptop.post("/api/facts", json={"topic": "Old", "text": "Made before logins.", "area": ""}).status_code == 200
        assert phone.get("/api/me").status_code == 403 and phone.post("/api/staff/setup", json={"username": "evil", "name": "E", "password": "x" * 10}).status_code == 403

        # 2. The first account is the Admin; after that, setup is closed and a login is needed
        bad = laptop.post("/api/staff/setup", json={"username": "admin", "name": "Admin", "password": "short"})
        assert bad.status_code == 400 and "8 characters" in bad.json()["detail"]
        res = laptop.post("/api/staff/setup", json={"username": "admin", "name": "Test Admin", "password": pw["admin"]})
        assert res.status_code == 200 and res.json()["user"]["role"] == "admin" and "bella_staff" in res.cookies
        assert laptop.post("/api/staff/setup", json={"username": "x2", "name": "X", "password": "x" * 10}).status_code == 409
        stored = json.loads((tmp / "staff.json").read_text(encoding="utf-8"))
        assert pw["admin"] not in json.dumps(stored) and stored[0]["hash"] and stored[0]["salt"]   # never the password
        assert client().get("/api/facts").status_code == 401                                  # not logged in
        assert client().post("/api/notices", json={"text": "x"}).status_code == 401
        assert client().get("/api/me").json()["user"] is None

        # 3. The Admin creates staff with areas (a staff member needs at least one area)
        admin = laptop
        assert admin.post("/api/staff", json={"username": "nobody", "name": "No", "role": "staff", "areas": [],
                                              "password": "x" * 10}).status_code == 400
        for user, name, area in (("bus.incharge", "Bus Incharge", "Bus routes"), ("hod.cse", "CSE HOD", "CSE department")):
            res = admin.post("/api/staff", json={"username": user, "name": name, "role": "staff", "areas": [area],
                                                 "password": pw["bus" if "bus" in user else "hod"]})
            assert res.status_code == 200, res.text
        assert {a["username"] for a in admin.get("/api/staff").json()["accounts"]} == {"admin", "bus.incharge", "hod.cse"}
        bus = login(client(), "bus.incharge", pw["bus"])
        hod = login(client(), "hod.cse", pw["hod"])
        assert bus.get("/api/me").json()["my_areas"] == ["Bus routes"]

        # 4. Facts: each person adds into their own areas and changes only their own
        assert bus.post("/api/facts", json={"topic": "Bus 3 route", "text": "Bus 3 goes to Mulbagal.", "area": "Bus routes"}).status_code == 200
        res = bus.post("/api/facts", json={"topic": "CSE timetable", "text": "x", "area": "CSE department"})
        assert res.status_code == 403 and "CSE department" in res.json()["detail"]
        assert hod.post("/api/facts", json={"topic": "CSE HOD", "text": "The HOD of CSE is Dr. Test.", "area": ""}).status_code == 200
        facts = {f["topic"]: f for f in admin.get("/api/facts").json()["facts"]}
        assert facts["CSE HOD"]["area"] == "CSE department"        # no area given: the person's own area
        assert facts["Old"]["area"] == ""                          # made before logins: Admin only
        assert hod.delete(f"/api/facts/{facts['Bus 3 route']['id']}").status_code == 403
        assert bus.put(f"/api/facts/{facts['CSE HOD']['id']}", json={"topic": "CSE HOD", "text": "Hacked", "area": "Bus routes"}).status_code == 403
        assert bus.delete(f"/api/facts/{facts['Old']['id']}").status_code == 403
        res = bus.put(f"/api/facts/{facts['Bus 3 route']['id']}", json={"topic": "Bus 3 route", "text": "Bus 3 goes to Mulbagal at 4:30 PM.", "area": "CSE department"})
        assert res.status_code == 403                               # can't move it into someone else's area
        assert bus.put(f"/api/facts/{facts['Bus 3 route']['id']}", json={"topic": "Bus 3 route", "text": "Bus 3 goes to Mulbagal at 4:30 PM.", "area": "Bus routes"}).status_code == 200
        assert admin.delete(f"/api/facts/{facts['Old']['id']}").status_code == 200   # the Admin changes everything

        # 5. Office answers go into the answering person's area; only they (or the Admin) change them later
        rag.log_unanswered(app.SETTINGS, "Which bus goes to Mulbagal?")
        assert bus.post("/api/unanswered/answer", json={"question": "Which bus goes to Mulbagal?", "answer": "Bus 3."}).status_code == 200
        answer = latest_facts.find_topic("Which bus goes to Mulbagal?")
        assert answer["area"] == "Bus routes" and answer["kind"] == "answer"
        assert hod.post("/api/unanswered/answer", json={"question": "which bus goes to mulbagal?", "answer": "Bus 9."}).status_code == 403
        assert bus.delete("/api/unanswered").status_code == 403 and admin.delete("/api/unanswered").status_code == 200

        # 6. Documents: uploaded into the person's area; only they or the Admin remove it; the Admin hands it over
        res = bus.post("/api/documents", files={"file": ("Bus Routes.pdf", PDF, "application/pdf")}, data={"area": "Bus routes"})
        assert res.status_code == 200, res.text
        assert rag.document_areas(app.SETTINGS) == {"Bus Routes.pdf": "Bus routes"}
        assert hod.delete("/api/documents/Bus Routes.pdf").status_code == 403 and (tmp / "docs" / "Bus Routes.pdf").exists()
        assert hod.post("/api/documents", files={"file": ("Bus Routes.pdf", PDF, "application/pdf")}, data={"area": "CSE department"}).status_code == 403
        assert bus.put("/api/documents/Bus Routes.pdf/area", json={"area": "CSE department"}).status_code == 403
        assert admin.put("/api/documents/Bus Routes.pdf/area", json={"area": "CSE department"}).status_code == 200
        assert bus.delete("/api/documents/Bus Routes.pdf").status_code == 403
        assert hod.delete("/api/documents/Bus Routes.pdf").status_code == 200 and not (tmp / "docs" / "Bus Routes.pdf").exists()
        assert rag.document_areas(app.SETTINGS) == {}

        # 7. Notices: anyone logged in posts; only the poster or the Admin removes
        nid = bus.post("/api/notices", json={"text": "Bus 3 leaves at 5 PM today."}).json()["notice"]["id"]
        assert notices.get_notice(nid)["by"] == "bus.incharge"
        assert hod.delete(f"/api/notices/{nid}").status_code == 403 and bus.delete(f"/api/notices/{nid}").status_code == 200

        # 8. Admin-only: staff accounts, accuracy test, resetting votes, buzzer
        for method, url in (("get", "/api/staff"), ("post", "/api/eval"), ("delete", "/api/feedback"), ("post", "/api/buzzer")):
            kwargs = {"json": {"volume": 1}} if url == "/api/buzzer" else {}
            assert getattr(bus, method)(url, **kwargs).status_code == 403, url
        assert bus.get("/api/feedback").status_code == 200 and bus.get("/api/documents").status_code == 200   # seeing is fine

        # 9. Accounts: wrong passwords lock the name for a while; the last Admin can't be removed or demoted;
        #    a new password ends that person's logins; a removed account's login stops working
        assert client().post("/api/login", json={"username": "hod.cse", "password": "wrong"}).status_code == 401
        for _ in range(staff.MAX_TRIES - 1):
            client().post("/api/login", json={"username": "hod.cse", "password": "wrong"})
        assert client().post("/api/login", json={"username": "hod.cse", "password": pw["hod"]}).status_code == 429
        staff._failed.clear()
        assert admin.delete("/api/staff/admin").status_code == 400                         # not yourself
        res = admin.put("/api/staff/admin", json={"username": "admin", "name": "Test Admin", "role": "staff", "areas": ["Office"]})
        assert res.status_code == 400 and "at least one Admin" in res.json()["detail"]
        assert admin.put("/api/staff/hod.cse", json={"username": "hod.cse", "name": "CSE HOD", "role": "staff",
                                                     "areas": ["CSE department"], "password": "new-pass-456"}).status_code == 200
        assert hod.get("/api/facts").status_code == 401                                     # old login ended
        assert admin.delete("/api/staff/bus.incharge").status_code == 200
        assert bus.get("/api/facts").status_code == 401
        assert admin.post("/api/logout").status_code == 200 and admin.get("/api/facts").status_code == 401

        # 10. The pages: the Admin page has the login, setup and staff parts; the dashboard shows notice problems
        page = client().get("/admin").text
        assert 'id="login-form"' in page and 'id="setup-form"' in page and 'id="staff-form"' in page and 'id="upload-area"' in page
        assert 'id="notice-status"' in client().get("/").text
    finally:
        (staff.ACCOUNTS_FILE, latest_facts.FACTS_FILE, notices.NOTICE_FILE, rag.rebuild, rag._unanswered_file,
         rag._areas_file, app.SETTINGS, staff.PBKDF2_ROUNDS) = saved
        staff._sessions.clear()
        staff._failed.clear()
    print(f"STAFF_ROLES_TESTS_PASSED in {time.time() - start:.2f}s")


if __name__ == "__main__":
    main()
