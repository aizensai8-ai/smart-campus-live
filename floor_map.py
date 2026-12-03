"""floor_map.py - reads campus_map.json (the room list for the "Find a room" map) and checks it.

The file is the one place to fix a room name: the map, its search box and (later) Bella all read it.
A missing or broken file never breaks the page: load() returns None and the map is simply not shown.
"""

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SIDES = ("back", "left", "right", "front")
TYPES = {"lab", "class", "staff", "washroom", "special"}


def _clean_room(room):
    if not isinstance(room, dict):
        raise ValueError("a room must be a {...} entry")
    name = str(room.get("name", "")).strip()
    if not name or len(name) > 40:
        raise ValueError(f"room name missing or too long: {name!r}")
    kind = room.get("type", "special")
    if kind not in TYPES:
        raise ValueError(f"{name}: type must be one of {sorted(TYPES)}")
    size = room.get("size", 1)
    if not isinstance(size, (int, float)) or not 0.2 <= size <= 6:
        raise ValueError(f"{name}: size must be a number from 0.2 to 6")
    also = [str(a).strip().lower() for a in room.get("also", []) if str(a).strip()][:12]
    return {"name": name, "type": kind, "size": float(size), "also": also}


def check(data):
    """Return a cleaned copy of the map data, or raise ValueError saying what is wrong."""
    floors = data.get("floors")
    if not isinstance(floors, list) or not floors or len(floors) > 8:
        raise ValueError("'floors' must be a list of 1 to 8 floors")
    out_floors, ids = [], set()
    for floor in floors:
        fid = str(floor.get("id", "")).strip()
        if not fid or fid in ids:
            raise ValueError(f"floor id missing or repeated: {fid!r}")
        ids.add(fid)
        sides = {}
        for side in SIDES:
            rooms = floor.get(side, [])
            if not isinstance(rooms, list) or len(rooms) > 12:
                raise ValueError(f"floor {fid} {side}: must be a list of up to 12 rooms")
            sides[side] = [_clean_room(r) for r in rooms]
        if not sides["back"] or not sides["front"]:
            raise ValueError(f"floor {fid}: needs rooms on the back and front sides")
        out_floors.append({"id": fid, "name": str(floor.get("name", fid))[:30], **sides})
    stairs = []
    for s in data.get("stairs", []):
        if s.get("side") not in ("left", "right", "front"):
            raise ValueError(f"stairs {s.get('id')!r}: side must be left, right or front")
        at = s.get("at", 0.5)
        if not isinstance(at, (int, float)) or not 0 <= at <= 1:
            raise ValueError(f"stairs {s.get('id')!r}: 'at' must be from 0 to 1")
        on = [f for f in s.get("floors", []) if f in ids]
        stairs.append({"id": str(s.get("id", s["side"])), "name": str(s.get("name", "stairs"))[:40],
                       "side": s["side"], "at": float(at), "floors": on})
    return {"building": str(data.get("building", "Main block"))[:40],
            "entrance": str(data.get("entrance", "Main entrance"))[:80],
            "stairs": stairs, "floors": out_floors}


def load(settings):
    """The checked map for this theme, or None (no map file set, file missing, or file broken)."""
    name = settings.get("floor_map")
    if not name:
        return None
    path = BASE_DIR / Path(str(name)).name          # only a file next to app.py
    try:
        return check(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        print(f"[Floor map] {path.name} not found - the Find a room map is hidden")
    except (ValueError, json.JSONDecodeError, AttributeError, TypeError) as error:
        print(f"[Floor map] {path.name} has a mistake, map hidden: {error}")
    return None
