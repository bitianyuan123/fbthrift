/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/FreeSlotBitmap.h>
#include <cstdlib>
#include <iostream>
#include <thread>
#include <vector>

using apache::thrift::urmalab::FreeSlotBitmap;
#define REQUIRE(x) do { if (!(x)) std::abort(); } while (false)

int main() {
  for (size_t size : {size_t(0), size_t(1), size_t(63), size_t(64),
                      size_t(65), size_t(129), size_t(4097)}) {
    FreeSlotBitmap slots(size);
    std::vector<bool> seen(size);
    for (size_t i = 0; i < size; ++i) {
      auto slot = slots.acquire();
      REQUIRE(slot < size && !seen[slot]);
      seen[slot] = true;
    }
    REQUIRE(slots.acquire() == FreeSlotBitmap::npos);
    // Reuse in reverse order forces wraparound, including the partial word.
    for (size_t i = size; i > 0; --i) {
      slots.release(i - 1);
      REQUIRE(slots.acquire() == i - 1);
    }
    for (size_t i = 0; i < size; ++i)
      slots.release(i);
  }

  // Full and partial words, disjoint masks in one word, and a revisited word.
  FreeSlotBitmap masks(129);
  for (size_t i = 0; i < 129; ++i) REQUIRE(masks.acquire() == i);
  masks.releaseMask(0, 0x5555555555555555ULL);
  masks.releaseMask(2, 1);
  masks.releaseMask(1, ~uint64_t{0});
  masks.releaseMask(0, 0xaaaaaaaaaaaaaaaaULL);
  std::vector<bool> maskSeen(129);
  for (size_t i = 0; i < 129; ++i) {
    auto slot = masks.acquire();
    REQUIRE(slot < 129 && !maskSeen[slot]);
    maskSeen[slot] = true;
  }
  REQUIRE(masks.acquire() == FreeSlotBitmap::npos);

  constexpr size_t capacity = 131;
  FreeSlotBitmap slots(capacity);
  std::vector<std::atomic<bool>> occupied(capacity);
  std::vector<uint64_t> payload(capacity, 0);
  std::vector<std::thread> workers;
  for (unsigned worker = 0; worker < 8; ++worker) {
    workers.emplace_back([&, worker] {
      for (unsigned round = 0; round < 10000; ++round) {
        std::vector<size_t> owned;
        // Concurrent exhaustion must not produce duplicate/out-of-range slots.
        for (unsigned n = 0; n < 32; ++n) {
          auto slot = slots.acquire();
          if (slot == FreeSlotBitmap::npos)
            break;
          REQUIRE(slot < capacity && !occupied[slot].exchange(true));
          ++payload[slot]; // Publication is protected by bitmap acquire/release.
          owned.push_back(slot);
        }
        size_t word = FreeSlotBitmap::npos;
        uint64_t mask = 0;
        for (auto slot : owned) {
          if (mask && word != slot / 64) {
            slots.releaseMask(word, mask);
            mask = 0;
          }
          REQUIRE(occupied[slot].exchange(false));
          if (worker % 2) slots.release(slot);
          else {
            word = slot / 64;
            mask |= uint64_t{1} << (slot % 64);
          }
        }
        if (mask) slots.releaseMask(word, mask);
      }
    });
  }
  for (auto& worker : workers)
    worker.join();
  uint64_t operations = 0;
  for (size_t i = 0; i < capacity; ++i) {
    auto slot = slots.acquire();
    REQUIRE(slot < capacity && !occupied[slot].exchange(true));
    operations += payload[slot];
  }
  REQUIRE(slots.acquire() == FreeSlotBitmap::npos && operations > 0);
  std::cout << "FreeSlotBitmap boundary, masked publication, reuse and mixed MPMC tests passed\n";
}
