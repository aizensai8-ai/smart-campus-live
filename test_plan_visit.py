"""
In-process verification for Plan My Visit (rules, closed places, ties, history wait,
Bella privacy phrasing, and live re-planning with 2 camera zones).
Never touches .env or starts background camera threads or Ollama.
"""

from contextlib import closing
import datetime
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False

from fastapi.testclient import TestClient

# Prevent unittest/pytest CLI args from making app.py treat test names as a theme file.
_saved_argv = sys.argv[1:]
sys.argv = sys.argv[:1]
try:
    import app
finally:
    sys.argv = [sys.argv[0]] + _saved_argv
import ask
import history
import planner
import staff
staff.use_file(Path(tempfile.mkdtemp()) / "staff.json")   # never the real staff accounts: setup mode

history.setup()  # Same as app startup: create the history table if this is a fresh copy

REAL_CAMPUS = json.loads((Path(__file__).resolve().parent / "settings.json").read_text(encoding="utf-8"))
# The planner tests below use their own fixed layout (cameras in the Library and Canteen, the office without one),
# so moving a real camera in settings.json never breaks them. test_real_campus_layout checks the real file.
CAMPUS = dict(REAL_CAMPUS)
CAMPUS["zones"] = [
    {"id": "library", "name": "Library", "source": 0, "capacity": 5, "minutes_per_person": 1.5, "service_minutes": 4,
     "open_hours": "08:45-17:00", "walk_minutes": {"_default": 3, "canteen": 4, "office": 3, "stationery": 4}, "after": []},
    {"id": "canteen", "name": "Canteen", "source": 1, "capacity": 5, "minutes_per_person": 2.0, "service_minutes": 15,
     "open_hours": "09:00-16:00", "walk_minutes": {"_default": 3, "library": 4, "office": 3, "stationery": 1}, "after": []},
]
CAMPUS["visit_places"] = [
    {"id": "office", "name": "College Office (Fees)", "minutes_per_person": 1.0, "default_wait_minutes": 4, "service_minutes": 5,
     "open_hours": "10:00-16:00", "walk_minutes": {"_default": 3, "library": 3, "canteen": 3, "stationery": 3}, "after": [],
     "keywords": ["office", "fee", "fees", "pay", "payment", "bank", "counter", "certificate", "bonafide", "admission"]},
    {"id": "stationery", "name": "Stationery Shop", "minutes_per_person": 0.5, "default_wait_minutes": 2, "service_minutes": 3,
     "open_hours": "09:00-16:00", "walk_minutes": {"_default": 3, "canteen": 1, "library": 4, "office": 3}, "after": [],
     "keywords": ["stationery", "stationary", "notebook", "assignment", "record", "records", "xerox", "print"]},
]
HOSPITAL = json.loads((Path(__file__).resolve().parent / "settings_hospital.json").read_text(encoding="utf-8"))


class FakeZone:
    def __init__(self, zid, name, count=0, capacity=5, online=True):
        self.id = zid
        self.name = name
        self.capacity = capacity
        self.count = count
        self.online = online

    def status(self):
        pct = min(int(round(self.count / max(self.capacity, 1) * 100)), 999)
        level = "offline" if not self.online else ("high" if pct >= 70 else ("medium" if pct >= 35 else "low"))
        return {
            "id": self.id,
            "name": self.name,
            "count": self.count,
            "capacity": self.capacity,
            "percent": pct,
            "level": level,
            "online": self.online,
            "fps": 15,
            "spot_mode": False,
        }


def test_order_rules():
    zones = {
        "opd": FakeZone("opd", "OPD Waiting Area", count=8, capacity=20),
        "pharmacy": FakeZone("pharmacy", "Pharmacy Queue", count=0, capacity=10),
    }
    now = datetime.datetime(2026, 11, 29, 10, 30)
    plan = planner.plan_visit(["pharmacy", "opd"], zones, HOSPITAL, now=now, history_fn=lambda *_: None)
    assert plan["order"] == ["opd", "pharmacy"], f"Rule violated: {plan}"
    assert any("after OPD" in n for n in plan["rule_notes"]), plan["rule_notes"]

    plan3 = planner.plan_visit(["pharmacy", "opd", "registration"], zones, HOSPITAL, now=now, history_fn=lambda *_: None)
    assert plan3["order"] == ["registration", "opd", "pharmacy"], f"Full hospital chain failed: {plan3}"


def test_closed_places():
    zones = {
        "library": FakeZone("library", "Library", count=1, capacity=5),
        "canteen": FakeZone("canteen", "Canteen", count=1, capacity=5),
    }
    evening = datetime.datetime(2026, 11, 29, 16, 30)
    plan = planner.plan_visit(["office", "library", "canteen"], zones, CAMPUS, now=evening, history_fn=lambda *_: None)
    assert plan["order"] == ["library"], f"Expected only library open at 16:30: {plan}"
    assert {c["id"] for c in plan["skipped_closed"]} == {"office", "canteen"}, plan["skipped_closed"]

    hosp_zones = {
        "opd": FakeZone("opd", "OPD Waiting Area", count=0, capacity=20),
        "pharmacy": FakeZone("pharmacy", "Pharmacy Queue", count=2, capacity=10),
    }
    opd_break = datetime.datetime(2026, 11, 29, 14, 0)
    hplan = planner.plan_visit(["opd", "pharmacy"], hosp_zones, HOSPITAL, now=opd_break, history_fn=lambda *_: None)
    assert hplan["order"] == ["pharmacy"], hplan
    assert [c["id"] for c in hplan["skipped_closed"]] == ["opd"], hplan["skipped_closed"]


def test_ties():
    zones = {
        "library": FakeZone("library", "Library", count=0, capacity=5),
        "canteen": FakeZone("canteen", "Canteen", count=0, capacity=5),
    }
    now = datetime.datetime(2026, 11, 29, 11, 0)
    p_lib_first = planner.plan_visit(["library", "canteen"], zones, CAMPUS, now=now, history_fn=lambda *_: None)
    assert p_lib_first["order"] == ["library", "canteen"], p_lib_first
    assert p_lib_first["reordered"] is False and p_lib_first["minutes_saved"] == 0.0, p_lib_first

    p_can_first = planner.plan_visit(["canteen", "library"], zones, CAMPUS, now=now, history_fn=lambda *_: None)
    assert p_can_first["order"] == ["canteen", "library"], p_can_first
    assert p_can_first["reordered"] is False and p_can_first["minutes_saved"] == 0.0, p_can_first


def test_history_later_hour_wait():
    orig_db = history.DB_FILE
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "test_hist.db"
        history.use_file(db_path)
        history.setup()
        noon_ts = int(datetime.datetime(2026, 11, 28, 12, 10).timestamp())
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executemany("INSERT INTO counts VALUES (?, ?, ?, ?)", [("canteen", noon_ts + i * 60, 1.0, 5) for i in range(4)])

        zones = {
            "library": FakeZone("library", "Library", count=0, capacity=5),
            "canteen": FakeZone("canteen", "Canteen", count=5, capacity=5),
        }
        now = datetime.datetime(2026, 11, 29, 11, 55)
        try:
            plan = planner.plan_visit(["canteen", "library"], zones, CAMPUS, now=now)
        finally:
            history.use_file(orig_db)

    assert plan["order"] == ["library", "canteen"], plan
    assert plan["minutes_saved"] == 8.0, plan
    c_stop = [s for s in plan["stops"] if s["id"] == "canteen"][0]
    assert c_stop["wait_source"] == "history" and c_stop["wait_minutes"] == 2.0, c_stop


def test_privacy_plan_no_llm():
    zones = {
        "library": FakeZone("library", "Library", count=0, capacity=5),
        "canteen": FakeZone("canteen", "Canteen", count=5, capacity=5),
    }
    orig_local = ask.ask_local_ai
    orig_gemini = ask.ask_gemini
    orig_plan = planner.plan_visit

    def boom(*_args, **_kwargs):
        raise AssertionError("LLM must NOT be called for plan phrasing in Privacy mode")

    try:
        ask.ask_local_ai = boom
        ask.ask_gemini = boom
        local_settings = dict(CAMPUS, privacy_mode=True)

        # Case 1: Re-planned due to live crowd -> must contain exact order and exact why arithmetic
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(ids, z, s, now=datetime.datetime(2026, 11, 29, 11, 0), history_fn=lambda *_: None)
        res = ask._answer_plan("canteen then library", zones, local_settings, ["canteen", "library"], privacy_mode=True, key="fake")
        assert res["source"] == "planner", res
        assert "Plan: Library \u2192 Canteen." in res["answer"], res
        assert "Canteen: 5 people \u00d7 2 min = 10 min wait." in res["answer"], res
        assert "I'm starting you at Library first for a shorter wait \u2014 same total time." in res["answer"], res
        assert "already fastest" not in res["answer"], res
        assert ask.cloud_bytes_sent() == 0

        # Case 2: Later-hour savings > 0 -> must report exact saved minutes and arithmetic
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(
            ids, z, s, now=datetime.datetime(2026, 11, 29, 11, 55),
            history_fn=lambda zid, h: 1.0 if (zid == "canteen" and h == 12) else None,
        )
        res2 = ask._answer_plan("canteen then library", zones, local_settings, ["canteen", "library"], privacy_mode=True, key="fake")
        assert "8 min saved by visiting Library first." in res2["answer"], res2
        assert "Plan: Library \u2192 Canteen." in res2["answer"], res2
        assert "Canteen: 1 people \u00d7 2 min = 2 min wait." in res2["answer"], res2
        assert ask.cloud_bytes_sent() == 0
    finally:
        ask.ask_local_ai = orig_local
        ask.ask_gemini = orig_gemini
        planner.plan_visit = orig_plan


def test_bella_detection_and_privacy_phrasing():
    assert ask.match_visit_places("pay fees, return a library book, get lunch", CAMPUS) == ["office", "library", "canteen"]
    assert ask.match_visit_places("consult doctor and get pharmacy medicine", HOSPITAL) == ["opd", "pharmacy"]

    zones = {
        "library": FakeZone("library", "Library", count=1, capacity=5),
        "canteen": FakeZone("canteen", "Canteen", count=4, capacity=5),
    }
    orig_local = ask.ask_local_ai
    orig_plan = planner.plan_visit
    try:
        ask.ask_local_ai = lambda p, s: "Normal FAQ reply."
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(ids, z, s, now=datetime.datetime(2026, 11, 29, 11, 0), history_fn=lambda *_: None)

        local_settings = dict(CAMPUS, privacy_mode=True)
        res = ask.answer("pay fees, return a library book, get lunch", zones, local_settings)
        assert "plan" in res and res["source"] == "planner", res
        assert "Plan:" in res["answer"] and "College Office (Fees)" in res["answer"], res
        assert ask.cloud_bytes_sent() == 0

        # Normal FAQ timings & general questions must stay normal Q&A
        faq = ask.answer("What are the canteen and library timings?", zones, local_settings)
        assert "plan" not in faq and faq["source"] == "local", faq
        bus = ask.answer("I need to know the bus timings", zones, local_settings)
        assert "plan" not in bus and bus["source"] == "local", bus
    finally:
        ask.ask_local_ai = orig_local
        planner.plan_visit = orig_plan


def test_debug_set_count_endpoint():
    settings_path = Path(__file__).resolve().parent / "settings.json"
    settings_before = settings_path.read_text(encoding="utf-8")
    orig_zones = dict(app.zones)
    orig_plan = planner.plan_visit
    orig_settings = dict(app.SETTINGS)
    try:
        app.zones.clear()
        app.zones["library"] = FakeZone("library", "Library", count=0, capacity=5)
        app.zones["canteen"] = FakeZone("canteen", "Canteen", count=0, capacity=5)
        app.SETTINGS.clear()
        app.SETTINGS.update(CAMPUS)
        app._debug_counts.clear()

        fixed_now = datetime.datetime(2026, 11, 29, 11, 0)
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(ids, z, s, now=fixed_now, history_fn=lambda *_: None, trigger_zones=kw.get("trigger_zones"))

        # Phone on Wi-Fi must be blocked (403)
        phone_client = TestClient(app.app, base_url="http://localhost:8000", client=("10.0.0.55", 50000))
        r_phone = phone_client.post("/debug/set_count?zone=library&n=8")
        assert r_phone.status_code == 403, r_phone.text
        assert not app._debug_counts

        # Local laptop succeeds (in-memory only) and triggers /api/plan re-plan
        local_client = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
        r_local = local_client.post("/debug/set_count?zone=library&n=8")
        assert r_local.status_code == 200 and r_local.json() == {"zone": "library", "count": 8}, r_local.text

        st = local_client.get("/api/status").json()
        lib_st = [z for z in st["zones"] if z["id"] == "library"][0]
        assert lib_st["count"] == 8 and lib_st["online"] is True, lib_st

        rp = local_client.post("/api/plan", json={"places": ["library", "canteen"], "trigger_zones": ["library"]}).json()
        assert rp["order"] == ["canteen", "library"], rp
        lib_stop = [s for s in rp["stops"] if s["id"] == "library"][0]
        assert lib_stop["triggered_replan"] is True and lib_stop["why_line"] == "8 people \u00d7 1.5 min = 12 min", lib_stop

        # Gate behind planner.debug_endpoint works when turned off
        app.SETTINGS["planner"] = {"debug_endpoint": False}
        assert local_client.post("/debug/set_count?zone=library&n=2").status_code == 403
    finally:
        app._debug_counts.clear()
        planner.plan_visit = orig_plan
        app.zones.clear()
        app.zones.update(orig_zones)
        app.SETTINGS.clear()
        app.SETTINGS.update(orig_settings)

    assert settings_path.read_text(encoding="utf-8") == settings_before, "settings.json must NEVER be written to by /debug/set_count"


def test_live_replan_two_cameras():
    orig_zones = dict(app.zones)
    orig_plan = planner.plan_visit
    orig_settings = dict(app.SETTINGS)
    try:
        cam_lib = FakeZone("library", "Library", count=0, capacity=5)
        cam_can = FakeZone("canteen", "Canteen", count=5, capacity=5)
        app.zones.clear()
        app.zones["library"] = cam_lib
        app.zones["canteen"] = cam_can
        app.SETTINGS.clear()
        app.SETTINGS.update(CAMPUS)
        app._debug_counts.clear()

        fixed_now = datetime.datetime(2026, 11, 29, 11, 0)
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(ids, z, s, now=fixed_now, history_fn=lambda *_: None, trigger_zones=kw.get("trigger_zones"))

        client = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
        r1 = client.post("/api/plan", json={"places": ["canteen", "library"]})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["order"] == ["library", "canteen"], f"Expected library first while canteen busy: {d1}"
        assert d1["stops"][0].get("badge") == "Best first stop right now", d1["stops"][0]
        assert d1["stops"][1]["why_line"] == "5 people \u00d7 2 min = 10 min", d1["stops"][1]

        # Camera counts flip live: library spikes, canteen clears
        cam_lib.count = 5
        cam_can.count = 0
        r2 = client.post("/api/plan", json={"places": ["library", "canteen"]})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["order"] == ["canteen", "library"], f"Expected live re-plan to canteen first: {d2}"
        assert d2["stops"][0].get("badge") == "Best first stop right now", d2["stops"][0]
        assert d2["stops"][1]["why_line"] == "5 people \u00d7 1.5 min = 7.5 min", d2["stops"][1]

        # Dashboard HTML exposes required UI controls + verbatim baseline/why support
        html = client.get("/").text
        for needle in (
            "Plan my visit", "visit-plan-card", "plan-chips", "plan-timeline",
            "Keep me updated", "plan-step-why", "Your order is already fastest", "0 min saved. I'll keep watching.",
        ):
            assert needle in html, needle
    finally:
        app._debug_counts.clear()
        planner.plan_visit = orig_plan
        app.zones.clear()
        app.zones.update(orig_zones)
        app.SETTINGS.clear()
        app.SETTINGS.update(orig_settings)


def test_voice_ui_reorder_consistent():
    zones = {
        "library": FakeZone("library", "Library", count=0, capacity=5),
        "canteen": FakeZone("canteen", "Canteen", count=5, capacity=5),
    }
    orig_plan = planner.plan_visit
    try:
        planner.plan_visit = lambda ids, z, s, **kw: orig_plan(ids, z, s, now=datetime.datetime(2026, 11, 29, 11, 0), history_fn=lambda *_: None)
        res = ask._answer_plan("canteen then library", zones, dict(CAMPUS, privacy_mode=True), ["canteen", "library"], privacy_mode=True, key="")
        plan = res["plan"]
        assert plan["reordered"] is True and plan["minutes_saved"] == 0, plan
        assert "already fastest" not in res["answer"], res
        assert "I'm starting you at Library first for a shorter wait \u2014 same total time." in res["answer"], res
        # UI checks `!plan.reordered` before showing the baseline message, keeping voice and UI aligned
        html = (Path(__file__).resolve().parent / "templates" / "index.html").read_text(encoding="utf-8")
        assert "if (stopIdx === 0 && !plan.reordered)" in html
        ui_shows_baseline = (not plan["reordered"])
        assert ui_shows_baseline is False
    finally:
        planner.plan_visit = orig_plan


def test_stops_strictly_chronological():
    def parse_t(text):
        return datetime.datetime.strptime(text, "%I:%M %p")

    for minute in (8 * 60 + 49, 11 * 60 + 34, 11 * 60 + 55, 13 * 60 + 10):
        now = datetime.datetime(2026, 11, 29) + datetime.timedelta(minutes=minute)
        zones = {"library": FakeZone("library", "Library", count=minute % 5, capacity=5),
                 "canteen": FakeZone("canteen", "Canteen", count=(minute * 3) % 6, capacity=5)}
        plan = planner.plan_visit(["office", "library", "canteen", "stationery"], zones, CAMPUS, now=now, history_fn=lambda *_: 2.0)
        prev_depart = None
        for stop in plan["stops"]:
            arr, dep = parse_t(stop["arrive_time"]), parse_t(stop["depart_time"])
            assert dep >= arr, f"depart < arrive at {now}: {stop}"
            if prev_depart is not None:
                assert arr >= prev_depart, f"overlap at {now}: {prev_depart} vs {stop}"
            prev_depart = dep

    html = (Path(__file__).resolve().parent / "templates" / "index.html").read_text(encoding="utf-8")
    for snippet in ("planTimeline.replaceChildren()", "planRequestSeq", "${stop.arrive_time}", "${stop.depart_time}"):
        assert snippet in html, f"Missing timeline safety guard in templates/index.html: {snippet}"


class PlanVisitUnitTests(unittest.TestCase):
    def test_privacy_plan_no_llm(self):
        test_privacy_plan_no_llm()

    def test_debug_set_count_endpoint(self):
        test_debug_set_count_endpoint()

    def test_voice_ui_reorder_consistent(self):
        test_voice_ui_reorder_consistent()

    def test_stops_strictly_chronological(self):
        test_stops_strictly_chronological()


def test_crowd_questions_fixed_answers():
    """Crowd questions never reach the small AI: it answered "Is it crowded right now?" with an exam rule."""
    zones = {"library": FakeZone("library", "Library", count=12, capacity=60),
             "canteen": FakeZone("canteen", "Canteen", count=40, capacity=80)}
    out = ask.answer("Is it crowded right now?", zones, CAMPUS)
    assert out["source"] == "live" and "Library: 12 people, 20% full" in out["answer"], out
    assert "Quietest right now: the Library" in out["answer"], out
    assert ask.answer("Which place is quiet now?", zones, CAMPUS)["source"] == "live"
    out = ask.answer("Tell me when Library is quiet", zones, CAMPUS)
    assert out["source"] == "live" and out["watch_zone"] == "library" and "below 30%" in out["answer"], out
    assert ask.detect_watch_intent("when is the library quietest", zones) is None      # usual hours, not an alert
    assert ask.detect_watch_intent("let me know when the canteen is free", zones) == "canteen"
    assert ask.GENERAL_CROWD_RE.search("which bus is full") is None                      # not a camera question
    # Live crowd PARKED (no cameras): an honest fixed sentence, never the AI
    for question, words in (("Is the library busy right now?", "how busy the Library"),
                            ("Tell me when Library is quiet", "quiet alert for the Library"),
                            ("when is the canteen quietest", "usually quiet or busy"),
                            ("Is it crowded right now?", "how busy places are")):
        out = ask.answer(question, {}, CAMPUS)
        assert out["source"] == "rules" and words in out["answer"] and "switched off" in out["answer"], (question, out)
    assert ask._live_parked_answer("What are the library timings?", CAMPUS) is None
    assert ask._live_parked_answer("Is there free wifi in the library?", CAMPUS) is None


def test_real_campus_layout():
    """The real settings.json: the second camera watches the Fee Office (capacity 20); the canteen has no camera."""
    zones = {z["id"]: z for z in REAL_CAMPUS["zones"]}
    places = {p["id"]: p for p in REAL_CAMPUS["visit_places"]}
    assert set(zones) == {"library", "office"} and not set(zones) & set(places), (zones.keys(), places.keys())
    assert zones["office"]["capacity"] == 20 and zones["office"]["name"] == "Fee Office"
    assert "canteen" in places and "office" not in places
    assert ask.match_visit_places("pay fees, return a library book, get lunch", REAL_CAMPUS) == ["office", "library", "canteen"]
    live = {"library": FakeZone("library", "Library", count=1, capacity=5),
            "office": FakeZone("office", "Fee Office", count=3, capacity=20)}
    out = ask.answer("Is the office busy right now?", live, REAL_CAMPUS)
    assert out["source"] == "live" and "3 people in the Fee Office" in out["answer"] and "capacity of 20" in out["answer"], out
    out = ask.answer("Tell me when the office is quiet", live, REAL_CAMPUS)
    assert out["source"] == "live" and out["watch_zone"] == "office", out
    # Normal office questions are not crowd questions: no fixed crowd sentence
    for question in ("What are the office timings?", "Where is the office?", "How do I pay my fees at the office?"):
        assert ask._live_status_answer(question, live, None) is None, question
    # The canteen has no camera now: an honest fixed sentence, never "not in the documents" (which logs it for the office)
    for question in ("Is the canteen busy?", "Is the cafeteria crowded right now?", "Notify me when the canteen is free"):
        out = ask.answer(question, live, REAL_CAMPUS)
        assert out["source"] == "rules" and "Canteen has no camera" in out["answer"] and "Fee Office" in out["answer"], out
    assert ask._no_camera_answer("What are the canteen timings?", REAL_CAMPUS) is None       # not a crowd question
    assert ask._no_camera_answer("Is the library busy?", REAL_CAMPUS) is None                 # has a camera
    assert ask._no_camera_answer("Is the canteen busy?", CAMPUS) is None                      # old layout: camera there
    plan = planner.plan_visit(["canteen", "office"], live, REAL_CAMPUS, now=datetime.datetime(2026, 11, 30, 11, 0),
                              history_fn=lambda *_: None)
    cams = {s["id"]: s["has_camera"] for s in plan["stops"]}
    assert cams == {"office": True, "canteen": False}, plan
    office = [s for s in plan["stops"] if s["id"] == "office"][0]
    assert office["wait_minutes"] == 3.0, office                # 3 people x 1 min each, from the live camera


def main():
    t0 = time.perf_counter()
    test_real_campus_layout()
    test_crowd_questions_fixed_answers()
    test_order_rules()
    test_closed_places()
    test_ties()
    test_history_later_hour_wait()
    test_privacy_plan_no_llm()
    test_voice_ui_reorder_consistent()
    test_stops_strictly_chronological()
    test_bella_detection_and_privacy_phrasing()
    test_debug_set_count_endpoint()
    test_live_replan_two_cameras()
    print(f"PLAN_VISIT_TESTS_PASSED in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    main()
