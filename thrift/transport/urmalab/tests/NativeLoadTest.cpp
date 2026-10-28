/* SPDX-License-Identifier: Apache-2.0 */
#include <cstdlib>
#include <dlfcn.h>
#include <urma_api.h>
#include <array>
#include <algorithm>
#include <cstring>
#include <cerrno>
#include <vector>
#include <numeric>
#include <poll.h>
#include <unistd.h>
#include <thread>
#include <future>
#include <chrono>
#include "NativeShim.h"
#include <iostream>
#include <stdexcept>
#include <string>
#include <urmalab/NativeProvider.h>
#include <urmalab/MemoryLayout.h>
#include <urmalab/ProcessMemoryPool.h>

using namespace apache::thrift::urmalab;

#define CHECK(expr) do { if (!(expr)) { \
  std::cerr << "native ABI check failed: " #expr " line " << __LINE__ << "\n"; \
  std::abort(); } } while (false)
namespace {
class AlignedArena {
 public:
  explicit AlignedArena(size_t bytes)
      : storage_(bytes + kRegistrationAlignment - 1), bytes_(bytes) {}
  std::byte* data() {
    const auto address = reinterpret_cast<uintptr_t>(storage_.data());
    return reinterpret_cast<std::byte*>(
        (address + kRegistrationAlignment - 1) & ~(kRegistrationAlignment - 1));
  }
  size_t size() const { return bytes_; }
 private:
  std::vector<std::byte> storage_;
  size_t bytes_;
};

template<class Function>
Function symbol(void* library, const char* name) {
  auto ptr = reinterpret_cast<Function>(dlsym(library, name));
  CHECK(ptr != nullptr);
  return ptr;
}
void checkRetirementDiagnostics(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto fault = symbol<decltype(&urmalab_shim_retire_fault)>(library, "urmalab_shim_retire_fault");
  auto notify = symbol<decltype(&urmalab_shim_notify)>(library, "urmalab_shim_notify");
  auto notificationLimit = symbol<decltype(&urmalab_shim_notification_batch_limit)>(
      library, "urmalab_shim_notification_batch_limit");
  auto blockFlush = symbol<decltype(&urmalab_shim_block_flush)>(library, "urmalab_shim_block_flush");
  NativeConfig native;
  native.library = path; native.device = "urmalab-test-only";
  using Stage = NativeRetireStage;
  const std::pair<uint32_t, Stage> cases[]{
      {SHIM_RETIRE_MODIFY_JETTY, Stage::JettyError},
      {SHIM_RETIRE_WAIT_ERROR, Stage::NotificationDrain},
      {SHIM_RETIRE_WAIT_INTERRUPTED, Stage::NotificationEmpty},
      {SHIM_RETIRE_WAIT_AGAIN, Stage::NotificationEmpty},
      {SHIM_RETIRE_POLL_ERROR, Stage::CqDrain},
      {SHIM_RETIRE_POLL_FULL, Stage::CqEmpty},
      {SHIM_RETIRE_POLL_OVERSIZE, Stage::CqDrain},
      {SHIM_RETIRE_FLUSH_ERROR, Stage::Flush},
      {SHIM_RETIRE_FLUSH_FULL, Stage::FlushEmpty},
      {SHIM_RETIRE_FLUSH_OVERSIZE, Stage::Flush},
      {SHIM_RETIRE_UNBIND, Stage::Unbind},
      {SHIM_RETIRE_DELETE_JETTY, Stage::DeleteJetty}};
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    reset();
    PoolConfig config;
    config.connection = Config{4, 2, 8192, 4};
    config.connection.transferMode = mode;
    config.txSlots = 12; config.receiveWindows = 3;
    auto memory = std::make_shared<ProcessMemoryPool>(config);
    auto pool = std::make_shared<NativeProcessPool>(native, memory, 2);
    pool->prewarm();
    uint64_t completed = 0;
    for (auto [operation, stage] : cases) {
      auto provider = makeNativeProvider(native, pool);
      CHECK(provider->preparePool(memory->region(0), config.connection));
      const auto endpoint = provider->endpoint();
      CHECK(provider->connect(endpoint));
      provider->peerQuiesced();
      if (operation == SHIM_RETIRE_WAIT_INTERRUPTED || operation == SHIM_RETIRE_WAIT_AGAIN ||
          operation == SHIM_RETIRE_WAIT_ERROR)
        CHECK(notify(get32(endpoint.data() + 28), 1) == 0);
      const auto baseline = pool->snapshotStats();
      const auto live = stat(SHIM_LIVE_OBJECTS);
      fault(operation, 2);
      for (unsigned attempt = 1; attempt <= 2; ++attempt) {
        CHECK(!provider->retire());
        CHECK(provider->retirementRetryReady() ==
              (operation == SHIM_RETIRE_POLL_FULL || operation == SHIM_RETIRE_FLUSH_FULL));
        const auto snapshot = pool->snapshotStats();
        CHECK(snapshot.retireAttempts == baseline.retireAttempts + attempt);
        CHECK(snapshot.retireCompletions == completed);
        CHECK(snapshot.retirePending[size_t(stage)] == 1);
        CHECK(std::accumulate(snapshot.retirePending.begin(), snapshot.retirePending.end(), 0ULL) == 1);
        CHECK(snapshot.retireBlocked[size_t(stage)] == baseline.retireBlocked[size_t(stage)] + attempt);
        CHECK(stat(SHIM_LIVE_OBJECTS) == live); // All faults precede deletion.
        CHECK(snapshot.connectionsActive == 1);
      }
      CHECK(provider->retire());
      CHECK(!provider->retirementRetryReady());
      ++completed;
      const auto after = pool->snapshotStats();
      CHECK(after.retireCompletions == completed);
      CHECK(after.retireAttempts == baseline.retireAttempts + 3);
      CHECK(std::accumulate(after.retirePending.begin(), after.retirePending.end(), 0ULL) == 0);
      CHECK(after.connectionsActive == 0 && after.importedActiveRefs == 0);
      CHECK(provider->retire());
      CHECK(pool->snapshotStats().retireAttempts == after.retireAttempts);
      CHECK(pool->snapshotStats().retireCompletions == completed);
      if (operation == SHIM_RETIRE_WAIT_INTERRUPTED) {
        CHECK(after.retireWaitInterrupted == baseline.retireWaitInterrupted + 2);
        CHECK(after.retireNotifyFdReady == baseline.retireNotifyFdReady + 2);
      }
      if (operation == SHIM_RETIRE_WAIT_AGAIN) {
        CHECK(after.retireWaitAgain == baseline.retireWaitAgain + 2);
        CHECK(after.retireNotifyFdReady == baseline.retireNotifyFdReady + 2);
      }
    }
    for (unsigned scenario = 0; scenario < 6; ++scenario) {
      auto provider = makeNativeProvider(native, pool);
      CHECK(provider->preparePool(memory->region(0), config.connection));
      const auto endpoint = provider->endpoint();
      CHECK(provider->connect(endpoint));
      provider->peerQuiesced();
      const auto baseline = pool->snapshotStats();
      const auto live = stat(SHIM_LIVE_OBJECTS);
      if (scenario == 0) {
        CHECK(notify(get32(endpoint.data() + 28), 1) == 0);
        fault(SHIM_RETIRE_WAIT_UNTIL_POLL, 100);
        const auto polls = stat(SHIM_POLL_CALLS), flushes = stat(SHIM_FLUSH_CALLS);
        CHECK(provider->retire()); // A positive notification cannot starve CQ progress.
        CHECK(stat(SHIM_POLL_CALLS) == polls + 1 && stat(SHIM_FLUSH_CALLS) == flushes + 1);
        CHECK(pool->snapshotStats().retireWaitEvents == baseline.retireWaitEvents + 1);
        fault(0, 0);
      } else if (scenario == 1) {
        fault(SHIM_RETIRE_FLUSH_NOTIFY, 1); // Event arrives after the SDK wait.
        CHECK(!provider->retire());
        CHECK(stat(SHIM_LIVE_OBJECTS) == live);
        CHECK(pool->snapshotStats().retireNotifyFdReady == baseline.retireNotifyFdReady + 1);
        CHECK(provider->retire()); // Next turn consumes/ACKs the late event.
      } else if (scenario == 2) {
        const int fd = provider->eventFd(), saved = dup(fd);
        CHECK(saved >= 0 && close(fd) == 0);
        CHECK(!provider->retire()); // POLLNVAL is not an empty-channel proof.
        CHECK(stat(SHIM_LIVE_OBJECTS) == live);
        CHECK(pool->snapshotStats().retireNotifyFdErrors == baseline.retireNotifyFdErrors + 1);
        CHECK(dup2(saved, fd) == fd && close(saved) == 0);
        CHECK(provider->retire());
      } else if (scenario == 3) {
        blockFlush(1);
        auto retirement = std::async(std::launch::async, [&] { return provider->retire(); });
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
        while (!stat(SHIM_FLUSH_WAITING) && std::chrono::steady_clock::now() < deadline)
          std::this_thread::yield();
        CHECK(stat(SHIM_FLUSH_WAITING) == 1);
        CHECK(notify(get32(endpoint.data() + 28), 1) == 0);
        blockFlush(0);
        CHECK(!retirement.get()); // New notification races the retirement worker.
        CHECK(stat(SHIM_LIVE_OBJECTS) == live);
        CHECK(provider->retire());
      } else if (scenario == 4) {
        const auto waits = stat(SHIM_WAIT_CALLS);
        fault(SHIM_RETIRE_WAIT_INTERRUPTED, 1);
        CHECK(provider->retire()); // An empty first FD must never call the SDK wait.
        CHECK(stat(SHIM_WAIT_CALLS) == waits);
        CHECK(pool->snapshotStats().retireWaitInterrupted == baseline.retireWaitInterrupted);
        CHECK(pool->snapshotStats().retireNotifyFdEmpty == baseline.retireNotifyFdEmpty + 1);
        fault(0, 0);
      } else {
        // Bonding may return one event even though the caller requested 16.
        // A short positive batch must not force another service sleep, but
        // a large backlog must also not monopolize the retirement worker.
        notificationLimit(1);
        CHECK(notify(get32(endpoint.data() + 28), 35) == 0);
        const auto waits = stat(SHIM_WAIT_CALLS), acks = stat(SHIM_ACKED_EVENTS);
        const auto polls = stat(SHIM_POLL_CALLS), flushes = stat(SHIM_FLUSH_CALLS);
        for (unsigned attempt = 1; attempt <= 2; ++attempt) {
          CHECK(!provider->retire());
          CHECK(provider->retirementRetryReady());
          CHECK(stat(SHIM_WAIT_CALLS) == waits + 16 * attempt);
          CHECK(stat(SHIM_ACKED_EVENTS) == acks + 16 * attempt);
          CHECK(stat(SHIM_POLL_CALLS) == polls + attempt);
          CHECK(stat(SHIM_FLUSH_CALLS) == flushes + attempt);
          CHECK(stat(SHIM_LIVE_OBJECTS) == live);
        }
        CHECK(provider->retire());
        CHECK(stat(SHIM_WAIT_CALLS) == waits + 35);
        CHECK(stat(SHIM_ACKED_EVENTS) == acks + 35);
        CHECK(pool->snapshotStats().retireWaitEvents == baseline.retireWaitEvents + 35);
        CHECK(pool->snapshotStats().retireNotifyFdReady == baseline.retireNotifyFdReady + 2);
        CHECK(pool->snapshotStats().retireNotifyFdEmpty == baseline.retireNotifyFdEmpty + 1);
        notificationLimit(0);
      }
      CHECK(pool->snapshotStats().retireCompletions == ++completed);
    }
    // Gauges count providers; retries do not inflate their population.
    auto first = makeNativeProvider(native, pool);
    auto second = makeNativeProvider(native, pool);
    CHECK(first->preparePool(memory->region(0), config.connection));
    CHECK(second->preparePool(memory->region(1), config.connection));
    const auto endpoint = first->endpoint();
    (void)second->endpoint();
    if (mode != TransferMode::Send) {
      CHECK(!first->retire() && !first->retire() && !second->retire());
      CHECK(pool->snapshotStats().retirePending[size_t(Stage::PeerQuiescence)] == 2);
    }
    first->peerQuiesced();
    CHECK(notify(get32(endpoint.data() + 28), 257) == 0);
    CHECK(!first->retire());
    CHECK(pool->snapshotStats().retirePending[size_t(Stage::PeerQuiescence)] ==
        (mode == TransferMode::Send ? 0 : 1));
    CHECK(pool->snapshotStats().retirePending[size_t(Stage::NotificationEmpty)] == 1);
    // Other providers can retire while the first still has queued records.
    second->peerQuiesced(); CHECK(second->retire());
    CHECK(pool->snapshotStats().retirePending[size_t(Stage::NotificationEmpty)] == 1);
    CHECK(first->retire());
    const auto after = pool->snapshotStats();
    CHECK(after.retireCompletions == completed + 2);
    CHECK(std::accumulate(after.retirePending.begin(), after.retirePending.end(), 0ULL) == 0);
    first.reset(); second.reset(); pool.reset();
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
  std::cout << "native retirement diagnostics: 3 modes, 12 injected blockers twice, "
               "notification/CQ progress, post-flush arrival, invalid FD, peer proof, "
               "one-event SDK batches, bounded backlog drain, other-provider progress, "
               "stage transitions and retry recovery passed\n";
}
void checkProcessPoolAbi(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto expect = symbol<decltype(&urmalab_shim_expect)>(library, "urmalab_shim_expect");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto emit = symbol<decltype(&urmalab_shim_emit_async)>(library, "urmalab_shim_emit_async");
  auto failImport = symbol<decltype(&urmalab_shim_fail_import)>(library, "urmalab_shim_fail_import");
  auto blockImport = symbol<decltype(&urmalab_shim_block_import)>(library, "urmalab_shim_block_import");
  auto waitAsync = symbol<decltype(&urmalab_shim_unimport_wait_async)>(library, "urmalab_shim_unimport_wait_async");
  auto failUnimport = symbol<decltype(&urmalab_shim_fail_unimport)>(library, "urmalab_shim_fail_unimport");
  auto failRegister = symbol<decltype(&urmalab_shim_fail_register)>(library, "urmalab_shim_fail_register");
  auto failAsyncGet = symbol<decltype(&urmalab_shim_fail_async_get)>(library, "urmalab_shim_fail_async_get");
  NativeConfig native;
  native.library = path; native.device = "urmalab-test-only";
  native.tpType = 1; native.bonding = "standalone-iodie";
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    reset();
    PoolConfig config;
    config.connection = Config{4, 2, 8192, 4};
    config.connection.transferMode = mode;
    config.txSlots = 12; config.receiveWindows = 3;
    auto memory = std::make_shared<ProcessMemoryPool>(config);
    auto pool = std::make_shared<NativeProcessPool>(native, memory, 2);
    // The caller must explicitly pay setup cost before admitting connections.
    auto unprepared = makeNativeProvider(native, pool);
    CHECK(!unprepared->preparePool(memory->region(0), config.connection));
    CHECK(unprepared->retire());
    unprepared.reset();
    pool->prewarm(); pool->prewarm();
    CHECK(stat(SHIM_CONTEXT_CREATE_CALLS) == 1);
    CHECK(stat(SHIM_CONTEXT_OPTION_CALLS) == 1);
    const uint64_t registrations = mode == TransferMode::Send ? 1 : 2;
    CHECK(stat(SHIM_REGISTER_CALLS) == registrations);
    CHECK(pool->snapshotStats().registrations == registrations);
    std::array<std::unique_ptr<Provider>, 3> providers;
    std::array<Endpoint, 3> endpoints;
    std::array<uint32_t, 3> windows;
    for (size_t i = 0; i < providers.size(); ++i) {
      windows[i] = memory->acquireWindow();
      CHECK(windows[i] != ProcessMemoryPool::invalid);
      providers[i] = makeNativeProvider(native, pool);
      CHECK(providers[i]->preparePool(memory->region(windows[i]), config.connection));
      endpoints[i] = providers[i]->endpoint();
      CHECK(get32(endpoints[i].data() + 4) == 3);
      CHECK(get64(endpoints[i].data() + 132) == memory->region().poolEpoch);
      if (mode == TransferMode::WriteImm)
        CHECK(get64(endpoints[i].data() + 140) == memory->region(windows[i]).receiveWindowOffset);
    }
    CHECK(providers[0]->connect(endpoints[1]));
    CHECK(providers[1]->connect(endpoints[0]));
    CHECK(providers[2]->connect(endpoints[1]));
    CHECK(pool->snapshotStats().connectionsActive == 3);
    CHECK(stat(SHIM_CONTEXT_CREATE_CALLS) == 1 && stat(SHIM_REGISTER_CALLS) == registrations);
    if (mode != TransferMode::Send) {
      auto counters = pool->snapshotStats();
      CHECK(stat(SHIM_IMPORT_SEG_CALLS) == 1);
      CHECK(counters.importCalls == 1 && counters.importSuccesses == 1);
      CHECK(counters.importMisses == 1 && counters.importHits == 2);
      CHECK(counters.importedEntries == 1 && counters.importedActiveRefs == 3);
    }
    WorkRequest request{};
    request.id = 1; request.count = 1; request.signaled = true;
    request.kind = mode == TransferMode::Send ? WorkKind::Send :
        mode == TransferMode::WriteImm ? WorkKind::WriteImm : WorkKind::Read;
    // Global TX index 9 is outside the per-connection quota of four slots.
    // READ offsets therefore cannot be reconstructed from local slot numbers.
    request.spans[0] = {memory->txSlot(9) + kWireHeader, 64};
    request.remoteOffset = mode == TransferMode::Read ? 9 * memory->txStride() + kWireHeader : 0;
    const auto opcode = mode == TransferMode::Send ? URMA_OPC_SEND :
        mode == TransferMode::WriteImm ? URMA_OPC_WRITE_IMM : URMA_OPC_READ;
    expect(opcode, 1, 1, mode == TransferMode::Read);
    CHECK(providers[0]->postBatch(&request, 1) == PostResult::Accepted);
    if (mode != TransferMode::Send) {
      CHECK(stat(SHIM_LAST_REMOTE_ADDR) == get64(endpoints[1].data() + 96) +
          get64(endpoints[1].data() + 140) + request.remoteOffset);
      const uint64_t postCalls = stat(SHIM_POST_CALLS);
      request.remoteOffset = mode == TransferMode::WriteImm ?
          get64(endpoints[1].data() + 148) : get64(endpoints[1].data() + 104);
      CHECK(providers[0]->postBatch(&request, 1) == PostResult::Uncertain);
      CHECK(stat(SHIM_POST_CALLS) == postCalls); // Checked before native submission.
      CHECK(!providers[0]->retire());
      CHECK(pool->snapshotStats().importedActiveRefs == 3);
    }
    for (size_t i = 0; i < providers.size(); ++i) {
      providers[i]->peerQuiesced();
      CHECK(providers[i]->retire());
      providers[i].reset();
      memory->releaseWindow(windows[i]);
    }
    CHECK(pool->snapshotStats().connectionsActive == 0);
    CHECK(pool->snapshotStats().importedActiveRefs == 0);
    CHECK(stat(SHIM_UNREGISTER_CALLS) == 0 && stat(SHIM_UNIMPORT_SEG_CALLS) == 0);
    // Repeated short connections retain registrations and reuse idle imports.
    for (unsigned i = 0; i < 25; ++i) {
      auto window = memory->acquireWindow();
      auto provider = makeNativeProvider(native, pool);
      CHECK(provider->preparePool(memory->region(window), config.connection));
      CHECK(provider->connect(provider->endpoint()));
      provider->peerQuiesced(); CHECK(provider->retire());
      memory->releaseWindow(window);
    }
    CHECK(stat(SHIM_CONTEXT_CREATE_CALLS) == 1 && stat(SHIM_REGISTER_CALLS) == registrations);
    CHECK(stat(SHIM_IMPORT_SEG_CALLS) == (mode == TransferMode::Send ? 0 : 1));
    // A shared context has one SDK async consumer. Queue errors affect only
    // their owner; context errors poison the pool and wake every connection.
    for (size_t i = 0; i < 2; ++i) {
      windows[i] = memory->acquireWindow();
      providers[i] = makeNativeProvider(native, pool);
      CHECK(providers[i]->preparePool(memory->region(windows[i]), config.connection));
      endpoints[i] = providers[i]->endpoint();
      CHECK(providers[i]->connect(endpoints[i]));
    }
    CHECK(providers[0]->asyncFd() != providers[1]->asyncFd());
    CHECK(emit(URMA_EVENT_JETTY_ERR, get32(endpoints[0].data() + 28)) == 0);
    pollfd ready{providers[0]->asyncFd(), POLLIN, 0};
    CHECK(::poll(&ready, 1, 1000) == 1 && (ready.revents & POLLIN));
    CHECK(!providers[0]->consumeAsyncEvents());
    CHECK(providers[1]->consumeAsyncEvents());
    CHECK(!pool->snapshotStats().failed);
    CHECK(emit(URMA_EVENT_DEV_FATAL, get32(endpoints[1].data() + 28)) == 0);
    ready = {providers[1]->asyncFd(), POLLIN, 0};
    CHECK(::poll(&ready, 1, 1000) == 1 && (ready.revents & POLLIN));
    CHECK(!providers[1]->consumeAsyncEvents());
    CHECK(pool->snapshotStats().failed);
    // The owner can wake just before the worker has acknowledged the event.
    for (unsigned spin = 0; stat(SHIM_ASYNC_ACK_CALLS) != 2 && spin < 10000; ++spin)
      std::this_thread::yield();
    CHECK(stat(SHIM_ASYNC_GET_CALLS) == 2 && stat(SHIM_ASYNC_ACK_CALLS) == 2);
    auto refused = makeNativeProvider(native, pool);
    CHECK(!refused->preparePool(memory->region(2), config.connection));
    CHECK(refused->retire()); refused.reset();
    for (size_t i = 0; i < 2; ++i) {
      providers[i]->peerQuiesced(); CHECK(providers[i]->retire());
      providers[i].reset(); memory->releaseWindow(windows[i]);
    }
    pool.reset();
    CHECK(stat(SHIM_CONTEXT_DELETE_CALLS) == 1);
    CHECK(stat(SHIM_UNREGISTER_CALLS) == registrations);
    CHECK(stat(SHIM_UNIMPORT_SEG_CALLS) == stat(SHIM_IMPORT_SEG_CALLS));
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
  // Cache admission, exact epoch identity, eviction, and SDK import failure.
  reset();
  PoolConfig config;
  config.connection = Config{4, 2, 8192, 4};
  config.connection.transferMode = TransferMode::WriteImm;
  config.txSlots = 12; config.receiveWindows = 3;
  auto memory = std::make_shared<ProcessMemoryPool>(config);
  auto pool = std::make_shared<NativeProcessPool>(native, memory, 1);
  pool->prewarm();
  auto first = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  auto endpoint = first->endpoint();
  CHECK(first->connect(endpoint));
  auto otherEpoch = endpoint;
  put64(otherEpoch.data() + 132, get64(endpoint.data() + 132) ^ 1);
  if (!get64(otherEpoch.data() + 132)) put64(otherEpoch.data() + 132, 2);
  auto second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  CHECK(!second->connect(otherEpoch)); // One entry, still in use.
  CHECK(pool->snapshotStats().importFailures == 1);
  CHECK(stat(SHIM_IMPORT_SEG_CALLS) == 1);
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  first->peerQuiesced(); CHECK(first->retire()); first.reset();
  second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  CHECK(second->connect(otherEpoch)); // Idle entry can now be evicted.
  CHECK(stat(SHIM_IMPORT_SEG_CALLS) == 2 && stat(SHIM_UNIMPORT_SEG_CALLS) == 1);
  CHECK(pool->snapshotStats().importEvictions == 1);
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  failImport(1);
  second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  CHECK(!second->connect(endpoint));
  CHECK(pool->snapshotStats().importCalls == 3);
  CHECK(pool->snapshotStats().importSuccesses == 2);
  CHECK(pool->snapshotStats().importedEntries == 0);
  CHECK(second->retire()); second.reset();
  failImport(0);
  second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  CHECK(second->connect(endpoint));
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  CHECK(pool->snapshotStats().importCalls == 4);
  CHECK(pool->snapshotStats().importSuccesses == 3);
  pool.reset();
  CHECK(stat(SHIM_UNIMPORT_SEG_CALLS) == 3);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // A slow cold miss cannot serialize an unrelated warm cache hit. Also
  // exercise SDK eviction waiting for an async ACK: its owner uses a separate
  // membership mutex, so the SDK and dispatcher can both make progress.
  reset();
  pool = std::make_shared<NativeProcessPool>(native, memory, 2);
  pool->prewarm();
  first = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  endpoint = first->endpoint(); CHECK(first->connect(endpoint));
  otherEpoch = endpoint;
  put64(otherEpoch.data() + 132, get64(endpoint.data() + 132) + 1);
  second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  blockImport(1);
  auto miss = std::async(std::launch::async, [&] { return second->connect(otherEpoch); });
  auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while (!stat(SHIM_IMPORT_WAITING) && std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  CHECK(stat(SHIM_IMPORT_WAITING));
  auto third = makeNativeProvider(native, pool);
  CHECK(third->preparePool(memory->region(2), config.connection));
  auto hit = std::async(std::launch::async, [&] { return third->connect(endpoint); });
  auto hitStatus = hit.wait_for(std::chrono::milliseconds(200));
  blockImport(0);
  CHECK(hitStatus == std::future_status::ready);
  CHECK(hit.get() && miss.get());
  first->peerQuiesced(); CHECK(first->retire()); first.reset();
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  third->peerQuiesced(); CHECK(third->retire()); third.reset();
  // Both cache entries are idle. A third epoch must evict one of them.
  second = makeNativeProvider(native, pool);
  CHECK(second->preparePool(memory->region(1), config.connection));
  auto ownEndpoint = second->endpoint();
  waitAsync(get32(ownEndpoint.data() + 28));
  put64(otherEpoch.data() + 132, get64(endpoint.data() + 132) + 2);
  CHECK(!second->connect(otherEpoch)); // The injected queue fault is observed.
  CHECK(stat(SHIM_ASYNC_ACK_CALLS) == 1 && stat(SHIM_VIOLATIONS) == 0);
  CHECK(!pool->snapshotStats().failed); // A queue error is connection-local.
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  pool.reset();
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // Concurrent misses for one descriptor issue only one SDK import.
  reset();
  pool = std::make_shared<NativeProcessPool>(native, memory, 2);
  pool->prewarm();
  first = makeNativeProvider(native, pool);
  second = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  CHECK(second->preparePool(memory->region(1), config.connection));
  endpoint = first->endpoint();
  blockImport(1);
  auto firstMiss = std::async(std::launch::async, [&] { return first->connect(endpoint); });
  deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while (!stat(SHIM_IMPORT_WAITING) && std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  CHECK(stat(SHIM_IMPORT_WAITING));
  auto sameMiss = std::async(std::launch::async, [&] { return second->connect(endpoint); });
  blockImport(0);
  CHECK(firstMiss.get() && sameMiss.get());
  CHECK(stat(SHIM_IMPORT_SEG_CALLS) == 1 && pool->snapshotStats().importHits == 1);
  first->peerQuiesced(); CHECK(first->retire()); first.reset();
  second->peerQuiesced(); CHECK(second->retire()); second.reset();
  pool.reset();
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // Partial prewarm retains the successful registration until cleanup, does
  // not admit a connection, and does not silently retry with a private pool.
  reset();
  failRegister(2);
  pool = std::make_shared<NativeProcessPool>(native, memory, 2);
  bool threw = false;
  try { pool->prewarm(); } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw && pool->snapshotStats().failed);
  CHECK(pool->snapshotStats().registrations == 1);
  first = makeNativeProvider(native, pool);
  CHECK(!first->preparePool(memory->region(0), config.connection));
  CHECK(first->retire()); first.reset();
  threw = false;
  try { pool->prewarm(); } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw && stat(SHIM_REGISTER_CALLS) == 2);
  pool.reset();
  CHECK(stat(SHIM_UNREGISTER_CALLS) == 1);
  CHECK(stat(SHIM_CONTEXT_CREATE_CALLS) == 1 && stat(SHIM_CONTEXT_DELETE_CALLS) == 1);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // Failed unimport consumes its bounded cache entry until pool shutdown.
  reset();
  pool = std::make_shared<NativeProcessPool>(native, memory, 1);
  pool->prewarm();
  first = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  endpoint = first->endpoint(); CHECK(first->connect(endpoint));
  first->peerQuiesced(); CHECK(first->retire()); first.reset();
  otherEpoch = endpoint;
  put64(otherEpoch.data() + 132, get64(endpoint.data() + 132) + 1);
  failUnimport(1);
  for (unsigned attempt = 0; attempt < 2; ++attempt) {
    second = makeNativeProvider(native, pool);
    CHECK(second->preparePool(memory->region(1), config.connection));
    CHECK(!second->connect(otherEpoch));
    CHECK(second->retire()); second.reset();
  }
  CHECK(stat(SHIM_UNIMPORT_SEG_CALLS) == 1 && stat(SHIM_IMPORT_SEG_CALLS) == 1);
  CHECK(pool->snapshotStats().importFailures == 2);
  pool.reset(); // Retry cleanup; the one-shot failure is no longer injected.
  CHECK(stat(SHIM_UNIMPORT_SEG_CALLS) == 2);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // Per-connection quota is an upper bound; it may exceed global TX capacity.
  reset();
  config.connection.transferMode = TransferMode::Read;
  config.txSlots = 2;
  memory = std::make_shared<ProcessMemoryPool>(config);
  pool = std::make_shared<NativeProcessPool>(native, memory, 1);
  pool->prewarm();
  first = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  CHECK(first->connect(first->endpoint()));
  first->peerQuiesced(); CHECK(first->retire()); first.reset();
  pool.reset();
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  std::cout << "native process-pool ABI: 3 modes, shared registration/context, window bounds, "
               "25 reconnects/mode, bounded import cache/epoch/eviction/failure, "
               "nonblocking cache hits, async ACK during SDK eviction, "
               "async queue isolation/context broadcast passed (test-only SDK recorder)\n";
  // Final scenario deliberately retains a failed context until process exit.
  // The SDK read fails with an event still unacknowledged; delete_jfr in the
  // deployed SDK may wait for ACK even when non_blocking was requested.
  reset();
  pool = std::make_shared<NativeProcessPool>(native, memory, 1);
  pool->prewarm();
  first = makeNativeProvider(native, pool);
  CHECK(first->preparePool(memory->region(0), config.connection));
  endpoint = first->endpoint(); CHECK(first->connect(endpoint));
  failAsyncGet(1);
  CHECK(emit(URMA_EVENT_JETTY_ERR, get32(endpoint.data() + 28)) == 0);
  pollfd faultFd{first->asyncFd(), POLLIN, 0};
  CHECK(::poll(&faultFd, 1, 1000) == 1);
  CHECK(pool->snapshotStats().failed && pool->snapshotStats().asyncConsumerDead);
  first->peerQuiesced();
  CHECK(!first->retire()); // Known-dead ACK worker forbids SDK deletion.
  CHECK(pool->snapshotStats().retirePending[size_t(NativeRetireStage::AsyncConsumerDead)] == 1);
  CHECK(pool->snapshotStats().retireBlocked[size_t(NativeRetireStage::AsyncConsumerDead)] == 1);
  CHECK(stat(SHIM_JETTY_DELETE_CALLS) == 0 && stat(SHIM_JFR_DELETE_CALLS) == 0);
  CHECK(stat(SHIM_UNREGISTER_CALLS) == 0 && stat(SHIM_ASYNC_ACK_CALLS) == 0);
  first.reset(); pool.reset(); // The bounded global pool registry retains it.
  CHECK(stat(SHIM_CONTEXT_DELETE_CALLS) == 0);
  CHECK(stat(SHIM_VIOLATIONS) == 0);
  std::cout << "async consumer death: unacknowledged SDK objects quarantined; "
               "zero subsequent delete/unregister calls (intentional process-lifetime retention)\n";
}
void checkBulkCapacityDiagnostics(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto limits = symbol<decltype(&urmalab_shim_limits)>(library, "urmalab_shim_limits");
  NativeConfig native;
  native.library = path; native.device = "urmalab-test-only";
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    reset();
    // Fail before context creation or poolConfig_ assignment, including the
    // WRITE_IMM wire header above a power-of-two advertised write capacity.
    limits(65536, 262143, 262144);
    Config config{2, 2, 262144, 2}; config.transferMode = mode;
    auto checkDiagnostic = [mode](const std::string& message) {
      const auto diagnostic = message + " ";
      CHECK(diagnostic.find(" slot_bytes=262144 ") != std::string::npos);
      CHECK(diagnostic.find(" advertised_max_read=262143 ") != std::string::npos);
      CHECK(diagnostic.find(" advertised_max_write=262144 ") != std::string::npos);
      if (mode == TransferMode::WriteImm) {
        CHECK(diagnostic.find(" transfer_mode=1 ") != std::string::npos);
        CHECK(diagnostic.find(" required_read_bytes=0 ") != std::string::npos);
        CHECK(diagnostic.find(" required_write_bytes=262168 ") != std::string::npos);
      } else {
        CHECK(diagnostic.find(" transfer_mode=2 ") != std::string::npos);
        CHECK(diagnostic.find(" required_read_bytes=262144 ") != std::string::npos);
        CHECK(diagnostic.find(" required_write_bytes=0 ") != std::string::npos);
      }
    };
    Core core(config, makeNativeProvider(native));
    CHECK(core.state() == State::Failed);
    CHECK(core.diagnostic().find("stage=capability_validation ") != std::string::npos);
    checkDiagnostic(core.diagnostic());
    CHECK(core.retire());

    auto memory = std::make_shared<ProcessMemoryPool>(PoolConfig{config, 2, 1});
    auto pool = std::make_shared<NativeProcessPool>(native, memory, 1);
    bool failed = false;
    try {
      pool->prewarm();
    } catch (const std::runtime_error& error) {
      failed = true;
      CHECK(std::string(error.what()).find("native process pool bulk capacity unsupported") == 0);
      checkDiagnostic(error.what());
    }
    CHECK(failed);
    pool.reset();
    CHECK(stat(SHIM_CONTEXT_CREATE_CALLS) == 0);
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
}

void checkRegistrationDiagnostics(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto fail = symbol<decltype(&urmalab_shim_fail_register_errno)>(library, "urmalab_shim_fail_register_errno");
  auto extension = symbol<decltype(&urmalab_shim_register_extension)>(library, "urmalab_shim_register_extension");
  auto cleanup = symbol<decltype(&urmalab_shim_cleanup_errno)>(library, "urmalab_shim_cleanup_errno");
  NativeConfig native;
  native.library = path; native.device = "urmalab-test-only";
  struct Failure { uint32_t call; int error; uint32_t flags, length; };
  const Failure failures[] = {
      {1, ENOMEM, 0, 0}, {2, 0, 0, 0}, {2, ENOMEM, 0, 0},
      {2, 0, 1, 0}, {2, 0, 0, 16}};
  for (bool pooled : {false, true}) {
    for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
      for (const auto& failure : failures) {
        reset();
        const bool ext = failure.flags || failure.length;
        if (ext) extension(failure.call, failure.flags, failure.length);
        else fail(failure.call, failure.error);
        cleanup(ENOTTY);
        Config config{3, 2, 65536, 3}; config.transferMode = mode;
        const uint64_t stride = (config.slotBytes + kWireHeader + 63) & ~uint64_t(63);
        const uint64_t rxOffset = receiveAreaOffset(stride * config.txSlots, mode);
        AlignedArena arena(rxOffset + stride * config.rxSlots +
                           kControlBytes * (config.txSlots + config.rxSlots));
        std::shared_ptr<ProcessMemoryPool> memory;
        std::shared_ptr<NativeProcessPool> pool;
        std::unique_ptr<Provider> provider;
        uint64_t va = reinterpret_cast<uintptr_t>(arena.data());
        uint64_t length = arena.size();
        if (pooled) {
          memory = std::make_shared<ProcessMemoryPool>(PoolConfig{config, 5, 2});
          pool = std::make_shared<NativeProcessPool>(native, memory, 1);
          va = reinterpret_cast<uintptr_t>(memory->region().base);
          length = memory->region().bytes;
        } else {
          provider = makeNativeProvider(native);
        }
        if (failure.call == 2) {
          const bool write = mode == TransferMode::WriteImm;
          va += pooled ? (write ? memory->region().rxOffset : memory->region().txOffset) :
              (write ? rxOffset : 0);
          length = pooled ? (write ? memory->region().rxBytes : memory->region().txBytes) :
              stride * (write ? config.rxSlots : config.txSlots);
        }
        const uint32_t access = failure.call == 1 ? URMA_ACCESS_LOCAL_ONLY :
            mode == TransferMode::WriteImm ? URMA_ACCESS_READ | URMA_ACCESS_WRITE : URMA_ACCESS_READ;
        std::string diagnostic;
        errno = E2BIG; // Must not survive an SDK failure that leaves errno unset.
        if (pooled) {
          try { pool->prewarm(); }
          catch (const std::runtime_error& error) { diagnostic = error.what(); }
          CHECK(pool->snapshotStats().failed);
          const std::string prefix = ext ? "native process pool segment extension unsupported:" :
              failure.call == 1 ? "native process pool register local failed:" :
                                  "native process pool register export failed:";
          CHECK(diagnostic.find(prefix) == 0);
        } else {
          CHECK(!provider->prepare(arena.data(), arena.size(), config));
          errno = EBUSY;
          diagnostic = provider->diagnostic();
          const std::string stage = ext ? "exported_window_extension_validation" :
              failure.call == 1 ? "register_seg" : "register_exported_window";
          CHECK(diagnostic.find("stage=" + stage + " ") != std::string::npos);
        }
        CHECK(diagnostic.find("requested_va=" + std::to_string(va) + " ") != std::string::npos);
        CHECK(diagnostic.find("requested_len=" + std::to_string(length) + " ") != std::string::npos);
        CHECK(diagnostic.find("requested_access=" + std::to_string(access) + " ") != std::string::npos);
        CHECK(diagnostic.find("token") == std::string::npos);
        if (ext) {
          CHECK(diagnostic.find("registration_result=unsupported_extension ") != std::string::npos);
          CHECK(diagnostic.find("returned_ext_flags=" + std::to_string(failure.flags) + " ") != std::string::npos);
          CHECK((diagnostic + " ").find("returned_ext_len=" + std::to_string(failure.length) + " ") != std::string::npos);
          CHECK(diagnostic.find("sdk_errno") == std::string::npos);
        } else {
          CHECK(diagnostic.find("registration_result=nullptr ") != std::string::npos);
          CHECK(diagnostic.find("sdk_errno=" + std::to_string(failure.error) + " ") != std::string::npos);
          CHECK(diagnostic.find(failure.error ? "sdk_errno_status=set" : "sdk_errno_status=not_set") != std::string::npos);
        }
        if (pooled) {
          pool.reset();
        } else {
          CHECK(provider->retire());
          CHECK(errno == ENOTTY);
          CHECK(provider->diagnostic() == diagnostic);
          provider.reset();
        }
        CHECK(stat(SHIM_UNREGISTER_CALLS) == (failure.call - 1 + uint32_t(ext)));
        CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
      }
    }
  }
}

void checkRegistrationAlignment(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  NativeConfig native;
  native.library = path; native.device = "urmalab-test-only";
  Config config{32, 32, 262144, 32}; config.transferMode = TransferMode::WriteImm;
  const uint64_t stride = 262208;
  CHECK(stride * config.txSlots % 4096 == 2048); // The failing hardware layout.
  reset();
  {
    auto provider = makeNativeProvider(native);
    auto* owned = provider.get();
    Core core(config, std::move(provider));
    CHECK(core.state() == State::Prepared);
    const auto endpoint = core.endpoint();
    CHECK(get64(endpoint.data() + 96) % 4096 == 0);
    CHECK(get64(endpoint.data() + 104) == stride * config.rxSlots);
    CHECK(get64(endpoint.data() + 120) == stride);
    CHECK(get64(endpoint.data() + 140) == 0);
    CHECK(get64(endpoint.data() + 148) == stride * config.rxSlots);
    CHECK(core.reservedBytes() == stride * (config.txSlots + config.rxSlots) +
        2048 + kControlBytes * (config.txSlots + config.rxSlots));
    owned->peerQuiesced(); CHECK(core.retire());
  }
  CHECK(stat(SHIM_REGISTER_CALLS) == 2 && stat(SHIM_UNREGISTER_CALLS) == 2);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  reset();
  {
    auto memory = std::make_shared<ProcessMemoryPool>(PoolConfig{config, 32, 2});
    auto pool = std::make_shared<NativeProcessPool>(native, memory, 1);
    pool->prewarm();
    const auto region = memory->region();
    CHECK(region.rxOffset == stride * 32 + 2048);
    CHECK(region.txBytes == stride * 32);
    CHECK(region.rxBytes == stride * config.rxSlots * 2);
    auto provider = makeNativeProvider(native, pool);
    CHECK(provider->preparePool(memory->region(1), config));
    const auto endpoint = provider->endpoint();
    CHECK(get64(endpoint.data() + 96) == reinterpret_cast<uintptr_t>(region.base) + region.rxOffset);
    CHECK(get64(endpoint.data() + 96) % 4096 == 0);
    CHECK(get64(endpoint.data() + 104) == region.rxBytes);
    CHECK(get64(endpoint.data() + 120) == stride);
    CHECK(get64(endpoint.data() + 140) == stride * config.rxSlots);
    CHECK(get64(endpoint.data() + 148) == stride * config.rxSlots);
    provider->peerQuiesced(); CHECK(provider->retire());
  }
  CHECK(stat(SHIM_REGISTER_CALLS) == 2 && stat(SHIM_UNREGISTER_CALLS) == 2);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  // Prove the shim rejects a misaligned remote range, while accepting its
  // containing local-only segment; no device or DMA is simulated.
  reset();
  config = Config{2, 2, 4096, 2}; config.transferMode = TransferMode::Read;
  AlignedArena arena(65536);
  auto provider = makeNativeProvider(native);
  CHECK(!provider->prepare(arena.data() + 1, arena.size() - 1, config));
  CHECK(provider->diagnostic().find("stage=register_exported_window ") != std::string::npos);
  CHECK(provider->diagnostic().find("sdk_errno=" + std::to_string(EINVAL) + " ") != std::string::npos);
  CHECK(provider->retire());
  CHECK(stat(SHIM_REGISTER_CALLS) == 2 && stat(SHIM_UNREGISTER_CALLS) == 1);
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
}

void checkGatherSgeContract(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto sgeLimits = symbol<decltype(&urmalab_shim_sge_limits)>(library, "urmalab_shim_sge_limits");
  auto failAfter = symbol<decltype(&urmalab_shim_fail_after)>(library, "urmalab_shim_fail_after");
  NativeConfig native;
  native.library = path;
  native.device = "urmalab-test-only";
  native.tpType = 1;
  Config config{8, 8, 128, 8};
  config.sendGatherParts = 12;
  AlignedArena arena(65536);
  for (unsigned failure = 0; failure < 2; ++failure) {
    reset();
    sgeLimits(failure == 0 ? 12 : 13, 12);
    auto provider = makeNativeProvider(native);
    CHECK(!provider->prepare(arena.data(), arena.size(), config));
    CHECK(stat(SHIM_JETTY_CREATE_CALLS) == (failure == 0 ? 0 : 1));
    CHECK(provider->retire());
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
  reset();
  sgeLimits(13, 13); // JFR stays 1; no coupling to the perftest RX-SGE option.
  auto provider = makeNativeProvider(native);
  CHECK(provider->prepare(arena.data(), arena.size(), config));
  CHECK(provider->connect(provider->endpoint()));
  CHECK(stat(SHIM_LAST_JFS_MAX_SGE) == 13);
  WorkRequest requests[2];
  for (size_t i = 0; i < 2; ++i) {
    requests[i].id = i + 1;
    requests[i].count = 13;
    requests[i].spans[0] = {arena.data() + i * 2048, kWireHeader};
    for (size_t j = 1; j < 13; ++j)
      requests[i].spans[j] = {arena.data() + i * 2048 + j * 64, 8};
  }
  CHECK(provider->postBatch(requests, 2) == PostResult::Accepted);
  CHECK(stat(SHIM_LAST_BATCH) == 2 && stat(SHIM_LAST_SRC_COUNT) == 13);
  failAfter(1);
  CHECK(provider->postBatch(requests, 2) == PostResult::Uncertain);
  failAfter(-1);
  // A bad source must be rejected before another native submission.
  const auto calls = stat(SHIM_POST_CALLS);
  requests[0].spans[12] = {arena.data() + arena.size() - 1, 8};
  CHECK(provider->postBatch(requests, 1) == PostResult::Uncertain);
  CHECK(stat(SHIM_POST_CALLS) == calls);
  CHECK(provider->retire());
  CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
}
void checkDescriptorInitialization(const char* path, void* library) {
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto sgeLimits = symbol<decltype(&urmalab_shim_sge_limits)>(library, "urmalab_shim_sge_limits");
  auto failAfter = symbol<decltype(&urmalab_shim_fail_after)>(library, "urmalab_shim_fail_after");
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    reset();
    sgeLimits(13, 13);
    NativeConfig native;
    native.library = path; native.device = "urmalab-test-only";
    Config config{32, 32, 128, 32};
    config.transferMode = mode;
    if (mode == TransferMode::Send) config.sendGatherParts = 12;
    AlignedArena arena(65536);
    auto provider = makeNativeProvider(native);
    CHECK(provider->prepare(arena.data(), arena.size(), config));
    CHECK(provider->connect(provider->endpoint()));
    WorkRequest requests[kPostBatch];
    ReceiveRequest receives[kPostBatch];
    // Reuse the same stack call sites with large/small lists, alternating
    // SEND control and bulk data, all completion-flag combinations, and both
    // minimal and maximum SEND SGE counts. The shim checks unused WR fields.
    unsigned round = 0;
    for (size_t count : {size_t(32), size_t(1), size_t(7), size_t(2), size_t(32), size_t(1)}) {
      uint32_t signals = 0;
      for (size_t i = 0; i < count; ++i) {
        auto& request = requests[i];
        request.id = 1000 + round * kPostBatch + i;
        request.signaled = (i + round) % 3 == 0 || i + 1 == count;
        if (request.signaled) signals |= uint32_t{1} << i;
        request.kind = round % 2 == 0 || mode == TransferMode::Send ? WorkKind::Send :
            mode == TransferMode::Read ? WorkKind::Read : WorkKind::WriteImm;
        request.count = mode == TransferMode::Send ? ((i + round) % 2 ? 1 : 13) :
            (request.kind == WorkKind::Read ? 1 : 2);
        request.remoteOffset = i * 64;
        request.immediate = uint64_t{0xa5a5} << 32 | i;
        for (size_t j = 0; j < request.count; ++j)
          request.spans[j] = {arena.data() + i * 256 + j * 8, 8};
        receives[i] = {request.id, arena.data() + i * 256, 64};
      }
      CHECK(provider->postBatch(requests, count) == PostResult::Accepted);
      CHECK(stat(SHIM_LAST_BATCH) == count && stat(SHIM_LAST_SIGNAL_MASK) == signals);
      const auto receiveCount = stat(SHIM_RECEIVE_WRS);
      CHECK(provider->receiveBatch(receives, count) == PostResult::Accepted);
      CHECK(stat(SHIM_RECEIVE_WRS) == receiveCount + count);
      // A failed prefix must stay uncertain; it must not contaminate the
      // next descriptor list or trigger an implicit retry.
      const auto calls = stat(SHIM_POST_CALLS);
      failAfter(int32_t(count - 1));
      CHECK(provider->postBatch(requests, count) == PostResult::Uncertain);
      CHECK(stat(SHIM_POST_CALLS) == calls + 1);
      failAfter(-1);
      ++round;
    }
    provider->peerQuiesced();
    CHECK(provider->retire());
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
}
void checkNativeAbi(const char* path) {
  void* library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
  CHECK(library != nullptr);
  auto reset = symbol<decltype(&urmalab_shim_reset)>(library, "urmalab_shim_reset");
  auto expect = symbol<decltype(&urmalab_shim_expect)>(library, "urmalab_shim_expect");
  auto stat = symbol<decltype(&urmalab_shim_stat)>(library, "urmalab_shim_stat");
  auto failAfter = symbol<decltype(&urmalab_shim_fail_after)>(library, "urmalab_shim_fail_after");
  auto failModeration = symbol<decltype(&urmalab_shim_fail_moderation)>(library, "urmalab_shim_fail_moderation");
  auto limits = symbol<decltype(&urmalab_shim_limits)>(library, "urmalab_shim_limits");
  auto notify = symbol<decltype(&urmalab_shim_notify)>(library, "urmalab_shim_notify");
  auto nullNotification = symbol<decltype(&urmalab_shim_null_notification)>(library, "urmalab_shim_null_notification");
  auto completion = symbol<decltype(&urmalab_shim_completion)>(library, "urmalab_shim_completion");
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    reset();
    Config config{8, 8, 4 * 1024 * 1024, 8}; config.transferMode = mode;
    const size_t txStride = (config.slotBytes + kWireHeader + 63) & ~size_t(63);
    const size_t rxStride = mode == TransferMode::Send ? 4096 : txStride;
    const size_t bytes = receiveAreaOffset(txStride * config.txSlots, mode) + rxStride * config.rxSlots +
        kControlBytes * (config.txSlots + config.rxSlots);
    AlignedArena arena(bytes);
    NativeConfig native;
    native.library = path; native.device = "urmalab-test-only"; native.tpType = 1;
    native.bonding = "standalone-iodie";
    native.cqModerationCount = 8; native.cqModerationPeriodUs = 16;
    auto provider = makeNativeProvider(native);
    CHECK(provider->prepare(arena.data(), arena.size(), config));
    CHECK(provider->connect(provider->endpoint()));
    CHECK(stat(SHIM_REGISTER_CALLS) == (mode == TransferMode::Send ? 1 : 2));
    CHECK(stat(SHIM_IMPORT_SEG_CALLS) == (mode == TransferMode::Send ? 0 : 1));
    CHECK(stat(SHIM_MODERATION_CALLS) == 1 && stat(SHIM_MODERATION_MASK) == 3);
    CHECK(stat(SHIM_MODERATION_COUNT) == 8 && stat(SHIM_MODERATION_PERIOD_US) == 16);
    CHECK(stat(SHIM_CONTEXT_OPTION_CALLS) == 1);
    const auto jettyId = get32(provider->endpoint().data() + 28);
    CHECK(notify(jettyId, 19) == 0);
    const auto waitCalls = stat(SHIM_WAIT_CALLS);
    CHECK(provider->consumeEvents());
    CHECK(stat(SHIM_WAIT_CALLS) == waitCalls + 1);
    CHECK(stat(SHIM_LAST_WAIT_CAPACITY) == kPollBatch);
    CHECK(stat(SHIM_ACK_CALLS) == 1 && stat(SHIM_ACKED_EVENTS) == 16);
    CHECK(provider->consumeEvents());
    CHECK(stat(SHIM_ACK_CALLS) == 2 && stat(SHIM_ACKED_EVENTS) == 19);
    CHECK(provider->consumeEvents());
    CHECK(stat(SHIM_ACK_CALLS) == 2); // Empty wait must not manufacture an ACK.
    // A corrupt SDK batch must fail without passing nullptr to the ACK API
    // or losing the valid notifications surrounding that entry.
    for (uint32_t invalidIndex : {0u, 1u}) {
      const auto acknowledged = stat(SHIM_ACKED_EVENTS);
      CHECK(notify(jettyId, 3) == 0);
      nullNotification(invalidIndex);
      CHECK(!provider->consumeEvents());
      CHECK(stat(SHIM_ACKED_EVENTS) == acknowledged + 2);
    }
    Completion decoded[2];
    completion(91, 23, 1, URMA_CR_OPC_WRITE_WITH_IMM, 173, URMA_CR_SUCCESS);
    CHECK(provider->poll(decoded, 2) == 1);
    CHECK(decoded[0].id == 91 && decoded[0].bytes == 23 && decoded[0].receive &&
          decoded[0].success && decoded[0].kind == WorkKind::WriteImm && decoded[0].immediate == 173);
    completion(92, 31, 1, URMA_CR_OPC_SEND, 0, URMA_CR_SUCCESS);
    CHECK(provider->poll(decoded, 2) == 1);
    CHECK(decoded[0].id == 92 && decoded[0].kind == WorkKind::Send && decoded[0].immediate == 0);
    completion(93, 17, 0, 0, 0, URMA_CR_SUCCESS);
    CHECK(provider->poll(decoded, 2) == 1);
    CHECK(decoded[0].id == 93 && !decoded[0].receive && decoded[0].immediate == 0);
    CHECK(provider->poll(decoded, 2) == 0);
    ReceiveRequest receive[] = {{1, arena.data() + 128, 64}, {2, arena.data() + 192, 64}};
    CHECK(provider->receiveBatch(receive, 2) == PostResult::Accepted);
    CHECK(stat(SHIM_RECEIVE_POST_CALLS) == 1 && stat(SHIM_RECEIVE_WRS) == 2);
    WorkRequest requests[2];
    size_t dataBytes = mode == TransferMode::Send ? 64 : 2 * 1024 * 1024;
    for (size_t i = 0; i < 2; ++i) {
      auto& w = requests[i];
      w.id = 10 + i;
      w.kind = mode == TransferMode::Send ? WorkKind::Send :
          mode == TransferMode::WriteImm ? WorkKind::WriteImm : WorkKind::Read;
      w.signaled = i == 1;
      w.remoteOffset = i * txStride;
      w.immediate = i;
      w.count = mode == TransferMode::Read ? 1 : 2;
      if (mode == TransferMode::Read) w.spans[0] = {arena.data() + 1024, dataBytes};
      else {
        w.spans[0] = {arena.data(), kWireHeader};
        w.spans[1] = {arena.data() + 1024, dataBytes};
      }
    }
    const auto opcode = mode == TransferMode::Send ? URMA_OPC_SEND :
        mode == TransferMode::WriteImm ? URMA_OPC_WRITE_IMM : URMA_OPC_READ;
    expect(opcode, 2, 2, mode == TransferMode::Read);
    CHECK(provider->postBatch(requests, 2) == PostResult::Accepted);
    CHECK(stat(SHIM_LAST_BATCH) == 2 && stat(SHIM_LAST_SIGNAL_MASK) == 2);
    CHECK(stat(SHIM_LAST_FENCE_MASK) == (mode == TransferMode::Read ? 3 : 0));
    CHECK(stat(SHIM_LAST_SRC_COUNT) == (mode == TransferMode::Read ? 1 : 2));
    CHECK(stat(SHIM_LAST_DST_COUNT) == (mode == TransferMode::Send ? 0 : 1));
    CHECK(stat(SHIM_MAX_REMOTE_SGE_BYTES) >= (mode == TransferMode::Send ? 0 : dataBytes));
    const auto calls = stat(SHIM_POST_CALLS);
    failAfter(1);
    CHECK(provider->postBatch(requests, 2) == PostResult::Uncertain);
    CHECK(stat(SHIM_POST_CALLS) == calls + 1); // No retry/replay of partial list.
    failAfter(-1);
    if (mode != TransferMode::Send) {
      CHECK(!provider->retire());
      CHECK(stat(SHIM_UNREGISTER_CALLS) == 0); // Exported window still reachable.
    }
    provider->peerQuiesced();
    CHECK(notify(jettyId, 257) == 0);
    CHECK(!provider->retire()); // No delete while unconsumed SDK events remain.
    CHECK(provider->retire()); // Final FD readiness proves the short batch emptied the channel.
    CHECK(stat(SHIM_UNREGISTER_CALLS) == stat(SHIM_REGISTER_CALLS));
    CHECK(stat(SHIM_UNIMPORT_SEG_CALLS) == stat(SHIM_IMPORT_SEG_CALLS));
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
  // Unsupported requested moderation and bulk operation capacities fail cold.
  for (unsigned failure = 0; failure < 3; ++failure) {
    reset();
    Config config{4, 4, 4096, 4};
    NativeConfig native; native.library = path; native.device = "urmalab-test-only";
    if (failure == 0) {
      native.cqModerationCount = 8; failModeration(1);
    } else {
      config.transferMode = failure == 1 ? TransferMode::WriteImm : TransferMode::Read;
      limits(65536, failure == 2 ? 1024 : 268435456, failure == 1 ? 1024 : 268435456);
    }
    std::array<std::byte, 65536> arena{};
    auto provider = makeNativeProvider(native);
    CHECK(!provider->prepare(arena.data(), arena.size(), config));
    CHECK(provider->retire());
    CHECK(stat(SHIM_LIVE_OBJECTS) == 0 && stat(SHIM_VIOLATIONS) == 0);
  }
  checkBulkCapacityDiagnostics(path, library);
  checkRegistrationDiagnostics(path, library);
  checkRegistrationAlignment(path, library);
  checkRetirementDiagnostics(path, library);
  checkGatherSgeContract(path, library);
  checkDescriptorInitialization(path, library);
  checkProcessPoolAbi(path, library);
  dlclose(library); // Native sharedApi retains its process-scoped library ref.
  std::cout << "native SDK ABI shim: SEND/WRITE_IMM/READ linked batches, selective CQE, "
               "READ fence, remote bounds, moderation, cap limits, partial-post, batched notification ACK, CQ decoding and retirement passed "
               "(injected API records; no device, DMA or network simulation)\n";
}
} // namespace
int main(int argc, char** argv) {
  bool missingLibrary = false, missingSymbol = false;
  unsigned invalidPolicies = 0;
  for (unsigned i = 0; i < 3; ++i) {
    try {
      NativeConfig config;
      // Validation must reject these before attempting to load any library.
      config.library = "/nonexistent/urmalab/liburma.so";
      if (i == 0)
        config.bonding = "implicit";
      else if (i == 1)
        config.bonding = "standalone-iodie"; // Default RTP is incompatible.
      else
        config.device = "bonding_dev_0"; // Missing explicit policy.
      auto ignored = makeNativeProvider(config);
    } catch (const std::invalid_argument&) {
      ++invalidPolicies;
    }
  }
  try {
    NativeConfig config;
    config.library = "/nonexistent/urmalab/liburma.so";
    auto ignored = makeNativeProvider(config);
  } catch (const std::runtime_error& error) {
    missingLibrary =
        std::string(error.what()).find("/nonexistent/urmalab/liburma.so") !=
        std::string::npos;
  }
  try {
    NativeConfig config;
    config.library = "libc.so.6";
    auto ignored = makeNativeProvider(config);
  } catch (const std::runtime_error& error) {
    missingSymbol =
        std::string(error.what()).find("urma_init") != std::string::npos;
  }
  if (!missingLibrary || !missingSymbol || invalidPolicies != 3) {
    std::cerr << "native runtime failure was not explicit\n";
    return 1;
  }
  if (argc == 2) checkNativeAbi(argv[1]);
  std::cout
      << "missing-library, missing-symbol and 3 invalid bonding policies rejected; "
         "no device, no TCP fallback\n";
}
