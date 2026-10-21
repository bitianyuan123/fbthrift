// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <ostream>
#include <stdexcept>

namespace apache::thrift::transport_lab {

// Mergeable nanosecond histogram. Integers 0..63 have exact buckets; every
// subsequent power-of-two interval has 64 equal-width buckets. Quantiles are
// reported as bucket upper bounds, with less than 1.563% relative bucket width.
class Histogram {
 public:
  static constexpr size_t kBuckets = 64 * 59;

  static size_t index(uint64_t value) {
    if (value < 64) {
      return value;
    }
    const unsigned exponent = 63 - __builtin_clzll(value);
    return (exponent - 5) * 64 + ((value >> (exponent - 6)) - 64);
  }

  static uint64_t upperBound(size_t bucket) {
    if (bucket < 64) {
      return bucket;
    }
    const unsigned shift = bucket / 64 - 1;
    if (bucket == kBuckets - 1) {
      return std::numeric_limits<uint64_t>::max();
    }
    return ((65ULL + bucket % 64) << shift) - 1;
  }

  void add(uint64_t value) {
    ++buckets_[index(value)];
    ++count_;
    sum_ += static_cast<long double>(value);
    min_ = std::min(min_, value);
    max_ = std::max(max_, value);
  }

  void merge(const Histogram& other) {
    for (size_t i = 0; i < kBuckets; ++i) {
      buckets_[i] += other.buckets_[i];
    }
    count_ += other.count_;
    sum_ += other.sum_;
    min_ = std::min(min_, other.min_);
    max_ = std::max(max_, other.max_);
  }

  uint64_t count() const { return count_; }

  void writeJson(std::ostream& out) const {
    out << "{\"count\":" << count_ << ",\"sum\":" << sum_
        << ",\"min\":" << (count_ ? min_ : 0) << ",\"max\":" << max_
        << ",\"bucket_scheme\":\"log2_64_subbuckets_ns\",\"buckets\":[";
    bool comma = false;
    for (size_t i = 0; i < kBuckets; ++i) {
      if (buckets_[i] == 0) {
        continue;
      }
      out << (comma ? "," : "") << "{\"upper_bound\":" << upperBound(i)
          << ",\"count\":" << buckets_[i] << "}";
      comma = true;
    }
    out << "]}";
  }

 private:
  std::array<uint64_t, kBuckets> buckets_{};
  uint64_t count_{0};
  long double sum_{0};
  uint64_t min_{std::numeric_limits<uint64_t>::max()};
  uint64_t max_{0};
};

} // namespace apache::thrift::transport_lab
