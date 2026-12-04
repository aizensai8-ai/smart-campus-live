"""
feedback.py - the thumbs up / thumbs down under each of Bella's answers.

Stores COUNTS ONLY: how many thumbs up and down, split into "answered" and "could not find" replies.
No question text, no answer text, no IP address, no device id, no time of each vote - nothing about a person.
One small JSON file per theme (feedback_campus.json), kept on this laptop.
"""

import json
import os
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VOTES = ("up", "down")
KINDS = ("answered", "refused")
_lock = threading.Lock()


def _file(settings):
    theme = Path(settings.get("documents_dir", "documents/campus")).name or "campus"
    return BASE_DIR / f"feedback_{theme}.json"


def _empty():
    return {"answered": {"up": 0, "down": 0}, "refused": {"up": 0, "down": 0}, "since": time.strftime("%d %b %Y")}


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if all(isinstance(data.get(k), dict) for k in KINDS):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return _empty()


def record(settings, vote, kind):
    if vote not in VOTES or kind not in KINDS:
        raise ValueError("vote must be up/down and kind answered/refused")
    path = _file(settings)
    with _lock:
        data = _read(path)
        data[kind][vote] = int(data[kind].get(vote, 0)) + 1
        try:
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(temp, path)
        except OSError:
            pass
    return totals(settings)


def totals(settings):
    with _lock:
        data = _read(_file(settings))
    up = sum(int(data[k].get("up", 0)) for k in KINDS)
    down = sum(int(data[k].get("down", 0)) for k in KINDS)
    return {"up": up, "down": down, "total": up + down,
            "helpful_percent": round(100 * up / (up + down)) if up + down else None,
            "answered": data["answered"], "refused": data["refused"], "since": data.get("since", "")}


def clear(settings):
    path = _file(settings)
    with _lock:
        if path.exists():
            path.unlink()
    return totals(settings)
