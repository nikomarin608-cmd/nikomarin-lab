import threading, unittest, urllib.request, json
from http.server import HTTPServer
from server import Handler

class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 8765), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()
    def get(self, path, headers=None):
        req = urllib.request.Request("http://127.0.0.1:8765"+path, headers=headers or {})
        return urllib.request.urlopen(req, timeout=5)
    def test_page_and_headers(self):
        r = self.get("/"); body = r.read().decode()
        self.assertIn('dir="rtl"', body)
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
    def test_cors_allowlist(self):
        r = self.get("/api/me", {"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8765")
        r2 = self.get("/api/me", {"Origin": "https://evil.example"})
        self.assertIsNone(r2.headers.get("Access-Control-Allow-Origin"))
    def test_session_flow(self):
        req = urllib.request.Request("http://127.0.0.1:8765/api/login", data=b"", method="POST")
        r = urllib.request.urlopen(req, timeout=5)
        cookie = r.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie); self.assertIn("SameSite=Lax", cookie)
        me = json.load(self.get("/api/me", {"Cookie": cookie.split(";")[0]}))
        self.assertEqual(me["user"], "nikomarin")
        guest = json.load(self.get("/api/me"))
        self.assertIsNone(guest["user"])
if __name__ == "__main__": unittest.main()
