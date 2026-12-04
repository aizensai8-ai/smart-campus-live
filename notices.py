"""
notices.py - live staff notices for Smart Campus Live / Smart Hospital Live.

Stores short, anonymous updates posted by staff on the main laptop (e.g., bus timing
changes, exam schedules, events, or OPD updates) in a per-theme JSON file so Campus
and Hospital notices never mix. Zero personal data is stored.

Notices about one day end by themselves: "Bus 3 leaves at 5 PM today only" disappears after the day it was
posted (before, Bella still read it out as "today" the next morning), and a "tomorrow" notice after the next day.
The posting day comes from the notice id (the moment it was posted), so notices saved before this change end too.
"""

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
NOTICE_FILE = BASE_DIR / "notices_campus.json"
MAX_NOTICES = 10
_lock = threading.Lock()
SAME_DAY = re.compile(r"\b(today|tonight|this (morning|afternoon|evening))\b", re.I)
NEXT_DAY = re.compile(r"\btomorrow\b", re.I)


def use_file(path):
    """Each theme (campus, hospital...) keeps its own notices file."""
    global NOTICE_FILE
    NOTICE_FILE = Path(path)


def _read_all():
    if not NOTICE_FILE.exists():
        return []
    try:
        data = json.loads(NOTICE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_all(items):
    temp = NOTICE_FILE.with_name(NOTICE_FILE.name + ".tmp")     # a crash mid-write never leaves half a file
    temp.write_text(json.dumps(items[:MAX_NOTICES], indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, NOTICE_FILE)


def posted_day(item):
    try:
        return datetime.fromtimestamp(int(item.get("id", "")) / 1e9).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def is_expired(item, today=None):
    """A "today / tonight / this morning" notice ends after its day; a "tomorrow" notice after the next day."""
    posted = posted_day(item)
    if posted is None:
        return False
    today = today or date.today()
    text = item.get("text", "")
    if NEXT_DAY.search(text):
        return today > posted + timedelta(days=1)
    if SAME_DAY.search(text):
        return today > posted
    return False


def list_notices():
    with _lock:
        return [item for item in _read_all() if not is_expired(item)]


def add_notice(text, by=""):
    """`by`: the staff account that posted it (only that person or the Admin may remove it); "" = no logins yet."""
    clean = " ".join((text or "").split())[:200]
    if not clean:
        return None
    item = {
        "id": str(time.time_ns()),
        "text": clean,
        "time": time.strftime("%I:%M %p").lstrip("0"),
    }
    if by:
        item["by"] = by
    with _lock:
        items = [old for old in _read_all() if not is_expired(old)]    # ended notices leave the file too
        items.insert(0, item)
        _write_all(items)
    return item


def get_notice(notice_id):
    return next((n for n in list_notices() if n.get("id") == notice_id), None)


def delete_notice(notice_id):
    with _lock:
        items = _read_all()
        kept = [item for item in items if item.get("id") != notice_id]
        if len(kept) == len(items):
            return False
        _write_all(kept)
    return True


def prompt_text():
    """Formats active notices for Bella's prompt (without post timestamps so small models don't confuse them with event times)."""
    items = list_notices()
    if not items:
        return "(none posted today)"
    return "\n".join(f"- {item.get('text', '')}" for item in items)
