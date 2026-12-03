"""
Checks for "Latest facts" (staff type the newest facts on the Admin page; Bella answers with them word for word).
Uses a temporary facts file and notices file: the real ones are never touched. Never touches .env, cameras or Ollama.
"""

from datetime import date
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
import ask
import latest_facts
import notices
import rag
import staff  # noqa: E402
import tempfile as _tempfile  # noqa: E402
staff.use_file(Path(_tempfile.mkdtemp()) / "staff.json")   # never the real staff accounts: setup mode


def must_fail(call, word):
    try:
        call()
    except ValueError as error:
        assert word in str(error), (word, error)
    else:
        raise AssertionError(f"mistake not caught: {word}")


def fact_hit(fact, score):
    """A search result for a fact, the way rag.search returns it."""
    c = next(c for c in latest_facts.chunks() if c["section"] == fact["topic"])
    return {"score": score, "doc": c["doc"], "file": None, "page": None, "section": c["section"], "text": c["text"],
            "latest": True, "fact_text": c["fact_text"], "updated": c["updated"]}


def main():
    start = time.time()
    tmp = Path(tempfile.mkdtemp())
    saved = (latest_facts.FACTS_FILE, notices.NOTICE_FILE, rag.rebuild, rag._unanswered_file)
    settings = dict(app.SETTINGS)
    try:
        latest_facts.use_file(tmp / "facts.json")
        notices.use_file(tmp / "notices.json")

        # 1. The store: clean text, today's date, plain messages for mistakes
        assert latest_facts.list_facts() == []
        principal = latest_facts.add_fact("  Principal ", "The principal of CBIT Kolar is Dr. Test Person.")
        assert principal["topic"] == "Principal" and principal["updated"] == date.today().isoformat()
        members = latest_facts.add_fact("Members", "CBIT Kolar has 950 students and 90 staff (55 teaching, 35 non-teaching).")
        holders = latest_facts.add_fact("Office holders", "Principal Dr. Test Person, Placement Officer Ms. Test Placement.")
        must_fail(lambda: latest_facts.add_fact("", "text"), "topic")
        must_fail(lambda: latest_facts.add_fact("Fees", "   "), "topic")
        must_fail(lambda: latest_facts.add_fact("principal", "again"), "already")
        must_fail(lambda: latest_facts.update_fact(members["id"], "Principal", "x"), "already")
        assert latest_facts.update_fact("no-such-id", "A", "B") is None
        assert latest_facts.nice_date("2026-12-04") == "4 Dec 2026" and latest_facts.nice_date("bad") == "date unknown"
        items = json.loads(latest_facts.FACTS_FILE.read_text(encoding="utf-8"))
        items.append({"id": "old", "topic": "Old fee", "text": "The old fee was 1 rupee.", "updated": "2020-01-01"})
        latest_facts.FACTS_FILE.write_text(json.dumps(items), encoding="utf-8")
        assert [f["topic"] for f in latest_facts.recent(7)] and "Old fee" not in [f["topic"] for f in latest_facts.recent(7)]
        assert latest_facts.list_facts()[-1]["topic"] == "Old fee"                # newest first
        assert latest_facts.delete_fact("old") and not latest_facts.delete_fact("old")

        # 2. Bella's search reads the facts as passages from "Latest update"
        chunks, docs = rag._load_all(settings)
        assert sum(1 for c in chunks if c.get("latest")) == 3, docs
        assert any(d.get("latest") and d["chunks"] == 3 for d in docs)

        # 3. Direct answers, word for word (no AI): the fact must cover the question
        old_page = {"score": 0.8, "doc": "CBIT Principal (web page)", "file": "x.md", "page": 1, "section": "",
                    "text": "CBIT Principal: Dr. Old Name, BE, M.Tech, PhD"}
        hits = [old_page, fact_hit(holders, 0.75), fact_hit(principal, 0.7), fact_hit(members, 0.6)]
        expect = {"Who is the current principal?": principal["text"], "Who is the head of the college?": principal["text"],
                  "Who is the boss here?": principal["text"], "How many members are there?": members["text"],
                  "How many teaching staff are there?": members["text"],
                  "Who is the placement officer?": holders["text"], "Who are the current office holders?": holders["text"]}
        for question, text in expect.items():
            out = ask._latest_fact_answer(question, hits, settings)
            assert out and out["answer"] == text and out["source"] == "latest", (question, out)
            assert out["citations"][0]["latest"] and "updated " in out["citations"][0]["label"], out
        # Asks more than the fact says, about a role whose holder changed: the fact + "ask the front office", never
        # the old page (the small AI put the new name next to the old principal's degrees)
        out = ask._latest_fact_answer("Who is the principal and what is his qualification?", hits, settings)
        assert out["answer"].startswith(principal["text"]) and "front office" in out["answer"], out
        for question in ("What are the library timings?", "What is the attendance rule?", "Who is the CSE HOD?"):
            assert ask._latest_fact_answer(question, hits, settings) is None, question
        assert ask._latest_fact_answer("Who is the principal?", [old_page], settings) is None   # no fact: normal way

        # 4. "Any new announcements?": today's notices + facts changed in the last 7 days
        notices.add_notice("Bus 2 leaves at 4:30 PM today")
        out = ask.answer("Are there any new announcements?", {}, settings)
        assert out["source"] == "latest" and "Staff notices today: Bus 2 leaves at 4:30 PM today." in out["answer"], out
        assert "Recently updated: " in out["answer"] and "Members (updated " in out["answer"], out
        assert ask._announcements_answer("What's new?")
        for question in ("Any update on the exam timetable?", "Is there any notice about the bus?", "What are the library timings?"):
            assert ask._announcements_answer(question) is None, question
        for f in latest_facts.list_facts():
            latest_facts.delete_fact(f["id"])
        notices.delete_notice(notices.list_notices()[0]["id"])
        assert ask._announcements_answer("Any updates?")["answer"].startswith("There are no new announcements right now")

        # 5. The Admin API: laptop only; every change re-reads Bella's search and forgets cached answers
        rebuilt = []
        rag.rebuild = lambda s, wait=False: rebuilt.append(wait)
        laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 1))
        phone = TestClient(app.app, base_url="http://localhost:8000", client=("192.168.1.55", 1))
        assert phone.get("/api/facts").status_code == 403
        assert phone.post("/api/facts", json={"topic": "Principal", "text": "Dr. Fake"}).status_code == 403
        assert latest_facts.list_facts() == []
        ask._answer_cache["x"] = (time.monotonic() + 60, {})
        res = laptop.post("/api/facts", json={"topic": "Principal", "text": "The principal is Dr. Test Person."})
        assert res.status_code == 200 and res.json()["facts"][0]["updated_label"] == latest_facts.nice_date(date.today().isoformat())
        assert rebuilt == [True] and not ask._answer_cache
        fact_id = res.json()["facts"][0]["id"]
        assert laptop.post("/api/facts", json={"topic": "principal", "text": "again"}).status_code == 400
        assert laptop.post("/api/facts", json={"topic": "", "text": "x"}).status_code == 400
        assert phone.put(f"/api/facts/{fact_id}", json={"topic": "Principal", "text": "Dr. Fake"}).status_code == 403
        assert phone.delete(f"/api/facts/{fact_id}").status_code == 403
        res = laptop.put(f"/api/facts/{fact_id}", json={"topic": "Principal", "text": "The principal is Dr. New Person."})
        assert res.status_code == 200 and res.json()["facts"][0]["text"] == "The principal is Dr. New Person."
        assert laptop.put("/api/facts/nope", json={"topic": "A", "text": "B"}).status_code == 404
        assert laptop.delete(f"/api/facts/{fact_id}").json() == {"facts": []}
        assert laptop.delete(f"/api/facts/{fact_id}").status_code == 404
        assert rebuilt == [True, True, True]
        page = laptop.get("/admin").text
        assert 'id="fact-form"' in page and "Latest facts" in page

        # 6. Questions Bella could not answer: the student is told it was passed on, the office types the answer
        #    (no document), it leaves the list, and Bella answers it word for word next time
        rag._unanswered_file = lambda s: tmp / "unanswered.json"
        out = ask._not_found_answer("Is there a swimming pool?", settings)
        assert out["answer"].endswith(ask.PASSED_ON) and "front office" in out["answer"] and rag.is_not_found(out["answer"])
        rag.log_unanswered(settings, "is there a  SWIMMING pool?")
        rag.log_unanswered(settings, "Can I bring my dog?")
        assert len(rag.list_unanswered(settings)) == 3
        must_fail(lambda: latest_facts.save_answer("Is there a swimming pool?", "  "), "answer")
        assert phone.post("/api/unanswered/answer", json={"question": "Can I bring my dog?", "answer": "Yes."}).status_code == 403
        res = laptop.post("/api/unanswered/answer",
                          json={"question": "Is there a swimming pool?", "answer": "No, the college has no swimming pool."})
        assert res.status_code == 200, res.text
        assert [q["question"] for q in res.json()["questions"]] == ["Can I bring my dog?"]     # both copies gone
        answer = res.json()["facts"][0]
        assert answer["kind"] == "answer" and answer["topic"] == "Is there a swimming pool?" and rebuilt[-1] is True
        assert laptop.post("/api/unanswered/answer", json={"question": "x", "answer": ""}).status_code == 400
        # Answering the same question again replaces the answer (no second copy)
        latest_facts.save_answer("IS THERE A SWIMMING POOL?", "No, there is no swimming pool on campus.")
        assert [f["text"] for f in latest_facts.list_facts()] == ["No, there is no swimming pool on campus."]
        assert latest_facts.recent(7) == []                     # an office answer is not an announcement
        pool = next(c for c in latest_facts.chunks())
        hit = {"score": 0.9, "doc": pool["doc"], "file": None, "page": None, "section": pool["section"],
               "text": pool["text"], "latest": True, "fact_text": pool["fact_text"], "updated": pool["updated"],
               "answer": pool["answer"]}
        out = ask._latest_fact_answer("Is there a swimming pool in the college?", [hit], settings)
        assert out["answer"] == "No, there is no swimming pool on campus." and out["source"] == "latest", out
        assert out["citations"][0]["label"].startswith("Answered by the office · updated "), out
        page = laptop.get("/admin").text
        assert "/api/unanswered/answer" in page and "Save answer" in page

        # 7. Today's notice and a latest fact about the same bus: both read out, today's first (no AI). Given both,
        #    the small AI answered "Bus 3 goes to Mulbagal at 4:30 PM today" when the notice said 5 PM today.
        bus3 = latest_facts.add_fact("Bus 3 route", "Bus 3 goes to Mulbagal at 4:30 PM.")
        notices.add_notice("Bus 3 leaves at 5 PM today only.")
        hits = [fact_hit(bus3, 0.8)]
        for question in ("When does bus 3 leave?", "Which bus goes to Mulbagal?", "What time does the Mulbagal bus leave?"):
            out = ask._today_notice_answer(question, hits)
            assert out and out["answer"] == ("Today's notice: Bus 3 leaves at 5 PM today only. "
                                             "Normally: Bus 3 goes to Mulbagal at 4:30 PM."), (question, out)
            assert out["citations"][0]["notice"] and out["citations"][1]["latest"], out
        # "normally" never gets a today-only notice; another bus is not this bus
        assert ask._today_notice_answer("When does bus 3 normally leave?", hits) is None
        assert ask._notices_for("When does bus 3 usually leave?") == []
        assert ask._today_notice_answer("When does bus 5 leave?", hits) is None
        assert ask._notices_for("When does bus 5 leave?") == [] and len(ask._notices_for("When does bus 3 leave?")) == 1
        assert ask._subjects("Bus 3 goes to Mulbagal at 4:30 PM, Room no. 101") == {"bus 3", "room 101"}
        notices.add_notice("Bus 5 is cancelled today.")
        assert "Bus 5" not in ask._today_notice_answer("When does bus 3 leave?", hits)["answer"]
        assert ask._notices_for("When does bus 5 leave?")[0]["text"] == "Bus 5 is cancelled today."
    finally:
        latest_facts.use_file(saved[0])
        notices.use_file(saved[1])
        rag.rebuild = saved[2]
        rag._unanswered_file = saved[3]
        ask.clear_answer_cache()
    print(f"LATEST_FACTS_TESTS_PASSED in {time.time() - start:.2f}s")


if __name__ == "__main__":
    main()
