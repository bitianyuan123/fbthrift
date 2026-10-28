/* SPDX-License-Identifier: Apache-2.0 */
#include "UrmaAsyncTransport.h"
#include <urmalab/FreeSlotBitmap.h>

#include <sys/timerfd.h>
#include <boost/intrusive/list.hpp>
#include <boost/intrusive/set.hpp>
#include <folly/io/async/EventBaseLocal.h>
#include <unistd.h>
#include <algorithm>
#include <cassert>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <memory_resource>
#include <stdexcept>

namespace apache::thrift::urmalab {
namespace {
uint64_t monotonicNs() noexcept {
  timespec value{};
  clock_gettime(CLOCK_MONOTONIC, &value);
  return uint64_t(value.tv_sec) * 1000000000 + value.tv_nsec;
}
} // namespace

UrmaAsyncTransport::TimerFd::TimerFd(bool enabled)
    : fd(enabled ? timerfd_create(CLOCK_MONOTONIC, TFD_NONBLOCK | TFD_CLOEXEC)
                 : -1) {
  if (enabled && fd < 0) {
    throw std::runtime_error("URMA polling timerfd creation failed");
  }
}
UrmaAsyncTransport::TimerFd::~TimerFd() {
  if (fd >= 0)
    ::close(fd);
}
// Each node is allocated once at connection construction. The intrusive tree
// changes deadlines without allocation; the list supplies a live accounting
// owner for a stale wake after cancellation removed the final pending deadline.
struct UrmaAsyncTransport::SharedPollTimerNode {
  explicit SharedPollTimerNode(UrmaAsyncTransport* value) : owner(value) {}
  UrmaAsyncTransport* owner;
  uint64_t deadline{0};
  boost::intrusive::set_member_hook<> pendingHook;
  boost::intrusive::list_member_hook<> registeredHook;
};

class UrmaAsyncTransport::SharedPollTimer final
    : private folly::EventHandler,
      private folly::EventBase::LoopCallback,
      public std::enable_shared_from_this<SharedPollTimer> {
  struct Earlier {
    bool operator()(const SharedPollTimerNode& a,
                    const SharedPollTimerNode& b) const noexcept {
      return a.deadline < b.deadline ||
          (a.deadline == b.deadline &&
           std::less<const SharedPollTimerNode*>{}(&a, &b));
    }
  };
  using Pending = boost::intrusive::set<
      SharedPollTimerNode,
      boost::intrusive::member_hook<SharedPollTimerNode,
          boost::intrusive::set_member_hook<>,
          &SharedPollTimerNode::pendingHook>,
      boost::intrusive::compare<Earlier>>;
  using Registered = boost::intrusive::list<
      SharedPollTimerNode,
      boost::intrusive::member_hook<SharedPollTimerNode,
          boost::intrusive::list_member_hook<>,
          &SharedPollTimerNode::registeredHook>>;

 public:
  static std::shared_ptr<SharedPollTimer> get(
      folly::EventBase& evb, uint32_t dispatchLimit) {
    // EventBaseLocal access is owner-thread-only. A weak value prevents an
    // idle registry from retaining the fd after its last connection detaches.
    static folly::EventBaseLocal<std::weak_ptr<SharedPollTimer>> owners;
    auto& weak = owners.try_emplace(evb);
    if (auto owner = weak.lock()) {
      if (owner->dispatchLimit_ != dispatchLimit)
        throw std::invalid_argument(
            "URMA shared timer owners on one EventBase require equal dispatch limits");
      return owner;
    }
    auto owner = std::shared_ptr<SharedPollTimer>(
        new SharedPollTimer(&evb, dispatchLimit));
    weak = owner;
    return owner;
  }
  ~SharedPollTimer() override {
    assert(pending_.empty() && registered_.empty());
    cancelContinuation();
    unregisterHandler();
  }
  void attach(SharedPollTimerNode& node) noexcept {
    assert(!node.registeredHook.is_linked());
    registered_.push_back(node);
  }
  void detach(SharedPollTimerNode& node) noexcept {
    cancel(node);
    registered_.erase(registered_.iterator_to(node));
  }
  void cancel(SharedPollTimerNode& node) noexcept {
    if (node.pendingHook.is_linked())
      pending_.erase(pending_.iterator_to(node));
    if (pending_.empty())
      cancelContinuation();
    // Keep an earlier kernel deadline. At most one stale wake is needed; this
    // avoids a cancel/re-arm syscall pair for every local-work wakeup. A new
    // earlier deadline still replaces it immediately in armNext().
  }
  void schedule(SharedPollTimerNode& node, uint64_t deadline) noexcept {
    // The caller owns this timer through sharedPollTimer_. Normal insertion
    // and arming invoke no user callbacks, so do not lock the weak owner on
    // every timer request. failPending() retains itself across error callbacks.
    cancel(node);
    node.deadline = deadline;
    pending_.insert(node);
    if (failed_)
      failPending();
    else if (!dispatching_)
      reconcileAfterLoop();
  }

 private:
  explicit SharedPollTimer(folly::EventBase* evb, uint32_t dispatchLimit)
      : folly::EventHandler(evb),
        ownerEventBase_(evb),
        dispatchLimit_(dispatchLimit) {
    changeHandlerFD(folly::NetworkSocket::fromFd(fd_.fd));
    if (!registerHandler(READ | PERSIST))
      throw std::runtime_error("URMA shared polling timer registration failed");
  }
  void failPending() noexcept {
    // An error callback may close the current transport and every other
    // registered owner. Retain the timer until the pending list is drained.
    // Its callers return immediately afterward without accessing members.
    auto keepAlive = shared_from_this();
    failed_ = true;
    cancelContinuation();
    unregisterHandler();
    while (!pending_.empty()) {
      auto* owner = pending_.begin()->owner;
      pending_.erase(pending_.begin());
      DestructorGuard guard(owner);
      owner->readError(Status::ProviderError);
      // The callback may have destroyed any other registered connection.
    }
  }
  void armNext() noexcept {
    if (pending_.empty() || failed_ || continuation_ != Continuation::None)
      return;
    auto& next = *pending_.begin();
    if (armedDeadline_ && armedDeadline_ <= next.deadline)
      return;
    itimerspec value{};
    value.it_value.tv_sec = next.deadline / 1000000000;
    value.it_value.tv_nsec = next.deadline % 1000000000;
    ++next.owner->pollTimerCounters_.settimeCalls;
    if (timerfd_settime(fd_.fd, TFD_TIMER_ABSTIME, &value, nullptr) != 0) {
      failPending();
      return;
    }
    armedDeadline_ = next.deadline;
  }
  enum class Continuation { None, AfterLoop, Dispatch };
  void cancelContinuation() noexcept {
    cancelLoopCallback();
    continuation_ = Continuation::None;
  }
  void reconcileAfterLoop() noexcept {
    if (pending_.empty() || failed_ || continuation_ != Continuation::None)
      return;
    // A deadline requested inside one drive may be canceled/replaced by a
    // later RPC callback in this iteration, or expire while that callback
    // runs. Arm once after all ordinary loop callbacks have finished. This
    // preserves the absolute deadline and avoids arming a temporary deadline
    // only to read its already-expired timer on the following iteration.
    continuation_ = Continuation::AfterLoop;
    ownerEventBase_->runAfterLoop(this);
  }
  void continueOrArm() noexcept {
    if (pending_.empty() || failed_)
      return;
    // Only replace an unnecessary *new* kernel round trip. An outstanding
    // physical deadline retains its normal read/cancellation semantics.
    if (!armedDeadline_ && pending_.begin()->deadline <= monotonicNs()) {
      // This runs after-loop. Dispatch on the next iteration so other normal
      // callbacks run between bounded batches of due owners.
      continuation_ = Continuation::Dispatch;
      ownerEventBase_->runInLoop(this, false);
    } else {
      armNext();
    }
  }
  void runLoopCallback() noexcept override {
    auto keepAlive = shared_from_this();
    const auto stage = continuation_;
    continuation_ = Continuation::None;
    if (failed_ || pending_.empty())
      return;
    if (stage == Continuation::AfterLoop) {
      continueOrArm();
      return;
    }
    assert(stage == Continuation::Dispatch);
    ++pending_.begin()->owner->pollTimerCounters_.dueContinuations;
    dispatchDue(monotonicNs());
    reconcileAfterLoop();
  }
  void dispatchDue(uint64_t cutoff) noexcept {
    dispatching_ = true;
    // Fixed cutoff + count budget: a callback cannot repeatedly reschedule
    // itself inside this batch, nor can a large idle connection set monopolize
    // one event-loop turn. Callback-owned nodes may be destroyed by drive().
    for (size_t dispatched = 0; dispatched < dispatchLimit_ && !pending_.empty() &&
         pending_.begin()->deadline <= cutoff; ++dispatched) {
      auto* owner = pending_.begin()->owner;
      pending_.erase(pending_.begin());
      ++owner->pollTimerCounters_.dispatches;
      // The first dispatch follows this batch's fresh cutoff without another
      // owner callback in between. Reuse it as that turn's start observation;
      // it starts the budget slightly earlier, never later. Later owners need
      // fresh timestamps because preceding drive callbacks can take time.
      if (!dispatched) {
        ++owner->pollTimerCounters_.dispatchClockReuses;
        owner->drive(5, cutoff);
      } else {
        owner->drive(5);
      }
    }
    dispatching_ = false;
  }
  void handlerReady(uint16_t) noexcept override {
    auto keepAlive = shared_from_this();
    if (dispatching_ || registered_.empty())
      return;
    auto* charged = pending_.empty() ? registered_.front().owner
                                    : pending_.begin()->owner;
    uint64_t expirations;
    ssize_t bytes;
    do {
      ++charged->pollTimerCounters_.readCalls;
      bytes = ::read(fd_.fd, &expirations, sizeof(expirations));
    } while (bytes < 0 && errno == EINTR);
    if (bytes < 0 && errno == EAGAIN)
      return; // A queued readiness callback can survive an earlier re-arm.
    if (bytes != sizeof(expirations)) {
      failPending();
      return;
    }
    ++charged->pollTimerCounters_.readEvents;
    armedDeadline_ = 0;
    cancelContinuation();
    const auto cutoff = monotonicNs();
    if (pending_.empty() || pending_.begin()->deadline > cutoff)
      ++charged->pollTimerCounters_.staleWakeups;
    dispatchDue(cutoff);
    reconcileAfterLoop();
  }
  TimerFd fd_;
  folly::EventBase* const ownerEventBase_;
  const uint32_t dispatchLimit_;
  Pending pending_;
  Registered registered_;
  uint64_t armedDeadline_{0};
  Continuation continuation_{Continuation::None};
  bool dispatching_{false}, failed_{false};
};

// takeOwnership(PMR) places its node + SharedInfo in one allocation. Pair that
// allocation with the lease so one bitmap admission covers both lifetimes.
// A slot stays charged until PMR deallocation, even when its data was released
// earlier by unshare()/coalesce() while the original IOBuf node remains alive.
class UrmaAsyncTransport::MetadataPool final
    : public std::enable_shared_from_this<MetadataPool> {
  struct Slot final : std::pmr::memory_resource {
    Lease lease;
    MetadataPool* pool{nullptr};
    std::shared_ptr<MetadataPool> owner;
    bool constructing{false}, allocated{false};
    alignas(std::max_align_t) std::array<std::byte, 512> data;

    void* do_allocate(size_t bytes, size_t align) override {
      if (allocated || bytes > data.size() || align > alignof(std::max_align_t))
        throw std::bad_alloc();
      allocated = true;
      return data.data();
    }
    void do_deallocate(void* p, size_t, size_t) override {
      if (p != data.data() || !allocated)
        std::terminate();
      allocated = false;
      // If construction rolls back, wrap() still owns the slot and lease.
      // Do not publish it to another producer until that catch has finished.
      if (!constructing)
        pool->returnSlot(*this);
    }
    bool do_is_equal(const std::pmr::memory_resource& other) const noexcept override {
      return this == &other;
    }
  };

 public:
  explicit MetadataPool(size_t n)
      : slots_(n * 2), freeSlots_(n * 2) {
    for (auto& slot : slots_)
      slot.pool = this;
  }
  std::unique_ptr<folly::IOBuf> wrap(Lease&& lease, bool empty = false) {
    const auto index = freeSlots_.acquire();
    if (index == FreeSlotBitmap::npos)
      throw std::bad_alloc();
    auto& slot = slots_[index];
    slot.owner = shared_from_this();
    slot.lease = std::move(lease);
    slot.constructing = true;
    try {
      auto buffer = folly::IOBuf::takeOwnership(
          &slot,
          const_cast<std::byte*>(slot.lease.data()),
          slot.lease.capacity(),
          0,
          empty ? 0 : slot.lease.size(),
          release,
          &slot,
          false);
      slot.constructing = false;
      return buffer;
    } catch (...) {
      slot.constructing = false;
      returnSlot(slot);
      throw;
    }
  }
  bool owns(const folly::IOBuf& buffer) const noexcept {
    if (buffer.getFreeFn() != release || !buffer.getUserData())
      return false;
    auto* slot = static_cast<Slot*>(buffer.getUserData());
    return slot->pool == this && bool(slot->lease) &&
        slot->lease.mutableData() != nullptr && !buffer.isSharedOne();
  }
  Lease take(folly::IOBuf& buffer) noexcept {
    assert(owns(buffer));
    auto* h = static_cast<Slot*>(buffer.getUserData());
    size_t offset = size_t(
        buffer.data() - reinterpret_cast<const uint8_t*>(h->lease.data()));
    bool resized = h->lease.resize(offset + buffer.length());
    bool trimmed = h->lease.trimStart(offset);
    assert(resized && trimmed);
    return std::move(h->lease);
  }

 private:
  static void release(void*, void* context) {
    auto& lease = static_cast<Slot*>(context)->lease;
    // writeChain may already have moved this TX lease into Core. Retained RX
    // payloads and unsent TX buffers still perform their real final release.
    if (lease)
      lease.reset();
  }
  void returnSlot(Slot& slot) noexcept {
    assert(!slot.allocated);
    auto keepAlive = std::move(slot.owner);
    // The payload callback normally released this lease already. Keep the
    // fallback for construction rollback without another empty reset call.
    if (slot.lease)
      slot.lease.reset();
    freeSlots_.release(size_t(&slot - slots_.data()));
    // No slot access after publication: a producer can immediately reuse it.
  }
  std::vector<Slot> slots_;
  FreeSlotBitmap freeSlots_;
};

UrmaAsyncTransport::Watcher::Watcher(
    UrmaAsyncTransport* o, folly::EventBase* evb, int fd, int kind)
    : folly::EventHandler(evb, folly::NetworkSocket::fromFd(fd)),
      owner_(o),
      kind_(kind) {}
void UrmaAsyncTransport::Watcher::handlerReady(uint16_t) noexcept {
  owner_->drive(kind_);
}
UrmaAsyncTransport::RetirementGuard::RetirementGuard(
    std::shared_ptr<RetirementService> s,
    std::shared_ptr<Resources> r,
    std::optional<size_t> reserved)
    : service(std::move(s)),
      slot(reserved ? *reserved : service->reserve()),
      resources(std::move(r)) {}
UrmaAsyncTransport::RetirementGuard::~RetirementGuard() {
  service->submit(slot, std::move(resources));
}
UrmaAsyncTransport::UrmaAsyncTransport(
    folly::EventBase* evb,
    std::unique_ptr<Core> core,
    std::shared_ptr<RetirementService> retirement,
    folly::SocketAddress local,
    folly::SocketAddress peer,
    bool strict,
    std::optional<size_t> reservedRetirementSlot,
    PollingConfig polling,
    bool yieldAfterRx,
    uint32_t sharedTimerDispatchLimit)
    : folly::AsyncTimeout(evb),
      retirementGuard_(
          std::move(retirement), core->resources(), reservedRetirementSlot),
      core_(std::move(core)),
      metadata_(std::make_shared<MetadataPool>(
          size_t(core_->config().txSlots) + core_->config().rxSlots)),
      eventBase_(evb),
      local_(std::move(local)),
      peer_(std::move(peer)),
      pending_(core_->config().maxWrites),
      stagingLeases_(core_->config().txSlots),
      stagingNext_(core_->config().txSlots, UINT32_MAX),
      cqWatcher_(this, evb, core_->eventFd(), 1),
      releaseWatcher_(this, evb, core_->releaseFd(), 4),
      asyncWatcher_(this, evb, core_->asyncFd(), 2),
      pollTimerFd_(!polling.sharedPollTimer),
      timerWatcher_(this, evb, pollTimerFd_.fd, 3),
      polling_(polling),
      strictZeroCopy_(strict),
      yieldAfterRx_(yieldAfterRx),
      sharedTimerDispatchLimit_(sharedTimerDispatchLimit) {
  if (!sharedTimerDispatchLimit_ || sharedTimerDispatchLimit_ > 16)
    throw std::invalid_argument("URMA shared timer dispatch limit must be 1..16");
  if (!evb || core_->state() != State::Ready)
    throw std::invalid_argument(
        "UrmaAsyncTransport requires connected Core and owner EventBase");
  assertOwner();
  freePending_.reserve(pending_.size());
  for (size_t i = pending_.size(); i > 0; --i)
    freePending_.push_back(i - 1);
  freeStaging_.reserve(stagingLeases_.size());
  for (size_t i = stagingLeases_.size(); i > 0; --i)
    freeStaging_.push_back(uint32_t(i - 1));
  core_->bindOwner();
  if ((polling_.config().usesCqEvents() && core_->eventFd() >= 0 &&
       !cqWatcher_.registerHandler(
           folly::EventHandler::READ | folly::EventHandler::PERSIST)) ||
      !releaseWatcher_.registerHandler(
          folly::EventHandler::READ | folly::EventHandler::PERSIST) ||
      (!polling_.config().sharedPollTimer &&
       !timerWatcher_.registerHandler(
           folly::EventHandler::READ | folly::EventHandler::PERSIST))) {
    throw std::runtime_error("URMA event registration failed");
  }
  if (core_->asyncFd() >= 0 &&
      !asyncWatcher_.registerHandler(
          folly::EventHandler::READ | folly::EventHandler::PERSIST))
    throw std::runtime_error("URMA async-event registration failed");
  factory_ = makeIOBufFactory();
  attachSharedPollTimer();
  core_->setReadCallback(nullptr, coreError, this);
  scheduleProgress();
}
UrmaAsyncTransport::~UrmaAsyncTransport() {
  closeNow();
  cqWatcher_.unregisterHandler();
  releaseWatcher_.unregisterHandler();
  asyncWatcher_.unregisterHandler();
  timerWatcher_.unregisterHandler();
}
void UrmaAsyncTransport::assertOwner() const {
  assert(eventBase_ && eventBase_->isInEventBaseThread());
}
std::unique_ptr<folly::IOBuf> UrmaAsyncTransport::allocateRegisteredIOBuf() {
  assertOwner();
  auto lease = core_->acquireTx();
  if (!lease)
    return nullptr;
  return metadata_->wrap(std::move(lease), true);
}
std::shared_ptr<folly::IOBufFactory> UrmaAsyncTransport::makeIOBufFactory() {
  if (factory_)
    return factory_;
  auto resources = core_->resources();
  auto metadata = metadata_;
  size_t capacity = core_->config().slotBytes;
  return std::make_shared<folly::IOBufFactory>([resources =
                                                    std::move(resources),
                                                metadata = std::move(metadata),
                                                capacity](size_t size) {
    if (size > capacity)
      throw std::length_error("registered IOBuf exceeds configured slotBytes");
    auto lease = Core::acquireTx(resources);
    if (!lease)
      throw std::bad_alloc();
    return metadata->wrap(std::move(lease), true);
  });
}
Lease UrmaAsyncTransport::acquireRegisteredLease() noexcept {
  assertOwner();
  return core_->acquireTx();
}
folly::AsyncSocketException UrmaAsyncTransport::exception(Status status) {
  using Ex = folly::AsyncSocketException;
  auto type = status == Status::TimedOut                        ? Ex::TIMED_OUT
      : status == Status::Closed || status == Status::Cancelled ? Ex::NOT_OPEN
      : status == Status::Exhausted ? Ex::INTERNAL_ERROR
                                    : Ex::CORRUPTED_DATA;
  return Ex(type, "URMA transport status=" + std::to_string(unsigned(status)));
}
void UrmaAsyncTransport::reject(WriteCallback* cb, Status status) {
  if (cb)
    cb->writeErr(0, exception(status));
}
bool UrmaAsyncTransport::validFlags(folly::WriteFlags flags) const noexcept {
  // CORK is a hint; logical order is unchanged. Unsupported ancillary flags
  // must fail explicitly rather than silently alter caller semantics.
  return flags == folly::WriteFlags::NONE || flags == folly::WriteFlags::CORK;
}
UrmaAsyncTransport::PendingWrite* UrmaAsyncTransport::claimPending(WriteCallback* cb) {
  if (!good() || freePending_.empty())
    return nullptr;
  auto* p = &pending_[freePending_.back()];
  freePending_.pop_back();
  assert(!p->active && !p->leaseCount);
  p->active = true;
  p->owner = this;
  p->callback = cb;
  return p;
}
bool UrmaAsyncTransport::claimPendingLeases(
    PendingWrite* p, size_t count) noexcept {
  assert(p->active && !p->leaseCount && p->firstLease == UINT32_MAX);
  if (count > freeStaging_.size()) return false;
  uint32_t* link = &p->firstLease;
  for (size_t i = 0; i < count; ++i) {
    auto slot = freeStaging_.back();
    freeStaging_.pop_back();
    assert(!stagingLeases_[slot]);
    *link = slot;
    link = &stagingNext_[slot];
  }
  *link = UINT32_MAX;
  p->leaseCount = count;
  return true;
}
void UrmaAsyncTransport::releasePending(PendingWrite* p) noexcept {
  assert(p->active);
  auto slot = p->firstLease;
  for (size_t i = 0; i < p->leaseCount; ++i) {
    assert(slot < stagingLeases_.size());
    stagingLeases_[slot].reset();
    freeStaging_.push_back(slot);
    slot = stagingNext_[slot];
  }
  assert(slot == UINT32_MAX);
  p->firstLease = UINT32_MAX;
  p->leaseCount = 0;
  p->active = false;
  p->callback = nullptr;
  freePending_.push_back(size_t(p - pending_.data()));
}
UrmaAsyncTransport::PendingWrite* UrmaAsyncTransport::begin(WriteCallback* cb) {
  auto* p = claimPending(cb);
  if (!p) {
    reject(cb, good() ? Status::Exhausted : Status::Closed);
    return nullptr;
  }
  if (cb)
    cb->writeStarting();
  if (!good()) {
    releasePending(p);
    reject(cb, Status::Closed);
    return nullptr;
  }
  return p;
}
void UrmaAsyncTransport::writeDone(void* context, WriteResult result) noexcept {
  auto* p = static_cast<PendingWrite*>(context);
  auto* owner = p->owner;
  auto* cb = p->callback;
  owner->releasePending(p);
  owner->updateBufferState();
  if (!owner->core_->bufferedBytes() && !owner->gracefulGuard_)
    owner->cancelTimeout();
  if (cb) {
    if (result.status == Status::Ok)
      cb->writeSuccess();
    else
      cb->writeErr(result.bytes, exception(result.status));
  }
}
void UrmaAsyncTransport::writeRegistered(WriteCallback* cb, Lease&& lease) {
  DestructorGuard guard(this);
  assertOwner();
  auto* pending = begin(cb);
  if (!pending)
    return;
  core_->write(&lease, 1, writeDone, pending);
  updateBufferState();
  scheduleProgress();
}
void UrmaAsyncTransport::write(
    WriteCallback* cb,
    const void* data,
    size_t bytes,
    folly::WriteFlags flags) {
  iovec v{const_cast<void*>(data), bytes};
  writev(cb, &v, 1, flags);
}
void UrmaAsyncTransport::writev(
    WriteCallback* cb,
    const iovec* vectors,
    size_t count,
    folly::WriteFlags flags) {
  DestructorGuard guard(this);
  assertOwner();
  if (!validFlags(flags) || count > 64 || (!vectors && count) ||
      strictZeroCopy_) {
    reject(cb, Status::Invalid);
    return;
  }
  auto* pending = begin(cb);
  if (!pending)
    return;
  Span spans[64];
  for (size_t i = 0; i < count; ++i)
    spans[i] = {
        static_cast<const std::byte*>(vectors[i].iov_base), vectors[i].iov_len};
  core_->writeCopy(spans, count, writeDone, pending);
  updateBufferState();
  scheduleProgress();
}
void UrmaAsyncTransport::writeChain(
    WriteCallback* cb,
    std::unique_ptr<folly::IOBuf>&& buffer,
    folly::WriteFlags flags) {
  DestructorGuard guard(this);
  assertOwner();
  auto input = std::move(buffer);
  auto* release = cb ? cb->getReleaseIOBufCallback() : nullptr;
  auto rejectInput = [&](Status status) {
    if (release)
      release->releaseIOBuf(std::move(input));
    else
      input.reset();
    reject(cb, status);
  };
  if (!validFlags(flags)) {
    rejectInput(Status::Invalid);
    return;
  }
  size_t bytes = 0;
  bool registered = true;
  size_t count = 0;
  auto* node = input.get();
  if (node) {
    do {
      bytes += node->length();
      if (node->length()) {
        ++count;
        registered &= metadata_->owns(*node);
      }
      node = node->next();
    } while (node != input.get());
  }
  if (!bytes) {
    if (release)
      release->releaseIOBuf(std::move(input));
    else
      input.reset();
    if (cb)
      cb->writeSuccess();
    return;
  }
  registered &= release == nullptr;
  if (!registered && strictZeroCopy_) {
    rejectInput(Status::Invalid);
    return;
  }
  const size_t required =
      registered ? count : (bytes - 1) / core_->config().slotBytes + 1;
  if (required > core_->maxParts()) {
    rejectInput(Status::Exhausted);
    return;
  }
  PendingWrite* pending = claimPending(cb);
  if (!pending) {
    rejectInput(good() ? Status::Exhausted : Status::Closed);
    return;
  }
  if (!claimPendingLeases(pending, required)) {
    releasePending(pending);
    rejectInput(Status::Exhausted);
    return;
  }
  auto& leases = stagingLeases_;
  auto slot = pending->firstLease;
  if (registered) {
    node = input.get();
    do {
      if (node->length()) {
        leases[slot] = metadata_->take(*node);
        slot = stagingNext_[slot];
      }
      node = node->next();
    } while (node != input.get());
  } else {
    for (size_t i = 0; i < required; ++i) {
      leases[slot] = core_->acquireTx();
      if (!leases[slot]) {
        // The reserved suffix has no TX leases. Reclaim the partial input
        // and every node before releaseIOBuf can reenter and obtain newly
        // freed caller buffers; otherwise empty reservations could cause a
        // false staging-pool exhaustion in that nested write.
        releasePending(pending);
        if (release) {
          release->releaseIOBuf(std::move(input));
        } else {
          input.reset();
        }
        reject(cb, Status::Exhausted);
        return;
      }
      slot = stagingNext_[slot];
    }
    auto dst = pending->firstLease;
    size_t offset = 0;
    node = input.get();
    do {
      for (size_t src = 0; src < node->length();) {
        size_t n =
            std::min(node->length() - src, leases[dst].capacity() - offset);
        std::memcpy(leases[dst].mutableData() + offset, node->data() + src, n);
        core_->recordTxCopy(n);
        offset += n;
        src += n;
        leases[dst].resize(offset);
        if (offset == leases[dst].capacity()) {
          dst = stagingNext_[dst];
          offset = 0;
        }
      }
      node = node->next();
    } while (node != input.get());
  }
  // The direct path transfers sole pool ownership into Core. ReleaseIOBuf
  // callbacks use staging, so returned caller buffers are never still in DMA.
  if (release)
    release->releaseIOBuf(std::move(input));
  else
    input.reset();
  if (cb) {
    cb->writeStarting();
  }
  if (!good()) {
    writeDone(pending, {Status::Closed, 0});
    return;
  }
  // Core consumes every lease before any write callback. Keep the empty
  // staging nodes reserved until writeDone releases this operation; nested
  // writeStarting/releaseIOBuf callbacks must never share its live staging.
  // No pending/node access after the call: synchronous callbacks can reuse it.
  core_->writeInput(
      leases.data(), stagingNext_.data(), pending->firstLease, required,
      writeDone, pending);
  updateBufferState();
  scheduleProgress();
}
void UrmaAsyncTransport::setReadCB(ReadCallback* cb) {
  DestructorGuard guard(this);
  assertOwner();
  read_ = cb;
  if (pendingRead_)
    deliverRead();
  core_->setReadCallback(
      read_ && !pendingRead_ ? readDone : nullptr, coreError, this);
  scheduleProgress();
}
void UrmaAsyncTransport::readDone(void* context, Lease&& lease) noexcept {
  auto* self = static_cast<UrmaAsyncTransport*>(context);
  if (self->discardReads_) {
    lease.reset();
    return;
  }
  if (self->read_ && self->read_->isBufferMovable()) {
    try {
      auto buffer = self->metadata_->wrap(std::move(lease));
      if (self->readyReadBatch_)
        self->readyReadBatch_->appendToChain(std::move(buffer));
      else
        self->readyReadBatch_ = std::move(buffer);
      ++self->readyReadCount_;
      // No timer, threshold wait, allocation of payload, or copy: aggregate
      // only the Core's already-ready prefix, within this delivery loop.
      if (self->readyReadCount_ < 16 && self->core_->hasContiguousRead())
        return;
      auto batch = std::move(self->readyReadBatch_);
      self->readyReadCount_ = 0;
      self->read_->readBufferAvailable(std::move(batch));
    } catch (...) {
      self->readError(Status::Exhausted);
    }
    return;
  }
  assert(!self->pendingRead_);
  self->pendingRead_ = std::move(lease);
  self->readOffset_ = 0;
  self->deliverRead();
}
void UrmaAsyncTransport::deliverRead() noexcept {
  while (read_ && pendingRead_ && !shutdownComplete()) {
    if (read_->isBufferMovable()) {
      try {
        auto buffer = metadata_->wrap(std::move(pendingRead_));
        readOffset_ = 0;
        read_->readBufferAvailable(std::move(buffer));
      } catch (...) {
        readError(Status::Exhausted);
      }
      break;
    }
    void* data = nullptr;
    size_t capacity = 0;
    auto* callback = read_;
    try {
      callback->getReadBuffer(&data, &capacity);
    } catch (...) {
      readError(Status::Invalid);
      break;
    }
    if (shutdownComplete())
      break;
    if (read_ != callback)
      continue;
    if (!data || !capacity) {
      readError(Status::Invalid);
      break;
    }
    size_t bytes = std::min(capacity, pendingRead_.size() - readOffset_);
    std::memcpy(data, pendingRead_.data() + readOffset_, bytes);
    core_->recordRxCopy(bytes);
    readOffset_ += bytes;
    if (readOffset_ == pendingRead_.size()) {
      pendingRead_.reset();
      readOffset_ = 0;
    }
    callback->readDataAvailable(bytes);
  }
  if (pendingRead_ && !read_)
    core_->setReadCallback(nullptr, coreError, this);
}
void UrmaAsyncTransport::coreError(void* context, Status status) noexcept {
  auto* self = static_cast<UrmaAsyncTransport*>(context);
  if (status == Status::Closed) {
    self->reportShutdown(true);
    self->eof();
  } else {
    self->readError(status);
  }
}
void UrmaAsyncTransport::readError(Status status) noexcept {
  failed_ = true;
  reportShutdown(false);
  auto* cb = read_;
  read_ = nullptr;
  core_->close(status);
  polling_.stop();
  cancelPollTimer();
  pendingRead_.reset();
  readyReadBatch_.reset();
  readyReadCount_ = 0;
  if (cb)
    cb->readErr(exception(status));
}
void UrmaAsyncTransport::eof() noexcept {
  auto* cb = read_;
  read_ = nullptr;
  pendingRead_.reset();
  readyReadBatch_.reset();
  readyReadCount_ = 0;
  if (cb)
    cb->readEOF();
}
void UrmaAsyncTransport::close() {
  DestructorGuard guard(this);
  startDrain(true);
}
void UrmaAsyncTransport::closeGracefully(
    ShutdownCallback callback, void* context) {
  DestructorGuard guard(this);
  shutdownCallback_ = callback;
  shutdownContext_ = context;
  startDrain(false);
}
void UrmaAsyncTransport::reportShutdown(bool success) noexcept {
  auto callback = shutdownCallback_;
  auto* context = shutdownContext_;
  shutdownCallback_ = nullptr;
  shutdownContext_ = nullptr;
  if (callback) {
    callback(context, success);
  }
}
void UrmaAsyncTransport::startDrain(bool immediateEof) {
  assertOwner();
  if (shutdownComplete()) {
    reportShutdown(core_->state() == State::Closed && !failed_ && !aborted_);
    eof();
    return;
  }
  if (!gracefulGuard_) {
    gracefulGuard_.emplace(this);
  }
  deferredEof_ = !immediateEof;
  discardReads_ = immediateEof;
  core_->drain();
  if (immediateEof) {
    eof();
  }
  scheduleTimeout(sendTimeout_ ? sendTimeout_ : 5000, {});
  scheduleProgress();
}
void UrmaAsyncTransport::closeNow() {
  DestructorGuard guard(this);
  aborted_ = aborted_ || !shutdownComplete();
  reportShutdown(false);
  cancelLoopCallback();
  cancelTimeout();
  cancelPollTimer();
  polling_.stop();
  detachSharedPollTimer();
  timerWatcher_.unregisterHandler();
  cqWatcher_.unregisterHandler();
  releaseWatcher_.unregisterHandler();
  asyncWatcher_.unregisterHandler();
  core_->close();
  eof();
  updateBufferState();
  gracefulGuard_.reset();
}
void UrmaAsyncTransport::attachSharedPollTimer() {
  if (!polling_.config().sharedPollTimer)
    return;
  if (!sharedPollTimerNode_)
    sharedPollTimerNode_ = std::make_unique<SharedPollTimerNode>(this);
  auto timer = SharedPollTimer::get(*eventBase_, sharedTimerDispatchLimit_);
  timer->attach(*sharedPollTimerNode_);
  sharedPollTimer_ = std::move(timer);
}
void UrmaAsyncTransport::detachSharedPollTimer() noexcept {
  if (sharedPollTimer_) {
    sharedPollTimer_->detach(*sharedPollTimerNode_);
    sharedPollTimer_.reset();
  }
}
void UrmaAsyncTransport::cancelPollTimer() noexcept {
  if (!timerDeadlineNs_) {
    return;
  }
  timerDeadlineNs_ = 0;
  if (sharedPollTimer_) {
    sharedPollTimer_->cancel(*sharedPollTimerNode_);
    return;
  }
  ++pollTimerCounters_.settimeCalls;
  ++pollTimerCounters_.disarmCalls;
  itimerspec disabled{};
  (void)timerfd_settime(pollTimerFd_.fd, 0, &disabled, nullptr);
}
void UrmaAsyncTransport::schedulePollTimer(uint64_t deadlineNs) noexcept {
  timerDeadlineNs_ = deadlineNs;
  if (sharedPollTimer_) {
    sharedPollTimer_->schedule(*sharedPollTimerNode_, deadlineNs);
    return;
  }
  ++pollTimerCounters_.settimeCalls;
  itimerspec timer{};
  timer.it_value.tv_sec = timerDeadlineNs_ / 1000000000;
  timer.it_value.tv_nsec = timerDeadlineNs_ % 1000000000;
  if (timerfd_settime(pollTimerFd_.fd, TFD_TIMER_ABSTIME, &timer, nullptr) !=
      0) {
    timerDeadlineNs_ = 0;
    readError(Status::ProviderError);
  }
}
void UrmaAsyncTransport::scheduleProgress() {
  if (!eventBase_)
    return;
  if (core_->state() == State::Ready || core_->state() == State::Draining) {
    polling_.onWakeup(PollingWakeup::LocalWork, monotonicNs());
    cancelPollTimer();
    if (driving_) {
      // Core/read/write/buffer callbacks can enqueue more work while progress
      // is on the stack. A following Core::progress consumes the request;
      // otherwise drive() must retain one next-turn retry before sleeping.
      progressRequested_ = true;
    } else {
      eventBase_->runInLoop(this);
    }
  }
  if (core_->bufferedBytes() && sendTimeout_ && !isScheduled())
    scheduleTimeout(sendTimeout_, {});
}
void UrmaAsyncTransport::drive(int notification, uint64_t dispatchNowNs) noexcept {
  DestructorGuard guard(this);
  if (!eventBase_)
    return;
  if (driving_) {
    if (notification == 5) {
      // Defensive reentry: the shared owner already removed the due node.
      // Retain the wake as next-turn work if this transport is still driving;
      // this does not add support for nested EventBase loops.
      const auto now = dispatchNowNs ? dispatchNowNs : monotonicNs();
      if (timerDeadlineNs_) {
        ++timerWakeCount_;
        timerWakeLateNs_ += now > timerDeadlineNs_ ? now - timerDeadlineNs_ : 0;
        timerDeadlineNs_ = 0;
      }
      polling_.onWakeup(PollingWakeup::Timer, now);
      progressRequested_ = true;
    }
    return;
  }
  assertOwner();
  driving_ = true;
  // An fd callback can run before an already queued local-work callback.
  // This drive consumes that work as well; do not run a second empty turn.
  cancelLoopCallback();
  const auto before = core_->counters().sendCqes;
  const auto now = dispatchNowNs ? dispatchNowNs : monotonicNs();
  if (notification == 1) {
    core_->consumeEvents();
    polling_.onWakeup(PollingWakeup::CqEvent, now);
  } else if (notification == 2) {
    core_->consumeAsyncEvents();
  } else if (notification == 3 || notification == 5) {
    if (notification == 3) {
      uint64_t expirations;
      ssize_t bytes;
      do {
        ++pollTimerCounters_.readCalls;
        bytes = ::read(pollTimerFd_.fd, &expirations, sizeof(expirations));
      } while (bytes < 0 && errno == EINTR);
      // Retain the independent-timer baseline's progress semantics even if
      // a queued readiness callback observes EAGAIN after a re-arm. This drive
      // already consumed a queued local-work callback above.
      if (bytes == sizeof(expirations))
        ++pollTimerCounters_.readEvents;
      if (timerDeadlineNs_)
        ++pollTimerCounters_.dispatches;
      else if (bytes == sizeof(expirations))
        ++pollTimerCounters_.staleWakeups;
    }
    if (timerDeadlineNs_) {
      ++timerWakeCount_;
      timerWakeLateNs_ += now > timerDeadlineNs_ ? now - timerDeadlineNs_ : 0;
      timerDeadlineNs_ = 0;
    }
    polling_.onWakeup(PollingWakeup::Timer, now);
  } else if (notification == 4) {
    core_->consumeReleaseEvents();
    polling_.onWakeup(PollingWakeup::RxRelease, now);
  }
  polling_.beginTurn(now);
  bool yield = false;
  {
    // Coalesce release notification arming across this bounded polling turn.
    // The scope must end before callback-driven scheduling and event-loop sleep.
    Core::ProgressBatch progressBatch(*core_);
    while (core_->state() == State::Ready || core_->state() == State::Draining) {
      progressRequested_ = false;
      const auto receivedBefore = core_->counters().appRxBytes;
      const auto done = core_->progress(64);
      // A SEND peer FIN can arrive before our response TX CQE. The Core stops
      // new sends and retains DMA leases while waiting for that completion.
      // Bound this wait even when no application send timeout was configured.
      if (core_->peerFinDraining() && !isScheduled()) {
        scheduleTimeout(sendTimeout_ ? sendTimeout_ : 5000, {});
      }
      if (core_->state() != State::Ready && core_->state() != State::Draining) {
        break;
      }
      const auto decisionNow = monotonicNs();
      const auto decision = polling_.afterPoll(decisionNow, done);
      if (decision.action == PollingAction::Continue) {
        if (yieldAfterRx_ && core_->counters().appRxBytes != receivedBefore) {
          // The Core already drained its bounded CQ prefix and pumped writes.
          // Let Rocket/application work queued by RX callbacks run before
          // spending the rest of this turn on CQ polls. Retain the policy's
          // fresh clock observation, active deadline and mandatory arm/recheck.
          ++rxProgressYields_;
          yield = true;
          break;
        }
        continue;
      }
      if (decision.action == PollingAction::ArmEvent) {
        if (!core_->arm()) {
          break;
        }
        polling_.noteArmed();
        // Mandatory CQ recheck before allowing WaitEvent, even at the end of
        // this turn's normal budget. A CQE may race with the arm operation.
        continue;
      }
      if (decision.action == PollingAction::Yield || progressRequested_) {
        cancelPollTimer();
        yield = true;
      } else if (decision.action == PollingAction::Timer) {
        // Use the policy decision's clock sample. If this thread is preempted
        // before arming, an elapsed deadline must wake immediately instead of
        // starting another full delay when it finally resumes.
        schedulePollTimer(decisionNow + decision.delayNs);
      }
      break;
    }
  }
  if (core_->counters().sendCqes != before && core_->bufferedBytes() &&
      sendTimeout_ && !core_->peerFinDraining())
    scheduleTimeout(sendTimeout_, {});
  updateBufferState();
  driving_ = false;
  // onEgressBufferCleared() may submit a write after the last Core::progress,
  // including a provider-unposted write that cannot generate a CQ wakeup.
  if (yield || progressRequested_) {
    cancelPollTimer();
    eventBase_->runInLoop(this, false);
  }
  if (core_->state() == State::Closed || core_->state() == State::Failed) {
    reportShutdown(core_->state() == State::Closed && !failed_ && !aborted_);
    polling_.stop();
    cancelLoopCallback();
    cancelPollTimer();
    detachSharedPollTimer();
    cqWatcher_.unregisterHandler();
    releaseWatcher_.unregisterHandler();
    asyncWatcher_.unregisterHandler();
    timerWatcher_.unregisterHandler();
    cancelTimeout();
    if (deferredEof_) {
      deferredEof_ = false;
      eof();
    }
    // drive() still owns a stack DestructorGuard while this member is released.
    gracefulGuard_.reset();
  }
}
void UrmaAsyncTransport::runLoopCallback() noexcept {
  drive();
}
void UrmaAsyncTransport::timeoutExpired() noexcept {
  DestructorGuard guard(this);
  readError(Status::TimedOut);
  closeNow();
}
void UrmaAsyncTransport::updateBufferState() {
  bool pending = core_->bufferedBytes() != 0;
  if (pending != buffered_) {
    buffered_ = pending;
    if (bufferCallback_) {
      if (pending)
        bufferCallback_->onEgressBuffered();
      else
        bufferCallback_->onEgressBufferCleared();
    }
  }
}
void UrmaAsyncTransport::setSendTimeout(uint32_t ms) {
  assertOwner();
  sendTimeout_ = ms;
  cancelTimeout();
  if (gracefulGuard_ || core_->peerFinDraining())
    scheduleTimeout(ms ? ms : 5000, {});
  else if (ms && core_->bufferedBytes())
    scheduleTimeout(ms, {});
}
void UrmaAsyncTransport::setEorTracking(bool enabled) {
  if (enabled)
    throw std::invalid_argument("URMA EOR tracking is unsupported");
}
bool UrmaAsyncTransport::isDetachable() const {
  return core_->idle() && !pendingRead_ && !isScheduled();
}
void UrmaAsyncTransport::detachEventBase() {
  assertOwner();
  if (!isDetachable())
    throw std::logic_error("URMA transport has live callbacks or leases");
  cancelLoopCallback();
  cancelPollTimer();
  detachSharedPollTimer();
  timerWatcher_.unregisterHandler();
  timerWatcher_.detachEventBase();
  cqWatcher_.unregisterHandler();
  releaseWatcher_.unregisterHandler();
  asyncWatcher_.unregisterHandler();
  cqWatcher_.detachEventBase();
  releaseWatcher_.detachEventBase();
  asyncWatcher_.detachEventBase();
  folly::AsyncTimeout::detachEventBase();
  eventBase_ = nullptr;
}
void UrmaAsyncTransport::attachEventBase(folly::EventBase* evb) {
  if (eventBase_ || !evb || !evb->isInEventBaseThread())
    throw std::logic_error("invalid URMA EventBase attach");
  // Reject a mixed shared budget before attaching watchers or changing owner.
  // Keep a newly created timer alive through attachSharedPollTimer below.
  auto sharedTimer = polling_.config().sharedPollTimer
      ? SharedPollTimer::get(*evb, sharedTimerDispatchLimit_) : nullptr;
  eventBase_ = evb;
  core_->bindOwner();
  cqWatcher_.attachEventBase(evb);
  releaseWatcher_.attachEventBase(evb);
  asyncWatcher_.attachEventBase(evb);
  timerWatcher_.attachEventBase(evb);
  folly::AsyncTimeout::attachEventBase(evb);
  if ((polling_.config().usesCqEvents() && core_->eventFd() >= 0 &&
       !cqWatcher_.registerHandler(
           folly::EventHandler::READ | folly::EventHandler::PERSIST)) ||
      !releaseWatcher_.registerHandler(
          folly::EventHandler::READ | folly::EventHandler::PERSIST) ||
      (!polling_.config().sharedPollTimer &&
       !timerWatcher_.registerHandler(
           folly::EventHandler::READ | folly::EventHandler::PERSIST)))
    throw std::runtime_error("URMA event registration failed");
  if (core_->asyncFd() >= 0 &&
      !asyncWatcher_.registerHandler(
          folly::EventHandler::READ | folly::EventHandler::PERSIST))
    throw std::runtime_error("URMA async-event registration failed");
  attachSharedPollTimer();
  scheduleProgress();
}
} // namespace apache::thrift::urmalab
