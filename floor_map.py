"""floor_map.py - reads campus_map.json (the room list for the "Find a room" map) and checks it.

The file is the one place to fix a room name: the map, its search box and (later) Bella all read it.
A missing or broken file never breaks the page: load() returns None and the map is simply not shown.
"""

import json
import re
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
    out = {"name": name, "type": kind, "size": float(size), "also": also}
    if room.get("say"):
        out["say"] = str(room["say"]).strip()[:60]     # how Bella says it: "The Principal's office"
    return out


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


# ---------- geometry: the same numbers as static/floormap.js, so Bella names the stairs the map draws ----------
X0, Y0, X1, Y1, T, GAP = 82, 40, 578, 372, 64, 14
CX0, CX1, CY0, CY1 = X0 + T + GAP, X1 - T - GAP, Y0 + T + GAP, Y1 - T - GAP
LOOP = 2 * ((CX1 - CX0) + (CY1 - CY0))


def _clamp(v, low, high):
    return max(low, min(high, v))


def _layout(floor):
    rooms = []
    for side in SIDES:
        rows = floor.get(side, [])
        total = sum(r["size"] for r in rows) or 1
        horizontal = side in ("back", "front")
        length, start = (X1 - X0, X0) if horizontal else (Y1 - Y0 - 2 * T, Y0 + T)
        pos = 0
        for r in rows:
            size = length * r["size"] / total
            box = {"back": (start + pos, Y0, size, T), "front": (start + pos, Y1 - T, size, T),
                   "left": (X0, start + pos, T, size), "right": (X1 - T, start + pos, T, size)}[side]
            rooms.append({**r, "side": side, "box": box})
            pos += size
    return rooms


def _door(room):
    x, y, w, h = room["box"]
    if room["side"] == "back":
        return (_clamp(x + w / 2, CX0, CX1), CY0)
    if room["side"] == "front":
        return (_clamp(x + w / 2, CX0, CX1), CY1)
    return (CX0 if room["side"] == "left" else CX1, _clamp(y + h / 2, CY0, CY1))


def _stair_point(stairs):
    if stairs["side"] in ("left", "right"):
        return (CX0 if stairs["side"] == "left" else CX1, _clamp(Y0 + stairs["at"] * (Y1 - Y0), CY0, CY1))
    return (_clamp(X0 + stairs["at"] * (X1 - X0), CX0, CX1), CY1)


def _entrance_point(ground):
    for r in _layout(ground):
        if r["side"] == "front" and re.search(r"lobby|entrance", r["name"] + " " + " ".join(r["also"]), re.I):
            x, _, w, _ = r["box"]
            return (_clamp(x + w / 2, CX0, CX1), CY1)
    return ((X0 + X1) / 2, CY1)


def _loop_pos(point):
    x, y = point
    w, h = CX1 - CX0, CY1 - CY0
    if abs(y - CY0) < 0.5:
        return x - CX0
    if abs(x - CX1) < 0.5:
        return w + (y - CY0)
    if abs(y - CY1) < 0.5:
        return w + h + (CX1 - x)
    return 2 * w + h + (CY1 - y)


def _walk(a, b):
    d = (_loop_pos(b) - _loop_pos(a)) % LOOP
    return min(d, LOOP - d)


def _best_stairs(data, floor, room):
    """The staircase with the shortest walk: main entrance -> stairs (ground floor) + stairs -> room door."""
    ground = data["floors"][0]
    start = _entrance_point(ground)
    best = None
    for s in data["stairs"]:
        if ground["id"] in s["floors"] and floor["id"] in s["floors"]:
            spot = _stair_point(s)
            cost = _walk(start, spot) + _walk(spot, _door(room))
            if best is None or cost < best[0] - 0.01:
                best = (cost, s)
    return best[1] if best else None


def _add_routes(data):
    """Each room above the ground floor gets "via": the stairs id, used by the map and by Bella alike.
    (Two rooms with one name on a floor, like the two-part Seminar hall, use the nearer part.)"""
    for floor in data["floors"][1:]:
        best = {}
        for room in _layout(floor):
            stairs = _best_stairs(data, floor, room)
            if stairs:
                spot = _stair_point(stairs)
                cost = _walk(spot, _door(room))
                if room["name"] not in best or cost < best[room["name"]][0]:
                    best[room["name"]] = (cost, stairs["id"])
        for side in SIDES:
            for r in floor[side]:
                if r["name"] in best:
                    r["via"] = best[r["name"]][1]
    return data


# ---------- Bella: "where is Lab 208?" ----------
WHERE_RE = re.compile(r"\b(where|wheres|which floor|what floor|how (?:do|can|to|should) (?:i |we )?(?:get|go|reach|find)"
                      r"|location|located|directions?|way to|take me|guide me|show me|find)\b", re.I)
# Words that may sit around a room name without changing which room is meant
_ROUND_WORDS = set("""where wheres is are the a an of in to at on which what floor floors how do does can could should i we
get go reach find location located direction directions way take guide show me please room rooms no number college campus
building block main this there s it its tell you near nearest exactly for girl girls ladies women female boy boys gents
men male""".split())
_SIDE_SAY = {"back": "on the back side, across the courtyard from the entrance",
             "front": "on the front side, where the entrance is",
             "left": "in the left wing (on your left as you walk in)",
             "right": "in the right wing (on your right as you walk in)"}
_KIND_PLURAL = {"washroom": "washrooms", "staff": "staff rooms", "class": "classrooms", "lab": "labs"}


def _tokens(text):
    """Lower-case words and numbers; spoken single digits are joined ("lab 2 0 8" -> lab, 208)."""
    out, digits_run = [], False
    for w in re.findall(r"[a-z]+|\d+", (text or "").lower()):
        single = w.isdigit() and len(w) == 1
        if single and digits_run:
            out[-1] += w
        else:
            out.append(w)
        digits_run = single or (digits_run and w.isdigit() and single)
    return out


def _run_at(words, part):
    """Index where `part` (a list of words) appears as a run inside `words`, or -1."""
    n = len(part)
    for i in range(len(words) - n + 1):
        if words[i:i + n] == part:
            return i
    return -1


def find(question, data):
    """The room a "where is ..." question asks about: {"room", "floor", "others"} or None.
    None when it is not a where-question, no room matches, or a one-word match leaves other words unexplained
    ("where is the placement office" is not our "Office")."""
    if not data or not WHERE_RE.search(question or ""):
        return None
    words = _tokens(question)
    numbers = [w for w in words if w.isdigit() and len(w) >= 3]
    hits = []
    for fi, floor in enumerate(data["floors"]):
        for side in SIDES:
            for room in floor[side]:
                best = 0
                for i, label in enumerate([room["name"]] + room["also"]):
                    part = _tokens(label)
                    at = _run_at(words, part)
                    if at < 0:
                        continue
                    left = [w for j, w in enumerate(words) if not at <= j < at + len(part) and w not in _ROUND_WORDS]
                    if len(part) == 1 and not part[0].isdigit() and left:
                        continue                 # "placement office", "exam hall": a different place
                    # longer match wins; its own name beats a nickname; fewer unexplained words wins a tie
                    best = max(best, len(part) + (0.5 if i == 0 else 0) - 0.1 * len(left))
                if not best and numbers and any(n in _tokens(room["name"]) for n in numbers):
                    best = 1                     # "room no 305" -> Class 305
                if best:
                    hits.append((best, fi, side, room))
    if not hits:
        return None
    for group, gender in (({"girl", "girls", "ladies", "women", "female"}, "girls"),
                          ({"boy", "boys", "gents", "men", "male"}, "boys")):
        if group & set(words):
            hits = [h for h in hits if gender in h[3]["name"].lower()] or hits
    top = max(h[0] for h in hits)
    ranked = sorted([h for h in hits if h[0] == top], key=lambda h: h[1])
    _, fi, side, room = ranked[0]
    others = []
    for _, ofi, _, r in ranked[1:]:
        name = data["floors"][ofi]["name"].lower()
        if ofi != fi and name not in others:
            others.append(name)
    return {"room": {**room, "side": side}, "floor": fi, "others": others}


def answer_text(found, data):
    """One clear spoken-style answer, e.g. "Lab 208 is on the 2nd floor of the Main block, on the front side ..."."""
    room, fi = found["room"], found["floor"]
    floor_name = data["floors"][fi]["name"].lower()
    say = room.get("say") or (room["name"] if re.search(r"\d", room["name"]) else "The " + room["name"])
    text = f"{say} is on the {floor_name} of the {data['building']}, {_SIDE_SAY[room['side']]}."
    stairs = next((s for s in data["stairs"] if s["id"] == room.get("via")), None) if fi else None
    if fi == 0:
        text += " From the main entrance (the Lobby), follow the corridor."
    elif stairs:
        text += f" From the main entrance, take the {stairs['name']} up to the {floor_name}."
    if found["others"]:
        floors = found["others"]
        listed = floors[0] if len(floors) == 1 else ", ".join(floors[:-1]) + " and " + floors[-1]
        kind = _KIND_PLURAL.get(room["type"])
        text += f" There are also {kind} on the {listed}." if kind else f" There is one on the {listed} too."
    return text


def load(settings):
    """The checked map for this theme, or None (no map file set, file missing, or file broken)."""
    name = settings.get("floor_map")
    if not name:
        return None
    path = BASE_DIR / Path(str(name)).name          # only a file next to app.py
    try:
        return _add_routes(check(json.loads(path.read_text(encoding="utf-8"))))
    except FileNotFoundError:
        print(f"[Floor map] {path.name} not found - the Find a room map is hidden")
    except (ValueError, json.JSONDecodeError, AttributeError, TypeError) as error:
        print(f"[Floor map] {path.name} has a mistake, map hidden: {error}")
    return None
