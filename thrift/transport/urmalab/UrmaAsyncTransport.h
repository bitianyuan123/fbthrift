/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <optional>
#include <folly/io/IOBuf.h>
#include <folly/io/async/AsyncTimeout.h>
#include <folly/io/async/AsyncTransport.h>
#include <folly/io/async/EventHandler.h>
#include <thrift/lib/cpp2/transport/core/BufferedTransport.h>
#include <thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h>
#include <urmalab/Core.h>
#include <urmalab/PollingPolicy.h>

namespace apache::thrift::urmalab {

// Construct only after Core::connect() completed on a control worker.
// Destruction and every transport method run on its EventBase owner.
class UrmaAsyncTransport final : public folly::AsyncTransport,
                                 public apache::thrift::BufferedTransport,
                                 public apache::thrift::IOBufFactoryProvider,
                                 private folly::EventBase::LoopCallback,
                                 private folly::AsyncTimeout {
 public:
  using UniquePtr = std::
      unique_ptr<UrmaAsyncTransport, folly::DelayedDestruction::Destructor>;
  UrmaAsyncTransport(
      folly::EventBase*,
      std::unique_ptr<Core>,
      std::shared_ptr<RetirementService>,
      folly::SocketAddress local,
      folly::SocketAddress peer,
      bool strictZeroCopy = false,
      std::optional<size_t> reservedRetirementSlot = {},
      PollingConfig polling = PollingConfig{.mode = PollingMode::Event},
      bool yieldAfterRx = false,
      uint32_t sharedTimerDispatchLimit = 16);
  ~UrmaAsyncTransport() override;
  // Serialize directly into this buffer, append/trim, then writeChain().
  // Allocation capacity is Config::slotBytes, independent of SEND wire
  // fragments. nullptr means pool exhausted. No registration in this path.
  std::unique_ptr<folly::IOBuf> allocateRegisteredIOBuf();
  std::shared_ptr<folly::IOBufFactory> makeIOBufFactory();
  std::shared_ptr<folly::IOBufFactory> getIOBufFactory() const override {
    return factory_;
  }
  Lease acquireRegisteredLease() noexcept;
  void writeRegistered(WriteCallback*, Lease&&);
  Counters counters() const noexcept { return core_->snapshotCounters(); }
  size_t registeredArenaBytes() const noexcept {
    return core_->reservedBytes();
  }
  MemoryAllocationInfo memoryInfo() const noexcept {
    return core_->memoryInfo();
  }
  std::string diagnostic() const { return core_->diagnostic(); }
  const Config& coreConfig() const noexcept { return core_->config(); }
  const PollingCounters& pollingCounters() const noexcept {
    return polling_.counters();
  }
  const PollingConfig& pollingConfig() const noexcept {
    return polling_.config();
  }
  // Physical timerfd operations are charged to one live connection, not copied
  // from a shared owner. Sum these counters across connections on an EventBase.
  // dispatchClockReuses counts only first-owner cutoff reuse in nonempty
  // shared batches; it is not a kernel wake or an RPC count.
  struct PollTimerCounters {
    uint64_t settimeCalls{0}, disarmCalls{0}, readCalls{0}, readEvents{0},
        staleWakeups{0}, dispatches{0}, dueContinuations{0},
        dispatchClockReuses{0};
  };
  const PollTimerCounters& pollTimerCounters() const noexcept {
    return pollTimerCounters_;
  }
  uint64_t timerWakeLateNs() const noexcept { return timerWakeLateNs_; }
  uint64_t timerWakeCount() const noexcept { return timerWakeCount_; }
  bool yieldAfterRx() const noexcept { return yieldAfterRx_; }
  uint32_t sharedTimerDispatchLimit() const noexcept {
    return sharedTimerDispatchLimit_;
  }
  // Extra owner yields after actual RX delivery, excluding policy budget
  // yields. This is an adapter candidate, not a CQ event or IRQ count.
  uint64_t rxProgressYields() const noexcept { return rxProgressYields_; }

  void setReadCB(ReadCallback*) override;
  ReadCallback* getReadCallback() const override { return read_; }
  void write(
      WriteCallback*,
      const void*,
      size_t,
      folly::WriteFlags = folly::WriteFlags::NONE) override;
  void writev(
      WriteCallback*,
      const iovec*,
      size_t,
      folly::WriteFlags = folly::WriteFlags::NONE) override;
  void writeChain(
      WriteCallback*,
      std::unique_ptr<folly::IOBuf>&&,
      folly::WriteFlags = folly::WriteFlags::NONE) override;
  void close() override;
  // Keep the read callback until the protocol shutdown proof is complete.
  // The harness uses this after its RPC cohort has fully drained.
  using ShutdownCallback = void (*)(void*, bool) noexcept;
  void closeGracefully(ShutdownCallback = nullptr, void* = nullptr);
  bool shutdownComplete() const noexcept {
    return core_->state() == State::Closed || core_->state() == State::Failed ||
        core_->state() == State::Retired;
  }
  void closeNow() override;
  void shutdownWrite() override { closeGracefully(); }
  void shutdownWriteNow() override { closeNow(); }
  bool good() const override { return core_->state() == State::Ready; }
  bool readable() const override {
    return good() || core_->state() == State::Draining;
  }
  bool writable() const override { return good(); }
  bool connecting() const override { return false; }
  bool error() const override { return failed_; }
  void attachEventBase(folly::EventBase*) override;
  void detachEventBase() override;
  bool isDetachable() const override;
  folly::EventBase* getEventBase() const override { return eventBase_; }
  void setSendTimeout(uint32_t) override;
  uint32_t getSendTimeout() const override { return sendTimeout_; }
  void getLocalAddress(folly::SocketAddress* out) const override {
    *out = local_;
  }
  void getPeerAddress(folly::SocketAddress* out) const override {
    *out = peer_;
  }
  bool isEorTrackingEnabled() const override { return false; }
  void setEorTracking(bool enabled) override;
  size_t getAppBytesWritten() const override {
    return core_->counters().appTxBytes;
  }
  size_t getRawBytesWritten() const override {
    return core_->counters().wireTxBytes;
  }
  size_t getAppBytesReceived() const override {
    return core_->counters().appRxBytes;
  }
  size_t getRawBytesReceived() const override {
    return core_->counters().wireRxBytes;
  }
  size_t getAppBytesBuffered() const override { return core_->bufferedBytes(); }
  size_t getRawBytesBuffered() const override { return core_->bufferedBytes(); }
  size_t getAllocatedBytesBuffered() const override {
    return core_->retainedWriteBytes();
  }
  void setBufferCallback(BufferCallback* cb) override { bufferCallback_ = cb; }
  bool setZeroCopy(bool enabled) override {
    strictZeroCopy_ = enabled;
    return true;
  }
  bool getZeroCopy() const override { return strictZeroCopy_; }
  std::string getApplicationProtocol() const noexcept override { return "rs"; }

 private:
  class MetadataPool;
  class SharedPollTimer;
  struct SharedPollTimerNode;
  class Watcher final : public folly::EventHandler {
   public:
    Watcher(UrmaAsyncTransport* owner, folly::EventBase* evb, int fd, int kind);
    void handlerReady(uint16_t) noexcept override;

   private:
    UrmaAsyncTransport* owner_;
    int kind_;
  };
  struct PendingWrite {
    UrmaAsyncTransport* owner{nullptr};
    WriteCallback* callback{nullptr};
    bool active{false};
    uint32_t firstLease{UINT32_MAX};
    size_t leaseCount{0};
  };
  PendingWrite* claimPending(WriteCallback*);
  bool claimPendingLeases(PendingWrite*, size_t) noexcept;
  void releasePending(PendingWrite*) noexcept;
  PendingWrite* begin(WriteCallback*);
  static void writeDone(void*, WriteResult) noexcept;
  static void readDone(void*, Lease&&) noexcept;
  static void coreError(void*, Status) noexcept;
  static folly::AsyncSocketException exception(Status);
  void assertOwner() const;
  void drive(int notification = 0, uint64_t dispatchNowNs = 0) noexcept;
  void runLoopCallback() noexcept override;
  void timeoutExpired() noexcept override;
  void scheduleProgress();
  void startDrain(bool immediateEof);
  void reportShutdown(bool success) noexcept;
  void schedulePollTimer(uint64_t deadlineNs) noexcept;
  void cancelPollTimer() noexcept;
  void attachSharedPollTimer();
  void detachSharedPollTimer() noexcept;
  void updateBufferState();
  void deliverRead() noexcept;
  void readError(Status) noexcept;
  void eof() noexcept;
  void reject(WriteCallback*, Status);
  bool validFlags(folly::WriteFlags) const noexcept;
  struct RetirementGuard {
    std::shared_ptr<RetirementService> service;
    size_t slot;
    std::shared_ptr<Resources> resources;
    RetirementGuard(
        std::shared_ptr<RetirementService>,
        std::shared_ptr<Resources>,
        std::optional<size_t>);
    ~RetirementGuard();
  };
  RetirementGuard retirementGuard_;
  std::unique_ptr<Core> core_;
  std::shared_ptr<MetadataPool> metadata_;
  std::shared_ptr<folly::IOBufFactory> factory_;
  folly::EventBase* eventBase_;
  folly::SocketAddress local_, peer_;
  std::vector<PendingWrite> pending_;
  std::vector<size_t> freePending_;
  // Owner-only staging; nested releaseIOBuf/writeStarting callbacks retain
  // their own chains. Every occupied chain represents distinct local TX
  // leases, either here or moved into its Core operation until writeDone.
  std::vector<Lease> stagingLeases_;
  std::vector<uint32_t> stagingNext_, freeStaging_;
  Watcher cqWatcher_, releaseWatcher_, asyncWatcher_;
  struct TimerFd {
    explicit TimerFd(bool enabled = true);
    ~TimerFd();
    int fd;
  } pollTimerFd_;
  Watcher timerWatcher_;
  PollingPolicy polling_;
  std::shared_ptr<SharedPollTimer> sharedPollTimer_;
  std::unique_ptr<SharedPollTimerNode> sharedPollTimerNode_;
  PollTimerCounters pollTimerCounters_;
  uint64_t timerDeadlineNs_{0}, timerWakeLateNs_{0}, timerWakeCount_{0};
  uint64_t rxProgressYields_{0};
  ReadCallback* read_{nullptr};
  BufferCallback* bufferCallback_{nullptr};
  Lease pendingRead_;
  // Only already-ready contiguous data from the current Core::deliver call.
  // Flush at 16 nodes or its last data range; never retain across a CQ poll.
  std::unique_ptr<folly::IOBuf> readyReadBatch_;
  size_t readyReadCount_{0};
  size_t readOffset_{0};
  uint32_t sendTimeout_{0};
  std::optional<DestructorGuard> gracefulGuard_;
  bool deferredEof_{false}, discardReads_{false};
  ShutdownCallback shutdownCallback_{nullptr};
  void* shutdownContext_{nullptr};
  bool strictZeroCopy_{false}, failed_{false}, aborted_{false}, buffered_{false},
      driving_{false}, progressRequested_{false};
  const bool yieldAfterRx_{false};
  // Shared timer callback owner budget; does not change Core CQ/RPC budgets.
  const uint32_t sharedTimerDispatchLimit_{16};
};
} // namespace apache::thrift::urmalab
