#include "lru_cache.hpp"

#include <cassert>
#include <cstdio>
#include <string>
#include <thread>
#include <vector>

using namespace std::chrono_literals;
using nikolab::LruCache;

static int passed = 0;
#define CHECK(cond) do { assert(cond); ++passed; } while (0)

int main() {
  auto now = std::chrono::steady_clock::now();
  auto clock = [&] { return now; };

  {  // LRU eviction respects recency
    LruCache<std::string, int> c(2, clock);
    c.Put("a", 1, 60s); c.Put("b", 2, 60s);
    CHECK(c.Get("a") == 1);          // a now MRU
    c.Put("c", 3, 60s);              // evicts b
    CHECK(c.Get("b") == std::nullopt);
    CHECK(c.Get("a") == 1);
    CHECK(c.Get("c") == 3);
    CHECK(c.GetStats().evictions == 1);
  }
  {  // TTL expiry via injected clock
    LruCache<std::string, int> c(4, clock);
    c.Put("x", 9, 100ms);
    CHECK(c.Get("x") == 9);
    now += 101ms;
    CHECK(c.Get("x") == std::nullopt);
    CHECK(c.Size() == 0);
    CHECK(c.GetStats().expirations == 1);
    now -= 101ms;
  }
  {  // Update refreshes value, TTL and recency
    LruCache<std::string, int> c(2, clock);
    c.Put("a", 1, 60s); c.Put("b", 2, 60s); c.Put("a", 10, 60s);
    c.Put("c", 3, 60s);
    CHECK(c.Get("a") == 10);
    CHECK(c.Get("b") == std::nullopt);
  }
  {  // Expired cold entries are reclaimed before evicting live ones
    LruCache<std::string, int> c(2, clock);
    c.Put("old", 1, 50ms); c.Put("live", 2, 60s);
    now += 60ms;
    c.Put("new", 3, 60s);
    CHECK(c.Get("live") == 2);
    CHECK(c.Get("new") == 3);
    CHECK(c.GetStats().evictions == 0);
    now -= 60ms;
  }
  {  // Zero capacity stores nothing; erase works
    LruCache<int, int> z(0, clock);
    z.Put(1, 1, 60s);
    CHECK(z.Size() == 0);
    LruCache<int, int> c(2, clock);
    c.Put(1, 1, 60s);
    CHECK(c.Erase(1));
    CHECK(!c.Erase(1));
  }
  {  // Concurrent hammering: no crash, size stays bounded
    LruCache<int, int> c(64);
    std::vector<std::thread> ts;
    for (int t = 0; t < 8; ++t)
      ts.emplace_back([&c, t] {
        for (int i = 0; i < 5000; ++i) {
          c.Put((i + t) % 256, i, 60s);
          (void)c.Get((i * 7 + t) % 256);
        }
      });
    for (auto& th : ts) th.join();
    CHECK(c.Size() <= 64);
  }

  std::printf("ALL %d CHECKS PASSED\n", passed);
  return 0;
}
