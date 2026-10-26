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
    uint64_t replyReady;
    uint64_t writeSubmitted;
  };

  explicit ServerStageProfile(size_t capacity) : capacity_(capacity) {
    records_.resize(capacity); // Allocate and fault in storage before serving.
    records_.clear();
  }

  bool needsRecord() const { return records_.size() < capacity_; }

  void add(std::array<uint64_t, 5> times, uint64_t completedTid,
           uint64_t replyReady = 0, uint64_t writeSubmitted = 0) {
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
    if (!ordered) {
      ++replyExcludedInvalidBase_;
    } else if (!replyReady) {
      ++replyMissing_;
    } else if (replyReady < times[1] || replyReady > times[2]) {
      ++replyInvalid_;
    } else {
      ++replyValid_;
    }
    if (!ordered) {
      ++submittedExcludedInvalidBase_;
    } else if (!writeSubmitted) {
      ++submittedMissing_;
    } else if (writeSubmitted < times[3] || writeSubmitted > times[4]) {
      ++submittedInvalid_;
    } else {
      ++submittedValid_;
    }
    records_.push_back(
        {sampledCalls_, completedTid, times, ordered, replyReady, writeSubmitted});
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
        << ",\"reply_ready\":{\"valid_samples\":" << replyValid_
        << ",\"missing\":" << replyMissing_
        << ",\"invalid\":" << replyInvalid_
        << ",\"excluded_invalid_base\":" << replyExcludedInvalidBase_ << "}"
        << ",\"write_submitted\":{\"valid_samples\":" << submittedValid_
        << ",\"missing\":" << submittedMissing_
        << ",\"invalid\":" << submittedInvalid_
        << ",\"excluded_invalid_base\":" << submittedExcludedInvalidBase_ << "}"
        << ",\"scope\":\"server lifetime sampled calls; sample_id is process-local, not client request_id or processor root_id; write failures may be included; completed_tid is callback thread only\"}";
  }

 private:
  size_t capacity_;
  uint64_t sampledCalls_{0}, dropped_{0}, invalid_{0};
  uint64_t replyValid_{0}, replyMissing_{0}, replyInvalid_{0}, replyExcludedInvalidBase_{0};
  uint64_t submittedValid_{0}, submittedMissing_{0}, submittedInvalid_{0},
      submittedExcludedInvalidBase_{0};
  std::vector<Sample> records_;
};

} // namespace apache::thrift::transport_lab
