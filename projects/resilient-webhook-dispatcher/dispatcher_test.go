package resilientwebhook

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

var testSecret = []byte("0123456789abcdef0123456789abcdef")

func testDispatcher(t *testing.T, endpoint string, mutate func(*Config)) (*Dispatcher, *[]time.Duration) {
	t.Helper()
	delays := &[]time.Duration{}
	cfg := Config{
		Endpoint:         endpoint,
		Secret:           testSecret,
		MaxAttempts:      4,
		BaseDelay:        100 * time.Millisecond,
		MaxDelay:         2 * time.Second,
		FailureThreshold: 2,
		Cooldown:         time.Minute,
		Jitter:           func(d time.Duration) time.Duration { return d },
		Sleep: func(_ context.Context, d time.Duration) error {
			*delays = append(*delays, d)
			return nil
		},
	}
	if mutate != nil {
		mutate(&cfg)
	}
	d, err := New(cfg)
	if err != nil {
		t.Fatal(err)
	}
	return d, delays
}

func TestDeliverSuccessSignsRawBodyAndStableID(t *testing.T) {
	var gotID, gotKey, gotSig, gotTS string
	var gotBody []byte
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotID = r.Header.Get("X-Webhook-ID")
		gotKey = r.Header.Get("Idempotency-Key")
		gotSig = r.Header.Get("X-Webhook-Signature")
		gotTS = r.Header.Get("X-Webhook-Timestamp")
		gotBody, _ = io.ReadAll(r.Body)
		w.WriteHeader(http.StatusAccepted)
	}))
	defer srv.Close()

	d, _ := testDispatcher(t, srv.URL, nil)
	payload := []byte(`{"order":42}`)
	result, err := d.Deliver(context.Background(), Event{ID: "evt-1", Type: "order.paid", Payload: payload})
	if err != nil {
		t.Fatal(err)
	}
	if result.Attempts != 1 || result.StatusCode != http.StatusAccepted {
		t.Fatalf("unexpected result: %+v", result)
	}
	if gotID != "evt-1" || gotKey != "evt-1" || string(gotBody) != string(payload) {
		t.Fatalf("headers/body mismatch: id=%q key=%q body=%s", gotID, gotKey, gotBody)
	}
	ts, _ := strconv.ParseInt(gotTS, 10, 64)
	if !Verify(testSecret, gotID, ts, gotBody, gotSig, time.Unix(ts, 0), time.Minute) {
		t.Fatal("signature did not verify")
	}
}

func TestRetryThenSuccessKeepsIDAndBacksOff(t *testing.T) {
	var calls atomic.Int32
	var idsMu sync.Mutex
	var ids []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		idsMu.Lock()
		ids = append(ids, r.Header.Get("Idempotency-Key"))
		idsMu.Unlock()
		if calls.Add(1) < 3 {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	d, delays := testDispatcher(t, srv.URL, nil)
	result, err := d.Deliver(context.Background(), Event{ID: "evt-2", Type: "x", Payload: []byte(`{}`)})
	if err != nil {
		t.Fatal(err)
	}
	if result.Attempts != 3 || calls.Load() != 3 {
		t.Fatalf("attempts=%d calls=%d", result.Attempts, calls.Load())
	}
	if fmt.Sprint(ids) != "[evt-2 evt-2 evt-2]" {
		t.Fatalf("unstable idempotency keys: %v", ids)
	}
	if len(*delays) != 2 || (*delays)[0] != 100*time.Millisecond || (*delays)[1] != 200*time.Millisecond {
		t.Fatalf("unexpected delays: %v", *delays)
	}
	if m := d.Metrics(); m.Attempts != 3 || m.Retries != 2 || m.Successes != 1 {
		t.Fatalf("unexpected metrics: %+v", m)
	}
}

func TestPermanentFailureDoesNotRetry(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		w.WriteHeader(http.StatusBadRequest)
	}))
	defer srv.Close()

	d, delays := testDispatcher(t, srv.URL, nil)
	_, err := d.Deliver(context.Background(), Event{ID: "evt-3", Type: "x", Payload: []byte(`{}`)})
	if !errors.Is(err, ErrPermanent) {
		t.Fatalf("expected permanent error, got %v", err)
	}
	if calls.Load() != 1 || len(*delays) != 0 {
		t.Fatalf("retried permanent failure: calls=%d delays=%v", calls.Load(), *delays)
	}
}

func TestRetryAfterWinsButIsCapped(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			w.Header().Set("Retry-After", "30")
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	d, delays := testDispatcher(t, srv.URL, nil)
	if _, err := d.Deliver(context.Background(), Event{ID: "evt-4", Type: "x", Payload: []byte(`{}`)}); err != nil {
		t.Fatal(err)
	}
	if len(*delays) != 1 || (*delays)[0] != 2*time.Second {
		t.Fatalf("Retry-After not capped: %v", *delays)
	}
}

func TestContextCancelDuringBackoff(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer srv.Close()

	ctx, cancel := context.WithCancel(context.Background())
	d, _ := testDispatcher(t, srv.URL, func(cfg *Config) {
		cfg.Sleep = func(ctx context.Context, _ time.Duration) error {
			cancel()
			<-ctx.Done()
			return ctx.Err()
		}
	})
	_, err := d.Deliver(ctx, Event{ID: "evt-5", Type: "x", Payload: []byte(`{}`)})
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("expected context cancellation, got %v", err)
	}
}

func TestCircuitBreakerOpensAndHalfOpenProbeRecovers(t *testing.T) {
	var calls atomic.Int32
	var healthy atomic.Bool
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if healthy.Load() {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.WriteHeader(http.StatusBadRequest)
	}))
	defer srv.Close()

	now := time.Unix(1_700_000_000, 0)
	d, _ := testDispatcher(t, srv.URL, func(cfg *Config) {
		cfg.MaxAttempts = 1
		cfg.Now = func() time.Time { return now }
	})
	event := Event{ID: "evt-6", Type: "x", Payload: []byte(`{}`)}
	for i := 0; i < 2; i++ {
		if _, err := d.Deliver(context.Background(), event); !errors.Is(err, ErrPermanent) {
			t.Fatalf("failure %d: %v", i, err)
		}
	}
	if _, err := d.Deliver(context.Background(), event); !errors.Is(err, ErrCircuitOpen) {
		t.Fatalf("expected open circuit, got %v", err)
	}
	if calls.Load() != 2 {
		t.Fatalf("open circuit still called receiver: %d", calls.Load())
	}
	now = now.Add(2 * time.Minute)
	healthy.Store(true)
	if _, err := d.Deliver(context.Background(), event); err != nil {
		t.Fatalf("half-open probe failed: %v", err)
	}
	if _, err := d.Deliver(context.Background(), event); err != nil {
		t.Fatalf("circuit did not close after probe: %v", err)
	}
	if m := d.Metrics(); m.CircuitRejects != 1 || m.Successes != 2 {
		t.Fatalf("unexpected metrics: %+v", m)
	}
}

func TestVerifyRejectsTamperAndStaleTimestamp(t *testing.T) {
	now := time.Unix(1_700_000_000, 0)
	payload := []byte(`{"amount":10}`)
	sig := Sign(testSecret, "evt-7", now.Unix(), payload)
	if Verify(testSecret, "evt-7", now.Unix(), []byte(`{"amount":999}`), sig, now, time.Minute) {
		t.Fatal("tampered payload verified")
	}
	if Verify(testSecret, "evt-7", now.Unix(), payload, sig, now.Add(10*time.Minute), time.Minute) {
		t.Fatal("stale timestamp verified")
	}
}

func TestConcurrentDeliveries(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	d, _ := testDispatcher(t, srv.URL, nil)
	var wg sync.WaitGroup
	errs := make(chan error, 32)
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			_, err := d.Deliver(context.Background(), Event{
				ID: fmt.Sprintf("evt-%d", i), Type: "x", Payload: []byte(`{}`),
			})
			errs <- err
		}(i)
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	if calls.Load() != 32 || d.Metrics().Successes != 32 {
		t.Fatalf("calls=%d metrics=%+v", calls.Load(), d.Metrics())
	}
}

func TestValidation(t *testing.T) {
	if _, err := New(Config{Endpoint: "ftp://example.com", Secret: testSecret}); err == nil {
		t.Fatal("accepted non-http endpoint")
	}
	if _, err := New(Config{Endpoint: "https://user:pass@example.com", Secret: testSecret}); err == nil {
		t.Fatal("accepted endpoint credentials")
	}
	if _, err := New(Config{Endpoint: "https://example.com", Secret: []byte("short")}); err == nil {
		t.Fatal("accepted short secret")
	}
	d, _ := testDispatcher(t, "https://example.com/hook", nil)
	if _, err := d.Deliver(context.Background(), Event{Type: "x"}); err == nil {
		t.Fatal("accepted missing event ID")
	}
	if _, err := d.Deliver(context.Background(), Event{
		ID: "big", Type: "x", Payload: make([]byte, maxPayloadBytes+1),
	}); err == nil {
		t.Fatal("accepted oversized payload")
	}
}
