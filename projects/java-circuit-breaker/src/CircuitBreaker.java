import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Objects;
import java.util.concurrent.Callable;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Thread-safe circuit breaker: CLOSED -&gt; OPEN -&gt; HALF_OPEN -&gt; CLOSED.
 *
 * <p>Failures are counted <em>consecutively</em> (a success in CLOSED resets
 * the count) rather than with a sliding window: simpler to reason about, no
 * per-call history to store, and a good fit when "the dependency is down"
 * shows up as an unbroken run of failures. The trade-off is documented in
 * the README.
 *
 * <p>Time comes from an injectable {@link Clock}, so tests advance time
 * explicitly instead of sleeping. State transitions are lazy: an OPEN
 * breaker becomes HALF_OPEN on the next call (or {@link #state()} check)
 * after the open duration has elapsed; no background thread is started.
 */
public final class CircuitBreaker {

    public enum State { CLOSED, OPEN, HALF_OPEN }

    /**
     * @param failureThreshold consecutive failures in CLOSED that trip the breaker
     * @param openDuration     how long calls are rejected fast before probing
     * @param halfOpenProbes   max concurrent probes in HALF_OPEN; that many
     *                         successful probes close the breaker again, and
     *                         any probe failure reopens it immediately
     */
    public record Config(int failureThreshold, Duration openDuration, int halfOpenProbes) {
        public Config {
            if (failureThreshold < 1) throw new IllegalArgumentException("failureThreshold must be >= 1");
            Objects.requireNonNull(openDuration, "openDuration");
            if (openDuration.isZero() || openDuration.isNegative())
                throw new IllegalArgumentException("openDuration must be positive");
            if (halfOpenProbes < 1) throw new IllegalArgumentException("halfOpenProbes must be >= 1");
        }
    }

    private final Config config;
    private final Clock clock;
    private final Object lock = new Object();

    // All guarded by lock.
    private State state = State.CLOSED;
    private int consecutiveFailures;
    private Instant openedAt;
    private int probesInFlight;
    private int probesSucceeded;
    // Bumped on every transition so completions from an earlier episode
    // (e.g. a slow call admitted while CLOSED that finishes after the
    // breaker opened) cannot move the current state. They still count
    // in the metrics.
    private long generation;

    private final AtomicLong success = new AtomicLong();
    private final AtomicLong failure = new AtomicLong();
    private final AtomicLong rejected = new AtomicLong();

    public CircuitBreaker(Config config) {
        this(config, Clock.systemUTC());
    }

    public CircuitBreaker(Config config, Clock clock) {
        this.config = Objects.requireNonNull(config, "config");
        this.clock = Objects.requireNonNull(clock, "clock");
    }

    /**
     * Runs {@code call} if the breaker admits it.
     *
     * @throws CircuitBreakerOpenException if rejected without running
     * @throws Exception whatever {@code call} itself throws, unchanged
     */
    public <T> T execute(Callable<T> call) throws Exception {
        Objects.requireNonNull(call, "call");
        final boolean probe;
        final long admittedGeneration;
        synchronized (lock) {
            maybeHalfOpenLocked();
            switch (state) {
                case CLOSED -> probe = false;
                case HALF_OPEN -> {
                    // Bound both concurrency and total probes per episode:
                    // never admit more probes than are needed to close.
                    if (probesInFlight + probesSucceeded >= config.halfOpenProbes()) {
                        rejected.incrementAndGet();
                        throw new CircuitBreakerOpenException(
                                "circuit breaker half-open, probe budget in use");
                    }
                    probesInFlight++;
                    probe = true;
                }
                case OPEN -> {
                    rejected.incrementAndGet();
                    throw new CircuitBreakerOpenException("circuit breaker is open");
                }
                default -> throw new AssertionError(state);
            }
            admittedGeneration = generation;
        }
        try {
            T result = call.call();
            onSuccess(probe, admittedGeneration);
            return result;
        } catch (Exception | Error e) {
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            onFailure(probe, admittedGeneration);
            throw e;
        }
    }

    private void onSuccess(boolean probe, long admittedGeneration) {
        success.incrementAndGet();
        synchronized (lock) {
            if (admittedGeneration != generation) return; // stale episode
            if (!probe) {
                consecutiveFailures = 0;
                return;
            }
            probesInFlight--;
            if (++probesSucceeded >= config.halfOpenProbes()) {
                transitionLocked(State.CLOSED);
                consecutiveFailures = 0;
            }
        }
    }

    private void onFailure(boolean probe, long admittedGeneration) {
        failure.incrementAndGet();
        synchronized (lock) {
            if (admittedGeneration != generation) return; // stale episode
            if (probe) {
                // Dependency still unhealthy: reopen for a fresh window.
                openedAt = clock.instant();
                consecutiveFailures = config.failureThreshold();
                transitionLocked(State.OPEN);
            } else if (++consecutiveFailures >= config.failureThreshold()) {
                openedAt = clock.instant();
                transitionLocked(State.OPEN);
            }
        }
    }

    /** OPEN -&gt; HALF_OPEN once the open duration has elapsed. Caller holds lock. */
    private void maybeHalfOpenLocked() {
        if (state == State.OPEN && !clock.instant().isBefore(openedAt.plus(config.openDuration()))) {
            transitionLocked(State.HALF_OPEN);
        }
    }

    private void transitionLocked(State next) {
        state = next;
        probesInFlight = 0;
        probesSucceeded = 0;
        generation++;
    }

    public State state() {
        synchronized (lock) {
            maybeHalfOpenLocked();
            return state;
        }
    }

    public int consecutiveFailures() {
        synchronized (lock) {
            return consecutiveFailures;
        }
    }

    public Metrics metrics() {
        return new Metrics(success.get(), failure.get(), rejected.get());
    }

    public Config config() {
        return config;
    }

    /** Manual recovery: back to CLOSED with counters and metrics cleared. */
    public void reset() {
        synchronized (lock) {
            transitionLocked(State.CLOSED);
            consecutiveFailures = 0;
            openedAt = null;
        }
        success.set(0);
        failure.set(0);
        rejected.set(0);
    }
}
