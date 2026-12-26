import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/** Plain-main test harness: no test framework, manual assertions, exit code. */
public class CircuitBreakerTest {

    private static int passed;
    private static int failed;

    /** Test clock: time only moves when the test says so. */
    static final class MutableClock extends Clock {
        private Instant now = Instant.parse("2026-01-01T00:00:00Z");
        void advance(Duration d) { now = now.plus(d); }
        @Override public Instant instant() { return now; }
        @Override public ZoneId getZone() { return ZoneOffset.UTC; }
        @Override public Clock withZone(ZoneId zone) { return this; }
    }

    private static void check(String name, boolean condition) {
        if (condition) {
            passed++;
            System.out.println("PASS " + name);
        } else {
            failed++;
            System.out.println("FAIL " + name);
        }
    }

    private interface ThrowingRunnable { void run() throws Exception; }

    private static void expectThrows(String name, Class<? extends Throwable> type, ThrowingRunnable body) {
        try {
            body.run();
            check(name, false);
        } catch (Throwable t) {
            check(name, type.isInstance(t));
        }
    }

    private static final Callable<String> OK = () -> "ok";
    private static final Callable<String> BOOM = () -> { throw new IllegalStateException("boom"); };

    private static CircuitBreaker breaker(MutableClock clock, int threshold, int probes) {
        return new CircuitBreaker(
                new CircuitBreaker.Config(threshold, Duration.ofSeconds(30), probes), clock);
    }

    public static void main(String[] args) throws Exception {
        closedStateAndCounting();
        opensAndRejectsFast();
        probeSuccessCloses();
        probeFailureReopens();
        halfOpenProbeBudget();
        staleCompletionIgnored();
        bulkheadLimits();
        bulkheadUnderVirtualThreads();
        breakerUnderVirtualThreads();
        compositionAndReset();
        configValidation();

        System.out.printf("%n%d passed, %d failed%n", passed, failed);
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void closedStateAndCounting() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 3, 1);

        check("success value passes through", "ok".equals(cb.execute(OK)));
        check("starts CLOSED", cb.state() == CircuitBreaker.State.CLOSED);

        expectThrows("failure propagates original exception",
                IllegalStateException.class, () -> cb.execute(BOOM));
        cb.execute(OK); // success must reset the consecutive-failure count
        expectThrows("failure 1 after reset", IllegalStateException.class, () -> cb.execute(BOOM));
        expectThrows("failure 2 after reset", IllegalStateException.class, () -> cb.execute(BOOM));
        check("still CLOSED below threshold (success reset the count)",
                cb.state() == CircuitBreaker.State.CLOSED && cb.consecutiveFailures() == 2);
        check("metrics count success/failure",
                cb.metrics().equals(new Metrics(2, 3, 0)));
    }

    private static void opensAndRejectsFast() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 3, 1);
        for (int i = 0; i < 3; i++) {
            try { cb.execute(BOOM); } catch (IllegalStateException expected) { }
        }
        check("opens after failure threshold", cb.state() == CircuitBreaker.State.OPEN);

        var invocations = new AtomicInteger();
        expectThrows("OPEN rejects fast with typed exception",
                CircuitBreakerOpenException.class,
                () -> cb.execute(() -> { invocations.incrementAndGet(); return "ok"; }));
        check("rejected call never ran", invocations.get() == 0);
        check("rejection counted in metrics", cb.metrics().equals(new Metrics(0, 3, 1)));

        clock.advance(Duration.ofSeconds(29));
        check("still OPEN just before open duration elapses",
                cb.state() == CircuitBreaker.State.OPEN);
        clock.advance(Duration.ofSeconds(1));
        check("HALF_OPEN once open duration elapses",
                cb.state() == CircuitBreaker.State.HALF_OPEN);
    }

    private static void probeSuccessCloses() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 2, 1);
        for (int i = 0; i < 2; i++) {
            try { cb.execute(BOOM); } catch (IllegalStateException expected) { }
        }
        clock.advance(Duration.ofSeconds(30));
        check("successful probe closes breaker",
                "ok".equals(cb.execute(OK)) && cb.state() == CircuitBreaker.State.CLOSED);
        check("normal calls flow after closing", "ok".equals(cb.execute(OK)));
        check("failure count cleared after closing", cb.consecutiveFailures() == 0);
    }

    private static void probeFailureReopens() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 2, 1);
        for (int i = 0; i < 2; i++) {
            try { cb.execute(BOOM); } catch (IllegalStateException expected) { }
        }
        clock.advance(Duration.ofSeconds(30));
        expectThrows("failing probe propagates", IllegalStateException.class, () -> cb.execute(BOOM));
        check("failing probe reopens breaker", cb.state() == CircuitBreaker.State.OPEN);

        clock.advance(Duration.ofSeconds(29)); // fresh window starts at probe failure
        expectThrows("reopened breaker rejects during fresh window",
                CircuitBreakerOpenException.class, () -> cb.execute(OK));
        clock.advance(Duration.ofSeconds(1));
        check("probe after fresh window can close it",
                "ok".equals(cb.execute(OK)) && cb.state() == CircuitBreaker.State.CLOSED);
    }

    private static void halfOpenProbeBudget() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 1, 2); // needs 2 successful probes, max 2 at once
        try { cb.execute(BOOM); } catch (IllegalStateException expected) { }
        clock.advance(Duration.ofSeconds(30));

        var releaseA = new CountDownLatch(1);
        var releaseB = new CountDownLatch(1);
        var started = new CountDownLatch(2);
        Callable<String> probeA = () -> { started.countDown(); releaseA.await(); return "a"; };
        Callable<String> probeB = () -> { started.countDown(); releaseB.await(); return "b"; };
        var error = new AtomicReference<Throwable>();
        Thread a = Thread.ofVirtual().start(() -> runQuietly(cb, probeA, error));
        Thread b = Thread.ofVirtual().start(() -> runQuietly(cb, probeB, error));
        check("both probes admitted concurrently", started.await(5, TimeUnit.SECONDS));

        expectThrows("third call rejected while probe budget in use",
                CircuitBreakerOpenException.class, () -> cb.execute(OK));

        releaseA.countDown();
        a.join();
        check("one of two probe successes is not enough to close",
                cb.state() == CircuitBreaker.State.HALF_OPEN);
        expectThrows("no extra probe admitted beyond the closing budget",
                CircuitBreakerOpenException.class, () -> cb.execute(OK));

        releaseB.countDown();
        b.join();
        check("second probe success closes breaker",
                error.get() == null && cb.state() == CircuitBreaker.State.CLOSED);
    }

    private static void runQuietly(CircuitBreaker cb, Callable<String> call,
                                   AtomicReference<Throwable> error) {
        try { cb.execute(call); } catch (Throwable t) { error.compareAndSet(null, t); }
    }

    private static void staleCompletionIgnored() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 2, 1);
        var release = new CountDownLatch(1);
        var started = new CountDownLatch(1);
        Thread slow = Thread.ofVirtual().start(() -> {
            try {
                cb.execute(() -> { started.countDown(); release.await(); return "slow-ok"; });
            } catch (Exception ignored) { }
        });
        started.await(5, TimeUnit.SECONDS); // admitted while CLOSED, still running
        for (int i = 0; i < 2; i++) {
            try { cb.execute(BOOM); } catch (IllegalStateException expected) { }
        }
        check("breaker opened while slow call in flight", cb.state() == CircuitBreaker.State.OPEN);
        release.countDown();
        slow.join();
        check("stale success does not close an open breaker",
                cb.state() == CircuitBreaker.State.OPEN && cb.metrics().success() == 1);
    }

    private static void bulkheadLimits() throws Exception {
        var bulkhead = new Bulkhead(2);
        var release = new CountDownLatch(1);
        var started = new CountDownLatch(2);
        Callable<String> blocking = () -> { started.countDown(); release.await(); return "ok"; };
        Thread t1 = Thread.ofVirtual().start(() -> runBulkheadQuietly(bulkhead, blocking));
        Thread t2 = Thread.ofVirtual().start(() -> runBulkheadQuietly(bulkhead, blocking));
        check("bulkhead admits up to its limit", started.await(5, TimeUnit.SECONDS));

        var invocations = new AtomicInteger();
        expectThrows("bulkhead rejects excess with typed exception",
                BulkheadFullException.class,
                () -> bulkhead.execute(() -> { invocations.incrementAndGet(); return "ok"; }));
        check("bulkhead-rejected call never ran", invocations.get() == 0);

        release.countDown();
        t1.join();
        t2.join();
        check("permits returned after completion", bulkhead.availablePermits() == 2);

        expectThrows("bulkhead failure propagates",
                IllegalStateException.class, () -> bulkhead.execute(BOOM));
        check("permit returned after failure too",
                bulkhead.availablePermits() == 2 && "ok".equals(bulkhead.execute(OK)));
        check("bulkhead metrics exact", bulkhead.metrics().equals(new Metrics(3, 1, 1)));
    }

    private static void runBulkheadQuietly(Bulkhead bulkhead, Callable<String> call) {
        try { bulkhead.execute(call); } catch (Exception ignored) { }
    }

    private static void bulkheadUnderVirtualThreads() throws Exception {
        int limit = 8;
        int callers = 50;
        var bulkhead = new Bulkhead(limit);
        var inFlight = new AtomicInteger();
        var maxInFlight = new AtomicInteger();
        var entered = new CountDownLatch(limit);
        var release = new CountDownLatch(1);
        Callable<String> blocking = () -> {
            int now = inFlight.incrementAndGet();
            maxInFlight.accumulateAndGet(now, Math::max);
            entered.countDown();
            release.await();
            inFlight.decrementAndGet();
            return "ok";
        };
        Thread[] threads = new Thread[callers];
        for (int i = 0; i < callers; i++) {
            threads[i] = Thread.ofVirtual().start(() -> runBulkheadQuietly(bulkhead, blocking));
        }
        check("virtual threads fill the bulkhead", entered.await(5, TimeUnit.SECONDS));
        // Admitted calls block on the latch, so every other caller must reject.
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (bulkhead.metrics().rejected() < callers - limit && System.nanoTime() < deadline) {
            Thread.sleep(1);
        }
        release.countDown();
        for (Thread t : threads) t.join();
        check("concurrency never exceeded bulkhead limit", maxInFlight.get() == limit);
        check("virtual-thread bulkhead metrics exact",
                bulkhead.metrics().equals(new Metrics(limit, 0, callers - limit)));
    }

    private static void breakerUnderVirtualThreads() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 10, 1);
        int callers = 100;
        Thread[] threads = new Thread[callers];
        for (int i = 0; i < callers; i++) {
            threads[i] = Thread.ofVirtual().start(() -> {
                try { cb.execute(BOOM); } catch (Exception expected) { }
            });
        }
        for (Thread t : threads) t.join();
        Metrics m = cb.metrics();
        check("concurrent failures open the breaker", cb.state() == CircuitBreaker.State.OPEN);
        check("every concurrent call accounted for (failure or rejected)",
                m.success() == 0 && m.failure() >= 10 && m.failure() + m.rejected() == callers);

        var healthy = breaker(clock, 5, 1);
        Thread[] okThreads = new Thread[200];
        for (int i = 0; i < okThreads.length; i++) {
            okThreads[i] = Thread.ofVirtual().start(() -> {
                try { healthy.execute(OK); } catch (Exception ignored) { }
            });
        }
        for (Thread t : okThreads) t.join();
        check("200 concurrent successes all counted, breaker stays CLOSED",
                healthy.metrics().equals(new Metrics(200, 0, 0))
                        && healthy.state() == CircuitBreaker.State.CLOSED);
    }

    private static void compositionAndReset() throws Exception {
        var clock = new MutableClock();
        var cb = breaker(clock, 1, 1);
        var bulkhead = new Bulkhead(4);
        Callable<String> composed = () -> bulkhead.execute(() -> cb.execute(OK));
        check("bulkhead + breaker composition passes calls through",
                "ok".equals(composed.call()));

        try { bulkhead.execute(() -> cb.execute(BOOM)); } catch (IllegalStateException expected) { }
        expectThrows("composed call rejected fast once breaker open",
                CircuitBreakerOpenException.class, composed::call);
        check("breaker rejection does not leak bulkhead permits",
                bulkhead.availablePermits() == 4);

        cb.reset();
        check("reset closes breaker and clears metrics",
                cb.state() == CircuitBreaker.State.CLOSED
                        && cb.metrics().equals(new Metrics(0, 0, 0))
                        && "ok".equals(cb.execute(OK)));
    }

    private static void configValidation() {
        expectThrows("failureThreshold 0 rejected", IllegalArgumentException.class,
                () -> new CircuitBreaker.Config(0, Duration.ofSeconds(1), 1));
        expectThrows("zero openDuration rejected", IllegalArgumentException.class,
                () -> new CircuitBreaker.Config(1, Duration.ZERO, 1));
        expectThrows("halfOpenProbes 0 rejected", IllegalArgumentException.class,
                () -> new CircuitBreaker.Config(1, Duration.ofSeconds(1), 0));
        expectThrows("bulkhead limit 0 rejected", IllegalArgumentException.class,
                () -> new Bulkhead(0));
    }
}
