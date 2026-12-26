"""Offline tests: no token, no network. Run: python3 -m unittest discover -s tests -v"""
import csv
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from alertbot.config import Config, load_dotenv
from alertbot.core import handle_command
from alertbot.feeds import check_prices, check_rss, parse_rss
from alertbot.store import Store
from alertbot.telegram_api import TelegramAPI

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><guid>a</guid><title>First</title><link>https://x/1</link></item>
<item><guid>b</guid><title>Second</title><link>https://x/2</link></item>
</channel></rss>"""
ADMIN, USER = 1, 42


class BotTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.config = Config(admin_ids=frozenset({ADMIN}),
                             rss_url="https://example.com/feed.xml")

    def cmd(self, text, user=USER, name="alice"):
        return handle_command(text, user, name, self.store, self.config)


class TestCommands(BotTestCase):
    def test_start_and_help(self):
        self.assertIn("Welcome", self.cmd("/start").text)
        self.assertIn("/price", self.cmd("/help").text)
        self.assertNotIn("/broadcast", self.cmd("/help").text)          # hidden from users
        self.assertIn("/broadcast", self.cmd("/help", ADMIN).text)      # shown to admin

    def test_unknown_and_empty(self):
        self.assertIn("/help", self.cmd("/nope").text)
        self.assertIn("/help", self.cmd("").text)
        self.assertIn("Welcome", self.cmd("/start@MyBot").text)         # group mention form

    def test_subscribe_unsubscribe(self):
        self.cmd("/subscribe")
        self.assertEqual(self.store.subscribers(), [USER])
        self.cmd("/unsubscribe")
        self.assertEqual(self.store.subscribers(), [])

    def test_price_alert_validation(self):
        self.assertIn("Usage", self.cmd("/price BTC").text)
        self.assertIn("Usage", self.cmd("/price BTC sideways 5").text)
        self.assertIn("Invalid symbol", self.cmd("/price ');DROP above 5").text)
        self.assertIn("number", self.cmd("/price BTC above abc").text)
        self.assertIn("greater than 0", self.cmd("/price BTC above -5").text)
        self.assertIn("Alert #1", self.cmd("/price btc above 100,000").text)

    def test_myalerts_and_cancel_ownership(self):
        self.cmd("/price ETH below 3000")
        self.assertIn("ETH below 3000", self.cmd("/myalerts").text)
        self.assertIn("Usage", self.cmd("/cancel 1", user=999).text)    # not the owner
        self.assertIn("cancelled", self.cmd("/cancel 1").text)
        self.assertIn("No active", self.cmd("/myalerts").text)

    def test_admin_gate_and_panel(self):
        self.assertIn("Admins only", self.cmd("/admin").text)
        self.assertIn("Admins only", self.cmd("/export users").text)
        self.assertIn("Admins only", self.cmd("/broadcast hi").text)
        self.assertIn("users:", self.cmd("/admin", ADMIN).text)
        reply = self.cmd("/broadcast hello all", ADMIN)
        self.assertEqual(reply.broadcast, "hello all")

    def test_export_csv(self):
        self.cmd("/start")
        reply = self.cmd("/export users", ADMIN)
        name, data = reply.document
        self.assertEqual(name, "users.csv")
        rows = list(csv.reader(io.StringIO(data.decode())))
        self.assertEqual(rows[0][0], "user_id")
        self.assertIn(str(USER), [r[0] for r in rows[1:]])
        self.assertIn("Usage", self.cmd("/export secrets", ADMIN).text)  # allow-list


class TestFeeds(BotTestCase):
    def test_parse_rss(self):
        items = parse_rss(RSS)
        self.assertEqual([i["title"] for i in items], ["First", "Second"])

    def test_rss_dedup(self):
        self.cmd("/subscribe")
        first = check_rss(self.store, lambda url: RSS, self.config.rss_url)
        self.assertEqual(len(first), 2)
        self.assertEqual(first[0][0], [USER])
        second = check_rss(self.store, lambda url: RSS, self.config.rss_url)
        self.assertEqual(second, [])                                     # deduplicated

    def test_rss_no_url_noop(self):
        self.assertEqual(check_rss(self.store, lambda url: RSS, ""), [])

    def test_price_alert_fires_once(self):
        self.cmd("/price BTC above 100000")
        self.assertEqual(check_prices(self.store, lambda s: 99000.0), [])
        fired = check_prices(self.store, lambda s: 101500.0)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0][0], USER)
        self.assertIn("101500", fired[0][1])
        self.assertEqual(check_prices(self.store, lambda s: 200000.0), [])  # once only

    def test_price_below_and_fetch_error_isolated(self):
        self.cmd("/price ETH below 3000")
        self.cmd("/price BAD above 1")
        def fetch(symbol):
            if symbol == "BAD":
                raise RuntimeError("api down")
            return 2500.0
        fired = check_prices(self.store, fetch)
        self.assertEqual([u for u, _ in fired], [USER])                  # ETH still fired
        self.assertEqual(len(self.store.active_alerts()), 1)             # BAD stays active


class TestConfigAndApi(unittest.TestCase):
    def test_dotenv_parsing(self):
        import tempfile, os
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write('# comment\nBOT_TOKEN=abc:123\nADMIN_IDS=1, 2\nEMPTY=\n')
            path = f.name
        try:
            values = load_dotenv(path)
            self.assertEqual(values["BOT_TOKEN"], "abc:123")
            self.assertEqual(load_dotenv("/nonexistent/.env"), {})
        finally:
            os.unlink(path)

    def test_api_with_fake_transport(self):
        calls = []
        def fake(url, body, content_type):
            calls.append((url, body, content_type))
            return {"ok": True, "result": {"message_id": 7}}
        api = TelegramAPI("TESTTOKEN", transport=fake)
        api.send_message(42, "hi")
        self.assertIn("/botTESTTOKEN/sendMessage", calls[0][0])
        api.send_document(42, "users.csv", b"a,b\n1,2\n")
        self.assertIn("multipart/form-data", calls[1][2])
        self.assertIn(b"users.csv", calls[1][1])

    def test_api_requires_token_and_surfaces_errors(self):
        with self.assertRaises(ValueError):
            TelegramAPI("")
        api = TelegramAPI("T", transport=lambda *a: {"ok": False, "description": "bad"})
        with self.assertRaises(RuntimeError):
            api.send_message(1, "x")


if __name__ == "__main__":
    unittest.main()
