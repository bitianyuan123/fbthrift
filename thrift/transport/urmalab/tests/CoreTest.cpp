/* SPDX-License-Identifier: Apache-2.0 */
#include "Core.h"
#include <poll.h>
#include <atomic>
#include <cassert>
#include <cstdlib>
#define REQUIRE(expr)                                              \
  do {                                                             \
    if (!(expr)) {                                                 \
      std::cerr << "failed: " #expr << " at " << __LINE__ << "\n"; \
      std::abort();                                                \
    }                                                              \
  } while (false)
#include <cstring>
#include <iostream>
#include <string>
#include <thread>
#include "FakeProvider.h"

using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
namespace {
struct Pair {
  FakeProvider* leftProvider;
  FakeProvider* rightProvider;
  Core left, right;
  static std::unique_ptr<Provider> provider(FakeProvider*& p) {
    auto v = std::make_unique<FakeProvider>();
    p = v.get();
    return v;
  }
  static Config config() { Config c{4, 4, 64, 8}; c.signalEvery = 1; return c; }
  explicit Pair(Config c = config())
      : left(c, provider(leftProvider)),
        right(c, provider(rightProvider)) {
    leftProvider->pair(rightProvider);
    rightProvider->pair(leftProvider);
    REQUIRE(left.connect(right.endpoint()));
    REQUIRE(right.connect(left.endpoint()));
  }
  ~Pair() {
    if (left.config().transferMode != TransferMode::Send) {
      left.setReadCallback(nullptr, nullptr, nullptr);
      right.setReadCallback(nullptr, nullptr, nullptr);
      left.drain();
      right.drain();
      for (unsigned i = 0; i < 100; ++i) { left.progress(); right.progress(); }
      REQUIRE(left.state() == State::Closed && right.state() == State::Closed);
    }
    left.close();
    right.close();
    REQUIRE(left.retire());
    REQUIRE(right.retire());
  }
};
struct Result {
  int called{0};
  WriteResult result{Status::Invalid, 0};
};
void written(void* p, WriteResult r) noexcept {
  auto& out = *static_cast<Result*>(p);
  ++out.called;
  out.result = r;
}
void readString(void* p, Lease&& lease) noexcept {
  static_cast<std::string*>(p)->append(
      reinterpret_cast<const char*>(lease.data()), lease.size());
}
void noError(void*, Status) noexcept {
  REQUIRE(false);
}
void copy(Core& c, std::string_view value, Result& result) {
  Span span{reinterpret_cast<const std::byte*>(value.data()), value.size()};
  c.writeCopy(&span, 1, written, &result);
}
void registeredWriteAndOrderedRead() {
  Pair p;
  std::string output;
  Result r1, r2;
  p.right.setReadCallback(readString, noError, &output);
  auto first = p.left.acquireTx();
  std::memcpy(first.mutableData(), "abc", 3);
  first.resize(3);
  REQUIRE(p.left.write(&first, 1, written, &r1) == Status::Ok);
  copy(p.left, "def", r2);
  p.rightProvider->reverseCq = true;
  p.leftProvider->reverseCq = true;
  p.left.progress(1);
  REQUIRE(r1.called == 0 && r2.called == 0);
  p.left.progress();
  REQUIRE(r1.called == 1 && r2.called == 1);
  p.right.progress();
  REQUIRE(output == "abcdef");
  REQUIRE(
      p.left.counters().copiedTxBytes == 3 && p.left.counters().sendWrs == 2);
  REQUIRE(
      p.left.counters().registrationCalls == 1 &&
      p.right.counters().receivePosts == 6);
}
void sourceCopySurvivesCallerMutation() {
  Pair p;
  std::string output;
  Result result;
  p.leftProvider->blockSend = true;
  char value[] = "original";
  Span span{reinterpret_cast<std::byte*>(value), 8};
  p.left.writeCopy(&span, 1, written, &result);
  std::memset(value, 'x', 8);
  p.leftProvider->blockSend = false;
  p.right.setReadCallback(readString, noError, &output);
  p.left.progress();
  p.right.progress();
  p.left.progress();
  REQUIRE(
      output == "original" && result.called == 1 &&
      result.result.status == Status::Ok);
}
struct SendCloseResult {
  Result write;
  unsigned errors{0}, reads{0};
  Status error{Status::Invalid};
  std::string order;
};
void responseBeforePeerFin(Pair& p, SendCloseResult& result) {
  p.right.setReadCallback(
      [](void*, Lease&&) noexcept {},
      [](void* ptr, Status status) noexcept {
        auto& out = *static_cast<SendCloseResult*>(ptr);
        ++out.errors;
        out.error = status;
        out.order += 'e';
      }, &result);
  Span span{reinterpret_cast<const std::byte*>("reply"), 5};
  REQUIRE(p.right.writeCopy(&span, 1,
      [](void* ptr, WriteResult status) noexcept {
        auto& out = *static_cast<SendCloseResult*>(ptr);
        written(&out.write, status);
        out.order += 'w';
      }, &result) == Status::Ok);
}
void receivePeerFinFirst(Pair& p) {
  p.left.drain();
  p.left.progress();
  REQUIRE(p.left.state() == State::Closed);
  // SEND initiators are allowed to retire after their own FIN completion.
  // The receiver must not require a FIN reply to that retired queue.
  REQUIRE(p.left.retire());
  p.rightProvider->reverseCq = true;
  p.right.progress(1);
  REQUIRE(p.right.peerFinDraining());
  REQUIRE(!p.right.acquireTx());
}
void sendPeerFinWaitsForLocalCompletionBeforeEof() {
  Pair p;
  SendCloseResult result;
  std::string response;
  p.left.setReadCallback(readString, noError, &response);
  responseBeforePeerFin(p, result);
  p.left.progress();
  REQUIRE(response == "reply" && result.write.called == 0);
  receivePeerFinFirst(p);
  REQUIRE(result.write.called == 0 && result.errors == 0);
  REQUIRE(p.right.retainedWriteBytes() != 0);
  REQUIRE(p.right.counters().writeErrors == 0);
  const auto sends = p.rightProvider->sendCalls;
  p.right.progress(1);
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::Ok);
  REQUIRE(result.errors == 1 && result.error == Status::Closed);
  REQUIRE(result.order == "we");
  REQUIRE(p.right.state() == State::Closed && !p.right.peerFinDraining());
  REQUIRE(!p.right.acquireTx() && p.right.retainedWriteBytes() == 0);
  REQUIRE(p.right.counters().writeErrors == 0 && p.right.counters().sendCqes == 1);
  REQUIRE(p.rightProvider->sendCalls == sends); // No symmetric FIN submission.
}
void sendPeerFinDoesNotHideFailedLocalCompletion() {
  Pair p;
  SendCloseResult result;
  responseBeforePeerFin(p, result);
  Completion completion;
  REQUIRE(p.rightProvider->poll(&completion, 1) == 1);
  REQUIRE(!completion.receive && completion.success);
  receivePeerFinFirst(p);
  REQUIRE(result.write.called == 0 && result.errors == 0);
  completion.success = false;
  p.rightProvider->push(completion);
  p.right.progress();
  REQUIRE(p.right.state() == State::Failed);
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::ProviderError);
  REQUIRE(result.errors == 1 && result.error == Status::ProviderError);
  REQUIRE(p.right.counters().writeErrors == 1 && p.right.retainedWriteBytes() != 0);
}
void sendPeerFinCancelsUnpostedTailAfterPublishedCqe() {
  auto config = Pair::config();
  config.txSlots = 1;
  config.sendChunkBytes = 2;
  Pair p(config);
  SendCloseResult result;
  responseBeforePeerFin(p, result); // One 2-byte WR posted; 3 bytes still queued.
  REQUIRE(p.rightProvider->sendCalls == 1);
  receivePeerFinFirst(p);
  REQUIRE(result.write.called == 0 && result.errors == 0);
  p.right.progress();
  REQUIRE(p.right.state() == State::Failed);
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::Cancelled);
  REQUIRE(result.errors == 1 && result.error == Status::Cancelled);
  REQUIRE(p.right.counters().writeErrors == 1 && p.right.counters().sendCqes == 1);
  REQUIRE(p.rightProvider->sendCalls == 1); // Never posts the tail after peer FIN.
}
void sendPeerFinWithoutCqeRetainsLeaseUntilTimeoutRetirement() {
  Pair p;
  SendCloseResult result;
  responseBeforePeerFin(p, result);
  Completion withheld;
  REQUIRE(p.rightProvider->poll(&withheld, 1) == 1);
  receivePeerFinFirst(p);
  for (unsigned i = 0; i < 4; ++i) p.right.progress();
  REQUIRE(p.right.peerFinDraining() && !p.right.retire());
  REQUIRE(result.write.called == 0 && result.errors == 0);
  REQUIRE(p.right.retainedWriteBytes() != 0);
  // The AsyncTransport owner supplies the bounded timer; lack of a CQE is
  // never interpreted by Core as successful DMA completion or normal EOF.
  p.rightProvider->failRetire = true;
  p.right.close(Status::TimedOut);
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::TimedOut);
  REQUIRE(result.errors == 0 && p.right.counters().writeErrors == 1);
  REQUIRE(!p.right.retire() && p.right.retainedWriteBytes() != 0);
  p.rightProvider->failRetire = false;
  REQUIRE(p.right.retire() && p.right.retainedWriteBytes() == 0);
}
void sendCrossingFinWaitsForOwnFinCqe() {
  for (bool peerFirst : {true, false}) {
    Pair p;
    unsigned leftEof = 0, rightEof = 0;
    auto noData = [](void*, Lease&&) noexcept { REQUIRE(false); };
    auto eof = [](void* ptr, Status status) noexcept {
      REQUIRE(status == Status::Closed);
      ++*static_cast<unsigned*>(ptr);
    };
    p.left.drain();
    p.right.drain();
    // Exercise an adapter restoring callbacks after local drain began.
    p.left.setReadCallback(noData, eof, &leftEof);
    p.right.setReadCallback(noData, eof, &rightEof);
    p.left.progress(0); // Posts FIN but does not consume its CQE.
    p.right.progress(0);
    p.leftProvider->reverseCq = peerFirst;
    p.rightProvider->reverseCq = !peerFirst;
    p.left.progress(1);
    p.right.progress(1);
    REQUIRE(leftEof == 0 && rightEof == 0);
    if (peerFirst) {
      REQUIRE(p.left.peerFinDraining() && p.right.peerFinDraining());
      REQUIRE(p.left.retainedWriteBytes() != 0 && p.right.retainedWriteBytes() != 0);
      p.left.progress(1);
      p.right.progress(1);
      REQUIRE(leftEof == 1 && rightEof == 1);
    }
    // If our FIN CQE came first, local drain itself completes. The adapter
    // supplies its deferred local EOF; Core must not emit a second peer EOF.
    REQUIRE(p.left.state() == State::Closed && p.right.state() == State::Closed);
    REQUIRE(p.left.retainedWriteBytes() == 0 && p.right.retainedWriteBytes() == 0);
    REQUIRE(p.leftProvider->sendCalls == 1 && p.rightProvider->sendCalls == 1);
    REQUIRE(!p.left.acquireTx() && !p.right.acquireTx());
    REQUIRE(p.left.counters().writeErrors == 0 && p.right.counters().writeErrors == 0);
  }
}
void sendPeerFinReleasesOnlyUnpostedLocalFinLease() {
  Pair p;
  unsigned eof = 0;
  p.right.drain();
  p.rightProvider->blockSend = true;
  p.right.progress(0);
  REQUIRE(p.right.retainedWriteBytes() != 0 && p.right.counters().sendWrs == 0);
  p.right.setReadCallback([](void*, Lease&&) noexcept {},
      [](void* ptr, Status status) noexcept {
        REQUIRE(status == Status::Closed);
        ++*static_cast<unsigned*>(ptr);
      }, &eof);
  p.left.drain();
  p.left.progress();
  p.right.progress(1);
  REQUIRE(p.right.state() == State::Closed && eof == 1);
  REQUIRE(p.right.retainedWriteBytes() == 0 && p.right.counters().sendWrs == 0);
  const auto attempts = p.rightProvider->sendCalls;
  p.right.progress();
  REQUIRE(p.rightProvider->sendCalls == attempts);
}
void sendPeerFinDoesNotResumeReinstalledReadCallback() {
  Pair p;
  SendCloseResult result;
  responseBeforePeerFin(p, result);
  Completion withheld;
  REQUIRE(p.rightProvider->poll(&withheld, 1) == 1);
  receivePeerFinFirst(p);
  p.right.setReadCallback(
      [](void* ptr, Lease&&) noexcept { ++static_cast<SendCloseResult*>(ptr)->reads; },
      [](void* ptr, Status status) noexcept {
        auto& out = *static_cast<SendCloseResult*>(ptr);
        ++out.errors;
        out.error = status;
      }, &result);
  std::array<std::byte, kWireHeader + 1> frame{};
  put32(frame.data(), 0x55425231);
  put32(frame.data() + 4, 1);
  p.rightProvider->inject(frame);
  p.right.progress(1);
  REQUIRE(result.reads == 0 && result.errors == 0 && p.right.peerFinDraining());
  p.rightProvider->push(withheld);
  p.right.progress();
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::Ok);
  REQUIRE(result.reads == 0 && result.errors == 1 && result.error == Status::Closed);
}
void closeUnknownDmaAndPrefix() {
  Pair p;
  Result result;
  std::array<Lease, 2> parts;
  for (auto& part : parts) {
    part = p.left.acquireTx();
    part.resize(1);
    *part.mutableData() = std::byte{'x'};
  }
  p.left.write(parts.data(), parts.size(), written, &result);
  p.leftProvider->reverseCq = true;
  p.left.progress(1);
  p.leftProvider->failRetire = true;
  p.left.close();
  REQUIRE(
      result.called == 1 && result.result.bytes == 0 &&
      result.result.status == Status::Cancelled);
  REQUIRE(p.left.retainedWriteBytes() != 0 && !p.left.retire());
  REQUIRE(!p.left.acquireTx());
  p.left.close();
  REQUIRE(result.called == 1);
  p.leftProvider->failRetire = false;
  REQUIRE(p.left.retire());
  REQUIRE(p.left.retainedWriteBytes() == 0);
}
void poolExhaustionAndRxOwnership() {
  Pair p;
  std::array<Lease, 4> held;
  size_t received = 0;
  Result result;
  struct Context {
    std::array<Lease, 4>* held;
    size_t* received;
  } context{&held, &received};
  p.right.setReadCallback(
      [](void* ptr, Lease&& lease) noexcept {
        auto& c = *static_cast<Context*>(ptr);
        (*c.held)[(*c.received)++] = std::move(lease);
      },
      noError,
      &context);
  for (int i = 0; i < 4; ++i) {
    copy(p.left, "a", result);
    p.left.progress();
    p.right.progress();
  }
  REQUIRE(received == 4 && p.right.counters().receivePosts == 4);
  copy(p.left, "b", result);
  p.left.progress();
  REQUIRE(result.called == 4);
  // Cross-thread release wakes owner; no parser callback from this thread.
  std::thread release([&] { held[0].reset(); });
  release.join();
  pollfd fd{p.right.releaseFd(), POLLIN, 0};
  REQUIRE(::poll(&fd, 1, 0) == 1);
  p.right.setReadCallback(nullptr, noError, nullptr);
  p.right.progress();
  REQUIRE(p.right.counters().receivePosts == 5);
  p.left.progress();
  REQUIRE(result.called == 5);
  auto drains = p.left.counters().releaseDrainCalls;
  for (unsigned i = 0; i < 100; ++i) p.left.progress();
  REQUIRE(p.left.counters().releaseDrainCalls == drains); // Empty CQ polling adds no RX eventfd reads.
}
void rejectMalformedAndUncertain() {
  {
    Pair p;
    std::array<std::byte, 25> bytes{};
    bool error = false;
    p.right.setReadCallback(
        nullptr,
        [](void* c, Status s) noexcept {
          REQUIRE(s == Status::ProtocolError);
          *static_cast<bool*>(c) = true;
        },
        &error);
    p.rightProvider->inject(bytes);
    p.right.progress();
    REQUIRE(error && p.right.state() == State::Failed);
  }
  {
    Pair p;
    Result r;
    p.leftProvider->uncertainSend = true;
    copy(p.left, "x", r);
    REQUIRE(r.called == 1 && r.result.status == Status::ProviderError);
    REQUIRE(
        p.left.counters().uncertainPosts == 1 &&
        p.leftProvider->sendCalls == 1);
  }
}
void reentrantCallbacks() {
  Pair p;
  Result other;
  struct Context {
    Pair* p;
    Result* r;
    int calls{0};
  } context{&p, &other};
  auto lease = p.left.acquireTx();
  lease.resize(1);
  p.left.write(
      &lease,
      1,
      [](void* raw, WriteResult r) noexcept {
        auto& c = *static_cast<Context*>(raw);
        REQUIRE(r.status == Status::Ok);
        ++c.calls;
        copy(c.p->left, "nested", *c.r);
      },
      &context);
  p.left.progress();
  p.right.progress();
  p.left.progress();
  REQUIRE(context.calls == 1 && other.called == 1);
}
void failedPrepareKeepsRetirementOwnership() {
  auto provider = std::make_unique<FakeProvider>();
  auto* raw = provider.get();
  raw->failPrepare = true;
  raw->failRetire = true;
  Core core({4, 4, 64, 4}, std::move(provider));
  REQUIRE(core.state() == State::Failed);
  REQUIRE(core.counters().registrationCalls == 0);
  REQUIRE(!core.retire() && raw->retireCalls == 1);
  REQUIRE(core.reservedBytes() != 0);
  raw->failRetire = false;
  REQUIRE(core.retire());
}

void quarantineConsumesAdmissionCapacity() {
  auto service = std::make_shared<RetirementService>(1);
  auto reservation = service->reserve();
  auto provider = std::make_unique<FakeProvider>();
  auto* raw = provider.get();
  raw->failPrepare = true;
  raw->failRetire.store(true);
  auto core = std::make_unique<Core>(Config{4, 4, 64, 4}, std::move(provider));
  service->submit(reservation, core->resources());
  REQUIRE(service->quarantined() == 1);
  bool rejected = false;
  try {
    auto ignored = service->reserve();
    (void)ignored;
  } catch (const std::runtime_error&) {
    rejected = true;
  }
  REQUIRE(rejected);
  // A retained factory captures this same independent Resources reference.
  // Device retirement must not restore capacity while it pins the arena.
  auto externalFactoryResources = core->resources();
  core.reset();
  const auto before = raw->retireCalls.load();
  raw->failRetire.store(false);
  auto deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while (raw->retireCalls.load() <= before &&
         std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(raw->retireCalls.load() > before);
  REQUIRE(service->quarantined() == 1);
  rejected = false;
  try {
    auto ignored = service->reserve();
    (void)ignored;
  } catch (const std::runtime_error&) {
    rejected = true;
  }
  REQUIRE(rejected);
  externalFactoryResources.reset();
  while (service->quarantined() && std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(service->quarantined() == 0);
  auto next = service->reserve();
  service->releaseReservation(next);
}

void applicationLeaseConsumesAdmissionCapacity() {
  auto service = std::make_shared<RetirementService>(1);
  auto reservation = service->reserve();
  auto provider = std::make_unique<FakeProvider>();
  auto* raw = provider.get();
  raw->pair(raw);
  auto core = std::make_unique<Core>(Config{4, 4, 64, 4}, std::move(provider));
  REQUIRE(core->connect(core->endpoint()));
  auto lease = core->acquireTx();
  REQUIRE(lease);
  service->submit(reservation, core->resources());
  core->close();
  core.reset();
  auto deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while (raw->retireCalls.load() == 0 &&
         std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(raw->retireCalls.load() == 1);
  REQUIRE(service->quarantined() == 1);
  bool rejected = false;
  try {
    auto ignored = service->reserve();
    (void)ignored;
  } catch (const std::runtime_error&) {
    rejected = true;
  }
  REQUIRE(rejected);
  std::this_thread::sleep_for(std::chrono::milliseconds(8));
  REQUIRE(raw->retireCalls.load() == 1); // Do not repeat driver retirement.
  lease.reset();
  while (service->quarantined() && std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(service->quarantined() == 0);
  auto next = service->reserve();
  service->releaseReservation(next);
}

void batchSelectiveCompletionAndTail() {
  Config c{32, 64, 64, 8};
  c.batchSize = 16; c.signalEvery = 16;
  Pair p(c);
  std::vector<Lease> parts(32);
  Result result;
  std::string output;
  p.right.setReadCallback(readString, noError, &output);
  for (auto& part : parts) {
    part = p.left.acquireTx(); part.resize(1); *part.mutableData() = std::byte{'x'};
  }
  REQUIRE(p.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
  REQUIRE(p.leftProvider->batchCalls == 2);
  p.leftProvider->reverseCq = true;
  p.left.progress(1);
  REQUIRE(result.called == 0);
  p.left.progress(); p.right.progress();
  REQUIRE(result.called == 1 && result.result.bytes == 32 && output.size() == 32);
  REQUIRE(p.left.counters().sendWrs == 32 && p.left.counters().sendCqes == 2);
  REQUIRE(p.left.counters().signaledWrs == 2);
  Result tail;
  copy(p.left, "low-load-tail", tail);
  p.left.progress(); p.right.progress();
  REQUIRE(tail.called == 1); // A non-full batch never waits for future writes.
}
void uncertainBatchRetainsAllSources() {
  Config c{8, 8, 64, 8};
  Pair p(c);
  std::array<Lease, 4> parts;
  for (auto& part : parts) { part = p.left.acquireTx(); part.resize(1); }
  p.leftProvider->uncertainAfter = 2;
  Result r;
  p.left.write(parts.data(), parts.size(), written, &r);
  REQUIRE(r.called == 1 && r.result.status == Status::ProviderError);
  REQUIRE(p.left.counters().uncertainPosts == 1);
  auto calls = p.leftProvider->batchCalls;
  p.left.progress();
  REQUIRE(p.leftProvider->batchCalls == calls && p.left.retainedWriteBytes() != 0);
}
void largeRegisteredSendUsesSmallRxSlots() {
  Config c{16, 1024, 4 * 1024 * 1024, 8};
  c.sendChunkBytes = 4072;
  Pair p(c);
  const size_t bytes = 2 * 1024 * 1024 + 123;
  auto source = p.left.acquireTx(); source.resize(bytes);
  std::memset(source.mutableData(), 'L', bytes);
  std::string output;
  p.right.setReadCallback(readString, noError, &output);
  Result r;
  p.left.write(&source, 1, written, &r);
  for (unsigned i = 0; i < 1000 && (!r.called || output.size() < bytes); ++i) {
    p.right.progress(); p.left.progress();
  }
  REQUIRE(r.called == 1 && output == std::string(bytes, 'L'));
  REQUIRE(p.left.counters().copiedTxBytes == 0);
  REQUIRE(p.left.counters().sendWrs == (bytes + 4071) / 4072);
  REQUIRE(p.right.reservedBytes() < 70 * 1024 * 1024);
}
void writeImmAlignedWindowAndBudget() {
  struct Case {
    Config config;
    size_t payload, rxOffset, arenaBytes;
  };
  for (const auto& test : {
      Case{Config{64, 128, 8192, 8}, 64, 528384, 1597440},
      Case{Config{32, 32, 262144, 8}, 65536, 8392704, 16787456}}) {
    auto c = test.config;
    c.transferMode = TransferMode::WriteImm;
    c.maxArenaBytes = test.arenaBytes - 1;
    bool rejected = false;
    try { Core tooSmall(c, std::make_unique<FakeProvider>()); }
    catch (const std::invalid_argument&) { rejected = true; }
    REQUIRE(rejected);
    c.maxArenaBytes = test.arenaBytes;
    Pair p(c);
    REQUIRE(p.right.reservedBytes() == test.arenaBytes);
    auto tx = p.right.acquireTx();
    const auto base = reinterpret_cast<uintptr_t>(tx.data()) - kWireHeader;
    tx.reset();
    struct Received { std::string bytes; uintptr_t start{0}; } received;
    p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      auto& out = *static_cast<Received*>(ptr);
      out.start = reinterpret_cast<uintptr_t>(lease.data()) - kWireHeader;
      out.bytes.append(reinterpret_cast<const char*>(lease.data()), lease.size());
    }, noError, &received);
    auto source = p.left.acquireTx();
    REQUIRE(source.resize(test.payload));
    std::memset(source.mutableData(), 'A', test.payload);
    Result result;
    REQUIRE(p.left.write(&source, 1, written, &result) == Status::Ok);
    for (unsigned i = 0; i < 30; ++i) { p.right.progress(); p.left.progress(); }
    REQUIRE(result.called == 1 && result.result.status == Status::Ok);
    REQUIRE(received.bytes == std::string(test.payload, 'A'));
    REQUIRE(received.start == base + test.rxOffset);
    REQUIRE(received.start % 4096 == 0);
  }
}
void bulkWriteReadAndGracefulRetirement() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    Config c{8, 8, 4 * 1024 * 1024, 8}; c.transferMode = mode;
    Pair p(c);
    std::string output;
    p.right.setReadCallback(readString, noError, &output);
    p.rightProvider->zeroWriteNotification = true; // Providers may report only notification length.
    const size_t bytes = 2 * 1024 * 1024 + 17;
    auto source = p.left.acquireTx(); source.resize(bytes);
    std::memset(source.mutableData(), 'B', bytes);
    Result r;
    p.left.write(&source, 1, written, &r);
    p.left.progress();
    if (mode == TransferMode::Read) {
      REQUIRE(r.called == 0 && p.left.retainedWriteBytes() != 0);
    }
    for (unsigned i = 0; i < 30 && (!r.called || output.size() < bytes); ++i) {
      p.right.progress(); p.left.progress();
    }
    REQUIRE(r.called == 1 && r.result.status == Status::Ok);
    REQUIRE(output == std::string(bytes, 'B'));
    REQUIRE(p.left.counters().copiedTxBytes == 0 && p.left.counters().registrationCalls == 2);
    if (mode == TransferMode::WriteImm) {
      REQUIRE(p.left.counters().writeImmWrs == 1 && p.left.counters().writeImmBytes == bytes);
      REQUIRE(p.right.counters().writeNotifications == 1);
    } else {
      REQUIRE(p.left.counters().readOffers == 1);
      REQUIRE(p.right.counters().readWrs == 1 && p.right.counters().readBytes == bytes);
      REQUIRE(p.right.counters().readAcks == 1);
      REQUIRE(p.left.counters().wireTxBytes == bytes + 48);
      REQUIRE(p.right.counters().wireRxBytes == bytes + 48);
    }
  }
}
void bulkCreditWaitsForApplicationLease() {
  Config c{4, 4, 4096, 8}; c.transferMode = TransferMode::WriteImm;
  Pair p(c);
  std::array<Lease, 8> held;
  size_t received = 0;
  struct Context { std::array<Lease, 8>* held; size_t* received; } context{&held, &received};
  p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
    auto& c = *static_cast<Context*>(ptr); (*c.held)[(*c.received)++] = std::move(lease);
  }, noError, &context);
  Result r;
  for (unsigned i = 0; i < 4; ++i) { copy(p.left, "x", r); p.left.progress(); p.right.progress(); }
  REQUIRE(received == 4 && r.called == 4);
  copy(p.left, "y", r); p.left.progress();
  REQUIRE(r.called == 4 && p.left.counters().remoteCreditStalls > 0);
  held[1].reset(); p.right.progress(); p.left.progress();
  REQUIRE(r.called == 4); // Later slot cannot release the oldest held slot.
  held[0].reset(); p.right.progress(); p.left.progress(); p.right.progress();
  REQUIRE(r.called == 5 && received == 5);
  for (auto& lease : held) lease.reset();
  p.right.progress(); p.left.progress();
}
void exposedWindowRequiresPeerQuiescence() {
  auto provider = std::make_unique<FakeProvider>(); auto* raw = provider.get(); raw->pair(raw);
  Config c{4, 4, 4096, 4}; c.transferMode = TransferMode::WriteImm;
  Core core(c, std::move(provider));
  REQUIRE(core.connect(core.endpoint()));
  core.close();
  REQUIRE(!core.retire()); // Neither local close nor empty CQ proves remote stop.
  raw->peerQuiesced(); // Test-only proof injection after simulating peer stop.
  REQUIRE(core.retire());
}

void unsignaledErrorDoesNotReleasePrefix() {
  Config c{8, 8, 64, 8};
  Pair p(c);
  std::array<Lease, 4> parts;
  for (auto& part : parts) { part = p.left.acquireTx(); part.resize(1); }
  Result r;
  p.left.write(parts.data(), parts.size(), written, &r);
  p.leftProvider->push({1, 0, false, false}); // Error for unsignaled first WR.
  p.leftProvider->reverseCq = true;
  p.left.progress(1);
  REQUIRE(r.called == 1 && r.result.status == Status::ProviderError && r.result.bytes == 0);
  REQUIRE(p.left.retainedWriteBytes() != 0);
}
void duplicateReceiveGenerationRejected() {
  Pair p;
  Result r;
  std::string output;
  bool failed = false;
  p.right.setReadCallback(readString, [](void* ptr, Status) noexcept {
    // read context is string; test state is checked through Core below.
    (void)ptr;
  }, &output);
  copy(p.left, "x", r); p.left.progress(); p.right.progress();
  p.rightProvider->push({uint64_t{1} << 16, 25, true, true});
  p.right.progress();
  failed = p.right.state() == State::Failed;
  REQUIRE(failed && output == "x");
}
void crossingStopAndLateReadOffer() {
  Config c{4, 4, 4096, 4}; c.transferMode = TransferMode::Read;
  Pair p(c);
  std::string output;
  p.left.setReadCallback(readString, [](void*, Status status) noexcept {
    REQUIRE(status == Status::Closed);
  }, &output);
  p.left.drain();
  p.left.progress(); // STOP posted; peer has not processed it yet.
  Result r;
  copy(p.right, "offer-before-observing-stop", r);
  for (unsigned i = 0; i < 100; ++i) { p.left.progress(); p.right.progress(); }
  REQUIRE(output == "offer-before-observing-stop" && r.called == 1);
  REQUIRE(r.result.status == Status::Ok);
  REQUIRE(p.left.state() == State::Closed && p.right.state() == State::Closed);
  REQUIRE(p.left.counters().readWrs == 1);
}
void bidirectionalCreditPressureMakesProgress() {
  Config c{4, 4, 4096, 8}; c.transferMode = TransferMode::WriteImm;
  Pair p(c);
  struct Held { std::array<Lease, 8> leases; size_t count{0}; } left, right;
  auto callback = [](void* ptr, Lease&& lease) noexcept {
    auto& h = *static_cast<Held*>(ptr); h.leases[h.count++] = std::move(lease);
  };
  p.left.setReadCallback(callback, nullptr, &left);
  p.right.setReadCallback(callback, nullptr, &right);
  Result a, b;
  for (unsigned i = 0; i < 4; ++i) {
    copy(p.left, "a", a); copy(p.right, "b", b);
    p.left.progress(); p.right.progress(); p.left.progress();
  }
  REQUIRE(left.count == 4 && right.count == 4);
  copy(p.left, "c", a); copy(p.right, "d", b);
  REQUIRE(a.called == 4 && b.called == 4);
  for (auto& lease : left.leases) lease.reset();
  for (auto& lease : right.leases) lease.reset();
  for (unsigned i = 0; i < 10; ++i) { p.left.progress(); p.right.progress(); }
  REQUIRE(a.called == 5 && b.called == 5 && left.count == 5 && right.count == 5);
  for (auto& lease : left.leases) lease.reset();
  for (auto& lease : right.leases) lease.reset();
  p.left.progress(); p.right.progress();
}

void bulkOverlappingOffsetsAreProtocolErrors() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    auto lp = std::make_unique<FakeProvider>(), rp = std::make_unique<FakeProvider>();
    auto* l = lp.get(); auto* r = rp.get(); l->pair(r); r->pair(l);
    Config config{4, 4, 4096, 4}; config.transferMode = mode;
    Core left(config, std::move(lp)), right(config, std::move(rp));
    auto le = left.endpoint(), re = right.endpoint();
    REQUIRE(left.connect(re) && right.connect(le));
    bool error = false;
    right.setReadCallback(nullptr, [](void* p, Status status) noexcept {
      REQUIRE(status == Status::ProtocolError); *static_cast<bool*>(p) = true;
    }, &error);
    std::array<std::byte, 48> header{};
    put32(header.data(), 0x55425231);
    put32(header.data() + 4, 4);
    put64(header.data() + 8, 0); // Both independent records claim bytes [0,4).
    if (mode == TransferMode::Read) {
      put64(header.data() + 16, 3);
      put64(header.data() + 24, kWireHeader);
      put64(header.data() + 32, 1);
      put64(header.data() + 40, get64(le.data() + 64));
      r->inject(header);
      put64(header.data() + 24, get64(le.data() + 120) + kWireHeader);
      put64(header.data() + 32, 2);
      r->inject(header);
    } else {
      std::array<std::byte, 4> payload{};
      WorkRequest wr[2];
      for (unsigned i = 0; i < 2; ++i) {
        wr[i].id = 100 + i; wr[i].kind = WorkKind::WriteImm;
        wr[i].remoteOffset = get64(re.data() + 120) * i; wr[i].immediate = i;
        wr[i].spans = {{{header.data(), kWireHeader}, {payload.data(), 4}}};
        wr[i].count = 2;
      }
      REQUIRE(l->postBatch(wr, 2) == PostResult::Accepted);
    }
    right.progress();
    REQUIRE(error && right.state() == State::Failed);
    left.close(); right.close();
    REQUIRE(!left.retire() && !right.retire());
    // Fake DMA is synchronous and stopped; explicit test proof permits cleanup.
    l->peerQuiesced(); r->peerQuiesced();
    REQUIRE(left.retire() && right.retire());
  }
}

} // namespace
int main() {
  bulkOverlappingOffsetsAreProtocolErrors();
  unsignaledErrorDoesNotReleasePrefix();
  duplicateReceiveGenerationRejected();
  crossingStopAndLateReadOffer();
  bidirectionalCreditPressureMakesProgress();
  batchSelectiveCompletionAndTail();
  uncertainBatchRetainsAllSources();
  largeRegisteredSendUsesSmallRxSlots();
  writeImmAlignedWindowAndBudget();
  bulkWriteReadAndGracefulRetirement();
  bulkCreditWaitsForApplicationLease();
  exposedWindowRequiresPeerQuiescence();
  registeredWriteAndOrderedRead();
  sourceCopySurvivesCallerMutation();
  sendPeerFinWaitsForLocalCompletionBeforeEof();
  sendPeerFinDoesNotHideFailedLocalCompletion();
  sendPeerFinCancelsUnpostedTailAfterPublishedCqe();
  sendPeerFinWithoutCqeRetainsLeaseUntilTimeoutRetirement();
  sendCrossingFinWaitsForOwnFinCqe();
  sendPeerFinReleasesOnlyUnpostedLocalFinLease();
  sendPeerFinDoesNotResumeReinstalledReadCallback();
  closeUnknownDmaAndPrefix();
  poolExhaustionAndRxOwnership();
  rejectMalformedAndUncertain();
  reentrantCallbacks();
  failedPrepareKeepsRetirementOwnership();
  quarantineConsumesAdmissionCapacity();
  applicationLeaseConsumesAdmissionCapacity();
  std::cout
      << "28 core scenarios passed (deterministic fake; not URMA hardware validation)\n";
}
