/** Thrown when a call is rejected without running because the breaker is open
 *  (or its half-open probe budget is already in use). */
public class CircuitBreakerOpenException extends RuntimeException {
    public CircuitBreakerOpenException(String message) {
        super(message);
    }
}
