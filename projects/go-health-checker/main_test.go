package main

import (
	"context"
	"errors"
	"testing"
	"time"
)

func TestRun(t *testing.T) {
	res := Run(context.Background(), map[string]Checker{
		"ok":   func(context.Context) error { return nil },
		"bad":  func(context.Context) error { return errors.New("down") },
		"slow": func(ctx context.Context) error { <-ctx.Done(); return ctx.Err() },
	})
	if len(res) != 3 {
		t.Fatal(len(res))
	}
	ok := 0
	for _, r := range res {
		if r.OK {
			ok++
		}
	}
	if ok != 1 {
		t.Fatal(ok)
	}
	_ = time.Second
}
