/** Thrown when a call is rejected without running because every bulkhead
 *  permit is already in use. */
public class BulkheadFullException extends RuntimeException {
    public BulkheadFullException(String message) {
        super(message);
    }
}
