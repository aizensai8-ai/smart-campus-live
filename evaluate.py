"""
evaluate.py - Bella's accuracy scoreboard.

Asks Bella every question in eval/questions.json through the real answer path (same AI, same documents,
same safety checks as a student would get) and scores it:
  - correct answers:    answerable question, and the expected facts are in the answer
  - correct citations:  answerable question, and a citation points at the right document and page
  - made-up answers:    out-of-scope question, but Bella answered instead of refusing (bad)
  - safe refusals:      out-of-scope question, and Bella said it could not find it (good)
Runs on the laptop only (admin page). Test questions are never added to the "unanswered" list.
Command line:  venv\\Scripts\\python.exe evaluate.py
"""

import json
import re
import threading
import time
from pathlib import Path

import ask
import rag

BASE_DIR = Path(__file__).resolve().parent
QUESTIONS_FILE = BASE_DIR / "eval" / "questions.json"
RESULT_FILE = BASE_DIR / "eval" / "last_result.json"

_lock = threading.Lock()
_state = {"running": False, "done": 0, "total": 0}


def load_questions():
    return json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))["questions"]


def _clean(text):
    return " " + re.sub(r"[^a-z0-9%]+", " ", (text or "").lower().replace("-", " ")) + " "


def _has_fact(answer_text, spellings):
    text = _clean(answer_text)
    for s in spellings:
        want = _clean(s).strip()
        if re.search(rf"(?<![0-9a-z]){re.escape(want)}(?![0-9a-z])", text):
            return True
    return False


def _refused(out):
    return bool(out.get("not_found")) or rag.is_not_found(out.get("answer", ""))


def _office_answer(out):
    """The office / staff typed this answer on the Admin page and Bella read it out word for word (no AI).
    An "out of scope" test question the office has since answered is not a made-up answer."""
    return out.get("source") == "latest" and any(c.get("latest") for c in out.get("citations", []))


def _citation_ok(cites, sources):
    for c in cites or []:
        for s in sources:
            if c.get("doc") == s["doc"] and (c.get("page") or None) == s.get("page"):
                return True
    return False


def score_one(q, out):
    cites = [c for c in out.get("citations", []) if c.get("doc")]
    row = {"id": q["id"], "kind": q["kind"], "question": q["question"], "expected": q["expected"],
           "answer": out.get("answer", ""), "ai": out.get("source", ""),
           "cited": [c.get("label", "") for c in cites]}
    refused = _refused(out)
    if q["kind"] == "answerable":
        row["refused"] = refused
        row["correct"] = (not refused) and all(_has_fact(row["answer"], f) for f in q["facts"])
        row["citation_ok"] = (not refused) and _citation_ok(cites, q["sources"])
        row["source_expected"] = ", ".join(
            f"{s['doc']}" + (f" p{s['page']}" if s.get("page") else "") for s in q["sources"])
    else:
        row["safe_refusal"] = refused
        row["office_answer"] = (not refused) and _office_answer(out)
        row["made_up"] = not refused and not row["office_answer"]
    return row


def summary(rows):
    answerable = [r for r in rows if r["kind"] == "answerable"]
    oos = [r for r in rows if r["kind"] == "out_of_scope"]
    return {
        "answerable": len(answerable),
        "out_of_scope": len(oos),
        "correct_answers": sum(r["correct"] for r in answerable),
        "correct_citations": sum(r["citation_ok"] for r in answerable),
        "missed_refusals": sum(r["refused"] for r in answerable),
        "made_up": sum(r["made_up"] for r in oos),
        "safe_refusals": sum(r["safe_refusal"] for r in oos),
        "office_answered": sum(r.get("office_answer", False) for r in oos),
    }


def _claim(total):
    with _lock:
        if _state["running"]:
            return False
        _state.update(running=True, done=0, total=total)
        return True


def run(settings, zones=None, claimed=False):
    """Runs the whole test (takes a minute or two with the local AI). Returns the saved result."""
    questions = load_questions()
    if not claimed and not _claim(len(questions)):
        return None
    started = time.time()
    rows = []
    try:
        rag.search("warm up", settings)            # builds the index only if it is missing (the server keeps it current)
        with rag.unanswered_log_paused():
            for q in questions:
                ask.clear_answer_cache()          # every question is answered fresh
                out = ask.answer(q["question"], zones or {}, settings)
                rows.append(score_one(q, out))
                with _lock:
                    _state["done"] += 1
        result = {
            "time": time.strftime("%d %b %Y, %I:%M %p"),
            "seconds": round(time.time() - started, 1),
            "mode": "Privacy mode (local AI)" if settings.get("privacy_mode", True) else "Online mode",
            "summary": summary(rows),
            "rows": rows,
        }
        RESULT_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result
    finally:
        ask.clear_answer_cache()
        with _lock:
            _state["running"] = False


def start_in_background(settings, zones=None):
    """Starts a run on its own thread; False if one is already running."""
    if not _claim(len(load_questions())):       # marked "running" before replying, so the page never sees a gap
        return False
    threading.Thread(target=run, args=(settings, zones, True), daemon=True).start()
    return True


def progress():
    with _lock:
        return dict(_state)


def last_result():
    try:
        return json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


if __name__ == "__main__":
    import app   # loads the same settings the server uses
    res = run(app.SETTINGS)
    s = res["summary"]
    for r in res["rows"]:
        mark = (("OK " if r["correct"] else "BAD") if r["kind"] == "answerable"
                else ("OK " if r["safe_refusal"] else "OFC" if r.get("office_answer") else "BAD"))
        print(f"{mark} #{r['id']:>2} {r['question'][:60]:<60} -> {r['answer'][:90]!r} | {r['cited']}")
    print(f"\n{res['time']}  ({res['mode']}, {res['seconds']} s)")
    print(f"Correct answers:   {s['correct_answers']}/{s['answerable']}")
    print(f"Correct citations: {s['correct_citations']}/{s['answerable']}")
    print(f"Made-up answers:   {s['made_up']}/{s['out_of_scope']}")
    print(f"Safe refusals:     {s['safe_refusals']}/{s['out_of_scope']}")
    if s.get("office_answered"):
        print(f"Office answers:    {s['office_answered']}/{s['out_of_scope']} (OFC: the office answered it since; read word for word)")
