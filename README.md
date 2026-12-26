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
- **Rust Token Bucket** — thread-safe per-key rate limiter, injectable monotonic clock, bounded key set, drift-free refill math. 18 tests + doctest.
- **Python Job Queue** — dependency-free asyncio queue: bounded concurrency, priority, timeouts, backoff retry with jitter, dead-letter list, graceful drain. 14 tests.
- **TypeScript Event Bus** — strongly-typed event map, `once`, wildcard listeners, async error isolation, max-listener hook. 19 tests.
- **SQL Double-Entry Ledger** — balanced-entry trigger guard, sealed-entry immutability, idempotency keys, trial-balance views. 7 tests.
- **C++ LRU Cache** — header-only thread-safe LRU with per-entry TTL and injectable clock. 18 checks, ASan/UBSan clean.
- **Java Circuit Breaker** — circuit breaker + bulkhead, injectable clock, bounded half-open probes, virtual-thread concurrency. 48 checks.
- **PHP Secure Auth** — hashed sessions, login rate limiting, remember-me rotation with theft detection, CSRF. 20 checks.
- **Solidity Merkle Airdrop** — bitmap claims, sorted-pair Merkle proofs, deadline sweep, reentrancy guard. 16 checks. Learning project; not audited, not for production funds.
- **Python Agent Runtime** — tool allowlist and schema validation, approval gate for sensitive tools, step/token budgets, hash-chained trace with safe replay. 24 tests.
- **Go Consistent Hash Ring** — virtual nodes, minimal key movement on add/remove, distinct replica sets. 7 race-tested cases.
- **Rust WAL Key-Value Store** — CRC-checked append-only log, torn-tail recovery, atomic compaction. 6 tests, clippy clean.
- **TypeScript CRDTs** — LWW register and observed-remove set with seeded convergence property tests. 5 tests.
- **Python Raft Lite** — deterministic leader election and log replication under partitions and crashes. 6 tests.
- **Python SSRF Guard** — DNS-answer validation, obfuscated-host rejection, IP pinning against rebinding. 6 tests.

## Principles

- Small scope, clear README, repeatable tests
- No secrets, no personal data, no production systems
- Security work only in isolated labs or authorized programs
