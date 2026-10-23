/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <array>
#include <string>
#include "Core.h"

namespace apache::thrift::urmalab {
class ProcessMemoryPool;
struct NativeConfig {
  std::string library{"liburma.so"};
  std::string device;
  // Explicit per-context policy. No process/global provider settings change.
  // "standalone-iodie" requires CTP and public URMA_OPT_AGGR_MODE support.
  std::string bonding{"none"};
  uint32_t eidIndex{0};
  uint8_t priority{255}; // 255 selects a matching device priority at setup.
  uint8_t tpType{0}; // 0 RTP, 1 CTP; must match device priority mapping.
  uint8_t rnrRetry{7}; // Device-specific; 7 is infinite only on RDMA devices.
  uint8_t errorTimeout{18};
  int32_t cqModerationCount{-1};
  int32_t cqModerationPeriodUs{-1};
};
// Cold retirement stages. A pending provider may be inside an SDK call or
// waiting to retry that stage. Blocked counts are attempts, not connections.
enum class NativeRetireStage : size_t {
  AsyncConsumerDead, PeerQuiescence, JettyError,
  NotificationDrain, NotificationEmpty, CqDrain, CqEmpty, Flush, FlushEmpty,
  Unbind, DeleteJetty, UnimportJetty, DeleteJfr, UnimportSegment,
  UnregisterSegment, DeleteJfc, DeleteJfce, DeleteContext, Count
};
inline constexpr std::array<const char*, size_t(NativeRetireStage::Count)>
    kNativeRetireStageNames{
        "async_consumer_dead", "peer_quiescence", "jetty_error",
        "notification_drain", "notification_empty", "cq_drain", "cq_empty",
        "flush", "flush_empty", "unbind", "delete_jetty", "unimport_jetty",
        "delete_jfr", "unimport_segment", "unregister_segment", "delete_jfc",
        "delete_jfce", "delete_context"};
struct NativePoolSnapshot {
  uint64_t contextsCreated{}, registrations{}, registeredBytes{};
  uint64_t importHits{}, importMisses{}, importEvictions{}, importFailures{};
  uint64_t importCalls{}, importSuccesses{};
  uint64_t importedEntries{}, importedActiveRefs{}, connectionsActive{};
  uint64_t asyncEvents{}, asyncFaults{};
  uint64_t retireAttempts{}, retireCompletions{};
  // SDK wait classifications and independent final FD readiness, counted only
  // by retire(). Positive event counts do not themselves prove queue emptiness.
  uint64_t retireWaitCalls{}, retireWaitEvents{}, retireWaitEmpty{};
  uint64_t retireWaitAgain{}, retireWaitInterrupted{}, retireWaitErrors{};
  uint64_t retireNotifyFdEmpty{}, retireNotifyFdReady{}, retireNotifyFdErrors{};
  std::array<uint64_t, size_t(NativeRetireStage::Count)> retirePending{}, retireBlocked{};
  bool failed{false};
  bool asyncConsumerDead{false};
};

// Cold-path owner of one context, its two registrations (one in SEND mode),
// and a bounded cache of imported remote process-pool segments. Connections
// must share the same application/permission domain: the exported segment is
// not a per-connection hardware protection boundary.
class NativeProcessPool final {
 public:
  struct Impl;
  NativeProcessPool(
      NativeConfig,
      std::shared_ptr<ProcessMemoryPool>,
      size_t importCacheCapacity = 256);
  ~NativeProcessPool();
  NativeProcessPool(const NativeProcessPool&) = delete;
  NativeProcessPool& operator=(const NativeProcessPool&) = delete;
  void prewarm();
  std::shared_ptr<ProcessMemoryPool> memoryPool() const;
  NativePoolSnapshot snapshotStats() const;

 private:
  std::shared_ptr<Impl> impl_;
  friend std::unique_ptr<Provider> makeNativeProvider(
      NativeConfig, std::shared_ptr<NativeProcessPool>);
};
// dlopen and API validation happen here, not on the EventBase.
std::unique_ptr<Provider> makeNativeProvider(NativeConfig);
std::unique_ptr<Provider> makeNativeProvider(
    NativeConfig, std::shared_ptr<NativeProcessPool>);
} // namespace apache::thrift::urmalab
