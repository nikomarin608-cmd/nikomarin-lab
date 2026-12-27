# Niko Marin — Small Practical Projects

A small, curated set of ten practical projects built while learning toward senior-level engineering. Each project is tiny, focused, tested, and runnable on its own. Together they cover Python, Go, Rust, TypeScript, SQL, C++, Java, PHP, and Solidity.

## Projects

- **[Telegram Alert Bot](projects/telegram-alert-bot)** (Python) — RSS subscriptions with deduplication, one-shot price alerts, admin panel, CSV export, SQLite log. 15 tests.
- **[Resilient Webhook Dispatcher](projects/resilient-webhook-dispatcher)** (Go) — HMAC-signed at-least-once delivery, stable idempotency keys, bounded backoff with jitter, `Retry-After`, circuit breaker, context cancellation, and metrics. 9 race-tested cases.
- **[Rust WAL Key-Value Store](projects/rust-wal-kv)** — CRC-checked append-only log, torn-tail recovery, atomic compaction. 6 tests, clippy clean.
- **[TypeScript CRDTs](projects/typescript-crdt)** — LWW register and observed-remove set with seeded convergence property tests. 5 tests.
- **[Python Agent Runtime](projects/python-agent-runtime)** — tool allowlist and schema validation, approval gate for sensitive tools, step/token budgets, hash-chained trace with safe replay. 24 tests.
- **[SQL Double-Entry Ledger](projects/sql-double-entry-ledger)** — balanced-entry trigger guard, sealed-entry immutability, idempotency keys, trial-balance views. 7 tests.
- **[C++ LRU Cache](projects/cpp-lru-cache)** — header-only thread-safe LRU with per-entry TTL and injectable clock. 18 checks, ASan/UBSan clean.
- **[Java Circuit Breaker](projects/java-circuit-breaker)** — circuit breaker + bulkhead, injectable clock, bounded half-open probes, virtual-thread concurrency. 48 checks.
- **[PHP Secure Auth](projects/php-secure-auth)** — hashed sessions, login rate limiting, remember-me rotation with theft detection, CSRF. 20 checks.
- **[Solidity Merkle Airdrop](projects/solidity-merkle-airdrop)** — bitmap claims, sorted-pair Merkle proofs, deadline sweep, reentrancy guard. 16 checks. Learning project; not audited, not for production funds.

## How to run

Open any project folder and follow its README: each one documents its own setup and test command, and needs no shared infrastructure.

## Principles

- Small scope, clear README, repeatable tests
- No secrets, no personal data, no production systems
- Security work only in isolated labs or authorized programs
