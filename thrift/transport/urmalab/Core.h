/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>
#include <thread>
#include <vector>

namespace apache::thrift::urmalab {

constexpr size_t kWireHeader = 24;
constexpr size_t kMaxParts = 16;
constexpr size_t kPollBatch = 16;
constexpr size_t kPostBatch = 32;
constexpr size_t kMaxSendGatherParts = 12; // plus one wire-header SGE
constexpr size_t kControlBytes = 64;
constexpr uint64_t kWatermarkLimit = (uint64_t{1} << 56) - 1;
enum class TransferMode : uint8_t { Send, WriteImm, Read };
enum class WorkKind : uint8_t { Send, WriteImm, Read };
enum class MemoryMode : uint8_t { System, HugeTlb, PreferHugeTlb };
struct MemoryAllocationInfo {
  MemoryMode mode{MemoryMode::System};
  uint64_t logicalBytes{0}, mappedBytes{0}, hugePageBytes{0};
  MemoryMode requestedMode{MemoryMode::System};
  uint64_t requestedHugePageBytes{0};
  int fallbackErrno{0};
  const char* fallbackReason{nullptr};
};

enum class Status : uint8_t {
  Ok,
  Exhausted,
  Invalid,
  Closed,
  ProviderError,
  ProtocolError,
  Cancelled,
  TimedOut
};
enum class PostResult : uint8_t { Accepted, Unposted, Uncertain };
enum class State : uint8_t {
  Prepared,
  Ready,
  Draining,
  Closed,
  Failed,
  Retired
};
struct Config {
  uint32_t txSlots{64};
  uint32_t rxSlots{64};
  uint32_t slotBytes{65536};
  uint32_t maxWrites{64};
  uint64_t maxArenaBytes{uint64_t{1} << 30};
  TransferMode transferMode{TransferMode::Send};
  uint32_t batchSize{16};
  uint32_t signalEvery{16};
  uint32_t maxParts{0}; // zero selects txSlots; fixed descriptors allocated cold
  uint32_t sendChunkBytes{4072}; // SEND wire payload; independent of slot allocation
  MemoryMode memoryMode{MemoryMode::System};
  uint64_t hugePageBytes{0}; // zero selects /proc/meminfo Hugepagesize
  bool callbackBatchWrites{false}; // opt in to flush at the end of this synchronous CQ callback batch
  // Gather only already-present consecutive Parts in one SEND operation.
  // 1 preserves one Part per WR; no extra waiting or staging copy.
  uint32_t sendGatherParts{1};
};
struct Span {
  const std::byte* data;
  size_t size;
};
struct Completion {
  uint64_t id{0};
  uint32_t bytes{0};
  bool receive{false};
  bool success{false};
  WorkKind kind{WorkKind::Send};
  uint64_t immediate{0};
};
struct WorkRequest {
  uint64_t id{0};
  size_t count{0};
  WorkKind kind{WorkKind::Send};
  uint64_t remoteOffset{0}, immediate{0};
  bool signaled{true};
  // Keep metadata next to the first two spans used by the default path.
  std::array<Span, 1 + kMaxSendGatherParts> spans{};
};
struct ReceiveRequest {
  uint64_t id;
  void* data;
  size_t bytes;
};
// Network byte order. No native structs/pointers or padding cross the wire.
using Endpoint = std::array<std::byte, 160>;

class ProcessMemoryPool;
struct MemoryRegion {
  std::byte* base{nullptr};
  size_t bytes{0};
  std::shared_ptr<void> owner;
  uint64_t poolEpoch{0};
  size_t txOffset{0}, txBytes{0}, rxOffset{0}, rxBytes{0};
  size_t receiveWindowOffset{0}, receiveWindowBytes{0};
};

class Provider {
 public:
  virtual ~Provider() = default;
  // Cold/control thread only. A provider registers this entire prefaulted
  // arena.
  virtual bool prepare(void* arena, size_t bytes, const Config&) = 0;
  // A shared registration covers the process arena; the connection owns only
  // its RX window and dynamically leased TX slots.
  virtual bool preparePool(const MemoryRegion&, const Config&) { return false; }
  virtual Endpoint endpoint() const = 0;
  virtual bool connect(const Endpoint&) = 0;
  virtual PostResult send(uint64_t id, const Span*, size_t count) noexcept = 0;
  virtual PostResult receive(uint64_t id, void*, size_t) noexcept = 0;
  // Entire list accepted, entirely unposted, or uncertain (never replay).
  virtual PostResult postBatch(const WorkRequest*, size_t) noexcept;
  virtual PostResult receiveBatch(const ReceiveRequest*, size_t) noexcept;
  virtual bool selectiveCompletions() const noexcept { return false; }
  virtual void peerQuiesced() noexcept {}
  // Initialize every field of the returned prefix. The destination may hold
  // entries from an earlier poll; nothing outside [0, return value) is read.
  virtual int poll(Completion*, size_t) noexcept = 0;
  virtual bool arm() noexcept = 0;
  virtual bool consumeEvents() noexcept = 0;
  virtual int eventFd() const noexcept = 0;
  virtual int asyncFd() const noexcept { return -1; }
  virtual bool consumeAsyncEvents() noexcept { return true; }
  // Control thread only. True proves queues cannot access the arena again.
  // Failed deletion never authorizes unregister/free or replay.
  virtual bool retire() noexcept = 0;
  // Scheduling hint from the preceding failed retire(), never DMA-safety proof.
  // True means bounded notification/CQ/flush work progressed and can be retried
  // promptly. Legacy providers, errors and peer/lease waits keep normal backoff.
  // Adding this virtual requires rebuilding binary SDK consumers/providers.
  virtual bool retirementRetryReady() const noexcept { return false; }
  virtual const char* name() const noexcept = 0;
  virtual std::string diagnostic() const { return name(); }
};

struct Counters {
  uint64_t postCalls{0}, sendWrs{0}, receivePosts{0}, sendCqes{0},
      receiveCqes{0};
  uint64_t pollCalls{0}, emptyPolls{0}, uncertainPosts{0}, protocolErrors{0};
  uint64_t appTxBytes{0}, appRxBytes{0}, wireTxBytes{0}, wireRxBytes{0};
  uint64_t copiedTxBytes{0}, copiedRxBytes{0}, poolMisses{0};
  uint64_t writeSuccesses{0}, writeErrors{0}, registrationCalls{0};
  uint64_t peakBufferedBytes{0};
  uint64_t batchPosts{0}, receiveBatchPosts{0}, signaledWrs{0};
  uint64_t writeImmWrs{0}, readWrs{0}, controlWrs{0};
  uint64_t writeImmBytes{0}, readBytes{0}, writeNotifications{0};
  uint64_t creditFrames{0}, readOffers{0}, readAcks{0}, remoteCreditStalls{0};
  uint64_t cqArmCalls{0}, cqEventCalls{0}, asyncEventCalls{0},
      rxReleaseWakeups{0}, releaseDrainCalls{0};
  uint64_t rxHeldSlots{0}, rxReadySlots{0}, txHeldSlots{0};
  // Number of RX index entries compared/consumed, including binary-search
  // comparisons. Excludes contiguous shifts of the bounded resident index.
  uint64_t rxScanSteps{0};
  // Accepted writes from this Core's CQ callback batch whose immediate pump
  // was combined with the existing pump at the end of that synchronous batch.
  // Not a WR/post ratio: backpressure, nested progress and FIN may split posts.
  uint64_t callbackBatchedWrites{0};
  // Core input operations are not RPCs: Rocket can combine several requests
  // into one write, and each registered Part can be fragmented into many WRs.
  uint64_t acceptedWriteOperations{0}, acceptedWriteParts{0};
  // Provider postBatch only: excludes SEND's standalone FIN. Includes bulk
  // control WRs. Attempted WRs include retried Unposted and uncertain batches;
  // accepted counts contain only the provider's all-accepted result.
  uint64_t attemptedBatchWrs{0}, acceptedBatchPosts{0}, acceptedBatchWrs{0},
      unpostedBatchPosts{0}, uncertainBatchPosts{0};
  // Fixed upper-bound buckets: 1, 2, 4, 8, 16, 32, overflow (33+).
  std::array<uint64_t, 7> writePartsHistogram{};
  std::array<uint64_t, 7> acceptedPostWrsHistogram{};
  uint64_t gatheredSendWrs{0}, gatheredSendParts{0}, gatheredSendBytes{0};
};
struct Resources;

// Move-only ownership: after submit, callers must not access saved mutable
// pointers. Source immutability is a contract, not a consequence of
// registration.
class Lease {
 public:
  Lease() = default;
  Lease(Lease&&) noexcept;
  Lease& operator=(Lease&&) noexcept;
  Lease(const Lease&) = delete;
  Lease& operator=(const Lease&) = delete;
  ~Lease();
  explicit operator bool() const noexcept { return resources_ != nullptr; }
  const std::byte* data() const noexcept;
  std::byte* mutableData() noexcept;
  size_t size() const noexcept { return length_; }
  size_t capacity() const noexcept;
  bool resize(size_t) noexcept;
  bool trimStart(size_t) noexcept;
  void reset() noexcept;

 private:
  friend class Core;
  Lease(std::shared_ptr<Resources>, uint32_t, bool, size_t);
  std::shared_ptr<Resources> resources_;
  uint32_t slot_{0};
  bool receive_{false};
  size_t length_{0}, offset_{0};
};

struct WriteResult {
  Status status;
  size_t bytes;
};
using WriteCallback = void (*)(void*, WriteResult) noexcept;
using ReadCallback = void (*)(void*, Lease&&) noexcept;
using ErrorCallback = void (*)(void*, Status) noexcept;

class Core {
 public:
  // Cold thread: allocation, prefault and registration. connect() is cold too.
  // Check state()==Prepared before exchange. Provider preparation failure
  // returns a Failed Core retaining all resources for the retirement service.
  Core(Config, std::unique_ptr<Provider>,
       std::shared_ptr<ProcessMemoryPool> = {});
  ~Core();
  Core(const Core&) = delete;
  Core& operator=(const Core&) = delete;
  Endpoint endpoint() const;
  std::string diagnostic() const;
  bool connect(const Endpoint&);
  void bindOwner();
  Lease acquireTx() noexcept;
  static Lease acquireTx(
      const std::shared_ptr<Resources>&, bool draining = false) noexcept;
  // An operation contains <= maxParts() leases. No allocation on submission.
  // Rejecting returns an error callback exactly once and consumes all leases.
  Status write(Lease* parts, size_t count, WriteCallback, void*) noexcept;
  Status writeCopy(
      const Span* parts, size_t count, WriteCallback, void*) noexcept;
  void setReadCallback(ReadCallback, ErrorCallback, void*) noexcept;
  // Owner-only snapshot of the next already-ready data range. Does not poll,
  // wait, or include FIN. Useful for bounded aggregation within a read callback.
  bool hasContiguousRead() const noexcept;
  // Group consecutive owner-thread progress calls within one bounded turn.
  // The outer scope arms RX-release notification and drains again on exit;
  // it must end before the owner sleeps or returns to the event loop.
  class ProgressBatch {
   public:
    explicit ProgressBatch(Core&) noexcept;
    ~ProgressBatch();
    ProgressBatch(const ProgressBatch&) = delete;
    ProgressBatch& operator=(const ProgressBatch&) = delete;
   private:
    Core* core_;
  };
  // Bounded CQ drain; re-post only released RX leases. Does not sleep.
  size_t progress(size_t budget = 64) noexcept;
  // poll -> arm -> poll closes the notification race. No read() of JFCE fd.
  bool arm() noexcept;
  bool consumeEvents() noexcept;
  int eventFd() const noexcept;
  int releaseFd() const noexcept;
  void consumeReleaseEvents() noexcept;
  int asyncFd() const noexcept;
  bool consumeAsyncEvents() noexcept;
  // Immediately fail callbacks. Own leases stay pinned until CQ or retirement.
  void close(Status reason = Status::Cancelled) noexcept;
  void drain() noexcept;
  // Call after detaching owner callbacks; potentially blocking control API.
  bool retire() noexcept;
  bool idle() const noexcept;
  size_t bufferedBytes() const noexcept { return buffered_; }
  size_t reservedBytes() const noexcept;
  MemoryAllocationInfo memoryInfo() const noexcept;
  size_t retainedWriteBytes() const noexcept;
  State state() const noexcept { return state_; }
  // SEND peer FIN ends new submissions, but outstanding local TX completions
  // must still be observed before EOF. The owner arms its drain timeout here.
  bool peerFinDraining() const noexcept {
    return config_.transferMode == TransferMode::Send && peerFin_ &&
        state_ == State::Draining;
  }
  const Config& config() const noexcept { return config_; }
  size_t maxParts() const noexcept { return config_.maxParts; }
  const Counters& counters() const noexcept { return counters_; }
  Counters snapshotCounters() const noexcept;
  void recordRxCopy(size_t n) noexcept { counters_.copiedRxBytes += n; }
  void recordTxCopy(size_t n) noexcept { counters_.copiedTxBytes += n; }
  // Transfer the full resource closure to an external retirement worker.
  std::shared_ptr<Resources> resources() const noexcept { return resources_; }
  static bool retireResources(
      const std::shared_ptr<Resources>&, bool* retryReady = nullptr) noexcept;

 private:
  struct Part {
    Lease lease;
    uint64_t id{0}, groupFirst{0}, streamOffset{0};
    size_t postedBytes{0}, completedBytes{0};
    bool signaled{true}, localDone{false}, remoteDone{false};
    bool posted{false}, completed{false}, successful{false};
  };
  struct Flight {
    Part* part{nullptr};
    uint64_t id{0}, groupFirst{0};
    uint32_t groupNext{UINT32_MAX};
    size_t bytes{0};
    bool active{false}, signaled{true};
    WorkKind kind{WorkKind::Send};
    uint32_t controlType{0}, targetSlot{0};
    uint64_t sourceId{0};
    uint8_t gatherCount{0}; // SEND only; 0 uses the original single-Part path
  };
  struct SendGatherPart {
    Part* part{nullptr};
    size_t bytes{0};
  };
  struct Operation {
    size_t firstPart{0};
    size_t count{0};
    size_t nextUnsubmittedPart{0};
    size_t nextIncompletePart{0};
    size_t bytes{0};
    WriteCallback callback{nullptr};
    void* context{nullptr};
    bool active{false}, cancelled{false};
  };
  // The adapter keeps bounded, reentrant staging chains. This private entry
  // preserves the public contiguous-input contract without a second matrix.
  friend class UrmaAsyncTransport;
  Status writeInput(Lease*, const uint32_t* next, uint32_t first, size_t,
                    WriteCallback, void*) noexcept;
  Part& operationPart(const Operation& op, size_t i) noexcept {
    size_t index = op.firstPart + i;
    if (index >= parts_.size()) index -= parts_.size();
    return parts_[index];
  }
  void assertOwner() const noexcept;
  void beginProgressBatch() noexcept;
  void endProgressBatch() noexcept;
  size_t progressInBatch(size_t) noexcept;
  size_t progressWithCompletions(size_t, Completion*) noexcept;
  size_t progressReentrant(size_t) noexcept;
  void pump() noexcept;
  void pumpSend() noexcept;
  void pumpBulk() noexcept;
  void recordBatchResult(size_t, PostResult) noexcept;
  void advanceSubmission() noexcept;
  void completeBulk(const Completion&) noexcept;
  void applyWatermark(uint64_t) noexcept;
  uint64_t watermark() const noexcept;
  void finishBulkClose() noexcept;
  void finishPeerFin() noexcept;
  void complete(const Completion&) noexcept;
  void deliver() noexcept;
  void finish() noexcept;
  void fail(Status) noexcept;
  void repostReleased() noexcept;
  void repostReleasedSlots() noexcept;
  void collectReleased() noexcept;
  void queueRepost(uint32_t) noexcept;
  void queueReadOffer(uint32_t) noexcept;
  bool overlapsRx(uint64_t offset, uint32_t bytes) noexcept;
  bool overlapsReadOffer(uint64_t offset, uint32_t bytes) noexcept;
  void insertRx(uint32_t slot) noexcept;
  void removeRx(uint32_t slot) noexcept;
  Config config_;
  std::shared_ptr<Resources> resources_;
  std::vector<Operation> operations_;
  // Every accepted nonempty Part owns a distinct local TX slot, including in
  // process-pool mode. Operations retire FIFO and keep all leases until then.
  // A fixed ring therefore cannot fragment; Flight/SG pointers never move.
  std::vector<Part> parts_;
  size_t partTail_{0};
  // Owner-thread scratch. Only pump's used prefix is initialized; an idle
  // progress call must not clear a maximum-sized batch of WRs.
  std::array<WorkRequest, kPostBatch> submissionScratch_;
  // A callback can reenter progress. Only its outermost invocation borrows
  // this cold-initialized CQ storage; nested invocations keep their own array.
  std::array<Completion, kPollBatch> completionScratch_;
  bool completionScratchInUse_{false};
  // Only while dispatching finish()/deliver() from a completed CQ prefix.
  // Explicit nested progress still pumps immediately; no timer/batch wait.
  bool deferCallbackWritePump_{false}, callbackWritePumpPending_{false};
  size_t progressBatchDepth_{0};
  std::vector<Lease> copyScratch_;
  std::vector<Flight> flights_;
  // Allocated only when SEND gather is explicitly enabled. Each Flight owns
  // config.sendGatherParts entries until completion, rollback or retirement.
  std::vector<SendGatherPart> sendGather_;
  std::vector<uint32_t> freeFlights_, freeReadRx_, pendingReadOffers_;
  std::vector<uint64_t> rxOffsets_;
  std::vector<uint32_t> rxLengths_;
  std::vector<uint8_t> rxFlags_;
  // Sorted resident data slots, including READs in flight. Storage is reserved
  // cold; overlap checks and delivery inspect live ranges, never RX capacity.
  std::vector<uint32_t> residentRx_;
  std::vector<uint32_t> pendingReposts_;
  std::vector<uint8_t> repostQueued_;
  struct ReadOffer {
    uint64_t sourceId{0}, remoteOffset{0}, streamOffset{0};
    uint32_t bytes{0};
    bool pending{false};
  };
  std::vector<uint8_t> controlState_;
  std::vector<uint64_t> rxSequences_, rxGenerations_, readAckReady_, readSources_;
  std::vector<ReadOffer> readOffers_;
  uint64_t localSession_{0}, peerSession_{0}, peerStride_{0}, peerReadBytes_{0};
  uint64_t bulkSequence_{0}, releasedCredit_{0}, peerWatermark_{0};
  uint64_t readAckWatermark_{0}, advertisedWatermark_{0};
  uint32_t peerRxSlots_{0};
  bool peerFin_{false}, localFinCompleted_{false};
  bool stopPosted_{false}, peerStop_{false}, peerFinPending_{false};
  // Before peerStop_, this may hold an early QUIESCED offset. It authorizes
  // neither resource retirement nor completion until the matching STOP.
  uint64_t peerStopOffset_{0};
  std::thread::id owner_;
  State state_{State::Prepared};
  mutable Counters counters_;
  size_t head_{0}, tail_{0}, count_{0}, buffered_{0};
  // Leases owned by operations, including cancelled/uncertain DMA until
  // successful retirement. Owner-thread only; FIN is accounted separately.
  size_t retainedWriteSlots_{0};
  size_t submissionHead_{0}, unsubmittedOperations_{0};
  uint64_t nextId_{1}, nextWrId_{1}, sendOffset_{0}, receiveOffset_{0}, nextReadOffset_{0};
  uint64_t releaseDrained_{0};
  size_t readyCount_{0};
  uint64_t finId_{0};
  Lease finLease_;
  bool finPosted_{false};
  ReadCallback read_{nullptr};
  ErrorCallback error_{nullptr};
  void* readContext_{nullptr};
  bool dispatching_{false};
};

// Single process service: fixed capacity, a slot reserved before accepting a
// connection. Closing publishes only a pointer; teardown runs on its thread.
class RetirementService {
 public:
  explicit RetirementService(size_t maxConnections);
  ~RetirementService();
  size_t reserve();
  void releaseReservation(size_t) noexcept;
  void submit(size_t, std::shared_ptr<Resources>) noexcept;
  size_t quarantined() const noexcept;

 private:
  struct Entry;
  std::unique_ptr<Entry[]> entries_;
  size_t capacity_;
  std::atomic<bool> stop_{false};
  std::thread worker_;
};

uint32_t get32(const std::byte*) noexcept;
uint64_t get64(const std::byte*) noexcept;
void put32(std::byte*, uint32_t) noexcept;
void put64(std::byte*, uint64_t) noexcept;

} // namespace apache::thrift::urmalab
