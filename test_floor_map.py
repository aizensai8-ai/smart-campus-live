"""
Checks for the "Find a room" map: the room list file is valid, mistakes in it are caught (map hidden, page fine),
and the page shows the map only when the theme has one. Never touches .env, cameras or Ollama.
"""

import json
from pathlib import Path
import sys
import time

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False

from fastapi.testclient import TestClient

_saved_argv = sys.argv[1:]
sys.argv = sys.argv[:1]
try:
    import app
finally:
    sys.argv = [sys.argv[0]] + _saved_argv
import floor_map

BASE = Path(__file__).resolve().parent


def main():
    start = time.time()
    real = json.loads((BASE / "campus_map.json").read_text(encoding="utf-8"))

    # 1. The real room list is valid and complete
    m = floor_map.check(real)
    assert [f["id"] for f in m["floors"]] == ["G", "1", "2", "3"], m["floors"]
    names = {r["name"] for f in m["floors"] for side in floor_map.SIDES for r in f[side]}
    for must in ("Principal", "Office", "Lobby", "Lab 208", "CSE HOD", "Class 309", "Auditorium"):
        assert must in names, must
    assert all(s["floors"] for s in m["stairs"]), m["stairs"]
    lobby = [r for r in m["floors"][0]["front"] if r["name"] == "Lobby"]
    assert lobby and "main entrance" in lobby[0]["also"]       # the route starts at the Lobby

    # 2. Mistakes are caught with a plain message, never a crash
    bad_cases = [
        ({"floors": []}, "floors"),
        ({"floors": [{"id": "G", "back": [{"name": "Lab 1", "type": "kitchen"}], "front": [{"name": "X"}]}]}, "type"),
        ({"floors": [{"id": "G", "back": [{"name": ""}], "front": [{"name": "X"}]}]}, "name"),
        ({"floors": [{"id": "G", "back": [{"name": "A", "size": 99}], "front": [{"name": "X"}]}]}, "size"),
        ({"floors": [{"id": "G", "back": [{"name": "A"}], "front": [{"name": "X"}]},
                     {"id": "G", "back": [{"name": "A"}], "front": [{"name": "X"}]}]}, "repeated"),
    ]
    for data, word in bad_cases:
        try:
            floor_map.check(data)
        except ValueError as error:
            assert word in str(error), (word, error)
        else:
            raise AssertionError(f"mistake not caught: {word}")
    assert floor_map.load({}) is None                                     # theme without a map
    assert floor_map.load({"floor_map": "no_such_file.json"}) is None     # missing file
    assert floor_map.load({"floor_map": "../settings.json"}) is None      # only files next to app.py, and it is not a map

    # 3. The page shows the map (and its data) only when the theme has one
    saved = app.SETTINGS
    try:
        laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 1))
        phone = TestClient(app.app, base_url="http://10.0.0.36:8000", client=("10.0.0.55", 1))   # students' phones see it too
        app.SETTINGS = dict(saved, floor_map="campus_map.json")
        for client in (laptop, phone):
            page = client.get("/").text
            assert 'id="find-room"' in page and 'id="floor-map-data"' in page and "floormap.js" in page, page[:200]
            assert "Lab 208" in page
        app.SETTINGS = {k: v for k, v in saved.items() if k != "floor_map"}
        page = laptop.get("/").text
        assert 'id="find-room"' not in page and 'id="floor-map-data"' not in page
    finally:
        app.SETTINGS = saved
    print(f"FLOOR_MAP_TESTS_PASSED in {time.time() - start:.2f}s")


if __name__ == "__main__":
    main()
