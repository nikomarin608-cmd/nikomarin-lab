#!/usr/bin/env python3
"""Entry point: long-poll Telegram, dispatch commands, run periodic checks.

Usage:  cp .env.example .env   # fill in BOT_TOKEN etc.
        python3 bot.py
"""
from __future__ import annotations

import logging
import time

from alertbot.config import Config
from alertbot.core import handle_command
from alertbot.feeds import check_prices, check_rss, http_get_text, make_price_fetcher
from alertbot.store import Store
from alertbot.telegram_api import TelegramAPI

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("alertbot")


def run(config: Config) -> None:
    store = Store(config.db_path)
    api = TelegramAPI(config.bot_token)
    fetch_price = make_price_fetcher(config.price_api_url) if config.price_api_url else None
    offset, last_check = 0, 0.0
    log.info("Bot started (admins=%s, rss=%s, price_api=%s)",
             sorted(config.admin_ids), bool(config.rss_url), bool(fetch_price))

    while True:
        try:
            for update in api.get_updates(offset):
                offset = update["update_id"] + 1
                msg = update.get("message") or {}
                chat_id = (msg.get("chat") or {}).get("id")
                user = msg.get("from") or {}
                if chat_id is None or "text" not in msg:
                    continue
                reply = handle_command(msg["text"], user.get("id", chat_id),
                                       user.get("username", ""), store, config)
                if reply.document:
                    api.send_document(chat_id, reply.document[0], reply.document[1],
                                      caption=reply.text)
                else:
                    api.send_message(chat_id, reply.text)
                if reply.broadcast:
                    for sub in store.subscribers():
                        api.send_message(sub, reply.broadcast)

            if time.time() - last_check >= config.check_interval:
                last_check = time.time()
                for chat_ids, text in check_rss(store, http_get_text, config.rss_url):
                    for chat_id in chat_ids:
                        api.send_message(chat_id, text)
                if fetch_price:
                    for user_id, text in check_prices(store, fetch_price):
                        api.send_message(user_id, text)
        except KeyboardInterrupt:
            log.info("Stopped.")
            return
        except Exception:
            log.exception("Loop error; retrying in 5s")
            time.sleep(5)


if __name__ == "__main__":
    run(Config.from_env())
