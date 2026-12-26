# java-circuit-breaker

A small, dependency-free **circuit breaker + bulkhead** for Java 21
(standard library only). Two classic resilience patterns that keep one
failing or slow dependency from taking the whole process down with it.

## Why

When a downstream service starts failing, every caller that keeps retrying
it pays the full timeout, ties up threads, and often makes the outage
worse. A circuit breaker notices the failure run, stops calling for a
while (failing fast instead), then cautiously probes whether the
dependency has recovered. A bulkhead caps how many calls may be in flight
at once, so a slow dependency can only ever occupy a bounded slice of
your threads.

## What it does

- **State machine** — `CLOSED` → `OPEN` → `HALF_OPEN` → `CLOSED`.
  In `CLOSED`, calls run normally; after a configurable number of
  *consecutive* failures the breaker trips to `OPEN` and rejects calls
  immediately with `CircuitBreakerOpenException` (the target never runs).
  After the open duration it moves to `HALF_OPEN` and admits a limited
  number of probe calls: if they all succeed it closes, and any probe
  failure reopens it for a fresh window.
- **Bulkhead** — a `Semaphore`-backed cap on concurrent calls. Excess
  calls are rejected immediately with `BulkheadFullException` instead of
  queueing, keeping latency bounded and back-pressure visible.
- **Injectable clock** — time comes from a `java.time.Clock`, so tests
  advance time explicitly instead of sleeping.
- **Metrics** — both components expose an immutable
  `Metrics(success, failure, rejected)` snapshot. Rejected calls are
  counted separately and never ran the target.
- **Thread-safe** — share one breaker/bulkhead across threads, including
  virtual threads. Completions from an earlier state episode (a slow
  call admitted while `CLOSED` that finishes after the breaker opened)
  still count in metrics but cannot move the current state.

## Usage

```java
var breaker = new CircuitBreaker(
        new CircuitBreaker.Config(
                5,                      // consecutive failures that trip it
                Duration.ofSeconds(30), // reject fast for this long
                2));                    // half-open probes (all must succeed)
var bulkhead = new Bulkhead(16);        // at most 16 concurrent calls

// Bulkhead outside, breaker inside: bulkhead rejections then never count
// as breaker failures, and breaker rejections release their permit at once.
String result = bulkhead.execute(() -> breaker.execute(() -> callDependency()));
```

Both `execute` methods take a `Callable<T>`, return its value, and
rethrow whatever it throws, unchanged. Rejections are unchecked, typed
exceptions (`CircuitBreakerOpenException`, `BulkheadFullException`), so
callers can tell "never ran" apart from "ran and failed" and fall back
accordingly.

## Run the tests

No build tool, no dependencies — just `javac`/`java` (JDK 21):

```sh
javac -d out src/*.java test/*.java
java -cp out CircuitBreakerTest
```

The harness is a plain `main` with manual assertions; it prints one
`PASS`/`FAIL` line per check and exits non-zero on any failure. It covers
tripping at the threshold, fast rejection while open, probe success and
failure, the half-open probe budget under concurrency, stale completions,
bulkhead limits, exact metrics, and contention from up to 200 virtual
threads. Timing tests use a manual clock, so nothing sleeps.

## Design decisions

- **Consecutive failures, not a sliding window.** Simpler to reason
  about, no per-call history to store, and "dependency is down" usually
  shows up as an unbroken run of failures. A success in `CLOSED` resets
  the count. The trade-off: an alternating fail/succeed dependency at a
  50% error rate never trips this breaker — if that matters, a
  failure-rate window is the right upgrade.
- **Lazy transitions, no background thread.** An `OPEN` breaker becomes
  `HALF_OPEN` on the next call (or `state()` check) after the open
  duration elapses. Nothing to start, stop, or leak.
- **Bounded probes.** In `HALF_OPEN`, at most `halfOpenProbes` probes run
  concurrently, and no more probes are admitted than are needed to
  close. One failure reopens immediately — recovery must look clean.
- **Fail-fast bulkhead, no queue.** Queueing excess calls only converts
  overload into latency. Callers that prefer waiting can retry with
  their own policy (and their own deadline).
- **One lock for state, atomics for metrics.** State transitions are
  short and never run user code under the lock; the target call always
  executes outside it.

## Limitations

- No failure-rate/sliding-window tripping (see above), no slow-call
  detection, and no per-exception filtering — every exception counts as
  a failure, including `InterruptedException` (the interrupt flag is
  restored before rethrowing).
- No fallback, retry, or timeout built in: compose those around
  `execute` if you need them. In particular, a call that hangs forever
  holds its bulkhead permit forever — pair this with a call timeout.
- Metrics are in-process counters only; export them to your monitoring
  system by polling `metrics()`.
- State is per-process: each instance learns about failures
  independently.

## Layout

```
src/CircuitBreaker.java               state machine, config, metrics
src/Bulkhead.java                     semaphore concurrency cap
src/Metrics.java                      success/failure/rejected snapshot
src/CircuitBreakerOpenException.java  typed rejection (breaker)
src/BulkheadFullException.java        typed rejection (bulkhead)
test/CircuitBreakerTest.java          plain-main test harness
```
