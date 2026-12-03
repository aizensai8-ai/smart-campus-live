"""
notices.py - live staff notices for Smart Campus Live / Smart Hospital Live.

Stores short, anonymous updates posted by staff on the main laptop (e.g., bus timing
changes, exam schedules, events, or OPD updates) in a per-theme JSON file so Campus
and Hospital notices never mix. Zero personal data is stored.
"""

import json
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
NOTICE_FILE = BASE_DIR / "notices_campus.json"
MAX_NOTICES = 10
_lock = threading.Lock()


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
    NOTICE_FILE.write_text(json.dumps(items[:MAX_NOTICES], indent=2, ensure_ascii=False), encoding="utf-8")


def list_notices():
    with _lock:
        return list(_read_all())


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
        items = _read_all()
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
