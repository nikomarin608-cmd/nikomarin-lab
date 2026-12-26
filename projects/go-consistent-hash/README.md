# Go Consistent Hash Ring

Consistent hashing with virtual nodes, safe for concurrent use. Adding a node remaps only ~1/N of keys (and only *to* the new node); removing one remaps only its own keys. `GetN` walks the ring for a distinct replica set.

Notable bug found by the balance test: raw FNV-1a clusters for similar vnode names (`a#1`, `a#2`, ...), skewing shares to 11%/42%. A splitmix64 finalizer fixes the distribution.

Run: `go vet ./... && go test -race ./...` — 7 tests, including distribution bounds over 20k keys and minimal-movement invariants.
