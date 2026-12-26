//! A thread-safe token-bucket rate limiter.
//!
//! Two entry points share one refill engine:
//!
//! * [`TokenBucket`] — a single bucket (one global limit).
//! * [`RateLimiter`] — one bucket per key (per user, per IP, per API key…),
//!   with a hard bound on the number of keys kept in memory.
//!
//! Design points:
//!
//! * **Injectable monotonic clock.** Production code uses [`SystemClock`]
//!   (backed by [`std::time::Instant`], so wall-clock jumps cannot mint or
//!   burn tokens); tests use [`ManualClock`] and advance time explicitly —
//!   no sleeping, no flakiness.
//! * **No float drift.** Balances are kept in integer *micro-tokens*
//!   (1 token = 1_000_000 micro-tokens) and the sub-micro-token remainder of
//!   every refill calculation is carried into the next one. Polling the
//!   limiter a thousand times a second therefore earns exactly as much as
//!   polling it once, and a rate like "1 token per 3 seconds" is exact.
//! * **`retry_after`.** A rejected [`try_acquire`](RateLimiter::try_acquire)
//!   reports precisely how long to wait for the requested cost, computed
//!   from the same integer arithmetic (rounded up, never optimistic).
//! * **Bounded memory.** [`RateLimiter`] never stores more than `max_keys`
//!   buckets; inserting beyond that evicts a bucket (full buckets first —
//!   they are indistinguishable from a fresh key — then least recently used).
//!
//! # Example
//!
//! ```
//! use rust_token_bucket::{Config, RateLimiter};
//! use std::time::Duration;
//!
//! // Burst of 10, refilling at 10 tokens per second, at most 10_000 keys.
//! let config = Config::new(10, 10, Duration::from_secs(1)).unwrap();
//! let limiter = RateLimiter::new(config, 10_000).unwrap();
//!
//! assert!(limiter.try_acquire_one(&"user-42").is_ok());
//! assert_eq!(limiter.available(&"user-42"), 9);
//! // Unknown keys start full and peeking does not create a bucket.
//! assert_eq!(limiter.available(&"someone-else"), 10);
//! assert_eq!(limiter.len(), 1);
//! ```

use std::collections::HashMap;
use std::fmt;
use std::hash::Hash;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Micro-tokens per token. The balance resolution; fractional tokens below
/// this are preserved exactly via the remainder carry in [`BucketState`].
const SCALE: u128 = 1_000_000;

// ---------------------------------------------------------------------------
// Clock abstraction
// ---------------------------------------------------------------------------

/// A monotonic clock, in nanoseconds since some unspecified origin.
///
/// Only *differences* between readings are used, and readings must never go
/// backwards. Implementations must be cheap and safe to call concurrently.
pub trait Clock: Send + Sync {
    /// Current monotonic time in nanoseconds.
    fn now_nanos(&self) -> u64;
}

/// Production clock backed by [`Instant`] (monotonic, immune to NTP/wall
/// clock adjustments).
#[derive(Debug, Clone)]
pub struct SystemClock {
    origin: Instant,
}

impl SystemClock {
    /// Create a clock whose origin is now.
    pub fn new() -> Self {
        Self {
            origin: Instant::now(),
        }
    }
}

impl Default for SystemClock {
    fn default() -> Self {
        Self::new()
    }
}

impl Clock for SystemClock {
    fn now_nanos(&self) -> u64 {
        u64::try_from(self.origin.elapsed().as_nanos()).unwrap_or(u64::MAX)
    }
}

/// A manually advanced clock for tests. Clones share the same time, so a
/// test can keep a handle while the limiter owns another clone.
#[derive(Debug, Clone, Default)]
pub struct ManualClock {
    nanos: Arc<AtomicU64>,
}

impl ManualClock {
    /// Create a clock starting at 0.
    pub fn new() -> Self {
        Self::default()
    }

    /// Advance time by `delta` (saturating at `u64::MAX` nanoseconds).
    pub fn advance(&self, delta: Duration) {
        let delta = u64::try_from(delta.as_nanos()).unwrap_or(u64::MAX);
        let mut current = self.nanos.load(Ordering::SeqCst);
        loop {
            match self.nanos.compare_exchange_weak(
                current,
                current.saturating_add(delta),
                Ordering::SeqCst,
                Ordering::SeqCst,
            ) {
                Ok(_) => break,
                Err(actual) => current = actual,
            }
        }
    }
}

impl Clock for ManualClock {
    fn now_nanos(&self) -> u64 {
        self.nanos.load(Ordering::SeqCst)
    }
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

/// Why a [`Config`] (or a limiter built from one) was rejected.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfigError {
    /// Capacity must be at least 1 token.
    ZeroCapacity,
    /// Refill amount must be at least 1 token per interval.
    ZeroRefill,
    /// Refill interval must be non-zero.
    ZeroInterval,
    /// `max_keys` must be at least 1.
    ZeroMaxKeys,
}

impl fmt::Display for ConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let msg = match self {
            Self::ZeroCapacity => "capacity must be at least 1",
            Self::ZeroRefill => "refill amount must be at least 1 token",
            Self::ZeroInterval => "refill interval must be non-zero",
            Self::ZeroMaxKeys => "max_keys must be at least 1",
        };
        f.write_str(msg)
    }
}

impl std::error::Error for ConfigError {}

/// Bucket parameters: burst `capacity`, refilled by `refill_tokens` every
/// `refill_interval` (continuously, not in discrete ticks — the interval is
/// just the denominator of the rate, so `10 per 1s`, `1 per 100ms` and
/// `600 per 60s` are equivalent).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Config {
    capacity: u64,
    refill_tokens: u64,
    refill_interval: Duration,
}

impl Config {
    /// Create a config, validating that every parameter is non-zero.
    pub fn new(
        capacity: u64,
        refill_tokens: u64,
        refill_interval: Duration,
    ) -> Result<Self, ConfigError> {
        if capacity == 0 {
            return Err(ConfigError::ZeroCapacity);
        }
        if refill_tokens == 0 {
            return Err(ConfigError::ZeroRefill);
        }
        if refill_interval.is_zero() {
            return Err(ConfigError::ZeroInterval);
        }
        Ok(Self {
            capacity,
            refill_tokens,
            refill_interval,
        })
    }

    /// Convenience constructor: refill `refill_per_second` tokens per second.
    pub fn per_second(capacity: u64, refill_per_second: u64) -> Result<Self, ConfigError> {
        Self::new(capacity, refill_per_second, Duration::from_secs(1))
    }

    /// Maximum burst size, in tokens.
    pub fn capacity(&self) -> u64 {
        self.capacity
    }

    /// Tokens added per refill interval.
    pub fn refill_tokens(&self) -> u64 {
        self.refill_tokens
    }

    /// The refill interval (denominator of the rate).
    pub fn refill_interval(&self) -> Duration {
        self.refill_interval
    }

    fn capacity_micro(&self) -> u128 {
        u128::from(self.capacity) * SCALE
    }
}

// ---------------------------------------------------------------------------
// Acquisition results
// ---------------------------------------------------------------------------

/// A rejected acquisition.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AcquireError {
    retry_after: Option<Duration>,
}

impl AcquireError {
    /// How long to wait before the same request can succeed, or `None` if
    /// it never can (the cost exceeds the bucket capacity).
    pub fn retry_after(&self) -> Option<Duration> {
        self.retry_after
    }
}

impl fmt::Display for AcquireError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.retry_after {
            Some(d) => write!(f, "rate limited; retry after {d:?}"),
            None => f.write_str("rate limited; cost exceeds bucket capacity"),
        }
    }
}

impl std::error::Error for AcquireError {}

/// Answer of a non-consuming `retry_after` peek.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RetryAfter {
    /// The cost can be acquired right now.
    Ready,
    /// Wait this long, then the same cost will succeed (assuming no other
    /// consumer drains the bucket meanwhile).
    Wait(Duration),
    /// The cost exceeds the capacity; waiting will never help.
    Never,
}

// ---------------------------------------------------------------------------
// Core bucket state (shared by TokenBucket and RateLimiter)
// ---------------------------------------------------------------------------

#[derive(Debug)]
struct BucketState {
    /// Current balance in micro-tokens, `0..=capacity * SCALE`.
    balance_micro: u128,
    /// Clock reading at the last refill.
    last_nanos: u64,
    /// Carried numerator remainder (< refill interval in nanos): the exact
    /// fractional progress toward the next micro-token. This is what makes
    /// refill drift-free under frequent polling.
    remainder: u128,
    /// Sequence number of last use, for LRU eviction (per-key limiter only).
    last_used_seq: u64,
}

impl BucketState {
    fn new(config: &Config, now_nanos: u64, seq: u64) -> Self {
        Self {
            balance_micro: config.capacity_micro(), // buckets start full
            last_nanos: now_nanos,
            remainder: 0,
            last_used_seq: seq,
        }
    }

    /// Credit tokens earned since the last refill.
    ///
    /// `added = (elapsed * refill_tokens * SCALE + remainder) / interval`,
    /// keeping the division remainder for next time. Time spent full earns
    /// nothing (excess and remainder are discarded), so idle buckets cannot
    /// accumulate more than one burst.
    fn refill(&mut self, config: &Config, now_nanos: u64) {
        if now_nanos <= self.last_nanos {
            return; // monotonic guard: no time passed (or a broken clock)
        }
        let elapsed = u128::from(now_nanos - self.last_nanos);
        let interval = config.refill_interval.as_nanos();
        let numerator = elapsed
            .saturating_mul(u128::from(config.refill_tokens))
            .saturating_mul(SCALE)
            .saturating_add(self.remainder);
        let added = numerator / interval;
        let capacity = config.capacity_micro();
        if self.balance_micro.saturating_add(added) >= capacity {
            self.balance_micro = capacity;
            self.remainder = 0;
        } else {
            self.balance_micro += added;
            self.remainder = numerator % interval;
        }
        self.last_nanos = now_nanos;
    }

    fn try_acquire(
        &mut self,
        config: &Config,
        now_nanos: u64,
        cost: u64,
    ) -> Result<(), AcquireError> {
        if cost == 0 {
            return Ok(()); // free: always allowed, consumes nothing
        }
        if cost > config.capacity {
            return Err(AcquireError { retry_after: None });
        }
        self.refill(config, now_nanos);
        let need = u128::from(cost) * SCALE;
        if self.balance_micro >= need {
            self.balance_micro -= need;
            Ok(())
        } else {
            Err(AcquireError {
                retry_after: Some(self.wait_for(config, need)),
            })
        }
    }

    fn retry_after(&mut self, config: &Config, now_nanos: u64, cost: u64) -> RetryAfter {
        if cost == 0 {
            return RetryAfter::Ready;
        }
        if cost > config.capacity {
            return RetryAfter::Never;
        }
        self.refill(config, now_nanos);
        let need = u128::from(cost) * SCALE;
        if self.balance_micro >= need {
            RetryAfter::Ready
        } else {
            RetryAfter::Wait(self.wait_for(config, need))
        }
    }

    /// Exact wait until `need` micro-tokens are available. Inverts the
    /// refill formula including the carried remainder, rounding up so the
    /// answer is never optimistic by a nanosecond.
    /// Caller must have refilled and ensured `balance < need <= capacity`.
    fn wait_for(&self, config: &Config, need: u128) -> Duration {
        let deficit = need - self.balance_micro;
        let interval = config.refill_interval.as_nanos();
        // Smallest dt with (dt * refill * SCALE + remainder) / interval >= deficit
        //   <=>  dt * refill * SCALE >= deficit * interval - remainder
        let target = deficit
            .saturating_mul(interval)
            .saturating_sub(self.remainder);
        let per_nano = u128::from(config.refill_tokens) * SCALE;
        let nanos = target.div_ceil(per_nano);
        Duration::from_nanos(u64::try_from(nanos).unwrap_or(u64::MAX))
    }

    fn available(&mut self, config: &Config, now_nanos: u64) -> u64 {
        self.refill(config, now_nanos);
        u64::try_from(self.balance_micro / SCALE).unwrap_or(u64::MAX)
    }

    fn is_full(&mut self, config: &Config, now_nanos: u64) -> bool {
        self.refill(config, now_nanos);
        self.balance_micro >= config.capacity_micro()
    }
}

/// Lock without panicking on poison: a panicked holder cannot have left a
/// bucket half-updated in a way that matters (all updates are single field
/// writes under the lock), and a rate limiter must not become a panic
/// cascade for the whole process.
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

// ---------------------------------------------------------------------------
// Single bucket
// ---------------------------------------------------------------------------

/// One thread-safe token bucket. Share it with `Arc` (or by reference);
/// every method takes `&self`.
#[derive(Debug)]
pub struct TokenBucket<C: Clock = SystemClock> {
    config: Config,
    clock: C,
    state: Mutex<BucketState>,
}

impl TokenBucket<SystemClock> {
    /// Create a full bucket using the system monotonic clock.
    pub fn new(config: Config) -> Self {
        Self::with_clock(config, SystemClock::new())
    }
}

impl<C: Clock> TokenBucket<C> {
    /// Create a full bucket using an injected clock (e.g. [`ManualClock`]).
    pub fn with_clock(config: Config, clock: C) -> Self {
        let now = clock.now_nanos();
        Self {
            config,
            clock,
            state: Mutex::new(BucketState::new(&config, now, 0)),
        }
    }

    /// Try to take `cost` tokens. On failure, the error carries the exact
    /// wait before the same cost can succeed (`None` if `cost` exceeds the
    /// capacity and can never succeed). `cost == 0` always succeeds.
    pub fn try_acquire(&self, cost: u64) -> Result<(), AcquireError> {
        let now = self.clock.now_nanos();
        lock(&self.state).try_acquire(&self.config, now, cost)
    }

    /// Try to take a single token.
    pub fn try_acquire_one(&self) -> Result<(), AcquireError> {
        self.try_acquire(1)
    }

    /// Whole tokens currently available (floor of the exact balance).
    /// Does not consume anything.
    pub fn available(&self) -> u64 {
        let now = self.clock.now_nanos();
        lock(&self.state).available(&self.config, now)
    }

    /// Non-consuming peek: would `cost` succeed now, and if not, when?
    pub fn retry_after(&self, cost: u64) -> RetryAfter {
        let now = self.clock.now_nanos();
        lock(&self.state).retry_after(&self.config, now, cost)
    }

    /// The bucket's configuration.
    pub fn config(&self) -> Config {
        self.config
    }
}

// ---------------------------------------------------------------------------
// Per-key limiter with bounded key count
// ---------------------------------------------------------------------------

#[derive(Debug)]
struct Inner<K> {
    buckets: HashMap<K, BucketState>,
    /// Monotonic use counter; larger = more recently used.
    seq: u64,
}

/// A thread-safe rate limiter with one bucket per key and a hard bound on
/// how many keys are remembered.
///
/// When a new key arrives and `max_keys` buckets already exist, one bucket
/// is evicted: a *full* bucket if any (evicting it is free — a full bucket
/// behaves exactly like a brand-new key), otherwise the least recently used
/// one. Note the trade-off of the second case: an evicted key that returns
/// starts with a fresh, full bucket. Size `max_keys` for your real key
/// cardinality; the bound exists so attacker-chosen keys cannot grow memory
/// without limit (see README, "Security notes").
#[derive(Debug)]
pub struct RateLimiter<K, C: Clock = SystemClock> {
    config: Config,
    max_keys: usize,
    clock: C,
    inner: Mutex<Inner<K>>,
}

impl<K> RateLimiter<K, SystemClock> {
    /// Create a limiter using the system monotonic clock.
    pub fn new(config: Config, max_keys: usize) -> Result<Self, ConfigError> {
        Self::with_clock(config, max_keys, SystemClock::new())
    }
}

impl<K, C: Clock> RateLimiter<K, C> {
    /// Create a limiter using an injected clock (e.g. [`ManualClock`]).
    pub fn with_clock(config: Config, max_keys: usize, clock: C) -> Result<Self, ConfigError> {
        if max_keys == 0 {
            return Err(ConfigError::ZeroMaxKeys);
        }
        Ok(Self {
            config,
            max_keys,
            clock,
            inner: Mutex::new(Inner {
                buckets: HashMap::new(),
                seq: 0,
            }),
        })
    }

    /// The bucket configuration applied to every key.
    pub fn config(&self) -> Config {
        self.config
    }

    /// Maximum number of keys remembered at once.
    pub fn max_keys(&self) -> usize {
        self.max_keys
    }

    /// Number of keys currently remembered (never exceeds `max_keys`).
    pub fn len(&self) -> usize {
        lock(&self.inner).buckets.len()
    }

    /// Whether no keys are currently remembered.
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Forget a key's bucket, if present. Returns whether one existed.
    /// The key's next request starts from a full bucket.
    pub fn remove(&self, key: &K) -> bool
    where
        K: Eq + Hash,
    {
        lock(&self.inner).buckets.remove(key).is_some()
    }

    /// Drop every bucket that has refilled to full; returns how many were
    /// dropped. Pure housekeeping — a full bucket and an absent key behave
    /// identically — useful to call periodically to free slots for new keys
    /// without evicting anyone who is still being limited.
    pub fn prune_full(&self) -> usize
    where
        K: Eq + Hash,
    {
        let now = self.clock.now_nanos();
        let config = self.config;
        let mut inner = lock(&self.inner);
        let before = inner.buckets.len();
        inner
            .buckets
            .retain(|_, bucket| !bucket.is_full(&config, now));
        before - inner.buckets.len()
    }

    /// Try to take `cost` tokens from `key`'s bucket, creating the bucket
    /// (full) on first use. See [`TokenBucket::try_acquire`] for semantics.
    /// A zero cost always succeeds and does not create a bucket, so it can
    /// never trigger an eviction.
    pub fn try_acquire(&self, key: &K, cost: u64) -> Result<(), AcquireError>
    where
        K: Eq + Hash + Clone,
    {
        if cost == 0 {
            return Ok(());
        }
        if cost > self.config.capacity {
            return Err(AcquireError { retry_after: None });
        }
        let now = self.clock.now_nanos();
        let mut inner = lock(&self.inner);
        inner.seq = inner.seq.wrapping_add(1);
        let seq = inner.seq;
        if !inner.buckets.contains_key(key) {
            if inner.buckets.len() >= self.max_keys {
                evict_one(&mut inner.buckets, &self.config, now);
            }
            inner
                .buckets
                .insert(key.clone(), BucketState::new(&self.config, now, seq));
        }
        let bucket = inner
            .buckets
            .get_mut(key)
            .expect("bucket was just ensured to exist");
        bucket.last_used_seq = seq;
        bucket.try_acquire(&self.config, now, cost)
    }

    /// Try to take a single token from `key`'s bucket.
    pub fn try_acquire_one(&self, key: &K) -> Result<(), AcquireError>
    where
        K: Eq + Hash + Clone,
    {
        self.try_acquire(key, 1)
    }

    /// Whole tokens available to `key` right now. Unknown keys report the
    /// full capacity; peeking never creates a bucket (so read-only traffic
    /// cannot evict real keys).
    pub fn available(&self, key: &K) -> u64
    where
        K: Eq + Hash,
    {
        let now = self.clock.now_nanos();
        let mut inner = lock(&self.inner);
        match inner.buckets.get_mut(key) {
            Some(bucket) => bucket.available(&self.config, now),
            None => self.config.capacity,
        }
    }

    /// Non-consuming peek for `key`: would `cost` succeed now, and if not,
    /// when? Never creates a bucket.
    pub fn retry_after(&self, key: &K, cost: u64) -> RetryAfter
    where
        K: Eq + Hash,
    {
        if cost == 0 {
            return RetryAfter::Ready;
        }
        if cost > self.config.capacity {
            return RetryAfter::Never;
        }
        let now = self.clock.now_nanos();
        let mut inner = lock(&self.inner);
        match inner.buckets.get_mut(key) {
            Some(bucket) => bucket.retry_after(&self.config, now, cost),
            None => RetryAfter::Ready, // a fresh bucket is full
        }
    }
}

/// Evict one bucket to make room for a new key: prefer a full bucket
/// (lossless), least-recently-used among those; otherwise the LRU bucket.
/// O(n) in the number of stored keys, paid only when inserting a new key
/// into a full table — no auxiliary LRU structure to keep in sync.
fn evict_one<K: Eq + Hash + Clone>(
    buckets: &mut HashMap<K, BucketState>,
    config: &Config,
    now: u64,
) {
    let mut victim: Option<(K, bool, u64)> = None; // (key, is_full, last_used_seq)
    for (key, bucket) in buckets.iter_mut() {
        let full = bucket.is_full(config, now);
        let better = match &victim {
            None => true,
            Some((_, victim_full, victim_seq)) => {
                (full && !victim_full)
                    || (full == *victim_full && bucket.last_used_seq < *victim_seq)
            }
        };
        if better {
            victim = Some((key.clone(), full, bucket.last_used_seq));
        }
    }
    if let Some((key, _, _)) = victim {
        buckets.remove(&key);
    }
}
