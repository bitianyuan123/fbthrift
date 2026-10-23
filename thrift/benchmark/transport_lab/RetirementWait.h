// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <algorithm>
#include <cstdint>

namespace apache::thrift::transport_lab {

// A control-thread observation after all client workers have been destroyed.
// Native queue deletion alone does not release external IOBuf/factory leases;
// those keep the RetirementService entry and/or pool memory charged.
struct RetirementObservation {
  uint64_t pendingRetirements{0};
  uint64_t connectionsActive{0};
  uint64_t importedActiveRefs{0};
  uint64_t retirePendingTotal{0};
  uint64_t txInUse{0};
  uint64_t receiveWindowsInUse{0};
  uint64_t quarantinedTxSlots{0};
  uint64_t quarantinedReceiveWindows{0};
  uint64_t retireCompletions{0};
  uint64_t asyncFaults{0};
  uint64_t retireWaitErrors{0};
  uint64_t retireNotifyFdErrors{0};
  bool failed{false};
  bool asyncConsumerDead{false};

  bool hasFault() const noexcept {
    return failed || asyncConsumerDead || asyncFaults || retireWaitErrors ||
        retireNotifyFdErrors;
  }
  bool released() const noexcept {
    return !pendingRetirements && !connectionsActive && !importedActiveRefs &&
        !retirePendingTotal && !txInUse && !receiveWindowsInUse &&
        !quarantinedTxSlots && !quarantinedReceiveWindows;
  }
};

enum class RetirementWaitStatus { Complete, Timeout, Failed };

inline const char* retirementWaitStatusName(RetirementWaitStatus status) {
  switch (status) {
    case RetirementWaitStatus::Complete:
      return "complete";
    case RetirementWaitStatus::Timeout:
      return "timeout";
    case RetirementWaitStatus::Failed:
      return "failed";
  }
  return "failed";
}

struct RetirementWaitResult {
  RetirementWaitStatus status{RetirementWaitStatus::Timeout};
  uint64_t beginNs{0};
  uint64_t endNs{0};
  uint64_t samples{0};
  RetirementObservation final;
};

// Observe only: the RetirementService remains the sole owner of the provider
// retirement calls. Do not invoke this from a worker/EventBase. sleepNs
// requests at most one millisecond and never extends the remaining budget;
// scheduling or a snapshot can still make the measured elapsed time exceed that
// budget.
template <typename Snapshot, typename NowNs, typename SleepNs>
RetirementWaitResult waitForRetirement(
    uint64_t budgetNs, Snapshot snapshot, NowNs nowNs, SleepNs sleepNs) {
  RetirementWaitResult result;
  result.beginNs = nowNs();
  for (;;) {
    result.final = snapshot();
    ++result.samples;
    result.endNs = nowNs();
    if (result.final.hasFault()) {
      result.status = RetirementWaitStatus::Failed;
      return result;
    }
    if (result.final.released()) {
      result.status = RetirementWaitStatus::Complete;
      return result;
    }
    const auto elapsed = result.endNs - result.beginNs;
    if (elapsed >= budgetNs) {
      return result;
    }
    sleepNs(std::min(uint64_t{1000000}, budgetNs - elapsed));
  }
}

} // namespace apache::thrift::transport_lab
