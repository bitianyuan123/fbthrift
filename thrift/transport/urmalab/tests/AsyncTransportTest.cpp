/* SPDX-License-Identifier: Apache-2.0 */
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <thread>
#include <filesystem>
#include <fcntl.h>
#include <sys/eventfd.h>
#include <folly/init/Init.h>
#include "FakeProvider.h"
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#define REQUIRE(expr)                                              \
  do {                                                             \
    if (!(expr)) {                                                 \
      std::cerr << "failed: " #expr << " at " << __LINE__ << "\n"; \
      std::abort();                                                \
    }                                                              \
  } while (false)

using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
namespace {
struct Writer : folly::AsyncTransport::WriteCallback {
  size_t success{0}, errors{0}, lastPrefix{0};
  void writeSuccess() noexcept override { ++success; }
  void writeErr(
      size_t n, const folly::AsyncSocketException&) noexcept override {
    ++errors;
    lastPrefix = n;
  }
};
struct Reader : folly::AsyncTransport::ReadCallback {
  std::string bytes;
  size_t eof{0}, errors{0};
  std::vector<size_t> batchSizes;
  bool hold{false};
  std::unique_ptr<folly::IOBuf> held;
  void getReadBuffer(void**, size_t*) override { std::abort(); }
  void readDataAvailable(size_t) noexcept override { std::abort(); }
  bool isBufferMovable() noexcept override { return true; }
  void readBufferAvailable(std::unique_ptr<folly::IOBuf> b) noexcept override {
    size_t nodes = 0;
    auto* node = b.get();
    do {
      bytes.append(reinterpret_cast<const char*>(node->data()), node->length());
      ++nodes;
      node = node->next();
    } while (node != b.get());
    batchSizes.push_back(nodes);
    if (hold)
      held = std::move(b);
  }
  void readEOF() noexcept override { ++eof; }
  void readErr(const folly::AsyncSocketException&) noexcept override {
    ++errors;
  }
};
struct Pair {
  folly::EventBase evb;
  std::shared_ptr<RetirementService> retirement =
      std::make_shared<RetirementService>(2);
  UrmaAsyncTransport::UniquePtr left, right;
  folly::EventBase* owner{&evb};
  FakeProvider* leftProvider{nullptr};
  FakeProvider* rightProvider{nullptr};
  explicit Pair(
      Config config = Config{8, 8, 1024, 8},
      PollingConfig polling = PollingConfig{.mode = PollingMode::Event},
      folly::EventBase* external = nullptr,
      bool yieldAfterRx = false,
      uint32_t sharedTimerDispatchLimit = 16) {
    if (external) owner = external;
    auto a = std::make_unique<FakeProvider>(),
         b = std::make_unique<FakeProvider>();
    leftProvider = a.get();
    rightProvider = b.get();
    a->pair(b.get());
    b->pair(a.get());
    auto l = std::make_unique<Core>(config, std::move(a));
    auto r = std::make_unique<Core>(config, std::move(b));
    REQUIRE(l->connect(r->endpoint()));
    REQUIRE(r->connect(l->endpoint()));
    left.reset(new UrmaAsyncTransport(
        owner, std::move(l), retirement, {}, {}, false, {}, polling, yieldAfterRx,
        sharedTimerDispatchLimit));
    right.reset(new UrmaAsyncTransport(
        owner, std::move(r), retirement, {}, {}, false, {}, polling, yieldAfterRx,
        sharedTimerDispatchLimit));
  }
  void tick() {
    for (unsigned i = 0; i < 8; ++i)
      owner->loopOnce(EVLOOP_NONBLOCK);
  }
  ~Pair() {
    left.reset();
    right.reset();
  }
};
void registeredFactoryAndCrossThreadRelease() {
  Pair pair;
  Writer writer;
  Reader reader;
  reader.hold = true;
  pair.right->setReadCB(&reader);
  auto factory = pair.left->makeIOBufFactory();
  std::unique_ptr<folly::IOBuf> buffer;
  // Serialization can allocate on a CPU worker; transport callbacks stay owner.
  std::thread cpu([&] {
    buffer = (*factory)(128);
    buffer->advance(16);
    std::memcpy(buffer->writableData(), "registered", 10);
    buffer->append(10);
  });
  cpu.join();
  pair.left->writeChain(&writer, std::move(buffer));
  pair.tick();
  REQUIRE(
      writer.success == 1 && writer.errors == 0 &&
      reader.bytes == "registered");
  REQUIRE(
      pair.left->counters().copiedTxBytes == 0 &&
      pair.right->counters().copiedRxBytes == 0);
  auto before = pair.right->counters().receivePosts;
  std::thread release([&] { reader.held.reset(); });
  release.join();
  pair.tick();
  REQUIRE(pair.right->counters().receivePosts == before + 1);
  pair.left->closeNow();
  pair.right->closeNow();
  pair.left.reset();
  pair.right.reset();
  // A retained factory has no dangling transport pointer and rejects after
  // close.
  bool rejected = false;
  try {
    auto unused = (*factory)(4);
  } catch (const std::bad_alloc&) {
    rejected = true;
  }
  REQUIRE(rejected);
  const auto deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while (pair.retirement->quarantined() > 1 &&
         std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(pair.retirement->quarantined() == 1);
  // The closed left connection's retained factory still owns registered arena
  // memory, so only the right connection's admission slot can be reused.
  auto available = pair.retirement->reserve();
  rejected = false;
  try {
    auto extra = pair.retirement->reserve();
    pair.retirement->releaseReservation(extra);
  } catch (const std::runtime_error&) {
    rejected = true;
  }
  REQUIRE(rejected);
  pair.retirement->releaseReservation(available);
  factory.reset();
  while (pair.retirement->quarantined() &&
         std::chrono::steady_clock::now() < deadline)
    std::this_thread::yield();
  REQUIRE(pair.retirement->quarantined() == 0);
}

void asynchronousRegisteredChainAlreadyPostsAsOneBatch() {
  // Model the actual Rocket boundary: serialization created separate
  // registered nodes; FlushManager/WriteBatcher later calls writeChain once
  // from an EventBase loop callback, outside Core::progress's callback scope.
  // This is an adapter contract test, not a substitute for Rocket/device runs.
  for (uint32_t gather : {1u, 8u}) {
    for (bool callbackBatch : {false, true}) {
      for (size_t count : {size_t(1), size_t(16)}) {
        Config config{32, 32, 1024, 32};
        config.callbackBatchWrites = callbackBatch;
        config.sendGatherParts = gather;
        Pair pair(config);
        REQUIRE(pair.left->setZeroCopy(true));
        Reader reader;
        Writer writer;
        pair.right->setReadCB(&reader);
        auto factory = pair.left->makeIOBufFactory();
        std::unique_ptr<folly::IOBuf> chain;
        for (size_t i = 0; i < count; ++i) {
          auto buffer = (*factory)(1);
          buffer->writableData()[0] = uint8_t('a' + i);
          buffer->append(1);
          if (chain) chain->appendToChain(std::move(buffer));
          else chain = std::move(buffer);
        }
        bool flushed = false;
        pair.evb.runInLoop([&] {
          REQUIRE(pair.left->counters().postCalls == 0);
          pair.left->writeChain(&writer, std::move(chain));
          const auto counters = pair.left->counters();
          REQUIRE(counters.acceptedWriteOperations == 1);
          REQUIRE(counters.acceptedWriteParts == count);
          REQUIRE(counters.acceptedBatchPosts == 1);
          REQUIRE(counters.acceptedBatchWrs == (count + gather - 1) / gather);
          REQUIRE(counters.gatheredSendParts == (gather > 1 && count > 1 ? count : 0));
          REQUIRE(counters.signaledWrs == 1);
          REQUIRE(counters.callbackBatchedWrites == 0);
          REQUIRE(counters.copiedTxBytes == 0);
          REQUIRE(writer.success == 0 && writer.errors == 0);
          // C1 has already been posted before this callback returns, with no
          // waiting for the remaining configured batch capacity to fill.
          flushed = true;
        });
        pair.tick();
        REQUIRE(flushed && writer.success == 1 && writer.errors == 0);
        REQUIRE(reader.bytes.size() == count);
        for (size_t i = 0; i < count; ++i)
          REQUIRE(reader.bytes[i] == char('a' + i));
        REQUIRE(pair.left->counters().txHeldSlots == 0);
        pair.left->closeNow();
        pair.right->closeNow();
      }
    }
  }
}

void concurrentMetadataReuse() {
  Pair pair(Config{256, 256, 1024, 256});
  auto factory = pair.left->makeIOBufFactory();
  // Fill beyond several bitmap words, then free from unrelated CPU threads.
  // Later cycles must reuse all slots, including high-index metadata blocks.
  for (unsigned round = 0; round < 8; ++round) {
    std::vector<std::unique_ptr<folly::IOBuf>> buffers;
    for (unsigned n = 0; n < 256; ++n) {
      auto buffer = (*factory)(16);
      std::memset(buffer->writableData(), int(n), 16);
      buffer->append(16);
      buffers.push_back(std::move(buffer));
    }
    bool exhausted = false;
    try { auto extra = (*factory)(16); }
    catch (const std::bad_alloc&) { exhausted = true; }
    REQUIRE(exhausted);
    std::vector<std::thread> workers;
    for (unsigned worker = 0; worker < 8; ++worker) {
      workers.emplace_back([&, worker] {
        for (unsigned n = worker; n < 256; n += 8) {
          REQUIRE(buffers[n]->data()[0] == n);
          buffers[n].reset();
        }
        for (unsigned n = 0; n < 1000; ++n) {
          auto buffer = (*factory)(16);
          std::memset(buffer->writableData(), int(worker), 16);
          buffer->append(16);
        }
      });
    }
    for (auto& worker : workers)
      worker.join();
  }
  pair.left->closeNow();
  pair.right->closeNow();
}

void metadataWaitsForNodeAfterPayloadRelease() {
  Pair pair(Config{4, 4, 1024, 4});
  auto factory = pair.left->makeIOBufFactory();
  std::vector<std::unique_ptr<folly::IOBuf>> nodes;
  // The metadata arena has twice txSlots+rxSlots entries. reserve() replaces
  // the registered payload, releasing its TX lease while the original PMR
  // IOBuf node remains alive. That node must not be overwritten by a new wrap.
  for (unsigned i = 0; i < 16; ++i) {
    auto buffer = (*factory)(1);
    for (const auto& node : nodes)
      REQUIRE(node.get() != buffer.get());
    buffer->writableData()[0] = uint8_t(i);
    buffer->append(1);
    buffer->reserve(2048, 2048);
    nodes.push_back(std::move(buffer));
  }
  // Exhaustion must not leak the TX lease acquired before metadata wrapping.
  for (unsigned i = 0; i < 8; ++i) {
    bool exhausted = false;
    try { auto extra = (*factory)(1); }
    catch (const std::bad_alloc&) { exhausted = true; }
    REQUIRE(exhausted);
  }
  std::thread release([&] { nodes.back().reset(); });
  release.join();
  auto recycled = (*factory)(1);
  REQUIRE(recycled != nullptr);
  for (unsigned i = 0; i < 15; ++i)
    REQUIRE(nodes[i]->length() == 1 && nodes[i]->data()[0] == i);
  recycled.reset();
  pair.left->closeNow();
  pair.right->closeNow();
  pair.left.reset();
  pair.right.reset();
  factory.reset();
  // The last allocator owner can die from the final PMR deallocation.
  std::thread last([&] { nodes.clear(); });
  last.join();
}

void metadataWaitsForSharedPayloadAfterNodeRelease() {
  Pair pair(Config{4, 4, 1024, 4});
  auto factory = pair.left->makeIOBufFactory();
  auto original = (*factory)(5);
  std::memcpy(original->writableData(), "clone", 5);
  original->append(5);
  auto clone = original->cloneOne();
  std::thread release([&] { original.reset(); });
  release.join();
  std::vector<std::unique_ptr<folly::IOBuf>> held;
  for (unsigned i = 0; i < 3; ++i)
    held.push_back((*factory)(1));
  bool exhausted = false;
  try { auto extra = (*factory)(1); }
  catch (const std::bad_alloc&) { exhausted = true; }
  REQUIRE(exhausted);
  REQUIRE(clone->length() == 5 && std::memcmp(clone->data(), "clone", 5) == 0);
  std::thread last([&] { clone.reset(); });
  last.join();
  auto recycled = (*factory)(1);
  REQUIRE(recycled != nullptr);
  held.clear();
  recycled.reset();
  pair.left->closeNow();
  pair.right->closeNow();
}
void pendingSlotsRecoverFromPartialAllocationAndExhaustion() {
  Pair pair(Config{8, 8, 1024, 4});
  auto factory = pair.left->makeIOBufFactory();
  std::vector<std::unique_ptr<folly::IOBuf>> held;
  for (unsigned n = 0; n < 7; ++n)
    held.push_back((*factory)(16));
  Writer rejected;
  // Each failed two-slot staging allocation must return its first slot and
  // pending callback entry. Otherwise retries eventually exhaust the pool.
  for (unsigned n = 0; n < 10; ++n) {
    auto buffer = folly::IOBuf::create(1300);
    std::memset(buffer->writableData(), 1, 1300);
    buffer->append(1300);
    pair.left->writeChain(&rejected, std::move(buffer));
  }
  REQUIRE(rejected.errors == 10 && rejected.success == 0);
  held.clear();
  Reader reader;
  pair.right->setReadCB(&reader);
  pair.leftProvider->blockSend = true;
  Writer writer;
  for (unsigned n = 0; n < 5; ++n)
    pair.left->write(&writer, "x", 1);
  REQUIRE(writer.errors == 1 && writer.success == 0);
  pair.leftProvider->blockSend = false;
  pair.tick();
  REQUIRE(writer.errors == 1 && writer.success == 4 && reader.bytes == "xxxx");
  pair.left->write(&writer, "y", 1);
  pair.tick();
  REQUIRE(writer.success == 5 && reader.bytes == "xxxxy");
  pair.left->closeNow();
  pair.right->closeNow();
}
void transferredWriteLeasesSurvivePendingReuseAndRejection() {
  for (bool registered : {false, true}) {
    Pair pair(Config{32, 32, 1024, 1});
    Reader reader;
    pair.right->setReadCB(&reader);
    struct Reuse : Writer {
      Pair* pair{nullptr};
      bool registered{false};
      unsigned remaining{16};
      Writer rejected;
      std::unique_ptr<folly::IOBuf> buffer() {
        auto b = registered ? pair->left->allocateRegisteredIOBuf()
                            : folly::IOBuf::create(1);
        REQUIRE(b != nullptr);
        b->writableData()[0] = 'x';
        b->append(1);
        return b;
      }
      void submit() { pair->left->writeChain(this, buffer()); }
      void writeStarting() noexcept override {
        // There is only one pending entry. A synchronous rejection during
        // writeStarting must release its input without disturbing this write.
        pair->left->writeChain(&rejected, buffer());
      }
      void writeSuccess() noexcept override {
        Writer::writeSuccess();
        if (--remaining) submit(); // Reuse the just-completed pending entry.
      }
    } writer;
    writer.pair = &pair;
    writer.registered = registered;
    writer.submit();
    for (unsigned i = 0; i < 16 && writer.remaining; ++i) pair.tick();
    REQUIRE(writer.success == 16 && !writer.errors);
    REQUIRE(writer.rejected.errors == 16 && !writer.rejected.success);
    REQUIRE(reader.bytes == std::string(16, 'x'));
    REQUIRE(pair.left->counters().txHeldSlots == 0);
    REQUIRE(pair.left->counters().copiedTxBytes == (registered ? 0 : 16));
    pair.left->closeNow(); pair.right->closeNow();
  }
}

void untransferredWriteLeasesReleasedOnStartingClose() {
  for (bool registered : {false, true}) {
    Pair pair;
    struct Close : Writer {
      UrmaAsyncTransport* transport{nullptr};
      void writeStarting() noexcept override { transport->closeNow(); }
    } writer;
    writer.transport = pair.left.get();
    std::unique_ptr<folly::IOBuf> chain;
    for (unsigned i = 0; i < 3; ++i) {
      auto b = registered ? pair.left->allocateRegisteredIOBuf()
                          : folly::IOBuf::create(1024);
      std::memset(b->writableData(), 'x', 1024);
      b->append(1024);
      if (chain) chain->appendToChain(std::move(b));
      else chain = std::move(b);
    }
    pair.left->writeChain(&writer, std::move(chain));
    REQUIRE(writer.errors == 1 && !writer.success);
    REQUIRE(pair.left->counters().txHeldSlots == 0);
    REQUIRE(pair.left->counters().acceptedWriteOperations == 0);
    pair.right->closeNow();
  }
}

void uncertainWriteCallbackRetainsDmaAndReleasesRejectedInput() {
  Config config{8, 8, 1024, 1};
  config.sendGatherParts = 8;
  Pair pair(config);
  struct Error : Writer {
    Pair* pair{nullptr};
    Writer rejected;
    std::unique_ptr<folly::IOBuf> retry;
    void writeErr(size_t n, const folly::AsyncSocketException& error) noexcept override {
      Writer::writeErr(n, error);
      // Core::write fails inline after ownership transfer. Reentry rejects
      // this different, never-posted lease; the uncertain sources stay held.
      pair->left->writeChain(&rejected, std::move(retry));
      pair->left->closeNow();
    }
  } writer;
  writer.pair = &pair;
  writer.retry = pair.left->allocateRegisteredIOBuf();
  writer.retry->append(1);
  std::unique_ptr<folly::IOBuf> chain;
  for (unsigned i = 0; i < 3; ++i) {
    auto b = pair.left->allocateRegisteredIOBuf();
    b->append(1);
    if (chain) chain->appendToChain(std::move(b));
    else chain = std::move(b);
  }
  pair.leftProvider->uncertainSend = true;
  pair.left->writeChain(&writer, std::move(chain));
  REQUIRE(writer.errors == 1 && !writer.success);
  REQUIRE(writer.rejected.errors == 1 && !writer.rejected.success);
  REQUIRE(pair.left->counters().txHeldSlots == 3);
  REQUIRE(pair.left->counters().uncertainPosts == 1);
  pair.tick();
  REQUIRE(writer.errors == 1 && pair.left->counters().txHeldSlots == 3);
  pair.right->closeNow();
}

void borrowedAndSharedHaveExplicitCopies() {
  Pair pair;
  Writer writer;
  Reader reader;
  pair.right->setReadCB(&reader);
  auto factory = pair.left->makeIOBufFactory();
  auto source = (*factory)(16);
  std::memcpy(source->writableData(), "clone", 5);
  source->append(5);
  auto clone = source->clone();
  pair.left->writeChain(&writer, std::move(clone));
  pair.tick();
  REQUIRE(reader.bytes == "clone" && pair.left->counters().copiedTxBytes == 5);
  pair.left->setZeroCopy(true);
  pair.left->write(&writer, "x", 1);
  REQUIRE(writer.errors == 1);
  pair.left->closeNow();
  pair.right->closeNow();
}
void nonmovablePauseResume() {
  Pair pair;
  Writer writer;
  struct CopyReader : folly::AsyncTransport::ReadCallback {
    UrmaAsyncTransport* transport;
    char buffer[2];
    std::string bytes;
    bool pause{true};
    void getReadBuffer(void** p, size_t* n) override {
      *p = buffer;
      *n = 2;
    }
    void readDataAvailable(size_t n) noexcept override {
      bytes.append(buffer, n);
      if (pause) {
        pause = false;
        transport->setReadCB(nullptr);
      }
    }
    void readEOF() noexcept override {}
    void readErr(const folly::AsyncSocketException&) noexcept override {
      std::abort();
    }
  } reader;
  reader.transport = pair.right.get();
  pair.right->setReadCB(&reader);
  pair.left->write(&writer, "abcdef", 6);
  pair.tick();
  REQUIRE(reader.bytes == "ab");
  pair.right->setReadCB(&reader);
  pair.tick();
  REQUIRE(
      reader.bytes == "abcdef" && pair.right->counters().copiedRxBytes == 6);
  pair.left->closeNow();
  pair.right->closeNow();
}
void closeCallbacksBuffersAndIdle() {
  Pair pair;
  Writer writer;
  Reader reader;
  pair.right->setReadCB(&reader);
  struct BufferObserver : folly::AsyncTransport::BufferCallback {
    size_t buffered{0}, cleared{0};
    void onEgressBuffered() override { ++buffered; }
    void onEgressBufferCleared() override { ++cleared; }
  } observer;
  pair.left->setBufferCallback(&observer);
  pair.tick();
  auto polls = pair.left->counters().pollCalls;
  pair.tick();
  REQUIRE(pair.left->counters().pollCalls == polls);
  pair.leftProvider->blockSend = true;
  pair.left->write(&writer, "pending", 7);
  REQUIRE(observer.buffered == 1 && pair.left->getAllocatedBytesBuffered() > 0);
  pair.left->closeNow();
  pair.left->closeNow();
  REQUIRE(writer.errors == 1 && writer.success == 0 && observer.cleared == 1);
  REQUIRE(
      pair.left->getAppBytesBuffered() == 0 &&
      pair.left->getAllocatedBytesBuffered() > 0);
  pair.right->closeNow();
  pair.left->setBufferCallback(nullptr);
}
void gracefulCloseSendsFinAfterData() {
  Pair pair;
  Writer writer;
  Reader reader;
  pair.right->setReadCB(&reader);
  pair.left->write(&writer, "before-fin", 10);
  pair.left->close();
  pair.tick();
  REQUIRE(
      writer.success == 1 && reader.bytes == "before-fin" && reader.eof == 1 &&
      reader.errors == 0);
  REQUIRE(!pair.left->good() && !pair.right->good());
  pair.left->closeNow();
  pair.right->closeNow();
}

void peerFinMissingTxCompletionHasBoundedWait() {
  Pair pair;
  Writer response;
  Reader client, server;
  pair.left->setReadCB(&client);
  pair.right->setReadCB(&server);
  pair.right->write(&response, "response", 8);
  // Lose only the local response TX CQE: the peer still receives its bytes.
  Completion completion;
  REQUIRE(pair.rightProvider->poll(&completion, 1) == 1);
  REQUIRE(!completion.receive && completion.success);
  pair.tick();
  REQUIRE(client.bytes == "response" && response.success == 0);
  pair.left->closeGracefully();
  pair.tick();
  REQUIRE(!pair.right->good() && !pair.right->shutdownComplete());
  REQUIRE(server.eof == 0 && server.errors == 0 && response.errors == 0);
  // No application send timeout is set. Peer FIN must nevertheless arm the
  // default five-second drain bound, then fail without claiming TX success.
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(7);
  while (!pair.right->shutdownComplete() &&
         std::chrono::steady_clock::now() < deadline) {
    pair.tick();
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  REQUIRE(pair.right->shutdownComplete() && pair.right->error());
  REQUIRE(response.success == 0 && response.errors == 1);
  REQUIRE(server.eof == 0 && server.errors == 1);
  pair.left->closeNow();
  pair.right->closeNow();
}

void registeredBatchBeyondSixteenNodes() {
  Config config{64, 64, 128, 8};
  config.maxParts = 64;
  Pair pair(config);
  pair.left->setZeroCopy(true);
  Reader reader;
  Writer writer;
  pair.right->setReadCB(&reader);
  auto factory = pair.left->makeIOBufFactory();
  const auto registrations = pair.left->counters().registrationCalls;
  std::string expected;
  std::unique_ptr<folly::IOBuf> chain;
  for (size_t i = 0; i < 48; ++i) {
    auto block = (*factory)(64);
    std::memset(block->writableData(), 'A' + i % 26, 64);
    block->append(64);
    expected.append(64, 'A' + i % 26);
    if (chain) {
      chain->appendToChain(std::move(block));
    } else {
      chain = std::move(block);
    }
  }
  pair.left->writeChain(&writer, std::move(chain));
  for (unsigned i = 0; i < 20 && !writer.success && !writer.errors; ++i) {
    pair.tick();
  }
  pair.tick();
  REQUIRE(
      writer.success == 1 && writer.errors == 0 && reader.bytes == expected);
  REQUIRE(pair.left->counters().copiedTxBytes == 0);
  REQUIRE(pair.right->counters().copiedRxBytes == 0);
  REQUIRE(pair.left->counters().registrationCalls == registrations);
  REQUIRE(pair.left->counters().txHeldSlots == 0);
  REQUIRE(reader.batchSizes == std::vector<size_t>({16, 16, 16}));
  pair.left->closeNow();
  pair.right->closeNow();
}

std::string writeRegisteredPieces(Pair& pair, Writer& writer, size_t pieces) {
  auto factory = pair.left->makeIOBufFactory();
  std::unique_ptr<folly::IOBuf> chain;
  std::string expected;
  for (size_t i = 0; i < pieces; ++i) {
    auto buffer = (*factory)(1);
    const char value = char('a' + i % 26);
    buffer->writableData()[0] = uint8_t(value);
    buffer->append(1);
    expected.push_back(value);
    if (chain) chain->appendToChain(std::move(buffer));
    else chain = std::move(buffer);
  }
  pair.left->writeChain(&writer, std::move(chain));
  return expected;
}

void movableBatchesPreserveOrderAndOwnership() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{64, 64, 128, 8};
    config.transferMode = mode;
    Pair pair(config);
    struct HoldingReader : Reader {
      std::vector<std::unique_ptr<folly::IOBuf>> chains;
      void readBufferAvailable(std::unique_ptr<folly::IOBuf> buffer) noexcept override {
        hold = true;
        Reader::readBufferAvailable(std::move(buffer));
        chains.push_back(std::move(held));
      }
    } reader;
    Writer writer;
    pair.right->setReadCB(&reader);
    // Later CQEs may precede the stream prefix. No callback may bridge a gap.
    pair.rightProvider->reverseCq = true;
    const auto expected = writeRegisteredPieces(pair, writer, 33);
    pair.tick();
    REQUIRE(reader.bytes == expected && writer.success == 1 && !writer.errors);
    size_t delivered = 0;
    for (auto count : reader.batchSizes) {
      REQUIRE(count > 0 && count <= 16);
      delivered += count;
    }
    REQUIRE(delivered == 33 && reader.batchSizes.size() < 33);
    REQUIRE(pair.right->counters().rxHeldSlots == 33);
    std::thread release([&] { reader.chains.clear(); });
    release.join();
    pair.tick();
    REQUIRE(pair.right->counters().rxHeldSlots == 0);
    REQUIRE(pair.left->counters().copiedTxBytes == 0);
    REQUIRE(pair.right->counters().copiedRxBytes == 0);
    pair.rightProvider->reverseCq = false;
    // WRITE/READ exposed arenas need the real STOP/QUIESCED proof even with
    // FakeProvider; aborting here correctly quarantines them until exit.
    pair.left->closeGracefully(); pair.right->closeGracefully();
    pair.tick();
    REQUIRE(pair.left->shutdownComplete() && pair.right->shutdownComplete());
    REQUIRE(!pair.left->error() && !pair.right->error());
  }
}

void movableBatchCallbacksCanPauseReplaceAndDestroy(bool yieldAfterRx = false) {
  for (unsigned action = 0; action < 3; ++action) {
    Pair pair(Config{64, 64, 128, 8},
              PollingConfig{.mode = PollingMode::Event}, nullptr, yieldAfterRx);
    Reader second;
    struct SwitchingReader : Reader {
      Pair* pair;
      Reader* second;
      unsigned action;
      void readBufferAvailable(std::unique_ptr<folly::IOBuf> buffer) noexcept override {
        Reader::readBufferAvailable(std::move(buffer));
        if (action == 0) pair->right->setReadCB(nullptr);
        else if (action == 1) pair->right->setReadCB(second);
        else {
          pair->right->closeNow();
          pair->right.reset(); // Current drive's DestructorGuard retains it.
        }
      }
    } first;
    first.pair = &pair; first.second = &second; first.action = action;
    pair.right->setReadCB(&first);
    Writer writer;
    const auto expected = writeRegisteredPieces(pair, writer, 33);
    pair.tick();
    REQUIRE(first.bytes == expected.substr(0, 16));
    REQUIRE(first.batchSizes == std::vector<size_t>({16}));
    if (action == 0) {
      REQUIRE(second.bytes.empty());
      pair.right->setReadCB(&second);
      pair.tick();
    }
    if (action != 2) {
      REQUIRE(first.bytes + second.bytes == expected);
      pair.right->closeNow();
    } else {
      REQUIRE(!pair.right && first.eof == 1);
    }
    pair.left->closeNow();
  }
}

void movablePartialBatchFlushesBeforeFin() {
  Pair pair(Config{32, 32, 128, 8});
  Reader reader;
  Writer writer;
  pair.right->setReadCB(&reader);
  const auto expected = writeRegisteredPieces(pair, writer, 5);
  pair.left->shutdownWrite();
  pair.tick();
  REQUIRE(reader.bytes == expected && reader.eof == 1 && !reader.errors);
  REQUIRE(reader.batchSizes == std::vector<size_t>({5}));
  REQUIRE(writer.success == 1 && !writer.errors);
  pair.left->closeNow(); pair.right->closeNow();
}

void pollingModesYieldAndDoNotArmWhenPolling() {
  for (auto mode : {PollingMode::Busy, PollingMode::Adaptive}) {
    PollingConfig polling;
    polling.mode = mode;
    polling.minSpinNs = 1;
    polling.activeSpinNs = 1;
    polling.maxPollsPerTurn = 2;
    polling.idlePollMinNs = 10000;
    polling.idlePollMaxNs = 10000;
    Pair pair(Config{8, 8, 1024, 8}, polling);
    pair.tick();
    if (mode == PollingMode::Busy) {
      REQUIRE(pair.left->pollingCounters().yields > 0);
    } else {
      REQUIRE(pair.left->pollingCounters().timerWaits > 0);
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
      pair.tick();
      REQUIRE(pair.left->timerWakeCount() > 0);
    }
    REQUIRE(pair.left->counters().cqArmCalls == 0);
    Writer writer;
    Reader reader;
    pair.right->setReadCB(&reader);
    pair.left->write(&writer, "polling", 7);
    pair.tick();
    REQUIRE(writer.success == 1 && reader.bytes == "polling");
    REQUIRE(pair.left->counters().cqArmCalls == 0);
    pair.left->closeNow();
    pair.right->closeNow();
    const auto polls = pair.left->counters().pollCalls;
    pair.tick();
    REQUIRE(pair.left->counters().pollCalls == polls);
  }
}

void rxDeliveryYieldsBeforeAnotherProgressCall() {
  for (bool enabled : {false, true}) {
    for (auto mode : {PollingMode::Busy, PollingMode::Adaptive, PollingMode::Event}) {
      for (bool shared : {false, true}) {
        PollingConfig polling;
        polling.mode = mode;
        polling.sharedPollTimer = shared;
        // Large time bounds keep this mechanism test independent of host
        // scheduling. Production time bounds are not changed by the candidate.
        polling.maxTurnNs = polling.activeSpinNs = polling.minSpinNs = 1000000000;
        Pair pair(Config{8, 8, 1024, 8}, polling, nullptr, enabled);
        struct QueuedWork : Reader {
          Pair* pair{nullptr};
          uint64_t pollsAtDelivery{0}, pollsBeforeQueuedWork{0};
          bool ran{false};
          void readBufferAvailable(std::unique_ptr<folly::IOBuf> b) noexcept override {
            Reader::readBufferAvailable(std::move(b));
            pollsAtDelivery = pair->right->counters().pollCalls;
            pair->evb.runInLoop([this] {
              pollsBeforeQueuedWork = pair->right->counters().pollCalls - pollsAtDelivery;
              ran = true;
            }, true);
          }
        } reader;
        reader.pair = &pair;
        Writer writer;
        pair.right->setReadCB(&reader);
        pair.left->write(&writer, "x", 1);
        pair.tick();
        REQUIRE(reader.ran && reader.bytes == "x" && writer.success == 1);
        // Core::progress itself drains to its first empty poll. The adapter
        // must not add a second progress call before the queued callback.
        REQUIRE(enabled ? reader.pollsBeforeQueuedWork == 1
                        : reader.pollsBeforeQueuedWork > 1);
        REQUIRE(pair.right->yieldAfterRx() == enabled);
        REQUIRE(pair.right->rxProgressYields() == (enabled ? 1 : 0));
        REQUIRE(pair.left->rxProgressYields() == 0); // TX CQEs alone do not yield.
        if (mode == PollingMode::Event) {
          // The next owner turn must still arm and perform its final recheck.
          REQUIRE(pair.right->counters().cqArmCalls > 0);
          REQUIRE(pair.right->pollingCounters().eventWaits > 0);
        } else {
          REQUIRE(pair.right->counters().cqArmCalls == 0);
        }
        pair.left->closeNow(); pair.right->closeNow();
      }
    }
  }
  // A budget decision keeps precedence over the opt-in adapter shortcut.
  for (bool timeBound : {false, true}) {
    PollingConfig polling;
    polling.mode = PollingMode::Busy;
    polling.maxPollsPerTurn = timeBound ? 8 : 1;
    polling.maxTurnNs = timeBound ? 1 : 1000000000;
    Pair pair(Config{8, 8, 1024, 8}, polling, nullptr, true);
    Reader reader;
    Writer writer;
    pair.right->setReadCB(&reader);
    pair.left->write(&writer, "x", 1);
    pair.tick();
    REQUIRE(reader.bytes == "x" && writer.success == 1);
    REQUIRE(pair.right->rxProgressYields() == 0);
    REQUIRE(timeBound ? pair.right->pollingCounters().timeBudgetYields > 0
                      : pair.right->pollingCounters().countBudgetYields > 0);
    pair.left->closeNow(); pair.right->closeNow();
  }
}

void rxYieldKeepsNextTurnRequestsAndGracefulCloseProgressing() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 8, 1024, 8};
    config.transferMode = mode;
    PollingConfig polling;
    polling.sharedPollTimer = true;
    polling.maxTurnNs = polling.activeSpinNs = polling.minSpinNs = 1000000000;
    Pair pair(config, polling, nullptr, true);
    struct Echo : Reader {
      Pair* pair{nullptr};
      Writer writer;
      void readBufferAvailable(std::unique_ptr<folly::IOBuf> b) noexcept override {
        Reader::readBufferAvailable(std::move(b));
        pair->evb.runInLoop([this] {
          // Provider-unposted work cannot wake via CQ. The existing
          // scheduleProgress continuation must survive the early RX yield.
          pair->rightProvider->blockSend = true;
          pair->right->write(&writer, "y", 1);
          pair->rightProvider->blockSend = false;
        });
      }
    } server;
    struct Requester : Reader {
      Pair* pair{nullptr};
      Writer writer;
      unsigned remaining{16};
      void readBufferAvailable(std::unique_ptr<folly::IOBuf> b) noexcept override {
        Reader::readBufferAvailable(std::move(b));
        pair->evb.runInLoop([this] {
          if (--remaining) pair->left->write(&writer, "x", 1);
          else pair->left->closeGracefully();
        });
      }
    } client;
    server.pair = client.pair = &pair;
    pair.right->setReadCB(&server);
    pair.left->setReadCB(&client);
    pair.left->write(&client.writer, "x", 1);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while ((!pair.left->shutdownComplete() || !pair.right->shutdownComplete()) &&
           std::chrono::steady_clock::now() < deadline) pair.tick();
    REQUIRE(!client.remaining && client.bytes == std::string(16, 'y'));
    REQUIRE(server.bytes == std::string(16, 'x'));
    REQUIRE(client.writer.success == 16 && !client.writer.errors);
    REQUIRE(server.writer.success == 16 && !server.writer.errors);
    REQUIRE(pair.left->shutdownComplete() && pair.right->shutdownComplete());
    REQUIRE(pair.left->rxProgressYields() > 0 && pair.right->rxProgressYields() > 0);
    REQUIRE(pair.left->counters().copiedRxBytes == 0);
    REQUIRE(pair.right->counters().copiedRxBytes == 0);
  }
}

void cqFdSubscriptionSurvivesReattach() {
  for (auto mode : {PollingMode::Event, PollingMode::Busy, PollingMode::Adaptive}) {
    for (auto fallback : {PollingIdleFallback::Timer, PollingIdleFallback::Event}) {
      PollingConfig polling;
      polling.mode = mode;
      polling.idleFallback = fallback;
      polling.minSpinNs = 1;
      polling.activeSpinNs = 1;
      polling.maxPollsPerTurn = 2;
      polling.idlePollMinNs = polling.idlePollMaxNs = 10000;
      Pair pair(Config{8, 8, 1024, 8}, polling);
      pair.tick();
      for (unsigned attachment = 0; attachment < 2; ++attachment) {
        if (attachment) {
          REQUIRE(pair.left->isDetachable());
          REQUIRE(pair.right->isDetachable());
          pair.left->detachEventBase();
          pair.right->detachEventBase();
          pair.left->attachEventBase(&pair.evb);
          pair.right->attachEventBase(&pair.evb);
        }
        const auto events = pair.left->counters().cqEventCalls;
        // Exercise an fd that remains readable independently of arm(). Real
        // provider readiness need not imply that a CQ notification was armed.
        REQUIRE(eventfd_write(pair.leftProvider->eventFd(), 1) == 0);
        pair.tick();
        if (polling.usesCqEvents())
          REQUIRE(pair.left->counters().cqEventCalls > events);
        else
          REQUIRE(pair.left->counters().cqEventCalls == 0);

        Reader reader;
        Writer writer;
        reader.hold = true;
        pair.right->setReadCB(&reader);
        pair.left->write(&writer, "lease", 5);
        const auto deadline =
            std::chrono::steady_clock::now() + std::chrono::seconds(1);
        while ((!writer.success || !reader.held) &&
               std::chrono::steady_clock::now() < deadline)
          pair.tick();
        REQUIRE(writer.success == 1 && writer.errors == 0);
        REQUIRE(reader.bytes == "lease" && reader.held);
        const auto posts = pair.right->counters().receivePosts;
        // Disabling CQ notifications must not disable the separate release
        // eventfd: a CPU thread can return an RX lease while the owner waits.
        std::thread cpu([&] { reader.held.reset(); });
        cpu.join();
        pair.tick();
        REQUIRE(pair.right->counters().receivePosts == posts + 1);
        pair.right->setReadCB(nullptr);
        pair.tick();
        if (!polling.usesCqEvents()) {
          REQUIRE(pair.left->counters().cqArmCalls == 0);
          REQUIRE(pair.right->counters().cqArmCalls == 0);
          REQUIRE(pair.left->counters().cqEventCalls == 0);
          REQUIRE(pair.right->counters().cqEventCalls == 0);
        }
      }
      pair.left->closeNow();
      pair.right->closeNow();
    }
  }
}

void gracefulBulkShutdownCanDestroyFromCallback(bool yieldAfterRx = false) {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 8, 1024, 8};
    config.transferMode = mode;
    Pair pair(config, PollingConfig{.mode = PollingMode::Event}, nullptr, yieldAfterRx);
    Reader reader;
    Writer writer;
    pair.right->setReadCB(&reader);
    pair.left->write(&writer, "bulk-before-stop", 16);
    struct Completion {
      UrmaAsyncTransport::UniquePtr* owner;
      unsigned calls{0};
      bool success{false};
      static void done(void* context, bool success) noexcept {
        auto& completion = *static_cast<Completion*>(context);
        ++completion.calls;
        completion.success = success;
        // The callback may release the channel's last transport owner while
        // Core::progress() and the adapter's drive() stack are still active.
        completion.owner->reset();
      }
    } left{&pair.left}, right{&pair.right};
    pair.left->closeGracefully(Completion::done, &left);
    pair.right->closeGracefully(Completion::done, &right);
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while ((!left.calls || !right.calls) &&
           std::chrono::steady_clock::now() < deadline) {
      pair.tick();
    }
    REQUIRE(left.calls == 1 && right.calls == 1);
    REQUIRE(left.success && right.success);
    REQUIRE(!pair.left && !pair.right);
    REQUIRE(writer.success == 1 && !writer.errors);
    REQUIRE(reader.bytes == "bulk-before-stop" && reader.eof == 1);
    while (pair.retirement->quarantined() &&
           std::chrono::steady_clock::now() < deadline) {
      std::this_thread::yield();
    }
    REQUIRE(pair.retirement->quarantined() == 0);
    const auto first = pair.retirement->reserve();
    const auto second = pair.retirement->reserve();
    pair.retirement->releaseReservation(first);
    pair.retirement->releaseReservation(second);
  }
}

void abortedConnectionIsNotSuccessfulGracefulShutdown() {
  Pair pair;
  pair.left->closeNow();
  struct Result {
    unsigned calls{0};
    bool success{true};
  } result;
  pair.left->closeGracefully(
      [](void* context, bool success) noexcept {
        auto& result = *static_cast<Result*>(context);
        ++result.calls;
        result.success = success;
      },
      &result);
  REQUIRE(result.calls == 1 && !result.success);
  pair.right->closeNow();
}

void reentrantWorkSurvivesLastEmptyPoll(bool shared = false) {
  for (auto mode : {PollingMode::Event, PollingMode::Adaptive}) {
    PollingConfig polling;
    polling.mode = mode;
    polling.sharedPollTimer = shared;
    polling.activeSpinNs = polling.minSpinNs = 1;
    Pair pair(Config{8, 8, 1024, 8}, polling);
    Reader reader;
    Writer writer;
    pair.right->setReadCB(&reader);
    pair.tick();
    struct Work {
      Pair* pair;
      Writer* writer;
      unsigned calls{0};
      static void submit(void* context) noexcept {
        auto& work = *static_cast<Work*>(context);
        ++work.calls;
        // This operation cannot produce a CQE until a later progress call.
        // The hook returns an empty CQ poll after the callback, precisely at
        // the event/timer sleep boundary. Dropping scheduleProgress while
        // driving would leave an armed event mode asleep forever.
        work.pair->leftProvider->blockSend = true;
        work.pair->left->write(work.writer, "retry", 5);
        work.pair->leftProvider->blockSend = false;
      }
    } work{&pair, &writer};
    pair.leftProvider->emptyPollHook = Work::submit;
    pair.leftProvider->emptyPollContext = &work;
    pair.left->setReadCB(nullptr);
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(1);
    while ((writer.success != 1 || reader.bytes != "retry") &&
           std::chrono::steady_clock::now() < deadline) {
      pair.tick();
      std::this_thread::sleep_for(std::chrono::microseconds(10));
    }
    REQUIRE(work.calls == 1);
    REQUIRE(writer.success == 1 && writer.errors == 0);
    REQUIRE(reader.bytes == "retry");
    pair.left->closeNow();
    pair.right->closeNow();
  }
}

void readWriteAndBufferCallbacksCanSubmitWork() {
  Pair pair;
  Reader received;
  Writer second, third, response;
  struct Responder : Reader {
    Pair* pair{nullptr};
    Writer* writer{nullptr};
    void readBufferAvailable(std::unique_ptr<folly::IOBuf> b) noexcept override {
      Reader::readBufferAvailable(std::move(b));
      if (bytes == "first") {
        pair->rightProvider->blockSend = true;
        pair->right->write(writer, "reply", 5);
        pair->rightProvider->blockSend = false;
      }
    }
  } responder;
  responder.pair = &pair;
  responder.writer = &response;
  pair.left->setReadCB(&received);
  pair.right->setReadCB(&responder);
  struct ChainedWriter : Writer {
    Pair* pair{nullptr};
    Writer* next{nullptr};
    void writeSuccess() noexcept override {
      Writer::writeSuccess();
      pair->leftProvider->blockSend = true;
      pair->left->write(next, "second", 6);
      pair->leftProvider->blockSend = false;
    }
  } first;
  first.pair = &pair;
  first.next = &second;
  struct BufferObserver : folly::AsyncTransport::BufferCallback {
    Pair* pair{nullptr};
    Writer* writer{nullptr};
    unsigned clears{0};
    void onEgressBuffered() override {}
    void onEgressBufferCleared() override {
      if (++clears == 2) {
        pair->leftProvider->blockSend = true;
        pair->left->write(writer, "third", 5);
        pair->leftProvider->blockSend = false;
      }
    }
  } observer;
  observer.pair = &pair;
  observer.writer = &third;
  pair.left->setBufferCallback(&observer);
  pair.left->write(&first, "first", 5);
  pair.tick();
  REQUIRE(first.success == 1 && second.success == 1 && third.success == 1);
  REQUIRE(!first.errors && !second.errors && !third.errors);
  REQUIRE(response.success == 1 && !response.errors);
  REQUIRE(responder.bytes == "firstsecondthird" && received.bytes == "reply");
  REQUIRE(observer.clears == 3);
  pair.left->setBufferCallback(nullptr);
  pair.left->closeNow();
  pair.right->closeNow();
}

PollingConfig sharedTimerConfig(uint64_t interval = 1000000) {
  PollingConfig config;
  config.sharedPollTimer = true;
  config.activeSpinNs = config.minSpinNs = 1;
  config.idlePollMinNs = config.idlePollMaxNs = interval;
  return config;
}
size_t liveTimerFds() {
  size_t count = 0;
  for (const auto& file : std::filesystem::directory_iterator("/proc/self/fd")) {
    std::error_code error;
    const auto target = std::filesystem::read_symlink(file, error);
    if (!error && target == "anon_inode:[timerfd]") ++count;
  }
  return count;
}
uint64_t physicalReads(const Pair& pair) {
  return pair.left->pollTimerCounters().readEvents +
      pair.right->pollTimerCounters().readEvents;
}
uint64_t timerDispatches(const Pair& pair) {
  return pair.left->pollTimerCounters().dispatches +
      pair.right->pollTimerCounters().dispatches;
}
uint64_t dueContinuations(const Pair& pair) {
  return pair.left->pollTimerCounters().dueContinuations +
      pair.right->pollTimerCounters().dueContinuations;
}
uint64_t dispatchClockReuses(const Pair& pair) {
  return pair.left->pollTimerCounters().dispatchClockReuses +
      pair.right->pollTimerCounters().dispatchClockReuses;
}
uint64_t timerArms(const Pair& pair) {
  return pair.left->pollTimerCounters().settimeCalls +
      pair.right->pollTimerCounters().settimeCalls;
}
void sharedTimerOwnerBudgetLetsQueuedWorkRun() {
  for (uint32_t limit : {1, 16}) {
    Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000), nullptr, false, limit);
    pair.tick();
    REQUIRE(pair.left->sharedTimerDispatchLimit() == limit);
    struct Observer : folly::EventBase::LoopCallback {
      Pair* pair;
      uint32_t limit;
      unsigned polls{0}, callbacks{0};
      Observer(Pair* p, uint32_t l) : pair(p), limit(l) {}
      void runLoopCallback() noexcept override { ++callbacks; }
      static void poll(void* context) noexcept {
        auto& self = *static_cast<Observer*>(context);
        if (++self.polls == 1) {
          self.pair->evb.runInLoop(&self, true);
        } else if (self.polls == 2) {
          // This is the same scheduling boundary as Rocket's queued flush.
          REQUIRE(self.callbacks == (self.limit == 1 ? 1 : 0));
        }
      }
    } observer(&pair, limit);
    pair.leftProvider->emptyPollHook = pair.rightProvider->emptyPollHook = Observer::poll;
    pair.leftProvider->emptyPollContext = pair.rightProvider->emptyPollContext = &observer;
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    pair.evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(observer.callbacks == 1);
    REQUIRE(observer.polls == (limit == 1 ? 1 : 2));
    REQUIRE(physicalReads(pair) == 1);
    if (limit == 1) pair.evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(observer.polls == 2 && timerDispatches(pair) == 2);
    REQUIRE(physicalReads(pair) == 1); // Due remainder is a user-space continuation.
    REQUIRE(dispatchClockReuses(pair) == (limit == 1 ? 2 : 1));
    REQUIRE(dueContinuations(pair) == (limit == 1 ? 1 : 0));
    pair.left->closeNow(); pair.right->closeNow();
  }
}
void sharedTimerOneOwnerContinuationCanBeCanceled() {
  const auto initialFds = liveTimerFds();
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000), nullptr, false, 1);
  pair.tick();
  struct Cancel : folly::EventBase::LoopCallback {
    Pair* pair;
    unsigned polls{0}, callbacks{0};
    explicit Cancel(Pair* value) : pair(value) {}
    void runLoopCallback() noexcept override {
      ++callbacks;
      REQUIRE(timerDispatches(*pair) == 1);
      pair->left.reset(); pair->right.reset();
    }
    static void poll(void* context) noexcept {
      auto& self = *static_cast<Cancel*>(context);
      ++self.polls;
      self.pair->evb.runInLoop(&self, true);
    }
  } cancel(&pair);
  pair.leftProvider->emptyPollHook = pair.rightProvider->emptyPollHook = Cancel::poll;
  pair.leftProvider->emptyPollContext = pair.rightProvider->emptyPollContext = &cancel;
  std::this_thread::sleep_for(std::chrono::milliseconds(30));
  pair.evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(cancel.polls == 1 && cancel.callbacks == 1);
  REQUIRE(!pair.left && !pair.right && liveTimerFds() == initialFds);
  pair.evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(cancel.polls == 1 && cancel.callbacks == 1);
}
void sharedTimerOwnerBudgetValidationAndMigration() {
  for (uint32_t invalid : {0, 17}) {
    bool rejected = false;
    try {
      Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(), nullptr, false, invalid);
    } catch (const std::invalid_argument&) { rejected = true; }
    REQUIRE(rejected);
  }
  folly::EventBase destination;
  Pair first(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000), nullptr, false, 1);
  Pair other(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000), &destination);
  first.tick(); other.tick();
  bool rejected = false;
  try {
    Pair mixed(Config{8, 8, 1024, 8}, sharedTimerConfig(), &first.evb);
  } catch (const std::invalid_argument&) { rejected = true; }
  REQUIRE(rejected);
  first.left->detachEventBase();
  rejected = false;
  try { first.left->attachEventBase(&destination); }
  catch (const std::invalid_argument&) { rejected = true; }
  REQUIRE(rejected && first.left->getEventBase() == nullptr);
  // A rejected migration has not attached any watcher or changed ownership.
  first.left->attachEventBase(&first.evb);
  Reader reader;
  Writer writer;
  first.right->setReadCB(&reader);
  first.left->write(&writer, "still-live", 10);
  first.tick();
  REQUIRE(writer.success == 1 && !writer.errors && reader.bytes == "still-live");
  first.left->closeNow(); first.right->closeNow();
  other.left->closeNow(); other.right->closeNow();
}

void sharedTimerCanceledInSameIterationNeedsNoArm() {
  for (bool afterLoop : {false, true}) {
    Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000));
    struct Cancel : folly::EventBase::LoopCallback {
      Pair* pair;
      explicit Cancel(Pair* value) : pair(value) {}
      void runLoopCallback() noexcept override {
        // Both drive callbacks have requested an idle deadline. Cancel the
        // owners later in this iteration, before the shared reconciliation.
        REQUIRE(pair->left->pollingCounters().timerWaits == 1);
        REQUIRE(pair->right->pollingCounters().timerWaits == 1);
        REQUIRE(timerArms(*pair) == 0);
        pair->left->closeNow(); pair->right->closeNow();
      }
    } cancel(&pair);
    if (afterLoop) pair.evb.runAfterLoop(&cancel);
    else pair.evb.runInLoop(&cancel);
    pair.evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(timerArms(pair) == 0 && physicalReads(pair) == 0);
    REQUIRE(timerDispatches(pair) == 0);
    pair.evb.loopOnce(EVLOOP_NONBLOCK); // No detached reconciliation survives.
  }
}
void sharedTimerExpiresBehindOtherWorkWithoutKernelRoundTrip() {
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(1000000));
  struct SlowWork : folly::EventBase::LoopCallback {
    Pair* pair;
    explicit SlowWork(Pair* value) : pair(value) {}
    void runLoopCallback() noexcept override {
      REQUIRE(pair->left->pollingCounters().timerWaits == 1);
      REQUIRE(pair->right->pollingCounters().timerWaits == 1);
      REQUIRE(timerArms(*pair) == 0);
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
  } work(&pair);
  pair.evb.runInLoop(&work);
  pair.evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(timerArms(pair) == 0 && physicalReads(pair) == 0);
  REQUIRE(timerDispatches(pair) == 0 && dueContinuations(pair) == 0);
  // A queued next-turn continuation must also prevent a blocking backend
  // from sleeping forever: there is no armed shared timer to wake it. The
  // guard bounds a regression, and must not fire on the successful path.
  bool guardFired = false;
  pair.evb.runAfterDelay([&] { guardFired = true; }, 50);
  pair.evb.loopOnce();
  REQUIRE(!guardFired);
  REQUIRE(timerDispatches(pair) == 2 && dueContinuations(pair) == 1);
  REQUIRE(physicalReads(pair) == 0);
  REQUIRE(pair.left->counters().cqArmCalls == 0 &&
      pair.right->counters().cqArmCalls == 0);
  pair.left->closeNow(); pair.right->closeNow();
}
void sharedTimerOnlyFirstDispatchReusesClock() {
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000));
  pair.tick();
  REQUIRE(dispatchClockReuses(pair) == 0); // Scheduling is not a dispatch.
  struct Observe {
    Pair* pair;
    uint64_t firstLate{0}, secondLate{0};
    unsigned calls{0};
    static void run(void* context) noexcept {
      auto& self = *static_cast<Observe*>(context);
      ++self.calls;
      const auto late = std::max(
          self.pair->left->timerWakeLateNs(),
          self.pair->right->timerWakeLateNs());
      if (self.calls == 1) {
        self.firstLate = late;
        // The following owner must sample after this callback, not reuse the
        // batch cutoff. This is also longer than the normal25us turn cap.
        std::this_thread::sleep_for(std::chrono::milliseconds(12));
      } else {
        self.secondLate = std::max(
            self.pair->left->timerWakeLateNs(),
            self.pair->right->timerWakeLateNs());
      }
    }
  } observe{&pair};
  pair.leftProvider->emptyPollHook = pair.rightProvider->emptyPollHook = Observe::run;
  pair.leftProvider->emptyPollContext = pair.rightProvider->emptyPollContext = &observe;
  std::this_thread::sleep_for(std::chrono::milliseconds(30));
  pair.evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(observe.calls == 2 && timerDispatches(pair) == 2);
  REQUIRE(dispatchClockReuses(pair) == 1);
  REQUIRE(observe.secondLate >= observe.firstLate + 8000000);
  REQUIRE(pair.left->pollingCounters().timeBudgetYields +
      pair.right->pollingCounters().timeBudgetYields == 0);
  // Adaptive exhausted-spin Timer precedes the count/time Yield decision;
  // afterPoll still uses a fresh time, so neither owner is left spinning.
  REQUIRE(pair.left->pollingCounters().timerWaits >= 2 &&
      pair.right->pollingCounters().timerWaits >= 2);
  pair.left->closeNow(); pair.right->closeNow();
}
void sharedTimerRepeatedScheduleCancelKeepsProgress() {
  const auto initialFds = liveTimerFds();
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(1000000000));
  pair.tick();
  const auto leftWaits = pair.left->pollingCounters().timerWaits;
  const auto rightWaits = pair.right->pollingCounters().timerWaits;
  for (unsigned i = 0; i < 128; ++i) {
    // Local work cancels each logical deadline, then the empty drive must
    // queue it again. The earlier physical deadline remains valid.
    pair.left->setReadCB(nullptr);
    pair.right->setReadCB(nullptr);
    pair.tick();
  }
  REQUIRE(pair.left->pollingCounters().timerWaits >= leftWaits + 128);
  REQUIRE(pair.right->pollingCounters().timerWaits >= rightWaits + 128);
  REQUIRE(liveTimerFds() == initialFds + 1);
  Reader reader;
  Writer writer;
  pair.right->setReadCB(&reader);
  pair.left->write(&writer, "after-cancel", 12);
  pair.tick();
  REQUIRE(writer.success == 1 && !writer.errors);
  REQUIRE(reader.bytes == "after-cancel");
  pair.left->closeNow(); pair.right->closeNow();
  pair.left.reset(); pair.right.reset();
  REQUIRE(liveTimerFds() == initialFds);
}
void sharedTimerArmFailureCanDestroyOwners() {
  for (bool destroyAll : {false, true}) {
    folly::EventBase evb;
    const auto initialFds = liveTimerFds();
    std::vector<int> previousTimers;
    for (const auto& file : std::filesystem::directory_iterator("/proc/self/fd")) {
      std::error_code error;
      if (std::filesystem::read_symlink(file, error) == "anon_inode:[timerfd]" &&
          !error)
        previousTimers.push_back(std::stoi(file.path().filename().string()));
    }
    std::vector<std::unique_ptr<Pair>> pairs;
    for (unsigned i = 0; i < 3; ++i)
      pairs.push_back(std::make_unique<Pair>(
          Config{8, 8, 1024, 8}, sharedTimerConfig(5000000000), &evb));
    pairs.front()->tick(); // Six existing pending nodes share one kernel arm.
    pairs.push_back(std::make_unique<Pair>(
        Config{8, 8, 1024, 8}, sharedTimerConfig(10000000), &evb));
    std::vector<std::shared_ptr<RetirementService>> retirements;
    for (const auto& pair : pairs) retirements.push_back(pair->retirement);
    unsigned errors = 0;
    struct DestroyReader : Reader {
      UrmaAsyncTransport::UniquePtr* owner{nullptr};
      std::vector<std::unique_ptr<Pair>>* pairs{nullptr};
      unsigned* total{nullptr};
      bool all{false};
      void readErr(const folly::AsyncSocketException& error) noexcept override {
        Reader::readErr(error);
        ++*total;
        if (all) {
          for (auto& pair : *pairs) {
            pair->left->closeNow(); pair->right->closeNow();
          }
          pairs->clear();
        } else {
          // Drop the timer's strong owner inside the error callback, even
          // though a transport DestructorGuard still protects the object.
          (*owner)->closeNow();
          owner->reset();
        }
      }
    } readers[8];
    unsigned next = 0;
    for (auto& pair : pairs) {
      for (auto* owner : {&pair->left, &pair->right}) {
        auto& reader = readers[next++];
        reader.owner = owner;
        reader.pairs = &pairs;
        reader.total = &errors;
        reader.all = destroyAll;
        (*owner)->setReadCB(&reader);
      }
    }
    // Keep the numeric fd valid but replace its timer object. The next earlier
    // arm deterministically fails with EINVAL, without a production test hook
    // or relying on an invalid fd being reused by another thread.
    int timer = -1;
    for (const auto& file : std::filesystem::directory_iterator("/proc/self/fd")) {
      std::error_code error;
      if (std::filesystem::read_symlink(file, error) != "anon_inode:[timerfd]" ||
          error) continue;
      const int fd = std::stoi(file.path().filename().string());
      if (std::find(previousTimers.begin(), previousTimers.end(), fd) ==
          previousTimers.end()) {
        REQUIRE(timer == -1);
        timer = fd;
      }
    }
    REQUIRE(timer >= 0);
    const int replacement = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    REQUIRE(replacement >= 0 && dup2(replacement, timer) == timer);
    REQUIRE(close(replacement) == 0);
    for (unsigned i = 0; i < 8; ++i) evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(errors == (destroyAll ? 1 : 8));
    if (!destroyAll) {
      for (const auto& pair : pairs) REQUIRE(!pair->left && !pair->right);
      pairs.clear();
    }
    REQUIRE(pairs.empty() && liveTimerFds() == initialFds);
    REQUIRE(fcntl(timer, F_GETFD) == -1 && errno == EBADF);
    evb.loopOnce(EVLOOP_NONBLOCK); // No queued timer/transport callback survives.
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(1);
    for (const auto& retirement : retirements) {
      while (retirement->quarantined() &&
             std::chrono::steady_clock::now() < deadline)
        std::this_thread::yield();
      REQUIRE(retirement->quarantined() == 0);
      const auto first = retirement->reserve();
      const auto second = retirement->reserve();
      retirement->releaseReservation(first);
      retirement->releaseReservation(second);
    }
  }
}
void sharedTimersBatchAndReleaseLastFd() {
  for (bool shared : {false, true}) {
    const auto initialFds = liveTimerFds();
    auto polling = sharedTimerConfig(20000000);
    polling.sharedPollTimer = shared;
    Pair pair(Config{8, 8, 1024, 8}, polling);
    REQUIRE(liveTimerFds() == initialFds + (shared ? 1 : 2));
    pair.tick();
    REQUIRE(physicalReads(pair) == 0);
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    pair.evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(physicalReads(pair) == (shared ? 1 : 2));
    REQUIRE(timerDispatches(pair) == 2);
    REQUIRE(dispatchClockReuses(pair) == (shared ? 1 : 0));
    REQUIRE(pair.left->timerWakeCount() == 1 && pair.right->timerWakeCount() == 1);
    REQUIRE(pair.left->counters().cqArmCalls == 0 &&
        pair.right->counters().cqArmCalls == 0);
    REQUIRE(pair.left->pollTimerCounters().settimeCalls +
        pair.right->pollTimerCounters().settimeCalls == (shared ? 2 : 4));
    pair.left->closeNow();
    if (shared) REQUIRE(liveTimerFds() == initialFds + 1);
    pair.right->closeNow();
    // The shared owner releases its fd at last close. The baseline keeps each
    // transport's private RAII fd until that transport object is destroyed.
    if (shared) REQUIRE(liveTimerFds() == initialFds);
    pair.left.reset(); pair.right.reset();
    REQUIRE(liveTimerFds() == initialFds);
  }
}
void sharedTimerCancellationDoesNotDispatchEarly() {
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(250000000));
  pair.tick();
  std::this_thread::sleep_for(std::chrono::milliseconds(150));
  pair.left->setReadCB(nullptr);
  pair.right->setReadCB(nullptr);
  pair.tick(); // Both logical deadlines move later; the old kernel arm stays.
  std::this_thread::sleep_for(std::chrono::milliseconds(150));
  pair.tick();
  REQUIRE(physicalReads(pair) == 1 && timerDispatches(pair) == 0);
  REQUIRE(pair.left->pollTimerCounters().staleWakeups +
      pair.right->pollTimerCounters().staleWakeups == 1);
  pair.tick();
  REQUIRE(physicalReads(pair) == 1); // No early-wakeup re-arm loop.
  std::this_thread::sleep_for(std::chrono::milliseconds(150));
  pair.tick();
  REQUIRE(physicalReads(pair) == 2 && timerDispatches(pair) == 2);
  pair.left->closeNow();
  pair.right->closeNow();
}
void sharedTimerBatchBudgetAndEarlierInsertion() {
  folly::EventBase evb;
  const auto initialFds = liveTimerFds();
  std::vector<std::unique_ptr<Pair>> pairs;
  for (unsigned i = 0; i < 10; ++i)
    pairs.push_back(std::make_unique<Pair>(
        Config{8, 8, 1024, 8}, sharedTimerConfig(250000000), &evb));
  pairs.front()->tick();
  REQUIRE(liveTimerFds() == initialFds + 1);
  {
    Pair earlier(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000), &evb);
    earlier.tick(); // New minimum must replace the kernel's later deadline.
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    evb.loopOnce(EVLOOP_NONBLOCK);
    REQUIRE(timerDispatches(earlier) == 2);
    for (const auto& pair : pairs) REQUIRE(timerDispatches(*pair) == 0);
    earlier.left->closeNow();
    earlier.right->closeNow();
  }
  // Consume the permitted stale wake left by the removed early pair.
  std::this_thread::sleep_for(std::chrono::milliseconds(30));
  evb.loopOnce(EVLOOP_NONBLOCK);
  std::this_thread::sleep_for(std::chrono::milliseconds(250));
  auto sum = [&](auto counter) {
    uint64_t total = 0;
    for (const auto& pair : pairs) total += counter(*pair);
    return total;
  };
  const auto readsBefore = sum(physicalReads);
  evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(sum(timerDispatches) == 16);
  REQUIRE(sum(physicalReads) == readsBefore + 1);
  REQUIRE(sum(dueContinuations) == 0);
  REQUIRE(sum(dispatchClockReuses) == 1);
  struct Observer : folly::EventBase::LoopCallback {
    unsigned calls{0};
    void runLoopCallback() noexcept override { ++calls; }
  } observer;
  evb.runInLoop(&observer); // Other owner work must run alongside continuation.
  evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(sum(timerDispatches) == 20);
  REQUIRE(sum(physicalReads) == readsBefore + 1); // No elapsed-deadline re-arm.
  REQUIRE(sum(dueContinuations) == 1 && observer.calls == 1);
  REQUIRE(sum(dispatchClockReuses) == 2);
  pairs.clear();
  REQUIRE(liveTimerFds() == initialFds);
}
void sharedTimerContinuationCancellationAndMigration() {
  folly::EventBase evb, destination;
  const auto initialFds = liveTimerFds();
  std::vector<std::unique_ptr<Pair>> pairs;
  for (unsigned i = 0; i < 10; ++i)
    pairs.push_back(std::make_unique<Pair>(
        Config{8, 8, 1024, 8}, sharedTimerConfig(250000000), &evb));
  pairs.front()->tick();
  std::this_thread::sleep_for(std::chrono::milliseconds(300));
  evb.loopOnce(EVLOOP_NONBLOCK);
  UrmaAsyncTransport* moved = nullptr;
  uint64_t before = 0;
  for (auto& pair : pairs) {
    for (auto* transport : {pair->left.get(), pair->right.get()}) {
      before += transport->timerWakeCount();
      if (!moved && !transport->timerWakeCount()) moved = transport;
    }
  }
  REQUIRE(before == 16 && moved);
  moved->detachEventBase();
  moved->attachEventBase(&destination);
  REQUIRE(liveTimerFds() == initialFds + 2);
  evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(moved->timerWakeCount() == 0); // Old queued callback cannot own it.
  uint64_t after = 0;
  for (auto& pair : pairs) after += timerDispatches(*pair);
  REQUIRE(after == 19);
  destination.loopOnce(EVLOOP_NONBLOCK);
  std::this_thread::sleep_for(std::chrono::milliseconds(300));
  destination.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(moved->timerWakeCount() == 1);
  // Queue another bounded continuation, then remove all nodes before it runs.
  evb.loopOnce(EVLOOP_NONBLOCK);
  for (auto& pair : pairs) {
    pair->left->closeNow(); pair->right->closeNow();
  }
  REQUIRE(liveTimerFds() == initialFds);
  evb.loopOnce(EVLOOP_NONBLOCK);
  destination.loopOnce(EVLOOP_NONBLOCK);
  pairs.clear();
}
void sharedTimerContinuationCanDestroyAllOwners() {
  folly::EventBase evb;
  const auto initialFds = liveTimerFds();
  std::vector<std::unique_ptr<Pair>> pairs;
  for (unsigned i = 0; i < 10; ++i)
    pairs.push_back(std::make_unique<Pair>(
        Config{8, 8, 1024, 8}, sharedTimerConfig(250000000), &evb));
  pairs.front()->tick();
  std::this_thread::sleep_for(std::chrono::milliseconds(300));
  evb.loopOnce(EVLOOP_NONBLOCK);
  struct Destroy {
    std::vector<std::unique_ptr<Pair>>* pairs;
    unsigned calls{0};
    static void run(void* context) noexcept {
      auto& self = *static_cast<Destroy*>(context);
      ++self.calls;
      uint64_t continuations = 0;
      for (auto& pair : *self.pairs) continuations += dueContinuations(*pair);
      REQUIRE(continuations == 1);
      self.pairs->clear();
    }
  } destroy{&pairs};
  for (auto& pair : pairs) {
    if (!pair->left->timerWakeCount()) {
      pair->leftProvider->emptyPollHook = Destroy::run;
      pair->leftProvider->emptyPollContext = &destroy;
    }
    if (!pair->right->timerWakeCount()) {
      pair->rightProvider->emptyPollHook = Destroy::run;
      pair->rightProvider->emptyPollContext = &destroy;
    }
  }
  evb.loopOnce(EVLOOP_NONBLOCK);
  REQUIRE(destroy.calls == 1 && pairs.empty());
  REQUIRE(liveTimerFds() == initialFds);
  evb.loopOnce(EVLOOP_NONBLOCK);
}
void sharedTimerCallbackCanDestroyPendingPeers() {
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(20000000));
  pair.tick();
  struct Destroy {
    Pair* pair;
    unsigned calls{0};
    static void run(void* context) noexcept {
      auto& self = *static_cast<Destroy*>(context);
      ++self.calls;
      self.pair->right.reset(); // Remove another expired, undispatched node.
      self.pair->left.reset();  // Current drive's guard retains this callback.
    }
  } destroy{&pair};
  pair.leftProvider->emptyPollHook = Destroy::run;
  pair.leftProvider->emptyPollContext = &destroy;
  std::this_thread::sleep_for(std::chrono::milliseconds(30));
  pair.tick();
  REQUIRE(destroy.calls == 1 && !pair.left && !pair.right);
}
void sharedTimerMigratesBetweenEventBases() {
  const auto initialFds = liveTimerFds();
  Pair pair(Config{8, 8, 1024, 8}, sharedTimerConfig(1000000));
  folly::EventBase destination;
  pair.tick();
  pair.left->detachEventBase(); // Right still owns the old EventBase timer.
  const auto reads = pair.left->pollTimerCounters().readEvents;
  std::this_thread::sleep_for(std::chrono::milliseconds(3));
  pair.tick();
  REQUIRE(pair.left->pollTimerCounters().readEvents == reads);
  pair.left->attachEventBase(&destination);
  REQUIRE(liveTimerFds() == initialFds + 2);
  Reader reader;
  Writer writer;
  pair.right->setReadCB(&reader);
  pair.left->write(&writer, "migrated", 8);
  pair.left->closeGracefully();
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
  while ((!pair.left->shutdownComplete() || !pair.right->shutdownComplete()) &&
      std::chrono::steady_clock::now() < deadline) {
    pair.tick();
    destination.loopOnce(EVLOOP_NONBLOCK);
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  REQUIRE(writer.success == 1 && !writer.errors);
  REQUIRE(reader.bytes == "migrated" && reader.eof == 1 && !reader.errors);
  REQUIRE(pair.left->shutdownComplete() && pair.right->shutdownComplete());
  pair.left.reset();
  pair.right.reset();
  REQUIRE(liveTimerFds() == initialFds);
  // Reusing the same EventBase must create a working owner from its expired
  // weak entry, not recover a handler that refers to the closed timer fd.
  Pair replacement(Config{8, 8, 1024, 8}, sharedTimerConfig(1000000), &pair.evb);
  replacement.tick();
  std::this_thread::sleep_for(std::chrono::milliseconds(3));
  replacement.tick();
  REQUIRE(timerDispatches(replacement) >= 2);
  replacement.left->closeNow(); replacement.right->closeNow();
  REQUIRE(liveTimerFds() == initialFds);
}

std::unique_ptr<folly::IOBuf> stagingTestChain(
    UrmaAsyncTransport& transport, bool registered, size_t count, char value) {
  std::unique_ptr<folly::IOBuf> chain;
  for (size_t i = 0; i < count; ++i) {
    auto node = registered ? transport.allocateRegisteredIOBuf() : folly::IOBuf::create(64);
    REQUIRE(node != nullptr);
    std::memset(node->writableData(), value, 64);
    node->append(64);
    if (chain) chain->appendToChain(std::move(node));
    else chain = std::move(node);
  }
  return chain;
}

void stagingChainsStayDistinctAcrossStartingAndReleaseReentry() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    for (bool registered : {false, true}) for (bool releaseReentry : {false, true}) {
      Config config{17, 64, 64, 32};
      config.transferMode = mode;
      if (mode == TransferMode::Send) config.sendGatherParts = 8;
      Pair pair(config);
      Reader reader;
      pair.right->setReadCB(&reader);
      struct Nested : Writer, folly::AsyncTransport::ReleaseIOBufCallback {
        UrmaAsyncTransport* transport{nullptr};
        Writer* child{nullptr};
        std::unique_ptr<folly::IOBuf> input;
        bool fromRelease{false};
        void nested() noexcept {
          if (input) transport->writeChain(child, std::move(input));
        }
        void writeStarting() noexcept override { if (!fromRelease) nested(); }
        folly::AsyncTransport::ReleaseIOBufCallback* getReleaseIOBufCallback() noexcept override {
          return fromRelease ? this : nullptr;
        }
        void releaseIOBuf(std::unique_ptr<folly::IOBuf> buffer) noexcept override {
          buffer.reset();
          nested();
        }
      } outer, middle;
      Writer inner;
      outer.transport = middle.transport = pair.left.get();
      outer.child = &middle; middle.child = &inner;
      outer.fromRelease = releaseReentry;
      std::string expected;
      for (unsigned round = 0; round < 128; ++round) {
        outer.input = stagingTestChain(*pair.left, registered, 4, 'b');
        middle.input = stagingTestChain(*pair.left, registered, 2, 'c');
        pair.left->writeChain(&outer, stagingTestChain(*pair.left, registered, 3, 'a'));
        expected += std::string(128, 'c') + std::string(256, 'b') + std::string(192, 'a');
        for (unsigned spin = 0; spin < 100 && outer.success != round + 1; ++spin) pair.tick();
        pair.tick();
        REQUIRE(outer.success == round + 1 && middle.success == round + 1 && inner.success == round + 1);
        REQUIRE(!outer.errors && !middle.errors && !inner.errors);
        REQUIRE(reader.bytes == expected);
        REQUIRE(pair.left->counters().txHeldSlots == 0);
      }
      pair.left->closeGracefully(); pair.right->closeGracefully();
      for (unsigned spin = 0; spin < 100 && (!pair.left->shutdownComplete() || !pair.right->shutdownComplete()); ++spin) pair.tick();
      REQUIRE(pair.left->shutdownComplete() && pair.right->shutdownComplete());
      REQUIRE(!pair.left->error() && !pair.right->error());
    }
  }
}

void partialStagingFailureReleasesReservationsBeforeUserReentry() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 32, 64, 8};
    config.transferMode = mode;
    Pair pair(config);
    Reader reader;
    pair.right->setReadCB(&reader);
    struct Release : Writer, folly::AsyncTransport::ReleaseIOBufCallback {
      UrmaAsyncTransport* transport{nullptr};
      std::vector<std::unique_ptr<folly::IOBuf>> held;
      Writer nested;
      size_t released{0};
      folly::AsyncTransport::ReleaseIOBufCallback* getReleaseIOBufCallback() noexcept override { return this; }
      void releaseIOBuf(std::unique_ptr<folly::IOBuf> input) noexcept override {
        input.reset();
        held.clear();
        ++released;
        // The failed outer write borrowed one TX lease then hit capacity.
        // Reentry must be able to use every TX/node immediately, not wait for
        // the outer error callback to release empty reservations.
        transport->writeChain(&nested, stagingTestChain(*transport, true, 8, 'r'));
      }
    } writer;
    writer.transport = pair.left.get();
    for (unsigned i = 0; i < 7; ++i)
      writer.held.push_back(pair.left->allocateRegisteredIOBuf());
    pair.left->writeChain(&writer, stagingTestChain(*pair.left, false, 5, 'f'));
    for (unsigned spin = 0; spin < 100 && !writer.nested.success; ++spin) pair.tick();
    pair.tick();
    REQUIRE(writer.released == 1 && writer.errors == 1 && !writer.success);
    REQUIRE(writer.nested.success == 1 && !writer.nested.errors);
    REQUIRE(reader.bytes == std::string(512, 'r'));
    REQUIRE(pair.left->counters().txHeldSlots == 0);
    pair.left->closeGracefully(); pair.right->closeGracefully();
      for (unsigned spin = 0; spin < 100 && (!pair.left->shutdownComplete() || !pair.right->shutdownComplete()); ++spin) pair.tick();
      REQUIRE(pair.left->shutdownComplete() && pair.right->shutdownComplete());
      REQUIRE(!pair.left->error() && !pair.right->error());
  }
}

} // namespace
int main(int argc, char** argv) {
  folly::Init init(&argc, &argv);
  registeredFactoryAndCrossThreadRelease();
  stagingChainsStayDistinctAcrossStartingAndReleaseReentry();
  partialStagingFailureReleasesReservationsBeforeUserReentry();
  asynchronousRegisteredChainAlreadyPostsAsOneBatch();
  concurrentMetadataReuse();
  metadataWaitsForNodeAfterPayloadRelease();
  metadataWaitsForSharedPayloadAfterNodeRelease();
  pendingSlotsRecoverFromPartialAllocationAndExhaustion();
  transferredWriteLeasesSurvivePendingReuseAndRejection();
  untransferredWriteLeasesReleasedOnStartingClose();
  uncertainWriteCallbackRetainsDmaAndReleasesRejectedInput();
  borrowedAndSharedHaveExplicitCopies();
  nonmovablePauseResume();
  closeCallbacksBuffersAndIdle();
  gracefulCloseSendsFinAfterData();
  peerFinMissingTxCompletionHasBoundedWait();
  registeredBatchBeyondSixteenNodes();
  movableBatchesPreserveOrderAndOwnership();
  movableBatchCallbacksCanPauseReplaceAndDestroy();
  movableBatchCallbacksCanPauseReplaceAndDestroy(true);
  movablePartialBatchFlushesBeforeFin();
  pollingModesYieldAndDoNotArmWhenPolling();
  rxDeliveryYieldsBeforeAnotherProgressCall();
  rxYieldKeepsNextTurnRequestsAndGracefulCloseProgressing();
  cqFdSubscriptionSurvivesReattach();
  gracefulBulkShutdownCanDestroyFromCallback();
  gracefulBulkShutdownCanDestroyFromCallback(true);
  abortedConnectionIsNotSuccessfulGracefulShutdown();
  reentrantWorkSurvivesLastEmptyPoll();
  readWriteAndBufferCallbacksCanSubmitWork();
  sharedTimerOwnerBudgetLetsQueuedWorkRun();
  sharedTimerOneOwnerContinuationCanBeCanceled();
  sharedTimerOwnerBudgetValidationAndMigration();
  sharedTimersBatchAndReleaseLastFd();
  sharedTimerCanceledInSameIterationNeedsNoArm();
  sharedTimerExpiresBehindOtherWorkWithoutKernelRoundTrip();
  sharedTimerRepeatedScheduleCancelKeepsProgress();
  sharedTimerOnlyFirstDispatchReusesClock();
  sharedTimerArmFailureCanDestroyOwners();
  sharedTimerCancellationDoesNotDispatchEarly();
  sharedTimerBatchBudgetAndEarlierInsertion();
  sharedTimerContinuationCancellationAndMigration();
  sharedTimerContinuationCanDestroyAllOwners();
  sharedTimerCallbackCanDestroyPendingPeers();
  sharedTimerMigratesBetweenEventBases();
  reentrantWorkSurvivesLastEmptyPoll(true);
  std::cout << "46 AsyncTransport scenarios passed (fake provider)\n";
}
