#!/usr/bin/env python3
"""Offline demo: simulates a chat + RSS/price checks. No token, no network.
Run: python3 demo.py   (this is the sample output shown in the README)"""
from alertbot.config import Config
from alertbot.core import handle_command
from alertbot.feeds import check_prices, check_rss
from alertbot.store import Store

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>News</title>
<item><guid>1</guid><title>Bitcoin breaks resistance</title><link>https://example.com/1</link></item>
<item><guid>2</guid><title>New Python release</title><link>https://example.com/2</link></item>
</channel></rss>"""


def main() -> None:
    store = Store(":memory:")
    config = Config(admin_ids=frozenset({1}), rss_url="https://example.com/feed.xml")
    script = [
        (42, "alice", "/start"), (42, "alice", "/subscribe"),
        (42, "alice", "/price BTC above 100000"), (42, "alice", "/myalerts"),
        (42, "alice", "/admin"),                    # denied: not an admin
        (1, "boss", "/admin"), (1, "boss", "/export events"),
    ]
    for user_id, name, text in script:
        reply = handle_command(text, user_id, name, store, config)
        print(f"\n[{name}] {text}\n[bot] {reply.text}")
        if reply.document:
            print(f"      📎 {reply.document[0]} ({len(reply.document[1])} bytes)")

    print("\n--- RSS check #1 (new items) ---")
    for chat_ids, msg in check_rss(store, lambda url: RSS, config.rss_url):
        print(f"-> {chat_ids}: {msg}")
    print("--- RSS check #2 (same feed: deduplicated, nothing sent) ---")
    print(check_rss(store, lambda url: RSS, config.rss_url) or "(nothing)")

    print("\n--- Price check: BTC = 101500 (alert fires once) ---")
    print(check_prices(store, lambda symbol: 101500.0))
    print("--- Price check again (already fired: nothing) ---")
    print(check_prices(store, lambda symbol: 102000.0) or "(nothing)")


if __name__ == "__main__":
    main()
