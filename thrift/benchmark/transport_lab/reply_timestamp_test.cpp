// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <atomic>
#include <cassert>
#include <chrono>
#include <thread>

#include <thrift/lib/cpp/server/TServerObserver.h>

using Observer = apache::thrift::server::TServerObserver;
using Clock = std::chrono::steady_clock;

int main() {
  Observer::CallTimestamps source;
  assert(source.replyReady.load() == Clock::time_point{});
  assert(source.writeSubmitted == Clock::time_point{});
  source.readEnd = Clock::time_point(Clock::duration(10));
  source.processBegin = Clock::time_point(Clock::duration(20));
  source.processEnd = Clock::time_point(Clock::duration(30));
  source.writeBegin = Clock::time_point(Clock::duration(40));
  source.writeSubmitted = Clock::time_point(Clock::duration(45));
  source.writeEnd = Clock::time_point(Clock::duration(50));
  source.setStatus(Observer::SamplingStatus(true));
  source.replyReady.store(Clock::time_point(Clock::duration(25)));
  Observer::CallTimestamps copied(source);
  Observer::CallTimestamps assigned;
  assigned = source;
  for (const auto* snapshot : {&copied, &assigned}) {
    assert(snapshot->readEnd == source.readEnd);
    assert(snapshot->processBegin == source.processBegin);
    assert(snapshot->processEnd == source.processEnd);
    assert(snapshot->writeBegin == source.writeBegin);
    assert(snapshot->writeSubmitted == source.writeSubmitted);
    assert(snapshot->writeEnd == source.writeEnd);
    assert(snapshot->getSamplingStatus().isEnabled());
    assert(snapshot->replyReady.load() == Clock::time_point(Clock::duration(25)));
  }
  source.replyReady.store(Clock::time_point{});
  assert(copied.replyReady.load() == Clock::time_point(Clock::duration(25)));

  // Model a CPU handler publishing while IO takes timeout snapshots. Existing
  // fields stay immutable; only replyReady is concurrently written/read/copied.
  // Copy/assignment must neither race that field nor alias the live value.
  std::atomic<bool> start{false};
  std::thread writer([&] {
    while (!start.load(std::memory_order_acquire)) {}
    for (int64_t i = 1; i <= 100000; ++i) {
      source.replyReady.store(Clock::time_point(Clock::duration(i)));
    }
  });
  start.store(true, std::memory_order_release);
  for (int i = 0; i < 100000; ++i) {
    Observer::CallTimestamps snapshot(source);
    assigned = source;
    for (const auto* value : {&snapshot, &assigned}) {
      const auto ticks = value->replyReady.load().time_since_epoch().count();
      assert(ticks >= 0 && ticks <= 100000);
      assert(value->readEnd == source.readEnd);
      assert(value->writeSubmitted == source.writeSubmitted);
      assert(value->getSamplingStatus().isEnabled());
    }
  }
  writer.join();
  assert(source.replyReady.load() == Clock::time_point(Clock::duration(100000)));
  // A new unsampled request never inherits the previous observation.
  Observer::CallTimestamps fresh;
  assert(!fresh.getSamplingStatus().isEnabled());
  assert(fresh.replyReady.load() == Clock::time_point{});
  assert(fresh.writeSubmitted == Clock::time_point{});
}
