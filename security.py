"""
security.py - one guard in front of every web request (no extra libraries).

What it blocks:
1. DNS rebinding: a trick website pretending to be "localhost". Only real addresses
   (localhost or a plain IP like 10.0.0.5) are accepted in the Host header.
2. Cross-site requests: another website open in the laptop's browser secretly sending
   POST/DELETE requests to this app (for example turning Privacy mode off).
3. Huge uploads that could fill the disk or memory.
4. One phone spamming the AI help desk (ask / voice / speak) and slowing it for everyone.
It also adds safe browser headers to every reply (no framing, no MIME guessing, no referrer).

The "public door" (public_link.py): phones outside the college Wi-Fi reach the app through a Cloudflare
tunnel, which connects to a second port that listens on this laptop only (127.0.0.1:8001). Everything that
comes in on that port is treated as a visitor from the internet, never as "this laptop":
- its real phone address comes from Cloudflare's CF-Connecting-IP header (only trusted on that port),
- it can never open the Admin page, staff logins, the QR, the debug tools or the camera video,
- its replies are gzip-compressed, so the laptop's mobile hotspot sends fewer bytes.
"""

import ipaddress
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware

LOCAL_IPS = ("127.0.0.1", "::1")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_BODY_BYTES = 64_000                       # questions, notices, plans are tiny
MAX_VOICE_BYTES = 12_000_000                  # a voice recording (app reads at most 10 MB)
LIMITED_PATHS = ("/api/ask", "/api/voice", "/api/speak", "/api/feedback")
LIMIT_PER_MINUTE = 30                         # per phone; the laptop itself is never limited
SAFE_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]
PUBLIC_FLAG = "smart_campus_public"          # set on every request that came in through the public door
PUBLIC_HOST_ENDINGS = (".trycloudflare.com",)  # Cloudflare's free "quick tunnel" addresses
# Never reachable through the public door (also refused inside app.py; this is the second lock).
PUBLIC_BLOCKED = ("/admin", "/video/", "/debug/", "/api/qr", "/api/public_link", "/api/login", "/api/logout",
                  "/api/me", "/api/staff", "/api/privacy", "/api/ghost", "/api/alert", "/api/buzzer")
PUBLIC_STATIC_CACHE = [(b"cache-control", b"public, max-age=3600")]   # page files: style, scripts, fonts
# Documents may be shown inside our own "cited passage" page (same site only); every other reply: no framing at all.
DOCUMENT_HEADERS = [h if h[0] != b"x-frame-options" else (b"x-frame-options", b"SAMEORIGIN") for h in SAFE_HEADERS]


def _host_name(host_header):
    """'10.0.0.5:8000' -> '10.0.0.5', '[::1]:8000' -> '::1', 'localhost' -> 'localhost'."""
    try:
        return (urlsplit("//" + host_header).hostname or "").lower()
    except ValueError:
        return ""


def _is_allowed_host(host_header, public=False, public_hosts=()):
    name = _host_name(host_header)
    if public:                                # the public door answers only to the tunnel's own address
        return bool(name) and (name.endswith(PUBLIC_HOST_ENDINGS) or name in public_hosts)
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)            # any plain IP address is fine; made-up names are not
        return True
    except ValueError:
        return False


class BodyTooLarge(HTTPException):
    """Raised while the app reads a request body that grows past the limit (FastAPI turns it into a 413 reply)."""
    def __init__(self):
        super().__init__(status_code=413, detail="Upload too large.")


def _size_limit(path):
    return MAX_VOICE_BYTES if path in ("/api/voice", "/api/documents") else MAX_BODY_BYTES


def _capped(receive, limit):
    """Counts the body bytes as the app reads them. Needed because a request sent in pieces ("chunked") has no
    Content-Length to check first: without this, one request could push 40 MB into memory."""
    seen = 0

    async def capped_receive():
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > limit:
                raise BodyTooLarge()
        return message
    return capped_receive


def _visitor_ip(headers):
    """The phone's real address, as Cloudflare reports it. Never "this laptop", whatever the header says."""
    ip = headers.get("cf-connecting-ip", "").strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return "internet"
    return "internet" if ip in LOCAL_IPS else ip


class SecurityGuard:
    def __init__(self, app, public_port=None, public_hosts=()):
        self.app = app
        self.public_app = GZipMiddleware(app, minimum_size=600)   # smaller replies over the mobile hotspot
        self.public_port = public_port
        self.public_hosts = {h.lower() for h in public_hosts}
        self.recent = defaultdict(deque)      # phone IP -> times of its recent AI requests (memory only)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        client_ip = (scope.get("client") or ("", 0))[0]
        host = headers.get("host", "")
        public = bool(self.public_port) and (scope.get("server") or ("", 0))[1] == self.public_port
        if public:
            client_ip = _visitor_ip(headers)
            scope["client"] = (client_ip, 0)  # so the app never mistakes a visitor for this laptop
            scope[PUBLIC_FLAG] = True

        problem = None
        if not _is_allowed_host(host, public, self.public_hosts):
            problem = (400, "Please open this app by its IP address or localhost.")
        elif public and path.startswith(PUBLIC_BLOCKED):
            problem = (404, "Not available over the internet link.")
        elif method in UNSAFE_METHODS and not self._same_site(headers, host):
            problem = (403, "Requests from other websites are blocked.")
        elif self._too_big(headers, path):
            problem = (413, "Upload too large.")
        elif path in LIMITED_PATHS and client_ip not in LOCAL_IPS and self._over_limit(client_ip):
            problem = (429, "Too many questions from this device. Please wait a minute.")

        if problem:
            return await self._reply(send, *problem)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = DOCUMENT_HEADERS if path.startswith("/documents/") else SAFE_HEADERS
                if public and path.startswith("/static/"):
                    extra = extra + PUBLIC_STATIC_CACHE   # Cloudflare / the phone keep a copy: less hotspot data
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        if method in UNSAFE_METHODS:
            receive = _capped(receive, _size_limit(path))
        return await (self.public_app if public else self.app)(scope, receive, send_with_headers)

    @staticmethod
    def _same_site(headers, host):
        if headers.get("sec-fetch-site") == "cross-site":
            return False
        origin = headers.get("origin")
        if origin and origin != "null":
            return urlsplit(origin).netloc.lower() == host.lower()
        return origin != "null"

    @staticmethod
    def _too_big(headers, path):
        try:
            size = int(headers.get("content-length", "0") or 0)
        except ValueError:
            return True
        return size > _size_limit(path)

    def _over_limit(self, client_ip):
        now = time.monotonic()
        times = self.recent[client_ip]
        while times and now - times[0] > 60:
            times.popleft()
        if len(times) >= LIMIT_PER_MINUTE:
            return True
        times.append(now)
        if len(self.recent) > 500:            # forget devices idle for a minute, so memory stays small
            for ip in [ip for ip, t in self.recent.items() if not t or now - t[-1] > 60]:
                del self.recent[ip]
        return False

    @staticmethod
    async def _reply(send, status, text):
        body = ('{"detail": "%s"}' % text).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())] + SAFE_HEADERS})
        await send({"type": "http.response.body", "body": body})
