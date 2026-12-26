"""Command handling as a pure function: (text, user) -> Reply. No network here,
so every command is unit-testable offline without a real bot token."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Config
from .store import Store

SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,20}$")
MAX_ALERTS_PER_USER = 20

HELP = """🤖 Alert Bot — commands:
/start — welcome
/help — this message
/subscribe — get new RSS items as alerts
/unsubscribe — stop RSS alerts
/price SYMBOL above|below PRICE — e.g. /price BTC above 100000
/myalerts — list your active price alerts
/cancel ID — cancel a price alert
/status — bot status"""

ADMIN_HELP = """
👑 Admin only:
/admin — statistics panel
/export users|price_alerts|events — download CSV
/broadcast TEXT — message all subscribers"""


@dataclass
class Reply:
    text: str
    document: tuple[str, bytes] | None = None   # (filename, content) for CSV export
    broadcast: str | None = None                # send to all subscribers


def handle_command(text: str, user_id: int, username: str,
                   store: Store, config: Config) -> Reply:
    store.upsert_user(user_id, username)
    parts = (text or "").strip().split()
    if not parts:
        return Reply("Send /help to see what I can do.")
    cmd, args = parts[0].split("@")[0].lower(), parts[1:]
    store.log(user_id, "command", cmd)
    admin = config.is_admin(user_id)

    if cmd == "/start":
        return Reply("👋 Welcome! I watch an RSS feed and prices for you.\n\n" + HELP)
    if cmd == "/help":
        return Reply(HELP + (ADMIN_HELP if admin else ""))
    if cmd == "/subscribe":
        store.set_subscribed(user_id, True)
        return Reply("✅ Subscribed. New feed items will arrive here (no duplicates).")
    if cmd == "/unsubscribe":
        store.set_subscribed(user_id, False)
        return Reply("🔕 Unsubscribed from RSS alerts.")
    if cmd == "/status":
        s = store.stats()
        return Reply(f"🟢 Online. Users: {s['users']}, subscribers: {s['subscribers']}, "
                     f"active price alerts: {s['active_alerts']}.")
    if cmd == "/price":
        return _add_price_alert(args, user_id, store)
    if cmd == "/myalerts":
        alerts = store.active_alerts(user_id)
        if not alerts:
            return Reply("No active price alerts. Add one: /price BTC above 100000")
        lines = [f"#{a['id']} {a['symbol']} {a['direction']} {a['threshold']:g}"
                 for a in alerts]
        return Reply("🔔 Your alerts:\n" + "\n".join(lines))
    if cmd == "/cancel":
        if len(args) == 1 and args[0].isdigit() and store.cancel_alert(user_id, int(args[0])):
            return Reply(f"✅ Alert #{args[0]} cancelled.")
        return Reply("Usage: /cancel ID  (see /myalerts)")

    if cmd in ("/admin", "/export", "/broadcast"):
        if not admin:
            store.log(user_id, "admin_denied", cmd)
            return Reply("⛔ Admins only.")
        if cmd == "/admin":
            s = store.stats()
            return Reply("👑 Admin panel\n" + "\n".join(f"{k}: {v}" for k, v in s.items()))
        if cmd == "/export":
            table = args[0] if args else "events"
            try:
                data = store.export_csv(table)
            except ValueError:
                return Reply("Usage: /export users|price_alerts|events")
            return Reply(f"📄 {table}.csv", document=(f"{table}.csv", data))
        message = " ".join(args).strip()
        if not message:
            return Reply("Usage: /broadcast TEXT")
        store.log(user_id, "broadcast", message)
        return Reply("📣 Broadcasting to subscribers.", broadcast=message)

    return Reply("Unknown command. Send /help.")


def _add_price_alert(args: list[str], user_id: int, store: Store) -> Reply:
    if len(args) != 3 or args[1].lower() not in ("above", "below"):
        return Reply("Usage: /price SYMBOL above|below PRICE\nExample: /price BTC above 100000")
    symbol, direction = args[0].upper(), args[1].lower()
    if not SYMBOL_RE.match(symbol):
        return Reply("Invalid symbol (letters/digits, max 20 chars).")
    try:
        threshold = float(args[2].replace(",", ""))
    except ValueError:
        return Reply("Price must be a number, e.g. 100000 or 0.5")
    if threshold <= 0:
        return Reply("Price must be greater than 0.")
    if len(store.active_alerts(user_id)) >= MAX_ALERTS_PER_USER:
        return Reply(f"Limit reached ({MAX_ALERTS_PER_USER} active alerts). Cancel one first.")
    alert_id = store.add_alert(user_id, symbol, direction, threshold)
    return Reply(f"✅ Alert #{alert_id} set: {symbol} {direction} {threshold:g}. "
                 "It fires once, then switches off.")
