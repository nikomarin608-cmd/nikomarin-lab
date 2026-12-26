"""RSS parsing + price/RSS checkers. Fetchers are injected -> fully testable offline."""
from __future__ import annotations

import json
import urllib.request
import xml.etree.ElementTree as ET
from typing import Callable

from .store import Store


def parse_rss(xml_text: str) -> list[dict]:
    """Parse RSS 2.0 (and basic Atom) into [{guid,title,link}] dicts."""
    root = ET.fromstring(xml_text)
    items = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields = {}
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "link" and child.get("href"):      # Atom style
                fields["link"] = child.get("href", "")
            elif child.text:
                fields[tag] = child.text.strip()
        items.append({
            "guid": fields.get("guid") or fields.get("id", ""),
            "title": fields.get("title", "(no title)"),
            "link": fields.get("link", ""),
        })
    return items


def http_get_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "alertbot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (admin-configured URL)
        return resp.read().decode("utf-8", errors="replace")


def make_price_fetcher(url_template: str) -> Callable[[str], float]:
    """Build a price fetcher for a JSON endpoint like {"price": 123.4}."""
    def fetch(symbol: str) -> float:
        data = json.loads(http_get_text(url_template.format(symbol=symbol)))
        return float(data["price"])
    return fetch


def check_rss(store: Store, fetch_text: Callable[[str], str],
              rss_url: str) -> list[tuple[list[int], str]]:
    """Return [(subscriber_ids, message)] for new items only (deduplicated)."""
    if not rss_url:
        return []
    new_items = store.filter_new_items(parse_rss(fetch_text(rss_url)))
    subscribers = store.subscribers()
    out = []
    for item in new_items:
        msg = f"📰 {item['title']}"
        if item["link"]:
            msg += f"\n{item['link']}"
        store.log(None, "rss_alert", item["title"])
        if subscribers:
            out.append((subscribers, msg))
    return out


def check_prices(store: Store,
                 fetch_price: Callable[[str], float]) -> list[tuple[int, str]]:
    """Return [(user_id, message)] for alerts whose threshold was crossed.

    Each alert fires at most once: it is deactivated when triggered.
    A failing symbol never blocks the others.
    """
    fired: list[tuple[int, str]] = []
    prices: dict[str, float | None] = {}
    for alert in store.active_alerts():
        symbol = alert["symbol"]
        if symbol not in prices:
            try:
                prices[symbol] = fetch_price(symbol)
            except Exception as exc:  # network/API error for this symbol only
                prices[symbol] = None
                store.log(None, "price_fetch_error", f"{symbol}: {exc}")
        price = prices[symbol]
        if price is None:
            continue
        crossed = (price >= alert["threshold"] if alert["direction"] == "above"
                   else price <= alert["threshold"])
        if crossed:
            store.mark_triggered(alert["id"])
            msg = (f"🔔 {symbol} is now {price:g} "
                   f"({alert['direction']} {alert['threshold']:g})")
            store.log(alert["user_id"], "price_alert_fired", msg)
            fired.append((alert["user_id"], msg))
    return fired
