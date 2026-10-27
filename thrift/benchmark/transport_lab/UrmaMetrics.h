// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "Common.h"
#ifdef TRANSPORT_LAB_HAS_URMA
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
namespace apache::thrift::transport_lab {
inline const char* memoryModeName(urmalab::MemoryMode mode) {
  switch (mode) {
    case urmalab::MemoryMode::System: return "system";
    case urmalab::MemoryMode::HugeTlb: return "hugetlb";
    case urmalab::MemoryMode::PreferHugeTlb: return "prefer_hugetlb";
  }
  return "unknown";
}
inline void writeMemoryAllocationInfo(
    std::ostream& out, const urmalab::MemoryAllocationInfo& memory) {
  out << ",\"memory_mode\":" << quote(memoryModeName(memory.mode))
      << ",\"requested_memory_mode\":" << quote(memoryModeName(memory.requestedMode))
      << ",\"arena_logical_bytes\":" << memory.logicalBytes
      << ",\"arena_mapped_bytes\":" << memory.mappedBytes
      << ",\"hugepage_bytes\":" << memory.hugePageBytes
      << ",\"requested_hugepage_bytes\":" << memory.requestedHugePageBytes
      << ",\"memory_fallback_errno\":" << memory.fallbackErrno
      << ",\"memory_fallback_reason\":"
      << (memory.fallbackReason ? quote(memory.fallbackReason) : "null");
}
// One snapshot schema is used by client and server. Server capture copies only
// fixed-size values at connection destruction; formatting happens after serve.
struct UrmaMetrics {
  urmalab::Config config;
  urmalab::PollingConfig polling;
  urmalab::Counters counters;
  urmalab::PollingCounters policy;
  urmalab::UrmaAsyncTransport::PollTimerCounters timer;
  urmalab::MemoryAllocationInfo memory;
  uint64_t arenaBytes{0}, timerWakes{0}, timerLateNs{0}, rxProgressYields{0};
  bool strict{false}, yieldAfterRx{false};
  uint32_t sharedTimerDispatchLimit{16};
  void capture(const urmalab::UrmaAsyncTransport& transport) noexcept {
    config = transport.coreConfig();
    polling = transport.pollingConfig();
    counters = transport.counters();
    policy = transport.pollingCounters();
    timer = transport.pollTimerCounters();
    arenaBytes = transport.registeredArenaBytes();
    memory = transport.memoryInfo();
    timerWakes = transport.timerWakeCount();
    timerLateNs = transport.timerWakeLateNs();
    strict = transport.getZeroCopy();
    yieldAfterRx = transport.yieldAfterRx();
    sharedTimerDispatchLimit = transport.sharedTimerDispatchLimit();
    rxProgressYields = transport.rxProgressYields();
  }
  void write(std::ostream& out) const {
    // Shared connections report the same process allocation. These sizes
    // describe backing memory and must not be summed across those connections.
    writeMemoryAllocationInfo(out, memory);
    const char* mode = config.transferMode == urmalab::TransferMode::Send
        ? "send"
        : config.transferMode == urmalab::TransferMode::WriteImm ? "write_imm"
                                                                 : "read";
    const char* poll = polling.mode == urmalab::PollingMode::Event ? "event"
        : polling.mode == urmalab::PollingMode::Busy               ? "busy"
                                                                   : "adaptive";
    out << ",\"transfer_mode\":" << quote(mode)
        << ",\"poll_mode\":" << quote(poll) << ",\"poll_idle_fallback\":"
        << quote(
               polling.idleFallback == urmalab::PollingIdleFallback::Timer
                   ? "timer"
                   : "event")
        << ",\"strict_zero_copy\":" << (strict ? "true" : "false")
        << ",\"batch_size\":" << config.batchSize
        << ",\"signal_every\":" << config.signalEvery
        << ",\"callback_batch_writes\":" << (config.callbackBatchWrites ? "true" : "false")
        << ",\"send_chunk_bytes\":" << config.sendChunkBytes
        << ",\"send_gather_parts\":" << config.sendGatherParts
        << ",\"allocation_slot_bytes\":" << config.slotBytes
        << ",\"max_parts\":" << config.maxParts
        << ",\"registered_arena_bytes\":" << arenaBytes
        << ",\"poll_timer_wake_count\":" << timerWakes
        << ",\"poll_timer_wake_late_ns\":" << timerLateNs
        << ",\"shared_poll_timer\":" << (polling.sharedPollTimer ? "true" : "false")
        << ",\"shared_timer_dispatch_limit\":" << sharedTimerDispatchLimit
        << ",\"active_spin_ns\":" << polling.activeSpinNs
        << ",\"min_spin_ns\":" << polling.minSpinNs
        << ",\"polls_per_turn\":" << polling.maxPollsPerTurn
        << ",\"poll_turn_ns\":" << polling.maxTurnNs
        << ",\"yield_after_rx\":" << (yieldAfterRx ? "true" : "false")
        << ",\"rx_progress_yields\":" << rxProgressYields
        << ",\"poll_timer_settime_calls\":" << timer.settimeCalls
        << ",\"poll_timer_disarm_calls\":" << timer.disarmCalls
        << ",\"poll_timer_read_calls\":" << timer.readCalls
        << ",\"poll_timer_read_events\":" << timer.readEvents
        << ",\"poll_timer_stale_wakeups\":" << timer.staleWakeups
        << ",\"poll_timer_dispatches\":" << timer.dispatches
        << ",\"poll_timer_due_continuations\":" << timer.dueContinuations
        << ",\"poll_timer_dispatch_clock_reuses\":" << timer.dispatchClockReuses
        << ",\"unsignaled_wrs\":" << counters.sendWrs - counters.signaledWrs;
    out << ",\"post_calls\":" << counters.postCalls;
    out << ",\"send_wrs\":" << counters.sendWrs;
    out << ",\"receive_posts\":" << counters.receivePosts;
    out << ",\"send_cqes\":" << counters.sendCqes;
    out << ",\"receive_cqes\":" << counters.receiveCqes;
    out << ",\"poll_calls\":" << counters.pollCalls;
    out << ",\"empty_polls\":" << counters.emptyPolls;
    out << ",\"cq_arm_calls\":" << counters.cqArmCalls;
    out << ",\"cq_event_calls\":" << counters.cqEventCalls;
    out << ",\"async_event_calls\":" << counters.asyncEventCalls;
    out << ",\"rx_release_wakeups\":" << counters.rxReleaseWakeups;
    out << ",\"rx_scan_steps\":" << counters.rxScanSteps;
    out << ",\"release_drain_calls\":" << counters.releaseDrainCalls;
    out << ",\"rx_held_slots\":" << counters.rxHeldSlots;
    out << ",\"rx_ready_slots\":" << counters.rxReadySlots;
    out << ",\"tx_held_slots\":" << counters.txHeldSlots;
    out << ",\"uncertain_posts\":" << counters.uncertainPosts;
    out << ",\"protocol_errors\":" << counters.protocolErrors;
    out << ",\"copied_tx_bytes\":" << counters.copiedTxBytes;
    out << ",\"copied_rx_bytes\":" << counters.copiedRxBytes;
    out << ",\"pool_misses\":" << counters.poolMisses;
    out << ",\"write_successes\":" << counters.writeSuccesses;
    out << ",\"write_errors\":" << counters.writeErrors;
    out << ",\"registration_calls\":" << counters.registrationCalls;
    out << ",\"peak_buffered_bytes\":" << counters.peakBufferedBytes;
    out << ",\"batch_posts\":" << counters.batchPosts;
    out << ",\"callback_batched_writes\":" << counters.callbackBatchedWrites;
    out << ",\"accepted_write_operations\":" << counters.acceptedWriteOperations;
    out << ",\"accepted_write_parts\":" << counters.acceptedWriteParts;
    out << ",\"attempted_batch_wrs\":" << counters.attemptedBatchWrs;
    out << ",\"accepted_batch_posts\":" << counters.acceptedBatchPosts;
    out << ",\"accepted_batch_wrs\":" << counters.acceptedBatchWrs;
    out << ",\"unposted_batch_posts\":" << counters.unpostedBatchPosts;
    out << ",\"uncertain_batch_posts\":" << counters.uncertainBatchPosts;
    // Fixed-sized output, regardless of run length or connection traffic.
    out << ",\"batch_histogram_upper_bounds\":[1,2,4,8,16,32,null]";
    auto histogram = [&](const auto& values) {
      out << '[';
      for (size_t i = 0; i < values.size(); ++i) {
        if (i) out << ',';
        out << values[i];
      }
      out << ']';
    };
    out << ",\"write_parts_histogram\":";
    histogram(counters.writePartsHistogram);
    out << ",\"accepted_post_wrs_histogram\":";
    histogram(counters.acceptedPostWrsHistogram);
    out << ",\"gathered_send_wrs\":" << counters.gatheredSendWrs;
    out << ",\"gathered_send_parts\":" << counters.gatheredSendParts;
    out << ",\"gathered_send_bytes\":" << counters.gatheredSendBytes;
    out << ",\"receive_batch_posts\":" << counters.receiveBatchPosts;
    out << ",\"signaled_wrs\":" << counters.signaledWrs;
    out << ",\"write_wrs\":" << counters.writeImmWrs;
    out << ",\"read_wrs\":" << counters.readWrs;
    out << ",\"control_wrs\":" << counters.controlWrs;
    out << ",\"write_bytes\":" << counters.writeImmBytes;
    out << ",\"read_bytes\":" << counters.readBytes;
    out << ",\"write_notifications\":" << counters.writeNotifications;
    out << ",\"credit_frames\":" << counters.creditFrames;
    out << ",\"read_offers\":" << counters.readOffers;
    out << ",\"read_acks\":" << counters.readAcks;
    out << ",\"remote_credit_stalls\":" << counters.remoteCreditStalls;
    out << ",\"poll_policy\":{\"population\":\"Core_progress_calls_not_provider_poll_calls\"";
    out << ",\"turns\":" << policy.turns;
    out << ",\"poll_calls\":" << policy.pollCalls;
    out << ",\"empty_polls\":" << policy.emptyPolls;
    out << ",\"completions\":" << policy.completions;
    out << ",\"active_poll_calls\":" << policy.activePollCalls;
    out << ",\"idle_poll_calls\":" << policy.idlePollCalls;
    out << ",\"yields\":" << policy.yields;
    out << ",\"time_budget_yields\":" << policy.timeBudgetYields;
    out << ",\"count_budget_yields\":" << policy.countBudgetYields;
    out << ",\"timer_waits\":" << policy.timerWaits;
    out << ",\"requested_timer_ns\":" << policy.requestedTimerNs;
    out << ",\"arm_requests\":" << policy.armRequests;
    out << ",\"arms\":" << policy.arms;
    out << ",\"event_waits\":" << policy.eventWaits;
    out << ",\"wakeups\":" << policy.wakeups;
    out << ",\"cq_wakeups\":" << policy.cqWakeups;
    out << ",\"timer_wakeups\":" << policy.timerWakeups;
    out << ",\"local_wakeups\":" << policy.localWakeups;
    out << ",\"release_wakeups\":" << policy.releaseWakeups;
    out << ",\"transitions\":" << policy.transitions;
    out << ",\"active_transitions\":" << policy.activeTransitions;
    out << ",\"timer_transitions\":" << policy.timerTransitions;
    out << ",\"event_transitions\":" << policy.eventTransitions;
    out << ",\"stop_transitions\":" << policy.stopTransitions;
    out << ",\"adaptive_updates\":" << policy.adaptiveUpdates;
    out << ",\"selected_spin_ns_total\":" << policy.selectedSpinNsTotal;
    out << "}";
  }
};
} // namespace apache::thrift::transport_lab
#endif
