"""
planner.py - plain-Python "Plan My Visit" optimizer (no external libraries).

Given a list of campus or hospital places in the order the visitor asked for,
this module:
  1. Checks open hours and skips places that are currently closed.
  2. Estimates queue wait time:
       - current hour: live camera people count x minutes_per_person
       - later hours:  history's usual count for that arrival hour x minutes_per_person
  3. Tries every permutation (up to 6 stops) that satisfies order rules
     (such as Pharmacy after OPD consultation).
  4. Sums walking + waiting + service minutes and picks the fastest valid route
     (keeping the visitor's stated order on exact ties).
"""

import datetime
import itertools

import history

MAX_STOPS = 6
MAX_DOOR_WAIT_MINUTES = 15


def fmt_num(val):
    """Formats whole floats cleanly (e.g. 5.0 -> '5', 1.5 -> '1.5')."""
    num = round(float(val), 1)
    return str(int(round(num))) if abs(num - round(num)) < 1e-6 else str(num)


def all_places(settings):
    """Returns ordered {place_id: config} combining live camera zones and extra visit_places."""
    places = {}
    for z in settings.get("zones", []):
        item = dict(z)
        item["has_camera"] = True
        places[item["id"]] = item
    for p in settings.get("visit_places", []):
        pid = p.get("id")
        if pid and pid not in places:
            item = dict(p)
            item["has_camera"] = False
            places[pid] = item
    return places


def _parse_hhmm(text):
    hour_s, min_s = text.strip().split(":")
    return int(hour_s) * 60 + int(min_s)


def parse_open_windows(open_hours):
    """Parses '08:45-17:00' or '09:00-13:00, 16:00-18:00' or '24/7' into [(start_min, end_min)]."""
    if not open_hours:
        return [(0, 24 * 60)]
    low = str(open_hours).strip().lower()
    if low in ("24/7", "always", "00:00-24:00"):
        return [(0, 24 * 60)]
    windows = []
    for part in str(open_hours).split(","):
        part = part.strip()
        if "-" not in part:
            continue
        start_s, end_s = part.split("-", 1)
        start_m, end_m = _parse_hhmm(start_s), _parse_hhmm(end_s)
        if end_m > start_m:
            windows.append((start_m, end_m))
    return windows or [(0, 24 * 60)]


def _door_wait_at(minute_of_day, open_hours):
    """Returns minutes to wait until open (0 if currently open, or None if closed for now)."""
    windows = parse_open_windows(open_hours)
    for start_m, end_m in windows:
        if start_m <= minute_of_day < end_m:
            return 0
    for start_m, end_m in sorted(windows):
        if start_m > minute_of_day and (start_m - minute_of_day) <= MAX_DOOR_WAIT_MINUTES:
            return start_m - minute_of_day
    return None


def _walk_between(from_id, to_id, places):
    """Walk minutes between two places (0 for the first stop from entrance)."""
    if not from_id or from_id == to_id:
        return 0.0
    from_walk = places.get(from_id, {}).get("walk_minutes")
    to_walk = places.get(to_id, {}).get("walk_minutes")
    if isinstance(from_walk, dict):
        if to_id in from_walk:
            return float(from_walk[to_id])
        if "_default" in from_walk:
            return float(from_walk["_default"])
    if isinstance(to_walk, dict):
        if from_id in to_walk:
            return float(to_walk[from_id])
        if "_default" in to_walk:
            return float(to_walk["_default"])
    if isinstance(from_walk, (int, float)):
        return float(from_walk)
    if isinstance(to_walk, (int, float)):
        return float(to_walk)
    return 0.0


def _estimate_wait(place, start_dt, arrival_dt, live_status, history_fn):
    """Returns (wait_minutes, count_used, wait_source) for a stop at arrival_dt."""
    mpp = float(place.get("minutes_per_person", 0.0))
    if not place.get("has_camera"):
        return round(float(place.get("default_wait_minutes", 0.0)), 1), None, "typical"

    online = bool(live_status and live_status.get("online"))
    live_count = int(live_status.get("count", 0)) if online else None
    spot_mode = bool(live_status and live_status.get("spot_mode"))
    if spot_mode and arrival_dt.hour == start_dt.hour and online:
        return (round(mpp, 1) if live_count > 0 else 0.0), live_count, "live"

    is_later_hour = arrival_dt.hour != start_dt.hour
    if is_later_hour and history_fn is not None:
        hist_count = history_fn(place["id"], arrival_dt.hour)
        if hist_count is not None:
            return round(float(hist_count) * mpp, 1), round(float(hist_count), 1), "history"

    if online and live_count is not None:
        src = "live_fallback" if is_later_hour else "live"
        return round(live_count * mpp, 1), live_count, src

    if history_fn is not None:
        hist_count = history_fn(place["id"], arrival_dt.hour)
        if hist_count is not None:
            return round(float(hist_count) * mpp, 1), round(float(hist_count), 1), "history"

    return round(float(place.get("default_wait_minutes", 0.0)), 1), None, "estimated"


def _violates_rules(order, places):
    """Checks 'after' prerequisite rules among places present in this order."""
    pos = {pid: idx for idx, pid in enumerate(order)}
    for pid in order:
        for req_id in places.get(pid, {}).get("after", []):
            if req_id in pos and pos[req_id] > pos[pid]:
                return True
    return False


def _simulate_order(order, places, live_by_id, start_dt, history_fn, enforce_open=True):
    """Simulates walking + waiting + service minutes for a candidate order. Returns dict or None."""
    elapsed = 0.0
    prev_id = None
    timeline = []
    start_min = start_dt.hour * 60 + start_dt.minute + start_dt.second / 60.0

    for step_idx, pid in enumerate(order, start=1):
        place = places[pid]
        walk = _walk_between(prev_id, pid, places)
        arrive_dt = start_dt + datetime.timedelta(minutes=elapsed + walk)
        arrive_min = int((start_min + elapsed + walk) % (24 * 60))

        door_wait = _door_wait_at(arrive_min, place.get("open_hours"))
        if door_wait is None:
            if enforce_open:
                return None
            door_wait = 0
        if door_wait > 0:
            arrive_dt = arrive_dt + datetime.timedelta(minutes=door_wait)

        live_status = live_by_id.get(pid)
        wait_min, count_used, wait_source = _estimate_wait(place, start_dt, arrive_dt, live_status, history_fn)
        mpp = round(float(place.get("minutes_per_person", 0.0)), 2)
        why_line = (
            f"{fmt_num(count_used)} people \u00d7 {fmt_num(mpp)} min = {fmt_num(wait_min)} min"
            if count_used is not None and mpp > 0 else ""
        )
        total_wait = round(wait_min + door_wait, 1)
        service_min = round(float(place.get("service_minutes", 5.0)), 1)
        stop_total = round(walk + total_wait + service_min, 1)
        depart_dt = arrive_dt + datetime.timedelta(minutes=wait_min + service_min)
        elapsed += stop_total
        prev_id = pid

        timeline.append({
            "step": step_idx,
            "id": pid,
            "name": place.get("name", pid),
            "has_camera": bool(place.get("has_camera")),
            "open_hours": place.get("open_hours", "Open"),
            "arrive_time": arrive_dt.strftime("%I:%M %p").lstrip("0"),
            "depart_time": depart_dt.strftime("%I:%M %p").lstrip("0"),
            "walk_minutes": round(walk, 1),
            "wait_minutes": total_wait,
            "minutes_per_person": mpp,
            "service_minutes": service_min,
            "total_stop_minutes": stop_total,
            "count_used": count_used,
            "wait_source": wait_source,
            "why_line": why_line,
            "triggered_replan": False,
            "percent": int(live_status.get("percent", 0)) if live_status else None,
            "level": live_status.get("level") if live_status else "open",
            "online": bool(live_status.get("online")) if live_status else True,
            "capacity": int(live_status.get("capacity", 0)) if live_status else None,
        })

    return {"order": list(order), "total_minutes": round(elapsed, 1), "stops": timeline}


def _collect_rule_notes(order, places):
    notes = []
    order_set = set(order)
    for pid in order:
        pname = places[pid].get("name", pid)
        for req_id in places[pid].get("after", []):
            if req_id in order_set:
                rname = places[req_id].get("name", req_id)
                notes.append(f"{pname} goes after {rname}.")
    return notes


def _format_summary(stops, skipped_closed, minutes_saved, rule_notes, total_minutes):
    if not stops:
        if skipped_closed:
            closed_names = ", ".join(s["name"] for s in skipped_closed)
            return f"Those places are closed right now ({closed_names}). Please try again during open hours."
        return "Tell me at least one place you want to visit and I will plan the best order."

    route = " -> ".join(s["name"] for s in stops)
    first = stops[0]
    parts = [f"Best order: {route} (~{int(round(total_minutes))} min total)."]
    if minutes_saved >= 1:
        parts.append(f"Saves about {int(round(minutes_saved))} min vs your original order.")
    elif len(stops) > 1:
        parts.append(f"Start with {first['name']} (~{int(round(first['wait_minutes']))} min wait).")
    if rule_notes:
        parts.append(rule_notes[0])
    if skipped_closed:
        closed_txt = ", ".join(f"{c['name']} ({c['open_hours']})" for c in skipped_closed)
        parts.append(f"Skipped closed: {closed_txt}.")
    return " ".join(parts)


def _rank_key(sim, perm, open_ids):
    """Shortest total time first; on ties, smaller first-stop wait, then visitor's stated order."""
    first_wait = sim["stops"][0]["wait_minutes"] if sim["stops"] else 0.0
    is_not_requested = 0 if list(perm) == open_ids else 1
    return (round(sim["total_minutes"], 4), round(first_wait, 4), is_not_requested, tuple(perm))


def _mark_replan_triggers(stops, open_ids, reordered, trigger_zones):
    """Flags stops that triggered a re-plan so templates/UI show the exact wait math."""
    trigger_set = set(trigger_zones or ())
    for stop in stops:
        if stop["id"] in trigger_set and stop.get("why_line"):
            stop["triggered_replan"] = True
    if any(s.get("triggered_replan") for s in stops) or not reordered:
        return

    orig_pos = {pid: idx for idx, pid in enumerate(open_ids)}
    displaced = [
        (idx, s) for idx, s in enumerate(stops)
        if idx > orig_pos.get(s["id"], idx) and s.get("why_line") and s.get("wait_minutes", 0) > 0
    ]
    if displaced:
        displaced.sort(key=lambda item: (-item[1]["wait_minutes"], item[0]))
        displaced[0][1]["triggered_replan"] = True
        return

    moved = [
        (idx, s) for idx, s in enumerate(stops)
        if idx != orig_pos.get(s["id"], idx) and s.get("why_line") and s.get("wait_minutes", 0) > 0
    ]
    if moved:
        moved.sort(key=lambda item: (-item[1]["wait_minutes"], item[0]))
        moved[0][1]["triggered_replan"] = True


def plan_visit(place_ids, zones, settings, now=None, history_fn=None, trigger_zones=None):
    """Computes the fastest valid visit plan for up to 6 places."""
    places = all_places(settings)
    if history_fn is None:
        history_fn = history.usual_count_for_hour
    start_dt = now if now is not None else datetime.datetime.now()
    live_by_id = {zid: z.status() for zid, z in (zones or {}).items()}

    # Preserve requested order and deduplicate
    requested_ids = []
    for pid in place_ids or []:
        if pid in places and pid not in requested_ids:
            requested_ids.append(pid)

    capped_note = None
    if len(requested_ids) > MAX_STOPS:
        requested_ids = requested_ids[:MAX_STOPS]
        capped_note = f"Planned the first {MAX_STOPS} places."

    start_min = start_dt.hour * 60 + start_dt.minute
    open_ids = []
    skipped_closed = []
    for pid in requested_ids:
        place = places[pid]
        if _door_wait_at(start_min, place.get("open_hours")) is None:
            skipped_closed.append({
                "id": pid,
                "name": place.get("name", pid),
                "open_hours": place.get("open_hours", ""),
                "reason": f"Closed right now (open {place.get('open_hours', '')})",
            })
        else:
            open_ids.append(pid)

    rule_notes = _collect_rule_notes(open_ids, places)
    if capped_note:
        rule_notes.append(capped_note)

    candidates = []
    if open_ids:
        for perm in itertools.permutations(open_ids):
            if _violates_rules(perm, places):
                continue
            sim = _simulate_order(perm, places, live_by_id, start_dt, history_fn, enforce_open=True)
            if sim is None:
                continue
            candidates.append((_rank_key(sim, perm, open_ids), sim))

        if not candidates:
            # Fallback if a mid-visit closing prevents one strict schedule
            for perm in itertools.permutations(open_ids):
                if _violates_rules(perm, places):
                    continue
                sim = _simulate_order(perm, places, live_by_id, start_dt, history_fn, enforce_open=False)
                candidates.append((_rank_key(sim, perm, open_ids), sim))

    best = min(candidates, key=lambda item: item[0])[1] if candidates else None

    if best and open_ids:
        baseline = _simulate_order(open_ids, places, live_by_id, start_dt, history_fn, enforce_open=False)
        requested_minutes = baseline["total_minutes"]
        raw_saved = requested_minutes - best["total_minutes"]
        minutes_saved = round(max(0.0, raw_saved), 1)
        stops = best["stops"]
        reordered = best["order"] != open_ids
        _mark_replan_triggers(stops, open_ids, reordered, trigger_zones)
        # Badge suggestion: highlight Step 1 as Best first stop right now when it isn't packed
        if stops and stops[0].get("level") != "high":
            stops[0]["best_first"] = True
            stops[0]["badge"] = "Best first stop right now"
        summary_text = _format_summary(stops, skipped_closed, minutes_saved, rule_notes, best["total_minutes"])
        return {
            "ok": True,
            "requested_ids": requested_ids,
            "open_ids": open_ids,
            "order": best["order"],
            "stops": stops,
            "skipped_closed": skipped_closed,
            "rule_notes": rule_notes,
            "total_minutes": best["total_minutes"],
            "requested_minutes": requested_minutes,
            "minutes_saved": minutes_saved,
            "reordered": reordered,
            "summary_text": summary_text,
            "available_places": [
                {"id": p["id"], "name": p.get("name", p["id"]), "open_hours": p.get("open_hours", ""), "has_camera": p["has_camera"]}
                for p in places.values()
            ],
        }

    return {
        "ok": False,
        "requested_ids": requested_ids,
        "open_ids": open_ids,
        "order": [],
        "stops": [],
        "skipped_closed": skipped_closed,
        "rule_notes": rule_notes,
        "total_minutes": 0.0,
        "requested_minutes": 0.0,
        "minutes_saved": 0.0,
        "reordered": False,
        "summary_text": _format_summary([], skipped_closed, 0.0, rule_notes, 0.0),
        "available_places": [
            {"id": p["id"], "name": p.get("name", p["id"]), "open_hours": p.get("open_hours", ""), "has_camera": p["has_camera"]}
            for p in places.values()
        ],
    }
