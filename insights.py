"""
insights.py - "Office insights" on /admin.

Groups the questions Bella could not answer into topics (fees, exams, hostel...) with counts, and suggests
which document the office should publish next to answer the most of them.
Simple keyword rules on this laptop: no AI, no internet, same result every time, easy to check by hand.
"""

import re
from collections import Counter

# (topic, keywords, document the office could publish to answer these questions)
TOPICS = [
    ("Fees & scholarships", ("fee", "fees", "scholarship", "scholarships", "payment", "pay", "refund", "concession",
                             "challan", "tuition", "installment"),
     "Fee structure and scholarship guide for 2026-27"),
    ("Exams & results", ("exam", "exams", "internal", "internals", "cie", "see exam", "result", "results", "marks",
                         "revaluation", "backlog", "hall ticket", "admit card", "grade", "cgpa", "sgpa", "makeup"),
     "Exam timetable, rules and results notice"),
    ("Admissions", ("admission", "admissions", "cet", "comedk", "cutoff", "cut off", "eligibility", "lateral",
                    "management quota", "apply", "seat", "seats"),
     "Admissions guide 2026-27 (seats, eligibility, how to apply)"),
    ("Hostel & food", ("hostel", "hostels", "room", "rooms", "warden", "mess", "food", "canteen", "lunch",
                       "menu", "dining", "breakfast", "dinner"),
     "Hostel and canteen handbook (rules, fees, menu, timings)"),
    ("Transport", ("bus", "buses", "route", "routes", "transport", "pickup", "van"),
     "Bus routes and timings sheet"),
    ("Placements & internships", ("placement", "placements", "company", "companies", "recruit", "recruiters",
                                  "package", "salary", "lpa", "internship", "internships", "job", "jobs"),
     "Placement report (companies, packages, eligibility)"),
    ("Library", ("library", "book", "books", "journal", "journals", "borrow", "e-library"),
     "Library rules and timings"),
    ("Timings & calendar", ("timing", "timings", "holiday", "holidays", "calendar", "vacation", "reopen",
                            "working day", "semester start", "office hours", "time table", "timetable"),
     "Academic calendar 2026-27 (holidays, semester dates, office hours)"),
    ("Campus facilities", ("wifi", "wi-fi", "internet", "gym", "sports", "ground", "pool", "swimming", "lab", "labs",
                           "parking", "atm", "medical", "clinic", "auditorium", "helipad", "xerox", "printer"),
     "Campus facilities list (what exists, where, timings)"),
    ("Staff & departments", ("principal", "hod", "professor", "faculty", "teacher", "teachers", "staff",
                             "department", "contact", "phone", "email", "dean"),
     "Staff directory with office contacts"),
    ("Certificates & forms", ("certificate", "bonafide", "tc", "transfer certificate", "id card", "marks card",
                              "migration", "form", "forms"),
     "Certificates and forms guide (how to apply, how long it takes)"),
]
OTHER = "Other / not about the college"


def _hits(question, keywords):
    low = " " + re.sub(r"[^a-z0-9 -]+", " ", (question or "").lower()) + " "
    return sum(1 for k in keywords if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", low))


def topic_of(question):
    best, best_hits = None, 0
    for topic, keywords, _doc in TOPICS:
        n = _hits(question, keywords)
        if n > best_hits:
            best, best_hits = topic, n
    return best or OTHER


def build(unanswered):
    """unanswered: [{"question", "time"}] newest first. Returns topics with counts, examples and a suggestion."""
    docs = {topic: doc for topic, _k, doc in TOPICS}
    groups = {}
    for item in unanswered:
        q = " ".join(str(item.get("question", "")).split())
        if not q:
            continue
        groups.setdefault(topic_of(q), []).append(q)
    topics = []
    for topic, questions in groups.items():
        counts = Counter(q.lower().rstrip("?. ") for q in questions)
        examples, seen = [], set()
        for q in questions:                      # newest first, each different question once
            key = q.lower().rstrip("?. ")
            if key not in seen:
                seen.add(key)
                examples.append({"question": q, "times": counts[key]})
        topics.append({"topic": topic, "count": len(questions), "different": len(seen),
                       "examples": examples[:4], "suggest": docs.get(topic)})
    topics.sort(key=lambda t: (t["topic"] == OTHER, -t["count"]))
    top = next((t for t in topics if t["suggest"]), None)
    return {
        "total": sum(t["count"] for t in topics),
        "topics": topics,
        "publish_next": {"document": top["suggest"], "topic": top["topic"], "answers": top["count"]} if top else None,
    }
