// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Common.h"

#include <folly/portability/GFlags.h>

DEFINE_string(transport, "tcp", "tcp|urma; URMA requires THRIFT_URMA build");
DEFINE_string(urma_device, "", "Native URMA device name");
DEFINE_uint32(urma_eid_index, 0, "Local URMA device EID index");
DEFINE_uint32(urma_tp_type, 0, "Native TP type: 0 RTP, 1 CTP");
DEFINE_string(
    urma_bonding, "none", "Native bonding mode: none|standalone-iodie");
DEFINE_string(urma_library, "liburma.so", "URMA runtime library path");
DEFINE_bool(
    urma_strict_zero_copy, false, "Reject URMA writes requiring staging copy");
DEFINE_uint32(
    urma_tx_slots, 64, "Preallocated registered TX slots per connection");
DEFINE_uint32(
    urma_rx_slots, 64, "Preallocated registered RX slots per connection");
DEFINE_uint32(
    urma_slot_bytes, 65536, "Registered slot capacity per connection");
DEFINE_string(
    urma_memory_mode, "system", "Registered arena allocation: system|hugetlb|prefer_hugetlb");
DEFINE_uint64(
    urma_hugepage_bytes, 0, "HugeTLB page size in bytes; 0 selects the system default");
DEFINE_uint32(
    urma_max_writes, 64, "Preallocated outstanding write descriptors");
DEFINE_uint32(urma_max_connections, 128, "Process-wide retirement capacity");
DEFINE_bool(
    urma_process_pool,
    false,
    "Use an explicitly prewarmed process registration pool");
DEFINE_uint32(
    urma_pool_tx_slots, 256, "Global TX capacity when process pool is enabled");
DEFINE_uint32(
    urma_pool_rx_windows,
    64,
    "Global concurrent RX windows when process pool is enabled");
DEFINE_uint64(
    urma_pool_max_bytes,
    uint64_t{1} << 30,
    "Total process registration pool memory limit");
DEFINE_uint32(
    urma_pool_import_cache, 256, "Maximum cached remote segment imports");
DEFINE_uint32(
    urma_prepared_connections,
    0,
    "Ready unbound Cores; reserve extra RX/retirement capacity for active and retiring connections");
DEFINE_string(urma_transfer_mode, "send", "send|write_imm|read");
DEFINE_uint32(
    urma_batch_size, 16, "Maximum WRs in one native post list (1..32)");
DEFINE_uint32(
    urma_signal_every, 16, "Signal every Nth WR and every batch tail");
DEFINE_bool(
    urma_callback_batch_writes, false,
    "Combine writes from a ready CQ callback batch before returning; no timer or size wait");
DEFINE_uint32(
    urma_max_parts, 0, "Preallocated parts per write; 0 selects tx_slots");
DEFINE_uint32(
    urma_send_chunk_bytes, 4072, "SEND payload limit, excluding wire header");
DEFINE_uint32(
    urma_send_gather_parts, 1,
    "Gather up to N already-ready registered Parts in one SEND WR (1..12); no waiting/copy");
DEFINE_string(urma_poll_mode, "adaptive", "event|busy|adaptive");
DEFINE_string(
    urma_idle_fallback, "timer", "Adaptive idle fallback: timer|event");
DEFINE_uint64(urma_spin_ns, 50000, "Adaptive maximum active polling duration");
DEFINE_uint64(
    urma_min_spin_ns, 8000, "Adaptive minimum active polling duration");
DEFINE_uint32(
    urma_polls_per_turn, 8, "CQ progress calls before yielding EventBase");
DEFINE_uint64(
    urma_poll_turn_ns, 25000, "Wall time budget before yielding EventBase");
DEFINE_uint64(
    urma_idle_poll_min_ns,
    10000,
    "Initial idle timer request (actual wakeup is measured)");
DEFINE_uint64(urma_idle_poll_max_ns, 1000000, "Maximum idle timer request");
DEFINE_bool(
    urma_shared_poll_timer,
    false,
    "Share one polling timerfd across URMA connections on the same EventBase");
DEFINE_uint32(
    urma_shared_timer_dispatch_limit,
    16,
    "Maximum due connection owners per shared timer callback (1..16)");
DEFINE_bool(
    urma_yield_after_rx,
    false,
    "Yield to the next EventBase turn after RX delivery when CQ policy would continue");
DEFINE_int32(
    urma_cq_moderation_count,
    -1,
    "CQ notification moderation count; -1 keeps provider default");
DEFINE_int32(
    urma_cq_moderation_period_us,
    -1,
    "CQ notification moderation period in us; -1 keeps default");

#ifdef TRANSPORT_LAB_HAS_URMA
#include <thrift/transport/urma_rpc/TransportFactory.h>
#include <thrift/transport/urmalab/ProcessMemoryPool.h>
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#include "UrmaMetrics.h"
#endif

namespace apache::thrift::transport_lab {

inline void validateTransport() {
  require(
      FLAGS_transport == "tcp" || FLAGS_transport == "urma",
      "transport must be tcp or urma");
#ifndef TRANSPORT_LAB_HAS_URMA
  require(
      FLAGS_transport != "urma", "URMA requires building with THRIFT_URMA=ON");
#else
  if (FLAGS_transport == "urma") {
    require(!FLAGS_urma_device.empty(), "URMA requires urma_device");
    require(FLAGS_urma_tp_type <= 1, "urma_tp_type must be 0 RTP or 1 CTP");
    require(
        FLAGS_urma_bonding == "none" ||
            FLAGS_urma_bonding == "standalone-iodie",
        "urma_bonding must be none or standalone-iodie");
    require(
        FLAGS_urma_bonding != "standalone-iodie" || FLAGS_urma_tp_type == 1,
        "standalone-iodie requires CTP (urma_tp_type=1)");
    require(
        FLAGS_urma_max_connections > 0,
        "urma_max_connections must be positive");
    require(
        FLAGS_urma_memory_mode == "system" || FLAGS_urma_memory_mode == "hugetlb" ||
            FLAGS_urma_memory_mode == "prefer_hugetlb",
        "urma_memory_mode must be system, hugetlb or prefer_hugetlb");
    require(
        FLAGS_urma_memory_mode != "system" || FLAGS_urma_hugepage_bytes == 0,
        "urma_hugepage_bytes requires urma_memory_mode=hugetlb or prefer_hugetlb");
    require(
        FLAGS_urma_transfer_mode == "send" ||
            FLAGS_urma_transfer_mode == "write_imm" ||
            FLAGS_urma_transfer_mode == "read",
        "urma_transfer_mode must be send, write_imm or read");
    require(
        FLAGS_urma_poll_mode == "event" || FLAGS_urma_poll_mode == "busy" ||
            FLAGS_urma_poll_mode == "adaptive",
        "urma_poll_mode must be event, busy or adaptive");
    require(
        FLAGS_urma_idle_fallback == "timer" ||
            FLAGS_urma_idle_fallback == "event",
        "urma_idle_fallback must be timer or event");
    require(
        FLAGS_urma_cq_moderation_count >= -1 &&
            FLAGS_urma_cq_moderation_count <= 65535 &&
            FLAGS_urma_cq_moderation_period_us >= -1 &&
            FLAGS_urma_cq_moderation_period_us <= 65535,
        "CQ moderation values must be -1 (default) or fit uint16");
  }
#endif
}

#ifdef TRANSPORT_LAB_HAS_URMA
inline std::shared_ptr<apache::thrift::urma_rpc::Options> makeUrmaOptions() {
  if (FLAGS_transport != "urma") {
    return nullptr;
  }
  auto options = std::make_shared<apache::thrift::urma_rpc::Options>();
  options->native.device = FLAGS_urma_device;
  options->native.eidIndex = FLAGS_urma_eid_index;
  options->native.tpType = FLAGS_urma_tp_type;
  options->native.bonding = FLAGS_urma_bonding;
  options->native.library = FLAGS_urma_library;
  options->native.cqModerationCount = FLAGS_urma_cq_moderation_count;
  options->native.cqModerationPeriodUs = FLAGS_urma_cq_moderation_period_us;
  options->queues.txSlots = FLAGS_urma_tx_slots;
  options->queues.rxSlots = FLAGS_urma_rx_slots;
  options->queues.slotBytes = FLAGS_urma_slot_bytes;
  options->queues.maxWrites = FLAGS_urma_max_writes;
  using namespace apache::thrift::urmalab;
  options->queues.memoryMode = FLAGS_urma_memory_mode == "hugetlb"
      ? MemoryMode::HugeTlb : FLAGS_urma_memory_mode == "prefer_hugetlb"
      ? MemoryMode::PreferHugeTlb : MemoryMode::System;
  options->queues.hugePageBytes = FLAGS_urma_hugepage_bytes;
  options->queues.transferMode = FLAGS_urma_transfer_mode == "write_imm"
      ? TransferMode::WriteImm
      : FLAGS_urma_transfer_mode == "read" ? TransferMode::Read
                                           : TransferMode::Send;
  options->queues.batchSize = FLAGS_urma_batch_size;
  options->queues.signalEvery = FLAGS_urma_signal_every;
  options->queues.callbackBatchWrites = FLAGS_urma_callback_batch_writes;
  options->queues.maxParts = FLAGS_urma_max_parts;
  options->queues.sendChunkBytes = FLAGS_urma_send_chunk_bytes;
  options->queues.sendGatherParts = FLAGS_urma_send_gather_parts;
  options->polling.mode = FLAGS_urma_poll_mode == "busy" ? PollingMode::Busy
      : FLAGS_urma_poll_mode == "event"                  ? PollingMode::Event
                                        : PollingMode::Adaptive;
  options->polling.idleFallback = FLAGS_urma_idle_fallback == "event"
      ? PollingIdleFallback::Event
      : PollingIdleFallback::Timer;
  options->polling.activeSpinNs = FLAGS_urma_spin_ns;
  options->polling.minSpinNs = FLAGS_urma_min_spin_ns;
  options->polling.maxPollsPerTurn = FLAGS_urma_polls_per_turn;
  options->polling.maxTurnNs = FLAGS_urma_poll_turn_ns;
  options->polling.idlePollMinNs = FLAGS_urma_idle_poll_min_ns;
  options->polling.idlePollMaxNs = FLAGS_urma_idle_poll_max_ns;
  options->polling.sharedPollTimer = FLAGS_urma_shared_poll_timer;
  options->yieldAfterRx = FLAGS_urma_yield_after_rx;
  options->sharedTimerDispatchLimit = FLAGS_urma_shared_timer_dispatch_limit;
  require(
      options->sharedTimerDispatchLimit > 0 && options->sharedTimerDispatchLimit <= 16,
      "urma_shared_timer_dispatch_limit must be 1..16");
  require(
      options->polling.validationError() == nullptr,
      options->polling.validationError() ? options->polling.validationError()
                                         : "");
  options->strictZeroCopy = FLAGS_urma_strict_zero_copy;
  options->setupExecutor = std::make_shared<folly::CPUThreadPoolExecutor>(1);
  options->retirement =
      std::make_shared<apache::thrift::urmalab::RetirementService>(
          FLAGS_urma_max_connections);
  if (FLAGS_urma_process_pool) {
    require(
        FLAGS_urma_pool_tx_slots > 0 && FLAGS_urma_pool_rx_windows > 0 &&
            FLAGS_urma_pool_max_bytes > 0 && FLAGS_urma_pool_import_cache > 0,
        "process pool capacities must be positive");
    PoolConfig config;
    config.connection = options->queues;
    config.txSlots = FLAGS_urma_pool_tx_slots;
    config.receiveWindows = FLAGS_urma_pool_rx_windows;
    config.maxBytes = FLAGS_urma_pool_max_bytes;
    auto memory = std::make_shared<ProcessMemoryPool>(config);
    options->processPool = std::make_shared<NativeProcessPool>(
        options->native, std::move(memory), FLAGS_urma_pool_import_cache);
    // Both callers run this before server.serve() or starting IO workers.
    // Registered payload-arena allocation, prefault and registration occur
    // here. Adapter metadata and ordinary application objects still allocate.
    options->processPool->prewarm();
  }
  if (FLAGS_urma_prepared_connections) {
    require(
        FLAGS_urma_prepared_connections < FLAGS_urma_max_connections,
        "prepared entries require retirement headroom for active/retiring connections");
    require(
        !options->processPool ||
            FLAGS_urma_prepared_connections < FLAGS_urma_pool_rx_windows,
        "prepared entries require RX-window headroom for active/retiring connections");
    apache::thrift::urma_rpc::prewarmPrepared(
        *options, FLAGS_urma_prepared_connections);
  }
  return options;
}
inline void writeProcessPoolSnapshot(
    std::ostream& out,
    const std::shared_ptr<apache::thrift::urma_rpc::Options>& options,
    const std::string& runId,
    const std::string& processInstance,
    const char* role,
    const char* stage,
    uint32_t round = 0) {
  const auto pool = options ? options->processPool : nullptr;
  out << "{\"schema_version\":1,\"record_type\":\"process_pool_snapshot\""
      << ",\"run_id\":" << quote(runId)
      << ",\"process_instance\":" << quote(processInstance)
      << ",\"role\":" << quote(role) << ",\"stage\":" << quote(stage)
      << ",\"round_index\":" << round << ",\"monotonic_ns\":" << nowNs()
      << ",\"enabled\":" << (pool ? "true" : "false");
  if (pool) {
    const auto native = pool->snapshotStats();
    const auto memory = pool->memoryPool()->snapshotStats();
    writeMemoryAllocationInfo(out, pool->memoryPool()->memoryInfo());
    out << ",\"pool_id\":" << pool->memoryPool()->region().poolEpoch
        << ",\"metrics\":{\"failed\":" << (native.failed ? "true" : "false");
    out << ",\"contexts_created\":" << native.contextsCreated;
    out << ",\"registrations\":" << native.registrations;
    out << ",\"registered_bytes\":" << native.registeredBytes;
    out << ",\"import_hits\":" << native.importHits;
    out << ",\"import_misses\":" << native.importMisses;
    out << ",\"import_calls\":" << native.importCalls;
    out << ",\"import_successes\":" << native.importSuccesses;
    out << ",\"import_evictions\":" << native.importEvictions;
    out << ",\"import_failures\":" << native.importFailures;
    out << ",\"imported_entries\":" << native.importedEntries;
    out << ",\"imported_active_refs\":" << native.importedActiveRefs;
    out << ",\"connections_active\":" << native.connectionsActive;
    out << ",\"async_events\":" << native.asyncEvents;
    out << ",\"async_faults\":" << native.asyncFaults;
    out << ",\"async_consumer_dead\":"
        << (native.asyncConsumerDead ? "true" : "false");
    out << ",\"retire_attempts\":" << native.retireAttempts;
    out << ",\"retire_completions\":" << native.retireCompletions;
    out << ",\"retire_wait_calls\":" << native.retireWaitCalls;
    out << ",\"retire_wait_events\":" << native.retireWaitEvents;
    out << ",\"retire_wait_empty\":" << native.retireWaitEmpty;
    out << ",\"retire_wait_again\":" << native.retireWaitAgain;
    out << ",\"retire_wait_interrupted\":" << native.retireWaitInterrupted;
    out << ",\"retire_wait_errors\":" << native.retireWaitErrors;
    out << ",\"retire_notify_fd_empty\":" << native.retireNotifyFdEmpty;
    out << ",\"retire_notify_fd_ready\":" << native.retireNotifyFdReady;
    out << ",\"retire_notify_fd_errors\":" << native.retireNotifyFdErrors;
    for (size_t i = 0; i < urmalab::kNativeRetireStageNames.size(); ++i) {
      const auto* name = urmalab::kNativeRetireStageNames[i];
      out << ",\"retire_pending_" << name << "\":" << native.retirePending[i];
      out << ",\"retire_blocked_" << name << "\":" << native.retireBlocked[i];
    }
    out << ",\"capacity_bytes\":" << memory.capacityBytes;
    out << ",\"tx_capacity\":" << memory.txCapacity;
    out << ",\"tx_in_use\":" << memory.txInUse;
    out << ",\"tx_high_water\":" << memory.txHighWater;
    out << ",\"tx_acquire_misses\":" << memory.txAcquireMisses;
    out << ",\"receive_window_capacity\":" << memory.receiveWindowCapacity;
    out << ",\"receive_windows_in_use\":" << memory.receiveWindowsInUse;
    out << ",\"receive_windows_high_water\":" << memory.receiveWindowsHighWater;
    out << ",\"receive_window_misses\":" << memory.receiveWindowMisses;
    out << ",\"quarantined_tx_slots\":" << memory.quarantinedTxSlots;
    out << ",\"quarantined_receive_windows\":"
        << memory.quarantinedReceiveWindows;
    out << "}";
  } else {
    out << ",\"metrics\":{}";
  }
  if (options && options->preparedPool) {
    const auto prepared = options->preparedPool->snapshotStats();
    out << ",\"prepared\":{\"capacity\":" << prepared.capacity
        << ",\"ready\":" << prepared.ready
        << ",\"checkout_hits\":" << prepared.checkoutHits
        << ",\"checkout_misses\":" << prepared.checkoutMisses
        << ",\"prepared\":" << prepared.prepared
        << ",\"refill_errors\":" << prepared.refillErrors
        << ",\"refill_scheduled\":"
        << (prepared.refillScheduled ? "true" : "false")
        << ",\"stopped\":" << (prepared.stopped ? "true" : "false") << "}";
  }
  out << "}\n";
}
#endif

} // namespace apache::thrift::transport_lab
