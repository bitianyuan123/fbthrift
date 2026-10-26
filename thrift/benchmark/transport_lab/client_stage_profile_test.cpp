// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif

#include "ClientStageProfile.h"
#include "ServerStageProfile.h"

#include <cassert>
#include <sstream>
#include <string>

using namespace apache::thrift::transport_lab;

long double sum(const Histogram& histogram) {
  std::ostringstream out;
  histogram.writeJson(out);
  const auto text = out.str();
  const auto offset = text.find("\"sum\":");
  assert(offset != std::string::npos);
  return std::stold(text.substr(offset + 6));
}

int main() {
  ClientStageProfile profile;
  profile.add(true, 100, 105, 130, 142);
  profile.add(true, 200, 220, 290, 320);
  // A zero-duration stage is valid; equal callbacks are not missing.
  profile.add(true, 400, 400, 400, 400);
  assert(profile.validSamples == 3);
  assert(profile.startToSent.count() == 3);
  assert(profile.sentToReply.count() == 3);
  assert(profile.replyToComplete.count() == 3);
  assert(profile.total.count() == 3);
  assert(sum(profile.startToSent) == 25);
  assert(sum(profile.sentToReply) == 95);
  assert(sum(profile.replyToComplete) == 42);
  assert(sum(profile.total) == 162);
  assert(sum(profile.startToSent) + sum(profile.sentToReply) +
             sum(profile.replyToComplete) == sum(profile.total));

  // Timeouts/error callbacks can lack replyReceived; even complete callback
  // timestamps must not mix their population with successful request RTT.
  profile.add(false, 500, 0, 0, 600);
  profile.add(false, 500, 510, 550, 600);
  profile.add(true, 500, 0, 0, 600);
  profile.add(true, 500, 510, 0, 600);
  // Some transports retain TX resources after a response is available.
  // Preserve this as an ordering observation, never a negative wall interval.
  profile.add(true, 500, 590, 550, 600);
  profile.add(true, 500, 490, 550, 600);
  profile.add(true, 500, 510, 650, 600);
  profile.add(true, 0, 510, 550, 600);
  assert(profile.retainedSamples == 11);
  assert(profile.successfulSamples == 9);
  assert(profile.excludedUnsuccessful == 2);
  assert(profile.missingRequestSent == 1);
  assert(profile.missingReplyReceived == 1);
  assert(profile.invalidOrder == 4);
  assert(profile.validSamples == 3);
  assert(profile.total.count() == profile.validSamples);
  assert(profile.retainedSamples == profile.validSamples +
      profile.excludedUnsuccessful + profile.missingRequestSent +
      profile.missingReplyReceived + profile.invalidOrder);

  std::ostringstream out;
  profile.writeJson(out);
  assert(out.str().find("\"retained_samples\":11") != std::string::npos);
  assert(out.str().find("\"invalid_order\":4") != std::string::npos);
  assert(out.str().find("\"start_to_complete\":{\"count\":3") !=
      std::string::npos);
  ClientStageProfile empty;
  assert(empty.total.count() == 0); // Disabled sampling is unknown, not zero RTT.

  ClientChannelTimingProfile channel;
  channel.add(true, {true, 10, 40, 30});
  channel.add(true, {true, 20, 5, 0}); // Zero first frame may be clamped.
  channel.add(true, {true, 0, 0, 0}); // A populated zero is still an observation.
  channel.add(false, {true, 10, 40, 30});
  channel.add(true, {});
  channel.add(true, {true, -1, 40, 30});
  channel.add(true, {true, 10, -1, 0});
  channel.add(true, {true, 10, 40, -1});
  channel.add(true, {true, 10, 40, 41});
  assert(channel.retainedSamples == 9 && channel.validSamples == 3);
  assert(channel.excludedUnsuccessful == 1 && channel.missing == 1);
  assert(channel.invalid == 4 && channel.zeroFirstFrame == 2);
  assert(channel.retainedSamples == channel.validSamples +
      channel.excludedUnsuccessful + channel.missing + channel.invalid);
  assert(channel.requestWrite.count() == 3 && sum(channel.requestWrite) == 30);
  assert(channel.responseRoundTrip.count() == 3 &&
      sum(channel.responseRoundTrip) == 45);
  assert(sum(channel.firstResponsePayloadFrame) == 30);
  std::ostringstream channelOut;
  channel.writeJson(channelOut);
  assert(channelOut.str().find("\"zero_first_frame\":2") != std::string::npos);
  assert(channelOut.str().find("may be synthesized") != std::string::npos);
  std::ostringstream rawChannel;
  ClientChannelTimingSample{true, 10, 40, 30}.writeJson(rawChannel);
  assert(rawChannel.str() == "{\"observed\":true,\"request_write_ns\":10,"
      "\"response_round_trip_ns\":40,\"first_response_payload_frame_ns\":30}");

  ServerStageProfile server(3);
  assert(server.needsRecord());
  server.add({100, 110, 120, 130, 150}, 42);
  server.add({200, 200, 220, 220, 220}, 43);
  server.add({300, 310, 320, 0, 350}, 42);
  server.add({400, 410, 420, 430, 450}, 42);
  assert(server.records().size() == 3);
  assert(!server.needsRecord());
  assert(server.records()[0].id == 1 && server.records()[0].completedTid == 42);
  assert(server.records()[0].orderedComplete);
  assert(server.records()[1].orderedComplete);
  assert(!server.records()[2].orderedComplete);
  const auto& times = server.records()[0].times;
  assert((times[1] - times[0]) + (times[2] - times[1]) +
      (times[3] - times[2]) + (times[4] - times[3]) == times[4] - times[0]);
  std::ostringstream serverOut;
  server.writeCoverage(serverOut);
  assert(serverOut.str().find("\"sampled_calls\":4") != std::string::npos);
  assert(serverOut.str().find("\"records_dropped\":1") != std::string::npos);
  assert(serverOut.str().find("\"invalid_retained_timestamps\":1") != std::string::npos);
  assert(serverOut.str().find("\"complete\":false") != std::string::npos);
  ServerStageProfile complete(1);
  std::ostringstream noSamples;
  complete.writeCoverage(noSamples);
  assert(noSamples.str().find("\"complete\":false") != std::string::npos);
  complete.add({100, 110, 120, 130, 150}, 42);
  std::ostringstream completeOut;
  complete.writeCoverage(completeOut);
  assert(completeOut.str().find("\"complete\":true") != std::string::npos);
  ServerStageProfile split(5);
  split.add({100, 110, 120, 130, 150}, 42, 115);
  split.add({200, 210, 220, 230, 250}, 42, 210); // Zero first interval.
  split.add({300, 310, 320, 330, 350}, 42); // Unsupported/unobserved path.
  split.add({400, 410, 420, 430, 450}, 42, 421); // Outside process interval.
  split.add({500, 520, 510, 530, 550}, 42, 515); // Invalid base timestamps.
  assert(split.records()[0].replyReady == 115);
  const auto& sample = split.records()[0];
  assert((sample.replyReady - sample.times[1]) +
      (sample.times[2] - sample.replyReady) == sample.times[2] - sample.times[1]);
  std::ostringstream splitOut;
  split.writeCoverage(splitOut);
  assert(splitOut.str().find("\"reply_ready\":{\"valid_samples\":2,\"missing\":1,\"invalid\":1,\"excluded_invalid_base\":1}") != std::string::npos);
  ServerStageProfile writes(6);
  writes.add({100, 110, 120, 130, 150}, 42, 115, 140);
  writes.add({200, 210, 220, 230, 250}, 42, 215, 230);
  writes.add({300, 310, 320, 330, 350}, 42, 315, 350);
  writes.add({400, 410, 420, 430, 450}, 42, 415); // Old/FD path: missing.
  writes.add({500, 510, 520, 530, 550}, 42, 515, 551);
  writes.add({600, 620, 610, 630, 650}, 42, 615, 640); // Invalid base.
  for (size_t i = 0; i != 3; ++i) {
    const auto& value = writes.records()[i];
    assert((value.writeSubmitted - value.times[3]) +
        (value.times[4] - value.writeSubmitted) == value.times[4] - value.times[3]);
  }
  std::ostringstream writesOut;
  writes.writeCoverage(writesOut);
  assert(writesOut.str().find("\"write_submitted\":{\"valid_samples\":3,\"missing\":1,\"invalid\":1,\"excluded_invalid_base\":1}") != std::string::npos);
  ServerStageProfile backwards(1);
  backwards.add({100, 120, 110, 130, 150}, 42);
  assert(!backwards.records()[0].orderedComplete);
  ServerStageProfile disabled(0);
  disabled.add({100, 110, 120, 130, 150}, 0);
  assert(disabled.records().empty() && !disabled.needsRecord());
  std::ostringstream disabledOut;
  disabled.writeCoverage(disabledOut);
  assert(disabledOut.str().find("\"requested\":false") != std::string::npos);
  assert(disabledOut.str().find("\"records_dropped\":0") != std::string::npos);
}
