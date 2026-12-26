#pragma once
// Thread-safe LRU cache with per-entry TTL. Header-only, no dependencies.
// Clock is injectable so TTL behaviour is deterministically testable.
#include <chrono>
#include <cstddef>
#include <functional>
#include <list>
#include <mutex>
#include <optional>
#include <unordered_map>
#include <utility>

namespace nikolab {

template <typename K, typename V>
class LruCache {
 public:
  using Clock = std::function<std::chrono::steady_clock::time_point()>;

  explicit LruCache(std::size_t capacity,
                    Clock clock = [] { return std::chrono::steady_clock::now(); })
      : capacity_(capacity), clock_(std::move(clock)) {}

  LruCache(const LruCache&) = delete;
  LruCache& operator=(const LruCache&) = delete;

  void Put(const K& key, V value, std::chrono::milliseconds ttl) {
    std::lock_guard<std::mutex> lock(mu_);
    auto now = clock_();
    auto it = index_.find(key);
    if (it != index_.end()) {
      it->second->value = std::move(value);
      it->second->expires = now + ttl;
      order_.splice(order_.begin(), order_, it->second);
      return;
    }
    if (capacity_ == 0) return;
    if (index_.size() >= capacity_) EvictExpiredOrLru(now);
    order_.push_front(Entry{key, std::move(value), now + ttl});
    index_.emplace(key, order_.begin());
    ++puts_;
  }

  std::optional<V> Get(const K& key) {
    std::lock_guard<std::mutex> lock(mu_);
    auto it = index_.find(key);
    if (it == index_.end()) { ++misses_; return std::nullopt; }
    if (clock_() >= it->second->expires) {
      order_.erase(it->second);
      index_.erase(it);
      ++misses_; ++expirations_;
      return std::nullopt;
    }
    order_.splice(order_.begin(), order_, it->second);
    ++hits_;
    return it->second->value;
  }

  bool Erase(const K& key) {
    std::lock_guard<std::mutex> lock(mu_);
    auto it = index_.find(key);
    if (it == index_.end()) return false;
    order_.erase(it->second);
    index_.erase(it);
    return true;
  }

  std::size_t Size() const {
    std::lock_guard<std::mutex> lock(mu_);
    return index_.size();
  }

  struct Stats { std::size_t hits, misses, puts, evictions, expirations; };
  Stats GetStats() const {
    std::lock_guard<std::mutex> lock(mu_);
    return {hits_, misses_, puts_, evictions_, expirations_};
  }

 private:
  struct Entry {
    K key;
    V value;
    std::chrono::steady_clock::time_point expires;
  };

  // Prefer dropping expired entries from the cold end; else evict true LRU.
  void EvictExpiredOrLru(std::chrono::steady_clock::time_point now) {
    while (!order_.empty() && now >= order_.back().expires) {
      index_.erase(order_.back().key);
      order_.pop_back();
      ++expirations_;
      if (index_.size() < capacity_) return;
    }
    if (!order_.empty()) {
      index_.erase(order_.back().key);
      order_.pop_back();
      ++evictions_;
    }
  }

  std::size_t capacity_;
  Clock clock_;
  mutable std::mutex mu_;
  std::list<Entry> order_;  // front = most recently used
  std::unordered_map<K, typename std::list<Entry>::iterator> index_;
  std::size_t hits_ = 0, misses_ = 0, puts_ = 0, evictions_ = 0, expirations_ = 0;
};

}  // namespace nikolab
