# Telegram Alert Bot 🤖🔔

A small, production-shaped Telegram bot: **RSS alerts + price alerts**, with
deduplication, an admin panel, CSV export and SQLite logging.
**Zero dependencies** — Python 3.10+ standard library only, so it runs anywhere
with a single command and nothing to install.

> Portfolio sample for freelance gigs (simple Telegram bots). No real token is
> included; configuration comes from `.env`.

## Features

- `/start`, `/help`, `/status`
- `/subscribe` / `/unsubscribe` — new RSS items pushed to subscribers,
  **deduplicated** (each item is sent exactly once, tracked by hash in SQLite)
- `/price BTC above 100000` — one-shot price alert (fires once, then switches
  off, so it can never spam); `/myalerts`, `/cancel ID`
- 👑 Admin panel (admin IDs only): `/admin` statistics,
  `/export users|price_alerts|events` → CSV file, `/broadcast TEXT`
- SQLite storage: users, alerts, seen items, full event log
- Input validation, parameterized SQL, admin-only feed URL (no user SSRF),
  per-symbol error isolation (one failing price API never blocks the rest)

## Run it

```bash
cp .env.example .env     # fill in BOT_TOKEN (from @BotFather) and ADMIN_IDS
python3 bot.py
```

That's it — no `pip install`, no virtualenv needed.

## Try it without a token (offline demo)

```bash
python3 demo.py          # simulated chat + RSS/price checks, no network
python3 -m unittest discover -s tests -v   # 15 offline tests
```

Sample output: see [`sample-output.txt`](sample-output.txt). Excerpt:

```
[alice] /price BTC above 100000
[bot] ✅ Alert #1 set: BTC above 100000. It fires once, then switches off.

[alice] /admin
[bot] ⛔ Admins only.

--- RSS check #2 (same feed: deduplicated, nothing sent) ---
(nothing)

--- Price check: BTC = 101500 (alert fires once) ---
[(42, '🔔 BTC is now 101500 (above 100000)')]
```

## Design notes

- Command handling is a **pure function** `(text, user) -> Reply`
  (`alertbot/core.py`) — every command is unit-tested offline, no token needed.
- Network fetchers (RSS, prices, Telegram transport) are **injected**, so tests
  use fakes and the real wiring lives only in `bot.py`.
- The Telegram client is a thin stdlib `urllib` wrapper over the Bot API
  (long polling + multipart document upload) — easy to swap for
  aiogram / python-telegram-bot if a client prefers a framework.

## Layout

```
bot.py                  entry point: polling loop + periodic checks
demo.py                 offline demo (sample output)
alertbot/config.py      .env parsing, admin list
alertbot/core.py        command handling (pure, testable)
alertbot/feeds.py       RSS parsing, RSS/price checkers with dedup
alertbot/store.py       SQLite: users, alerts, seen items, event log, CSV export
alertbot/telegram_api.py  Bot API client (injectable transport)
tests/test_alertbot.py  15 offline tests (unittest, stdlib)
```
