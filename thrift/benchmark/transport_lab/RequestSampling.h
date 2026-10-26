// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <limits>

namespace apache::thrift::transport_lab {

// A deterministic pseudo-Bernoulli selection, with expected rate 1/every.
// Periodic sequence % every aliases round-robin connection and batch indices
// (every=1000, four connections selects only connection 3). Mix each attempt
// before applying a threshold; no RNG state, allocation, clock or syscall.
// Selection occurs at issue, before outcome/latency is known. Completion still
// applies the measurement cohort and the existing per-worker retention limit.
class RequestSampling {
 public:
  static constexpr uint64_t kSeedBase = 0x6a09e667f3bcc909ULL;

  RequestSampling(uint32_t every, uint64_t worker, uint32_t round) noexcept
      : every_(every),
        seed_(mix(kSeedBase ^ worker ^ (uint64_t(round) << 32))),
        threshold_(every > 1 ? std::numeric_limits<uint64_t>::max() / every : 0) {}

  bool select(uint64_t sequence) const noexcept {
    if (!every_) return false;
    if (every_ == 1) return true;
    // The <= comparison differs from exact 1/N by at most 1/2^64. Counts are
    // not fixed at one per N, and a short observation can contain no sample.
    return mix(sequence ^ seed_) <= threshold_;
  }

 private:
  static constexpr uint64_t mix(uint64_t value) noexcept {
    // SplitMix64 finalizer; unsigned overflow is intentional and portable.
    value += 0x9e3779b97f4a7c15ULL;
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
  }

  uint32_t every_;
  uint64_t seed_;
  uint64_t threshold_;
};

} // namespace apache::thrift::transport_lab
