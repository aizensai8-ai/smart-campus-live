"""
staff.py - staff accounts, logins and "areas" (who may change what) for the Admin page.

- Admin: changes everything, creates staff accounts and decides each person's areas.
- Staff: changes only items in their own areas ("Bus routes", "CSE department"...): latest facts, documents,
  office answers. Everyone logged in can SEE everything Bella knows.
- No accounts yet ("setup mode"): the laptop works as before (laptop only, no login) until the Admin account is
  created on the Admin page.

Passwords are never stored: only a salted PBKDF2-SHA256 hash (Python's own hashlib, nothing installed).
Logins live in memory (gone when the app restarts) and end after SESSION_HOURS. 5 wrong passwords for one name
lock that name for 5 minutes. One file per theme (staff_accounts_campus.json), kept out of Git.

If that file is damaged (cannot be read), the app does NOT fall back to setup mode (that would give the laptop
Admin powers with no login): logins stop working until the file is fixed or restored, and a message says so.
Saving writes a new file first and then swaps it in, so a crash mid-save never leaves half a file.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ACCOUNTS_FILE = BASE_DIR / "staff_accounts_campus.json"
DEFAULT_AREAS = ["Bus routes", "CSE department", "ECE department", "AIML department", "Mechanical department",
                 "Civil department", "Exams", "Hostel", "Library", "Placements", "Office"]
ROLES = ("admin", "staff")
SESSION_HOURS = 10
MAX_TRIES, LOCK_SECONDS = 5, 300
PBKDF2_ROUNDS = 200_000
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,30}$")

_lock = threading.Lock()
_sessions = {}          # token -> (username, expires_at)
_failed = {}            # username -> [times of wrong passwords]


class TooManyTries(Exception):
    pass


class DamagedFile(ValueError):
    pass


DAMAGED = ("The staff accounts file ({name}) is damaged, so all logins are locked. Restore it from a backup, or "
           "delete it on purpose to start again with a new Admin account.")


def use_file(path):
    """Each theme (campus, hospital...) keeps its own staff accounts."""
    global ACCOUNTS_FILE
    ACCOUNTS_FILE = Path(path)


def _read():
    """The saved accounts. Raises DamagedFile if the file exists but cannot be read (never "no accounts")."""
    if not ACCOUNTS_FILE.exists():
        return []
    try:
        data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        data = None
    if not isinstance(data, list):
        raise DamagedFile(DAMAGED.format(name=ACCOUNTS_FILE.name))
    return [a for a in data if isinstance(a, dict) and a.get("username") and a.get("hash") and a.get("salt")]


def _write(items):
    temp = ACCOUNTS_FILE.with_name(ACCOUNTS_FILE.name + ".tmp")
    temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, ACCOUNTS_FILE)


def is_damaged():
    try:
        _read()
        return False
    except DamagedFile:
        return True


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def _public(account):
    """An account as the Admin page sees it: never the password hash."""
    return {"username": account["username"], "name": account.get("name", ""), "role": account.get("role", "staff"),
            "areas": list(account.get("areas", []))}


def clean_area(area):
    return " ".join(str(area or "").split())[:40]


def _check_fields(username, name, role, areas, password=None):
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise ValueError("User name: 3 to 30 small letters, numbers, dot, dash or underscore (e.g. bus.incharge).")
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise ValueError("Type the person's name.")
    if role not in ROLES:
        raise ValueError("Role must be Admin or Staff.")
    areas = list(dict.fromkeys(a for a in (clean_area(x) for x in (areas or [])) if a))[:10]
    if role == "staff" and not areas:
        raise ValueError("Give this staff member at least one area (what they are in charge of).")
    if password is not None and len(password) < 8:
        raise ValueError("The password must be at least 8 characters.")
    return username, name, areas


def has_accounts():
    """True when logins are needed. A damaged file counts as "yes" (locked), never as setup mode."""
    with _lock:
        try:
            return bool(_read())
        except DamagedFile:
            print("[Staff] " + DAMAGED.format(name=ACCOUNTS_FILE.name))
            return True


def list_accounts():
    with _lock:
        try:
            return [_public(a) for a in _read()]
        except DamagedFile:
            return []


def all_areas():
    """The areas the Admin can hand out: the usual ones plus any typed in before."""
    used = [area for a in list_accounts() for area in a["areas"]]
    return list(dict.fromkeys(DEFAULT_AREAS + used))


def create(username, name, password, role="staff", areas=()):
    username, name, areas = _check_fields(username, name, role, areas, password)
    salt = secrets.token_hex(16)
    with _lock:
        items = _read()
        if any(a["username"] == username for a in items):
            raise ValueError(f'There is already an account called "{username}".')
        items.append({"username": username, "name": name, "role": role, "areas": areas if role == "staff" else [],
                      "salt": salt, "hash": _hash(password, salt), "created": time.strftime("%Y-%m-%d")})
        _write(items)
    return _public(items[-1])


def update(username, name, role, areas, password=None):
    """The Admin changes someone's name, role, areas or sets a new password."""
    username, name, areas = _check_fields(username, name, role, areas, password or None)
    with _lock:
        items = _read()
        account = next((a for a in items if a["username"] == username), None)
        if not account:
            return None
        if account.get("role") == "admin" and role != "admin" and sum(a.get("role") == "admin" for a in items) == 1:
            raise ValueError("Keep at least one Admin: make someone else Admin first.")
        account.update(name=name, role=role, areas=areas if role == "staff" else [])
        if password:
            account["salt"] = secrets.token_hex(16)
            account["hash"] = _hash(password, account["salt"])
            _end_sessions(username)
        _write(items)
    return _public(account)


def delete(username):
    with _lock:
        items = _read()
        account = next((a for a in items if a["username"] == username), None)
        if not account:
            return False
        if account.get("role") == "admin" and sum(a.get("role") == "admin" for a in items) == 1:
            raise ValueError("You can't remove the only Admin.")
        _write([a for a in items if a["username"] != username])
        _end_sessions(username)
    return True


def _end_sessions(username):
    for token in [t for t, (u, _) in _sessions.items() if u == username]:
        _sessions.pop(token, None)


def login(username, password):
    """Returns a new login token, None for a wrong name or password, or raises TooManyTries."""
    username = (username or "").strip().lower()
    now = time.time()
    with _lock:
        recent = [t for t in _failed.get(username, []) if now - t < LOCK_SECONDS]
        _failed[username] = recent
        if len(recent) >= MAX_TRIES:
            raise TooManyTries()
        try:
            account = next((a for a in _read() if a["username"] == username), None)
        except DamagedFile:
            account = None
        good = account is not None and hmac.compare_digest(_hash(password or "", account["salt"]), account["hash"])
        if not good:
            recent.append(now)
            return None
        _failed.pop(username, None)
        token = secrets.token_urlsafe(32)
        _sessions[token] = (username, now + SESSION_HOURS * 3600)
    return token


def logout(token):
    with _lock:
        _sessions.pop(token or "", None)


def user_for(token):
    """The logged-in account for a login token, or None (unknown, ended, or the account was removed)."""
    if not token:
        return None
    with _lock:
        found = _sessions.get(token)
        if not found:
            return None
        username, expires = found
        if time.time() > expires:
            _sessions.pop(token, None)
            return None
        try:
            account = next((a for a in _read() if a["username"] == username), None)
        except DamagedFile:
            return None
    return _public(account) if account else None


def can_edit(user, area):
    """Admin: everything. Staff: only items in one of their areas (items with no area are the Admin's)."""
    if not user:
        return False
    return user["role"] == "admin" or (bool(area) and area in user["areas"])
