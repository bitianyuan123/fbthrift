/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <stdexcept>

namespace apache::thrift::urmalab {

enum class PollingMode { Event, Busy, Adaptive };
enum class PollingIdleFallback { Timer, Event };
enum class PollingState { Active, TimerWait, EventWait, Stopped };
enum class PollingAction {
  Continue, // Another bounded CQ poll in this EventBase callback.
  Yield, // Requeue on the NEXT EventBase iteration; do not spin inline.
  Timer, // Schedule a timer after delayNs, without arming the CQ.
  ArmEvent, // Arm once, noteArmed(), then perform the mandatory CQ recheck.
  WaitEvent, // Already armed and checked; return to EventBase.
  Stopped
};
enum class PollingWakeup { CqEvent, Timer, LocalWork, RxRelease };

struct PollingConfig {
  PollingMode mode{PollingMode::Adaptive};
  PollingIdleFallback idleFallback{PollingIdleFallback::Timer};
  uint64_t activeSpinNs{50000}; // Upper bound; startup uses the full budget.
  uint64_t minSpinNs{8000};
  uint32_t maxPollsPerTurn{8};
  uint64_t maxTurnNs{25000};
  uint64_t idlePollMinNs{10000};
  uint64_t idlePollMaxNs{1000000};
  bool sharedPollTimer{false}; // A/B: one timerfd per EventBase when enabled.

  // A CQ notification fd is not a generic progress source. Pure polling
  // modes must not subscribe to it: a provider may report fd readiness even
  // when no CQ event was armed, causing repeated wait/ack syscalls.
  bool usesCqEvents() const noexcept {
    return mode == PollingMode::Event ||
        (mode == PollingMode::Adaptive &&
         idleFallback == PollingIdleFallback::Event);
  }

  const char* validationError() const noexcept {
    if (mode != PollingMode::Event && mode != PollingMode::Busy &&
        mode != PollingMode::Adaptive)
      return "invalid polling mode";
    if (idleFallback != PollingIdleFallback::Timer &&
        idleFallback != PollingIdleFallback::Event)
      return "invalid idle fallback";
    if (!activeSpinNs || !minSpinNs || minSpinNs > activeSpinNs)
      return "require 0 < minSpinNs <= activeSpinNs";
    if (!maxPollsPerTurn || !maxTurnNs)
      return "poll count and wall-time turn budgets must be positive";
    if (!idlePollMinNs || idlePollMinNs > idlePollMaxNs)
      return "require 0 < idlePollMinNs <= idlePollMaxNs";
    return nullptr;
  }
};

struct PollingDecision {
  PollingAction action;
  uint64_t delayNs{0};
};

// Policy-owned counters are not provider IRQ counts, thread CPU time or
// hardware latency. pollCalls counts afterPoll observations, not individual
// provider poll_jfc calls hidden inside Core::progress.
struct PollingCounters {
  uint64_t turns{0}, pollCalls{0}, emptyPolls{0}, completions{0};
  uint64_t activePollCalls{0}, idlePollCalls{0};
  uint64_t yields{0}, timeBudgetYields{0}, countBudgetYields{0};
  uint64_t timerWaits{0}, requestedTimerNs{0};
  uint64_t armRequests{0}, arms{0}, eventWaits{0};
  uint64_t wakeups{0}, cqWakeups{0}, timerWakeups{0};
  uint64_t localWakeups{0}, releaseWakeups{0};
  uint64_t transitions{0}, activeTransitions{0};
  uint64_t timerTransitions{0}, eventTransitions{0}, stopTransitions{0};
  uint64_t adaptiveUpdates{0}, selectedSpinNsTotal{0};
};

// All calls occur on the connection's EventBase owner. The policy performs no
// allocation, clock reads, syscalls, sleeps, locks, provider calls or callbacks.
// Construction rejects invalid configuration; configuration is immutable.
class PollingPolicy {
 public:
  explicit PollingPolicy(PollingConfig config = {}) : config_(config) {
    if (const char* error = config_.validationError())
      throw std::invalid_argument(error);
    spinNs_ = config_.activeSpinNs;
    idleDelayNs_ = config_.idlePollMinNs;
  }

  const PollingConfig& config() const noexcept { return config_; }
  const PollingCounters& counters() const noexcept { return counters_; }
  PollingState state() const noexcept { return state_; }
  bool armed() const noexcept { return armed_; }
  uint64_t selectedSpinNs() const noexcept { return spinNs_; }
  uint64_t activeUntilNs() const noexcept { return activeUntilNs_; }

  void beginTurn(uint64_t nowNs) noexcept {
    if (state_ == PollingState::Stopped)
      return;
    initialize(nowNs);
    turnBeginNs_ = nowNs;
    pollsThisTurn_ = 0;
    ++counters_.turns;
  }

  // Count every wakeup, including empty or stale notifications. Only new local
  // work anticipates a future CQE and opens a fresh active lease. Timer/CQ/RX
  // release wakeups alone never renew it; validated CQ progress does.
  void onWakeup(PollingWakeup reason, uint64_t nowNs) noexcept {
    if (state_ == PollingState::Stopped)
      return;
    initialize(nowNs);
    ++counters_.wakeups;
    switch (reason) {
      case PollingWakeup::CqEvent:
        ++counters_.cqWakeups;
        armed_ = false;
        break;
      case PollingWakeup::Timer:
        ++counters_.timerWakeups;
        break;
      case PollingWakeup::LocalWork:
        ++counters_.localWakeups;
        activate(nowNs);
        break;
      case PollingWakeup::RxRelease:
        ++counters_.releaseWakeups;
        break;
    }
  }

  // Must be called only after Core::arm() succeeded. The adapter must poll once
  // more before obeying WaitEvent, closing the arm/sleep lost-wakeup window.
  // A CQE found by that recheck may already have a pending one-shot event;
  // retain armed_ until its actual event is consumed.
  void noteArmed() noexcept {
    if (state_ == PollingState::Stopped)
      return;
    armed_ = true;
    ++counters_.arms;
    transition(PollingState::EventWait);
  }

  PollingDecision afterPoll(uint64_t nowNs, size_t completions) noexcept {
    if (state_ == PollingState::Stopped)
      return {PollingAction::Stopped};
    initialize(nowNs);
    ++pollsThisTurn_;
    ++counters_.pollCalls;
    if (state_ == PollingState::Active)
      ++counters_.activePollCalls;
    else
      ++counters_.idlePollCalls;
    counters_.completions += completions;
    if (completions) {
      if (config_.mode == PollingMode::Adaptive)
        observeProgress(nowNs);
      activate(nowNs);
    } else {
      ++counters_.emptyPolls;
    }

    if (config_.mode == PollingMode::Event && !completions)
      return waitForEvent();
    if (config_.mode == PollingMode::Adaptive && !completions &&
        nowNs >= activeUntilNs_) {
      if (config_.idleFallback == PollingIdleFallback::Event)
        return waitForEvent();
      transition(PollingState::TimerWait);
      const uint64_t delay = idleDelayNs_;
      idleDelayNs_ = std::min(
          config_.idlePollMaxNs, saturatingAdd(idleDelayNs_, idleDelayNs_));
      ++counters_.timerWaits;
      counters_.requestedTimerNs += delay;
      return {PollingAction::Timer, delay};
    }
    return continueOrYield(nowNs);
  }

  void stop() noexcept {
    armed_ = false;
    transition(PollingState::Stopped);
  }

 private:
  static uint64_t saturatingAdd(uint64_t a, uint64_t b) noexcept {
    const auto max = std::numeric_limits<uint64_t>::max();
    return b > max - a ? max : a + b;
  }

  void initialize(uint64_t nowNs) noexcept {
    if (initialized_)
      return;
    initialized_ = true;
    turnBeginNs_ = nowNs;
    activeUntilNs_ = saturatingAdd(nowNs, spinNs_);
  }

  void activate(uint64_t nowNs) noexcept {
    activeUntilNs_ = saturatingAdd(nowNs, spinNs_);
    idleDelayNs_ = config_.idlePollMinNs;
    transition(PollingState::Active);
  }

  // Completion-observation gaps, not DMA or RPC RTT. As in the Redis worker
  // policy, start with the full cap, learn only after four bounded gaps, and
  // reset after a gap exceeding four caps. No empty poll updates the estimate.
  void observeProgress(uint64_t nowNs) noexcept {
    const uint64_t resetGap = saturatingAdd(
        saturatingAdd(config_.activeSpinNs, config_.activeSpinNs),
        saturatingAdd(config_.activeSpinNs, config_.activeSpinNs));
    if (!haveProgress_ || nowNs <= lastProgressNs_ ||
        nowNs - lastProgressNs_ > resetGap) {
      gapNs_ = 0;
      gapSamples_ = 0;
    } else {
      const uint64_t gap = nowNs - lastProgressNs_;
      // Overflow-free EWMA: old + (new-old)/4, with integer truncation.
      if (!gapSamples_)
        gapNs_ = gap;
      else if (gap >= gapNs_)
        gapNs_ += (gap - gapNs_) / 4;
      else
        gapNs_ -= (gapNs_ - gap) / 4;
      if (gapSamples_ < 4)
        ++gapSamples_;
    }
    haveProgress_ = true;
    lastProgressNs_ = nowNs;
    spinNs_ = config_.activeSpinNs;
    if (gapSamples_ >= 4) {
      const uint64_t desired =
          saturatingAdd(saturatingAdd(gapNs_, gapNs_ / 2), 4000);
      spinNs_ = std::clamp(
          desired, config_.minSpinNs, config_.activeSpinNs);
    }
    ++counters_.adaptiveUpdates;
    counters_.selectedSpinNsTotal += spinNs_;
  }

  PollingDecision waitForEvent() noexcept {
    if (armed_) {
      transition(PollingState::EventWait);
      ++counters_.eventWaits;
      return {PollingAction::WaitEvent};
    }
    ++counters_.armRequests;
    return {PollingAction::ArmEvent};
  }

  PollingDecision continueOrYield(uint64_t nowNs) noexcept {
    const bool count = pollsThisTurn_ >= config_.maxPollsPerTurn;
    const bool time =
        nowNs >= turnBeginNs_ && nowNs - turnBeginNs_ >= config_.maxTurnNs;
    if (count || time) {
      ++counters_.yields;
      counters_.countBudgetYields += count;
      counters_.timeBudgetYields += time;
      return {PollingAction::Yield};
    }
    return {PollingAction::Continue};
  }

  void transition(PollingState next) noexcept {
    if (state_ == next)
      return;
    // A stopped policy cannot be restarted accidentally by a late callback.
    if (state_ == PollingState::Stopped)
      return;
    state_ = next;
    ++counters_.transitions;
    switch (next) {
      case PollingState::Active:
        ++counters_.activeTransitions;
        break;
      case PollingState::TimerWait:
        ++counters_.timerTransitions;
        break;
      case PollingState::EventWait:
        ++counters_.eventTransitions;
        break;
      case PollingState::Stopped:
        ++counters_.stopTransitions;
        break;
    }
  }

  PollingConfig config_;
  PollingCounters counters_;
  PollingState state_{PollingState::Active};
  uint64_t spinNs_{0}, idleDelayNs_{0}, activeUntilNs_{0}, turnBeginNs_{0};
  uint64_t lastProgressNs_{0}, gapNs_{0};
  uint32_t pollsThisTurn_{0}, gapSamples_{0};
  bool initialized_{false}, haveProgress_{false}, armed_{false};
};

} // namespace apache::thrift::urmalab
