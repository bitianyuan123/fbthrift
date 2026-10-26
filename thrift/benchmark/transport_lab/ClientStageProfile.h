// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Histogram.h"

namespace apache::thrift::transport_lab {

// Aggregate retained samples only after load generation has stopped. This
// introduces no histogram updates or allocations on the request path.
struct ClientStageProfile {
  uint64_t retainedSamples{0}, successfulSamples{0}, validSamples{0};
  uint64_t excludedUnsuccessful{0}, missingRequestSent{0};
  uint64_t missingReplyReceived{0}, invalidOrder{0};
  Histogram startToSent, sentToReply, replyToComplete, total;

  void add(
      bool success,
      uint64_t start,
      uint64_t sent,
      uint64_t replyReceived,
      uint64_t end) {
    ++retainedSamples;
    if (!success) {
      ++excludedUnsuccessful;
      return;
    }
    ++successfulSamples;
    // Mutually exclusive categories, in this order. A successful RPC need
    // not have an observed requestSent callback before its response.
    if (!sent) {
      ++missingRequestSent;
    } else if (!replyReceived) {
      ++missingReplyReceived;
    } else if (!start || start > sent || sent > replyReceived ||
               replyReceived > end) {
      ++invalidOrder;
    } else {
      ++validSamples;
      startToSent.add(sent - start);
      sentToReply.add(replyReceived - sent);
      replyToComplete.add(end - replyReceived);
      total.add(end - start);
    }
  }

  void writeJson(std::ostream& out) const {
    out << "{\"population\":\"retained sampled requests in measurement cohort\""
        << ",\"retained_samples\":" << retainedSamples
        << ",\"successful_samples\":" << successfulSamples
        << ",\"valid_samples\":" << validSamples
        << ",\"excluded_unsuccessful\":" << excludedUnsuccessful
        << ",\"missing_request_sent\":" << missingRequestSent
        << ",\"missing_reply_received\":" << missingReplyReceived
        << ",\"invalid_order\":" << invalidOrder
        << ",\"scope\":\"client monotonic wall intervals; requestSent is the transport callback, not wire transmission; replyReceived precedes recv_* decode, verification and response IOBuf release; stages share successful ordered samples; quantiles are not additive\""
        << ",\"stages_ns\":{\"start_to_request_sent\":";
    startToSent.writeJson(out);
    out << ",\"request_sent_to_reply_received\":";
    sentToReply.writeJson(out);
    out << ",\"reply_received_to_complete\":";
    replyToComplete.writeJson(out);
    out << ",\"start_to_complete\":";
    total.writeJson(out);
    out << "}}";
  }
};

} // namespace apache::thrift::transport_lab
