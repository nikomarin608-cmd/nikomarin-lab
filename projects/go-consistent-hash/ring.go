// Package consistenthash implements a consistent-hash ring with virtual
// nodes: adding or removing a node remaps only ~1/N of keys instead of
// nearly all of them (as modulo hashing would).
package consistenthash

import (
	"errors"
	"hash/fnv"
	"sort"
	"strconv"
	"sync"
)

var ErrNoNodes = errors.New("consistenthash: ring has no nodes")

type vnode struct {
	hash uint64
	node string
}

// Ring is safe for concurrent use.
type Ring struct {
	mu       sync.RWMutex
	replicas int
	vnodes   []vnode // sorted by hash
	nodes    map[string]struct{}
	hashFn   func([]byte) uint64
}

func New(replicas int) *Ring {
	if replicas <= 0 {
		replicas = 100
	}
	return &Ring{replicas: replicas, nodes: map[string]struct{}{}, hashFn: fnvHash}
}

func fnvHash(b []byte) uint64 {
	h := fnv.New64a()
	_, _ = h.Write(b)
	// Splitmix64 finalizer: raw FNV-1a clusters badly for similar
	// inputs ("a#1", "a#2", ...), which skews vnode placement.
	x := h.Sum64()
	x ^= x >> 30
	x *= 0xbf58476d1ce4e5b9
	x ^= x >> 27
	x *= 0x94d049bb133111eb
	x ^= x >> 31
	return x
}

func (r *Ring) Add(node string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if _, ok := r.nodes[node]; ok {
		return
	}
	r.nodes[node] = struct{}{}
	for i := 0; i < r.replicas; i++ {
		r.vnodes = append(r.vnodes, vnode{r.hashFn([]byte(node + "#" + strconv.Itoa(i))), node})
	}
	sort.Slice(r.vnodes, func(i, j int) bool { return r.vnodes[i].hash < r.vnodes[j].hash })
}

func (r *Ring) Remove(node string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if _, ok := r.nodes[node]; !ok {
		return
	}
	delete(r.nodes, node)
	kept := r.vnodes[:0]
	for _, v := range r.vnodes {
		if v.node != node {
			kept = append(kept, v)
		}
	}
	r.vnodes = kept
}

// Get returns the node owning key: the first vnode clockwise from hash(key).
func (r *Ring) Get(key string) (string, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if len(r.vnodes) == 0 {
		return "", ErrNoNodes
	}
	h := r.hashFn([]byte(key))
	i := sort.Search(len(r.vnodes), func(i int) bool { return r.vnodes[i].hash >= h })
	if i == len(r.vnodes) {
		i = 0 // wrap around the ring
	}
	return r.vnodes[i].node, nil
}

// GetN returns up to n distinct nodes for key, walking clockwise —
// the replica set for the key.
func (r *Ring) GetN(key string, n int) ([]string, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if len(r.vnodes) == 0 {
		return nil, ErrNoNodes
	}
	if n > len(r.nodes) {
		n = len(r.nodes)
	}
	h := r.hashFn([]byte(key))
	start := sort.Search(len(r.vnodes), func(i int) bool { return r.vnodes[i].hash >= h })
	out := make([]string, 0, n)
	seen := map[string]struct{}{}
	for k := 0; k < len(r.vnodes) && len(out) < n; k++ {
		node := r.vnodes[(start+k)%len(r.vnodes)].node
		if _, dup := seen[node]; !dup {
			seen[node] = struct{}{}
			out = append(out, node)
		}
	}
	return out, nil
}

func (r *Ring) Nodes() int {
	r.mu.RLock()
	defer r.mu.RUnlock()
	return len(r.nodes)
}
