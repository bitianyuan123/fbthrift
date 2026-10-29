/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <atomic>
#include <bit>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <vector>

namespace apache::thrift::transport_lab {

// TCP benchmark utility: retained here so THRIFT_URMA=OFF needs no SDK.
// Bounded MPMC slot ownership. Storage is allocated once, before connection
// admission. A probe checks 64 slots together instead of performing a CAS on
// every occupied slot. Payload initialization precedes release(); acquire's
// acquire operation makes that initialization visible to the next owner.
// Exhaustion is a snapshot, not a promise that a concurrent release cannot
// immediately make space. The caller retains its normal backpressure policy.
class FreeSlotBitmap {
 public:
  static constexpr size_t npos = std::numeric_limits<size_t>::max();
  explicit FreeSlotBitmap(size_t count)
      : count_(count), words_(count / 64 + (count % 64 != 0)) {
    for (size_t i = 0; i < words_.size(); ++i) {
      const size_t remaining = count - i * 64;
      words_[i].store(
          remaining >= 64 ? ~uint64_t{0} : (uint64_t{1} << remaining) - 1,
          std::memory_order_relaxed);
    }
  }

  size_t acquire() noexcept {
    // The hint is only a starting point. Always wrap through every word before
    // reporting exhaustion, including when another thread releases an earlier
    // slot while this thread is using the last word.
    const size_t start = hint_.load(std::memory_order_relaxed);
    for (size_t visited = 0; visited < words_.size(); ++visited) {
      size_t index = start + visited;
      if (index >= words_.size())
        index -= words_.size();
      auto available = words_[index].load(std::memory_order_relaxed);
      while (available) {
        const unsigned bit = std::countr_zero(available);
        if (words_[index].compare_exchange_weak(
                available,
                available & ~(uint64_t{1} << bit),
                std::memory_order_acquire,
                std::memory_order_relaxed)) {
          if (index != start)
            hint_.store(index, std::memory_order_relaxed);
          return index * 64 + bit;
        }
      }
    }
    return npos;
  }

  void release(size_t index) noexcept {
    assert(index < count_);
    const uint64_t mask = uint64_t{1} << (index % 64);
    releaseMask(index / 64, mask);
  }

  // Publish several owned slots in one word after all payload/state updates.
  // Callers must retain exclusive ownership until this release operation.
  // No wait for a full word: a partial mask is published immediately.
  void releaseMask(size_t word, uint64_t mask) noexcept {
    assert(word < words_.size() && mask);
    assert(count_ - word * 64 >= 64 || !(mask >> (count_ - word * 64)));
    const auto previous = words_[word].fetch_or(mask, std::memory_order_release);
    assert(!(previous & mask)); // Every published slot has exactly one owner.
    (void)previous;
  }

 private:
  const size_t count_;
  std::vector<std::atomic<uint64_t>> words_;
  std::atomic<size_t> hint_{0};
};

} // namespace apache::thrift::transport_lab
