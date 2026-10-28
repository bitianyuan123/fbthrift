/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/PollingPolicy.h>

#include <cstdio>
#include <cstdlib>
#include <limits>
#include <new>
#include <type_traits>

using namespace apache::thrift::urmalab;

namespace {
size_t allocations = 0;
bool countAllocations = false;

#define REQUIRE(expr)                                                       \
  do {                                                                      \
    if (!(expr)) {                                                          \
      std::fprintf(stderr, "failed: %s at line %d\n", #expr, __LINE__);        \
      std::abort();                                                         \
    }                                                                       \
  } while (false)

PollingConfig testConfig(PollingMode mode = PollingMode::Adaptive) {
  PollingConfig config;
  config.mode = mode;
  config.activeSpinNs = 50000;
  config.minSpinNs = 8000;
  config.maxPollsPerTurn = 8;
  config.maxTurnNs = 25000;
  config.idlePollMinNs = 10000;
  config.idlePollMaxNs = 40000;
  return config;
}

void eventArmRecheck() {
  PollingPolicy p(testConfig(PollingMode::Event));
  p.beginTurn(100);
  REQUIRE(p.afterPoll(101, 0).action == PollingAction::ArmEvent);
  p.noteArmed();
  REQUIRE(p.armed());
  REQUIRE(p.afterPoll(102, 0).action == PollingAction::WaitEvent);
  p.beginTurn(200);
  REQUIRE(p.afterPoll(201, 0).action == PollingAction::WaitEvent);
  REQUIRE(p.counters().armRequests == 1 && p.counters().arms == 1);
  p.onWakeup(PollingWakeup::CqEvent, 300);
  REQUIRE(!p.armed());
  p.beginTurn(300);
  REQUIRE(p.afterPoll(301, 1).action == PollingAction::Continue);
  REQUIRE(p.afterPoll(302, 0).action == PollingAction::ArmEvent);
}

void cqEventSubscriptionMatchesPolicy() {
  for (auto mode : {PollingMode::Event, PollingMode::Busy, PollingMode::Adaptive}) {
    for (auto fallback : {PollingIdleFallback::Timer, PollingIdleFallback::Event}) {
      auto config = testConfig(mode);
      config.idleFallback = fallback;
      REQUIRE(config.usesCqEvents() ==
              (mode == PollingMode::Event ||
               (mode == PollingMode::Adaptive &&
                fallback == PollingIdleFallback::Event)));
    }
  }
}

void recheckProgressKeepsPendingEvent() {
  PollingPolicy p(testConfig(PollingMode::Event));
  p.beginTurn(100);
  REQUIRE(p.afterPoll(101, 0).action == PollingAction::ArmEvent);
  p.noteArmed();
  REQUIRE(p.afterPoll(102, 1).action == PollingAction::Continue);
  REQUIRE(p.armed());
  REQUIRE(p.afterPoll(103, 0).action == PollingAction::WaitEvent);
  p.onWakeup(PollingWakeup::LocalWork, 200);
  p.onWakeup(PollingWakeup::RxRelease, 201);
  REQUIRE(p.armed());
  REQUIRE(p.afterPoll(202, 0).action == PollingAction::WaitEvent);
  p.onWakeup(PollingWakeup::CqEvent, 300);
  REQUIRE(p.afterPoll(301, 0).action == PollingAction::ArmEvent);
  REQUIRE(p.counters().arms == 1);
}

void busyCountBudget() {
  auto c = testConfig(PollingMode::Busy);
  c.maxPollsPerTurn = 3;
  PollingPolicy p(c);
  for (uint64_t turn = 0; turn < 5; ++turn) {
    p.beginTurn(turn * 1000000);
    REQUIRE(p.afterPoll(turn * 1000000 + 1, 0).action ==
            PollingAction::Continue);
    REQUIRE(p.afterPoll(turn * 1000000 + 2, 1).action ==
            PollingAction::Continue);
    REQUIRE(p.afterPoll(turn * 1000000 + 3, 0).action ==
            PollingAction::Yield);
  }
  REQUIRE(p.counters().pollCalls == 15);
  REQUIRE(p.counters().emptyPolls == 10);
  REQUIRE(p.counters().completions == 5);
  REQUIRE(p.counters().countBudgetYields == 5);
  REQUIRE(p.counters().armRequests == 0 && p.counters().timerWaits == 0);
}

void wallTimeBudget() {
  PollingPolicy p(testConfig(PollingMode::Busy));
  p.beginTurn(100);
  REQUIRE(p.afterPoll(25100, 100).action == PollingAction::Yield);
  REQUIRE(p.counters().timeBudgetYields == 1);
  REQUIRE(p.counters().countBudgetYields == 0);
  p.beginTurn(30000);
  REQUIRE(p.afterPoll(30001, 100).action == PollingAction::Continue);
}

void initialBudgetAndIdleBackoff() {
  PollingPolicy p(testConfig());
  p.beginTurn(100);
  REQUIRE(p.selectedSpinNs() == 50000);
  REQUIRE(p.activeUntilNs() == 50100);
  p.beginTurn(50099);
  REQUIRE(p.afterPoll(50099, 0).action == PollingAction::Continue);
  auto decision = p.afterPoll(50100, 0);
  REQUIRE(decision.action == PollingAction::Timer && decision.delayNs == 10000);
  uint64_t now = 60100;
  for (uint64_t delay : {20000, 40000, 40000}) {
    p.onWakeup(PollingWakeup::Timer, now);
    p.beginTurn(now);
    decision = p.afterPoll(now, 0);
    REQUIRE(decision.action == PollingAction::Timer && decision.delayNs == delay);
    now += delay;
  }
  REQUIRE(p.counters().requestedTimerNs == 110000);
  REQUIRE(p.counters().timerTransitions == 1);
  REQUIRE(p.counters().timerWakeups == 3);
  REQUIRE(p.counters().idlePollCalls == 3);
  REQUIRE(p.counters().armRequests == 0);
}

void genuineProgressResetsBackoff() {
  PollingPolicy p(testConfig());
  p.beginTurn(0);
  REQUIRE(p.afterPoll(50000, 0).action == PollingAction::Timer);
  p.onWakeup(PollingWakeup::Timer, 60000);
  p.beginTurn(60000);
  REQUIRE(p.afterPoll(60001, 2).action == PollingAction::Continue);
  REQUIRE(p.state() == PollingState::Active);
  REQUIRE(p.activeUntilNs() == 110001);
  p.beginTurn(110001);
  auto decision = p.afterPoll(110001, 0);
  REQUIRE(decision.action == PollingAction::Timer && decision.delayNs == 10000);
  REQUIRE(p.counters().adaptiveUpdates == 1);
  REQUIRE(p.counters().completions == 2);
  REQUIRE(p.counters().activeTransitions == 1);
}

void staleWakeupsDoNotExtendBudget() {
  PollingPolicy p(testConfig());
  p.beginTurn(100);
  for (const auto wakeup :
       {PollingWakeup::Timer, PollingWakeup::CqEvent, PollingWakeup::RxRelease})
    p.onWakeup(wakeup, 50099);
  REQUIRE(p.activeUntilNs() == 50100);
  REQUIRE(p.afterPoll(50100, 0).action == PollingAction::Timer);
  p.onWakeup(PollingWakeup::LocalWork, 80000);
  REQUIRE(p.state() == PollingState::Active);
  REQUIRE(p.activeUntilNs() == 130000);
  p.beginTurn(80000);
  REQUIRE(p.afterPoll(80001, 0).action == PollingAction::Continue);
  REQUIRE(p.counters().cqWakeups == 1 && p.counters().localWakeups == 1);
  REQUIRE(p.counters().releaseWakeups == 1 && p.counters().timerWakeups == 1);
}

void eventFallbackIsExplicit() {
  auto c = testConfig();
  c.idleFallback = PollingIdleFallback::Event;
  PollingPolicy p(c);
  p.beginTurn(0);
  REQUIRE(p.afterPoll(1, 0).action == PollingAction::Continue);
  REQUIRE(p.afterPoll(50000, 0).action == PollingAction::ArmEvent);
  p.noteArmed();
  REQUIRE(p.afterPoll(50001, 0).action == PollingAction::WaitEvent);
  REQUIRE(p.counters().timerWaits == 0);
  p.onWakeup(PollingWakeup::CqEvent, 80000);
  p.beginTurn(80000);
  REQUIRE(p.afterPoll(80001, 3).action == PollingAction::Continue);
  REQUIRE(p.activeUntilNs() == 130001);
}

void adaptiveGapBounds() {
  PollingPolicy p(testConfig());
  for (uint64_t i = 0; i < 4; ++i) {
    p.beginTurn(100 + i * 1000);
    p.afterPoll(100 + i * 1000, 1);
    REQUIRE(p.selectedSpinNs() == 50000); // Need FOUR bounded gaps.
  }
  p.beginTurn(4100);
  p.afterPoll(4100, 1);
  REQUIRE(p.selectedSpinNs() == 8000);
  p.beginTurn(304101);
  p.afterPoll(304101, 1);
  REQUIRE(p.selectedSpinNs() == 50000); // A long idle period discards estimate.
  p.beginTurn(300000);
  p.afterPoll(300000, 1);
  REQUIRE(p.selectedSpinNs() == 50000); // Defensive clock regression handling.

  PollingPolicy slow(testConfig());
  for (uint64_t i = 0; i < 5; ++i) {
    slow.beginTurn(i * 100000);
    slow.afterPoll(i * 100000, 1);
  }
  REQUIRE(slow.selectedSpinNs() == 50000); // Desired budget cannot exceed cap.
}

void deadlineSaturation() {
  const auto max = std::numeric_limits<uint64_t>::max();
  auto c = testConfig();
  c.idlePollMinNs = max - 10;
  c.idlePollMaxNs = max;
  PollingPolicy p(c);
  p.beginTurn(max - 100);
  REQUIRE(p.activeUntilNs() == max);
  REQUIRE(p.afterPoll(max - 1, 0).action == PollingAction::Continue);
  auto decision = p.afterPoll(max, 0);
  REQUIRE(decision.action == PollingAction::Timer && decision.delayNs == max - 10);
  p.beginTurn(max);
  decision = p.afterPoll(max, 0);
  REQUIRE(decision.action == PollingAction::Timer && decision.delayNs == max);
}

void stopIsTerminal() {
  PollingPolicy p;
  p.beginTurn(100);
  p.stop();
  p.beginTurn(200);
  p.noteArmed();
  p.onWakeup(PollingWakeup::LocalWork, 300);
  REQUIRE(p.afterPoll(400, 10).action == PollingAction::Stopped);
  p.stop();
  REQUIRE(p.state() == PollingState::Stopped && !p.armed());
  REQUIRE(p.counters().pollCalls == 0 && p.counters().turns == 1);
  REQUIRE(p.counters().wakeups == 0 && p.counters().stopTransitions == 1);
}

void rejectsInvalidConfigs() {
  const auto rejects = [](PollingConfig c) {
    REQUIRE(c.validationError() != nullptr);
    bool threw = false;
    try {
      PollingPolicy policy(c);
    } catch (const std::invalid_argument&) {
      threw = true;
    }
    REQUIRE(threw);
  };
  auto c = testConfig();
  c.activeSpinNs = 0;
  rejects(c);
  c = testConfig();
  c.minSpinNs = c.activeSpinNs + 1;
  rejects(c);
  c = testConfig();
  c.maxPollsPerTurn = 0;
  rejects(c);
  c = testConfig();
  c.maxTurnNs = 0;
  rejects(c);
  c = testConfig();
  c.idlePollMinNs = 0;
  rejects(c);
  c = testConfig();
  c.idlePollMaxNs = c.idlePollMinNs - 1;
  rejects(c);
  c = testConfig();
  c.mode = static_cast<PollingMode>(999);
  rejects(c);
  c = testConfig();
  c.idleFallback = static_cast<PollingIdleFallback>(999);
  rejects(c);
}

void hotMethodsDoNotAllocate() {
  static_assert(std::is_trivially_copyable_v<PollingCounters>);
  static_assert(noexcept(std::declval<PollingPolicy&>().afterPoll(0, 0)));
  PollingPolicy p;
  allocations = 0;
  countAllocations = true;
  for (uint64_t i = 0; i < 1000; ++i) {
    const uint64_t now = i * 100000;
    p.onWakeup(PollingWakeup::LocalWork, now);
    p.beginTurn(now);
    p.afterPoll(now + 1, 1);
    p.afterPoll(now + 50001, 0);
    p.onWakeup(PollingWakeup::Timer, now + 70000);
    p.beginTurn(now + 70000);
    p.afterPoll(now + 70001, 0);
  }
  p.stop();
  countAllocations = false;
  REQUIRE(allocations == 0);
}
} // namespace

void* operator new(std::size_t size) {
  if (countAllocations)
    ++allocations;
  if (auto* p = std::malloc(size ? size : 1))
    return p;
  throw std::bad_alloc();
}
void operator delete(void* p) noexcept {
  std::free(p);
}
void operator delete(void* p, std::size_t) noexcept {
  std::free(p);
}
void* operator new[](std::size_t size) {
  return ::operator new(size);
}
void operator delete[](void* p) noexcept {
  ::operator delete(p);
}
void operator delete[](void* p, std::size_t) noexcept {
  ::operator delete(p);
}

int main() {
  cqEventSubscriptionMatchesPolicy();
  eventArmRecheck();
  recheckProgressKeepsPendingEvent();
  busyCountBudget();
  wallTimeBudget();
  initialBudgetAndIdleBackoff();
  genuineProgressResetsBackoff();
  staleWakeupsDoNotExtendBudget();
  eventFallbackIsExplicit();
  adaptiveGapBounds();
  deadlineSaturation();
  stopIsTerminal();
  rejectsInvalidConfigs();
  hotMethodsDoNotAllocate();
  std::puts("PollingPolicyTest: 14 cases passed");
}
