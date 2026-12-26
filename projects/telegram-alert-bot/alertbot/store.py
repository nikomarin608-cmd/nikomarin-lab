"""SQLite storage: users, price alerts, seen RSS items (dedup), event log."""
from __future__ import annotations

import csv
import hashlib
import io
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT DEFAULT '',
  subscribed INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS price_alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  symbol TEXT NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('above','below')),
  threshold REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL, triggered_at INTEGER);
CREATE TABLE IF NOT EXISTS seen_items(
  item_hash TEXT PRIMARY KEY, title TEXT, seen_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,
  user_id INTEGER, action TEXT NOT NULL, detail TEXT DEFAULT '');
"""


class Store:
    def __init__(self, db_path: str = ":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # -- users / subscriptions -------------------------------------------
    def upsert_user(self, user_id: int, username: str = "") -> None:
        self.db.execute(
            "INSERT INTO users(user_id, username, created_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username",
            (user_id, username, int(time.time())))
        self.db.commit()

    def set_subscribed(self, user_id: int, subscribed: bool) -> None:
        self.upsert_user(user_id)
        self.db.execute("UPDATE users SET subscribed=? WHERE user_id=?",
                        (int(subscribed), user_id))
        self.db.commit()

    def subscribers(self) -> list[int]:
        return [r[0] for r in self.db.execute(
            "SELECT user_id FROM users WHERE subscribed=1 ORDER BY user_id")]

    # -- price alerts ------------------------------------------------------
    def add_alert(self, user_id: int, symbol: str, direction: str,
                  threshold: float) -> int:
        cur = self.db.execute(
            "INSERT INTO price_alerts(user_id,symbol,direction,threshold,created_at)"
            " VALUES(?,?,?,?,?)",
            (user_id, symbol.upper(), direction, threshold, int(time.time())))
        self.db.commit()
        return int(cur.lastrowid)

    def active_alerts(self, user_id: int | None = None) -> list[sqlite3.Row]:
        if user_id is None:
            return list(self.db.execute(
                "SELECT * FROM price_alerts WHERE active=1 ORDER BY id"))
        return list(self.db.execute(
            "SELECT * FROM price_alerts WHERE active=1 AND user_id=? ORDER BY id",
            (user_id,)))

    def cancel_alert(self, user_id: int, alert_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE price_alerts SET active=0 WHERE id=? AND user_id=? AND active=1",
            (alert_id, user_id))
        self.db.commit()
        return cur.rowcount > 0

    def mark_triggered(self, alert_id: int) -> None:
        """Deactivate after firing once -> an alert can never spam (dedup)."""
        self.db.execute(
            "UPDATE price_alerts SET active=0, triggered_at=? WHERE id=?",
            (int(time.time()), alert_id))
        self.db.commit()

    # -- RSS dedup ----------------------------------------------------------
    @staticmethod
    def item_hash(guid: str, link: str, title: str) -> str:
        return hashlib.sha256(f"{guid}|{link}|{title}".encode()).hexdigest()

    def filter_new_items(self, items: list[dict]) -> list[dict]:
        """Return only items never seen before, and record them as seen."""
        new = []
        for item in items:
            h = self.item_hash(item.get("guid", ""), item.get("link", ""),
                               item.get("title", ""))
            cur = self.db.execute(
                "INSERT OR IGNORE INTO seen_items(item_hash,title,seen_at)"
                " VALUES(?,?,?)", (h, item.get("title", ""), int(time.time())))
            if cur.rowcount:
                new.append(item)
        self.db.commit()
        return new

    # -- log / stats / export ------------------------------------------------
    def log(self, user_id: int | None, action: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO events(ts,user_id,action,detail) VALUES(?,?,?,?)",
                        (int(time.time()), user_id, action, detail[:500]))
        self.db.commit()

    def stats(self) -> dict[str, int]:
        q = lambda sql: int(self.db.execute(sql).fetchone()[0])  # noqa: E731
        return {
            "users": q("SELECT COUNT(*) FROM users"),
            "subscribers": q("SELECT COUNT(*) FROM users WHERE subscribed=1"),
            "active_alerts": q("SELECT COUNT(*) FROM price_alerts WHERE active=1"),
            "triggered_alerts": q(
                "SELECT COUNT(*) FROM price_alerts WHERE triggered_at IS NOT NULL"),
            "seen_items": q("SELECT COUNT(*) FROM seen_items"),
            "events": q("SELECT COUNT(*) FROM events"),
        }

    def export_csv(self, table: str) -> bytes:
        """CSV export for the admin panel. Table name is allow-listed."""
        if table not in ("users", "price_alerts", "events"):
            raise ValueError(f"export not allowed for table: {table}")
        rows = self.db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        if rows:
            writer.writerow(rows[0].keys())
            writer.writerows([tuple(r) for r in rows])
        return buf.getvalue().encode("utf-8")
