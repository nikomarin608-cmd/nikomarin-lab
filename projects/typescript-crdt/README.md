# TypeScript CRDTs

Two state-based conflict-free replicated data types: a last-writer-wins register (deterministic tie-break by replica id) and an observed-remove set (add-wins: a concurrent add survives a remove). Merge is commutative, associative and idempotent, so replicas converge under any delivery order or duplication.

Run: `npm test` — 5 tests, including seeded property tests: 60 trials of random operations and gossip across 3 replicas must converge identically.
