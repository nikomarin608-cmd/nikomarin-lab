"""Isolated web lab: HTTP, session cookie, CORS allowlist, CSP, OWASP headers. Loopback only."""
from http.server import BaseHTTPRequestHandler
import json, secrets

SESSIONS = {}
ALLOWED_ORIGIN = "http://127.0.0.1:8765"

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.headers.get("Origin") == ALLOWED_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
            self.send_header("Vary", "Origin")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path == "/":
            self._send(200, open(__file__.rsplit("/",1)[0]+"/index.html","rb").read(), "text/html; charset=utf-8")
        elif self.path == "/app.js":
            self._send(200, open(__file__.rsplit("/",1)[0]+"/app.js","rb").read(), "text/javascript")
        elif self.path == "/api/me":
            sid = dict(p.strip().split("=",1) for p in self.headers.get("Cookie","").split(";") if "=" in p).get("sid")
            self._send(200, {"user": SESSIONS.get(sid)})
        else: self._send(404, {"error": "not_found"})
    def do_POST(self):
        if self.path == "/api/login":
            sid = secrets.token_urlsafe(32); SESSIONS[sid] = "nikomarin"
            self._send(200, {"ok": True}, extra={"Set-Cookie": f"sid={sid}; HttpOnly; SameSite=Lax; Path=/"})
        else: self._send(404, {"error": "not_found"})
