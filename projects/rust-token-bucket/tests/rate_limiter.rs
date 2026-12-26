use rust_token_bucket::{
    Config, ConfigError, ManualClock, RateLimiter, RetryAfter, TokenBucket,
};
use std::sync::Arc;
use std::time::Duration;

fn limiter(
    capacity: u64,
    refill: u64,
    interval: Duration,
    max_keys: usize,
) -> (RateLimiter<String, ManualClock>, ManualClock) {
    let clock = ManualClock::new();
    let config = Config::new(capacity, refill, interval).unwrap();
    let limiter = RateLimiter::with_clock(config, max_keys, clock.clone()).unwrap();
    (limiter, clock)
}

#[test]
fn burst_up_to_capacity_then_rejected_with_exact_retry_after() {
    let (limiter, _clock) = limiter(3, 1, Duration::from_secs(1), 100);
    for _ in 0..3 {
        assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    }
    let err = limiter.try_acquire_one(&"a".to_string()).unwrap_err();
    assert_eq!(err.retry_after(), Some(Duration::from_secs(1)));
    assert_eq!(
        limiter.retry_after(&"a".to_string(), 1),
        RetryAfter::Wait(Duration::from_secs(1))
    );
}

#[test]
fn refill_is_continuous_and_retry_after_counts_down() {
    // 2 tokens/second: one token every 500 ms.
    let (limiter, clock) = limiter(2, 2, Duration::from_secs(1), 100);
    assert!(limiter.try_acquire(&"a".to_string(), 2).is_ok());
    clock.advance(Duration::from_millis(250)); // half a token earned
    assert_eq!(limiter.available(&"a".to_string()), 0);
    assert_eq!(
        limiter.retry_after(&"a".to_string(), 1),
        RetryAfter::Wait(Duration::from_millis(250))
    );
    clock.advance(Duration::from_millis(250));
    assert_eq!(limiter.retry_after(&"a".to_string(), 1), RetryAfter::Ready);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
}

#[test]
fn fractional_refill_has_no_drift_under_frequent_polling() {
    // 1 token per second, polled every millisecond. If each poll truncated
    // the fractional progress, the token would never arrive.
    let (limiter, clock) = limiter(1, 1, Duration::from_secs(1), 100);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    for _ in 0..999 {
        clock.advance(Duration::from_millis(1));
        assert!(limiter.try_acquire_one(&"a".to_string()).is_err());
    }
    clock.advance(Duration::from_millis(1)); // exactly 1s total
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
}

#[test]
fn awkward_rate_is_exact() {
    // 1 token per 3 seconds, advanced in 1-second steps.
    let (limiter, clock) = limiter(1, 1, Duration::from_secs(3), 100);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    clock.advance(Duration::from_secs(1));
    assert_eq!(
        limiter.retry_after(&"a".to_string(), 1),
        RetryAfter::Wait(Duration::from_secs(2))
    );
    clock.advance(Duration::from_secs(2));
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    // And the cycle repeats exactly, with no accumulated error.
    clock.advance(Duration::from_secs(3));
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
}

#[test]
fn idle_bucket_does_not_accumulate_beyond_capacity() {
    let (limiter, clock) = limiter(5, 100, Duration::from_secs(1), 100);
    assert!(limiter.try_acquire(&"a".to_string(), 5).is_ok());
    clock.advance(Duration::from_secs(3600)); // an hour at 100/s
    assert_eq!(limiter.available(&"a".to_string()), 5);
    assert!(limiter.try_acquire(&"a".to_string(), 5).is_ok());
    assert!(limiter.try_acquire_one(&"a".to_string()).is_err());
}

#[test]
fn cost_above_capacity_never_succeeds() {
    let (limiter, clock) = limiter(4, 1, Duration::from_secs(1), 100);
    let err = limiter.try_acquire(&"a".to_string(), 5).unwrap_err();
    assert_eq!(err.retry_after(), None);
    assert_eq!(limiter.retry_after(&"a".to_string(), 5), RetryAfter::Never);
    clock.advance(Duration::from_secs(60));
    assert!(limiter.try_acquire(&"a".to_string(), 5).is_err());
    // The failed oversized request consumed nothing.
    assert_eq!(limiter.available(&"a".to_string()), 4);
    assert_eq!(limiter.len(), 0, "oversized cost must not create a bucket");
}

#[test]
fn zero_cost_always_succeeds_and_creates_nothing() {
    let (limiter, _clock) = limiter(1, 1, Duration::from_secs(1), 1);
    assert!(limiter.try_acquire(&"ghost".to_string(), 0).is_ok());
    assert_eq!(limiter.len(), 0);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    // Even with an empty bucket and a full key table.
    assert!(limiter.try_acquire(&"a".to_string(), 0).is_ok());
    assert_eq!(limiter.retry_after(&"a".to_string(), 0), RetryAfter::Ready);
}

#[test]
fn keys_are_isolated() {
    let (limiter, _clock) = limiter(1, 1, Duration::from_secs(60), 100);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    assert!(limiter.try_acquire_one(&"a".to_string()).is_err());
    assert!(limiter.try_acquire_one(&"b".to_string()).is_ok());
    assert_eq!(limiter.len(), 2);
}

#[test]
fn peeking_never_creates_or_evicts() {
    let (limiter, _clock) = limiter(2, 1, Duration::from_secs(60), 1);
    assert!(limiter.try_acquire(&"real".to_string(), 2).is_ok());
    // Peeks at other keys must not evict "real" (max_keys = 1).
    assert_eq!(limiter.available(&"other".to_string()), 2);
    assert_eq!(
        limiter.retry_after(&"other".to_string(), 1),
        RetryAfter::Ready
    );
    assert_eq!(limiter.len(), 1);
    assert_eq!(limiter.available(&"real".to_string()), 0);
}

#[test]
fn eviction_is_lru_and_bounded() {
    let (limiter, _clock) = limiter(1, 1, Duration::from_secs(3600), 2);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    assert!(limiter.try_acquire_one(&"b".to_string()).is_ok());
    // Touch "a" (rejected, but still a use) so "b" becomes least recent.
    assert!(limiter.try_acquire_one(&"a".to_string()).is_err());
    // Inserting "c" into a full table evicts "b", not "a".
    assert!(limiter.try_acquire_one(&"c".to_string()).is_ok());
    assert_eq!(limiter.len(), 2);
    assert_eq!(limiter.available(&"a".to_string()), 0, "a kept its state");
    assert_eq!(limiter.available(&"b".to_string()), 1, "b was evicted");
}

#[test]
fn eviction_prefers_full_buckets_over_lru() {
    // "old" is LRU but still being limited; "full" refilled completely.
    // Evicting "full" is lossless, so it must go first despite being newer.
    let (limiter, clock) = limiter(2, 1, Duration::from_secs(10), 2);
    assert!(limiter.try_acquire(&"old".to_string(), 2).is_ok()); // empty
    assert!(limiter.try_acquire_one(&"full".to_string()).is_ok()); // 1 left
    clock.advance(Duration::from_secs(10)); // full: 2/2, old: 1/2
    assert!(limiter.try_acquire_one(&"new".to_string()).is_ok());
    assert_eq!(limiter.len(), 2);
    assert_eq!(
        limiter.available(&"old".to_string()),
        1,
        "old kept its (partial) state"
    );
    // "full" was evicted, so it reports fresh capacity — same as before.
    assert_eq!(limiter.available(&"full".to_string()), 2);
}

#[test]
fn prune_full_frees_slots_without_touching_limited_keys() {
    let (limiter, clock) = limiter(2, 1, Duration::from_secs(10), 10);
    assert!(limiter.try_acquire_one(&"done".to_string()).is_ok());
    assert!(limiter.try_acquire(&"busy".to_string(), 2).is_ok());
    clock.advance(Duration::from_secs(10)); // done: full, busy: 1/2
    assert_eq!(limiter.prune_full(), 1);
    assert_eq!(limiter.len(), 1);
    assert_eq!(limiter.available(&"busy".to_string()), 1);
    assert_eq!(limiter.prune_full(), 0);
}

#[test]
fn remove_forgets_a_key() {
    let (limiter, _clock) = limiter(1, 1, Duration::from_secs(3600), 10);
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
    assert!(limiter.remove(&"a".to_string()));
    assert!(!limiter.remove(&"a".to_string()));
    assert!(limiter.try_acquire_one(&"a".to_string()).is_ok());
}

#[test]
fn config_validation() {
    assert_eq!(
        Config::new(0, 1, Duration::from_secs(1)),
        Err(ConfigError::ZeroCapacity)
    );
    assert_eq!(
        Config::new(1, 0, Duration::from_secs(1)),
        Err(ConfigError::ZeroRefill)
    );
    assert_eq!(
        Config::new(1, 1, Duration::ZERO),
        Err(ConfigError::ZeroInterval)
    );
    let config = Config::per_second(10, 5).unwrap();
    assert_eq!(config.capacity(), 10);
    assert_eq!(config.refill_tokens(), 5);
    assert_eq!(config.refill_interval(), Duration::from_secs(1));
    assert_eq!(
        RateLimiter::<String>::new(config, 0).unwrap_err(),
        ConfigError::ZeroMaxKeys
    );
}

#[test]
fn single_bucket_api() {
    let clock = ManualClock::new();
    let bucket = TokenBucket::with_clock(
        Config::per_second(2, 1).unwrap(),
        clock.clone(),
    );
    assert!(bucket.try_acquire(2).is_ok());
    assert_eq!(bucket.available(), 0);
    assert_eq!(
        bucket.retry_after(1),
        RetryAfter::Wait(Duration::from_secs(1))
    );
    assert_eq!(bucket.retry_after(3), RetryAfter::Never);
    clock.advance(Duration::from_secs(1));
    assert!(bucket.try_acquire_one().is_ok());
}

#[test]
fn system_clock_bucket_starts_full() {
    let bucket = TokenBucket::new(Config::per_second(3, 1).unwrap());
    assert_eq!(bucket.available(), 3);
    assert!(bucket.try_acquire(3).is_ok());
    assert!(bucket.try_acquire_one().is_err());
}

#[test]
fn concurrent_acquires_never_exceed_capacity() {
    // Frozen clock: no refill, so exactly `capacity` of the racing
    // acquisitions may succeed — no more, no fewer.
    let clock = ManualClock::new();
    let config = Config::per_second(100, 1).unwrap();
    let limiter = Arc::new(
        RateLimiter::with_clock(config, 16, clock).unwrap(),
    );
    let mut handles = Vec::new();
    for _ in 0..8 {
        let limiter = Arc::clone(&limiter);
        handles.push(std::thread::spawn(move || {
            (0..50)
                .filter(|_| limiter.try_acquire_one(&"shared".to_string()).is_ok())
                .count()
        }));
    }
    let successes: usize = handles.into_iter().map(|h| h.join().unwrap()).sum();
    assert_eq!(successes, 100);
    assert_eq!(limiter.available(&"shared".to_string()), 0);
}

#[test]
fn concurrent_distinct_keys_stay_bounded() {
    let clock = ManualClock::new();
    let config = Config::per_second(1, 1).unwrap();
    let limiter = Arc::new(RateLimiter::with_clock(config, 64, clock).unwrap());
    let mut handles = Vec::new();
    for t in 0..8 {
        let limiter = Arc::clone(&limiter);
        handles.push(std::thread::spawn(move || {
            for i in 0..100 {
                let _ = limiter.try_acquire_one(&format!("key-{t}-{i}"));
            }
        }));
    }
    for h in handles {
        h.join().unwrap();
    }
    assert!(limiter.len() <= 64);
}
