"""
public_link.py - lets phones on ANY network (home Wi-Fi, a friend's hotspot, mobile data) open the dashboard.

How it works, in plain words:
- This laptop starts "cloudflared" (Cloudflare's free tunnel program, no account needed).
- cloudflared makes ONE outgoing connection from this laptop to Cloudflare and gets a random https address,
  like https://quiet-river-1234.trycloudflare.com
- A phone anywhere opens that address. Cloudflare passes the request down the tunnel to this laptop.
  So the phones never join the laptop's hotspot: only this laptop uses its own mobile data.
- The tunnel reaches only the "public door" (127.0.0.1:8001), which can never be Admin and never streams
  camera video (see security.py). Port 8000 (this laptop + the college Wi-Fi) works exactly as before.

Privacy: requests from remote phones (the page, live counts, notices, questions to Bella and her answers) pass
through Cloudflare. Camera video, the Admin page and staff logins never do. It is OFF until the laptop turns
it on (Phone QR button), and it stops when the app stops. The address changes every time it starts.
"""

import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
ERROR_RE = re.compile(r"(?:^|\s)ERR\s+(.*)")       # "2026-12-04T05:57:36Z ERR <reason>"
_KNOWN_PLACES = [
    Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
    Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
]

_lock = threading.Lock()
_proc = None
_state = {"status": "off", "url": "", "error": ""}   # status: off / starting / on / error
CHECK_SECONDS = 90                                  # a brand-new address can take up to a minute to work


_job = None                                         # Windows "job": closes cloudflared together with this app


def _tie_to_this_app(proc):
    """Windows: if this app ends in ANY way (Ctrl + C, the window's X, a crash), Windows also ends cloudflared,
    so a tunnel is never left running on its own. Uses only Windows' built-in kernel32 (no extra library)."""
    global _job
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("user_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                        ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("procs", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6), ("proc_mem", ctypes.c_size_t),
                        ("job_mem", ctypes.c_size_t), ("peak_proc_mem", ctypes.c_size_t),
                        ("peak_job_mem", ctypes.c_size_t)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if _job is None:
            job = kernel32.CreateJobObjectW(None, None)
            info = Extended()
            info.basic.flags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return
            _job = job                         # kept open until this app ends; then Windows closes the job
        kernel32.AssignProcessToJobObject(_job, int(proc._handle))
    except Exception as error:                # never stop the tunnel from starting because of this
        print(f"[Public link] Note: could not tie cloudflared to this app ({error}). Stop the app with Ctrl + C.")


def find_cloudflared():
    found = shutil.which("cloudflared")
    if found:
        return found
    for place in _KNOWN_PLACES:
        if place.exists():
            return str(place)
    return None


def status():
    with _lock:
        if _proc is not None and _proc.poll() is not None and _state["status"] in ("starting", "on"):
            _state.update(status="error", url="", error=_state["error"] or "The tunnel stopped.")
        return dict(_state, installed=bool(find_cloudflared()))


def _set(**changes):
    with _lock:
        _state.update(changes)


def _reachable(url):
    try:
        request = urllib.request.Request(url + "/api/status", headers={"User-Agent": "SmartCampusLive-linkcheck"})
        with urllib.request.urlopen(request, timeout=8) as reply:
            return reply.status == 200
    except OSError:
        return False


def _confirm(proc, url):
    """Shows "on" only once the link really opens through Cloudflare (a new address needs a few seconds to
    appear on the internet; a phone that scans too early would see "site can't be reached")."""
    time.sleep(3)
    deadline = time.monotonic() + CHECK_SECONDS
    while time.monotonic() < deadline and _proc is proc and proc.poll() is None:
        if _reachable(url):
            break
        time.sleep(3)
    with _lock:
        if _proc is proc and proc.poll() is None and _state["status"] == "starting":
            _state.update(status="on", error="")
            print(f"[Public link] ON: {url}  (phones on any network can open it)")


def _watch(proc):
    """Reads cloudflared's messages: picks out the https address and the "connected" line. Nothing is saved."""
    url, last_error, checking = "", "", False
    for line in proc.stderr:
        found = URL_RE.search(line)
        if found and not url:
            url = found.group(0)
            _set(url=url)
        if "Registered tunnel connection" in line and url and not checking:   # cloudflared opens 4 of these
            checking = True
            threading.Thread(target=_confirm, args=(proc, url), daemon=True).start()
        elif ERROR_RE.search(line):
            last_error = ERROR_RE.search(line).group(1).strip()[:160]
    proc.wait()
    with _lock:
        if _proc is proc:                      # it stopped by itself (not by stop())
            if _state["status"] == "starting":
                reason = last_error or "Could not reach Cloudflare. Is this laptop connected to the internet?"
                _state.update(status="error", url="", error=reason)
            elif _state["status"] == "on":
                _state.update(status="error", url="", error="The tunnel stopped. Turn it on again.")
    print("[Public link] OFF")


def start(public_port):
    """Starts the tunnel to the public door. Returns at once; status() says "on" once the link really works (10-60 seconds)."""
    global _proc
    exe = find_cloudflared()
    if not exe:
        _set(status="error", url="", error="cloudflared is not installed on this laptop.")
        return status()
    with _lock:
        if _proc is not None and _proc.poll() is None:
            return dict(_state, installed=True)
        _state.update(status="starting", url="", error="")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        _proc = subprocess.Popen(
            [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{int(public_port)}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=flags)
        _tie_to_this_app(_proc)
        threading.Thread(target=_watch, args=(_proc,), daemon=True).start()
    print("[Public link] Starting the Cloudflare tunnel...")
    return status()


def stop():
    global _proc
    with _lock:
        proc, _proc = _proc, None
        _state.update(status="off", url="", error="")
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return status()
