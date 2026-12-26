"""Stdlib health-check API core: auth, rate limit, typed results. No network in tests."""
from __future__ import annotations
import hashlib, hmac, time
from dataclasses import dataclass, field

@dataclass
class RateLimiter:
    limit: int; window: float; hits: dict[str, list[float]] = field(default_factory=dict)
    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        q = [t for t in self.hits.get(key, []) if now - t < self.window]
        if len(q) >= self.limit:
            self.hits[key] = q; return False
        q.append(now); self.hits[key] = q; return True

def token_ok(given: str, expected_hash_hex: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(given.encode()).hexdigest(), expected_hash_hex)

@dataclass(frozen=True)
class Check: name: str; ok: bool; latency_ms: float; detail: str = ""

def summarize(checks: list[Check]) -> dict:
    return {"ok": all(c.ok for c in checks), "total": len(checks),
            "failed": [c.name for c in checks if not c.ok],
            "p95_ms": sorted(c.latency_ms for c in checks)[max(0, int(len(checks)*.95)-1)] if checks else 0}

class Api:
    def __init__(self, token_hash: str, limiter: RateLimiter): self.h, self.l = token_hash, limiter
    def handle(self, token: str, client: str, checks: list[Check], now=None) -> tuple[int, dict]:
        if not token_ok(token, self.h): return 401, {"error": "unauthorized"}
        if not self.l.allow(client, now): return 429, {"error": "rate_limited"}
        s = summarize(checks); return (200 if s["ok"] else 503), s
