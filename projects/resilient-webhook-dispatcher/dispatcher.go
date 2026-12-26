// Package resilientwebhook delivers signed webhooks with bounded retries,
// idempotency, Retry-After support, and a circuit breaker.
package resilientwebhook

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

var (
	ErrCircuitOpen      = errors.New("circuit breaker is open")
	ErrPermanent        = errors.New("permanent delivery failure")
	ErrRetriesExhausted = errors.New("delivery retries exhausted")
)

const maxPayloadBytes = 1 << 20

type Event struct {
	ID      string // Stable across retries; receivers deduplicate on it.
	Type    string
	Payload []byte // Exact bytes that are signed and sent.
}

type Result struct {
	Attempts   int
	StatusCode int
}

type Metrics struct {
	Attempts       uint64
	Successes      uint64
	Failures       uint64
	Retries        uint64
	CircuitRejects uint64
}

type Config struct {
	Endpoint         string
	Secret           []byte
	Client           *http.Client
	MaxAttempts      int
	BaseDelay        time.Duration
	MaxDelay         time.Duration
	FailureThreshold int
	Cooldown         time.Duration

	// Injectable for deterministic tests.
	Now    func() time.Time
	Sleep  func(context.Context, time.Duration) error
	Jitter func(time.Duration) time.Duration
}

type breakerState int

const (
	breakerClosed breakerState = iota
	breakerOpen
	breakerHalfOpen
)

type Dispatcher struct {
	cfg Config

	mu                  sync.Mutex
	state               breakerState
	consecutiveFailures int
	openedAt            time.Time
	probeInFlight       bool

	attempts       atomic.Uint64
	successes      atomic.Uint64
	failures       atomic.Uint64
	retries        atomic.Uint64
	circuitRejects atomic.Uint64
}

func New(cfg Config) (*Dispatcher, error) {
	u, err := url.Parse(cfg.Endpoint)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" || u.User != nil {
		return nil, fmt.Errorf("endpoint must be an http(s) URL without credentials")
	}
	if len(cfg.Secret) < 16 {
		return nil, fmt.Errorf("secret must be at least 16 bytes")
	}
	if cfg.MaxAttempts <= 0 {
		cfg.MaxAttempts = 4
	}
	if cfg.BaseDelay <= 0 {
		cfg.BaseDelay = 200 * time.Millisecond
	}
	if cfg.MaxDelay < cfg.BaseDelay {
		cfg.MaxDelay = 30 * time.Second
	}
	if cfg.FailureThreshold <= 0 {
		cfg.FailureThreshold = 5
	}
	if cfg.Cooldown <= 0 {
		cfg.Cooldown = 30 * time.Second
	}
	if cfg.Client == nil {
		cfg.Client = &http.Client{Timeout: 10 * time.Second}
	}
	// Never follow redirects for webhooks: a redirect can silently change the
	// destination and turn a signed POST into a different request.
	clientCopy := *cfg.Client
	clientCopy.CheckRedirect = func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}
	cfg.Client = &clientCopy
	if cfg.Now == nil {
		cfg.Now = time.Now
	}
	if cfg.Sleep == nil {
		cfg.Sleep = sleepContext
	}
	if cfg.Jitter == nil {
		cfg.Jitter = func(ceiling time.Duration) time.Duration {
			if ceiling <= 0 {
				return 0
			}
			return time.Duration(rand.Int64N(int64(ceiling) + 1))
		}
	}
	cfg.Secret = append([]byte(nil), cfg.Secret...)
	return &Dispatcher{cfg: cfg}, nil
}

func sleepContext(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

// Deliver sends one event. Delivery is at-least-once: the stable event ID is
// also sent as Idempotency-Key so the receiver can safely deduplicate.
func (d *Dispatcher) Deliver(ctx context.Context, event Event) (Result, error) {
	if strings.TrimSpace(event.ID) == "" || strings.TrimSpace(event.Type) == "" {
		return Result{}, fmt.Errorf("event ID and type are required")
	}
	if len(event.Payload) > maxPayloadBytes {
		return Result{}, fmt.Errorf("payload exceeds %d bytes", maxPayloadBytes)
	}
	probe, err := d.before()
	if err != nil {
		d.circuitRejects.Add(1)
		return Result{}, err
	}

	var result Result
	var lastErr error
	for attempt := 1; attempt <= d.cfg.MaxAttempts; attempt++ {
		result.Attempts = attempt
		d.attempts.Add(1)
		status, retryAfter, err := d.sendOnce(ctx, event, attempt)
		result.StatusCode = status
		if err == nil && status >= 200 && status < 300 {
			d.successes.Add(1)
			d.after(probe, true)
			return result, nil
		}
		if err != nil {
			lastErr = err
		} else {
			lastErr = fmt.Errorf("receiver returned HTTP %d", status)
		}
		if ctx.Err() != nil {
			d.failures.Add(1)
			d.after(probe, false)
			return result, ctx.Err()
		}
		if !retryable(status, err) {
			d.failures.Add(1)
			d.after(probe, false)
			return result, fmt.Errorf("%w: %v", ErrPermanent, lastErr)
		}
		if attempt == d.cfg.MaxAttempts {
			break
		}
		d.retries.Add(1)
		delay := d.backoff(attempt)
		if retryAfter > delay {
			delay = retryAfter
		}
		if delay > d.cfg.MaxDelay {
			delay = d.cfg.MaxDelay
		}
		if err := d.cfg.Sleep(ctx, delay); err != nil {
			d.failures.Add(1)
			d.after(probe, false)
			return result, err
		}
	}
	d.failures.Add(1)
	d.after(probe, false)
	return result, fmt.Errorf("%w: %v", ErrRetriesExhausted, lastErr)
}

func (d *Dispatcher) sendOnce(ctx context.Context, event Event, attempt int) (int, time.Duration, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, d.cfg.Endpoint, bytes.NewReader(event.Payload))
	if err != nil {
		return 0, 0, err
	}
	timestamp := d.cfg.Now().Unix()
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Idempotency-Key", event.ID)
	req.Header.Set("X-Webhook-ID", event.ID)
	req.Header.Set("X-Webhook-Type", event.Type)
	req.Header.Set("X-Webhook-Timestamp", strconv.FormatInt(timestamp, 10))
	req.Header.Set("X-Webhook-Attempt", strconv.Itoa(attempt))
	req.Header.Set("X-Webhook-Signature", "v1="+Sign(d.cfg.Secret, event.ID, timestamp, event.Payload))

	resp, err := d.cfg.Client.Do(req)
	if err != nil {
		return 0, 0, err
	}
	defer resp.Body.Close()
	// Drain a bounded amount so healthy connections can be reused without
	// letting a receiver force unbounded reads.
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
	return resp.StatusCode, parseRetryAfter(resp.Header.Get("Retry-After"), d.cfg.Now()), nil
}

func retryable(status int, err error) bool {
	if err != nil {
		return true
	}
	return status == http.StatusRequestTimeout || status == http.StatusTooManyRequests || status >= 500
}

func (d *Dispatcher) backoff(attempt int) time.Duration {
	ceiling := d.cfg.BaseDelay
	for i := 1; i < attempt && ceiling < d.cfg.MaxDelay; i++ {
		ceiling *= 2
	}
	if ceiling > d.cfg.MaxDelay {
		ceiling = d.cfg.MaxDelay
	}
	return d.cfg.Jitter(ceiling)
}

func parseRetryAfter(value string, now time.Time) time.Duration {
	if value == "" {
		return 0
	}
	if seconds, err := strconv.Atoi(value); err == nil && seconds > 0 {
		return time.Duration(seconds) * time.Second
	}
	if when, err := http.ParseTime(value); err == nil {
		if delay := when.Sub(now); delay > 0 {
			return delay
		}
	}
	return 0
}

func (d *Dispatcher) before() (probe bool, err error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	switch d.state {
	case breakerOpen:
		if d.cfg.Now().Sub(d.openedAt) < d.cfg.Cooldown {
			return false, ErrCircuitOpen
		}
		d.state = breakerHalfOpen
		d.probeInFlight = true
		return true, nil
	case breakerHalfOpen:
		if d.probeInFlight {
			return false, ErrCircuitOpen
		}
		d.probeInFlight = true
		return true, nil
	default:
		return false, nil
	}
}

func (d *Dispatcher) after(probe, success bool) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if probe {
		d.probeInFlight = false
		if success {
			d.state = breakerClosed
			d.consecutiveFailures = 0
		} else {
			d.state = breakerOpen
			d.openedAt = d.cfg.Now()
		}
		return
	}
	if success {
		d.consecutiveFailures = 0
		return
	}
	d.consecutiveFailures++
	if d.consecutiveFailures >= d.cfg.FailureThreshold {
		d.state = breakerOpen
		d.openedAt = d.cfg.Now()
	}
}

func (d *Dispatcher) Metrics() Metrics {
	return Metrics{
		Attempts:       d.attempts.Load(),
		Successes:      d.successes.Load(),
		Failures:       d.failures.Load(),
		Retries:        d.retries.Load(),
		CircuitRejects: d.circuitRejects.Load(),
	}
}

// Sign returns the hex HMAC-SHA256 over "id.timestamp.raw-body".
func Sign(secret []byte, id string, timestamp int64, payload []byte) string {
	mac := hmac.New(sha256.New, secret)
	fmt.Fprintf(mac, "%s.%d.", id, timestamp)
	mac.Write(payload)
	return hex.EncodeToString(mac.Sum(nil))
}

// Verify checks a signature in constant time and rejects stale timestamps.
func Verify(secret []byte, id string, timestamp int64, payload []byte, signature string, now time.Time, tolerance time.Duration) bool {
	if tolerance < 0 {
		return false
	}
	delta := now.Unix() - timestamp
	if delta < 0 {
		delta = -delta
	}
	if delta > int64(tolerance/time.Second) {
		return false
	}
	signature = strings.TrimPrefix(signature, "v1=")
	expected := Sign(secret, id, timestamp, payload)
	return hmac.Equal([]byte(expected), []byte(signature))
}
