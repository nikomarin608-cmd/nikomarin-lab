/** Immutable snapshot of call counters. Rejected calls never ran the target. */
public record Metrics(long success, long failure, long rejected) {
    public long total() {
        return success + failure + rejected;
    }
}
