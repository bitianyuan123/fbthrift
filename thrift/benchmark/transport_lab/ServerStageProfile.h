// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <cstdint>
#include <ostream>
#include <vector>

namespace apache::thrift::transport_lab {

// Caller serializes access using the existing sampled-observer mutex. The
// five timestamps all come from one CallTimestamps; no clock is read here.
class ServerStageProfile {
 public:
  struct Sample {
    uint64_t id, completedTid;
    std::array<uint64_t, 5> times;
    bool orderedComplete;
  };

  explicit ServerStageProfile(size_t capacity) : capacity_(capacity) {
    records_.resize(capacity); // Allocate and fault in storage before serving.
    records_.clear();
  }

  bool needsRecord() const { return records_.size() < capacity_; }

  void add(std::array<uint64_t, 5> times, uint64_t completedTid) {
    ++sampledCalls_;
    if (!capacity_) {
      return;
    }
    if (!needsRecord()) {
      ++dropped_;
      return;
    }
    bool ordered = times[0] != 0;
    for (size_t i = 1; i < times.size(); ++i) {
      ordered &= times[i] != 0 && times[i] >= times[i - 1];
    }
    invalid_ += !ordered;
    records_.push_back({sampledCalls_, completedTid, times, ordered});
  }

  const std::vector<Sample>& records() const { return records_; }

  void writeCoverage(std::ostream& out) const {
    out << "{\"requested\":" << (capacity_ ? "true" : "false")
        << ",\"capacity\":" << capacity_
        << ",\"sampled_calls\":" << sampledCalls_
        << ",\"retained\":" << records_.size()
        << ",\"records_dropped\":" << dropped_
        << ",\"invalid_retained_timestamps\":" << invalid_
        << ",\"complete\":"
        << (capacity_ && sampledCalls_ && !dropped_ && !invalid_ ? "true" : "false")
        << ",\"scope\":\"server lifetime sampled calls; sample_id is process-local, not client request_id or processor root_id; write failures may be included; completed_tid is callback thread only\"}";
  }

 private:
  size_t capacity_;
  uint64_t sampledCalls_{0}, dropped_{0}, invalid_{0};
  std::vector<Sample> records_;
};

} // namespace apache::thrift::transport_lab
