# C++ LRU Cache with TTL

Header-only, thread-safe LRU cache with per-entry TTL, built while learning
toward senior-level C++.

## Design

- `std::list` for recency order + `unordered_map` of iterators: O(1) get/put/erase.
- Injectable clock, so TTL tests are deterministic (no sleeping in tests).
- Eviction prefers reclaiming expired entries from the cold end before
  evicting a live LRU entry.
- Single mutex; stats for hits/misses/puts/evictions/expirations.
- Move-only value storage via RAII containers; no manual memory management.

## Build & test

```bash
g++ -std=c++17 -O2 -Wall -Wextra -Werror -pthread test_lru_cache.cpp -o test_lru
./test_lru
g++ -std=c++17 -O1 -g -fsanitize=address,undefined -pthread test_lru_cache.cpp -o test_lru_asan
./test_lru_asan
```

18 checks, including 8-thread concurrent hammering; clean under ASan/UBSan.
