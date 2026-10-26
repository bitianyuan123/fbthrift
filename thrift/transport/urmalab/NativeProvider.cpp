/* SPDX-License-Identifier: Apache-2.0 */
#include "NativeProvider.h"
#include "MemoryLayout.h"
#include "ProcessMemoryPool.h"
#include <urma_api.h>

#include <dlfcn.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/random.h>
#include <sys/eventfd.h>
#include <unistd.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>

namespace apache::thrift::urmalab {
namespace {
NativeConfig checkedNativeConfig(NativeConfig config) {
  if (config.bonding != "none" && config.bonding != "standalone-iodie")
    throw std::invalid_argument(
        "URMA bonding must be none or standalone-iodie");
  if (config.bonding == "standalone-iodie" && config.tpType != 1)
    throw std::invalid_argument("URMA standalone-iodie requires CTP");
  if (config.bonding == "none" &&
      config.device.find("bonding") != std::string::npos)
    throw std::invalid_argument(
        "URMA bonding device requires explicit standalone-iodie");
  return config;
}
std::string requestedCapacityDiagnostic(const Config& config) {
  const uint64_t readBytes = config.transferMode == TransferMode::Read
      ? config.slotBytes : 0;
  const uint64_t writeBytes = config.transferMode == TransferMode::WriteImm
      ? uint64_t(config.slotBytes) + kWireHeader : 0;
  return " transfer_mode=" + std::to_string(unsigned(config.transferMode)) +
      " slot_bytes=" + std::to_string(config.slotBytes) +
      " send_gather_parts=" + std::to_string(config.sendGatherParts) +
      " required_read_bytes=" + std::to_string(readBytes) +
      " required_write_bytes=" + std::to_string(writeBytes);
}
#define URMA_FUNCTIONS(F)                                                \
  F(init)                                                                \
  F(get_device_by_name)                                                  \
  F(query_device)                                                        \
  F(create_context)                                                      \
  F(delete_context)                                                      \
  F(set_context_opt)                                                     \
  F(import_seg) F(unimport_seg) F(modify_jfc) \
  F(create_jfce)                                                         \
  F(delete_jfce) F(create_jfc) F(delete_jfc) F(create_jfr) F(delete_jfr) \
      F(create_jetty) F(delete_jetty) F(import_jetty) F(unimport_jetty)  \
          F(bind_jetty) F(unbind_jetty) F(modify_jetty) F(flush_jetty)   \
              F(register_seg) F(unregister_seg) F(post_jetty_send_wr)    \
                  F(post_jfr_wr) F(poll_jfc) F(rearm_jfc) F(wait_jfc)    \
                      F(ack_jfc) F(get_async_event) F(ack_async_event)
struct Api {
  void* library{nullptr};
#define DECLARE(name) decltype(&urma_##name) name{};
  URMA_FUNCTIONS(DECLARE)
#undef DECLARE
  explicit Api(const std::string& path) {
    // Process-scoped liburma initialization. Do not uninit under live
    // providers.
    library = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
    if (!library)
      throw std::runtime_error(dlerror());
#define LOAD(name)                                                        \
  name = reinterpret_cast<decltype(name)>(dlsym(library, "urma_" #name)); \
  if (!name) {                                                            \
    dlclose(library);                                                     \
    library = nullptr;                                                    \
    throw std::runtime_error("missing liburma symbol urma_" #name);       \
  }
    URMA_FUNCTIONS(LOAD)
#undef LOAD
    urma_init_attr_t attr{};
    if (init(&attr) != URMA_SUCCESS) {
      dlclose(library);
      library = nullptr;
      throw std::runtime_error("urma_init failed");
    }
  }
  // Intentionally process-scoped: dlclose/uninit cannot race another provider.
};
std::shared_ptr<Api> sharedApi(const std::string& path) {
  static std::mutex mutex;
  static std::string loadedPath;
  static std::shared_ptr<Api> api;
  std::lock_guard<std::mutex> guard(mutex);
  if (api && loadedPath != path)
    throw std::runtime_error("one liburma runtime per process");
  if (!api) {
    api = std::make_shared<Api>(path);
    loadedPath = path;
  }
  return api;
}

struct RegistrationFailure {
  const char* result{nullptr};
  uint64_t requestedVa{0}, requestedLength{0};
  uint32_t requestedAccess{0};
  int sdkErrno{0};
  uint32_t extensionFlags{0}, extensionLength{0};

  std::string diagnostic() const {
    if (!result) return {};
    std::string text = std::string(" registration_result=") + result +
        " requested_va=" + std::to_string(requestedVa) +
        " requested_len=" + std::to_string(requestedLength) +
        " requested_access=" + std::to_string(requestedAccess);
    if (extensionFlags || extensionLength)
      return text + " returned_ext_flags=" + std::to_string(extensionFlags) +
          " returned_ext_len=" + std::to_string(extensionLength);
    return text + " sdk_errno=" + std::to_string(sdkErrno) +
        " sdk_errno_status=" + (sdkErrno ? "set" : "not_set");
  }
};

urma_target_seg_t* registerSegment(
    Api& api, urma_context_t* context, urma_seg_cfg_t& config,
    bool validateExtension, RegistrationFailure& failure) {
  // Snapshot only the requested range/access, never token material. Some SDK
  // failure paths do not set errno; zero it so an unrelated earlier errno is
  // not attributed to registration. Capture immediately, before any cleanup.
  failure = {};
  const uint64_t va = config.va, length = config.len;
  const uint32_t access = config.flag.bs.access;
  errno = 0;
  auto* segment = api.register_seg(context, &config);
  const int savedErrno = errno;
  if (!segment)
    failure = {"nullptr", va, length, access, savedErrno};
  else if (validateExtension &&
           (segment->seg.ext.flag.value || segment->seg.ext.length))
    failure = {"unsupported_extension", va, length, access, 0,
               segment->seg.ext.flag.value, segment->seg.ext.length};
  return segment;
}

// Reserve a bounded process-lifetime quarantine entry before creating driver
// resources. A failed unregister/delete must keep both the mapping and the
// context alive; allocating unlimited replacement pools would defeat bounds.
struct PoolRetirementRegistry {
  std::mutex mutex;
  std::array<void*, 64> pools{};
};
PoolRetirementRegistry& poolRegistry() {
  static auto* registry = new PoolRetirementRegistry;
  return *registry;
}
bool randomBytes(void* data, size_t bytes) {
  ssize_t n;
  do { n = getrandom(data, bytes, 0); } while (n < 0 && errno == EINTR);
  return n >= 0 && size_t(n) == bytes;
}
} // namespace

struct NativeProcessPool::Impl {
  struct Route {
    uint64_t id{0};
    int fd{-1};
    std::atomic<bool> fault{false};
  };
  struct Imported {
    std::array<std::byte, 48> descriptor{};
    uint64_t epoch{0}, refs{0}, lastUsed{0};
    uint32_t access{0};
    urma_target_seg_t* segment{nullptr};
    bool quarantined{false}, busy{false};
  };
  NativeConfig config;
  std::shared_ptr<ProcessMemoryPool> memory;
  MemoryRegion region;
  std::shared_ptr<Api> api;
  urma_device_attr_t attributes{};
  urma_context_t* context{nullptr};
  urma_target_seg_t* local{nullptr};
  urma_target_seg_t* exported{nullptr};
  urma_token_t exportToken{};
  std::vector<Imported> imported;
  std::unique_ptr<Route[]> routes;
  size_t routeCapacity{0}, registryIndex{SIZE_MAX};
  uint64_t nextRoute{1}, clock{0};
  mutable std::mutex mutex, cacheMutex;
  std::mutex setupMutex, coldImportMutex;
  NativePoolSnapshot counters, cacheCounters;
  // Only retirement and diagnostic snapshots touch these counters. No extra
  // lock or atomic operation is added to post/poll/receive processing.
  mutable std::mutex retirementMutex;
  NativePoolSnapshot retirementCounters;
  std::atomic<bool> failed{false}, stop{false};
  std::atomic<bool> asyncConsumerDead{false};
  std::atomic<uint64_t> asyncEvents{0}, asyncFaults{0};
  int wakeFd{-1};
  std::thread asyncThread;
  bool ready{false}, attempted{false};

  Impl(NativeConfig native, std::shared_ptr<ProcessMemoryPool> pool, size_t capacity)
      : config(checkedNativeConfig(std::move(native))), memory(std::move(pool)),
        api(sharedApi(config.library)), imported(capacity) {
    if (!memory || !capacity || capacity > (1U << 20))
      throw std::invalid_argument("invalid native process pool/cache capacity");
    region = memory->region();
    routeCapacity = memory->snapshotStats().receiveWindowCapacity;
    if (!routeCapacity || routeCapacity > (1U << 20))
      throw std::invalid_argument("invalid native process pool window capacity");
    routes = std::make_unique<Route[]>(routeCapacity);
    auto& registry = poolRegistry();
    std::lock_guard guard(registry.mutex);
    for (size_t i = 0; i < registry.pools.size(); ++i)
      if (!registry.pools[i]) {
        registry.pools[i] = this;
        registryIndex = i;
        break;
      }
    if (registryIndex == SIZE_MAX)
      throw std::runtime_error("native process pool retirement capacity exhausted");
  }
  static void dispose(Impl* value) noexcept {
    if (!value->shutdown()) {
      value->failed.store(true, std::memory_order_release);
      // poolRegistry retains this object, including MemoryRegion.owner.
      return;
    }
    auto& registry = poolRegistry();
    {
      std::lock_guard guard(registry.mutex);
      registry.pools[value->registryIndex] = nullptr;
    }
    delete value;
  }
  bool matches(const NativeConfig& c) const {
    return config.library == c.library && config.device == c.device &&
        config.eidIndex == c.eidIndex && config.tpType == c.tpType &&
        config.bonding == c.bonding;
  }
  void prewarm() {
    std::lock_guard setupGuard(setupMutex);
    if (ready && !failed.load(std::memory_order_acquire)) return;
    if (attempted) throw std::runtime_error("native process pool is failed");
    attempted = true;
    try {
      auto* device = config.device.empty() ? nullptr :
          api->get_device_by_name(config.device.data());
      if (!device || api->query_device(device, &attributes) != URMA_SUCCESS)
        throw std::runtime_error("native process pool device query failed");
      const auto& c = memory->connectionConfig();
      const auto& caps = attributes.dev_cap;
      if ((c.transferMode == TransferMode::WriteImm &&
           caps.max_write_size < uint64_t(c.slotBytes) + kWireHeader) ||
          (c.transferMode == TransferMode::Read && caps.max_read_size < c.slotBytes))
        throw std::runtime_error(
            "native process pool bulk capacity unsupported:" +
            requestedCapacityDiagnostic(c) +
            " advertised_max_read=" + std::to_string(caps.max_read_size) +
            " advertised_max_write=" + std::to_string(caps.max_write_size));
      context = api->create_context(device, config.eidIndex);
      if (!context) throw std::runtime_error("native process pool create_context failed");
      { std::lock_guard guard(mutex); ++counters.contextsCreated; }
      if (config.bonding == "standalone-iodie") {
        urma_context_aggr_mode_t mode = URMA_AGGR_MODE_STANDALONE;
        if (api->set_context_opt(context, URMA_OPT_AGGR_MODE, &mode, sizeof(mode)) != URMA_SUCCESS)
          throw std::runtime_error("native process pool bonding option failed");
      } else if (context->aggr_mode != URMA_AGGR_MODE_STANDALONE) {
        throw std::runtime_error("native process pool unexpected aggregation mode");
      }
      int flags = fcntl(context->async_fd, F_GETFL, 0);
      if (flags < 0 || fcntl(context->async_fd, F_SETFL, flags | O_NONBLOCK) < 0)
        throw std::runtime_error("native process pool nonblocking async fd failed");
      wakeFd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
      if (wakeFd < 0) throw std::runtime_error("native process pool async wake fd failed");
      asyncThread = std::thread([this] { runAsync(); });
      urma_seg_cfg_t segment{};
      segment.va = reinterpret_cast<uintptr_t>(region.base);
      segment.len = region.bytes;
      segment.flag.bs.access = URMA_ACCESS_LOCAL_ONLY;
      RegistrationFailure registrationFailure;
      local = registerSegment(*api, context, segment, false, registrationFailure);
      if (!local) throw std::runtime_error(
          "native process pool register local failed:" + registrationFailure.diagnostic());
      { std::lock_guard guard(mutex);
        ++counters.registrations; counters.registeredBytes += segment.len; }
      if (c.transferMode != TransferMode::Send) {
        const bool write = c.transferMode == TransferMode::WriteImm;
        segment = {};
        segment.va = reinterpret_cast<uintptr_t>(region.base) + (write ? region.rxOffset : region.txOffset);
        segment.len = write ? region.rxBytes : region.txBytes;
        segment.flag.bs.access = write ? URMA_ACCESS_READ | URMA_ACCESS_WRITE : URMA_ACCESS_READ;
        segment.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
        if (!randomBytes(&exportToken, sizeof(exportToken)))
          throw std::runtime_error("native process pool token generation failed");
        segment.token_value = exportToken;
        exported = registerSegment(*api, context, segment, true, registrationFailure);
        if (!exported) throw std::runtime_error(
            "native process pool register export failed:" + registrationFailure.diagnostic());
        { std::lock_guard guard(mutex);
          ++counters.registrations; counters.registeredBytes += segment.len; }
        if (registrationFailure.result)
          throw std::runtime_error(
              "native process pool segment extension unsupported:" + registrationFailure.diagnostic());
      }
      { std::lock_guard guard(mutex);
        if (failed.load(std::memory_order_acquire))
          throw std::runtime_error("native process pool asynchronous setup failure");
        ready = true; }
    } catch (...) {
      failed.store(true, std::memory_order_release);
      throw;
    }
  }
  Route* attach() {
    std::lock_guard guard(mutex);
    if (!ready || failed.load(std::memory_order_acquire) || nextRoute == UINT64_MAX)
      return nullptr;
    for (size_t i = 0; i < routeCapacity; ++i) {
      auto& route = routes[i];
      if (route.id) continue;
      int fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
      if (fd < 0) return nullptr;
      route.fd = fd;
      route.fault.store(false, std::memory_order_relaxed);
      route.id = nextRoute++;
      ++counters.connectionsActive;
      return &route;
    }
    return nullptr;
  }
  void detach(Route* route) noexcept {
    std::lock_guard guard(mutex);
    if (!route || !route->id) return;
    close(route->fd);
    route->fd = -1; route->id = 0;
    --counters.connectionsActive;
  }
  urma_target_seg_t* import(
      const Endpoint& endpoint, urma_seg_t& segment, urma_token_t& token,
      urma_import_seg_flag_t flags) {
    if (failed.load(std::memory_order_acquire)) return nullptr;
    const uint64_t epoch = get64(endpoint.data() + 132);
    std::array<std::byte, 48> descriptor{};
    std::copy_n(endpoint.data() + 72, descriptor.size(), descriptor.data());
    auto lookup = [&]() -> urma_target_seg_t* {
      for (auto& entry : imported) {
        if (entry.segment && !entry.quarantined && !entry.busy && entry.epoch == epoch &&
            entry.access == flags.bs.access && entry.descriptor == descriptor) {
          ++entry.refs; entry.lastUsed = ++clock;
          ++cacheCounters.importHits; ++cacheCounters.importedActiveRefs;
          return entry.segment;
        }
      }
      return nullptr;
    };
    { std::lock_guard guard(cacheMutex);
      if (auto* hit = lookup()) return hit; }
    // Misses serialize SDK setup; warm hits and releaseImport never acquire
    // this mutex. Recheck after waiting so concurrent identical misses merge.
    std::lock_guard coldGuard(coldImportMutex);
    Imported* candidate = nullptr;
    {
      std::lock_guard guard(cacheMutex);
      if (failed.load(std::memory_order_acquire)) return nullptr;
      if (auto* hit = lookup()) return hit;
      ++cacheCounters.importMisses;
      for (auto& entry : imported) {
        if (entry.quarantined || entry.busy || entry.refs) continue;
        if (!candidate || !entry.segment || entry.lastUsed < candidate->lastUsed)
          candidate = &entry;
        if (!entry.segment) break;
      }
      if (!candidate) { ++cacheCounters.importFailures; return nullptr; }
      candidate->busy = true;
    }
    if (candidate->segment) {
      auto result = api->unimport_seg(candidate->segment);
      std::lock_guard guard(cacheMutex);
      if (result != URMA_SUCCESS) {
        candidate->quarantined = true; candidate->busy = false;
        ++cacheCounters.importFailures;
        return nullptr;
      }
      candidate->segment = nullptr;
      --cacheCounters.importedEntries; ++cacheCounters.importEvictions;
    }
    { std::lock_guard guard(cacheMutex); ++cacheCounters.importCalls; }
    auto* target = api->import_seg(context, &segment, &token, 0, flags);
    std::lock_guard guard(cacheMutex);
    if (!target) {
      candidate->busy = false;
      ++cacheCounters.importFailures;
      return nullptr;
    }
    ++cacheCounters.importSuccesses; ++cacheCounters.importedEntries;
    const bool usable = !failed.load(std::memory_order_acquire);
    *candidate = {descriptor, epoch, usable ? 1U : 0U, ++clock,
                  flags.bs.access, target, false, false};
    if (!usable) { ++cacheCounters.importFailures; return nullptr; }
    ++cacheCounters.importedActiveRefs;
    return target;
  }
  void releaseImport(urma_target_seg_t* segment) noexcept {
    std::lock_guard guard(cacheMutex);
    for (auto& entry : imported)
      if (entry.segment == segment && entry.refs) {
        --entry.refs; --cacheCounters.importedActiveRefs;
        entry.lastUsed = ++clock;
        return;
      }
    failed.store(true, std::memory_order_release);
  }
  void publishFault(Route& route) noexcept {
    if (!route.fault.exchange(true, std::memory_order_acq_rel)) {
      eventfd_t one = 1;
      (void)eventfd_write(route.fd, one);
    }
  }
  void failAll() noexcept {
    std::lock_guard guard(mutex);
    asyncConsumerDead.store(true, std::memory_order_release);
    failed.store(true, std::memory_order_release);
    ++asyncFaults;
    for (size_t i = 0; i < routeCapacity; ++i)
      if (routes[i].id) publishFault(routes[i]);
  }
  void dispatch(urma_async_event_t& event) noexcept {
    bool fatal = true;
    uint64_t id = 0;
    if (event.urma_ctx == context) {
      switch (event.event_type) {
        case URMA_EVENT_PORT_ACTIVE:
        case URMA_EVENT_JFR_LIMIT:
        case URMA_EVENT_JETTY_LIMIT:
        case URMA_EVENT_ELR_DONE: fatal = false; break;
        case URMA_EVENT_JFC_ERR:
          if (event.element.jfc) id = event.element.jfc->jfc_cfg.user_ctx;
          break;
        case URMA_EVENT_JFR_ERR:
          if (event.element.jfr) id = event.element.jfr->jfr_cfg.user_ctx;
          break;
        case URMA_EVENT_JETTY_ERR:
          if (event.element.jetty) id = event.element.jetty->jetty_cfg.user_ctx;
          break;
        default: break;
      }
    }
    if (fatal) {
      std::lock_guard guard(mutex);
      ++asyncFaults;
      Route* owner = nullptr;
      if (id)
        for (size_t i = 0; i < routeCapacity; ++i)
          if (routes[i].id == id) { owner = &routes[i]; break; }
      if (owner) publishFault(*owner);
      else {
        failed.store(true, std::memory_order_release);
        for (size_t i = 0; i < routeCapacity; ++i)
          if (routes[i].id) publishFault(routes[i]);
      }
    }
    // Resource deletion can wait for this ACK. Do not hold membership mutex.
    api->ack_async_event(&event);
    ++asyncEvents;
  }
  void runAsync() noexcept {
    while (!stop.load(std::memory_order_acquire)) {
      pollfd descriptors[]{{context->async_fd, POLLIN, 0}, {wakeFd, POLLIN, 0}};
      int readyCount = ::poll(descriptors, 2, -1);
      if (readyCount < 0) {
        if (errno == EINTR) continue;
        failAll(); return;
      }
      if (stop.load(std::memory_order_acquire)) return;
      if (descriptors[0].revents & (POLLERR | POLLHUP | POLLNVAL)) {
        failAll(); return;
      }
      if (!(descriptors[0].revents & POLLIN)) continue;
      // One event per readiness check: bonding get_async_event assumes a
      // readable FD and may not implement a safe empty-channel operation.
      urma_async_event_t event{};
      if (api->get_async_event(context, &event) != URMA_SUCCESS) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) continue;
        failAll(); return;
      }
      dispatch(event);
    }
  }
  NativePoolSnapshot snapshot() const {
    NativePoolSnapshot result;
    { std::lock_guard guard(mutex); result = counters; }
    // Never hold membership and cache locks together. An import/eviction may
    // wait in the SDK for an async ACK dispatched under membership locking.
    { std::lock_guard guard(cacheMutex);
      result.importHits = cacheCounters.importHits;
      result.importMisses = cacheCounters.importMisses;
      result.importCalls = cacheCounters.importCalls;
      result.importSuccesses = cacheCounters.importSuccesses;
      result.importEvictions = cacheCounters.importEvictions;
      result.importFailures = cacheCounters.importFailures;
      result.importedEntries = cacheCounters.importedEntries;
      result.importedActiveRefs = cacheCounters.importedActiveRefs; }
    { std::lock_guard guard(retirementMutex);
      result.retireAttempts = retirementCounters.retireAttempts;
      result.retireCompletions = retirementCounters.retireCompletions;
      result.retireWaitCalls = retirementCounters.retireWaitCalls;
      result.retireWaitEvents = retirementCounters.retireWaitEvents;
      result.retireWaitEmpty = retirementCounters.retireWaitEmpty;
      result.retireWaitAgain = retirementCounters.retireWaitAgain;
      result.retireWaitInterrupted = retirementCounters.retireWaitInterrupted;
      result.retireWaitErrors = retirementCounters.retireWaitErrors;
      result.retireNotifyFdEmpty = retirementCounters.retireNotifyFdEmpty;
      result.retireNotifyFdReady = retirementCounters.retireNotifyFdReady;
      result.retireNotifyFdErrors = retirementCounters.retireNotifyFdErrors;
      result.retirePending = retirementCounters.retirePending;
      result.retireBlocked = retirementCounters.retireBlocked; }
    result.failed = failed.load(std::memory_order_acquire);
    result.asyncConsumerDead = asyncConsumerDead.load(std::memory_order_acquire);
    result.asyncEvents = asyncEvents.load(std::memory_order_relaxed);
    result.asyncFaults = asyncFaults.load(std::memory_order_relaxed);
    return result;
  }
  bool shutdown() noexcept {
    if (asyncConsumerDead.load(std::memory_order_acquire)) {
      // Failed event consumption leaves unknown unacknowledged driver events.
      // Never enter a delete/unregister that might wait for their ACK.
      if (asyncThread.joinable()) asyncThread.join();
      return false;
    }
    if (counters.connectionsActive || cacheCounters.importedActiveRefs) return false;
    for (auto& entry : imported) {
      if (entry.segment && api->unimport_seg(entry.segment) != URMA_SUCCESS) return false;
      entry.segment = nullptr;
    }
    if (exported) {
      if (api->unregister_seg(exported) != URMA_SUCCESS) return false;
      exported = nullptr;
    }
    if (local) {
      if (api->unregister_seg(local) != URMA_SUCCESS) return false;
      local = nullptr;
    }
    // Keep acknowledging async events while driver objects are destroyed.
    // Only the context itself remains when the event consumer is stopped.
    stop.store(true, std::memory_order_release);
    if (wakeFd >= 0) (void)eventfd_write(wakeFd, 1);
    if (asyncThread.joinable()) asyncThread.join();
    if (wakeFd >= 0) { close(wakeFd); wakeFd = -1; }
    if (context) {
      if (api->delete_context(context) != URMA_SUCCESS) return false;
      context = nullptr;
    }
    return true;
  }
};

NativeProcessPool::NativeProcessPool(
    NativeConfig config, std::shared_ptr<ProcessMemoryPool> pool, size_t capacity)
    : impl_(new Impl(std::move(config), std::move(pool), capacity), Impl::dispose) {}
NativeProcessPool::~NativeProcessPool() = default;
void NativeProcessPool::prewarm() { impl_->prewarm(); }
std::shared_ptr<ProcessMemoryPool> NativeProcessPool::memoryPool() const { return impl_->memory; }
NativePoolSnapshot NativeProcessPool::snapshotStats() const { return impl_->snapshot(); }

namespace {
class NativeProvider final : public Provider {
 public:
  explicit NativeProvider(
      NativeConfig config, std::shared_ptr<NativeProcessPool::Impl> pool = {})
      : config_(checkedNativeConfig(std::move(config))),
        api_(sharedApi(config_.library)), shared_(std::move(pool)) {
    if (shared_ && !shared_->matches(config_))
      throw std::invalid_argument("native process pool context configuration mismatch");
  }
  ~NativeProvider() override = default; // Resources controls safe retirement.
  const char* name() const noexcept override { return "liburma-send-recv"; }
  std::string diagnostic() const override {
    return "device=" + config_.device + " stage=" + stage_ +
        " tp=" + std::to_string(config_.tpType) +
        " bonding=" + config_.bonding +
        " priority=" + std::to_string(config_.priority) +
        " requested_frame=" + std::to_string(frameBytes_) +
        " advertised_max_msg=" + std::to_string(maxMessage_) +
        " advertised_max_read=" + std::to_string(maxRead_) +
        " advertised_max_write=" + std::to_string(maxWrite_) +
        " advertised_max_send_sge=" + std::to_string(maxSendSge_) +
        " actual_jetty_send_sge=" + std::to_string(actualSendSge_) +
        " CTP_SEND_limit=4096" +
        requestedCapacityDiagnostic(requestedConfig_) +
        " cq_moderation_count=" + std::to_string(config_.cqModerationCount) +
        " cq_moderation_period_us=" + std::to_string(config_.cqModerationPeriodUs) +
        " cq_moderation_applied=" + std::to_string(moderationApplied_) +
        " process_pool=" + std::to_string(bool(shared_)) +
        registrationFailure_.diagnostic();
  }
  bool preparePool(const MemoryRegion& region, const Config& config) override {
    requestedConfig_ = config;
    if (!shared_ || !shared_->memory->compatible(config) ||
        region.owner.get() != shared_->memory.get() ||
        region.base != shared_->region.base || region.bytes != shared_->region.bytes ||
        region.poolEpoch != shared_->region.poolEpoch ||
        region.txOffset != shared_->region.txOffset || region.txBytes != shared_->region.txBytes ||
        region.rxOffset != shared_->region.rxOffset || region.rxBytes != shared_->region.rxBytes ||
        !region.receiveWindowBytes ||
        region.receiveWindowOffset > region.rxBytes ||
        region.receiveWindowBytes > region.rxBytes - region.receiveWindowOffset)
      return false;
    view_ = region;
    return prepare(region.base, region.bytes, config);
  }
  bool prepare(void* arena, size_t bytes, const Config& config) override {
    requestedConfig_ = config;
    if (!config.sendGatherParts || config.sendGatherParts > kMaxSendGatherParts ||
        (config.transferMode != TransferMode::Send && config.sendGatherParts != 1))
      return false;
    if (context_ || (shared_ && (!view_.owner || shared_->failed.load(std::memory_order_acquire))))
      return false;
    frameBytes_ = config.transferMode == TransferMode::Send
        ? uint64_t(std::min(config.slotBytes, config.sendChunkBytes)) + kWireHeader
        : kControlBytes;
    if (config_.device.empty() ||
        (config_.priority != 255 && config_.priority > 15) ||
        config_.tpType > 1 || config_.rnrRetry > 7 || config_.errorTimeout > 31)
      return false;
    stage_ = "get_device_by_name";
    auto* device = api_->get_device_by_name(config_.device.data());
    if (!device)
      return false;
    stage_ = "query_device";
    urma_device_attr_t attributes{};
    if (shared_) {
      std::lock_guard guard(shared_->mutex);
      if (!shared_->ready || shared_->failed.load(std::memory_order_acquire)) {
        stage_ = "process_pool_not_ready";
        return false;
      }
      attributes = shared_->attributes;
    }
    else if (api_->query_device(device, &attributes) != URMA_SUCCESS)
      return false;
    auto& cap = attributes.dev_cap;
    maxSendSge_ = cap.max_jfs_sge;
    maxMessage_ = cap.max_msg_size;
    maxRead_ = cap.max_read_size;
    maxWrite_ = cap.max_write_size;
    stage_ = "capability_validation";
    if (config_.tpType == 1 && frameBytes_ > 4096)
      return false;
    urma_order_type_cap_t order{};
    order.bs.ol = 1;
    urma_tp_type_cap_t tp{};
    if (config_.tpType)
      tp.bs.ctp = 1;
    else
      tp.bs.rtp = 1;
    // Deployed stacks can leave extension masks zero (unreported). A nonzero
    // mask is authoritative; create/import/bind still request this exact mode.
    if ((cap.rc_order_cap.value && !(cap.rc_order_cap.value & order.value)) ||
        (cap.rc_tp_cap.value && !(cap.rc_tp_cap.value & tp.value)))
      return false;
    urma_tp_type_en selected{};
    if (config_.tpType)
      selected.bs.ctp = 1;
    else
      selected.bs.rtp = 1;
    if (config_.priority == 255) {
      for (unsigned i = 0; i < URMA_MAX_PRIORITY_CNT; ++i)
        if (cap.priority_info[i].tp_type.value == selected.value) {
          config_.priority = uint8_t(i);
          break;
        }
    }
    if (device->type == URMA_TRANSPORT_UB &&
        (config_.priority == 255 ||
         cap.priority_info[config_.priority].tp_type.value != selected.value))
      return false;
    if (config_.priority == 255)
      config_.priority = 0;
    if (!(cap.trans_mode & URMA_TM_RC) ||
        cap.max_msg_size < frameBytes_ ||
        (config.transferMode == TransferMode::WriteImm &&
         maxWrite_ < uint64_t(config.slotBytes) + kWireHeader) ||
        (config.transferMode == TransferMode::Read && maxRead_ < config.slotBytes))
      return false;

    const auto requiredSge = config.transferMode == TransferMode::Send
        ? 1 + config.sendGatherParts : 2;
    if (cap.max_jfs_sge < requiredSge) {
      stage_ = "send_sge_device_limit";
      return false;
    }
    if (cap.max_jfr_sge < 1 ||
        config.txSlots > cap.max_jfs_depth ||
        config.rxSlots > cap.max_jfr_depth ||
        uint64_t(config.txSlots) + config.rxSlots > cap.max_jfc_depth)
      return false;
    stage_ = "create_context";
    if (shared_) {
      route_ = shared_->attach();
      if (!route_) { stage_ = "process_pool_attach"; return false; }
      context_ = shared_->context;
      segment_ = shared_->local;
      exported_ = shared_->exported;
      exportToken_ = shared_->exportToken;
    } else {
      context_ = api_->create_context(device, config_.eidIndex);
      if (!context_) return false;
    }
    stage_ = "configure_context_bonding";
    if (!shared_ && config_.bonding == "standalone-iodie") {
      // This public API verifies the aggregation provider and selects IODIE
      // in the supported SDK. Set it before creating queues or segments.
      // Do not send private provider opcodes to an unverified device.
      urma_context_aggr_mode_t mode = URMA_AGGR_MODE_STANDALONE;
      if (api_->set_context_opt(
              context_, URMA_OPT_AGGR_MODE, &mode, sizeof(mode)) !=
          URMA_SUCCESS)
        return false;
    } else if (context_->aggr_mode != URMA_AGGR_MODE_STANDALONE) {
      return false;
    }
    int asyncFlags = fcntl(context_->async_fd, F_GETFL, 0);
    if (asyncFlags < 0 ||
        fcntl(context_->async_fd, F_SETFL, asyncFlags | O_NONBLOCK) < 0)
      return false;
    stage_ = "create_jfce";
    jfce_ = api_->create_jfce(context_);
    if (!jfce_)
      return false;
    int flags = fcntl(jfce_->fd, F_GETFL, 0);
    if (flags < 0 || fcntl(jfce_->fd, F_SETFL, flags | O_NONBLOCK) < 0)
      return false;
    urma_jfc_cfg_t jfc{};
    jfc.depth = config.txSlots + config.rxSlots;
    jfc.jfce = jfce_;
    jfc.user_ctx = route_ ? route_->id : 0;
    jfc.flag.bs.non_blocking = 1;
    stage_ = "create_jfc";
    jfc_ = api_->create_jfc(context_, &jfc);
    if (!jfc_)
      return false;
    if (config_.cqModerationCount >= 0 || config_.cqModerationPeriodUs >= 0) {
      if (config_.cqModerationCount > UINT16_MAX || config_.cqModerationPeriodUs > UINT16_MAX)
        return false;
      urma_jfc_attr_t attr{};
      if (config_.cqModerationCount >= 0) {
        attr.mask |= JFC_MODERATE_COUNT;
        attr.moderate_count = uint16_t(config_.cqModerationCount);
      }
      if (config_.cqModerationPeriodUs >= 0) {
        attr.mask |= JFC_MODERATE_PERIOD;
        attr.moderate_period = uint16_t(config_.cqModerationPeriodUs);
      }
      stage_ = "modify_jfc_moderation";
      if (api_->modify_jfc(jfc_, &attr) != URMA_SUCCESS) return false;
      moderationApplied_ = true;
    }
    ssize_t n;
    do {
      n = getrandom(&token_, sizeof(token_), 0);
    } while (n < 0 && errno == EINTR);
    if (n != sizeof(token_))
      return false;
    urma_jfr_cfg_t jfr{};
    jfr.depth = config.rxSlots;
    jfr.trans_mode = URMA_TM_RC;
    jfr.max_sge = 1;
    jfr.min_rnr_timer = 12;
    jfr.jfc = jfc_;
    jfr.user_ctx = route_ ? route_->id : 0;
    jfr.token_value = token_;
    jfr.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
    jfr.flag.bs.order_type = URMA_OL;
    jfr.flag.bs.non_blocking = 1;
    stage_ = "create_jfr";
    jfr_ = api_->create_jfr(context_, &jfr);
    if (!jfr_)
      return false;
    urma_jetty_cfg_t jetty{};
    jetty.user_ctx = route_ ? route_->id : 0;
    jetty.flag.bs.share_jfr = 1;
    jetty.flag.bs.non_blocking = 1;
    jetty.shared.jfr = jfr_;
    jetty.shared.jfc = jfc_;
    jetty.jfs_cfg.depth = config.txSlots;
    jetty.jfs_cfg.trans_mode = URMA_TM_RC;
    jetty.jfs_cfg.priority = config_.priority;
    jetty.jfs_cfg.max_sge = requiredSge;
    jetty.jfs_cfg.jfc = jfc_;
    jetty.jfs_cfg.rnr_retry = config_.rnrRetry;
    jetty.jfs_cfg.err_timeout = config_.errorTimeout;
    jetty.jfs_cfg.flag.bs.order_type = URMA_OL;
    jetty.jfs_cfg.flag.bs.non_blocking = 1;
    stage_ = "create_jetty";
    jetty_ = api_->create_jetty(context_, &jetty);
    if (!jetty_)
      return false;
    actualSendSge_ = jetty_->jetty_cfg.jfs_cfg.max_sge;
    if (jetty_->jetty_cfg.jfs_cfg.max_sge < requiredSge) {
      stage_ = "send_sge_jetty_limit";
      return false;
    }
    urma_seg_cfg_t segment{};
    segment.va = reinterpret_cast<uintptr_t>(arena);
    segment.len = bytes;
    segment.flag.bs.access = URMA_ACCESS_LOCAL_ONLY;
    stage_ = "register_seg";
    if (!shared_)
      segment_ = registerSegment(*api_, context_, segment, false, registrationFailure_);
    if (!segment_)
      return false;
    arena_ = static_cast<std::byte*>(arena);
    arenaBytes_ = bytes;
    poolConfig_ = config;
    do { n = getrandom(&session_, sizeof(session_), 0); } while (n < 0 && errno == EINTR);
    if (n != sizeof(session_) || !session_) return false;
    if (!shared_ && config.transferMode != TransferMode::Send) {
      const uint64_t stride = (uint64_t(config.slotBytes) + kWireHeader + 63) & ~uint64_t(63);
      urma_seg_cfg_t exported{};
      exported.va = reinterpret_cast<uintptr_t>(arena) +
          (config.transferMode == TransferMode::WriteImm
               ? receiveAreaOffset(config.txSlots * stride, config.transferMode) : 0);
      exported.len = stride * (config.transferMode == TransferMode::WriteImm ? config.rxSlots : config.txSlots);
      exported.flag.bs.access = config.transferMode == TransferMode::WriteImm
          ? URMA_ACCESS_READ | URMA_ACCESS_WRITE : URMA_ACCESS_READ;
      exported.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
      do { n = getrandom(&exportToken_, sizeof(exportToken_), 0); } while (n < 0 && errno == EINTR);
      if (n != sizeof(exportToken_)) return false;
      exported.token_value = exportToken_;
      stage_ = "register_exported_window";
      exported_ = registerSegment(*api_, context_, exported, true, registrationFailure_);
      if (!exported_) return false;
      if (registrationFailure_.result) {
        stage_ = "exported_window_extension_validation";
        return false;
      }
    }
    stage_ = "prepared";
    return true;
  }
  Endpoint endpoint() const override {
    Endpoint endpoint{};
    if (!jetty_)
      return endpoint;
    put32(endpoint.data(), 0x55424c31); // UBL1
    put32(endpoint.data() + 4, 3);
    std::memcpy(endpoint.data() + 8, jetty_->jetty_id.eid.raw, 16);
    put32(endpoint.data() + 24, jetty_->jetty_id.uasid);
    put32(endpoint.data() + 28, jetty_->jetty_id.id);
    put32(endpoint.data() + 32, token_.token);
    put32(endpoint.data() + 36, poolConfig_.slotBytes);
    put32(endpoint.data() + 40, poolConfig_.rxSlots);
    put32(endpoint.data() + 44, config_.tpType);
    put32(endpoint.data() + 48, config_.priority);
    put32(endpoint.data() + 52, kWireHeader);
    put32(endpoint.data() + 56, uint32_t(poolConfig_.transferMode));
    put32(endpoint.data() + 60, poolConfig_.txSlots);
    put64(endpoint.data() + 64, session_);
    put64(endpoint.data() + 120,
          (uint64_t(poolConfig_.slotBytes) + kWireHeader + 63) & ~uint64_t(63));
    put32(endpoint.data() + 128, poolConfig_.sendChunkBytes);
    put64(endpoint.data() + 132, shared_ ? view_.poolEpoch : session_);
    if (poolConfig_.transferMode == TransferMode::WriteImm) {
      put64(endpoint.data() + 140, shared_ ? view_.receiveWindowOffset : 0);
      put64(endpoint.data() + 148, shared_ ? view_.receiveWindowBytes :
          exported_ ? exported_->seg.len : 0);
    }
    if (exported_) {
      const auto& seg = exported_->seg;
      std::memcpy(endpoint.data() + 72, seg.ubva.eid.raw, 16);
      put32(endpoint.data() + 88, seg.ubva.uasid);
      put32(endpoint.data() + 92, seg.attr.value);
      put64(endpoint.data() + 96, seg.ubva.va);
      put64(endpoint.data() + 104, seg.len);
      put32(endpoint.data() + 112, seg.token_id);
      put32(endpoint.data() + 116, exportToken_.token);
      exposed_ = true; // Even a partially written hello can reveal DMA rights.
    }
    return endpoint;
  }
  bool connect(const Endpoint& p) override {
    if (shared_ && (!route_ || route_->fault.load(std::memory_order_acquire) ||
                   shared_->failed.load(std::memory_order_acquire))) return false;
    if (!segment_ || target_ || get32(p.data()) != 0x55424c31 ||
        get32(p.data() + 4) != 3 ||
        get32(p.data() + 36) != poolConfig_.slotBytes ||
        !get32(p.data() + 40) || get32(p.data() + 44) != config_.tpType ||
        get32(p.data() + 52) != kWireHeader ||
        get32(p.data() + 56) != uint32_t(poolConfig_.transferMode) ||
        !get32(p.data() + 60) || !get64(p.data() + 64) || !get64(p.data() + 132) ||
        get32(p.data() + 128) != poolConfig_.sendChunkBytes)
      return false;
    if (poolConfig_.transferMode != TransferMode::Send) {
      urma_seg_t seg{};
      std::memcpy(seg.ubva.eid.raw, p.data() + 72, 16);
      seg.ubva.uasid = get32(p.data() + 88);
      seg.attr.value = get32(p.data() + 92);
      seg.ubva.va = get64(p.data() + 96);
      seg.len = get64(p.data() + 104);
      seg.token_id = get32(p.data() + 112);
      uint32_t required = poolConfig_.transferMode == TransferMode::WriteImm
          ? URMA_ACCESS_READ | URMA_ACCESS_WRITE : URMA_ACCESS_READ;
      const uint64_t stride = get64(p.data() + 120);
      const bool write = poolConfig_.transferMode == TransferMode::WriteImm;
      const uint64_t windowOffset = get64(p.data() + 140);
      const uint64_t windowBytes = get64(p.data() + 148);
      if (!seg.ubva.va || seg.len > UINT64_MAX - seg.ubva.va ||
          stride != ((uint64_t(poolConfig_.slotBytes) + kWireHeader + 63) & ~uint64_t(63)) ||
          !seg.len || (write ?
              (windowBytes != get32(p.data() + 40) * stride ||
               windowOffset > seg.len || windowBytes > seg.len - windowOffset) :
              (windowOffset || windowBytes || seg.len % stride)) ||
          seg.attr.bs.access != required ||
          seg.attr.bs.token_policy != URMA_TOKEN_PLAIN_TEXT || seg.attr.bs.reserved ||
          seg.attr.bs.dsva || seg.attr.bs.non_pin || seg.attr.bs.user_iova) return false;
      urma_token_t token{};
      token.token = get32(p.data() + 116);
      urma_import_seg_flag_t flags{};
      flags.bs.access = required;
      flags.bs.mapping = URMA_SEG_NOMAP;
      stage_ = "import_remote_window";
      remoteSegment_ = shared_ ? shared_->import(p, seg, token, flags) :
          api_->import_seg(context_, &seg, &token, 0, flags);
      if (!remoteSegment_) return false;
      remoteBase_ = seg.ubva.va;
      remoteBytes_ = seg.len;
      peerWindowOffset_ = write ? windowOffset : 0;
      peerWindowBytes_ = write ? windowBytes : seg.len;
    }
    if (shared_ && (route_->fault.load(std::memory_order_acquire) ||
                   shared_->failed.load(std::memory_order_acquire))) return false;
    urma_rjetty_t remote{};
    std::memcpy(remote.jetty_id.eid.raw, p.data() + 8, 16);
    remote.jetty_id.uasid = get32(p.data() + 24);
    remote.jetty_id.id = get32(p.data() + 28);
    remote.trans_mode = URMA_TM_RC;
    remote.type = URMA_JETTY;
    remote.tp_type = static_cast<urma_tp_type_t>(config_.tpType);
    remote.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
    remote.flag.bs.order_type = URMA_OL;
    urma_token_t token{};
    token.token = get32(p.data() + 32);
    target_ = api_->import_jetty(context_, &remote, &token);
    if (!target_)
      return false;
    if (api_->bind_jetty(jetty_, target_) != URMA_SUCCESS)
      return false;
    bound_ = true;
    return true;
  }
  bool selectiveCompletions() const noexcept override { return true; }
  PostResult send(uint64_t id, const Span* spans, size_t n) noexcept override {
    WorkRequest request{};
    if (n > request.spans.size()) return PostResult::Uncertain;
    request.id = id;
    request.count = n;
    std::copy_n(spans, n, request.spans.begin());
    return postBatch(&request, 1);
  }
  PostResult postBatch(const WorkRequest* requests, size_t n) noexcept override {
    if (!bound_ || errorMode_ || !requests || !n || n > kPostBatch) return PostResult::Uncertain;
    if (shared_ && (route_->fault.load(std::memory_order_acquire) ||
                   shared_->failed.load(std::memory_order_acquire))) return PostResult::Uncertain;
    // Initialize only the submitted prefix. Small RPCs commonly post one WR;
    // clearing the maximum batch (including unused union fields) is needless.
    urma_jfs_wr_t wr[kPostBatch];
    // Pack the used prefix so the default two-SGE path retains contiguous
    // cache lines instead of touching thirteen-SGE strides for every WR.
    urma_sge_t sge[kPostBatch * (1 + kMaxSendGatherParts)];
    size_t nextSge = 0;
    urma_sge_t remoteSge[kPostBatch];
    for (size_t i = 0; i < n; ++i) {
      const auto& r = requests[i];
      if (!r.count || r.count > r.spans.size() ||
          r.count > jetty_->jetty_cfg.jfs_cfg.max_sge ||
          (r.kind != WorkKind::Send && r.count > 2))
        return PostResult::Uncertain;
      if ((r.kind == WorkKind::Read && poolConfig_.transferMode != TransferMode::Read) ||
          (r.kind == WorkKind::WriteImm && poolConfig_.transferMode != TransferMode::WriteImm))
        return PostResult::Uncertain;
      auto* localSge = sge + nextSge;
      nextSge += r.count;
      size_t totalBytes = 0;
      for (size_t j = 0; j < r.count; ++j) {
        const auto& span = r.spans[j];
        if (!contains(span.data, span.size) || span.size > UINT32_MAX)
          return PostResult::Uncertain;
        // Construct the complete descriptor once after validation. Clearing
        // it before the checks leaves overlapping zero/value stores in the
        // optimized hot loop. Omitted fields, including user_tseg, stay zero.
        localSge[j] = {.addr = reinterpret_cast<uintptr_t>(span.data),
                       .len = uint32_t(span.size), .tseg = segment_};
        totalBytes += span.size;
      }
      if (r.kind == WorkKind::Send &&
          (totalBytes > maxMessage_ || (config_.tpType == 1 && totalBytes > 4096)))
        return PostResult::Uncertain;
      // Keep inactive union members and reserved flag bits zero. This is
      // deliberately a full initialization; SGE construction above avoids
      // redundant writes without assuming those WR bytes are unobserved.
      wr[i] = {};
      wr[i].opcode = URMA_OPC_SEND;
      wr[i].tjetty = target_;
      wr[i].user_ctx = r.id;
      wr[i].flag.bs.place_order = 2;
      wr[i].flag.bs.comp_order = 1;
      wr[i].flag.bs.complete_enable = r.signaled;
      wr[i].flag.bs.fence = poolConfig_.transferMode == TransferMode::Read;
      wr[i].send.src.sge = localSge;
      wr[i].send.src.num_sge = uint32_t(r.count);
      if (r.kind != WorkKind::Send) {
        const auto bytes = totalBytes;
        if (!remoteSegment_ || r.remoteOffset > peerWindowBytes_ ||
            bytes > peerWindowBytes_ - r.remoteOffset ||
            bytes > (r.kind == WorkKind::Read ? maxRead_ : maxWrite_) ||
            (r.kind == WorkKind::Read && r.count != 1)) return PostResult::Uncertain;
        remoteSge[i] = {.addr = remoteBase_ + peerWindowOffset_ + r.remoteOffset,
                        .len = uint32_t(bytes), .tseg = remoteSegment_};
        wr[i].opcode = r.kind == WorkKind::WriteImm ? URMA_OPC_WRITE_IMM : URMA_OPC_READ;
        wr[i].rw = {};
        wr[i].rw.src = {r.kind == WorkKind::WriteImm ? localSge : &remoteSge[i],
                        uint32_t(r.kind == WorkKind::WriteImm ? r.count : 1)};
        wr[i].rw.dst = {r.kind == WorkKind::WriteImm ? &remoteSge[i] : localSge, 1};
        wr[i].rw.notify_data = r.immediate;
      }
      wr[i].next = i + 1 < n ? &wr[i + 1] : nullptr;
    }
    urma_jfs_wr_t* bad = nullptr;
    // bad_wr is not a portable accepted-prefix receipt. Freeze the entire
    // uncertain batch, including unsignaled prefixes, until retirement.
    return api_->post_jetty_send_wr(jetty_, wr, &bad) == URMA_SUCCESS
        ? PostResult::Accepted : PostResult::Uncertain;
  }
  PostResult receive(uint64_t id, void* data, size_t bytes) noexcept override {
    ReceiveRequest request{id, data, bytes};
    return receiveBatch(&request, 1);
  }
  PostResult receiveBatch(const ReceiveRequest* requests, size_t n) noexcept override {
    if (!bound_ || errorMode_ || !requests || !n || n > kPostBatch) return PostResult::Uncertain;
    if (shared_ && (route_->fault.load(std::memory_order_acquire) ||
                   shared_->failed.load(std::memory_order_acquire))) return PostResult::Uncertain;
    urma_jfr_wr_t wr[kPostBatch];
    urma_sge_t sge[kPostBatch];
    for (size_t i = 0; i < n; ++i) {
      const auto& r = requests[i];
      if (!contains(r.data, r.bytes) || r.bytes > UINT32_MAX) return PostResult::Uncertain;
      sge[i] = {.addr = reinterpret_cast<uintptr_t>(r.data),
                .len = uint32_t(r.bytes), .tseg = segment_};
      wr[i] = {};
      wr[i].user_ctx = r.id;
      wr[i].src.sge = &sge[i];
      wr[i].src.num_sge = 1;
      wr[i].next = i + 1 < n ? &wr[i + 1] : nullptr;
    }
    urma_jfr_wr_t* bad = nullptr;
    return api_->post_jfr_wr(jfr_, wr, &bad) == URMA_SUCCESS
        ? PostResult::Accepted : PostResult::Uncertain;
  }
  int poll(Completion* out, size_t count) noexcept override {
    if (shared_ && (route_->fault.load(std::memory_order_acquire) ||
                   shared_->failed.load(std::memory_order_acquire))) return -1;
    // The provider writes the returned prefix. Keep cold-initialized storage
    // so empty polling does not zero a full CQ batch on every iteration.
    auto* cr = completions_.data();
    count = std::min(count, kPollBatch);
    int n = api_->poll_jfc(jfc_, int(count), cr);
    if (n < 0 || size_t(n) > count)
      return -1;
    for (int i = 0; i < n; ++i)
      out[i] = {
          cr[i].user_ctx,
          cr[i].completion_len,
          bool(cr[i].flag.bs.s_r),
          cr[i].status == URMA_CR_SUCCESS,
          cr[i].flag.bs.s_r && cr[i].opcode == URMA_CR_OPC_WRITE_WITH_IMM
              ? WorkKind::WriteImm : WorkKind::Send,
          cr[i].flag.bs.s_r && cr[i].opcode == URMA_CR_OPC_WRITE_WITH_IMM
              ? cr[i].imm_data : 0};
    return n;
  }
  bool arm() noexcept override {
    return jfc_ && api_->rearm_jfc(jfc_, false) == URMA_SUCCESS;
  }
  bool consumeEvents() noexcept override {
    int result = 0, error = 0;
    return consumeEvents(result, error);
  }
  bool consumeEvents(int& result, int& error) noexcept {
    if (!jfce_)
      return false;
    // One bounded SDK wait per readiness notification. In bonding this is an
    // epoll_wait plus underlying ioctl(s), not a cheap user-space CQ read.
    // The level-triggered watcher handles any remaining events next turn.
    // JFCE is not an eventfd; only liburma may consume its event records.
    urma_jfc_t* ready[kPollBatch]{};
    errno = 0;
    int n = api_->wait_jfc(jfce_, kPollBatch, 0, ready);
    result = n;
    error = errno; // Capture before ACK, diagnostics, or any other SDK call.
    if (n <= 0)
      return (n == 0 && error == 0) || error == EAGAIN ||
          error == EINTR || error == 512;
    if (size_t(n) > kPollBatch) return false;
    bool own = true;
    uint32_t events[kPollBatch];
    for (int i = 0; i < n; ++i) {
      events[i] = 1;
      own &= ready[i] == jfc_;
    }
    if (own) {
      // All records belong to this connection's single CQ. Avoid repeated
      // SDK ACK mutex operations for identical JFC pointers.
      events[0] = uint32_t(n);
      api_->ack_jfc(ready, events, 1);
    } else {
      // Malformed SDK output is fatal, but valid records in the same batch
      // still need ACKs. Never pass a null first JFC to the SDK dispatcher.
      for (int i = 0; i < n; ++i)
        if (ready[i]) api_->ack_jfc(&ready[i], &events[i], 1);
    }
    return own;
  }
  int eventFd() const noexcept override { return jfce_ ? jfce_->fd : -1; }
  int asyncFd() const noexcept override {
    return shared_ ? (route_ ? route_->fd : -1) : context_ ? context_->async_fd : -1;
  }
  bool consumeAsyncEvents() noexcept override {
    if (shared_) {
      if (!route_) return false;
      eventfd_t value;
      while (eventfd_read(route_->fd, &value) == 0) {}
      return !route_->fault.load(std::memory_order_acquire) &&
          !shared_->failed.load(std::memory_order_acquire);
    }
    if (!context_)
      return false;
    bool healthy = true;
    for (unsigned i = 0; i < 16; ++i) {
      // The bonding provider's get_async_event assumes readiness; it does not
      // reliably report an empty channel. Never call it after a zero poll.
      pollfd descriptor{context_->async_fd, POLLIN, 0};
      int ready = ::poll(&descriptor, 1, 0);
      if (!ready)
        return healthy;
      if (ready < 0)
        return healthy && errno == EINTR;
      if (descriptor.revents & (POLLERR | POLLHUP | POLLNVAL))
        return false;
      if (!(descriptor.revents & POLLIN))
        return healthy;
      urma_async_event_t event{};
      errno = 0;
      auto result = api_->get_async_event(context_, &event);
      if (result != URMA_SUCCESS)
        return healthy &&
            (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR);
      switch (event.event_type) {
        case URMA_EVENT_PORT_ACTIVE:
        case URMA_EVENT_JFR_LIMIT:
        case URMA_EVENT_JETTY_LIMIT:
        case URMA_EVENT_ELR_DONE:
          break;
        default:
          healthy = false;
          break;
      }
      api_->ack_async_event(&event);
    }
    return healthy;
  }
  void peerQuiesced() noexcept override { peerQuiesced_ = true; }
  bool retirementRetryReady() const noexcept override { return retirementRetryReady_; }
  bool retire() noexcept override {
    retirementRetryReady_ = false;
    bool madeProgress = false;
    // Repeated successful retire calls are idempotent, including diagnostics.
    if (retirementComplete_) return true;
    if (shared_) {
      std::lock_guard guard(shared_->retirementMutex);
      ++shared_->retirementCounters.retireAttempts;
    }
    if (shared_ && shared_->asyncConsumerDead.load(std::memory_order_acquire))
      return retirementBlocked(NativeRetireStage::AsyncConsumerDead);
    if (exposed_ && !peerQuiesced_)
      return retirementBlocked(NativeRetireStage::PeerQuiescence);
    if (context_)
      (void)consumeAsyncEvents();
    if (jetty_ && !errorMode_) {
      retirementStage(NativeRetireStage::JettyError);
      urma_jetty_attr_t attr{};
      attr.mask = JETTY_STATE;
      attr.state = URMA_JETTY_STATE_ERROR;
      if (api_->modify_jetty(jetty_, &attr) != URMA_SUCCESS)
        return retirementBlocked(NativeRetireStage::JettyError);
      errorMode_ = true;
    }
    if (jfce_) {
      retirementStage(NativeRetireStage::NotificationDrain);
      // A bonding wait can return only one event per physical JFCE, even
      // when asked for kPollBatch. Drain a bounded number of SDK batches so
      // a historical notification backlog does not cost one retirement
      // service sleep per record. The data-path watcher still uses one wait.
      // Bound calls, not returned records: a provider that keeps reporting
      // readiness must not starve CQ/flush progress or other connections.
      constexpr size_t kNotificationBatchesPerRetire = 16;
      for (size_t batch = 0; batch < kNotificationBatchesPerRetire; ++batch) {
        // timeout=0 is not assumed safe on an empty provider channel. Include
        // the first wait in this check, also when the service retries promptly.
        pollfd notification{jfce_->fd, POLLIN, 0};
        const int ready = jfce_->fd < 0 ? -1 : ::poll(&notification, 1, 0);
        if (ready == 0) break;
        if (ready != 1 || notification.revents != POLLIN) {
          if (shared_) {
            std::lock_guard guard(shared_->retirementMutex);
            ++shared_->retirementCounters.retireNotifyFdErrors;
          }
          return retirementBlocked(NativeRetireStage::NotificationDrain);
        }
        int result = 0, error = 0;
        const bool healthy = consumeEvents(result, error);
        if (shared_) {
          std::lock_guard guard(shared_->retirementMutex);
          auto& counters = shared_->retirementCounters;
          ++counters.retireWaitCalls;
          if (!healthy) ++counters.retireWaitErrors;
          else if (result > 0) counters.retireWaitEvents += uint64_t(result);
          else if (error == EINTR || error == 512) ++counters.retireWaitInterrupted;
          else if (result < 0 && error == EAGAIN) ++counters.retireWaitAgain;
          else ++counters.retireWaitEmpty;
        }
        if (!healthy)
          return retirementBlocked(NativeRetireStage::NotificationDrain);
        // Do not spin on retryable errors or presume that a short batch is
        // empty. Readiness authorizes another SDK wait; only the independent
        // final check after CQ/flush below authorizes resource destruction.
        if (result <= 0) break;
        madeProgress = true;
      }
    }
    // Notifications and CQ/flush progress are separate. Waiting for a quiet
    // notification channel before consuming the CQ can starve retirement if
    // completion activity keeps that channel ready. Each source has a bounded
    // quota on this retirement-service turn.
    bool cqDrained = true, flushDrained = true;
    if (jfc_) {
      retirementStage(NativeRetireStage::CqDrain);
      urma_cr_t cr[kPollBatch]{};
      int n = api_->poll_jfc(jfc_, int(kPollBatch), cr);
      if (n < 0 || n > int(kPollBatch))
        return retirementBlocked(NativeRetireStage::CqDrain);
      cqDrained = n < int(kPollBatch);
      madeProgress |= n > 0;
    }
    if (jetty_) {
      retirementStage(NativeRetireStage::Flush);
      urma_cr_t flushed[kPollBatch]{};
      int count =
          int(std::min<size_t>(kPollBatch, jetty_->jetty_cfg.jfs_cfg.depth));
      if (!count)
        return retirementBlocked(NativeRetireStage::Flush);
      int n = api_->flush_jetty(jetty_, count, flushed);
      if (n < 0 || n > count)
        return retirementBlocked(NativeRetireStage::Flush);
      flushDrained = n < count;
      madeProgress |= n > 0;
    }
    if (!cqDrained) {
      retirementRetryReady_ = madeProgress;
      return retirementBlocked(NativeRetireStage::CqEmpty);
    }
    if (!flushDrained) {
      retirementRetryReady_ = madeProgress;
      return retirementBlocked(NativeRetireStage::FlushEmpty);
    }
    if (jfce_) {
      retirementStage(NativeRetireStage::NotificationEmpty);
      pollfd notification{jfce_->fd, POLLIN, 0};
      const int ready = jfce_->fd < 0 ? -1 : ::poll(&notification, 1, 0);
      const bool bad = ready < 0 ||
          (notification.revents & ~POLLIN) != 0;
      if (shared_) {
        std::lock_guard guard(shared_->retirementMutex);
        auto& counters = shared_->retirementCounters;
        if (bad) ++counters.retireNotifyFdErrors;
        else if (ready != 0) ++counters.retireNotifyFdReady;
        else ++counters.retireNotifyFdEmpty;
      }
      if (bad) return retirementBlocked(NativeRetireStage::NotificationDrain);
      if (ready != 0) {
        retirementRetryReady_ = madeProgress;
        return retirementBlocked(NativeRetireStage::NotificationEmpty);
      }
      // The event watcher uses this same JFCE readability contract. Check it
      // after ERROR + CQ drain + flush, which may themselves generate events.
      // No read(2) of the JFCE and no inference from EINTR/ERESTARTSYS/EAGAIN:
      // poll()==0 is independent evidence that no notification is queued now.
      // Already returned SDK records were ACKed above, including a short batch.
    }
    if (bound_) {
      retirementStage(NativeRetireStage::Unbind);
      if (api_->unbind_jetty(jetty_) != URMA_SUCCESS)
        return retirementBlocked(NativeRetireStage::Unbind);
      bound_ = false;
    }
#define DELETE_RESOURCE(field, fn, stage) \
  if (field) {                           \
    retirementStage(NativeRetireStage::stage); \
    if (api_->fn(field) != URMA_SUCCESS) \
      return retirementBlocked(NativeRetireStage::stage); \
    field = nullptr;                     \
  }
    DELETE_RESOURCE(jetty_, delete_jetty, DeleteJetty)
    DELETE_RESOURCE(target_, unimport_jetty, UnimportJetty)
    DELETE_RESOURCE(jfr_, delete_jfr, DeleteJfr)
    if (shared_) {
      if (remoteSegment_) shared_->releaseImport(remoteSegment_);
      remoteSegment_ = exported_ = segment_ = nullptr;
    } else {
      DELETE_RESOURCE(remoteSegment_, unimport_seg, UnimportSegment)
      DELETE_RESOURCE(exported_, unregister_seg, UnregisterSegment)
      DELETE_RESOURCE(segment_, unregister_seg, UnregisterSegment)
    }
    DELETE_RESOURCE(jfc_, delete_jfc, DeleteJfc)
    DELETE_RESOURCE(jfce_, delete_jfce, DeleteJfce)
    if (shared_) {
      if (route_) shared_->detach(route_);
      route_ = nullptr;
      context_ = nullptr;
    } else {
      DELETE_RESOURCE(context_, delete_context, DeleteContext)
    }
#undef DELETE_RESOURCE
    retirementStage(NativeRetireStage::Count);
    if (shared_) {
      std::lock_guard guard(shared_->retirementMutex);
      ++shared_->retirementCounters.retireCompletions;
    }
    retirementComplete_ = true;
    return true;
  }

 private:
  void retirementStage(NativeRetireStage stage) noexcept {
    if (!shared_ || retirementStage_ == stage) return;
    std::lock_guard guard(shared_->retirementMutex);
    if (retirementStage_ != NativeRetireStage::Count)
      --shared_->retirementCounters.retirePending[size_t(retirementStage_)];
    if (stage != NativeRetireStage::Count)
      ++shared_->retirementCounters.retirePending[size_t(stage)];
    retirementStage_ = stage;
  }
  bool retirementBlocked(NativeRetireStage stage) noexcept {
    retirementStage(stage);
    if (shared_) {
      std::lock_guard guard(shared_->retirementMutex);
      ++shared_->retirementCounters.retireBlocked[size_t(stage)];
    }
    return false;
  }
  bool contains(const void* p, size_t n) const noexcept {
    uintptr_t a = reinterpret_cast<uintptr_t>(p),
              base = reinterpret_cast<uintptr_t>(arena_);
    return a >= base && a - base <= arenaBytes_ &&
        n <= arenaBytes_ - (a - base);
  }
  NativeConfig config_;
  std::shared_ptr<Api> api_;
  std::shared_ptr<NativeProcessPool::Impl> shared_;
  NativeProcessPool::Impl::Route* route_{nullptr};
  MemoryRegion view_;
  Config poolConfig_;
  Config requestedConfig_; // Diagnostic snapshot, including failed preparation.
  uint32_t maxSendSge_{0}, actualSendSge_{0};
  RegistrationFailure registrationFailure_;
  urma_context_t* context_{nullptr};
  urma_jfce_t* jfce_{nullptr};
  urma_jfc_t* jfc_{nullptr};
  std::array<urma_cr_t, kPollBatch> completions_{};
  urma_jfr_t* jfr_{nullptr};
  urma_jetty_t* jetty_{nullptr};
  urma_target_jetty_t* target_{nullptr};
  urma_target_seg_t* segment_{nullptr};
  urma_token_t token_{}, exportToken_{};
  urma_target_seg_t* exported_{nullptr};
  urma_target_seg_t* remoteSegment_{nullptr};
  uint64_t session_{0}, remoteBase_{0}, remoteBytes_{0};
  uint64_t peerWindowOffset_{0}, peerWindowBytes_{0};
  mutable bool exposed_{false};
  bool peerQuiesced_{false}, moderationApplied_{false};
  std::byte* arena_{nullptr};
  size_t arenaBytes_{0};
  bool bound_{false}, errorMode_{false};
  NativeRetireStage retirementStage_{NativeRetireStage::Count};
  bool retirementComplete_{false};
  bool retirementRetryReady_{false};
  const char* stage_{"configuration"};
  uint64_t frameBytes_{0}, maxMessage_{0}, maxRead_{0}, maxWrite_{0};
};
} // namespace
std::unique_ptr<Provider> makeNativeProvider(NativeConfig config) {
  return std::make_unique<NativeProvider>(std::move(config));
}
std::unique_ptr<Provider> makeNativeProvider(
    NativeConfig config, std::shared_ptr<NativeProcessPool> pool) {
  if (!pool) return makeNativeProvider(std::move(config));
  return std::make_unique<NativeProvider>(std::move(config), pool->impl_);
}
} // namespace apache::thrift::urmalab
