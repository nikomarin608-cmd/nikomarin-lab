import java.util.Objects;
import java.util.concurrent.Callable;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Thread-safe bulkhead: at most {@code maxConcurrent} calls run at once,
 * so one slow dependency cannot consume every thread in the process.
 *
 * <p>Admission is fail-fast ({@link Semaphore#tryAcquire()}): excess calls
 * are rejected immediately with {@link BulkheadFullException} instead of
 * queueing, which keeps latency bounded and back-pressure visible to the
 * caller. There is deliberately no wait queue or timeout knob.
 */
public final class Bulkhead {

    private final int maxConcurrent;
    private final Semaphore permits;
    private final AtomicLong success = new AtomicLong();
    private final AtomicLong failure = new AtomicLong();
    private final AtomicLong rejected = new AtomicLong();

    public Bulkhead(int maxConcurrent) {
        if (maxConcurrent < 1) throw new IllegalArgumentException("maxConcurrent must be >= 1");
        this.maxConcurrent = maxConcurrent;
        this.permits = new Semaphore(maxConcurrent);
    }

    /**
     * Runs {@code call} if a permit is free.
     *
     * @throws BulkheadFullException if rejected without running
     * @throws Exception whatever {@code call} itself throws, unchanged
     */
    public <T> T execute(Callable<T> call) throws Exception {
        Objects.requireNonNull(call, "call");
        if (!permits.tryAcquire()) {
            rejected.incrementAndGet();
            throw new BulkheadFullException(
                    "bulkhead full (" + maxConcurrent + " concurrent calls)");
        }
        try {
            T result = call.call();
            success.incrementAndGet();
            return result;
        } catch (Exception | Error e) {
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            failure.incrementAndGet();
            throw e;
        } finally {
            permits.release();
        }
    }

    public int maxConcurrent() {
        return maxConcurrent;
    }

    public int availablePermits() {
        return permits.availablePermits();
    }

    public Metrics metrics() {
        return new Metrics(success.get(), failure.get(), rejected.get());
    }
}
