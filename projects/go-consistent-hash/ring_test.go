package consistenthash

import (
	"fmt"
	"sync"
	"testing"
)

func keys(n int) []string {
	out := make([]string, n)
	for i := range out {
		out[i] = fmt.Sprintf("key-%d", i)
	}
	return out
}

func TestEmptyRing(t *testing.T) {
	if _, err := New(10).Get("k"); err != ErrNoNodes {
		t.Fatalf("want ErrNoNodes, got %v", err)
	}
}

func TestDeterministicAndBalanced(t *testing.T) {
	r := New(150)
	for _, n := range []string{"a", "b", "c", "d"} {
		r.Add(n)
	}
	counts := map[string]int{}
	for _, k := range keys(20000) {
		node, err := r.Get(k)
		if err != nil {
			t.Fatal(err)
		}
		again, _ := r.Get(k)
		if node != again {
			t.Fatalf("non-deterministic: %s vs %s", node, again)
		}
		counts[node]++
	}
	for node, c := range counts {
		share := float64(c) / 20000
		if share < 0.18 || share > 0.32 {
			t.Errorf("node %s share %.3f outside [0.18,0.32]", node, share)
		}
	}
}

func TestMinimalMovementOnAdd(t *testing.T) {
	r := New(150)
	for _, n := range []string{"a", "b", "c", "d"} {
		r.Add(n)
	}
	before := map[string]string{}
	for _, k := range keys(20000) {
		before[k], _ = r.Get(k)
	}
	r.Add("e")
	moved := 0
	for _, k := range keys(20000) {
		now, _ := r.Get(k)
		if now != before[k] {
			moved++
			if now != "e" {
				t.Errorf("key %s moved %s -> %s, only moves to new node are allowed", k, before[k], now)
			}
		}
	}
	share := float64(moved) / 20000
	if share < 0.10 || share > 0.32 { // expect ~1/5
		t.Errorf("moved share %.3f, want ~0.20", share)
	}
}

func TestRemoveOnlyRemapsRemovedNode(t *testing.T) {
	r := New(150)
	for _, n := range []string{"a", "b", "c"} {
		r.Add(n)
	}
	before := map[string]string{}
	for _, k := range keys(10000) {
		before[k], _ = r.Get(k)
	}
	r.Remove("b")
	for _, k := range keys(10000) {
		now, _ := r.Get(k)
		if now == "b" {
			t.Fatalf("key %s still on removed node", k)
		}
		if before[k] != "b" && now != before[k] {
			t.Errorf("key %s moved %s -> %s though its node stayed", k, before[k], now)
		}
	}
}

func TestGetNDistinct(t *testing.T) {
	r := New(50)
	for _, n := range []string{"a", "b", "c"} {
		r.Add(n)
	}
	got, err := r.GetN("some-key", 5) // capped at node count
	if err != nil || len(got) != 3 {
		t.Fatalf("got %v err %v", got, err)
	}
	seen := map[string]bool{}
	for _, n := range got {
		if seen[n] {
			t.Fatalf("duplicate node %s", n)
		}
		seen[n] = true
	}
}

func TestIdempotentAddRemove(t *testing.T) {
	r := New(10)
	r.Add("a")
	r.Add("a")
	r.Remove("ghost")
	if r.Nodes() != 1 {
		t.Fatalf("nodes=%d want 1", r.Nodes())
	}
}

func TestConcurrentUse(t *testing.T) {
	r := New(50)
	r.Add("a")
	var wg sync.WaitGroup
	for g := 0; g < 8; g++ {
		wg.Add(1)
		go func(g int) {
			defer wg.Done()
			for i := 0; i < 500; i++ {
				_, _ = r.Get(fmt.Sprintf("k%d", i))
				if i%100 == 0 {
					r.Add(fmt.Sprintf("n%d", g))
					r.Remove(fmt.Sprintf("n%d", g))
				}
			}
		}(g)
	}
	wg.Wait()
}
