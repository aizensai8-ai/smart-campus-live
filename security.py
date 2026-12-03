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
"""

import ipaddress
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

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
# Documents may be shown inside our own "cited passage" page (same site only); every other reply: no framing at all.
DOCUMENT_HEADERS = [h if h[0] != b"x-frame-options" else (b"x-frame-options", b"SAMEORIGIN") for h in SAFE_HEADERS]


def _host_name(host_header):
    """'10.0.0.5:8000' -> '10.0.0.5', '[::1]:8000' -> '::1', 'localhost' -> 'localhost'."""
    try:
        return (urlsplit("//" + host_header).hostname or "").lower()
    except ValueError:
        return ""


def _is_allowed_host(host_header):
    name = _host_name(host_header)
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)            # any plain IP address is fine; made-up names are not
        return True
    except ValueError:
        return False


class SecurityGuard:
    def __init__(self, app):
        self.app = app
        self.recent = defaultdict(deque)      # phone IP -> times of its recent AI requests (memory only)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        client_ip = (scope.get("client") or ("", 0))[0]
        host = headers.get("host", "")

        problem = None
        if not _is_allowed_host(host):
            problem = (400, "Please open this app by its IP address or localhost.")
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
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        return await self.app(scope, receive, send_with_headers)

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
        return size > (MAX_VOICE_BYTES if path in ("/api/voice", "/api/documents") else MAX_BODY_BYTES)

    def _over_limit(self, client_ip):
        now = time.monotonic()
        times = self.recent[client_ip]
        while times and now - times[0] > 60:
            times.popleft()
        if len(times) >= LIMIT_PER_MINUTE:
            return True
        times.append(now)
        if len(self.recent) > 500:            # forget idle devices so memory stays small
            for ip in [ip for ip, t in self.recent.items() if not t]:
                del self.recent[ip]
        return False

    @staticmethod
    async def _reply(send, status, text):
        body = ('{"detail": "%s"}' % text).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())] + SAFE_HEADERS})
        await send({"type": "http.response.body", "body": body})
