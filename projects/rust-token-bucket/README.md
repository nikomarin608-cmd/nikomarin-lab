# rust-token-bucket

A small, dependency-free, thread-safe **token-bucket rate limiter** library
for Rust (std only). One bucket per key — per user, per IP, per API key —
with a hard bound on how many keys are kept in memory.

## Features

- **Per-key buckets with bounded memory** — `RateLimiter` never stores more
  than `max_keys` buckets. Inserting beyond that evicts a bucket: a *full*
  one first (evicting it is lossless — a full bucket behaves exactly like a
  brand-new key), otherwise the least recently used one.
- **Injectable monotonic clock** — production uses `SystemClock` (backed by
  `std::time::Instant`, so wall-clock/NTP jumps can't mint or burn tokens);
  tests inject `ManualClock` and advance time explicitly. No sleeping, no
  flaky timing tests.
- **Drift-free refill math, no floats** — balances are integer
  *micro-tokens* (1 token = 1,000,000 micro-tokens) and the sub-micro-token
  remainder of every refill is carried into the next calculation. Polling
  every millisecond earns exactly as much as polling once a second, and
  awkward rates like "1 token per 3 seconds" are exact.
- **Exact `retry_after`** — a rejected request reports precisely how long to
  wait for that cost, derived by inverting the same integer refill formula
  (rounded up, never optimistic). A cost larger than the capacity reports
  "never" instead of a misleading duration.
- **Thread-safe** — every method takes `&self`; share one limiter across
  threads with `Arc`. A single mutex guards the key map (see design notes).
- **Peeks don't pollute** — `available()` / `retry_after()` on an unknown
  key report a fresh full bucket *without* creating one, so read-only
  traffic can't evict real keys. Zero-cost requests always succeed and
  create nothing. `prune_full()` drops refilled buckets as housekeeping.

## Usage

```rust
use rust_token_bucket::{Config, RateLimiter};
use std::time::Duration;

// Burst of 10, refilling at 10 tokens/second, remember at most 10_000 keys.
let config = Config::new(10, 10, Duration::from_secs(1)).unwrap();
// …or equivalently: Config::per_second(10, 10)
let limiter = RateLimiter::new(config, 10_000).unwrap();

match limiter.try_acquire_one(&"user-42") {
    Ok(()) => { /* serve the request */ }
    Err(e) => {
        // e.retry_after(): Some(wait) — or None if the cost can never fit.
        println!("rate limited, retry after {:?}", e.retry_after());
    }
}

// Weighted costs work too (e.g. an expensive endpoint costs 5):
let _ = limiter.try_acquire(&"user-42", 5);
```

A single global limit (no keys) is available as `TokenBucket`, with the
same `try_acquire` / `available` / `retry_after` API.

In tests, inject a manual clock:

```rust
use rust_token_bucket::{Config, ManualClock, RateLimiter};
use std::time::Duration;

let clock = ManualClock::new();
let limiter = RateLimiter::with_clock(
    Config::per_second(2, 1).unwrap(), 100, clock.clone(),
).unwrap();

assert!(limiter.try_acquire(&"a", 2).is_ok());
assert!(limiter.try_acquire_one(&"a").is_err());
clock.advance(Duration::from_secs(1)); // exactly one token back
assert!(limiter.try_acquire_one(&"a").is_ok());
```

## Run

```sh
cargo test                    # unit/integration tests + doctest
cargo clippy -- -D warnings   # lint, warnings are errors
cargo run --example demo      # small per-user limiter demo
```

Requires a stable Rust toolchain (edition 2021). No network or external
crates needed.

## Design notes

**Refill arithmetic.** Each bucket stores `balance` in micro-tokens,
`last_refill` (monotonic nanos) and a `remainder`. Refilling computes

```
added     = (elapsed_nanos * refill_tokens * 1_000_000 + remainder) / interval_nanos
remainder = (elapsed_nanos * refill_tokens * 1_000_000 + remainder) % interval_nanos
```

with `u128` intermediates (saturating, so absurd inputs cap at "full"
instead of overflowing). Carrying the remainder is the whole trick: the
fractional progress toward the next micro-token is never truncated away,
so refill is exact regardless of polling frequency. If the bucket reaches
capacity, the excess *and* the remainder are discarded — time spent full
earns nothing, so an idle bucket holds at most one burst. `retry_after`
inverts the same formula for the current deficit, rounding up.

The rate is a rational (`refill_tokens` per `refill_interval`), refilled
continuously rather than in discrete ticks: `10 per 1s`, `1 per 100ms` and
`600 per 60s` are the same limiter.

**Eviction.** The bound exists so attacker-chosen keys can't grow memory
without limit. Eviction is O(`max_keys`) and paid only when inserting a new
key into a full table — deliberately no auxiliary LRU list to keep in sync
under the lock. Preferring full buckets makes the common case (keys that
went idle and refilled) lossless; only under real key pressure is an
actively-limited LRU bucket evicted, and that key then restarts full. That
trade-off is inherent to any bounded per-key limiter: size `max_keys` for
your real key cardinality, and call `prune_full()` periodically if keys
churn.

**Locking.** One `Mutex` around the key map: an acquisition is a hash
lookup plus a few integer ops, so contention is brief, and a single lock
keeps eviction + insert atomic. If profiling ever showed lock contention
dominating, the natural next step is sharding the map by key hash — the
bucket math wouldn't change. Lock poisoning is recovered from instead of
propagated: a panicked holder can't leave a bucket meaningfully
half-updated, and a rate limiter shouldn't turn into a panic cascade.

**Clock.** Only differences between readings are used, and a reading that
doesn't advance is a no-op, so even a misbehaving clock can't drain or
overfill a bucket.

## Security notes

- Keys are caller-chosen: if keys come from untrusted input (IPs, API keys),
  `max_keys` bounds memory, but a flood of fresh keys can still evict
  legitimate buckets and reset their limits. Put a coarser global
  `TokenBucket` in front, and prefer authenticated identities as keys where
  possible.
- This is a *rate* limiter, not a quota or billing system: eviction and
  process restarts reset state by design. For hard quotas, persist usage.
- `retry_after` is exact for this bucket in isolation; other consumers of
  the same key can still take the token first. Treat it as a hint for
  backoff / `Retry-After` headers, not a reservation.

## License

MIT
