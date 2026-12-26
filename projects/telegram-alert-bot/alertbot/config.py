"""Configuration from environment / .env file. No secrets in code."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file (stdlib only, no dependency)."""
    values: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return values
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Config:
    bot_token: str = ""
    admin_ids: frozenset[int] = field(default_factory=frozenset)
    rss_url: str = ""                 # set by admin only -> no user SSRF
    price_api_url: str = ""           # template containing {symbol}, JSON {"price": N}
    db_path: str = "alertbot.db"
    check_interval: int = 60          # seconds between RSS/price checks

    @classmethod
    def from_env(cls, dotenv_path: str | Path = ".env") -> "Config":
        env = {**load_dotenv(dotenv_path), **os.environ}  # real env wins
        admins = frozenset(
            int(x) for x in env.get("ADMIN_IDS", "").replace(";", ",").split(",")
            if x.strip().lstrip("-").isdigit()
        )
        return cls(
            bot_token=env.get("BOT_TOKEN", ""),
            admin_ids=admins,
            rss_url=env.get("RSS_URL", ""),
            price_api_url=env.get("PRICE_API_URL", ""),
            db_path=env.get("DB_PATH", "alertbot.db"),
            check_interval=max(10, int(env.get("CHECK_INTERVAL", "60") or 60)),
        )

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids
