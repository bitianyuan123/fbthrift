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
        << ",\"scope\":\"client monotonic wall intervals; legacy RequestCallback::onResponse invokes requestSent immediately before replyReceived: start_to_request_sent includes the RPC response wait, and request_sent_to_reply_received is callback dispatch, not network or peer processing; replyReceived precedes recv_* decode, verification and response IOBuf release; stages share successful ordered samples; quantiles are not additive\""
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

// Rocket already records these intervals. Copy them only for sampled requests;
// no extra clock reads or per-request histogram updates are needed.
struct ClientChannelTimingSample {
  bool observed{false};
  int64_t requestWriteNs{0};
  int64_t responseRoundTripNs{0};
  int64_t firstResponsePayloadFrameNs{0};

  void writeJson(std::ostream& out) const {
    out << "{\"observed\":" << (observed ? "true" : "false")
        << ",\"request_write_ns\":" << requestWriteNs
        << ",\"response_round_trip_ns\":" << responseRoundTripNs
        << ",\"first_response_payload_frame_ns\":"
        << firstResponsePayloadFrameNs << '}';
  }
};

struct ClientChannelTimingProfile {
  uint64_t retainedSamples{0}, validSamples{0}, excludedUnsuccessful{0};
  uint64_t missing{0}, invalid{0}, zeroFirstFrame{0};
  Histogram requestWrite, responseRoundTrip, firstResponsePayloadFrame;

  void add(bool success, const ClientChannelTimingSample& sample) {
    ++retainedSamples;
    if (!success) {
      ++excludedUnsuccessful;
    } else if (!sample.observed) {
      ++missing;
    } else if (sample.requestWriteNs < 0 || sample.responseRoundTripNs < 0 ||
               sample.firstResponsePayloadFrameNs < 0 ||
               sample.firstResponsePayloadFrameNs > sample.responseRoundTripNs) {
      ++invalid;
    } else {
      ++validSamples;
      zeroFirstFrame += sample.firstResponsePayloadFrameNs == 0;
      requestWrite.add(sample.requestWriteNs);
      responseRoundTrip.add(sample.responseRoundTripNs);
      firstResponsePayloadFrame.add(sample.firstResponsePayloadFrameNs);
    }
  }

  void writeJson(std::ostream& out) const {
    out << "{\"population\":\"retained sampled requests in measurement cohort\""
        << ",\"retained_samples\":" << retainedSamples
        << ",\"valid_samples\":" << validSamples
        << ",\"excluded_unsuccessful\":" << excludedUnsuccessful
        << ",\"missing\":" << missing
        << ",\"invalid\":" << invalid
        << ",\"zero_first_frame\":" << zeroFirstFrame
        << ",\"scope\":\"Rocket RpcTransportStats wall intervals; observed requires populated request metadata/payload size; write completion may be synthesized by RequestContextQueue when response precedes the write callback; completion origin is not exposed; first frame zero may be unset or clamped; intervals do not partition full client RTT and are not pure network, kernel or DMA time\""
        << ",\"stages_ns\":{\"request_write\":";
    requestWrite.writeJson(out);
    out << ",\"response_round_trip\":";
    responseRoundTrip.writeJson(out);
    out << ",\"first_response_payload_frame\":";
    firstResponsePayloadFrame.writeJson(out);
    out << "}}";
  }
};

} // namespace apache::thrift::transport_lab
