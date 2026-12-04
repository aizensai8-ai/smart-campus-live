"""
latest_facts.py - the newest facts about the college, typed in by staff on the laptop's Admin page.

Documents get old (a 2024 report still names last year's office holders and student count). A latest fact
("Principal" -> "The principal is Dr. ...") is short, has the date it was last changed, and always wins
over the older documents: Bella answers with it word for word and cites "Latest update · updated <date>".
One file per theme (latest_facts_campus.json), so Campus and Hospital never mix. No personal data:
only what staff choose to publish to every visitor.
"""

import json
import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FACTS_FILE = BASE_DIR / "latest_facts_campus.json"
MAX_FACTS = 100
TOPIC_CHARS = 200                   # a topic, or a student's whole question (office answers)
TEXT_CHARS = 400
DOC_NAME = "Latest update"          # the name Bella's search and citations use for these facts
_lock = threading.Lock()


def use_file(path):
    """Each theme (campus, hospital...) keeps its own facts file."""
    global FACTS_FILE
    FACTS_FILE = Path(path)


def _read_all():
    if not FACTS_FILE.exists():
        return []
    try:
        data = json.loads(FACTS_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(data, list):
        return []
    return [f for f in data if isinstance(f, dict) and f.get("id") and f.get("topic") and f.get("text")]


def _write_all(items):
    temp = FACTS_FILE.with_name(FACTS_FILE.name + ".tmp")       # a crash mid-save never leaves half a file
    temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, FACTS_FILE)


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _check(topic, text):
    topic, text = _clean(topic, TOPIC_CHARS), _clean(text, TEXT_CHARS)
    if not topic or not text:
        raise ValueError("Type both a topic and the fact.")
    return topic, text


def list_facts():
    """All facts, the most recently updated first."""
    with _lock:
        items = _read_all()
    return sorted(items, key=lambda f: (f.get("updated", ""), f["id"]), reverse=True)


def get_fact(fact_id):
    return next((f for f in list_facts() if f["id"] == fact_id), None)


def find_topic(topic):
    """The fact or office answer with this topic / question (any capitals), or None."""
    key = _clean(topic, TOPIC_CHARS).lower()
    return next((f for f in list_facts() if f["topic"].lower() == key), None)


def add_fact(topic, text, area=""):
    """`area`: who is in charge of this fact ("Bus routes", "CSE department"); "" = only the Admin."""
    topic, text = _check(topic, text)
    with _lock:
        items = _read_all()
        if len(items) >= MAX_FACTS:
            raise ValueError(f"There are already {MAX_FACTS} facts. Remove an old one first.")
        if any(f["topic"].lower() == topic.lower() for f in items):
            raise ValueError(f'There is already a fact called "{topic}". Edit that one instead.')
        item = {"id": str(time.time_ns()), "topic": topic, "text": text, "area": area or "",
                "updated": date.today().isoformat()}
        items.append(item)
        _write_all(items)
    return item


def update_fact(fact_id, topic, text, area=None):
    topic, text = _check(topic, text)
    with _lock:
        items = _read_all()
        if any(f["topic"].lower() == topic.lower() and f["id"] != fact_id for f in items):
            raise ValueError(f'There is already a fact called "{topic}".')
        for item in items:
            if item["id"] == fact_id:
                item.update(topic=topic, text=text, updated=date.today().isoformat())
                if area is not None:
                    item["area"] = area
                _write_all(items)
                return item
    return None


def delete_fact(fact_id):
    with _lock:
        items = _read_all()
        kept = [f for f in items if f["id"] != fact_id]
        if len(kept) == len(items):
            return False
        _write_all(kept)
    return True


def nice_date(iso):
    """'2026-12-04' -> '4 Dec 2026' (shown to students and staff)."""
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return "date unknown"
    return f"{d.day} {d.strftime('%b %Y')}"


def save_answer(question, text, area=""):
    """The office answers a question Bella could not: stored as a fact whose topic is the student's question, so
    Bella's search finds it for the same question and for the same question in other words. Answering the same
    question again replaces the old answer."""
    question, text = _clean(question, TOPIC_CHARS), _clean(text, TEXT_CHARS)
    if not question or not text:
        raise ValueError("Type the answer first.")
    with _lock:
        items = _read_all()
        for item in items:
            if item["topic"].lower() == question.lower():
                item.update(text=text, kind="answer", area=area or item.get("area", ""),
                            updated=date.today().isoformat())
                _write_all(items)
                return item
        if len(items) >= MAX_FACTS:
            raise ValueError(f"There are already {MAX_FACTS} facts and answers. Remove an old one first.")
        item = {"id": str(time.time_ns()), "topic": question, "text": text, "kind": "answer", "area": area or "",
                "updated": date.today().isoformat()}
        items.append(item)
        _write_all(items)
    return item


def cite_label(topic, updated, answer=False):
    """The source chip under Bella's answer."""
    if answer:
        return f"Answered by the office · updated {nice_date(updated)}"
    return f"Latest update · {topic} · updated {nice_date(updated)}"


def recent(days=7):
    """Facts changed in the last `days` days (for "any new announcements?"). Office answers to single student
    questions are not announcements."""
    since = (date.today() - timedelta(days=days)).isoformat()
    return [f for f in list_facts() if f.get("updated", "") >= since and f.get("kind") != "answer"]


def chunks():
    """The facts as search passages: one passage per fact, marked so Bella knows they are the newest."""
    return [{"doc": DOC_NAME, "file": None, "page": None, "section": f["topic"],
             "text": f"{f['topic']}: {f['text']}", "latest": True, "fact_text": f["text"],
             "updated": f.get("updated", ""), "answer": f.get("kind") == "answer"} for f in list_facts()]
