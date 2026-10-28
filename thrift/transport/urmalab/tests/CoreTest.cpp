/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/Core.h>
#include <poll.h>
#include <atomic>
#include <algorithm>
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
void wireIntegersMatchNetworkBytesAtEveryAlignment() {
  // Expected bytes are literal protocol fixtures, not get/put round-trips.
  struct Fixture {
    uint64_t value;
    std::array<std::byte, 8> bytes;
  };
  const Fixture fixtures[]{
      {0, {}},
      {UINT64_MAX, {std::byte{0xff}, std::byte{0xff}, std::byte{0xff}, std::byte{0xff},
                    std::byte{0xff}, std::byte{0xff}, std::byte{0xff}, std::byte{0xff}}},
      {0x0123456789abcdefULL,
       {std::byte{0x01}, std::byte{0x23}, std::byte{0x45}, std::byte{0x67},
        std::byte{0x89}, std::byte{0xab}, std::byte{0xcd}, std::byte{0xef}}},
      {0x8000000000000001ULL,
       {std::byte{0x80}, std::byte{0}, std::byte{0}, std::byte{0},
        std::byte{0}, std::byte{0}, std::byte{0}, std::byte{1}}},
  };
  for (const auto& fixture : fixtures) {
    // Exact-size inputs also let ASan check an accidental widened read.
    std::byte input32[4], input64[8];
    std::memcpy(input32, fixture.bytes.data() + 4, sizeof(input32));
    std::memcpy(input64, fixture.bytes.data(), sizeof(input64));
    REQUIRE(get32(input32) == uint32_t(fixture.value));
    REQUIRE(get64(input64) == fixture.value);
    for (size_t offset = 0; offset < 16; ++offset) {
      for (size_t width : {size_t(4), size_t(8)}) {
        std::array<std::byte, 40> buffer;
        buffer.fill(std::byte{0xa5});
        auto* data = buffer.data() + offset + 1;
        const auto* expected = fixture.bytes.data() + 8 - width;
        std::memcpy(data, expected, width);
        REQUIRE((width == 4 ? get32(data) : get64(data)) ==
                (width == 4 ? uint32_t(fixture.value) : fixture.value));
        buffer.fill(std::byte{0xa5});
        if (width == 4) put32(data, uint32_t(fixture.value));
        else put64(data, fixture.value);
        for (size_t i = 0; i < buffer.size(); ++i) {
          REQUIRE(buffer[i] == (i >= offset + 1 && i < offset + 1 + width
              ? expected[i - offset - 1] : std::byte{0xa5}));
        }
      }
    }
  }
}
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
  const auto attempts = p.leftProvider->batchCalls;
  REQUIRE(p.left.progress(0) == 0); // No CQE is needed to retry unposted data.
  REQUIRE(p.leftProvider->batchCalls == attempts + 1);
  REQUIRE(p.left.counters().sendWrs == 1 && result.called == 0);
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
    p.leftProvider->blockSend = true;
    p.rightProvider->blockSend = true;
    p.left.progress(0); // A FIN with no pending data must survive unposted retry.
    p.right.progress(0);
    REQUIRE(p.left.counters().sendWrs == 0 && p.right.counters().sendWrs == 0);
    p.leftProvider->blockSend = false;
    p.rightProvider->blockSend = false;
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
    REQUIRE(p.leftProvider->sendCalls == 2 && p.rightProvider->sendCalls == 2);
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
void nestedProgressPreservesOuterCompletions() {
  // Keep each enclosing poll's returned CQE unconsumed while a nested poll
  // writes another result. This catches unguarded reuse of Core CQ storage,
  // including reuse between two recursive invocations.
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    auto config = Pair::config();
    config.transferMode = mode;
    Pair p(config);
    struct Context {
      Pair* pair;
      std::array<Completion*, 3> outputs{};
      std::array<Result, 3> results{};
      unsigned depth{0}, calls{0};
    } context{&p};
    p.leftProvider->afterPollContext = &context;
    p.leftProvider->afterPollHook =
        [](void* raw, Completion* output, size_t count) noexcept {
      auto& c = *static_cast<Context*>(raw);
      REQUIRE(count == 1 && c.depth < c.outputs.size());
      ++c.calls;
      c.outputs[c.depth] = output;
      for (unsigned i = 0; i < c.depth; ++i) REQUIRE(c.outputs[i] != output);
      const auto saved = output[0];
      if (c.depth + 1 < c.outputs.size()) {
        ++c.depth;
        copy(c.pair->left, "x", c.results[c.depth]);
        REQUIRE(c.pair->left.progress(1) == 1);
        --c.depth;
      }
      REQUIRE(saved.id == output[0].id && saved.bytes == output[0].bytes);
      REQUIRE(saved.receive == output[0].receive && saved.success == output[0].success);
      REQUIRE(saved.kind == output[0].kind && saved.immediate == output[0].immediate);
    };
    std::string output;
    p.right.setReadCallback(readString, noError, &output);
    copy(p.left, "x", context.results[0]);
    REQUIRE(p.left.progress(1) == 1);
    REQUIRE(context.calls == 3);
    p.leftProvider->afterPollHook = nullptr;
    for (unsigned i = 0; i < 10; ++i) { p.right.progress(); p.left.progress(); }
    REQUIRE(output == "xxx" && p.left.retainedWriteBytes() == 0);
    for (const auto& result : context.results)
      REQUIRE(result.called == 1 && result.result.status == Status::Ok);
    REQUIRE(p.left.state() == State::Ready && p.right.state() == State::Ready);
  }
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

void retirementProgressHintNeverAuthorizesRelease() {
  auto provider = std::make_unique<FakeProvider>();
  auto* raw = provider.get();
  raw->failPrepare = raw->failRetire = true;
  raw->retireProgressHint = true;
  Core core({4, 4, 64, 4}, std::move(provider));
  bool retry = false;
  REQUIRE(!Core::retireResources(core.resources(), &retry) && retry);
  REQUIRE(core.reservedBytes() != 0 && !core.retire());
  raw->failRetire = false;
  REQUIRE(Core::retireResources(core.resources(), &retry) && !retry);
  retry = true;
  REQUIRE(Core::retireResources(core.resources(), &retry) && !retry);
}

void retirementProgressIsFairAndNoProgressBacksOff() {
  // More entries than the service's call budget catch a cursor that is reset
  // on each yield. The blocked entry must not become a busy retry passenger.
  constexpr size_t count = 40, blocked = 13;
  struct Probe {
    size_t id{};
    std::atomic<bool>* gate{};
    std::atomic<uint64_t>* seen{};
    std::vector<size_t>* order{};
    std::vector<uint64_t> times;
  };
  std::atomic<bool> gate{false};
  std::atomic<uint64_t> seen{0};
  std::vector<size_t> order;
  order.reserve(4096);
  std::array<Probe, count> probes;
  std::vector<std::unique_ptr<Core>> cores;
  std::array<FakeProvider*, count> providers;
  auto service = std::make_unique<RetirementService>(count);
  for (size_t i = 0; i < count; ++i) {
    auto& probe = probes[i];
    probe.id = i; probe.gate = &gate; probe.seen = &seen; probe.order = &order;
    probe.times.reserve(128);
    auto provider = std::make_unique<FakeProvider>();
    auto* raw = provider.get();
    providers[i] = raw;
    raw->failPrepare = raw->failRetire = true;
    raw->retireProgressHint = i != blocked;
    raw->retireHookContext = &probe;
    raw->retireHook = [](void* context) noexcept {
      auto& p = *static_cast<Probe*>(context);
      while (!p.gate->load(std::memory_order_acquire)) std::this_thread::yield();
      if (p.order->size() < 4096) p.order->push_back(p.id);
      if (p.times.size() < 128)
        p.times.push_back(std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count());
      p.seen->fetch_or(uint64_t{1} << p.id, std::memory_order_release);
    };
    cores.push_back(std::make_unique<Core>(Config{4, 4, 64, 4}, std::move(provider)));
    service->submit(service->reserve(), cores.back()->resources());
  }
  gate.store(true, std::memory_order_release);
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while ((seen.load(std::memory_order_acquire) != (uint64_t{1} << count) - 1 ||
          providers[0]->retireCalls < 64 || providers[blocked]->retireCalls < 2) &&
         std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(seen.load() == (uint64_t{1} << count) - 1);
  REQUIRE(service->quarantined() == count); // Hints never release DMA resources.
  service.reset(); // Join before inspecting worker-only traces.
  REQUIRE(order.size() >= count);
  for (size_t i = 0; i < count; ++i) REQUIRE(order[i] == i);
  REQUIRE(probes[blocked].times.size() >= 2);
  for (size_t i = 1; i < probes[blocked].times.size(); ++i)
    REQUIRE(probes[blocked].times[i] - probes[blocked].times[i - 1] >= 2000000);
  REQUIRE(probes[0].times.size() >= 64);
  uint64_t fastestRetry = UINT64_MAX;
  for (size_t i = 1; i < probes[0].times.size(); ++i)
    fastestRetry = std::min(fastestRetry, probes[0].times[i] - probes[0].times[i - 1]);
  REQUIRE(fastestRetry < 2000000); // Old unconditional sleep fails this check.
  for (auto* raw : providers) {
    raw->retireHook = nullptr;
    raw->failRetire = false;
  }
  for (auto& core : cores) REQUIRE(core->retire());
  cores.clear();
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
  REQUIRE(p.leftProvider->batchCalls == calls && p.left.retainedWriteBytes() == 4 * 128);
  p.leftProvider->failRetire = true;
  REQUIRE(!p.left.retire() && p.left.retainedWriteBytes() == 4 * 128);
  p.leftProvider->failRetire = false;
  REQUIRE(p.left.retire() && p.left.retainedWriteBytes() == 0);
}
void retainedWriteAccountingTracksOwnershipAndReentrancy() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 16, 64, 2};
    config.transferMode = mode;
    config.signalEvery = 1;
    Pair p(config);
    std::string output;
    p.right.setReadCallback(readString, noError, &output);
    struct Context {
      Core* core;
      Result first, nested;
    } context{&p.left};
    for (unsigned round = 0; round < 5; ++round) {
      context.first = {}; context.nested = {};
      auto applicationLease = p.left.acquireTx();
      REQUIRE(applicationLease && p.left.retainedWriteBytes() == 0);
      std::array<Lease, 3> parts;
      for (auto& part : parts) {
        part = p.left.acquireTx(); part.resize(1);
        *part.mutableData() = std::byte{'a'};
      }
      p.leftProvider->blockSend = true;
      REQUIRE(p.left.write(parts.data(), parts.size(),
          [](void* pointer, WriteResult result) noexcept {
            auto& c = *static_cast<Context*>(pointer);
            written(&c.first, result);
            // This operation's leases must be uncharged before dispatching
            // callbacks, including callbacks which reuse the operation ring.
            REQUIRE(c.core->retainedWriteBytes() == 0);
            copy(*c.core, "b", c.nested);
            REQUIRE(c.core->retainedWriteBytes() == 128);
          }, &context) == Status::Ok);
      REQUIRE(p.left.retainedWriteBytes() == 3 * 128);
      applicationLease.reset(); // Factory-held leases are not Core-owned writes.
      p.left.progress(1);
      REQUIRE(p.left.retainedWriteBytes() == 3 * 128 && !context.first.called);
      p.leftProvider->blockSend = false;
      p.left.progress(1);
      REQUIRE(p.left.retainedWriteBytes() == 3 * 128 && !context.first.called);
      for (unsigned turn = 0; turn < 100 && !context.nested.called; ++turn) {
        p.left.progress(1); p.right.progress(1);
      }
      REQUIRE(context.first.called == 1 && context.nested.called == 1);
      REQUIRE(context.first.result.status == Status::Ok &&
              context.nested.result.status == Status::Ok);
      p.right.progress();
      REQUIRE(p.left.retainedWriteBytes() == 0);
      REQUIRE(output.size() == (round + 1) * 4);
    }
  }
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
  p.leftProvider->push({p.leftProvider->lastBatchFirstId, 0, false, false}); // Error for unsignaled first WR.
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
void queuedReadOffersRejectEitherNeighborAndPermitAdjacency() {
  struct Range { uint64_t offset; uint32_t bytes; bool overlaps; };
  for (const auto range : {Range{23, 2, true}, Range{40, 9, true},
                          Range{16, 8, true}, Range{24, 24, false}}) {
    auto lp = std::make_unique<FakeProvider>(), rp = std::make_unique<FakeProvider>();
    auto* l = lp.get(); auto* r = rp.get(); l->pair(r); r->pair(l);
    Config config{8, 8, 64, 8}; config.transferMode = TransferMode::Read;
    Core left(config, std::move(lp)), right(config, std::move(rp));
    const auto le = left.endpoint(), re = right.endpoint();
    REQUIRE(left.connect(re) && right.connect(le));
    bool error = false;
    right.setReadCallback(nullptr, [](void* context, Status status) noexcept {
      REQUIRE(status == Status::ProtocolError);
      *static_cast<bool*>(context) = true;
    }, &error);
    std::array<std::byte, 48> header{};
    put32(header.data(), 0x55425231);
    put64(header.data() + 16, 3);
    put64(header.data() + 40, get64(le.data() + 64));
    unsigned source = 0;
    for (const auto next : {Range{48, 8, false}, Range{16, 8, false}, range}) {
      put32(header.data() + 4, next.bytes);
      put64(header.data() + 8, next.offset);
      put64(header.data() + 24, source * get64(le.data() + 120) + kWireHeader);
      put64(header.data() + 32, ++source);
      r->inject(header);
      right.progress(1);
    }
    REQUIRE(error == range.overlaps);
    REQUIRE(right.state() == (range.overlaps ? State::Failed : State::Ready));
    REQUIRE(right.counters().readWrs == 0); // Gap before offset 16 keeps all offers queued.
    left.close(); right.close();
    l->peerQuiesced(); r->peerQuiesced();
    REQUIRE(left.retire() && right.retire());
  }
}


uint64_t sparseRxCost(TransferMode mode, uint32_t capacity) {
  Config c{8, capacity, 64, 8}; c.transferMode = mode;
  Pair p(c);
  std::string output;
  p.right.setReadCallback(readString, noError, &output);
  Result result;
  for (unsigned round = 0; round < 64; ++round) {
    copy(p.left, "abcd", result);
    for (unsigned turn = 0; turn < 8; ++turn) {
      p.left.progress(); p.right.progress();
    }
    REQUIRE(result.called == int(round + 1));
    REQUIRE(output.size() == (round + 1) * 4);
  }
  REQUIRE(p.left.counters().copiedTxBytes == 256);
  REQUIRE(p.right.counters().copiedRxBytes == 0);
  return p.right.counters().rxScanSteps;
}
void sparseRxWorkTracksTrafficNotCapacity() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    const auto small = sparseRxCost(mode, 64);
    const auto large = sparseRxCost(mode, 4096);
    REQUIRE(small == large);
    REQUIRE(large < 64 * 20);
    std::cout << "RX index visits mode=" << unsigned(mode)
              << " slots=64/4096: " << small << "/" << large << " for 64 writes\n";
  }
}
void unpostedReceiveBatchRetainsReleasedSlots() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config c{8, 8, 64, 8}; c.transferMode = mode;
    Pair p(c);
    Result result;
    std::string output;
    p.right.setReadCallback(readString, noError, &output);
    p.rightProvider->blockReceive = true;
    copy(p.left, "retry", result);
    for (unsigned turn = 0; turn < 8; ++turn) {
      p.left.progress(); p.right.progress();
    }
    REQUIRE(output == "retry");
    REQUIRE(p.right.counters().receivePosts == 8);
    REQUIRE(p.right.state() == State::Ready);
    p.rightProvider->blockReceive = false;
    // The release queue has already been drained. The pending repost alone
    // must trigger retry, including progress with no CQ budget.
    const auto receiveAttempts = p.rightProvider->receiveBatchCalls;
    REQUIRE(p.right.progress(0) == 0);
    REQUIRE(p.rightProvider->receiveBatchCalls > receiveAttempts);
    REQUIRE(p.right.counters().receivePosts > 8);
    for (unsigned turn = 0; turn < 8; ++turn) {
      p.left.progress(); p.right.progress();
    }
    REQUIRE(p.right.counters().receivePosts > 8);
    for (unsigned round = 0; round < 24; ++round) {
      copy(p.left, "x", result);
      for (unsigned turn = 0; turn < 8; ++turn) {
        p.left.progress(); p.right.progress();
      }
    }
    REQUIRE(output == "retry" + std::string(24, 'x'));
    REQUIRE(result.called == 25);
  }
}
void concurrentReceiveReleaseRecyclesOnce() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config c{65, 65, 64, 65}; c.transferMode = mode;
    Pair p(c);
    struct Holding { std::array<Lease, 65> leases; size_t count{0}; } holding;
    p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      auto& h = *static_cast<Holding*>(ptr);
      REQUIRE(h.count < h.leases.size());
      h.leases[h.count++] = std::move(lease);
    }, noError, &holding);
    Result result;
    for (unsigned round = 0; round < 8; ++round) {
      holding.count = 0;
      for (unsigned item = 0; item < 65; ++item) {
        copy(p.left, "x", result);
        for (unsigned turn = 0; turn < 4; ++turn) {
          p.left.progress(); p.right.progress();
        }
      }
      REQUIRE(holding.count == 65);
      std::atomic<unsigned> done{0};
      std::array<unsigned, 65> published{};
      std::array<std::thread, 4> workers;
      for (unsigned worker = 0; worker < workers.size(); ++worker) {
        workers[worker] = std::thread([&, worker] {
          for (size_t item = worker; item < holding.leases.size(); item += workers.size()) {
            // These non-atomic writes must become visible through the RX
            // release queue, not an acquire load of a worker-done flag or join.
            published[item] = round + 1;
            holding.leases[item].reset();
            std::this_thread::yield();
          }
          done.fetch_add(1, std::memory_order_release);
        });
      }
      const auto deadline =
          std::chrono::steady_clock::now() + std::chrono::seconds(2);
      while (p.right.snapshotCounters().rxHeldSlots &&
             std::chrono::steady_clock::now() < deadline) {
        p.right.progress(); p.left.progress();
      }
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
      for (auto value : published) REQUIRE(value == round + 1);
      for (auto& worker : workers) worker.join();
      REQUIRE(done.load(std::memory_order_acquire) == workers.size());
      for (unsigned turn = 0; turn < 8; ++turn) {
        p.left.progress(); p.right.progress();
      }
      REQUIRE(result.called == int((round + 1) * 65));
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
      REQUIRE(p.right.state() == State::Ready);
    }
  }
}
void staleSendCompletionCannotCompleteReusedFlight() {
  Pair p;
  Result first, second;
  copy(p.left, "a", first);
  Completion stale;
  REQUIRE(p.leftProvider->poll(&stale, 1) == 1);
  p.leftProvider->push(stale);
  p.left.progress();
  REQUIRE(first.called == 1 && first.result.status == Status::Ok);
  p.right.progress();
  copy(p.left, "b", second);
  REQUIRE(p.leftProvider->lastBatchFirstId != stale.id);
  REQUIRE((p.leftProvider->lastBatchFirstId & 65535) == (stale.id & 65535));
  p.leftProvider->push(stale);
  p.leftProvider->reverseCq = true;
  p.left.progress(1);
  REQUIRE(second.called == 1 && second.result.status == Status::ProtocolError);
  REQUIRE(p.left.retainedWriteBytes() != 0);
}
void oversizedPostBatchMakesBoundedReceiveProgress() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config c{16, 4, 256, 16}; c.transferMode = mode;
    c.batchSize = 16;
    c.sendChunkBytes = 32;
    Pair p(c);
    std::string output;
    p.right.setReadCallback(readString, noError, &output);
    Result result;
    if (mode == TransferMode::Send) {
      copy(p.left, std::string(256, 's'), result);
    } else {
      for (unsigned i = 0; i < 16; ++i) copy(p.left, std::string(16, 'b'), result);
    }
    for (unsigned turn = 0; turn < 256 && output.size() < 256; ++turn) {
      p.left.progress(); p.right.progress();
    }
    p.left.progress();
    REQUIRE(output.size() == 256);
    REQUIRE(result.called == (mode == TransferMode::Send ? 1 : 16));
  }
}

void reversedReadOffersCannotExhaustDestinationsBehindGap() {
  Config c{16, 4, 64, 16}; c.transferMode = TransferMode::Read;
  Pair p(c);
  p.rightProvider->reverseCq = true;
  std::string output;
  p.right.setReadCallback(readString, noError, &output);
  Result result;
  for (unsigned i = 0; i < 4; ++i) copy(p.left, "abcd", result);
  unsigned issued = 4;
  // Interleave a single reverse-order CQE with new sender offers: the oldest
  // stream offset remains at the bottom while later offers arrive.
  for (unsigned turn = 0; turn < 512 && result.called != 16; ++turn) {
    p.left.progress(1); p.right.progress(1);
    if (issued < 16) { copy(p.left, "abcd", result); ++issued; }
  }
  REQUIRE(result.called == 16 && output.size() == 64);
  REQUIRE(p.left.state() == State::Ready && p.right.state() == State::Ready);
}

void unpostedReadBatchRestoresOrderedReservations() {
  Config c{8, 8, 64, 8}; c.transferMode = TransferMode::Read;
  c.batchSize = 3;
  Pair p(c);
  p.rightProvider->blockSend = true;
  p.rightProvider->reverseCq = true;
  std::string output;
  p.right.setReadCallback(readString, noError, &output);
  Result result;
  copy(p.left, "a", result); copy(p.left, "bc", result); copy(p.left, "def", result);
  for (unsigned turn = 0; turn < 8; ++turn) {
    p.left.progress(); p.right.progress();
  }
  REQUIRE(output.empty() && result.called == 0);
  REQUIRE(p.right.counters().readWrs == 0 && p.right.state() == State::Ready);
  p.rightProvider->blockSend = false;
  for (unsigned turn = 0; turn < 16; ++turn) {
    p.left.progress(); p.right.progress();
  }
  REQUIRE(output == "abcdef" && result.called == 3);
  REQUIRE(p.right.counters().readWrs == 3);
}
void releasesAfterFinalPollDriveBulkProgress() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    Config c{8, 4, 64, 8}; c.transferMode = mode;
    Pair p(c);
    struct Holding { std::array<Lease, 5> leases; size_t count{0}; } holding;
    p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      auto& h = *static_cast<Holding*>(ptr);
      REQUIRE(h.count < h.leases.size());
      h.leases[h.count++] = std::move(lease);
    }, noError, &holding);
    Result result;
    for (unsigned item = 0; item < 4; ++item) {
      copy(p.left, "x", result);
      for (unsigned turn = 0; turn < 8; ++turn) {
        p.left.progress(); p.right.progress();
      }
    }
    REQUIRE(holding.count == 4);
    copy(p.left, "y", result);
    p.left.progress();
    const auto credit = p.right.counters().creditFrames;
    const auto reads = p.right.counters().readWrs;
    // This hook publishes precisely after progress's last pump, before the
    // final release arm. It observes releaseArmed=false and sends no wake.
    p.rightProvider->emptyPollContext = &holding.leases[0];
    p.rightProvider->emptyPollHook = [](void* lease) noexcept {
      static_cast<Lease*>(lease)->reset();
    };
    {
      Core::ProgressBatch batch(p.right);
      p.right.progress();
      REQUIRE(!p.rightProvider->emptyPollHook);
      REQUIRE(p.right.counters().creditFrames == credit);
      REQUIRE(p.right.counters().readWrs == reads);
    }
    REQUIRE(mode == TransferMode::WriteImm
        ? p.right.counters().creditFrames == credit + 1
        : p.right.counters().readWrs == reads + 1);
    for (unsigned turn = 0; turn < 16; ++turn) {
      p.left.progress(); p.right.progress();
    }
    REQUIRE(holding.count == 5 && result.called == 5);
    for (auto& lease : holding.leases) lease.reset();
    p.right.progress(); p.left.progress();
  }
}

void receiveReleaseRacingFinalArmIsNeverLost() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    auto config = Pair::config();
    config.transferMode = mode;
    Pair p(config);
    Lease held;
    p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      *static_cast<Lease*>(ptr) = std::move(lease);
    }, noError, &held);
    std::atomic<unsigned> phase{0};
    std::thread releaser([&] {
      for (;;) {
        const auto value = phase.load(std::memory_order_acquire);
        if (value == 3) return;
        if (value != 1) { std::this_thread::yield(); continue; }
        held.reset();
        phase.store(2, std::memory_order_release);
      }
    });
    Result result;
    for (unsigned round = 0; round < 512; ++round) {
      copy(p.left, "x", result);
      for (unsigned turn = 0; turn < 16; ++turn) {
        p.left.progress(); p.right.progress();
      }
      REQUIRE(held);
      p.right.consumeReleaseEvents();
      const auto posted = p.right.counters().receivePosts;
      phase.store(1, std::memory_order_release);
      { // Race the producer against turn entry, nested progress and final arm.
        Core::ProgressBatch batch(p.right);
        p.right.progress(0);
        p.right.progress(0);
      }
      while (phase.load(std::memory_order_acquire) != 2) std::this_thread::yield();
      pollfd wake{p.right.releaseFd(), POLLIN, 0};
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0 ||
              (::poll(&wake, 1, 0) == 1 && (wake.revents & POLLIN)));
      p.right.progress(0);
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
      if (mode == TransferMode::Send)
        REQUIRE(p.right.counters().receivePosts == posted + 1);
    }
    phase.store(3, std::memory_order_release);
    releaser.join();
  }
}

void receiveLeaseRearmsAfterIdleAndNestedConsumption() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    auto config = Pair::config();
    config.transferMode = mode;
    Pair p(config);
    struct Context {
      Core* owner;
      Lease held;
      unsigned calls{0};
    } context{&p.right, {}, 0};
    p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      auto& context = *static_cast<Context*>(ptr);
      ++context.calls;
      if (context.calls % 2) context.held = std::move(lease);
      else lease.reset();
      // A synchronous consume can take the count back to zero from a nested
      // progress. The next callback's lease must still re-enable notification.
      Core::ProgressBatch nested(*context.owner);
      context.owner->progress(0);
    }, noError, &context);
    Result result;
    for (unsigned round = 0; round < 64; ++round) {
      for (unsigned idle = 0; idle < 32; ++idle) p.right.progress(0);
      copy(p.left, "x", result);
      for (unsigned turn = 0; turn < 16; ++turn) {
        p.left.progress(); p.right.progress();
      }
      REQUIRE(context.calls == round + 1 && result.called == int(round + 1));
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == (context.calls % 2));
      if (context.held) {
        p.right.consumeReleaseEvents();
        std::thread producer([&] { context.held.reset(); });
        producer.join();
        pollfd wake{p.right.releaseFd(), POLLIN, 0};
        REQUIRE(::poll(&wake, 1, 0) == 1 && (wake.revents & POLLIN));
        p.right.progress(0);
        REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
      }
    }
  }
}

void resumedReadCallbackArmsCachedLeaseWithoutAnotherPoll() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    auto config = Pair::config();
    config.transferMode = mode;
    Pair p(config);
    Lease held;
    Result result;
    for (unsigned round = 0; round < 32; ++round) {
      p.right.setReadCallback(nullptr, noError, nullptr);
      copy(p.left, "cached", result);
      for (unsigned turn = 0; turn < 16; ++turn) {
        p.left.progress(); p.right.progress();
      }
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
      p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
        *static_cast<Lease*>(ptr) = std::move(lease);
      }, noError, &held);
      REQUIRE(held); // Synchronous delivery by callback installation, no poll.
      REQUIRE(std::string_view(reinterpret_cast<const char*>(held.data()), held.size()) == "cached");
      p.right.consumeReleaseEvents();
      std::thread producer([&] { held.reset(); });
      producer.join();
      pollfd wake{p.right.releaseFd(), POLLIN, 0};
      REQUIRE(::poll(&wake, 1, 0) == 1 && (wake.revents & POLLIN));
      p.right.progress(0);
      REQUIRE(p.right.snapshotCounters().rxHeldSlots == 0);
    }
  }
}

void receiveLeaseReleaseAfterOwnerDestructionKeepsResourcesAlive() {
  auto pair = std::make_unique<Pair>();
  Lease held;
  pair->right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
    *static_cast<Lease*>(ptr) = std::move(lease);
  }, noError, &held);
  Result result;
  copy(pair->left, "survive", result);
  pair->left.progress(); pair->right.progress();
  REQUIRE(held && result.called == 1);
  const auto resources = std::weak_ptr<Resources>(pair->right.resources());
  const auto releaseFd = pair->right.releaseFd();
  pair->right.close();
  REQUIRE(pair->right.retire());
  pair.reset();
  REQUIRE(!resources.expired());
  REQUIRE(std::string_view(reinterpret_cast<const char*>(held.data()), held.size()) == "survive");
  // The release writes only Resources, never an owner field after destruction.
  std::thread producer([&] { held.reset(); });
  producer.join();
  REQUIRE(resources.expired());
  pollfd wake{releaseFd, POLLIN, 0};
  REQUIRE(::poll(&wake, 1, 0) == 1 && (wake.revents & POLLNVAL));
}

void progressBatchDefersArmAndDrainsLastRelease() {
  Pair p;
  struct Holding { std::array<Lease, 3> leases; size_t count{0}; } held;
  p.right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
    auto& h = *static_cast<Holding*>(ptr);
    REQUIRE(h.count < h.leases.size());
    h.leases[h.count++] = std::move(lease);
  }, noError, &held);
  Result result;
  for (unsigned i = 0; i < 3; ++i) copy(p.left, "x", result);
  p.left.progress(); p.right.progress();
  REQUIRE(held.count == 3);
  p.right.consumeReleaseEvents();
  const auto before = p.right.counters().receivePosts;
  pollfd wake{p.right.releaseFd(), POLLIN, 0};
  {
    Core::ProgressBatch outer(p.right);
    {
      Core::ProgressBatch nested(p.right);
      p.right.progress(0);
    }
    // A nested progress/scope must not arm notification in the active turn.
    std::thread producer([&] { held.leases[0].reset(); });
    producer.join();
    REQUIRE(::poll(&wake, 1, 0) == 0);
    p.right.progress(0);
    REQUIRE(p.right.counters().receivePosts == before + 1);
    held.leases[1].reset(); // No further progress call before scope exit.
    REQUIRE(::poll(&wake, 1, 0) == 0);
  }
  REQUIRE(p.right.counters().receivePosts == before + 2);
  REQUIRE(::poll(&wake, 1, 0) == 0);
  std::thread producer([&] { held.leases[2].reset(); });
  producer.join();
  REQUIRE(::poll(&wake, 1, 0) == 1 && (wake.revents & POLLIN));
  p.right.progress(0);
  REQUIRE(p.right.counters().receivePosts == before + 3);
  REQUIRE(::poll(&wake, 1, 0) == 0);
}

void readOffersReusePreparedSession() {
  auto c = Pair::config();
  c.transferMode = TransferMode::Read;
  Pair p(c);
  const auto publicCalls = p.leftProvider->endpointCalls;
  const auto endpoint = p.left.endpoint();
  REQUIRE(p.left.endpoint() == endpoint);
  REQUIRE(p.leftProvider->endpointCalls == publicCalls + 2);
  const auto leftCalls = p.leftProvider->endpointCalls;
  const auto rightCalls = p.rightProvider->endpointCalls;
  std::string leftOutput, rightOutput;
  p.left.setReadCallback(readString, noError, &leftOutput);
  p.right.setReadCallback(readString, noError, &rightOutput);
  Result leftResult, rightResult;
  for (unsigned round = 0; round < 32; ++round) {
    copy(p.left, "L", leftResult);
    copy(p.right, "R", rightResult);
    for (unsigned turn = 0; turn < 8; ++turn) {
      p.left.progress(); p.right.progress();
    }
    REQUIRE(leftResult.called == int(round + 1) &&
            leftResult.result.status == Status::Ok);
    REQUIRE(rightResult.called == int(round + 1) &&
            rightResult.result.status == Status::Ok);
  }
  REQUIRE(leftOutput == std::string(32, 'R'));
  REQUIRE(rightOutput == std::string(32, 'L'));
  REQUIRE(p.leftProvider->endpointCalls == leftCalls);
  REQUIRE(p.rightProvider->endpointCalls == rightCalls);
}

void concurrentFactoryTxLeaseClaimsStayExclusive() {
  Config c{65, 4, 64, 8};
  Pair p(c);
  auto probe = p.left.acquireTx();
  const auto* base = probe.data();
  probe.reset();
  const size_t stride = (c.slotBytes + kWireHeader + 63) & ~size_t(63);
  std::array<std::atomic<bool>, 65> owned{};
  std::array<std::thread, 8> workers;
  auto resources = p.left.resources();
  for (auto& worker : workers) worker = std::thread([&] {
    for (unsigned iteration = 0; iteration < 1000; ++iteration) {
      auto lease = Core::acquireTx(resources);
      REQUIRE(lease);
      const auto index = size_t(lease.data() - base) / stride;
      REQUIRE(index < owned.size() && !owned[index].exchange(true));
      lease.mutableData()[0] = std::byte{42};
      owned[index].store(false);
      lease.reset();
    }
  });
  for (auto& worker : workers) worker.join();
  REQUIRE(p.left.snapshotCounters().txHeldSlots == 0);
  std::array<Lease, 65> all;
  for (auto& lease : all) { lease = p.left.acquireTx(); REQUIRE(lease); }
  REQUIRE(!p.left.acquireTx());
}

void submissionCursorSurvivesBackpressureAndRingReuse() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 3, 128, 3};
    config.transferMode = mode;
    config.sendChunkBytes = 31;
    config.batchSize = config.signalEvery = 3;
    Pair pair(config);
    pair.leftProvider->reverseCq = true;
    pair.rightProvider->reverseCq = true;
    std::string output, expected;
    pair.right.setReadCallback(readString, noError, &output);
    for (unsigned round = 0; round < 10; ++round) {
      Result results[3];
      pair.leftProvider->blockSend = true;
      for (unsigned op = 0; op < 3; ++op) {
        std::array<Lease, 2> parts;
        for (unsigned part = 0; part < parts.size(); ++part) {
          parts[part] = pair.left.acquireTx();
          REQUIRE(parts[part]);
          const char byte = char('a' + (round + op + part) % 26);
          const size_t bytes = 77 + part;
          std::memset(parts[part].mutableData(), byte, bytes);
          parts[part].resize(bytes);
          expected.append(bytes, byte);
        }
        REQUIRE(pair.left.write(parts.data(), parts.size(), written, &results[op]) == Status::Ok);
      }
      pair.left.progress(1); // Entirely unposted batches leave the cursor intact.
      for (auto& result : results) REQUIRE(result.called == 0);
      for (unsigned turn = 0; turn < 1000; ++turn) {
        // Exercise Unposted again after earlier prefixes were accepted.
        pair.leftProvider->blockSend = turn % 5 == 1;
        pair.left.progress(1);
        pair.right.progress(1);
        if (results[2].called && output.size() == expected.size()) break;
      }
      pair.leftProvider->blockSend = false;
      for (auto& result : results)
        REQUIRE(result.called == 1 && result.result.status == Status::Ok && result.result.bytes == 155);
      REQUIRE(output == expected);
    }
    REQUIRE(pair.left.counters().appTxBytes == expected.size());
    REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
    // Restore ordered control CQ delivery for the STOP/QUIESCED handshake.
    pair.leftProvider->reverseCq = pair.rightProvider->reverseCq = false;
  }
}

struct CallbackBatchEcho {
  Core* core;
  std::array<Result, 16> writes;
  size_t submitted{0};
  unsigned errors{0};
  Status lastError{Status::Ok};
  void send(char byte) noexcept {
    REQUIRE(submitted < writes.size());
    auto lease = core->acquireTx();
    REQUIRE(lease);
    lease.mutableData()[0] = std::byte(byte);
    REQUIRE(lease.resize(1));
    REQUIRE(core->write(&lease, 1, written, &writes[submitted++]) == Status::Ok);
  }
  static void echo(void* context, Lease&& lease) noexcept {
    REQUIRE(lease.size() == 1);
    auto& self = *static_cast<CallbackBatchEcho*>(context);
    self.send(char(lease.data()[0]));
  }
  static void error(void* context, Status status) noexcept {
    auto& self = *static_cast<CallbackBatchEcho*>(context);
    ++self.errors;
    self.lastError = status;
  }
};
Config callbackBatchConfig(TransferMode mode = TransferMode::Send) {
  Config config{16, 16, 64, 16};
  config.transferMode = mode;
  config.batchSize = config.signalEvery = 16;
  config.callbackBatchWrites = true;
  return config;
}
void callbackWritesFlushBeforeProgressReturns() {
  REQUIRE(!Config{}.callbackBatchWrites);
  // -1 leaves the production default untouched. Both explicit settings retain
  // their coverage, including same-callback post counts and immediate flush.
  for (int policy : {-1, 0, 1})
  for (size_t requestCount : {size_t(1), size_t(8)})
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{16, 16, 64, 16};
    config.transferMode = mode;
    config.batchSize = config.signalEvery = 16;
    if (policy >= 0) {
      config.callbackBatchWrites = bool(policy);
    }
    const bool enabled = config.callbackBatchWrites;
    Pair pair(config);
    const auto registrations = pair.right.counters().registrationCalls;
    CallbackBatchEcho echo{&pair.right};
    std::string response;
    pair.left.setReadCallback(readString, noError, &response);
    pair.right.setReadCallback(CallbackBatchEcho::echo, CallbackBatchEcho::error, &echo);
    Result requests[8];
    for (size_t i = 0; i < requestCount; ++i) {
      const char byte = char('a' + i);
      copy(pair.left, std::string_view(&byte, 1), requests[i]);
      // Independent writes still submit immediately, without waiting for a CQ.
      REQUIRE(pair.left.counters().sendWrs == i + 1);
      REQUIRE(pair.left.counters().callbackBatchedWrites == 0);
    }
    pair.right.progress();
    REQUIRE(echo.submitted == requestCount);
    REQUIRE(pair.right.counters().callbackBatchedWrites == (enabled ? requestCount : 0));
    if (mode == TransferMode::Send) {
      // Ready receive callbacks share one post and one signaled tail. A
      // single response also posts before return, without waiting to fill it.
      REQUIRE(pair.right.counters().postCalls == (enabled ? 1 : requestCount));
      REQUIRE(pair.right.counters().sendWrs == requestCount);
      REQUIRE(pair.right.counters().signaledWrs == (enabled ? 1 : requestCount));
      REQUIRE(pair.right.counters().sendCqes == (enabled ? 1 : requestCount));
      if (requestCount == 8 && policy >= 0) {
        const auto& counters = pair.right.counters();
        std::cout << "{\"event\":\"fake_callback_batch\",\"callback_batch_writes\":"
                  << (enabled ? "true" : "false") << ",\"ready_read_callbacks\":" << requestCount
                  << ",\"post_calls\":" << counters.postCalls
                  << ",\"send_wrs\":" << counters.sendWrs
                  << ",\"signaled_wrs\":" << counters.signaledWrs
                  << ",\"send_cqes\":" << counters.sendCqes
                  << ",\"callback_batched_writes\":" << counters.callbackBatchedWrites
                  << "}\n";
      }
    }
    for (unsigned turn = 0; turn < 64; ++turn) {
      pair.left.progress();
      pair.right.progress();
    }
    REQUIRE(response == std::string_view("abcdefgh").substr(0, requestCount) && echo.errors == 0);
    for (size_t i = 0; i < requestCount; ++i) {
      REQUIRE(requests[i].called == 1 && requests[i].result.status == Status::Ok);
      REQUIRE(echo.writes[i].called == 1 && echo.writes[i].result.status == Status::Ok);
    }
    REQUIRE(pair.right.counters().copiedTxBytes == 0);
    REQUIRE(pair.right.counters().registrationCalls == registrations);
    REQUIRE(pair.right.snapshotCounters().txHeldSlots == 0);
  }
}
void writeCompletionCallbacksShareCurrentBatch() {
  Pair pair(callbackBatchConfig());
  std::string received;
  pair.right.setReadCallback(readString, noError, &received);
  struct Context {
    CallbackBatchEcho followups;
    unsigned callbacks{0};
    static void done(void* ptr, WriteResult result) noexcept {
      REQUIRE(result.status == Status::Ok && result.bytes == 1);
      auto& self = *static_cast<Context*>(ptr);
      self.followups.send(char('A' + self.callbacks++));
    }
  } context{{&pair.left}};
  for (unsigned i = 0; i < 4; ++i) {
    auto lease = pair.left.acquireTx();
    REQUIRE(lease);
    lease.mutableData()[0] = std::byte('a' + i);
    lease.resize(1);
    REQUIRE(pair.left.write(&lease, 1, Context::done, &context) == Status::Ok);
  }
  REQUIRE(pair.left.counters().postCalls == 4);
  pair.left.progress();
  REQUIRE(context.callbacks == 4 && context.followups.submitted == 4);
  REQUIRE(pair.left.counters().callbackBatchedWrites == 4);
  REQUIRE(pair.left.counters().postCalls == 5);
  REQUIRE(pair.left.counters().sendWrs == 8 && pair.left.counters().signaledWrs == 5);
  pair.right.progress();
  REQUIRE(received == "abcdABCD");
  for (unsigned i = 0; i < 4; ++i)
    REQUIRE(context.followups.writes[i].called == 1 && context.followups.writes[i].result.status == Status::Ok);
}
void nestedProgressFlushesCallbackWritesAndRestoresOuterBatch() {
  Pair pair(callbackBatchConfig());
  std::string response;
  pair.left.setReadCallback(readString, noError, &response);
  struct Context {
    CallbackBatchEcho echo;
    static void read(void* ptr, Lease&&) noexcept {
      auto& self = *static_cast<Context*>(ptr);
      self.echo.send('a');
      self.echo.send('b');
      REQUIRE(self.echo.core->counters().postCalls == 0);
      self.echo.core->progress(0); // Explicit progress flushes, even before callback return.
      REQUIRE(self.echo.core->counters().postCalls == 1);
      self.echo.send('c');
      REQUIRE(self.echo.core->counters().postCalls == 1); // Outer scope restored.
    }
  } context{{&pair.right}};
  pair.right.setReadCallback(Context::read, noError, &context);
  Result request;
  copy(pair.left, "x", request);
  pair.right.progress();
  REQUIRE(pair.right.counters().postCalls == 2);
  REQUIRE(pair.right.counters().sendWrs == 3 && pair.right.counters().signaledWrs == 2);
  REQUIRE(pair.right.counters().callbackBatchedWrites == 3);
  pair.left.progress();
  REQUIRE(response == "abc");
  for (unsigned i = 0; i < 3; ++i)
    REQUIRE(context.echo.writes[i].called == 1 && context.echo.writes[i].result.status == Status::Ok);
}
void callbackBatchUnpostedRetriesAndUncertainDoesNotReplay() {
  for (bool uncertain : {false, true}) {
    Pair pair(callbackBatchConfig());
    CallbackBatchEcho echo{&pair.right};
    std::string response;
    pair.left.setReadCallback(readString, noError, &response);
    pair.right.setReadCallback(CallbackBatchEcho::echo, CallbackBatchEcho::error, &echo);
    Result requests[3];
    for (unsigned i = 0; i < 3; ++i) {
      const char byte = char('a' + i);
      copy(pair.left, std::string_view(&byte, 1), requests[i]);
    }
    pair.rightProvider->blockSend = !uncertain;
    pair.rightProvider->uncertainAfter = uncertain ? 1 : SIZE_MAX;
    pair.right.progress();
    REQUIRE(echo.submitted == 3 && pair.right.counters().callbackBatchedWrites == 3);
    REQUIRE(pair.right.counters().postCalls == 1);
    REQUIRE(pair.right.counters().attemptedBatchWrs == 3);
    REQUIRE(pair.right.counters().acceptedBatchPosts == 0);
    REQUIRE(pair.right.counters().acceptedBatchWrs == 0);
    REQUIRE(pair.right.snapshotCounters().txHeldSlots == 3);
    if (uncertain) {
      REQUIRE(pair.right.state() == State::Failed);
      REQUIRE(echo.errors == 1 && echo.lastError == Status::ProviderError);
      REQUIRE(pair.right.counters().uncertainPosts == 1);
      REQUIRE(pair.right.counters().uncertainBatchPosts == 1);
      REQUIRE(pair.right.counters().unpostedBatchPosts == 0);
      for (unsigned i = 0; i < 3; ++i)
        REQUIRE(echo.writes[i].called == 1 && echo.writes[i].result.status == Status::ProviderError);
      pair.right.progress();
      REQUIRE(pair.right.counters().postCalls == 1); // Unknown DMA is never replayed.
      REQUIRE(pair.right.snapshotCounters().txHeldSlots == 3);
      REQUIRE(pair.right.retire());
      REQUIRE(pair.right.snapshotCounters().txHeldSlots == 0);
      pair.left.progress(); // Finish request callbacks while their contexts live.
    } else {
      for (unsigned i = 0; i < 3; ++i) REQUIRE(echo.writes[i].called == 0);
      pair.rightProvider->blockSend = false;
      pair.right.progress();
      pair.left.progress();
      REQUIRE(response == "abc" && echo.errors == 0);
      REQUIRE(pair.right.counters().postCalls == 2 && pair.right.counters().sendWrs == 3);
      REQUIRE(pair.right.counters().attemptedBatchWrs == 6);
      REQUIRE(pair.right.counters().acceptedBatchPosts == 1);
      REQUIRE(pair.right.counters().acceptedBatchWrs == 3);
      REQUIRE(pair.right.counters().acceptedPostWrsHistogram[2] == 1);
      REQUIRE(pair.right.counters().unpostedBatchPosts == 1);
      REQUIRE(pair.right.counters().uncertainBatchPosts == 0);
      REQUIRE(pair.right.counters().signaledWrs == 1);
      for (unsigned i = 0; i < 3; ++i)
        REQUIRE(echo.writes[i].called == 1 && echo.writes[i].result.status == Status::Ok);
    }
    for (auto& request : requests) REQUIRE(request.called == 1);
  }
}

void batchCountersSeparateInputFragmentationAndFin() {
  Config config{64, 128, 128, 64};
  config.batchSize = config.signalEvery = 16;
  config.sendChunkBytes = 64;
  Pair pair(config);
  std::string received;
  pair.right.setReadCallback(readString, noError, &received);
  const size_t sizes[]{1, 2, 3, 5, 9, 17, 33};
  for (auto count : sizes) {
    std::vector<Lease> parts(count);
    Result result;
    for (auto& part : parts) {
      part = pair.left.acquireTx();
      REQUIRE(part && part.resize(1));
      part.mutableData()[0] = std::byte{'x'};
    }
    REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
    pair.left.progress();
    pair.right.progress();
    REQUIRE(result.called == 1 && result.result.status == Status::Ok);
  }
  REQUIRE(received == std::string(70, 'x'));
  const auto input = pair.left.counters();
  REQUIRE(input.acceptedWriteOperations == 7 && input.acceptedWriteParts == 70);
  REQUIRE((input.writePartsHistogram == std::array<uint64_t, 7>{1, 1, 1, 1, 1, 1, 1}));
  REQUIRE(input.acceptedBatchPosts == 10 && input.acceptedBatchWrs == 70);
  REQUIRE((input.acceptedPostWrsHistogram == std::array<uint64_t, 7>{3, 1, 1, 1, 4, 0, 0}));
  auto part = pair.left.acquireTx();
  REQUIRE(part && part.resize(128));
  std::memset(part.mutableData(), 'y', 128);
  Result fragmented;
  REQUIRE(pair.left.write(&part, 1, written, &fragmented) == Status::Ok);
  pair.left.progress();
  pair.right.progress();
  REQUIRE(fragmented.called == 1 && fragmented.result.status == Status::Ok);
  REQUIRE(received == std::string(70, 'x') + std::string(128, 'y'));
  REQUIRE(pair.left.counters().acceptedWriteOperations == 8);
  REQUIRE(pair.left.counters().acceptedWriteParts == 71);
  REQUIRE(pair.left.counters().acceptedBatchWrs == 72);
  REQUIRE(pair.left.counters().writePartsHistogram[0] == 2);
  REQUIRE(pair.left.counters().acceptedPostWrsHistogram[1] == 2);
  Result invalid;
  REQUIRE(pair.left.write(nullptr, 0, written, &invalid) == Status::Invalid);
  REQUIRE(invalid.called == 1);
  REQUIRE(pair.left.counters().acceptedWriteOperations == 8);
  pair.left.drain();
  pair.left.progress();
  REQUIRE(pair.left.state() == State::Closed);
  REQUIRE(pair.left.counters().sendWrs == 73);
  REQUIRE(pair.left.counters().postCalls == 12);
  REQUIRE(pair.left.counters().acceptedBatchPosts == 11);
  REQUIRE(pair.left.counters().acceptedBatchWrs == 72);
}

Config sendGatherConfig(uint32_t gather) {
  Config config{32, 32, 128, 32};
  config.sendGatherParts = gather;
  config.sendChunkBytes = 64;
  return config;
}
std::vector<Lease> gatheredInput(Core& core, const std::vector<size_t>& sizes,
                                 std::string& expected) {
  std::vector<Lease> parts(sizes.size());
  for (size_t i = 0; i < sizes.size(); ++i) {
    parts[i] = core.acquireTx();
    REQUIRE(parts[i] && parts[i].resize(sizes[i]));
    std::memset(parts[i].mutableData(), int('a' + i % 26), sizes[i]);
    expected.append(sizes[i], char('a' + i % 26));
  }
  return parts;
}
void gatheredSendUsesReadyPartsWithoutWaitingOrCopy() {
  for (uint32_t gather : {1u, 8u, 12u}) {
    Pair pair(sendGatherConfig(gather));
    Result result;
    std::string expected, received;
    pair.right.setReadCallback(readString, noError, &received);
    auto parts = gatheredInput(pair.left, std::vector<size_t>(8, 7), expected);
    REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
    auto counters = pair.left.counters();
    REQUIRE(counters.acceptedWriteParts == 8 && counters.acceptedWriteOperations == 1);
    REQUIRE(counters.sendWrs == (gather == 1 ? 8 : 1));
    REQUIRE(counters.acceptedBatchPosts == 1 && counters.signaledWrs == 1);
    REQUIRE(counters.gatheredSendWrs == (gather == 1 ? 0 : 1));
    REQUIRE(counters.gatheredSendParts == (gather == 1 ? 0 : 8));
    REQUIRE(counters.gatheredSendBytes == (gather == 1 ? 0 : 56));
    REQUIRE(result.called == 0 && pair.left.snapshotCounters().txHeldSlots == 8);
    pair.left.progress();
    pair.right.progress();
    REQUIRE(result.called == 1 && result.result.status == Status::Ok && received == expected);
    REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
    REQUIRE(pair.left.counters().copiedTxBytes == 0 && pair.right.counters().copiedRxBytes == 0);
    // A single ready Part goes out immediately even with room for 11 more.
    Result single;
    std::string extra;
    auto one = gatheredInput(pair.left, {1}, extra);
    REQUIRE(pair.left.write(one.data(), one.size(), written, &single) == Status::Ok);
    REQUIRE(pair.left.counters().sendWrs == counters.sendWrs + 1);
    pair.left.progress(); pair.right.progress();
    REQUIRE(single.called == 1 && single.result.status == Status::Ok);
    REQUIRE(received == expected + extra);
  }
}
void gatheredSendRespectsPartByteLimitsAndReversedCompletions() {
  auto config = sendGatherConfig(3);
  config.batchSize = config.signalEvery = 2;
  Pair pair(config);
  Result result;
  std::string expected, received;
  pair.right.setReadCallback(readString, noError, &received);
  pair.leftProvider->reverseCq = pair.rightProvider->reverseCq = true;
  auto parts = gatheredInput(pair.left, {40, 40, 1, 1, 1, 70, 2}, expected);
  REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
  REQUIRE(pair.left.counters().sendWrs == 4 && pair.left.counters().acceptedBatchPosts == 2);
  REQUIRE(pair.left.counters().gatheredSendWrs == 4 && pair.left.counters().gatheredSendParts == 9);
  pair.left.progress(1); // Last CQ arrives first; no early operation callback.
  REQUIRE(result.called == 0 && pair.left.snapshotCounters().txHeldSlots == 7);
  pair.left.progress(); pair.right.progress();
  REQUIRE(result.called == 1 && result.result.status == Status::Ok && received == expected);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}
void gatheredSendRollsBackUnpostedAndRetainsUncertainSources() {
  for (bool uncertain : {false, true}) {
    Pair pair(sendGatherConfig(3));
    Result result;
    std::string expected, received;
    pair.right.setReadCallback(readString, noError, &received);
    pair.leftProvider->blockSend = !uncertain;
    pair.leftProvider->uncertainAfter = uncertain ? 1 : SIZE_MAX;
    auto parts = gatheredInput(pair.left, std::vector<size_t>(12, 1), expected);
    REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
    REQUIRE(pair.left.counters().attemptedBatchWrs == 4);
    REQUIRE(pair.left.counters().acceptedBatchPosts == 0);
    REQUIRE(pair.left.counters().gatheredSendWrs == 0);
    REQUIRE(pair.left.snapshotCounters().txHeldSlots == 12);
    if (uncertain) {
      REQUIRE(pair.left.state() == State::Failed && result.called == 1);
      REQUIRE(result.result.status == Status::ProviderError);
      pair.left.progress(); pair.right.progress();
      REQUIRE(pair.left.counters().postCalls == 1 && received == expected.substr(0, 3));
      REQUIRE(pair.left.snapshotCounters().txHeldSlots == 12);
      REQUIRE(pair.left.retire() && pair.left.snapshotCounters().txHeldSlots == 0);
    } else {
      REQUIRE(result.called == 0);
      pair.leftProvider->blockSend = false;
      pair.left.progress(); pair.right.progress();
      REQUIRE(result.called == 1 && result.result.status == Status::Ok && received == expected);
      REQUIRE(pair.left.counters().attemptedBatchWrs == 8);
      REQUIRE(pair.left.counters().unpostedBatchPosts == 1);
      REQUIRE(pair.left.counters().gatheredSendWrs == 4);
      REQUIRE(pair.left.counters().gatheredSendParts == 12);
      REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
    }
  }
}
void gatheredSendCloseRetainsEverySourceUntilRetirement() {
  Pair pair(sendGatherConfig(8));
  Result result;
  std::string expected;
  auto parts = gatheredInput(pair.left, std::vector<size_t>(8, 1), expected);
  REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
  REQUIRE(pair.left.counters().gatheredSendWrs == 1);
  pair.left.close();
  REQUIRE(result.called == 1 && result.result.status == Status::Cancelled);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 8);
  pair.left.progress();
  REQUIRE(result.called == 1 && pair.left.counters().postCalls == 1);
  REQUIRE(pair.left.retire());
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}
void movedLeasePreservesTrimmedOwnership() {
  Pair pair;
  auto original = pair.left.acquireTx();
  std::memcpy(original.mutableData(), "abcd", 4);
  REQUIRE(original.resize(4) && original.trimStart(1));
  const auto* data = original.data();
  Lease moved(std::move(original));
  REQUIRE(!original && moved && moved.data() == data && moved.size() == 3);
  REQUIRE(std::memcmp(moved.data(), "bcd", 3) == 0);
  auto replacement = pair.left.acquireTx();
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 2);
  replacement = std::move(moved); // Assignment must still release a live target.
  REQUIRE(!moved && replacement.data() == data && replacement.size() == 3);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 1);
  replacement.reset();
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}

void completedPrivateTxPublishesEveryWordBeforeCallback() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{129, 129, 64, 8};
    config.transferMode = mode;
    config.maxParts = 129;
    config.sendGatherParts = mode == TransferMode::Send ? 8 : 1;
    Pair pair(config);
    std::string expected, received;
    pair.right.setReadCallback(readString, noError, &received);
    auto parts = gatheredInput(pair.left, std::vector<size_t>(129, 1), expected);
    // Revisit word 0 after publishing word 1, then reach the partial word 2.
    std::rotate(parts.begin() + 1, parts.begin() + 64, parts.begin() + 65);
    expected.clear();
    for (const auto& lease : parts)
      expected.append(reinterpret_cast<const char*>(lease.data()), lease.size());
    struct Reacquire {
      Core* core;
      unsigned calls{0};
      static void done(void* pointer, WriteResult result) noexcept {
        auto& self = *static_cast<Reacquire*>(pointer);
        REQUIRE(result.status == Status::Ok && result.bytes == 129);
        REQUIRE(self.core->snapshotCounters().txHeldSlots == 0);
        std::vector<Lease> leases;
        for (unsigned i = 0; i < 129; ++i) {
          auto lease = self.core->acquireTx();
          REQUIRE(lease);
          leases.push_back(std::move(lease));
        }
        REQUIRE(self.core->snapshotCounters().txHeldSlots == 129);
        ++self.calls;
      }
    } callback{&pair.left};
    pair.leftProvider->reverseCq = pair.rightProvider->reverseCq = true;
    REQUIRE(pair.left.write(parts.data(), parts.size(), Reacquire::done, &callback) == Status::Ok);
    for (unsigned i = 0; i < 1024 && !callback.calls; ++i) {
      pair.left.progress(1); pair.right.progress(1);
    }
    pair.right.progress(256);
    REQUIRE(callback.calls == 1 && received == expected);
    REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
    pair.leftProvider->reverseCq = pair.rightProvider->reverseCq = false;
    // Drain the deliberately large control/credit population before the
    // fixture's bounded shutdown; completion reentry has already been checked.
    for (unsigned i = 0; i < 256; ++i) {
      pair.left.progress(); pair.right.progress();
    }
  }
}

void completedTxWordsAllowConcurrentFactoryAcquisition() {
  Config config{129, 129, 64, 8};
  config.maxParts = 129;
  config.sendGatherParts = 8;
  Pair pair(config);
  std::string expected, received;
  auto parts = gatheredInput(pair.left, std::vector<size_t>(129, 1), expected);
  pair.right.setReadCallback(readString, noError, &received);
  std::atomic<bool> started{false};
  std::atomic<unsigned> acquired{0};
  std::thread producer([&] {
    std::vector<Lease> held;
    auto resources = pair.left.resources();
    started.store(true, std::memory_order_release);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (held.size() != 129 && std::chrono::steady_clock::now() < deadline) {
      auto lease = Core::acquireTx(resources);
      if (!lease) { std::this_thread::yield(); continue; }
      for (const auto& previous : held) REQUIRE(previous.data() != lease.data());
      std::memset(lease.mutableData(), 'z', lease.capacity());
      held.push_back(std::move(lease));
      acquired.fetch_add(1, std::memory_order_release);
    }
    REQUIRE(held.size() == 129);
  });
  while (!started.load(std::memory_order_acquire)) std::this_thread::yield();
  Result result;
  REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
  pair.leftProvider->reverseCq = true;
  pair.left.progress(1); // Later CQ first: not all Parts are complete yet.
  REQUIRE(result.called == 0 && acquired.load(std::memory_order_acquire) == 0);
  pair.left.progress();
  producer.join();
  pair.right.progress(256);
  REQUIRE(result.called == 1 && result.result.status == Status::Ok);
  REQUIRE(received == expected && acquired.load() == 129);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}

void gatheredSendCompletionReentryReusesAllSources() {
  Pair pair(sendGatherConfig(8));
  struct Context {
    Core* core;
    unsigned completed{0};
    static void done(void* p, WriteResult result) noexcept {
      auto& self = *static_cast<Context*>(p);
      REQUIRE(result.status == Status::Ok && result.bytes == 3);
      if (++self.completed == 100) return;
      self.submit();
    }
    void submit() {
      std::string ignored;
      auto parts = gatheredInput(*core, {1, 1, 1}, ignored);
      REQUIRE(core->write(parts.data(), parts.size(), done, this) == Status::Ok);
    }
  } context{&pair.left};
  std::string received;
  pair.right.setReadCallback(readString, noError, &received);
  context.submit();
  for (unsigned i = 0; i < 200 && context.completed < 100; ++i) {
    pair.left.progress(1); pair.right.progress();
  }
  REQUIRE(context.completed == 100 && received.size() == 300);
  REQUIRE(pair.left.counters().gatheredSendWrs == 100);
  REQUIRE(pair.left.counters().gatheredSendParts == 300);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}
void gatheredSendAcceptedPrefixSurvivesLaterUnpostedBatch() {
  auto config = sendGatherConfig(3);
  config.rxSlots = 2;
  config.batchSize = config.signalEvery = 2;
  Pair pair(config);
  Result result;
  std::string expected, received;
  pair.right.setReadCallback(readString, noError, &received);
  auto parts = gatheredInput(pair.left, {40, 40, 1, 1, 1, 70, 2}, expected);
  REQUIRE(pair.left.write(parts.data(), parts.size(), written, &result) == Status::Ok);
  REQUIRE(pair.left.counters().acceptedBatchWrs == 2);
  REQUIRE(pair.left.counters().unpostedBatchPosts == 1);
  pair.leftProvider->reverseCq = pair.rightProvider->reverseCq = true;
  for (unsigned i = 0; i < 20 && result.called == 0; ++i) {
    pair.right.progress(); pair.left.progress();
  }
  pair.right.progress();
  REQUIRE(result.called == 1 && result.result.status == Status::Ok && received == expected);
  REQUIRE(pair.left.counters().acceptedBatchWrs == 4);
  REQUIRE(pair.left.counters().gatheredSendParts == 9);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
}
void gatheredSendPeerFinWaitsForEverySourceCompletion() {
  Pair pair(sendGatherConfig(12));
  SendCloseResult result;
  std::string expected, received;
  pair.left.setReadCallback(readString, noError, &received);
  pair.right.setReadCallback([](void*, Lease&&) noexcept {},
      [](void* ptr, Status status) noexcept {
        auto& result = *static_cast<SendCloseResult*>(ptr);
        ++result.errors;
        result.error = status;
        result.order += 'e';
      }, &result);
  auto parts = gatheredInput(pair.right, std::vector<size_t>(12, 1), expected);
  REQUIRE(pair.right.write(parts.data(), parts.size(),
      [](void* ptr, WriteResult status) noexcept {
        auto& result = *static_cast<SendCloseResult*>(ptr);
        written(&result.write, status);
        result.order += 'w';
      }, &result) == Status::Ok);
  REQUIRE(pair.right.counters().gatheredSendWrs == 1);
  REQUIRE(pair.right.counters().gatheredSendParts == 12);
  pair.left.progress();
  REQUIRE(received == expected);
  receivePeerFinFirst(pair);
  REQUIRE(result.write.called == 0 && result.errors == 0);
  REQUIRE(pair.right.snapshotCounters().txHeldSlots == 12);
  pair.right.progress();
  REQUIRE(result.write.called == 1 && result.write.result.status == Status::Ok);
  REQUIRE(result.errors == 1 && result.error == Status::Closed && result.order == "we");
  REQUIRE(pair.right.snapshotCounters().txHeldSlots == 0);
}
void invalidGatherConfigurationFailsBeforeProviderPreparation() {
  for (unsigned invalid : {0u, 13u, 100u}) {
    bool rejected = false;
    try { Core core(sendGatherConfig(invalid), std::make_unique<FakeProvider>()); }
    catch (const std::invalid_argument&) { rejected = true; }
    REQUIRE(rejected);
  }
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    bool rejected = false;
    auto config = sendGatherConfig(2);
    config.transferMode = mode;
    try { Core core(config, std::make_unique<FakeProvider>()); }
    catch (const std::invalid_argument&) { rejected = true; }
    REQUIRE(rejected);
  }
}
void callbackBatchCloseCancelsExactlyOnceBeforePosting() {
  Pair pair(callbackBatchConfig());
  struct Context {
    CallbackBatchEcho echo;
    static void read(void* ptr, Lease&&) noexcept {
      auto& self = *static_cast<Context*>(ptr);
      self.echo.send('a');
      self.echo.send('b');
      self.echo.core->close();
    }
  } context{{&pair.right}};
  pair.right.setReadCallback(Context::read, noError, &context);
  Result request;
  copy(pair.left, "x", request);
  pair.right.progress();
  REQUIRE(pair.right.state() == State::Closed);
  REQUIRE(pair.right.counters().callbackBatchedWrites == 2);
  REQUIRE(pair.right.counters().postCalls == 0 && pair.right.counters().sendWrs == 0);
  for (unsigned i = 0; i < 2; ++i)
    REQUIRE(context.echo.writes[i].called == 1 && context.echo.writes[i].result.status == Status::Cancelled);
  pair.right.progress();
  pair.right.close();
  for (unsigned i = 0; i < 2; ++i) REQUIRE(context.echo.writes[i].called == 1);
  REQUIRE(pair.right.retire());
  REQUIRE(pair.right.snapshotCounters().txHeldSlots == 0);
  pair.left.progress();
  REQUIRE(request.called == 1);
}
void callbackResponsesArePostedBeforeFollowingSendFin() {
  for (unsigned behavior = 0; behavior < 3; ++behavior) {
    Pair pair(callbackBatchConfig());
    CallbackBatchEcho echo{&pair.right};
    pair.right.setReadCallback(CallbackBatchEcho::echo, CallbackBatchEcho::error, &echo);
    Result requests[2];
    copy(pair.left, "a", requests[0]);
    copy(pair.left, "b", requests[1]);
    pair.left.drain();
    pair.left.progress();
    REQUIRE(pair.left.state() == State::Closed);
    pair.rightProvider->reverseCq = true; // Delivery must order data before FIN.
    pair.rightProvider->blockSend = behavior == 1;
    pair.rightProvider->uncertainAfter = behavior == 2 ? 1 : SIZE_MAX;
    pair.right.progress();
    REQUIRE(echo.submitted == 2 && pair.right.counters().callbackBatchedWrites == 2);
    REQUIRE(pair.right.counters().postCalls == 1);
    REQUIRE(echo.errors == 1);
    if (behavior == 0) {
      REQUIRE(pair.right.state() == State::Closed && echo.lastError == Status::Closed);
      REQUIRE(pair.right.counters().sendWrs == 2 && pair.right.counters().signaledWrs == 1);
      for (unsigned i = 0; i < 2; ++i)
        REQUIRE(echo.writes[i].called == 1 && echo.writes[i].result.status == Status::Ok);
    } else {
      REQUIRE(pair.right.state() == State::Failed);
      const auto expected = behavior == 1 ? Status::Cancelled : Status::ProviderError;
      REQUIRE(echo.lastError == expected);
      for (unsigned i = 0; i < 2; ++i)
        REQUIRE(echo.writes[i].called == 1 && echo.writes[i].result.status == expected);
      REQUIRE(pair.right.snapshotCounters().txHeldSlots == 2);
    }
  }
}

void fixedPartRingWrapsMixedWritesWithoutMovingFlightSources() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    for (uint32_t gather : {1u, 8u}) {
      if (mode != TransferMode::Send && gather != 1) continue;
      Config config{17, 64, 64, 32};
      config.transferMode = mode;
      config.sendGatherParts = gather;
      config.signalEvery = 4;
      Pair pair(config);
      std::string actual, expected;
      pair.right.setReadCallback(readString, nullptr, &actual);
      uint32_t random = 0x2742026;
      auto next = [&] { random = random * 1664525u + 1013904223u; return random; };
      for (unsigned round = 0; round < 512; ++round) {
        // Non-power-of-two capacity, mixed operation/part sizes and varying
        // total occupancy force independent Operation and Part ring wrap.
        size_t remaining = 1 + next() % config.txSlots;
        const auto occupancy = remaining;
        std::array<Result, 17> results;
        size_t writes = 0;
        pair.leftProvider->blockSend = round % 5 == 0;
        pair.leftProvider->reverseCq = round % 2;
        pair.rightProvider->reverseCq = round % 3 == 0;
        while (remaining) {
          size_t count = 1 + next() % remaining;
          std::array<Lease, 17> input;
          for (size_t i = 0; i < count; ++i) {
            input[i] = pair.left.acquireTx();
            REQUIRE(input[i]);
            size_t bytes = 1 + next() % 47;
            char value = char('a' + next() % 26);
            std::memset(input[i].mutableData(), value, bytes);
            REQUIRE(input[i].resize(bytes));
            expected.append(bytes, value);
          }
          REQUIRE(pair.left.write(input.data(), count, written, &results[writes++]) == Status::Ok);
          for (size_t i = 0; i < count; ++i) REQUIRE(!input[i]);
          remaining -= count;
        }
        REQUIRE(pair.left.snapshotCounters().txHeldSlots == occupancy);
        pair.leftProvider->blockSend = false;
        for (unsigned spin = 0; spin < 1000 &&
             (results[writes - 1].called == 0 || actual.size() != expected.size()); ++spin) {
          pair.right.progress(1 + next() % 7);
          pair.left.progress(1 + next() % 7);
        }
        for (size_t i = 0; i < writes; ++i)
          REQUIRE(results[i].called == 1 && results[i].result.status == Status::Ok);
        REQUIRE(actual == expected);
        REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
      }
    }
  }
}

void wrappedPartRingKeepsUncertainDmaUntilRetirement() {
  Config config{13, 32, 64, 16};
  config.sendGatherParts = 8;
  Pair pair(config);
  std::string received;
  pair.right.setReadCallback(readString, nullptr, &received);
  std::array<Lease, 11> warm;
  for (auto& lease : warm) {
    lease = pair.left.acquireTx();
    REQUIRE(lease.resize(1));
    *lease.mutableData() = std::byte{'w'};
  }
  Result first;
  REQUIRE(pair.left.write(warm.data(), warm.size(), written, &first) == Status::Ok);
  pair.right.progress(); pair.left.progress();
  REQUIRE(first.called == 1 && first.result.status == Status::Ok);
  std::array<Lease, 5> wrap;
  for (auto& lease : wrap) {
    lease = pair.left.acquireTx();
    REQUIRE(lease.resize(1));
    *lease.mutableData() = std::byte{'u'};
  }
  pair.leftProvider->uncertainSend = true;
  Result uncertain;
  REQUIRE(pair.left.write(wrap.data(), wrap.size(), written, &uncertain) == Status::Ok);
  REQUIRE(uncertain.called == 1 && uncertain.result.status == Status::ProviderError);
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 5);
  REQUIRE(!pair.left.acquireTx());
  pair.leftProvider->failRetire = true;
  REQUIRE(!pair.left.retire());
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 5);
  pair.leftProvider->failRetire = false;
  REQUIRE(pair.left.retire());
  REQUIRE(pair.left.snapshotCounters().txHeldSlots == 0);
  REQUIRE(uncertain.called == 1);
}

void bulkClosingControlsMayBeObservedInReverseOrder() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    for (size_t budget : {size_t(1), size_t(64)}) {
      Config config{4, 4, 64, 8}; config.transferMode = mode;
      Pair pair(config);
      pair.leftProvider->reverseCq = true;
      pair.left.drain(); pair.right.drain();
      for (unsigned i = 0; i < 100; ++i) {
        pair.left.progress(budget); pair.right.progress(budget);
      }
      REQUIRE(pair.left.state() == State::Closed && pair.right.state() == State::Closed);
      REQUIRE(!pair.left.counters().protocolErrors && !pair.right.counters().protocolErrors);
    }
  }
}

void earlyQuiescedRequiresMatchingStopBeforeRetirement() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    for (unsigned invalid : {0u, 1u, 2u}) {
      Config config{4, 4, 64, 8}; config.transferMode = mode;
      auto lp = std::make_unique<FakeProvider>(), rp = std::make_unique<FakeProvider>();
      auto* l = lp.get(); auto* r = rp.get(); l->pair(r); r->pair(l);
      Core left(config, std::move(lp)), right(config, std::move(rp));
      REQUIRE(left.connect(right.endpoint()) && right.connect(left.endpoint()));
      auto inject = [&](uint32_t kind, uint64_t offset) {
        std::array<std::byte, kWireHeader> h{};
        put32(h.data(), 0x55425231); put64(h.data() + 8, offset);
        put64(h.data() + 16, kind); l->inject(h); left.progress();
      };
      if (invalid != 2) { left.drain(); left.progress(); }
      inject(1, 0); // QUIESCED, with no peer STOP observed.
      if (invalid == 2) {
        REQUIRE(left.state() == State::Failed); // We never sent our STOP.
      } else {
        REQUIRE(left.state() == State::Draining);
        REQUIRE(!l->retire()); // Pending notice is not a DMA retirement proof.
        if (invalid == 0) inject(1, 0); // Duplicate pending notice.
        else inject(5, 1); // STOP disagrees with pending final offset.
        REQUIRE(left.state() == State::Failed);
      }
      REQUIRE(left.counters().protocolErrors == 1);
      REQUIRE(!l->retire());
      // These injected controls never had DMA. Explicitly quiesce the fake
      // peers solely for teardown after testing the production rejection.
      left.close(); right.close(); l->peerQuiesced(); r->peerQuiesced();
      REQUIRE(left.retire() && right.retire());
    }
  }
}

} // namespace
int main(int argc, char** argv) {
  if (argc == 2 && std::string_view(argv[1]) == "--rx-scan-cost") {
    for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
      std::cout << "mode=" << unsigned(mode) << " writes=64 rx_slots=64 steps="
                << sparseRxCost(mode, 64) << " rx_slots=4096 steps="
                << sparseRxCost(mode, 4096) << "\n";
    }
    return 0;
  }
  callbackWritesFlushBeforeProgressReturns();
  fixedPartRingWrapsMixedWritesWithoutMovingFlightSources();
  wrappedPartRingKeepsUncertainDmaUntilRetirement();
  bulkClosingControlsMayBeObservedInReverseOrder();
  earlyQuiescedRequiresMatchingStopBeforeRetirement();
  writeCompletionCallbacksShareCurrentBatch();
  nestedProgressFlushesCallbackWritesAndRestoresOuterBatch();
  callbackBatchUnpostedRetriesAndUncertainDoesNotReplay();
  batchCountersSeparateInputFragmentationAndFin();
  gatheredSendUsesReadyPartsWithoutWaitingOrCopy();
  gatheredSendRespectsPartByteLimitsAndReversedCompletions();
  gatheredSendRollsBackUnpostedAndRetainsUncertainSources();
  gatheredSendCloseRetainsEverySourceUntilRetirement();
  movedLeasePreservesTrimmedOwnership();
  completedPrivateTxPublishesEveryWordBeforeCallback();
  completedTxWordsAllowConcurrentFactoryAcquisition();
  gatheredSendCompletionReentryReusesAllSources();
  gatheredSendAcceptedPrefixSurvivesLaterUnpostedBatch();
  gatheredSendPeerFinWaitsForEverySourceCompletion();
  invalidGatherConfigurationFailsBeforeProviderPreparation();
  callbackBatchCloseCancelsExactlyOnceBeforePosting();
  callbackResponsesArePostedBeforeFollowingSendFin();
  nestedProgressPreservesOuterCompletions();
  wireIntegersMatchNetworkBytesAtEveryAlignment();
  retainedWriteAccountingTracksOwnershipAndReentrancy();
  queuedReadOffersRejectEitherNeighborAndPermitAdjacency();
  unpostedReadBatchRestoresOrderedReservations();
  submissionCursorSurvivesBackpressureAndRingReuse();
  readOffersReusePreparedSession();
  releasesAfterFinalPollDriveBulkProgress();
  receiveReleaseRacingFinalArmIsNeverLost();
  receiveLeaseRearmsAfterIdleAndNestedConsumption();
  resumedReadCallbackArmsCachedLeaseWithoutAnotherPoll();
  receiveLeaseReleaseAfterOwnerDestructionKeepsResourcesAlive();
  progressBatchDefersArmAndDrainsLastRelease();
  oversizedPostBatchMakesBoundedReceiveProgress();
  reversedReadOffersCannotExhaustDestinationsBehindGap();
  sparseRxWorkTracksTrafficNotCapacity();
  unpostedReceiveBatchRetainsReleasedSlots();
  concurrentReceiveReleaseRecyclesOnce();
  staleSendCompletionCannotCompleteReusedFlight();
  concurrentFactoryTxLeaseClaimsStayExclusive();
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
  retirementProgressHintNeverAuthorizesRelease();
  retirementProgressIsFairAndNoProgressBacksOff();
  std::cout
      << "72 core scenarios passed (deterministic fake; not URMA hardware validation)\n";
}
