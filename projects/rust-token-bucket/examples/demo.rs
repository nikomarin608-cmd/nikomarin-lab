//! Tiny demo: a per-user limiter with a burst of 3, refilling 1/second.
//! Run with: cargo run --example demo

use rust_token_bucket::{Config, RateLimiter};
use std::time::Duration;

fn main() {
    let config = Config::per_second(3, 1).expect("valid config");
    let limiter = RateLimiter::new(config, 10_000).expect("valid max_keys");

    for attempt in 1..=5 {
        match limiter.try_acquire_one(&"user-42") {
            Ok(()) => println!("attempt {attempt}: allowed"),
            Err(e) => println!(
                "attempt {attempt}: limited, retry after {:?}",
                e.retry_after().expect("cost fits capacity")
            ),
        }
    }

    println!("waiting 1s for a refill…");
    std::thread::sleep(Duration::from_secs(1));
    match limiter.try_acquire_one(&"user-42") {
        Ok(()) => println!("after wait: allowed"),
        Err(e) => println!("after wait: still limited ({e})"),
    }
    println!("tracked keys: {}", limiter.len());
}
