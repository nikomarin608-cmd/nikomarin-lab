# Niko Marin — Small Practical Projects

A small, curated set of practical projects built while learning toward senior-level engineering. Each project is tiny, focused, tested, and runnable on its own. More advanced small projects will be added as learning progresses.

## Projects

- **Telegram Alert Bot** (Python) — RSS subscriptions with deduplication, one-shot price alerts, admin panel, CSV export, SQLite log. 15 tests.
- **Python Health API** — dependency-free health API with hashed-token auth and rate limiting. 5 tests.
- **Rust Safe Parser** — strict parser for untrusted input. 5 tests.
- **Go Health Checker** — concurrent health checks with context timeouts.
- **Web Lab** — responsive RTL page, accessible form, safe DOM rendering, HttpOnly session cookie, CORS allowlist, CSP and security headers. 3 tests.
- **Solidity Escrow** — minimal escrow contract with a reentrancy guard. Learning project; not audited, not for production funds.
- **Resilient Webhook Dispatcher** (Go) — HMAC-signed at-least-once delivery, stable idempotency keys, bounded backoff with jitter, `Retry-After`, circuit breaker, context cancellation, and metrics. 9 race-tested cases.

## Principles

- Small scope, clear README, repeatable tests
- No secrets, no personal data, no production systems
- Security work only in isolated labs or authorized programs
