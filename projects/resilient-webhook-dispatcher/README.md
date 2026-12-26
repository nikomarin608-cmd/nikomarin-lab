# Resilient Webhook Dispatcher (Go)

A small, dependency-free Go package for at-least-once webhook delivery.

## What it demonstrates

- Stable event ID sent as `Idempotency-Key` on every retry
- HMAC-SHA256 signature over `id.timestamp.raw-body`, verified in constant time
- Fresh timestamp per attempt and replay-window checking
- Bounded exponential backoff with full jitter
- `Retry-After` support, capped by the configured maximum delay
- Retry only network errors, `408`, `429`, and `5xx`; other `4xx` and `3xx` are permanent
- Redirects are not followed, so a signed POST cannot silently change destination
- Circuit breaker: closed → open → half-open with exactly one probe
- Context cancellation during requests and backoff
- Payload and response-body limits, endpoint validation, atomic metrics
- Deterministic tests through injected clock, sleep, and jitter

## Run

```bash
go vet ./...
go test -race ./...
```

## Delivery contract

Delivery is **at-least-once**, never exactly-once. A receiver must deduplicate
on `X-Webhook-ID` / `Idempotency-Key`, verify the signature against the exact
raw body before parsing JSON, and reject timestamps outside its tolerance.

The caller owns endpoint allowlisting and SSRF policy: this package validates
URL shape, but deciding which destinations a product may call is an
application-level trust decision.

## Debugging notes

The first design risk was treating every failure alike. The final policy
separates transient failures from permanent receiver rejections, because
retrying a `400` only amplifies load. A second risk was a stale signed
timestamp on later retries; each attempt is therefore signed again while the
event ID stays stable. Tests reproduce both cases before asserting the fix.

## Sources consulted

- Go HTTP client timeouts, retries, jitter, idempotency, and circuit breakers:
  https://syntaxpilot-learning-2026.web.app/courses/go/go_ep63/
- Reliability patterns in Go:
  https://engineers-musings.dev/blog/go/production/13-reliability-patterns/
- Webhook delivery, retries, and signature verification:
  https://faizahmed.in/designing-webhooks-delivery-retries-signature-verification/
