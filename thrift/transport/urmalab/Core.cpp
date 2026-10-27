/* SPDX-License-Identifier: Apache-2.0 */
#include "Core.h"
#include "ArenaMemory.h"
#include "MemoryLayout.h"
#include "FreeSlotBitmap.h"
#include "ProcessMemoryPool.h"

#include <sys/eventfd.h>
#include <unistd.h>
#include <algorithm>
#include <bit>
#include <cassert>
#include <chrono>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <stdexcept>

namespace apache::thrift::urmalab {
namespace {
constexpr uint32_t kDataMagic = 0x55425231; // UBR1
constexpr uint8_t kFree = 0, kHeld = 1, kPosted = 2, kReady = 3, kReleased = 4;
constexpr uint8_t kRetained = 5;
Config checkedConfig(Config c, bool processPool = false) {
  if (!c.maxParts) c.maxParts = c.txSlots;
  if (!c.sendGatherParts || c.sendGatherParts > kMaxSendGatherParts ||
      (c.transferMode != TransferMode::Send && c.sendGatherParts != 1))
    throw std::invalid_argument("SEND gather Parts must be 1..12; non-SEND requires 1");
  if (!c.sendChunkBytes || c.sendChunkBytes > 16 * 1024 * 1024 || !c.batchSize || c.batchSize > kPostBatch || !c.signalEvery ||
      c.signalEvery > kPostBatch || c.maxParts > c.txSlots ||
      static_cast<unsigned>(c.transferMode) > 2 ||
      unsigned(c.memoryMode) > unsigned(MemoryMode::PreferHugeTlb) ||
      (c.memoryMode == MemoryMode::System && c.hugePageBytes))
    throw std::invalid_argument("invalid URMA submission bounds");
  if (!c.txSlots || !c.rxSlots || !c.maxWrites || c.slotBytes < 64 ||
      c.slotBytes > 16 * 1024 * 1024 || c.txSlots > 65536 ||
      c.rxSlots > 65536 || c.maxWrites > 65536)
    throw std::invalid_argument("invalid URMA pool bounds");
  const uint64_t stride =
      (uint64_t(c.slotBytes) + kWireHeader + 63) & ~uint64_t(63);
  const uint64_t rxCapacity = c.transferMode == TransferMode::Send
      ? std::min(c.slotBytes, c.sendChunkBytes) : c.slotBytes;
  const uint64_t rxStride = (rxCapacity + kWireHeader + 63) & ~uint64_t(63);
  const uint64_t bytes = receiveAreaOffset(stride * c.txSlots, c.transferMode) + rxStride * c.rxSlots +
      kControlBytes * (uint64_t(c.txSlots) + c.rxSlots);
  if (!processPool && (bytes > c.maxArenaBytes || bytes > SIZE_MAX))
    throw std::invalid_argument("URMA arena exceeds configured memory budget");
  return c;
}
} // namespace
uint32_t get32(const std::byte* p) noexcept {
  // Wire headers need not be naturally aligned. memcpy permits an exact-width
  // load without alignment or aliasing assumptions; byteswap preserves network
  // byte order. Keep the byte path for a mixed-endian target.
  if constexpr (std::endian::native == std::endian::little ||
                std::endian::native == std::endian::big) {
    uint32_t n;
    std::memcpy(&n, p, sizeof(n));
    if constexpr (std::endian::native == std::endian::little)
      n = __builtin_bswap32(n);
    return n;
  }
  uint32_t n = 0;
  for (unsigned i = 0; i < 4; ++i)
    n = (n << 8) | uint8_t(p[i]);
  return n;
}
uint64_t get64(const std::byte* p) noexcept {
  if constexpr (std::endian::native == std::endian::little ||
                std::endian::native == std::endian::big) {
    uint64_t n;
    std::memcpy(&n, p, sizeof(n));
    if constexpr (std::endian::native == std::endian::little)
      n = __builtin_bswap64(n);
    return n;
  }
  return (uint64_t(get32(p)) << 32) | get32(p + 4);
}
void put32(std::byte* p, uint32_t n) noexcept {
  if constexpr (std::endian::native == std::endian::little ||
                std::endian::native == std::endian::big) {
    if constexpr (std::endian::native == std::endian::little)
      n = __builtin_bswap32(n);
    std::memcpy(p, &n, sizeof(n));
    return;
  }
  for (int i = 3; i >= 0; --i) {
    p[i] = std::byte(n & 255);
    n >>= 8;
  }
}
void put64(std::byte* p, uint64_t n) noexcept {
  if constexpr (std::endian::native == std::endian::little ||
                std::endian::native == std::endian::big) {
    if constexpr (std::endian::native == std::endian::little)
      n = __builtin_bswap64(n);
    std::memcpy(p, &n, sizeof(n));
    return;
  }
  put32(p, uint32_t(n >> 32));
  put32(p + 4, uint32_t(n));
}

PostResult Provider::postBatch(const WorkRequest* wr, size_t count) noexcept {
  for (size_t i = 0; i < count; ++i) {
    if (wr[i].kind != WorkKind::Send) return PostResult::Uncertain;
    auto r = send(wr[i].id, wr[i].spans.data(), wr[i].count);
    if (r != PostResult::Accepted)
      return i ? PostResult::Uncertain : r;
  }
  return PostResult::Accepted;
}
PostResult Provider::receiveBatch(const ReceiveRequest* wr, size_t count) noexcept {
  for (size_t i = 0; i < count; ++i) {
    auto r = receive(wr[i].id, wr[i].data, wr[i].bytes);
    if (r != PostResult::Accepted)
      return i ? PostResult::Uncertain : r;
  }
  return PostResult::Accepted;
}

struct Resources {
  Config config;
  std::unique_ptr<Provider> provider;
  ArenaMemory memory;
  std::byte* arena{nullptr};
  size_t bytes{0}, stride{0}, rxStride{0}, rxCapacity{0}, rxOffset{0};
  std::vector<std::atomic<uint8_t>> tx;
  // RX states are read and written by the Core owner only. A Lease returned
  // on another thread publishes releaseNext through releaseHead; the owner's
  // acquire exchange in collectReleased() performs that handoff, then updates
  // this state. RX-state atomics are retained for observation, but do not
  // publish payloads or synchronize DMA and need no sequential consistency.
  std::vector<std::atomic<uint8_t>> rx;
  // Owner-only count. Includes already published releases until collectReleased
  // acquires their nodes; zero means no application lease can publish new work.
  // Lease::reset never reads or updates this field on a producer thread.
  uint32_t outstandingRxLeases{0};
  FreeSlotBitmap freeTx;
  // Each RX slot can be published once before the owner consumes and reposts
  // it. Producers never dereference the head, so recycling detached nodes does
  // not create an ABA hazard for this push-only MPSC list.
  std::vector<uint32_t> releaseNext;
  std::atomic<uint32_t> releaseHead{UINT32_MAX};
  std::shared_ptr<ProcessMemoryPool> pool;
  uint32_t window{ProcessMemoryPool::invalid};
  std::vector<uint32_t> txMemory;
  std::vector<std::atomic<bool>> txSafe;
  bool windowQuarantined{false};
  std::atomic<bool> retired{true}; // No DMA can exist before prepare starts.
  std::atomic<bool> acceptTx{false};
  std::atomic<uint64_t> poolMisses{0};
  std::atomic<uint64_t> releaseWakeups{0};
  std::atomic<bool> releaseArmed{false};
  int releaseFd{-1};
  Resources(Config c, std::unique_ptr<Provider> p,
            std::shared_ptr<ProcessMemoryPool> sharedPool)
      : config(checkedConfig(c, bool(sharedPool))),
        provider(std::move(p)),
        tx(config.txSlots),
        rx(config.rxSlots),
        freeTx(config.txSlots),
        releaseNext(config.rxSlots, UINT32_MAX),
        pool(std::move(sharedPool)),
        txMemory(config.txSlots, ProcessMemoryPool::invalid),
        txSafe(config.txSlots) {
    stride = (size_t(c.slotBytes) + kWireHeader + 63) & ~size_t(63);
    rxCapacity = c.transferMode == TransferMode::Send ? std::min(c.slotBytes, c.sendChunkBytes) : c.slotBytes;
    rxStride = (rxCapacity + kWireHeader + 63) & ~size_t(63);
    rxOffset = receiveAreaOffset(stride * c.txSlots, c.transferMode);
    bytes = rxOffset + rxStride * c.rxSlots +
        kControlBytes * (size_t(c.txSlots) + c.rxSlots);
    if (pool) {
      if (!pool->compatible(config))
        throw std::invalid_argument("connection does not match process pool");
      window = pool->acquireWindow();
      if (window == ProcessMemoryPool::invalid)
        throw std::runtime_error("process RX window capacity exhausted");
      arena = pool->region().base;
      bytes = pool->windowReservedBytes(); // Not the global registration size.
    } else {
      memory = ArenaMemory::allocate(bytes, c.maxArenaBytes, c.memoryMode, c.hugePageBytes);
      arena = memory.data();
    }
    releaseFd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (releaseFd < 0) {
      if (pool) pool->releaseWindow(window);
      arena = nullptr;
      throw std::runtime_error("RX release eventfd");
    }
    for (auto& s : tx)
      s.store(kFree);
    for (auto& s : rx)
      s.store(kFree, std::memory_order_relaxed);
    for (auto& s : txSafe) s.store(true);
  }

  ~Resources() {
    if (releaseFd >= 0)
      ::close(releaseFd);
    if (retired.load(std::memory_order_acquire)) {
      if (pool) {
        for (size_t i = 0; i < txMemory.size(); ++i) {
          if (txMemory[i] == ProcessMemoryPool::invalid) continue;
          if (tx[i].load() == kRetained) pool->unquarantineTx(txMemory[i]);
          pool->releaseTx(txMemory[i]);
        }
        if (windowQuarantined) pool->unquarantineWindow(window);
        pool->releaseWindow(window);
      }
    } else {
      // Never free registered memory on ambiguous retirement. This is a
      // bounded quarantined closure retained until process exit, not success.
      provider.release();
      memory.abandon();
      if (pool && !windowQuarantined) pool->quarantineWindow(window);
    }
  }
  std::byte* control(uint32_t id, bool receive) const noexcept {
    if (pool) return pool->control(window, id, receive);
    return arena + rxOffset + rxStride * config.rxSlots +
        kControlBytes * (id + (receive ? config.txSlots : 0));
  }
  std::byte* slot(uint32_t id, bool receive) const noexcept {
    if (pool) return receive ? pool->rxSlot(window, id) : pool->txSlot(txMemory[id]);
    return receive ? arena + rxOffset + rxStride * id : arena + stride * id;
  }
};
Lease::Lease(std::shared_ptr<Resources> r, uint32_t s, bool rx, size_t n)
    : resources_(std::move(r)), slot_(s), receive_(rx), length_(n) {}
Lease::Lease(Lease&& o) noexcept
    : resources_(std::move(o.resources_)),
      slot_(o.slot_),
      receive_(o.receive_),
      length_(o.length_),
      offset_(o.offset_) {}
Lease& Lease::operator=(Lease&& o) noexcept {
  if (this != &o) {
    reset();
    resources_ = std::move(o.resources_);
    slot_ = o.slot_;
    receive_ = o.receive_;
    length_ = o.length_;
    offset_ = o.offset_;
  }
  return *this;
}
Lease::~Lease() {
  reset();
}
void Lease::reset() noexcept {
  if (!resources_)
    return;
  if (!receive_ && resources_->pool) {
    if (resources_->txSafe[slot_].load(std::memory_order_acquire) ||
        resources_->retired.load(std::memory_order_acquire)) {
      resources_->pool->releaseTx(resources_->txMemory[slot_]);
      resources_->txMemory[slot_] = ProcessMemoryPool::invalid;
      resources_->tx[slot_].store(kFree, std::memory_order_release);
    } else {
      // Core destruction/callback cancellation does not prove DMA completion.
      // Keep the global slot charged until safe resource retirement.
      resources_->pool->quarantineTx(resources_->txMemory[slot_]);
      resources_->tx[slot_].store(kRetained, std::memory_order_release);
    }
  } else if (!receive_) {
    resources_->tx[slot_].store(kFree, std::memory_order_release);
  }
  if (receive_) {
    // The owner publishes kReleased only after consuming this node. Exposing
    // it earlier lets WRITE_IMM return credit while this publication is still
    // in flight, allowing the old node to arrive after the slot was reused.
    auto head = resources_->releaseHead.load(std::memory_order_relaxed);
    do {
      resources_->releaseNext[slot_] = head;
    } while (!resources_->releaseHead.compare_exchange_weak(
        head, slot_, std::memory_order_release, std::memory_order_relaxed));
  } else if (resources_->tx[slot_].load(std::memory_order_relaxed) == kFree) {
    resources_->freeTx.release(slot_);
  }
  if (receive_ &&
      resources_->releaseArmed.exchange(false, std::memory_order_acq_rel)) {
    eventfd_t wake = 1;
    int result;
    do { result = eventfd_write(resources_->releaseFd, wake); }
    while (result < 0 && errno == EINTR);
    if (result == 0)
      resources_->releaseWakeups.fetch_add(1, std::memory_order_release);
  }
  resources_.reset();
  length_ = 0;
  offset_ = 0;
}
const std::byte* Lease::data() const noexcept {
  return resources_ ? resources_->slot(slot_, receive_) + kWireHeader + offset_
                    : nullptr;
}
std::byte* Lease::mutableData() noexcept {
  return resources_ && !receive_
      ? resources_->slot(slot_, false) + kWireHeader + offset_
      : nullptr;
}
size_t Lease::capacity() const noexcept {
  return resources_ ? (receive_ ? resources_->rxCapacity : resources_->config.slotBytes) - offset_ : 0;
}
bool Lease::resize(size_t n) noexcept {
  if (!resources_ || receive_ || n > capacity())
    return false;
  length_ = n;
  return true;
}

bool Lease::trimStart(size_t n) noexcept {
  if (!resources_ || receive_ || n > length_)
    return false;
  offset_ += n;
  length_ -= n;
  return true;
}

Core::Core(Config c, std::unique_ptr<Provider> p,
           std::shared_ptr<ProcessMemoryPool> pool)
    : config_(c),
      resources_(std::make_shared<Resources>(c, std::move(p), std::move(pool))),
      operations_(c.maxWrites),
      parts_(c.txSlots),
      copyScratch_(c.txSlots),
      flights_(c.txSlots),
      rxOffsets_(c.rxSlots),
      rxLengths_(c.rxSlots),
      rxFlags_(c.rxSlots),
      repostQueued_(c.rxSlots, false),
      controlState_(c.rxSlots, kFree),
      rxSequences_(c.rxSlots, UINT64_MAX),
      rxGenerations_(c.rxSlots, 0),
      readOffers_(c.rxSlots),
      owner_(std::this_thread::get_id()) {
  config_ = resources_->config;
  if (config_.sendGatherParts > 1)
    sendGather_.resize(size_t(config_.txSlots) * config_.sendGatherParts);
  residentRx_.reserve(config_.rxSlots);
  pendingReposts_.reserve(config_.rxSlots);
  freeFlights_.reserve(config_.txSlots);
  for (uint32_t i = config_.txSlots; i; --i) freeFlights_.push_back(i - 1);
  if (config_.transferMode == TransferMode::Read) {
    freeReadRx_.reserve(config_.rxSlots);
    pendingReadOffers_.reserve(config_.rxSlots);
    for (uint32_t i = config_.rxSlots; i; --i) freeReadRx_.push_back(i - 1);
  }
  resources_->retired.store(false, std::memory_order_release);
  try {
    const bool prepared = resources_->pool
        ? resources_->provider->preparePool(
              resources_->pool->region(resources_->window), config_)
        : resources_->provider->prepare(resources_->arena, resources_->bytes, config_);
    if (prepared)
      counters_.registrationCalls = resources_->pool ? 0 :
          (c.transferMode == TransferMode::Send ? 1 : 2);
    else
      state_ = State::Failed;
  } catch (...) {
    // Retain the complete partially prepared closure for the reserved
    // retirement entry; never turn a failed queue deletion into free capacity.
    state_ = State::Failed;
  }
}
Core::~Core() {
  close();
}
void Core::assertOwner() const noexcept {
  assert(owner_ == std::this_thread::get_id());
}
void Core::bindOwner() {
  owner_ = std::this_thread::get_id();
}
std::string Core::diagnostic() const {
  return resources_->provider->diagnostic();
}
Endpoint Core::endpoint() const {
  return resources_->provider->endpoint();
}
bool Core::connect(const Endpoint& peer) {
  if (state_ != State::Prepared || !resources_->provider->connect(peer))
    return false;
  peerRxSlots_ = get32(peer.data() + 40);
  if (!peerRxSlots_ || peerRxSlots_ > 65536) return false;
  peerStride_ = get64(peer.data() + 120);
  peerSession_ = get64(peer.data() + 64);
  if (config_.transferMode != TransferMode::Send) {
    auto peerTxSlots = get32(peer.data() + 60);
    if (!peerRxSlots_ || peerRxSlots_ > 65536 || !peerTxSlots || peerTxSlots > 65536 ||
        peerStride_ != resources_->stride || !peerSession_ ||
        get32(peer.data() + 56) != uint32_t(config_.transferMode)) return false;
    peerReadBytes_ = get32(peer.data() + 4) >= 3
        ? get64(peer.data() + 104) : peerStride_ * peerTxSlots;
    readAckReady_.resize(peerTxSlots + 1, 0);
    readSources_.resize(peerTxSlots + 1, 0);
  }
  // The provider fixes its session during prepare. READ offers only need this
  // identity, so avoid rebuilding the full public endpoint for every offer.
  if (config_.transferMode == TransferMode::Read)
    localSession_ = get64(resources_->provider->endpoint().data() + 64);
  for (uint32_t begin = 0; begin < config_.rxSlots;) {
    ReceiveRequest requests[kPostBatch];
    size_t n = std::min<size_t>(config_.batchSize, config_.rxSlots - begin);
    for (size_t j = 0; j < n; ++j)
      requests[j] = {(uint64_t{1} << 16) | (begin + j),
          config_.transferMode == TransferMode::Send
              ? resources_->slot(begin + j, true) : resources_->control(begin + j, true),
          config_.transferMode == TransferMode::Send
              ? kWireHeader + std::min(config_.slotBytes, config_.sendChunkBytes) : kControlBytes};
    ++counters_.receiveBatchPosts;
    auto result = resources_->provider->receiveBatch(requests, n);
    if (result != PostResult::Accepted) {
      state_ = State::Failed;
      return false;
    }
    for (size_t j = 0; j < n; ++j) {
      rxGenerations_[begin + j] = 1;
      if (config_.transferMode == TransferMode::Send) resources_->rx[begin + j].store(kPosted, std::memory_order_relaxed);
      else controlState_[begin + j] = kPosted;
    }
    counters_.receivePosts += n;
    begin += n;
  }
  state_ = State::Ready;
  resources_->acceptTx.store(true, std::memory_order_release);
  return true;
}
Lease Core::acquireTx() noexcept {
  assertOwner();
  return acquireTx(resources_);
}
Lease Core::acquireTx(const std::shared_ptr<Resources>& resources, bool draining) noexcept {
  if (!draining && !resources->acceptTx.load(std::memory_order_acquire))
    return {};
  const auto slot = resources->freeTx.acquire();
  if (slot != FreeSlotBitmap::npos) {
    const auto i = uint32_t(slot);
    resources->tx[i].store(kHeld, std::memory_order_relaxed);
    if (resources->pool) {
      const auto memory = resources->pool->acquireTx();
      if (memory == ProcessMemoryPool::invalid) {
        resources->tx[i].store(kFree, std::memory_order_release);
        resources->freeTx.release(i);
        resources->poolMisses.fetch_add(1, std::memory_order_relaxed);
        return {};
      }
      resources->txMemory[i] = memory;
      resources->txSafe[i].store(true, std::memory_order_release);
    }
    return Lease(resources, i, false, 0);
  }
  resources->poolMisses.fetch_add(1, std::memory_order_relaxed);
  return {};
}
Counters Core::snapshotCounters() const noexcept {
  Counters snapshot = counters_;
  snapshot.poolMisses = resources_->poolMisses.load(std::memory_order_relaxed);
  snapshot.rxReleaseWakeups =
      resources_->releaseWakeups.load(std::memory_order_relaxed);
  snapshot.rxHeldSlots = 0;
  snapshot.rxReadySlots = 0;
  snapshot.txHeldSlots = 0;
  for (const auto& slot : resources_->rx) {
    auto state = slot.load(std::memory_order_relaxed);
    snapshot.rxHeldSlots += state == kHeld;
    snapshot.rxReadySlots += state == kReady;
  }
  for (const auto& slot : resources_->tx)
    snapshot.txHeldSlots += slot.load(std::memory_order_relaxed) != kFree;
  return snapshot;
}

Status Core::write(
    Lease* parts, size_t n, WriteCallback cb, void* ctx) noexcept {
  return writeInput(parts, nullptr, 0, n, cb, ctx);
}
Status Core::writeInput(
    Lease* parts, const uint32_t* next, uint32_t first, size_t n,
    WriteCallback cb, void* ctx) noexcept {
  assertOwner();
  Status status = Status::Ok;
  size_t bytes = 0;
  if (state_ != State::Ready)
    status = Status::Closed;
  else if (!parts || n > config_.maxParts || n == 0)
    status = Status::Invalid;
  else if (count_ == operations_.size() ||
           (config_.transferMode != TransferMode::Send &&
            (nextId_ > kWatermarkLimit || n > kWatermarkLimit - nextId_ + 1)))
    status = Status::Exhausted;
  uint32_t input = first;
  if (status == Status::Ok)
    for (size_t i = 0; i < n; ++i) {
      const auto& lease = parts[input];
      if (!lease || lease.receive_ ||
          lease.resources_.get() != resources_.get() || !lease.size()) {
        status = Status::Invalid;
        break;
      }
      bytes += lease.size();
      input = next ? next[input] : input + 1;
    }
  // Real leases already enforce this bound. Keep an explicit admission check
  // so a future input extension cannot silently overwrite Flight references.
  if (status == Status::Ok && n > parts_.size() - retainedWriteSlots_)
    status = Status::Exhausted;
  if (status != Status::Ok) {
    input = first;
    if (parts) {
      for (size_t i = 0; i < n; ++i) {
        parts[input].reset();
        input = next ? next[input] : input + 1;
      }
    }
    ++counters_.writeErrors;
    if (cb)
      cb(ctx, {status, 0});
    return status;
  }
  auto& op = operations_[tail_];
  assert(!op.active);
  op.firstPart = partTail_;
  partTail_ += n;
  if (partTail_ >= parts_.size()) partTail_ -= parts_.size();
  op.count = n;
  op.nextUnsubmittedPart = 0;
  op.nextIncompletePart = 0;
  op.bytes = bytes;
  op.callback = cb;
  op.context = ctx;
  op.active = true;
  op.cancelled = false;
  input = first;
  for (size_t i = 0; i < n; ++i) {
    auto& part = operationPart(op, i);
    assert(!part.lease);
    part.lease = std::move(parts[input]);
    input = next ? next[input] : input + 1;
    // Only global-pool leases consult txSafe when deciding between reuse and
    // quarantine. Private arenas retain the whole resource closure on failure.
    if (resources_->pool)
      resources_->txSafe[part.lease.slot_].store(false, std::memory_order_release);
    part.id = nextId_++;
    part.posted = false;
    part.completed = false;
    part.successful = false;
    part.streamOffset = sendOffset_;
    part.postedBytes = part.completedBytes = 0;
    part.localDone = part.remoteDone = false;
    sendOffset_ += part.lease.size();
  }
  tail_ = (tail_ + 1) % operations_.size();
  ++count_;
  ++counters_.acceptedWriteOperations;
  counters_.acceptedWriteParts += n;
  ++counters_.writePartsHistogram[std::min<size_t>(6, std::bit_width(n - 1))];
  retainedWriteSlots_ += n;
  ++unsubmittedOperations_;
  buffered_ += bytes;
  counters_.peakBufferedBytes =
      std::max<uint64_t>(counters_.peakBufferedBytes, buffered_);
  if (deferCallbackWritePump_) {
    ++counters_.callbackBatchedWrites;
    callbackWritePumpPending_ = true;
  } else {
    pump();
  }
  return Status::Ok;
}
Status Core::writeCopy(
    const Span* spans, size_t n, WriteCallback cb, void* ctx) noexcept {
  assertOwner();
  size_t bytes = 0;
  if (!spans && n) {
    if (cb)
      cb(ctx, {Status::Invalid, 0});
    return Status::Invalid;
  }
  for (size_t i = 0; i < n; ++i) {
    if ((!spans[i].data && spans[i].size) || spans[i].size > SIZE_MAX - bytes) {
      if (cb)
        cb(ctx, {Status::Invalid, 0});
      return Status::Invalid;
    }
    bytes += spans[i].size;
  }
  if (!bytes) {
    if (cb)
      cb(ctx, {Status::Ok, 0});
    return Status::Ok;
  }
  const size_t required = (bytes - 1) / config_.slotBytes + 1;
  if (required > config_.maxParts) {
    if (cb)
      cb(ctx, {Status::Exhausted, 0});
    return Status::Exhausted;
  }
  auto& leases = copyScratch_;
  for (size_t i = 0; i < required; ++i) {
    leases[i] = acquireTx();
    if (!leases[i]) {
      for (auto& lease : leases) lease.reset();
      if (cb)
        cb(ctx, {Status::Exhausted, 0});
      return Status::Exhausted;
    }
  }
  size_t dst = 0, offset = 0;
  for (size_t i = 0; i < n; ++i)
    for (size_t src = 0; src < spans[i].size;) {
      size_t length = std::min(spans[i].size - src, config_.slotBytes - offset);
      std::memcpy(
          leases[dst].mutableData() + offset, spans[i].data + src, length);
      counters_.copiedTxBytes += length;
      src += length;
      offset += length;
      leases[dst].resize(offset);
      if (offset == config_.slotBytes) {
        ++dst;
        offset = 0;
      }
    }
  return write(leases.data(), required, cb, ctx);
}
void Core::advanceSubmission() noexcept {
  // Advance only after a provider accepted the whole batch. Unposted rolls
  // back postedBytes; an uncertain prefix fails and is never submitted again.
  while (unsubmittedOperations_) {
    auto& op = operations_[submissionHead_];
    while (op.nextUnsubmittedPart < op.count) {
      const auto& part = operationPart(op, op.nextUnsubmittedPart);
      if (part.postedBytes != part.lease.size()) return;
      ++op.nextUnsubmittedPart;
    }
    submissionHead_ = (submissionHead_ + 1) % operations_.size();
    --unsubmittedOperations_;
  }
}
void Core::recordBatchResult(size_t count, PostResult result) noexcept {
  counters_.attemptedBatchWrs += count;
  if (result == PostResult::Accepted) {
    ++counters_.acceptedBatchPosts;
    counters_.acceptedBatchWrs += count;
    ++counters_.acceptedPostWrsHistogram[
        std::min<size_t>(6, std::bit_width(count - 1))];
  } else if (result == PostResult::Unposted) {
    ++counters_.unpostedBatchPosts;
  } else {
    ++counters_.uncertainBatchPosts;
  }
}
void Core::pump() noexcept {
  callbackWritePumpPending_ = false;
  if (config_.transferMode != TransferMode::Send) { pumpBulk(); return; }
  if (state_ != State::Ready && state_ != State::Draining)
    return;
  if (peerFin_) {
    // A SEND peer may retire after its FIN completion. Do not reply with FIN
    // or post more data to that peer; only drain WRs already accepted locally.
    finishPeerFin();
    return;
  }
  // Empty CQ polling usually has no new SEND to submit. Return before
  // preparing a WR batch; outstanding posted operations only need their CQEs.
  // Draining still enters below to post/retry FIN even without pending data.
  if (state_ == State::Ready && !unsubmittedOperations_) return;
  pumpSend();
}
// Keep batch scratch/prologue out of empty polling. A source-level early
// return alone allows the compiler to hoist this frame and batch preparation.
[[gnu::noinline]] void Core::pumpSend() noexcept {
  // A provider may reject an entire list when peer receive capacity is
  // insufficient. Never repeatedly submit a list larger than that capacity.
  const auto batchLimit = std::min(config_.batchSize, peerRxSlots_);
  auto* requests = submissionScratch_.data();
  Flight* selected[kPostBatch];
  size_t n = 0;
  auto post = [&]() {
    if (!n) return true;
    uint64_t first = requests[0].id;
    const bool selective = resources_->provider->selectiveCompletions();
    uint32_t untilSignal = config_.signalEvery;
    for (size_t i = 0; i < n; ++i) {
      bool signal = !selective || --untilSignal == 0 || i + 1 == n;
      if (signal) untilSignal = config_.signalEvery;
      requests[i].signaled = signal;
      selected[i]->signaled = signal;
      selected[i]->groupFirst = first;
      selected[i]->groupNext = signal ? UINT32_MAX : uint32_t(selected[i + 1] - flights_.data());
      if (signal && i + 1 < n) first = requests[i + 1].id;
    }
    ++counters_.postCalls;
    ++counters_.batchPosts;
    auto result = resources_->provider->postBatch(requests, n);
    recordBatchResult(n, result);
    if (result == PostResult::Unposted) {
      for (size_t i = 0; i < n; ++i) {
        auto& flight = *selected[i];
        if (flight.gatherCount) {
          auto* gathered = sendGather_.data() +
              size_t(selected[i] - flights_.data()) * config_.sendGatherParts;
          for (size_t j = 0; j < flight.gatherCount; ++j)
            gathered[j].part->postedBytes -= gathered[j].bytes;
        } else {
          flight.part->postedBytes -= flight.bytes;
        }
        selected[i]->active = false;
        freeFlights_.push_back(uint32_t(selected[i] - flights_.data()));
      }
      return false;
    }
    if (result == PostResult::Uncertain) {
      ++counters_.uncertainPosts;
      fail(Status::ProviderError);
      return false;
    }
    counters_.sendWrs += n;
    for (size_t i = 0; i < n; ++i) counters_.signaledWrs += requests[i].signaled;
    for (size_t i = 0; i < n; ++i) {
      counters_.wireTxBytes += selected[i]->bytes + kWireHeader;
      if (selected[i]->gatherCount > 1) {
        ++counters_.gatheredSendWrs;
        counters_.gatheredSendParts += selected[i]->gatherCount;
        counters_.gatheredSendBytes += selected[i]->bytes;
      }
    }
    advanceSubmission();
    n = 0;
    return true;
  };
  const auto pending = unsubmittedOperations_, firstPending = submissionHead_;
  for (size_t o = 0; o < pending; ++o) {
    auto& op = operations_[(firstPending + o) % operations_.size()];
    for (size_t p = op.nextUnsubmittedPart; p < op.count; ++p) {
      auto& part = operationPart(op, p);
      while (part.postedBytes < part.lease.size()) {
        if (freeFlights_.empty()) { (void)post(); return; }
        if (nextWrId_ > (UINT64_MAX >> 16)) { fail(Status::Exhausted); return; }
        const auto index = freeFlights_.back();
        freeFlights_.pop_back();
        auto& f = flights_[index];
        auto* header = resources_->control(index, false);
        const auto offset = part.streamOffset + part.postedBytes;
        f = {};
        f.active = true;
        f.part = &part;
        f.id = (nextWrId_++ << 16) | index;
        auto& request = requests[n];
        // Only the used span prefix is read. Do not clear thirteen span slots
        // on the default one-Part path or every small-message submission.
        request.id = f.id;
        request.kind = WorkKind::Send;
        request.remoteOffset = request.immediate = 0;
        request.signaled = true;
        request.count = 1;
        request.spans[0] = {header, kWireHeader};
        const auto capacity = std::min(config_.sendChunkBytes, config_.slotBytes);
        if (config_.sendGatherParts == 1) {
          const auto bytes = std::min<size_t>(capacity,
              part.lease.size() - part.postedBytes);
          request.spans[1] = {part.lease.data() + part.postedBytes, bytes};
          request.count = 2;
          f.bytes = bytes;
          part.postedBytes += bytes;
        } else {
          auto* gathered = sendGather_.data() + size_t(index) * config_.sendGatherParts;
          for (size_t q = p; q < op.count &&
               f.gatherCount < config_.sendGatherParts && f.bytes < capacity; ++q) {
            auto& source = operationPart(op, q);
            assert(source.streamOffset + source.postedBytes == offset + f.bytes);
            const auto bytes = std::min<size_t>(capacity - f.bytes,
                source.lease.size() - source.postedBytes);
            assert(bytes);
            request.spans[request.count++] =
                {source.lease.data() + source.postedBytes, bytes};
            gathered[f.gatherCount++] = {&source, bytes};
            source.postedBytes += bytes;
            f.bytes += bytes;
          }
        }
        put32(header, kDataMagic);
        put32(header + 4, uint32_t(f.bytes));
        put64(header + 8, offset);
        put64(header + 16, 0);
        selected[n++] = &f;
        if (n == batchLimit && !post()) return;
      }
    }
  }
  if (!post()) return;
  if (state_ == State::Draining && !count_ && !finPosted_) {
    if (!finLease_) {
      finLease_ = acquireTx(resources_, true);
      if (!finLease_)
        return;
      resources_->txSafe[finLease_.slot_].store(false, std::memory_order_release);
      if (nextWrId_ > (UINT64_MAX >> 16)) { fail(Status::Exhausted); return; }
      finId_ = (nextWrId_++ << 16) | 65535;
      auto* header = resources_->slot(finLease_.slot_, false);
      put32(header, kDataMagic);
      put32(header + 4, 0);
      put64(header + 8, sendOffset_);
      put64(header + 16, 1);
    }
    Span frame{resources_->slot(finLease_.slot_, false), kWireHeader};
    ++counters_.postCalls;
    auto result = resources_->provider->send(finId_, &frame, 1);
    if (result == PostResult::Unposted)
      return;
    finPosted_ = true;
    if (result == PostResult::Uncertain) {
      ++counters_.uncertainPosts;
      fail(Status::ProviderError);
      return;
    }
    ++counters_.sendWrs;
    ++counters_.signaledWrs;
    ++counters_.controlWrs;
    counters_.wireTxBytes += kWireHeader;
  }
}
uint64_t Core::watermark() const noexcept {
  return (config_.transferMode == TransferMode::WriteImm
      ? releasedCredit_ : readAckWatermark_);
}
void Core::applyWatermark(uint64_t value) noexcept {
  const uint64_t limit = config_.transferMode == TransferMode::WriteImm
      ? bulkSequence_ : nextId_ - 1;
  if (value > limit) { fail(Status::ProtocolError); return; }
  if (value <= peerWatermark_) return;
  peerWatermark_ = value;
  if (config_.transferMode == TransferMode::Read) {
    for (size_t o = 0; o < count_; ++o) {
      auto& op = operations_[(head_ + o) % operations_.size()];
      for (size_t p = 0; p < op.count; ++p) {
        auto& part = operationPart(op, p);
        // IDs increase in stream order; later parts cannot be acknowledged
        // by this watermark either.
        if (part.id > value) return;
        if (!part.postedBytes) { fail(Status::ProtocolError); return; }
        if (!part.remoteDone) counters_.wireTxBytes += part.lease.size();
        part.remoteDone = true;
        part.completed = part.successful = part.localDone;
      }
    }
  }
}
void Core::finishBulkClose() noexcept {
  if (!peerFin_ || !localFinCompleted_) return;
  auto callback = error_;
  error_ = nullptr;
  close(Status::Closed);
  if (callback) callback(readContext_, Status::Closed);
}
void Core::finishPeerFin() noexcept {
  if (freeFlights_.size() != flights_.size()) return;
  if (finLease_) {
    // A crossing locally posted FIN has its own CQE and lease, outside
    // flights_. Remote FIN is not proof that this local DMA has completed.
    if (finPosted_) return;
    // A FIN rejected as entirely unposted must not be retried to a peer
    // that has already closed. No provider ownership was established.
    resources_->txSafe[finLease_.slot_].store(true, std::memory_order_release);
    finLease_.reset();
  }
  // finish() releases successful writes only after their local CQEs. Any
  // operation still present now includes data that was never fully posted;
  // a peer FIN cannot turn those unsent bytes into a successful write.
  if (count_) {
    fail(Status::Cancelled);
    return;
  }
  auto callback = error_;
  error_ = nullptr;
  close(Status::Closed);
  if (callback) callback(readContext_, Status::Closed);
}
void Core::pumpBulk() noexcept {
  if (state_ != State::Ready && state_ != State::Draining) return;
  if (finPosted_) return; // QUIESCED promises no subsequent DMA submissions.
  collectReleased();
  if (config_.transferMode == TransferMode::WriteImm) {
    // Return only a contiguous consumed prefix. Out-of-order application
    // releases cannot authorize overwrite of a still-owned remote slot.
    while (releasedCredit_ < kWatermarkLimit) {
      size_t slot = releasedCredit_ % config_.rxSlots;
      if (rxSequences_[slot] != releasedCredit_ ||
          resources_->rx[slot].load(std::memory_order_relaxed) != kReleased) break;
      resources_->rx[slot].store(kFree, std::memory_order_relaxed);
      ++releasedCredit_;
    }
  }
  if (nextWrId_ > (UINT64_MAX >> 16) - config_.txSlots) {
    fail(Status::Exhausted); return;
  }
  // A provider may reject an entire list when peer receive capacity is
  // insufficient. Never repeatedly submit a list larger than that capacity.
  const auto batchLimit = std::min(config_.batchSize, peerRxSlots_);
  auto* requests = submissionScratch_.data();
  Flight* selected[kPostBatch];
  size_t n = 0;
  auto vacant = [&]() -> size_t {
    return freeFlights_.empty() ? flights_.size() : freeFlights_.back();
  };
  auto post = [&]() {
    if (!n) return true;
    uint64_t first = requests[0].id;
    const bool selective = resources_->provider->selectiveCompletions();
    uint32_t untilSignal = config_.signalEvery;
    for (size_t i = 0; i < n; ++i) {
      requests[i].signaled = !selective || --untilSignal == 0 || i + 1 == n;
      if (requests[i].signaled) untilSignal = config_.signalEvery;
      selected[i]->signaled = requests[i].signaled;
      selected[i]->groupFirst = first;
      selected[i]->groupNext = requests[i].signaled ? UINT32_MAX
          : uint32_t(selected[i + 1] - flights_.data());
      if (requests[i].signaled && i + 1 < n) first = requests[i + 1].id;
    }
    ++counters_.postCalls;
    ++counters_.batchPosts;
    auto result = resources_->provider->postBatch(requests, n);
    recordBatchResult(n, result);
    if (result == PostResult::Unposted) {
      for (size_t i = 0; i < n; ++i) {
        auto& f = *selected[i];
        if (f.part) f.part->postedBytes = 0;
        if (f.kind == WorkKind::WriteImm) --bulkSequence_;
        if (f.kind == WorkKind::Read) {
          resources_->rx[f.targetSlot].store(kFree, std::memory_order_relaxed);
          nextReadOffset_ -= f.bytes;
          removeRx(f.targetSlot);
          freeReadRx_.push_back(f.targetSlot);
          queueReadOffer(f.controlType);
          readOffers_[f.controlType].pending = true;
          controlState_[f.controlType] = kReady;
        }
        if (f.controlType == 1 && f.kind == WorkKind::Send) finPosted_ = false;
        if (f.controlType == 5 && f.kind == WorkKind::Send) stopPosted_ = false;
        f.active = false;
        freeFlights_.push_back(uint32_t(&f - flights_.data()));
      }
      return false;
    }
    if (result == PostResult::Uncertain) {
      ++counters_.uncertainPosts;
      fail(Status::ProviderError);
      return false;
    }
    for (size_t i = 0; i < n; ++i) {
      auto& f = *selected[i];
      ++counters_.sendWrs;
      counters_.signaledWrs += requests[i].signaled;
      if (f.kind == WorkKind::WriteImm) { ++counters_.writeImmWrs; counters_.writeImmBytes += f.bytes; }
      else if (f.kind == WorkKind::Read) { ++counters_.readWrs; counters_.readBytes += f.bytes; }
      else {
        ++counters_.controlWrs;
        counters_.creditFrames += f.controlType == 2;
        counters_.readOffers += f.controlType == 3;
        counters_.readAcks += f.controlType == 4;
      }
      if (f.kind != WorkKind::Read)
        for (size_t j = 0; j < requests[i].count; ++j)
          counters_.wireTxBytes += requests[i].spans[j].size;
      if (f.kind != WorkKind::Read) advertisedWatermark_ = watermark();
    }
    advanceSubmission();
    n = 0;
    return true;
  };
  auto init = [&](size_t index) -> Flight& {
    auto& f = flights_[index];
    f = {};
    f.active = true;
    assert(!freeFlights_.empty() && freeFlights_.back() == index);
    freeFlights_.pop_back();
    f.id = (nextWrId_++ << 16) | index;
    auto& request = requests[n];
    request.id = f.id;
    request.kind = WorkKind::Send;
    request.remoteOffset = request.immediate = 0;
    request.count = 0;
    request.signaled = true;
    selected[n] = &f;
    return f;
  };
  auto header = [&](size_t index, uint32_t length, uint64_t offset, uint32_t type) {
    auto* p = resources_->control(index, false);
    put32(p, kDataMagic);
    put32(p + 4, length);
    put64(p + 8, offset);
    put64(p + 16, (watermark() << 8) | type);
    return p;
  };
  // READ offers already contain offset, generation, and length. No descriptor
  // lookup or registration is allowed here. READ targets are ordinary RX leases.
  if (config_.transferMode == TransferMode::Read) {
    while (!pendingReadOffers_.empty()) {
      const auto offerSlot = pendingReadOffers_.front();
      auto& offer = readOffers_[offerSlot];
      assert(offer.pending);
      // Do not exhaust destinations on later ranges while an earlier offer
      // is still in the CQ. CQ order is not stream order, and holding all RX
      // leases behind that gap would otherwise prevent the prefix READ.
      if (offer.streamOffset != nextReadOffset_) break;
      size_t index = vacant();
      if (index == flights_.size() || freeReadRx_.empty()) break;
      const auto target = freeReadRx_.back();
      freeReadRx_.pop_back();
      pendingReadOffers_.erase(pendingReadOffers_.begin());
      auto& f = init(index);
      f.kind = WorkKind::Read;
      f.controlType = uint32_t(offerSlot);
      f.targetSlot = uint32_t(target);
      f.sourceId = offer.sourceId;
      f.bytes = offer.bytes;
      nextReadOffset_ += offer.bytes;
      requests[n].kind = WorkKind::Read;
      requests[n].remoteOffset = offer.remoteOffset;
      requests[n].count = 1;
      requests[n].spans[0] = {resources_->slot(target, true) + kWireHeader, offer.bytes};
      resources_->rx[target].store(kPosted, std::memory_order_relaxed);
      rxOffsets_[target] = offer.streamOffset;
      rxLengths_[target] = offer.bytes;
      rxFlags_[target] = 0;
      insertRx(uint32_t(target));
      offer.pending = false;
      controlState_[offerSlot] = kReleased;
      queueRepost(uint32_t(offerSlot));
      ++n;
      if (n == config_.batchSize && !post()) return;
    }
    if (!post()) return;
  }
  bool creditBlocked = false;
  const auto pending = unsubmittedOperations_, firstPending = submissionHead_;
  for (size_t o = 0; o < pending && !creditBlocked; ++o) {
    auto& op = operations_[(firstPending + o) % operations_.size()];
    for (size_t p = op.nextUnsubmittedPart; p < op.count; ++p) {
      auto& part = operationPart(op, p);
      if (part.postedBytes) continue;
      if (part.id > kWatermarkLimit || bulkSequence_ >= kWatermarkLimit) {
        fail(Status::ProtocolError); return;
      }
      if (config_.transferMode == TransferMode::WriteImm &&
          bulkSequence_ >= uint64_t(peerRxSlots_) + peerWatermark_) {
        ++counters_.remoteCreditStalls; creditBlocked = true; break;
      }
      size_t index = vacant();
      if (index == flights_.size()) { (void)post(); return; }
      auto& f = init(index);
      f.part = &part;
      f.bytes = part.lease.size();
      part.postedBytes = f.bytes;
      if (config_.transferMode == TransferMode::WriteImm) {
        f.kind = WorkKind::WriteImm;
        auto* h = header(index, uint32_t(f.bytes), part.streamOffset, 0);
        requests[n].kind = WorkKind::WriteImm;
        requests[n].remoteOffset = (bulkSequence_ % peerRxSlots_) * peerStride_;
        requests[n].immediate = bulkSequence_ & ((uint64_t{1} << 20) - 1);
        ++bulkSequence_;
        requests[n].spans[0] = {h, kWireHeader};
        requests[n].spans[1] = {part.lease.data(), f.bytes};
        requests[n].count = 2;
      } else {
        f.controlType = 3;
        auto* h = header(index, uint32_t(f.bytes), part.streamOffset, 3);
        put64(h + 24, size_t(part.lease.data() - resources_->arena));
        put64(h + 32, part.id);
        put64(h + 40, localSession_);
        requests[n].spans[0] = {h, 48};
        requests[n].count = 1;
      }
      ++n;
      if (n == batchLimit && !post()) return;
    }
  }
  if (!post()) return;
  // If no already queued reverse data carried the watermark, a bounded
  // control frame is necessary for one-way progress. It is counted explicitly.
  if (watermark() > advertisedWatermark_) {
    size_t index = vacant();
    if (index < flights_.size()) {
      auto& f = init(index);
      f.controlType = config_.transferMode == TransferMode::WriteImm ? 2 : 4;
      auto* h = header(index, 0, sendOffset_, f.controlType);
      requests[n].spans[0] = {h, kWireHeader};
      requests[n].count = 1;
      ++n;
      if (!post()) return;
    }
  }
  const bool flights = freeFlights_.size() != flights_.size();
  const bool offers = !pendingReadOffers_.empty();
  if (state_ == State::Draining && !count_ && !flights && !offers) {
    const bool quiesce = stopPosted_ && peerStop_ && receiveOffset_ == peerStopOffset_;
    if (stopPosted_ && !quiesce) return;
    size_t index = vacant();
    auto& f = init(index);
    f.controlType = quiesce ? 1 : 5;
    auto* h = header(index, 0, sendOffset_, f.controlType);
    requests[n].spans[0] = {h, kWireHeader};
    requests[n].count = 1;
    if (quiesce) finPosted_ = true;
    else stopPosted_ = true;
    ++n;
    (void)post();
  }
}
void Core::completeBulk(const Completion& c) noexcept {
  if (!c.success) { fail(Status::ProviderError); return; }
  if (!c.receive) {
    ++counters_.sendCqes;
    const auto completedSlot = c.id & 65535;
    if (completedSlot >= flights_.size()) { fail(Status::ProtocolError); return; }
    auto& completed = flights_[completedSlot];
    if (!completed.active || completed.id != c.id || !completed.signaled) {
      fail(Status::ProtocolError); return;
    }
    for (auto index = uint32_t(completed.groupFirst & 65535); index != UINT32_MAX;) {
      auto& f = flights_[index];
      assert(f.active);
      const auto next = f.groupNext;
      if (f.kind == WorkKind::Read) {
        if (resources_->rx[f.targetSlot].load(std::memory_order_relaxed) != kPosted ||
            f.sourceId <= readAckWatermark_ ||
            f.sourceId - readAckWatermark_ >= readAckReady_.size()) {
          fail(Status::ProtocolError); return;
        }
        counters_.wireRxBytes += f.bytes;
        resources_->rx[f.targetSlot].store(kReady, std::memory_order_relaxed);
        ++readyCount_;
        readAckReady_[f.sourceId % readAckReady_.size()] = f.sourceId;
        while (readAckReady_[(readAckWatermark_ + 1) % readAckReady_.size()] == readAckWatermark_ + 1) {
          ++readAckWatermark_;
          readAckReady_[readAckWatermark_ % readAckReady_.size()] = 0;
        }
      } else if (f.part) {
        f.part->localDone = true;
        if (f.kind == WorkKind::WriteImm || f.part->remoteDone)
          f.part->completed = f.part->successful = true;
      } else if (f.controlType == 1) localFinCompleted_ = true;
      f.active = false;
      freeFlights_.push_back(index);
      index = next;
    }
    finishBulkClose();
    return;
  }
  ++counters_.receiveCqes;
  if (c.id >= config_.rxSlots || controlState_[c.id] != kPosted) {
    fail(Status::ProtocolError); return;
  }
  controlState_[c.id] = kReleased;
  queueRepost(uint32_t(c.id));
  auto* h = resources_->control(uint32_t(c.id), true);
  size_t target = 0;
  uint64_t sequence = 0;
  if (c.kind == WorkKind::WriteImm) {
    if (config_.transferMode != TransferMode::WriteImm) { fail(Status::ProtocolError); return; }
    constexpr uint64_t mask = (uint64_t{1} << 20) - 1;
    if (c.immediate > mask) { fail(Status::ProtocolError); return; }
    sequence = (releasedCredit_ & ~mask) | c.immediate;
    if (sequence < releasedCredit_) sequence += mask + 1;
    if (sequence >= releasedCredit_ + config_.rxSlots) { fail(Status::ProtocolError); return; }
    target = sequence % config_.rxSlots;
    if (resources_->rx[target].load(std::memory_order_relaxed) != kFree) { fail(Status::ProtocolError); return; }
    h = resources_->slot(target, true);
  } else if (c.bytes < kWireHeader || c.bytes > kControlBytes) {
    fail(Status::ProtocolError); return;
  }
  uint32_t bytes = get32(h + 4);
  uint64_t offset = get64(h + 8), flags = get64(h + 16);
  uint32_t type = uint32_t(flags & 255);
  if (get32(h) != kDataMagic || bytes > config_.slotBytes ||
      offset > UINT64_MAX - bytes) { fail(Status::ProtocolError); return; }
  applyWatermark(flags >> 8);
  if (state_ != State::Ready && state_ != State::Draining) return;
  if (c.kind != WorkKind::WriteImm) counters_.wireRxBytes += c.bytes;
  if ((c.kind == WorkKind::WriteImm || type == 3) && bytes) {
    if (overlapsRx(offset, bytes)) { fail(Status::ProtocolError); return; }
    if (overlapsReadOffer(offset, bytes)) { fail(Status::ProtocolError); return; }
  }
  if (c.kind == WorkKind::WriteImm) {
    if (type || !bytes || c.bytes > kWireHeader + config_.slotBytes || offset < receiveOffset_ ||
        (peerStop_ && offset + bytes > peerStopOffset_)) {
      fail(Status::ProtocolError); return;
    }
    counters_.wireRxBytes += kWireHeader + bytes;
    ++counters_.writeNotifications;
    rxSequences_[target] = sequence;
    rxOffsets_[target] = offset;
    rxLengths_[target] = bytes;
    rxFlags_[target] = 0;
    insertRx(uint32_t(target));
    resources_->rx[target].store(kReady, std::memory_order_relaxed);
    ++readyCount_;
  } else if (type == 3 && config_.transferMode == TransferMode::Read) {
    uint64_t remote = get64(h + 24), source = get64(h + 32);
    if (finPosted_ || c.bytes != 48 || !bytes || offset < receiveOffset_ || !source ||
        (peerStop_ && offset + bytes > peerStopOffset_) ||
        source > kWatermarkLimit || source <= readAckWatermark_ ||
        source - readAckWatermark_ >= readAckReady_.size() ||
        get64(h + 40) != peerSession_ || remote > peerReadBytes_ ||
        bytes > peerReadBytes_ - remote) { fail(Status::ProtocolError); return; }
    // The bounded outstanding source-ID window makes this generation table
    // injective until acknowledgement. It covers queued, in-flight and
    // completed READs without rescanning every offer or TX flight.
    auto& seen = readSources_[source % readSources_.size()];
    if (seen == source) { fail(Status::ProtocolError); return; }
    seen = source;
    readOffers_[c.id] = {source, remote, offset, bytes, true};
    queueReadOffer(uint32_t(c.id));
    controlState_[c.id] = kReady;
  } else if ((type == 2 && config_.transferMode == TransferMode::WriteImm) ||
             (type == 4 && config_.transferMode == TransferMode::Read)) {
    if (bytes || c.bytes != kWireHeader) { fail(Status::ProtocolError); return; }
  } else if (type == 5 && !bytes && c.bytes == kWireHeader) {
    if (peerStop_ || offset < receiveOffset_ ||
        (peerFinPending_ && offset != peerStopOffset_)) {
      fail(Status::ProtocolError); return;
    }
    peerStop_ = true;
    peerStopOffset_ = offset;
    if (state_ == State::Ready) {
      state_ = State::Draining;
      resources_->acceptTx.store(false, std::memory_order_release);
    }
    if (peerFinPending_) {
      peerFinPending_ = false;
      peerFin_ = true;
      resources_->provider->peerQuiesced();
      finishBulkClose();
    }
  } else if (type == 1 && !bytes && c.bytes == kWireHeader) {
    if (peerFin_ || peerFinPending_ || !stopPosted_ ||
        offset < receiveOffset_ || (peerStop_ && offset != peerStopOffset_)) {
      fail(Status::ProtocolError); return;
    }
    if (!peerStop_) {
      // CQ observation may put QUIESCED before an already sent STOP. Retain
      // one bounded notice; do not tell the provider DMA is safe or finish
      // closing until that STOP arrives with the same final stream offset.
      peerFinPending_ = true;
      peerStopOffset_ = offset;
      return;
    }
    peerFin_ = true;
    resources_->provider->peerQuiesced();
    finishBulkClose();
  } else fail(Status::ProtocolError);
}

void Core::setReadCallback(
    ReadCallback cb, ErrorCallback error, void* ctx) noexcept {
  assertOwner();
  // Adapters may reinstall their read callback while a write completion is
  // dispatched. Peer FIN has already ended delivery, even while TX drains.
  read_ = config_.transferMode == TransferMode::Send && peerFin_ ? nullptr : cb;
  error_ = error;
  readContext_ = ctx;
  // Reinstalling a reader can deliver cached RX outside progress(). Such a
  // lease also needs the final arm-and-drain before the caller can wait on its
  // release fd. Empty/paused installs and already nested delivery add no scope.
  if (!progressBatchDepth_ && read_ && readyCount_) {
    ProgressBatch batch(*this);
    deliver();
  } else {
    deliver();
  }
}
void Core::queueReadOffer(uint32_t slot) noexcept {
  // Oldest stream range first: consuming the entire RX pool with later ranges
  // would prevent the missing prefix from acquiring a READ destination.
  auto position = std::lower_bound(pendingReadOffers_.begin(), pendingReadOffers_.end(),
      readOffers_[slot].streamOffset, [&](uint32_t existing, uint64_t offset) {
        return readOffers_[existing].streamOffset < offset;
      });
  assert(pendingReadOffers_.size() < config_.rxSlots);
  pendingReadOffers_.insert(position, slot);
}
bool Core::overlapsReadOffer(uint64_t offset, uint32_t bytes) noexcept {
  // Queued offers have positive lengths and are already disjoint. Only the
  // predecessor and successor of this start offset can overlap the new range.
  const auto position = std::lower_bound(
      pendingReadOffers_.begin(), pendingReadOffers_.end(), offset,
      [&](uint32_t slot, uint64_t value) {
        ++counters_.rxScanSteps;
        return readOffers_[slot].streamOffset < value;
      });
  if (position != pendingReadOffers_.end()) {
    ++counters_.rxScanSteps;
    const auto& next = readOffers_[*position];
    if (next.streamOffset < offset + bytes) return true;
  }
  if (position != pendingReadOffers_.begin()) {
    ++counters_.rxScanSteps;
    const auto& previous = readOffers_[*std::prev(position)];
    if (offset < previous.streamOffset + previous.bytes) return true;
  }
  return false;
}
void Core::queueRepost(uint32_t slot) noexcept {
  if (!repostQueued_[slot]) {
    assert(pendingReposts_.size() < config_.rxSlots);
    pendingReposts_.push_back(slot);
    repostQueued_[slot] = true;
  }
}
void Core::collectReleased() noexcept {
  if (resources_->releaseHead.load(std::memory_order_relaxed) == UINT32_MAX) return;
  auto slot = resources_->releaseHead.exchange(UINT32_MAX, std::memory_order_acquire);
  while (slot != UINT32_MAX) {
    const auto next = resources_->releaseNext[slot];
    ++counters_.rxScanSteps;
    assert(resources_->rx[slot].load(std::memory_order_relaxed) == kHeld);
    assert(resources_->outstandingRxLeases);
    --resources_->outstandingRxLeases;
    resources_->rx[slot].store(kReleased, std::memory_order_relaxed);
    if (config_.transferMode == TransferMode::Send) queueRepost(slot);
    else if (config_.transferMode == TransferMode::Read) {
      resources_->rx[slot].store(kFree, std::memory_order_relaxed);
      freeReadRx_.push_back(slot);
    }
    // WRITE_IMM releases still advance only the contiguous consumed prefix.
    slot = next;
  }
}
bool Core::overlapsRx(uint64_t offset, uint32_t bytes) noexcept {
  auto position = std::lower_bound(residentRx_.begin(), residentRx_.end(), offset,
      [&](uint32_t slot, uint64_t value) {
        ++counters_.rxScanSteps;
        return rxOffsets_[slot] < value;
      });
  for (auto next = position; next != residentRx_.end(); ++next) {
    ++counters_.rxScanSteps;
    const auto slot = *next;
    if (offset < rxOffsets_[slot] + rxLengths_[slot] &&
        rxOffsets_[slot] < offset + bytes) return true;
    if (rxOffsets_[slot] != offset || rxLengths_[slot]) break;
  }
  if (position != residentRx_.begin()) {
    ++counters_.rxScanSteps;
    const auto slot = *std::prev(position);
    if (offset < rxOffsets_[slot] + rxLengths_[slot] &&
        rxOffsets_[slot] < offset + bytes) return true;
  }
  return false;
}
void Core::insertRx(uint32_t slot) noexcept {
  assert(residentRx_.size() < config_.rxSlots);
  auto position = std::lower_bound(residentRx_.begin(), residentRx_.end(), rxOffsets_[slot],
      [&](uint32_t existing, uint64_t value) {
        ++counters_.rxScanSteps;
        return rxOffsets_[existing] < value;
      });
  residentRx_.insert(position, slot);
}
void Core::removeRx(uint32_t slot) noexcept {
  auto position = std::lower_bound(residentRx_.begin(), residentRx_.end(), rxOffsets_[slot],
      [&](uint32_t existing, uint64_t value) { return rxOffsets_[existing] < value; });
  while (position != residentRx_.end() && rxOffsets_[*position] == rxOffsets_[slot]) {
    if (*position == slot) { residentRx_.erase(position); return; }
    ++position;
  }
  assert(false && "resident RX slot missing");
}
void Core::repostReleased() noexcept {
  // Avoid the receive-batch stack frame on the common empty polling path.
  // Keep retries when a previous receiveBatch was entirely unposted. A release
  // racing this snapshot is consumed by the next progress call or the final
  // arm-and-drain in endProgressBatch(), with the existing eventfd handshake.
  if (pendingReposts_.empty() &&
      resources_->releaseHead.load(std::memory_order_relaxed) == UINT32_MAX)
    return;
  repostReleasedSlots();
}
// See pumpSend(): cold storage here is not initialized, but its large stack
// frame still must not be entered on every empty CQ poll.
[[gnu::noinline]] void Core::repostReleasedSlots() noexcept {
  collectReleased();
  ReceiveRequest requests[kPostBatch];
  while (!pendingReposts_.empty()) {
    size_t n = 0;
    // Build from the tail. Entirely unposted lists remain queued for retry.
    while (n < config_.batchSize && n < pendingReposts_.size()) {
      const auto i = pendingReposts_[pendingReposts_.size() - 1 - n];
      ++counters_.rxScanSteps;
      const auto state = config_.transferMode == TransferMode::Send
          ? resources_->rx[i].load(std::memory_order_relaxed) : controlState_[i];
      if (state != kReleased) {
        pendingReposts_.erase(pendingReposts_.end() - 1 - n);
        repostQueued_[i] = false;
        continue;
      }
      if (rxGenerations_[i] == (UINT64_MAX >> 16)) { fail(Status::ProtocolError); return; }
      const uint64_t receiveId = ((rxGenerations_[i] + 1) << 16) | i;
      requests[n++] = {receiveId,
          config_.transferMode == TransferMode::Send ? resources_->slot(i, true) : resources_->control(i, true),
          config_.transferMode == TransferMode::Send
              ? std::min(config_.slotBytes, config_.sendChunkBytes) + kWireHeader : kControlBytes};
    }
    if (!n) continue;
    ++counters_.receiveBatchPosts;
    auto result = resources_->provider->receiveBatch(requests, n);
    if (result == PostResult::Unposted) return;
    if (result == PostResult::Uncertain) {
      ++counters_.uncertainPosts;
      fail(Status::ProviderError);
      return;
    }
    for (size_t j = 0; j < n; ++j) {
      const size_t slot = requests[j].id & 65535;
      rxGenerations_[slot] = requests[j].id >> 16;
      if (config_.transferMode == TransferMode::Send) resources_->rx[slot].store(kPosted, std::memory_order_relaxed);
      else controlState_[slot] = kPosted;
      repostQueued_[slot] = false;
    }
    pendingReposts_.resize(pendingReposts_.size() - n);
    counters_.receivePosts += n;
  }
}
Core::ProgressBatch::ProgressBatch(Core& core) noexcept : core_(
    core.state_ == State::Ready || core.state_ == State::Draining ? &core : nullptr) {
  if (core_) core_->beginProgressBatch();
}
Core::ProgressBatch::~ProgressBatch() {
  if (core_) core_->endProgressBatch();
}
void Core::beginProgressBatch() noexcept {
  assertOwner();
  if (progressBatchDepth_++) return;
  // With no outstanding lease, all previous publications were already
  // acquired by collectReleased. A late producer may still finish its false
  // RMW/eventfd write, but cannot publish another node. Keep the RMW if a lease
  // exists, or an earlier final drain left the notification armed.
  // A store must not replace this acquire/release handshake with a producer.
  if (resources_->outstandingRxLeases ||
      resources_->releaseArmed.load(std::memory_order_relaxed))
    resources_->releaseArmed.exchange(false, std::memory_order_acq_rel);
  if (resources_->releaseWakeups.load(std::memory_order_acquire) != releaseDrained_)
    consumeReleaseEvents();
}
void Core::endProgressBatch() noexcept {
  assertOwner();
  assert(progressBatchDepth_);
  if (progressBatchDepth_ == 1) {
    // Only an outstanding lease can publish new work after this scope. Its
    // producer before the RMW: acquire its queue publication. Producer after:
    // it observes true and writes eventfd. Keep the final drain in either case;
    // pending reposts or bulk control work need retries without a live lease.
    if (resources_->outstandingRxLeases)
      resources_->releaseArmed.exchange(true, std::memory_order_acq_rel);
    if (state_ == State::Ready || state_ == State::Draining) {
      repostReleased();
      // A last release may unblock a READ or return WRITE_IMM credit even if
      // no later CQE exists. Keep depth=1 through this drain: callbacks can
      // reenter progress, but must not disarm the outer scope's final arm.
      if (config_.transferMode != TransferMode::Send) pumpBulk();
    }
  }
  --progressBatchDepth_;
}
size_t Core::progress(size_t budget) noexcept {
  assertOwner();
  if (state_ != State::Ready && state_ != State::Draining)
    return 0;
  // An enclosing owner scope stays alive through this synchronous call and
  // its callbacks. Do not charge every poll another depth update/guard pair.
  if (progressBatchDepth_) return progressInBatch(budget);
  ProgressBatch batch(*this);
  return progressInBatch(budget);
}
size_t Core::progressInBatch(size_t budget) noexcept {
  // Native and fake providers overwrite the returned prefix. Empty polling
  // therefore needs no array initialization. Keep recursive progress separate
  // so it cannot overwrite CQEs still owned by the enclosing invocation.
  if (!budget) return progressWithCompletions(0, nullptr);
  if (completionScratchInUse_) return progressReentrant(budget);
  completionScratchInUse_ = true;
  const auto done = progressWithCompletions(budget, completionScratch_.data());
  completionScratchInUse_ = false;
  return done;
}
// Keep recursive scratch initialization off the normal polling path. An
// optional<array> lets the compiler hoist that initialization unconditionally.
[[gnu::noinline]] size_t Core::progressReentrant(size_t budget) noexcept {
  Completion completions[kPollBatch];
  return progressWithCompletions(budget, completions);
}
size_t Core::progressWithCompletions(
    size_t budget, Completion* completions) noexcept {
  repostReleased();
  pump();
  size_t done = 0;
  while (done < budget &&
         (state_ == State::Ready || state_ == State::Draining)) {
    size_t wanted = std::min(kPollBatch, budget - done);
    ++counters_.pollCalls;
    int n = resources_->provider->poll(completions, wanted);
    if (n < 0 || size_t(n) > wanted) {
      fail(Status::ProviderError);
      break;
    }
    if (!n) {
      ++counters_.emptyPolls;
      break;
    }
    done += size_t(n);
    for (int i = 0; i < n; ++i) {
      complete(completions[i]);
      if (state_ == State::Failed)
        break;
    }
    // The already-polled CQ prefix can trigger several writes from completion
    // and receive callbacks. Queue those writes in order and use the existing
    // pump immediately below, rather than posting/signaling one tail per
    // callback. Never extend this scope across a poll or an owner yield.
    // Callbacks are noexcept. Nested progress keeps its own prior value and
    // still pumps at entry, so explicitly requested progress is never delayed.
    const bool previousDeferral = deferCallbackWritePump_;
    deferCallbackWritePump_ = config_.callbackBatchWrites;
    finish();
    deliver();
    deferCallbackWritePump_ = previousDeferral;
    repostReleased();
    pump();
  }
  return done;
}
void Core::complete(const Completion& raw) noexcept {
  auto c = raw;
  if (c.receive) {
    const size_t slot = c.id & 65535;
    if (slot >= config_.rxSlots || (c.id >> 16) != rxGenerations_[slot]) {
      fail(Status::ProtocolError); return;
    }
    c.id = slot;
  }
  if (config_.transferMode != TransferMode::Send) { completeBulk(c); return; }
  if (c.receive) {
    ++counters_.receiveCqes;
    if (c.id >= config_.rxSlots || resources_->rx[c.id].load(std::memory_order_relaxed) != kPosted ||
        !c.success || c.bytes < kWireHeader ||
        c.bytes > kWireHeader + resources_->rxCapacity) {
      fail(c.success ? Status::ProtocolError : Status::ProviderError);
      return;
    }
    auto* header = resources_->slot(uint32_t(c.id), true);
    uint32_t size = get32(header + 4);
    uint64_t offset = get64(header + 8);
    uint64_t flags = get64(header + 16);
    if (get32(header) != kDataMagic || size != c.bytes - kWireHeader ||
        flags > 1 || (flags == 0 && !size) || (flags == 1 && size) ||
        offset < receiveOffset_ || size > UINT64_MAX - offset) {
      fail(Status::ProtocolError);
      return;
    }
    // Resident ranges are ordered by byte offset, independently of CQ order.
    if (overlapsRx(offset, size)) { fail(Status::ProtocolError); return; }
    rxOffsets_[c.id] = offset;
    rxLengths_[c.id] = size;
    rxFlags_[c.id] = uint8_t(flags);
    insertRx(uint32_t(c.id));
    resources_->rx[c.id].store(kReady, std::memory_order_relaxed);
    ++readyCount_;
    counters_.wireRxBytes += c.bytes;
  } else {
    ++counters_.sendCqes;
    if (finPosted_ && c.id == finId_) {
      if (!c.success) {
        fail(Status::ProviderError);
        return;
      }
      resources_->txSafe[finLease_.slot_].store(true, std::memory_order_release);
      finLease_.reset();
      if (peerFin_) finishPeerFin();
      else state_ = State::Closed;
      return;
    }
    const auto completedSlot = c.id & 65535;
    if (completedSlot >= flights_.size()) { fail(Status::ProtocolError); return; }
    auto& completed = flights_[completedSlot];
    if (!completed.active || completed.id != c.id) { fail(Status::ProtocolError); return; }
    // Error CQEs for unsignaled WRs never authorize releasing their prefix.
    if (!c.success) { fail(Status::ProviderError); return; }
    if (!completed.signaled) { fail(Status::ProtocolError); return; }
    for (auto index = uint32_t(completed.groupFirst & 65535); index != UINT32_MAX;) {
      auto& flight = flights_[index];
      assert(flight.active);
      const auto next = flight.groupNext;
      auto finishPart = [](Part& part, size_t bytes) {
        part.completedBytes += bytes;
        part.completed = part.completedBytes == part.lease.size();
        part.successful = part.completed;
      };
      if (flight.gatherCount) {
        auto* gathered = sendGather_.data() + size_t(index) * config_.sendGatherParts;
        for (size_t j = 0; j < flight.gatherCount; ++j)
          finishPart(*gathered[j].part, gathered[j].bytes);
      } else {
        finishPart(*flight.part, flight.bytes);
      }
      flight.active = false;
      freeFlights_.push_back(index);
      index = next;
    }
    return;
  }
}
bool Core::hasContiguousRead() const noexcept {
  assertOwner();
  if (!read_ || !readyCount_ || residentRx_.empty() ||
      (state_ != State::Ready && state_ != State::Draining)) return false;
  const auto slot = residentRx_.front();
  return rxOffsets_[slot] == receiveOffset_ && !rxFlags_[slot] &&
      resources_->rx[slot].load(std::memory_order_relaxed) == kReady;
}
void Core::deliver() noexcept {
  if (dispatching_ || !read_ || !readyCount_ || (state_ != State::Ready && state_ != State::Draining))
    return;
  dispatching_ = true;
  while (read_ && readyCount_ && (state_ == State::Ready || state_ == State::Draining)) {
    assert(!residentRx_.empty());
    ++counters_.rxScanSteps;
    const auto slot = residentRx_.front();
    if (rxOffsets_[slot] != receiveOffset_ || resources_->rx[slot].load(std::memory_order_relaxed) != kReady)
      break;
    residentRx_.erase(residentRx_.begin());
    --readyCount_;
    if (rxFlags_[slot] == 1) {
      // Preserve the pre-batching order: responses queued by preceding data
      // or write callbacks must be offered to the provider before peer FIN
      // forbids new SENDs. Unposted tails keep their existing cancellation
      // semantics; uncertain submissions retain their leases on failure.
      if (callbackWritePumpPending_) {
        pump();
        if (state_ != State::Ready && state_ != State::Draining)
          break;
      }
      resources_->rx[slot].store(kReleased, std::memory_order_relaxed);
      // Remote stream completion says nothing about the order in which our
      // provider exposes local TX CQEs. Keep the leases and write callbacks
      // alive until those CQEs arrive (or the owner's drain timeout expires).
      peerFin_ = true;
      resources_->acceptTx.store(false, std::memory_order_release);
      state_ = State::Draining;
      read_ = nullptr;
      break;
    }
    auto n = rxLengths_[slot];
    receiveOffset_ += n;
    counters_.appRxBytes += n;
    resources_->rx[slot].store(kHeld, std::memory_order_relaxed);
    ++resources_->outstandingRxLeases;
    assert(resources_->outstandingRxLeases <= config_.rxSlots);
    Lease lease(resources_, slot, true, n);
    read_(readContext_, std::move(lease));
  }
  dispatching_ = false;
}
void Core::finish() noexcept {
  if (state_ != State::Ready && state_ != State::Draining)
    return;
  while (count_) {
    auto& op = operations_[head_];
    // Completion is monotonic, even when CQEs arrive out of order. A later
    // progress call need not revisit the prefix already known to be complete.
    while (op.nextIncompletePart < op.count) {
      const auto& part = operationPart(op, op.nextIncompletePart);
      if (!part.completed || !part.successful) return;
      ++op.nextIncompletePart;
    }
    auto cb = op.callback;
    auto ctx = op.context;
    auto bytes = op.bytes;
    if (resources_->pool) {
      // Global pool slots have a separate allocation and DMA quarantine
      // contract. Preserve Lease::reset's full release path for them.
      for (size_t i = 0; i < op.count; ++i) {
        resources_->txSafe[operationPart(op, i).lease.slot_].store(true, std::memory_order_release);
        operationPart(op, i).lease.reset();
      }
    } else {
      // These Parts are all successfully complete and use this connection's
      // private TX arena. Return adjacent same-word slots with one bitmap RMW
      // instead of one per Part. No allocation, callback, or deferred publish.
      size_t word = FreeSlotBitmap::npos;
      uint64_t mask = 0;
      for (size_t i = 0; i < op.count; ++i) {
        auto& lease = operationPart(op, i).lease;
        const auto slot = lease.slot_;
        const size_t nextWord = slot / 64;
        if (mask && nextWord != word) {
          resources_->freeTx.releaseMask(word, mask);
          mask = 0;
        }
        word = nextWord;
        assert(lease.resources_.get() == resources_.get() && !lease.receive_);
        resources_->tx[slot].store(kFree, std::memory_order_release);
        lease.resources_.reset();
        lease.length_ = lease.offset_ = 0;
        mask |= uint64_t{1} << (slot % 64);
      }
      // Publish only after the lease/state cleanup, and before writeDone may
      // synchronously reacquire every slot. Other CPU workers may acquire the
      // published words while this owner finishes the remaining ones.
      if (mask) resources_->freeTx.releaseMask(word, mask);
    }
    assert(retainedWriteSlots_ >= op.count);
    retainedWriteSlots_ -= op.count;
    op.active = false;
    op.callback = nullptr;
    head_ = (head_ + 1) % operations_.size();
    --count_;
    buffered_ -= bytes;
    counters_.appTxBytes += bytes;
    ++counters_.writeSuccesses;
    if (cb)
      cb(ctx, {Status::Ok, bytes});
    if (state_ == State::Closed || state_ == State::Failed)
      return;
  }
}
void Core::fail(Status status) noexcept {
  if (status == Status::ProtocolError)
    ++counters_.protocolErrors;
  close(status);
  state_ = State::Failed;
  auto cb = error_;
  error_ = nullptr;
  read_ = nullptr;
  if (cb)
    cb(readContext_, status);
}
void Core::close(Status reason) noexcept {
  if (state_ == State::Retired || state_ == State::Closed ||
      state_ == State::Failed)
    return;
  state_ = State::Closed;
  resources_->acceptTx.store(false, std::memory_order_release);
  read_ = nullptr;
  for (size_t o = 0; o < count_; ++o) {
    auto& op = operations_[(head_ + o) % operations_.size()];
    if (op.cancelled)
      continue;
    op.cancelled = true;
    size_t prefix = 0;
    for (size_t p = 0; p < op.count; ++p) {
      auto& part = operationPart(op, p);
      if (!part.completed || !part.successful)
        break;
      prefix += part.lease.size();
    }
    auto cb = op.callback;
    op.callback = nullptr;
    ++counters_.writeErrors;
    if (cb)
      cb(op.context, {reason, prefix});
  }
  buffered_ = 0;
}
void Core::drain() noexcept {
  assertOwner();
  if (state_ != State::Ready)
    return;
  resources_->acceptTx.store(false, std::memory_order_release);
  state_ = State::Draining;
  if (config_.transferMode == TransferMode::Send) read_ = nullptr;
}
bool Core::retireResources(
    const std::shared_ptr<Resources>& r, bool* retryReady) noexcept {
  if (retryReady) *retryReady = false;
  if (r->retired.load(std::memory_order_acquire))
    return true;
  if (!r->provider->retire()) {
    if (retryReady) *retryReady = r->provider->retirementRetryReady();
    if (r->pool && !r->windowQuarantined) {
      r->pool->quarantineWindow(r->window);
      r->windowQuarantined = true;
    }
    return false;
  }
  r->retired.store(true, std::memory_order_release);
  return true;
}
bool Core::retire() noexcept {
  if (state_ == State::Ready || state_ == State::Draining)
    return false;
  if (!retireResources(resources_))
    return false;
  for (auto& part : parts_) part.lease.reset();
  for (auto& op : operations_) op.active = false;
  count_ = 0;
  retainedWriteSlots_ = 0;
  finLease_.reset();
  state_ = State::Retired;
  return true;
}
bool Core::idle() const noexcept {
  if (count_ || read_)
    return false;
  for (auto& s : resources_->rx)
    if (s.load(std::memory_order_relaxed) != kPosted &&
        s.load(std::memory_order_relaxed) != kFree)
      return false;
  for (auto& s : resources_->tx)
    if (s.load() != kFree)
      return false;
  return true;
}
size_t Core::reservedBytes() const noexcept {
  return resources_->bytes;
}
MemoryAllocationInfo Core::memoryInfo() const noexcept {
  return resources_->pool ? resources_->pool->memoryInfo() : resources_->memory.info();
}
size_t Core::retainedWriteBytes() const noexcept {
  return (retainedWriteSlots_ + size_t(bool(finLease_))) * resources_->stride;
}
void Core::consumeReleaseEvents() noexcept {
  // Capture before draining: a later publication remains visible next time,
  // even if its eventfd write raced the last EAGAIN from this drain.
  const auto published = resources_->releaseWakeups.load(std::memory_order_acquire);
  ++counters_.releaseDrainCalls;
  eventfd_t wakes;
  while (eventfd_read(resources_->releaseFd, &wakes) == 0) {}
  releaseDrained_ = published;
}
int Core::releaseFd() const noexcept {
  return resources_->releaseFd;
}
int Core::asyncFd() const noexcept {
  return resources_->provider->asyncFd();
}
bool Core::consumeAsyncEvents() noexcept {
  ++counters_.asyncEventCalls;
  if (resources_->provider->consumeAsyncEvents())
    return true;
  fail(Status::ProviderError);
  return false;
}
int Core::eventFd() const noexcept {
  return resources_->provider->eventFd();
}
bool Core::consumeEvents() noexcept {
  ++counters_.cqEventCalls;
  if (resources_->provider->consumeEvents())
    return true;
  fail(Status::ProviderError);
  return false;
}
bool Core::arm() noexcept {
  ++counters_.cqArmCalls;
  if (resources_->provider->arm())
    return true;
  fail(Status::ProviderError);
  return false;
}

struct RetirementService::Entry {
  std::atomic<uint8_t> state{0}; // free, reserved, published, retiring
  std::shared_ptr<Resources> resources;
  // Worker-only; cleared before publishing this slot as free for reuse.
  std::chrono::steady_clock::time_point retryAfter{};
};
RetirementService::RetirementService(size_t n)
    : entries_(new Entry[n]), capacity_(n), worker_([this] {
        using Clock = std::chrono::steady_clock;
        constexpr auto backoff = std::chrono::milliseconds(2);
        constexpr auto turnBudget = std::chrono::microseconds(250);
        constexpr size_t callsPerTurn = 32;
        size_t cursor = 0;
        while (!stop_.load(std::memory_order_acquire)) {
          const auto turnBegin = Clock::now();
          auto earliestRetry = turnBegin + backoff;
          size_t calls = 0, skipped = 0;
          while (skipped < capacity_ && calls < callsPerTurn &&
                 Clock::now() - turnBegin < turnBudget &&
                 !stop_.load(std::memory_order_acquire)) {
            auto& e = entries_[cursor];
            cursor = (cursor + 1) % capacity_;
            auto state = e.state.load(std::memory_order_acquire);
            if (state < 2) {
              ++skipped;
              continue;
            }
            const auto now = Clock::now();
            if (now < e.retryAfter) {
              earliestRetry = std::min(earliestRetry, e.retryAfter);
              ++skipped;
              continue;
            }
            skipped = 0;
            ++calls;
            e.state.store(3, std::memory_order_release);
            // Queue retirement does not free arena memory while an application
            // IOBuf or serializer factory still holds it. Keep admission charged
            // until this entry is the final owner. retireResources() is a cheap
            // atomic check after the first successful driver retirement.
            bool retryReady = false;
            const bool retired = Core::retireResources(e.resources, &retryReady);
            if (retired && e.resources.use_count() == 1) {
              e.resources.reset();
              e.retryAfter = {};
              e.state.store(0, std::memory_order_release);
            } else if (!retired && retryReady) {
              // Revisit after other entries; completed providers with external
              // leases still take the no-progress backoff below.
              e.retryAfter = {};
            } else {
              e.retryAfter = Clock::now() + backoff;
              earliestRetry = std::min(earliestRetry, e.retryAfter);
            }
          }
          if (stop_.load(std::memory_order_acquire))
            break;
          // Check budgets between Provider::retire() calls, not inside one
          // provider turn or a blocking SDK call. Preserve cursor across yields.
          if (skipped < capacity_)
            std::this_thread::yield();
          else
            std::this_thread::sleep_until(earliestRetry);
        }
      }) {}
RetirementService::~RetirementService() {
  stop_.store(true, std::memory_order_release);
  worker_.join();
}
size_t RetirementService::reserve() {
  for (size_t i = 0; i < capacity_; ++i) {
    uint8_t free = 0;
    if (entries_[i].state.compare_exchange_strong(free, 1))
      return i;
  }
  throw std::runtime_error("URMA retirement capacity exhausted");
}
void RetirementService::releaseReservation(size_t id) noexcept {
  assert(id < capacity_);
  entries_[id].state.store(0, std::memory_order_release);
}
void RetirementService::submit(
    size_t id, std::shared_ptr<Resources> r) noexcept {
  assert(id < capacity_ && entries_[id].state.load() == 1);
  entries_[id].resources = std::move(r);
  entries_[id].state.store(2, std::memory_order_release);
}
size_t RetirementService::quarantined() const noexcept {
  size_t n = 0;
  for (size_t i = 0; i < capacity_; ++i)
    n += entries_[i].state.load(std::memory_order_acquire) >= 2;
  return n;
}
} // namespace apache::thrift::urmalab
