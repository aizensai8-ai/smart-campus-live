"""
app.py - the "brain" of the Smart Campus Live website.

Run it with:  python app.py              (campus theme: settings.json)
         or:  python app.py hospital     (hospital theme: settings_hospital.json)
Then open:    http://localhost:8000

It reads settings.json, starts one AI camera worker per place (from detector.py),
and serves the website:
  /                 -> the dashboard page (templates/index.html + static/style.css)
  /api/status       -> live numbers for every place, as data (the page asks for this every second)
  /video/<place-id> -> the live blurred video for one place
  /api/history/<place-id> -> crowd over the last hours + usual quietest/busiest hour
  /api/ask          -> "Ask Bella": answers a typed question using live data + campus_info.txt
  /api/voice        -> same, but for a spoken question (turned into text on this laptop by voice.py)
  /api/speak        -> an answer read aloud: Kokoro (Rabbit voice) on this laptop (tts.py)

Two doors, one app:
  port 8000 (all networks)  -> this laptop and phones on the same Wi-Fi/hotspot, exactly as before
  port 8001 (this laptop only) -> the "public door" for the Cloudflare tunnel (public_link.py): phones on any
                               network. Never Admin, never camera video, slower live updates (security.py)
"""

import asyncio
import json
import logging
import math
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import uvicorn
import segno
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)                       # So the model file and video files are always found


class _QuietDisconnects(logging.Filter):
    """On Windows, when a browser or phone closes a page mid-way, Python prints a long red
    "ConnectionResetError [WinError 10054]" traceback. Nothing is broken, so hide only that one."""
    def filter(self, record):
        error = record.exc_info[1] if record.exc_info else None
        return not isinstance(error, (ConnectionResetError, ConnectionAbortedError))


logging.getLogger("asyncio").addFilter(_QuietDisconnects())

import ask                              # noqa: E402  (imported after changing folder on purpose)
import esp32_alert                      # noqa: E402
import evaluate                         # noqa: E402
import feedback                         # noqa: E402
import floor_map                        # noqa: E402
import insights                         # noqa: E402
import history                          # noqa: E402
import kokoro_tts                       # noqa: E402
import latest_facts                     # noqa: E402
import notices                          # noqa: E402
import planner                          # noqa: E402
import public_link                      # noqa: E402
import rag                              # noqa: E402
import staff                            # noqa: E402
import tts                              # noqa: E402
import voice                            # noqa: E402
from detector import Zone                # noqa: E402
from security import PUBLIC_FLAG, SecurityGuard   # noqa: E402

# Theme: "python app.py" uses settings.json, "python app.py hospital" uses settings_hospital.json, and so on
THEME = sys.argv[1].strip().lower() if len(sys.argv) > 1 else ""
SETTINGS_FILE = BASE_DIR / (f"settings_{THEME}.json" if THEME else "settings.json")
if not SETTINGS_FILE.exists():
    raise SystemExit(f"Settings file not found: {SETTINGS_FILE.name}")
SETTINGS = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
SETTINGS.setdefault("privacy_mode", True)
# Online mode (Gemini) is PARKED: Bella, the voice and the speech-to-text all run on this laptop.
# The Gemini code is kept; set "online_mode": true in settings.json to bring the switch back.
ONLINE_MODE = SETTINGS.get("online_mode", False) is True
if not ONLINE_MODE:
    SETTINGS["privacy_mode"] = True
# Live crowd counting (cameras + YOLO + crowd history) can be PARKED with "live_crowd": false in settings.json:
# the cameras are not even opened, and the page shows only Bella (text + voice). Set it to true to bring it back.
LIVE_CROWD = SETTINGS.get("live_crowd", True) is not False
history.use_file(BASE_DIR / SETTINGS.get("history_file", "crowd_history.db"))
notices.use_file(BASE_DIR / (f"notices_{THEME}.json" if THEME else "notices_campus.json"))
latest_facts.use_file(BASE_DIR / (f"latest_facts_{THEME}.json" if THEME else "latest_facts_campus.json"))
staff.use_file(BASE_DIR / (f"staff_accounts_{THEME}.json" if THEME else "staff_accounts_campus.json"))
PORT = int(SETTINGS.get("port", 8000))
PUBLIC_PORT = int(SETTINGS.get("public_port", PORT + 1))   # the tunnel's door; listens on 127.0.0.1 only

# Private details (camera logins, later the Gemini key) live in the .env file, which never goes to GitHub.
# In settings.json, write them as ${NAME} and they get filled in here.
load_dotenv(BASE_DIR / ".env")
for zone_settings in SETTINGS["zones"]:
    if isinstance(zone_settings["source"], str):
        zone_settings["source"] = os.path.expandvars(zone_settings["source"])
        if "${" in zone_settings["source"]:
            print(f"[{zone_settings['name']}] Camera login missing - check the .env file.")
zones = {}                               # place id -> Zone worker
recorder = None                          # saves crowd history once a minute
server = None                            # the web server itself (set at the bottom of this file)


@asynccontextmanager
async def lifespan(app):
    global recorder
    # When the website starts: start one AI worker per place, plus the history recorder
    history.setup()                      # Make sure the history table exists before anyone asks for it
    if LIVE_CROWD:
        for zone_settings in SETTINGS["zones"]:
            zone = Zone(zone_settings, SETTINGS)
            zones[zone.id] = zone
            zone.start()
        recorder = history.Recorder(zones, save_every_seconds=int(SETTINGS.get("history_save_seconds", 60)))
        recorder.start()
    else:
        print('[Live] Live crowd counting is PARKED (settings.json "live_crowd": false): cameras stay off.')
    rag.rebuild(SETTINGS)                # Read the college documents in the background
    ask.warm_up(SETTINGS)                # Load the laptop AI now, so the first question is fast
    voice.preload(SETTINGS.get("voice_model", "small"))
    kokoro_tts.preload()
    yield
    # When the website stops: close the internet link, stop the workers and release the cameras
    public_link.stop()
    if recorder:
        recorder.stop()
    for zone in zones.values():
        zone.stop()


app = FastAPI(title=SETTINGS.get("site_name", "Smart Campus Live"), lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None,   # no public map of every route
              telemetry={"auto_configure": False})   # never send usage data out, even if OTEL_* is set
app.add_middleware(SecurityGuard, public_port=PUBLIC_PORT, public_hosts=SETTINGS.get("public_hosts", []))
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def _is_public(request: Request):
    """True when the request came through the Cloudflare tunnel (the public door), from any network."""
    return bool(request.scope.get(PUBLIC_FLAG))


def _is_local_request(request: Request):
    return (not _is_public(request) and request.client is not None
            and request.client.host in ("127.0.0.1", "::1"))


_debug_counts = {}  # In-memory live count overrides for local testing (cleared on restart; never written to disk)


class _DebugZoneView:
    def __init__(self, base_zone, override_count):
        self._base = base_zone
        self._override = override_count

    def status(self):
        st = dict(self._base.status())
        count = max(0, int(self._override))
        cap = max(int(st.get("capacity", 1)), 1)
        pct = round(100 * count / cap)
        if st.get("spot_mode"):
            level = "high" if count > 0 else "low"
        elif pct < 40:
            level = "low"
        elif pct < 75:
            level = "medium"
        else:
            level = "high"
        st.update({"count": count, "percent": pct, "level": level, "online": True})
        return st


def _zones_view():
    if not _debug_counts:
        return zones
    return {
        zid: (_DebugZoneView(z, _debug_counts[zid]) if zid in _debug_counts else z)
        for zid, z in zones.items()
    }


@app.get("/")
async def dashboard(request: Request):
    is_local = _is_local_request(request)
    view_zones = _zones_view()
    return templates.TemplateResponse(request, "index.html", {
        "site_name": SETTINGS.get("site_name", "Smart Campus Live"),
        "tagline": SETTINGS.get("tagline", "Know before you go"),
        "assistant_name": SETTINGS.get("assistant_name", "Bella"),
        "ask_example": SETTINGS.get("ask_example", "Is the library busy right now?"),
        "zones": [zone.status() for zone in view_zones.values()],
        "privacy_mode": bool(SETTINGS.get("privacy_mode", True)),
        "online_mode": ONLINE_MODE,
        "live": LIVE_CROWD,
        "ghost_view": bool(SETTINGS.get("ghost_view", False)) if is_local else True,
        "notices": notices.list_notices(),
        "is_local": is_local,
        "is_public": _is_public(request),
        # For the hero campus map: places without a camera (office, shop) are shown as plain stops
        "map_places": [{"id": str(p.get("id", "")), "name": str(p.get("name", ""))}
                       for p in SETTINGS.get("visit_places", [])][:4],
        # "Find a room" map: read on every page load, so a fixed room name shows after a refresh
        "floor_map": floor_map.load(SETTINGS),
    })


@app.get("/api/status")
async def status(request: Request):
    is_local = _is_local_request(request)
    view_zones = _zones_view()
    places = [zone.status() for zone in view_zones.values()]
    return {
        "site_name": SETTINGS.get("site_name", "Smart Campus Live"),
        "total_people": sum(place["count"] for place in places if place["online"]),
        "privacy_mode": bool(SETTINGS.get("privacy_mode", True)),
        "ghost_view": bool(SETTINGS.get("ghost_view", False)) if is_local else True,
        "is_local": is_local,
        "privacy_proof": {
            "policy": "No photos or faces are ever saved, by design.",
            "cloud_bytes": ask.cloud_bytes_sent(),
        },
        "time": time.strftime("%H:%M:%S"),
        "zones": places,
    }


@app.get("/api/history/{zone_id}")
def zone_history(zone_id: str, hours: float = 3):
    zone = zones.get(zone_id)
    if zone is None:
        raise HTTPException(status_code=404, detail="Unknown place")
    hours = hours if math.isfinite(hours) else 3   # "?hours=nan" used to crash this page (500)
    return history.summary(zone_id, zone.capacity, min(max(hours, 0.5), 24))


class Question(BaseModel):
    question: str


@app.post("/api/ask")
def ask_campus(q: Question):
    return ask.answer(q.question[:500], _zones_view(), SETTINGS)


class PlanRequest(BaseModel):
    places: list[str] = []
    trigger_zones: list[str] = []


@app.post("/api/plan")
def compute_visit_plan(req: PlanRequest):
    return planner.plan_visit(req.places[:20], _zones_view(), SETTINGS, trigger_zones=req.trigger_zones[:20])


@app.post("/debug/set_count")
def debug_set_count(zone: str, n: int, request: Request):
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Debug endpoint can only be used on the laptop itself")
    if not bool(SETTINGS.get("planner", {}).get("debug_endpoint", True)):
        raise HTTPException(status_code=403, detail="Debug endpoint is disabled")
    if zone not in zones:
        raise HTTPException(status_code=404, detail="Unknown place")
    _debug_counts[zone] = max(0, int(n))
    return {"zone": zone, "count": _debug_counts[zone]}


@app.post("/api/voice")
def voice_question(audio: UploadFile = File(...)):
    try:
        question = voice.transcribe(
            audio.file.read(10_000_000),
            SETTINGS.get("voice_model", "small"),
        )
    except Exception as error:
        print(f"[Voice] Could not understand the recording: {type(error).__name__}: {str(error)[:200]}")
        question = ""
    if not question:
        return {"question": "", "source": "none",
                "answer": "I couldn't hear a question. Please try again, a little closer to the microphone."}
    result = ask.answer(question, _zones_view(), SETTINGS)
    result["question"] = question
    return result


class PrivacyRequest(BaseModel):
    on: bool


@app.post("/api/privacy")
def set_privacy(change: PrivacyRequest, request: Request):
    # Only someone sitting at THIS laptop may switch Privacy mode (not phones on the Wi-Fi)
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Privacy mode can only be changed on the laptop itself")
    if not ONLINE_MODE:
        return {"privacy_mode": True, "note": "Online mode is parked: everything runs on this laptop."}
    SETTINGS["privacy_mode"] = change.on
    print(f"[Privacy] Privacy mode turned {'ON - nothing leaves this laptop' if change.on else 'OFF - Gemini is used'}")
    return {"privacy_mode": change.on}


@app.post("/api/ghost")
def set_ghost(change: PrivacyRequest, request: Request):
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Ghost view can only be changed on the laptop itself")
    SETTINGS["ghost_view"] = change.on
    print(f"[Privacy] Ghost view turned {'ON - 0 human pixels shown' if change.on else 'OFF - blurred view shown'}")
    return {"ghost_view": change.on}


@app.get("/api/qr")
def phone_qr(request: Request):
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Phone QR code is only available on the laptop itself")
    address = this_laptops_address()
    wifi_ready = bool(address and not address.startswith("127."))
    link = public_link.status()
    if link["status"] == "on" and link["url"]:
        url = link["url"]                      # works on any network, not only this Wi-Fi
    else:
        url = f"http://{address}:{PORT}" if wifi_ready else f"http://localhost:{PORT}"
    qr_uri = segno.make(url).svg_data_uri(scale=6, border=2, dark="#141413", light="#ffffff")
    return {"url": url, "wifi_ready": wifi_ready, "qr_uri": qr_uri, "public_link": link}


class SwitchRequest(BaseModel):
    on: bool


@app.get("/api/public_link")
def public_link_status(request: Request):
    _laptop_only(request, "The internet link")
    return public_link.status()


@app.post("/api/public_link")
def public_link_switch(change: SwitchRequest, request: Request):
    """Laptop only: open or close the Cloudflare tunnel so phones on any network can see the dashboard."""
    _laptop_only(request, "The internet link")
    return public_link.start(PUBLIC_PORT) if change.on else public_link.stop()


class NoticeRequest(BaseModel):
    text: str


@app.get("/api/notices")
def get_notices(request: Request):
    return {"notices": notices.list_notices(), "is_local": _is_local_request(request)}


@app.post("/api/notices")
def post_notice(item: NoticeRequest, request: Request):
    user = _staff(request, "Staff notices")
    created = notices.add_notice(item.text, by=user["username"] or "")
    if not created:
        raise HTTPException(status_code=400, detail="Notice text cannot be empty")
    return {"notice": created, "notices": notices.list_notices()}


@app.delete("/api/notices/{notice_id}")
def remove_notice(notice_id: str, request: Request):
    user = _staff(request, "Staff notices")
    item = notices.get_notice(notice_id)
    if not item:
        raise HTTPException(status_code=404, detail="Notice not found")
    if user["role"] != "admin" and item.get("by") != user["username"]:
        raise HTTPException(status_code=403, detail="Only the person who posted this notice (or the Admin) can remove it.")
    notices.delete_notice(notice_id)
    return {"notices": notices.list_notices()}


def _laptop_only(request: Request, what: str):
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail=f"{what} can only be used on the laptop itself")


# ---------- staff logins and areas (staff.py) ----------
STAFF_COOKIE = "bella_staff"
NO_LOGINS_YET = {"username": "", "name": "This laptop (no staff logins yet)", "role": "admin", "areas": []}


def _staff(request: Request, what: str, admin_only=False):
    """The person doing an Admin-page action. Laptop only, as before. Once the Admin account exists, a login is
    needed; before that ("setup mode") the laptop may do everything, exactly like before staff logins existed."""
    _laptop_only(request, what)
    if not staff.has_accounts():
        return NO_LOGINS_YET
    user = staff.user_for(request.cookies.get(STAFF_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Please log in on the Admin page first.")
    if admin_only and user["role"] != "admin":
        raise HTTPException(status_code=403, detail=f"{what}: only the Admin can do this.")
    return user


def _must_own(user, area, what="this"):
    if not staff.can_edit(user, area):
        owner = f'the person in charge of "{area}"' if area else "the Admin"
        raise HTTPException(status_code=403, detail=f"Only {owner} can change {what}.")


def _area_for_new_item(user, area):
    """The area a new item goes into: one of the person's own areas (the Admin may pick any, or none)."""
    area = staff.clean_area(area)
    if user["role"] == "admin":
        return area
    if not area and user["areas"]:
        area = user["areas"][0]
    _must_own(user, area, "items in that area")
    return area


class LoginRequest(BaseModel):
    username: str
    password: str


class AccountRequest(BaseModel):
    username: str
    name: str
    role: str = "staff"
    areas: list[str] = []
    password: str = ""


def _me(user):
    return {"setup": not staff.has_accounts(), "user": user, "areas": staff.all_areas(),
            "my_areas": staff.all_areas() if user and user["role"] == "admin" else (user or {}).get("areas", [])}


def _accounts_readable():
    if staff.is_damaged():
        raise HTTPException(status_code=503, detail=staff.DAMAGED.format(name=staff.ACCOUNTS_FILE.name))


@app.get("/api/me")
def who_am_i(request: Request):
    _laptop_only(request, "The Admin page")
    if not staff.has_accounts():
        return _me(NO_LOGINS_YET)
    return _me(staff.user_for(request.cookies.get(STAFF_COOKIE)))


def _logged_in(response: Response, token, user):
    response.set_cookie(STAFF_COOKIE, token, max_age=staff.SESSION_HOURS * 3600, httponly=True, samesite="strict", path="/")
    return _me(user)


@app.post("/api/login")
def staff_login(item: LoginRequest, request: Request, response: Response):
    _laptop_only(request, "Staff login")
    _accounts_readable()
    try:
        token = staff.login(item.username, item.password)
    except staff.TooManyTries:
        raise HTTPException(status_code=429, detail="Too many wrong passwords for this name. Wait 5 minutes and try again.")
    if not token:
        raise HTTPException(status_code=401, detail="Wrong user name or password.")
    return _logged_in(response, token, staff.user_for(token))


@app.post("/api/logout")
def staff_logout(request: Request, response: Response):
    staff.logout(request.cookies.get(STAFF_COOKIE))
    response.delete_cookie(STAFF_COOKIE, path="/")
    return {"ok": True}


@app.post("/api/staff/setup")
def staff_setup(item: AccountRequest, request: Request, response: Response):
    """The very first account: the Admin. Only while there are no accounts (the laptop is still in setup mode)."""
    _laptop_only(request, "Staff setup")
    _accounts_readable()
    if staff.has_accounts():
        raise HTTPException(status_code=409, detail="The Admin account already exists. Log in instead.")
    try:
        staff.create(item.username, item.name, item.password, role="admin")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    token = staff.login(item.username, item.password)
    print("[Staff] Admin account created: staff logins are now ON")
    return _logged_in(response, token, staff.user_for(token))


@app.get("/api/staff")
def staff_accounts(request: Request):
    _staff(request, "Staff accounts", admin_only=True)
    return {"accounts": staff.list_accounts(), "areas": staff.all_areas()}


@app.post("/api/staff")
def staff_add(item: AccountRequest, request: Request):
    _staff(request, "Staff accounts", admin_only=True)
    try:
        staff.create(item.username, item.name, item.password, item.role, item.areas)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"accounts": staff.list_accounts(), "areas": staff.all_areas()}


@app.put("/api/staff/{username}")
def staff_edit(username: str, item: AccountRequest, request: Request):
    _staff(request, "Staff accounts", admin_only=True)
    try:
        if not staff.update(username, item.name, item.role, item.areas, item.password or None):
            raise HTTPException(status_code=404, detail="Account not found")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"accounts": staff.list_accounts(), "areas": staff.all_areas()}


@app.delete("/api/staff/{username}")
def staff_remove(username: str, request: Request):
    user = _staff(request, "Staff accounts", admin_only=True)
    if username == user["username"]:
        raise HTTPException(status_code=400, detail="You can't remove your own account while logged in.")
    try:
        if not staff.delete(username):
            raise HTTPException(status_code=404, detail="Account not found")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"accounts": staff.list_accounts(), "areas": staff.all_areas()}


@app.get("/admin")
def admin_page(request: Request):
    _laptop_only(request, "The documents admin page")
    return templates.TemplateResponse(request, "admin.html", {
        "site_name": SETTINGS.get("site_name", "Smart Campus Live"),
        "assistant_name": SETTINGS.get("assistant_name", "Bella"),
    })


def _documents_with_areas():
    status = rag.status(SETTINGS)
    areas = rag.document_areas(SETTINGS)
    status["documents"] = [dict(d, area="" if d.get("builtin") else areas.get(d["name"], "")) for d in status["documents"]]
    return status


@app.get("/api/documents")
def list_documents(request: Request):
    _staff(request, "The documents list")
    return _documents_with_areas()


@app.post("/api/documents")
def upload_document(request: Request, file: UploadFile = File(...), area: str = Form("")):
    user = _staff(request, "Uploading documents")
    area = _area_for_new_item(user, area)
    existing = rag.document_path(SETTINGS, rag.safe_name(file.filename or "") or "")
    if existing is not None:      # replacing a document with the same name: only its owner may
        _must_own(user, rag.document_areas(SETTINGS).get(existing.name, ""), f'"{existing.name}"')
    data = file.file.read(rag.MAX_UPLOAD_BYTES + 1)
    try:
        name = rag.save_upload(SETTINGS, file.filename, data)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    rag.set_document_area(SETTINGS, name, area)
    ask.clear_answer_cache()
    print(f"[Documents] Added {name}" + (f" ({area})" if area else ""))
    return {"added": name, **_documents_with_areas()}


@app.delete("/api/documents/{name}")
def remove_document(name: str, request: Request):
    user = _staff(request, "Deleting documents")
    _must_own(user, rag.document_areas(SETTINGS).get(rag.safe_name(name) or name, ""), f'"{name}"')
    if not rag.delete_document(SETTINGS, name):
        raise HTTPException(status_code=404, detail="Document not found")
    rag.set_document_area(SETTINGS, rag.safe_name(name) or name, "")
    ask.clear_answer_cache()
    return _documents_with_areas()


class AreaRequest(BaseModel):
    area: str = ""


@app.put("/api/documents/{name}/area")
def document_area(name: str, item: AreaRequest, request: Request):
    """The Admin hands a document to the person in charge of an area (e.g. the bus routes file to the Bus Incharge)."""
    _staff(request, "Document areas", admin_only=True)
    path = rag.document_path(SETTINGS, name)
    if path is None:
        raise HTTPException(status_code=404, detail="Document not found")
    rag.set_document_area(SETTINGS, path.name, staff.clean_area(item.area))
    return _documents_with_areas()


class FactRequest(BaseModel):
    topic: str
    text: str
    area: str = ""


def _fact_list():
    return [dict(f, updated_label=latest_facts.nice_date(f.get("updated"))) for f in latest_facts.list_facts()]


def _facts_changed():
    """A fact was added, edited or removed: read it into Bella's search now, and forget old cached answers."""
    rag.rebuild(SETTINGS, wait=True)
    ask.clear_answer_cache()
    return {"facts": _fact_list()}


@app.get("/api/facts")
def get_facts(request: Request):
    _staff(request, "Latest facts")
    return {"facts": _fact_list()}


@app.post("/api/facts")
def add_fact(item: FactRequest, request: Request):
    user = _staff(request, "Latest facts")
    area = _area_for_new_item(user, item.area)
    try:
        latest_facts.add_fact(item.topic, item.text, area)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return _facts_changed()


@app.put("/api/facts/{fact_id}")
def edit_fact(fact_id: str, item: FactRequest, request: Request):
    user = _staff(request, "Latest facts")
    old = latest_facts.get_fact(fact_id)
    if not old:
        raise HTTPException(status_code=404, detail="Fact not found")
    _must_own(user, old.get("area", ""), f'"{old["topic"]}"')
    area = staff.clean_area(item.area) if user["role"] == "admin" else _area_for_new_item(user, item.area or old.get("area", ""))
    try:
        latest_facts.update_fact(fact_id, item.topic, item.text, area)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return _facts_changed()


@app.delete("/api/facts/{fact_id}")
def remove_fact(fact_id: str, request: Request):
    user = _staff(request, "Latest facts")
    old = latest_facts.get_fact(fact_id)
    if not old:
        raise HTTPException(status_code=404, detail="Fact not found")
    _must_own(user, old.get("area", ""), f'"{old["topic"]}"')
    latest_facts.delete_fact(fact_id)
    return _facts_changed()


@app.get("/api/unanswered")
def unanswered(request: Request):
    _staff(request, "The unanswered questions log")
    return {"questions": rag.list_unanswered(SETTINGS)}


class AnswerRequest(BaseModel):
    question: str
    answer: str
    area: str = ""


@app.post("/api/unanswered/answer")
def answer_unanswered(item: AnswerRequest, request: Request):
    """The office types the answer to a question Bella could not answer: no document needed. Bella uses it from
    the next question on (the same question, or the same question in other words). Any staff member may answer;
    the answer goes into one of their own areas, and only they (or the Admin) can change it later."""
    user = _staff(request, "Answering questions")
    area = _area_for_new_item(user, item.area)
    old = latest_facts.find_topic(item.question)
    if old:
        _must_own(user, old.get("area", ""), "the saved answer to this question")
    try:
        latest_facts.save_answer(item.question, item.answer, area)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    rag.remove_unanswered(SETTINGS, item.question)
    return {**_facts_changed(), "questions": rag.list_unanswered(SETTINGS)}


@app.delete("/api/unanswered")
def clear_unanswered(request: Request):
    _staff(request, "Clearing the unanswered questions", admin_only=True)
    rag.clear_unanswered(SETTINGS)
    return {"questions": []}


class Vote(BaseModel):
    vote: str          # "up" or "down"
    kind: str          # "answered" or "refused" (counts only: nothing about the person or the question is kept)


@app.post("/api/feedback")
def give_feedback(v: Vote):
    try:
        feedback.record(SETTINGS, v.vote, v.kind)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"ok": True}


@app.get("/api/feedback")
def feedback_totals(request: Request):
    _staff(request, "The feedback totals")
    return feedback.totals(SETTINGS)


@app.delete("/api/feedback")
def feedback_clear(request: Request):
    _staff(request, "Resetting the feedback totals", admin_only=True)
    return feedback.clear(SETTINGS)


@app.get("/api/insights")
def office_insights(request: Request):
    _staff(request, "Office insights")
    return insights.build(rag.list_unanswered(SETTINGS))


@app.get("/api/eval")
def eval_status(request: Request):
    _staff(request, "The accuracy test")
    return {"progress": evaluate.progress(), "result": evaluate.last_result()}


@app.post("/api/eval")
def eval_start(request: Request):
    _staff(request, "Running the accuracy test", admin_only=True)
    # No live cameras in the test: every question is answered from the documents only, the same way each time.
    started = evaluate.start_in_background(SETTINGS, {})
    return {"started": started, "progress": evaluate.progress()}


@app.get("/cite")
def cite_page(request: Request, file: str = "", page: int = 1, q: str = ""):
    # The page a citation opens: the cited lines highlighted on that page, with the original document below.
    view = rag.page_view(SETTINGS, file, page)
    if view is None:
        raise HTTPException(status_code=404, detail="Document page not found")
    pieces = rag.highlight(view["units"], q[:600])
    return templates.TemplateResponse(request, "cite.html", {
        "site_name": SETTINGS.get("site_name", "Smart Campus Live"),
        "assistant_name": SETTINGS.get("assistant_name", "Bella"),
        "view": view, "pieces": pieces, "found": any(m for _, m in pieces),
        "doc_url": "/documents/" + quote(view["file"]) + (f"#page={view['page']}" if view["is_pdf"] else ""),
    })


@app.get("/documents/{name}")
def open_document(name: str):
    # Anyone can open a cited document (they are the college's public documents), but only from the documents folder.
    path = rag.document_path(SETTINGS, name)
    if path is None:
        raise HTTPException(status_code=404, detail="Document not found")
    media = "application/pdf" if path.suffix.lower() == ".pdf" else "text/plain; charset=utf-8"
    return FileResponse(path, media_type=media, headers={"Content-Disposition": "inline"})


class SpeakRequest(BaseModel):
    text: str
    engine: str = ""       # "kokoro" = Rabbit voice: Kokoro only, never another voice


def _kokoro_only(text):
    """Rabbit voice: Kokoro on this laptop or a clear reason why not (the page shows it; it never swaps voices)."""
    if not SETTINGS.get("tts_enabled", True):
        raise HTTPException(status_code=503, detail="Rabbit voice is switched off on this laptop (tts_enabled in settings).")
    try:
        audio = kokoro_tts.speak_local(text)
    except kokoro_tts.KokoroBusy:
        raise HTTPException(status_code=503, detail="Rabbit voice is busy with other answers right now.")
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="Rabbit voice is not installed on this laptop (Kokoro model files missing).")
    except Exception as error:
        print(f"[Voice] Kokoro failed: {type(error).__name__}: {str(error)[:150]}")
        raise HTTPException(status_code=503, detail="Rabbit voice could not make the sound on this laptop.")
    if not audio:
        raise HTTPException(status_code=400, detail="Nothing to read aloud.")
    return Response(content=audio, media_type="audio/wav")


@app.post("/api/speak")
def speak_answer(request: SpeakRequest):
    if request.engine == "kokoro":
        return _kokoro_only(request.text[:1500])
    try:
        audio, note = tts.speak_result(request.text[:1500], SETTINGS)
    except Exception as error:
        print(f"[Voice] Server voice not available, offline browser voice used instead: {type(error).__name__}: {str(error)[:150]}")
        audio, note = None, None
    headers = {"X-Fallback-Note": note} if note else {}
    if note:
        print(f"[Voice] {note} (audio={'Kokoro' if audio else 'none'})")
    if not audio:
        raise HTTPException(status_code=503, detail="Voice not available", headers=headers)
    return Response(content=audio, media_type="audio/wav", headers=headers)


@app.post("/api/alert")
def trigger_alert(request: Request):
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="The ESP32 alert can only be triggered on the laptop itself")
    sent = esp32_alert.trigger_smart_wait_alert(port=SETTINGS.get("esp32_port") or esp32_alert.DEFAULT_PORT,
                                                volume=SETTINGS.get("buzzer_volume", esp32_alert.DEFAULT_VOLUME))
    return {"status": "ok" if sent else "esp32_not_connected"}


class BuzzerChoice(BaseModel):
    volume: float      # percent, 0 to 100, decimals allowed (0.02 = quietest)


def _buzzer_now():
    return {"volume": esp32_alert.clamp_volume(SETTINGS.get("buzzer_volume", esp32_alert.DEFAULT_VOLUME)),
            "port": SETTINGS.get("esp32_port") or esp32_alert.DEFAULT_PORT}


@app.get("/api/buzzer")
def buzzer_settings(request: Request):
    _staff(request, "The buzzer settings")
    return _buzzer_now()


@app.post("/api/buzzer")
def buzzer_save(choice: BuzzerChoice, request: Request):
    # Saves the chosen level as the default for every Smart Wait alert (only that line of the settings file changes).
    _staff(request, "Changing the buzzer volume", admin_only=True)
    SETTINGS["buzzer_volume"] = esp32_alert.save_to_settings(SETTINGS_FILE, choice.volume)
    return _buzzer_now()


@app.post("/api/buzzer/test")
def buzzer_test(choice: BuzzerChoice, request: Request):
    # One 3-second beep at the chosen level, without saving it.
    _staff(request, "The buzzer test", admin_only=True)
    sent = esp32_alert.trigger_smart_wait_alert(port=SETTINGS.get("esp32_port") or esp32_alert.DEFAULT_PORT,
                                                volume=choice.volume)
    return {"status": "ok" if sent else "esp32_not_connected", "volume": esp32_alert.clamp_volume(choice.volume)}


@app.get("/video/{zone_id}")
async def video(zone_id: str, request: Request):
    zone = zones.get(zone_id)
    if zone is None or _is_public(request):   # no video over the internet link: counts only (hotspot data)
        raise HTTPException(status_code=404, detail="Unknown place")
    ghost_only = not _is_local_request(request)

    async def pictures():
        # Stream laptop at ~15 FPS; limit non-local Wi-Fi clients to 8 FPS to avoid saturating local Wi-Fi.
        interval = 1 / 8 if ghost_only else 1 / 15
        while server is None or not server.should_exit:
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + zone.get_jpeg(ghost_only=ghost_only) + b"\r\n"
            await asyncio.sleep(interval)

    return StreamingResponse(pictures(), media_type="multipart/x-mixed-replace; boundary=frame")


def _is_usable_lan_ip(ip):
    return bool(ip) and not ip.startswith(("127.", "169.254."))


def this_laptops_address():
    """Finds this laptop's LAN/hotspot IPv4 address (even on offline phone hotspots)."""
    for target in (("8.8.8.8", 80), ("10.255.255.254", 1), ("192.168.0.1", 1)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)   # No data is sent; picks active Wi-Fi / hotspot adapter
                address = s.getsockname()[0]
            if _is_usable_lan_ip(address):
                return address
        except OSError:
            pass
    try:
        candidates = sorted({
            info[4][0]
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            if _is_usable_lan_ip(info[4][0])
        })
        if candidates:
            return candidates[0]
    except OSError:
        pass
    return None


def _listening_socket(host, port):
    """One door for the web server. Made here so one server can listen on two ports (8000 and 8001)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform != "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def _port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__":
    port = PORT
    if _port_in_use(port) or _port_in_use(PUBLIC_PORT):
        busy = port if _port_in_use(port) else PUBLIC_PORT
        print(f"\nSmart Campus Live is ALREADY RUNNING in another window (port {busy} is busy).")
        print(f"Just open http://localhost:{port} - or stop the other window with Ctrl + C, then start again.\n")
        raise SystemExit(1)
    print(f"\nTheme: {SETTINGS.get('site_name')}  (settings file: {SETTINGS_FILE.name})")
    print(f"Open on this laptop:          http://localhost:{port}")
    address = this_laptops_address()
    if address:
        print(f"Open on phones (same Wi-Fi):  http://{address}:{port}")
    print('Open on phones (any network): turn on "Phones on any network" in the Phone QR window')
    print("To stop: click here and press Ctrl + C\n")
    server = uvicorn.Server(uvicorn.Config(app, timeout_graceful_shutdown=3, log_level="warning"))
    doors = [_listening_socket("0.0.0.0", port),            # this laptop + same Wi-Fi
             _listening_socket("127.0.0.1", PUBLIC_PORT)]    # the tunnel only (never reachable from Wi-Fi)
    try:
        server.run(sockets=doors)
    except KeyboardInterrupt:
        pass
    finally:
        public_link.stop()
        if recorder:
            recorder.stop()
        for zone in zones.values():
            zone.stop()
        print("\nStopped cleanly.")
        os._exit(0)
