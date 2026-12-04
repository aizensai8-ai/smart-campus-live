"""
history.py - the "memory" of Smart Campus Live.

Every few seconds it notes how many people each place has. Once a minute it saves the
average for that minute into a small database file (crowd_history.db).
Only numbers are saved - never pictures or video.

From that history it can tell:
  - how the crowd changed over the last few hours (for the small chart on each card)
  - the hour a place is usually quietest and busiest ("best time to go")
"""

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

DB_FILE = Path(__file__).resolve().parent / "crowd_history.db"


def use_file(path):
    """Each theme (campus, hospital...) keeps its own history file, so numbers never mix."""
    global DB_FILE
    DB_FILE = Path(path)


def _connect():
    db = sqlite3.connect(DB_FILE, timeout=5)
    db.execute("PRAGMA journal_mode=WAL")       # Lets the website read while new numbers are being saved
    return db


def setup():
    """Creates the table the first time (safe to run every start)."""
    with closing(_connect()) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS counts (
                zone_id  TEXT    NOT NULL,   -- which place, e.g. "library"
                ts       INTEGER NOT NULL,   -- when (seconds since 1970)
                count    REAL    NOT NULL,   -- average people during that minute
                capacity INTEGER NOT NULL    -- how many people the place holds
            )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_zone_time ON counts (zone_id, ts)")


class Recorder(threading.Thread):
    """Background helper: samples every place every few seconds, saves one average per minute."""

    def __init__(self, zones, save_every_seconds=60, sample_every_seconds=5):
        super().__init__(daemon=True)
        self.zones = zones
        self.save_every = save_every_seconds
        self.sample_every = sample_every_seconds
        self.running = True

    def run(self):
        setup()
        samples = {}                                # place id -> list of counts this minute
        capacities = {}
        last_save = time.time()
        while self.running:
            time.sleep(self.sample_every)
            for zone in list(self.zones.values()):
                status = zone.status()
                if status["online"]:                # Offline cameras are skipped, not saved as 0
                    samples.setdefault(status["id"], []).append(status["count"])
                    capacities[status["id"]] = status["capacity"]

            if time.time() - last_save >= self.save_every:
                now = int(time.time())
                rows = [(zone_id, now, round(sum(counts) / len(counts), 2), capacities[zone_id])
                        for zone_id, counts in samples.items() if counts]
                if rows:
                    try:
                        with closing(_connect()) as db, db:
                            db.executemany("INSERT INTO counts VALUES (?, ?, ?, ?)", rows)
                    except sqlite3.Error as error:  # one failed save must not stop the history for good
                        print(f"[History] Could not save this minute ({type(error).__name__}); trying again next minute")
                samples = {}
                last_save = time.time()

    def stop(self):
        self.running = False


def _hour_label(hour):
    """13 -> '1 PM', 0 -> '12 AM'"""
    suffix = "AM" if hour < 12 else "PM"
    return f"{hour % 12 or 12} {suffix}"


def summary(zone_id, capacity, hours=3.0):
    """Recent numbers for the chart, plus the usual quietest and busiest hour (last 7 days)."""
    now = int(time.time())
    with closing(_connect()) as db:
        points = db.execute(
            "SELECT ts, count FROM counts WHERE zone_id = ? AND ts >= ? ORDER BY ts",
            (zone_id, now - int(hours * 3600)),
        ).fetchall()

        # Average crowd for each hour of the day, using only hours with at least 5 minutes of data
        hourly = db.execute(
            """SELECT CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) AS hour, AVG(count)
               FROM counts WHERE zone_id = ? AND ts >= ?
               GROUP BY hour HAVING COUNT(*) >= 5""",
            (zone_id, now - 7 * 24 * 3600),
        ).fetchall()

    quietest = busiest = None
    if len(hourly) >= 2:                            # Need at least 2 different hours to compare
        quietest = _hour_label(min(hourly, key=lambda row: row[1])[0])
        busiest = _hour_label(max(hourly, key=lambda row: row[1])[0])

    return {
        "hours": hours,
        "capacity": capacity,
        "points": [[ts, count] for ts, count in points],
        "quietest": quietest,
        "busiest": busiest,
    }


def usual_hourly_counts(zone_id, days=7, min_samples=3, now=None):
    """Returns {hour (0..23): usual average count} over recent days for later-hour wait estimates."""
    if not DB_FILE.exists():
        return {}
    cutoff = int((time.time() if now is None else now) - days * 24 * 3600)
    try:
        with closing(_connect()) as db:
            rows = db.execute(
                """SELECT CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) AS hour, AVG(count)
                   FROM counts WHERE zone_id = ? AND ts >= ?
                   GROUP BY hour HAVING COUNT(*) >= ?""",
                (zone_id, cutoff, int(min_samples)),
            ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {int(hour): round(float(avg), 2) for hour, avg in rows if hour is not None and avg is not None}


def usual_count_for_hour(zone_id, hour, days=7, min_samples=3, now=None):
    """Usual count for a specific clock hour (0..23), or None if not enough history yet."""
    return usual_hourly_counts(zone_id, days=days, min_samples=min_samples, now=now).get(int(hour) % 24)
