// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif

#include "RetirementWait.h"

#include <cassert>
#include <vector>

using namespace apache::thrift::transport_lab;

int main() {
  // Hardware queues may be deleted while an application still owns registered
  // memory. A completion count must not turn this state into successful
  // cleanup.
  RetirementObservation lease;
  lease.retireCompletions = 20;
  lease.pendingRetirements = 1;
  lease.receiveWindowsInUse = 1;
  lease.quarantinedReceiveWindows = 1;
  uint64_t clock = 7000000;
  std::vector<uint64_t> sleeps;
  const auto timeout = waitForRetirement(
      2500000,
      [&] { return lease; },
      [&] { return clock; },
      [&](uint64_t ns) {
        sleeps.push_back(ns);
        clock += ns;
      });
  assert(timeout.status == RetirementWaitStatus::Timeout);
  assert(timeout.samples == 4);
  assert(timeout.endNs - timeout.beginNs == 2500000);
  assert((sleeps == std::vector<uint64_t>{1000000, 1000000, 500000}));
  assert(timeout.final.pendingRetirements == 1);
  assert(timeout.final.retireCompletions == 20);

  // The final external lease is released by its owner; the observer does not
  // force-release it or call the provider. Successful retirement is then seen.
  clock = 0;
  const auto released = waitForRetirement(
      5000000,
      [&] { return clock < 2000000 ? lease : RetirementObservation{}; },
      [&] { return clock; },
      [&](uint64_t ns) { clock += ns; });
  assert(released.status == RetirementWaitStatus::Complete);
  assert(released.samples == 3);
  assert(released.endNs == 2000000);

  // Every resource family independently blocks successful retirement. Capacity,
  // cached idle imports and cumulative completions are intentionally not
  // gauges.
  for (auto member :
       {&RetirementObservation::pendingRetirements,
        &RetirementObservation::connectionsActive,
        &RetirementObservation::importedActiveRefs,
        &RetirementObservation::retirePendingTotal,
        &RetirementObservation::txInUse,
        &RetirementObservation::receiveWindowsInUse,
        &RetirementObservation::quarantinedTxSlots,
        &RetirementObservation::quarantinedReceiveWindows}) {
    RetirementObservation pending;
    pending.*member = 1;
    const auto result = waitForRetirement(
        0,
        [&] { return pending; },
        [] { return uint64_t{0}; },
        [](uint64_t) { assert(false); });
    assert(result.status == RetirementWaitStatus::Timeout);
    assert(result.samples == 1);
  }

  // A faulty pool is a failure even when resource gauges happen to be zero.
  std::vector<RetirementObservation> faults(5);
  faults[0].failed = true;
  faults[1].asyncConsumerDead = true;
  faults[2].asyncFaults = 1;
  faults[3].retireWaitErrors = 1;
  faults[4].retireNotifyFdErrors = 1;
  for (const auto& fault : faults) {
    const auto result = waitForRetirement(
        5000000,
        [&] { return fault; },
        [] { return uint64_t{1}; },
        [](uint64_t) { assert(false); });
    assert(result.status == RetirementWaitStatus::Failed);
    assert(result.samples == 1);
  }

  // A slow snapshot consumes the same budget; no extra sleep is requested.
  clock = 0;
  const auto slowSnapshot = waitForRetirement(
      1000000,
      [&] {
        clock += 2000000;
        return lease;
      },
      [&] { return clock; },
      [](uint64_t) { assert(false); });
  assert(slowSnapshot.status == RetirementWaitStatus::Timeout);
  assert(slowSnapshot.endNs == 2000000);

  const auto initiallyEmpty = waitForRetirement(
      0,
      [] { return RetirementObservation{}; },
      [] { return uint64_t{99}; },
      [](uint64_t) { assert(false); });
  assert(initiallyEmpty.status == RetirementWaitStatus::Complete);
  assert(initiallyEmpty.samples == 1);
}
