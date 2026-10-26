// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "RequestSampling.h"

#include <array>
#include <cassert>
#include <cstdint>
#include <iostream>
#include <limits>

using apache::thrift::transport_lab::RequestSampling;

int main() {
  RequestSampling disabled(0, 0, 0), all(1, 0, 0);
  for (uint64_t i : {uint64_t{0}, uint64_t{1}, uint64_t{1000},
                    std::numeric_limits<uint64_t>::max()}) {
    assert(!disabled.select(i));
    assert(all.select(i));
  }
  RequestSampling sample(1000, 0, 0), repeat(1000, 0, 0);
  RequestSampling worker(1000, 1, 0), round(1000, 0, 1);
  std::array<uint64_t, 4> perConnection{}, otherWorker{}, otherRound{};
  std::array<uint64_t, 64> perSlotResidue{};
  uint64_t workerDifferences = 0, roundDifferences = 0, total = 0;
  for (uint64_t sequence = 1; sequence <= 1000000; ++sequence) {
    const bool chosen = sample.select(sequence);
    assert(chosen == repeat.select(sequence));
    assert(!disabled.select(sequence) && all.select(sequence));
    if (chosen) {
      ++total;
      ++perConnection[(sequence - 1) % perConnection.size()];
      ++perSlotResidue[(sequence - 1) % perSlotResidue.size()];
    }
    if (worker.select(sequence)) ++otherWorker[(sequence - 1) % 4];
    if (round.select(sequence)) ++otherRound[(sequence - 1) % 4];
    workerDifferences += chosen != worker.select(sequence);
    roundDifferences += chosen != round.select(sequence);
  }
  // Deterministic regression bounds, not a statistical proof of all workloads.
  // The old modulo sampler would produce [0, 0, 0, 1000] and fail these checks.
  assert(total > 850 && total < 1150);
  for (auto counts : {perConnection, otherWorker, otherRound}) {
    for (auto count : counts) assert(count > 150 && count < 350);
  }
  for (auto count : perSlotResidue) assert(count > 0);
  assert(workerDifferences > 1500 && roundDifferences > 1500);
  std::cout << "million_attempts=" << 1000000 << " selected=" << total
            << " connections=";
  for (auto count : perConnection) std::cout << count << ',';
  std::cout << " worker_differences=" << workerDifferences
            << " round_differences=" << roundDifferences << '\n';
}
