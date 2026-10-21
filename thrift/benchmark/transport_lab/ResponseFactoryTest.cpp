/* SPDX-License-Identifier: Apache-2.0 */
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <cassert>
#include <chrono>
#include <cstring>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_set>

#include <folly/io/IOBuf.h>
#include <folly/io/async/AsyncSocket.h>
#include <folly/io/async/EventBase.h>
#include <folly/json.h>
#include <thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h>
#include <thrift/lib/cpp2/protocol/CompactProtocol.h>
#include <thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h>
#include <thrift/lib/cpp2/transport/rocket/framing/Frames.h>
#include <thrift/lib/cpp2/transport/rocket/payload/PayloadSerializer.h>
#ifdef TRANSPORT_LAB_HAS_URMA
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#include <thrift/transport/urmalab/tests/FakeProvider.h>
#include <thrift/transport/urmalab/ProcessMemoryPool.h>
#include "UrmaMetrics.h"
#endif

using namespace apache::thrift;
using namespace apache::thrift::rocket;

namespace {
std::string currentCase;
struct AllocationLog {
  size_t calls{0};
  bool fail{false};
  std::unordered_set<const uint8_t*> buffers;
};

std::shared_ptr<folly::IOBufFactory> makeFactory(
    std::shared_ptr<AllocationLog> log) {
  return std::make_shared<folly::IOBufFactory>(
      [log = std::move(log)](size_t n) {
        if (log->fail) {
          throw std::bad_alloc();
        }
        auto buffer = folly::IOBuf::create(n);
        ++log->calls;
        log->buffers.insert(buffer->buffer());
        return buffer;
      });
}

void assertFactoryChain(const folly::IOBuf& buffer, const AllocationLog& log) {
  auto* item = &buffer;
  do {
    if (log.buffers.count(item->buffer()) == 0) {
      std::cerr << "untracked allocation: " << currentCase
                << " capacity=" << item->capacity()
                << " headroom=" << item->headroom()
                << " length=" << item->length() << '\n';
    }
    assert(log.buffers.count(item->buffer()) != 0);
    item = item->next();
  } while (item != &buffer);
}

std::string bytes(const folly::IOBuf& buffer) {
  std::string result(buffer.computeChainDataLength(), '\0');
  folly::io::Cursor cursor(&buffer);
  cursor.pull(result.data(), result.size());
  return result;
}

std::unique_ptr<folly::IOBuf> bodyBuffer(
    folly::IOBufFactory& factory, size_t headroom, const std::string& body) {
  auto buffer = factory(headroom + body.size());
  buffer->advance(headroom);
  if (!body.empty()) {
    std::memcpy(buffer->writableData(), body.data(), body.size());
  }
  buffer->append(body.size());
  return buffer;
}

struct StringBody {
  std::string value;
  template <class Protocol>
  uint32_t serializedSizeZC(Protocol* writer) const {
    return writer->serializedSizeBinary(value);
  }
  template <class Protocol>
  uint32_t write(Protocol* writer) const {
    return writer->writeBinary(value);
  }
};

struct ProcessorAccess : GeneratedAsyncProcessorBase {
  static SerializedResponse serialize(const StringBody& value) {
    CompactProtocolWriter writer;
    return serializeResponse("factory_test", &writer, nullptr, value);
  }
};

class FactorySocket : public folly::AsyncSocket, public IOBufFactoryProvider {
 public:
  FactorySocket(
      folly::EventBase* evb, std::shared_ptr<folly::IOBufFactory> factory)
      : folly::AsyncSocket(evb), factory_(std::move(factory)) {}
  ~FactorySocket() override = default;
  std::shared_ptr<folly::IOBufFactory> getIOBufFactory() const override {
    return factory_;
  }

 private:
  std::shared_ptr<folly::IOBufFactory> factory_;
};

void testGeneratedResponseFactory() {
  auto log = std::make_shared<AllocationLog>();
  auto factory = makeFactory(log);
  auto baseline = ProcessorAccess::serialize(StringBody{"response-value"});
  const auto baselineBytes = bytes(*baseline.buffer);
  {
    apache::thrift::detail::ScopedResponseIOBufFactory scope(factory);
    auto result = ProcessorAccess::serialize(StringBody{"response-value"});
    assert(log->calls == 1);
    assert(result.buffer->headroom() == 128);
    assertFactoryChain(*result.buffer, *log);
    assert(bytes(*result.buffer) == baselineBytes);
  }
  assert(apache::thrift::detail::getResponseIOBufFactory() == nullptr);
  log->fail = true;
  bool failed = false;
  try {
    apache::thrift::detail::ScopedResponseIOBufFactory scope(factory);
    (void)ProcessorAccess::serialize(StringBody{"must-not-fallback"});
  } catch (const std::bad_alloc&) {
    failed = true;
  }
  assert(failed);
  assert(log->calls == 1);
  assert(apache::thrift::detail::getResponseIOBufFactory() == nullptr);
}

void testScopeAndTransportLifetime() {
  auto firstLog = std::make_shared<AllocationLog>();
  auto secondLog = std::make_shared<AllocationLog>();
  auto first = makeFactory(firstLog);
  auto second = makeFactory(secondLog);
  {
    apache::thrift::detail::ScopedResponseIOBufFactory outer(first);
    assert(apache::thrift::detail::getResponseIOBufFactory() == first.get());
    {
      apache::thrift::detail::ScopedResponseIOBufFactory inner(second);
      auto result = ProcessorAccess::serialize(StringBody{"nested"});
      assertFactoryChain(*result.buffer, *secondLog);
    }
    assert(apache::thrift::detail::getResponseIOBufFactory() == first.get());
    {
      apache::thrift::detail::ScopedResponseIOBufFactory tcpScope(nullptr);
      auto result = ProcessorAccess::serialize(StringBody{"nested-tcp"});
      assert(apache::thrift::detail::getResponseIOBufFactory() == nullptr);
      assert(firstLog->calls == 0);
    }
    assert(apache::thrift::detail::getResponseIOBufFactory() == first.get());
    std::thread cpuThread([&] {
      assert(apache::thrift::detail::getResponseIOBufFactory() == nullptr);
      apache::thrift::detail::ScopedResponseIOBufFactory cpuScope(second);
      auto result = ProcessorAccess::serialize(StringBody{"cpu-thread"});
      assertFactoryChain(*result.buffer, *secondLog);
    });
    cpuThread.join();
    assert(apache::thrift::detail::getResponseIOBufFactory() == first.get());
  }
  folly::EventBase evb;
  auto socket = std::make_unique<FactorySocket>(&evb, first);
  auto retained = getTransportIOBufFactory(*socket);
  first.reset();
  socket.reset();
  auto buffer = (*retained)(64);
  assertFactoryChain(*buffer, *firstLog);
}

void testMetadataAndBodyBoundaries() {
  auto serializer = PayloadSerializer::make<DefaultPayloadSerializerStrategy>();
  for (bool useBinary : {false, true}) {
    for (size_t metadataValueSize : {size_t{0}, size_t{1}, size_t{96}}) {
      ResponseRpcMetadata expectedMetadata;
      expectedMetadata.otherMetadata().ensure().emplace(
          "k", std::string(metadataValueSize, 'm'));
      CompactProtocolWriter compact;
      BinaryProtocolWriter binary;
      const size_t upper = useBinary
          ? expectedMetadata.serializedSizeZC(&binary)
          : expectedMetadata.serializedSizeZC(&compact);
      for (size_t headroom : {size_t{0}, upper + 15, upper + 16, upper + 128}) {
        for (bool chained : {false, true}) {
          for (const std::string body :
               {std::string{}, std::string{"body-value"}}) {
            currentCase = "metadata binary=" + std::to_string(useBinary) +
                " value=" + std::to_string(metadataValueSize) +
                " headroom=" + std::to_string(headroom) +
                " chained=" + std::to_string(chained) +
                " body=" + std::to_string(body.size());
            auto log = std::make_shared<AllocationLog>();
            auto factory = makeFactory(log);
            auto data = bodyBuffer(*factory, headroom, body);
            if (chained) {
              data->appendToChain(bodyBuffer(*factory, 0, "tail"));
            }
            const auto expectedBody = body + (chained ? "tail" : "");
            auto metadata = expectedMetadata;
            auto payload = serializer.packWithFds(
                &metadata,
                std::move(data),
                {},
                useBinary,
                nullptr,
                factory.get());
            assertFactoryChain(*payload.buffer(), *log);
            assert(payload.dataSize() == expectedBody.size());
            auto roundtrip = serializer.unpack<FirstResponsePayload>(
                std::move(payload), useBinary);
            assert(!roundtrip.hasException());
            assert(roundtrip->metadata == expectedMetadata);
            assert(bytes(*roundtrip->payload) == expectedBody);
          }
        }
      }
    }
  }
}

void testFrameAndInitialMetadataPushFactory() {
  auto log = std::make_shared<AllocationLog>();
  auto factory = makeFactory(log);
  auto serializer = PayloadSerializer::make<DefaultPayloadSerializerStrategy>();
  for (bool withSetup : {false, true}) {
    ServerPushMetadata metadata;
    if (withSetup) {
      auto& setup = metadata.setupResponse().ensure();
      setup.version() = 10;
      setup.zstdSupported() = true;
    }
    currentCase = "initial metadata push setup=" + std::to_string(withSetup);
    auto baseline = serializer.packCompact(metadata);
    auto compact = serializer.packCompact(metadata, factory.get());
    assertFactoryChain(*compact, *log);
    assert(bytes(*compact) == bytes(*baseline));
    auto push = MetadataPushFrame::makeFromMetadata(std::move(compact))
                    .serialize(factory.get());
    assertFactoryChain(*push, *log);
    log->fail = true;
    bool failed = false;
    try {
      (void)serializer.packCompact(metadata, factory.get());
    } catch (const std::bad_alloc&) {
      failed = true;
    }
    assert(failed);
    log->fail = false;
  }

  // Zero wire metadata is a Rocket framing case; even an empty Thrift struct
  // has a STOP byte and therefore does not serialize to zero metadata bytes.
  currentCase = "zero wire metadata payload frame";
  auto payload = Payload::makeCombined(bodyBuffer(*factory, 0, "body"), 0);
  auto frame =
      PayloadFrame(
          StreamId{1}, std::move(payload), Flags().next(true).complete(true))
          .serialize(factory.get());
  assertFactoryChain(*frame, *log);
  frame->trimStart(3);
  PayloadFrame parsed(std::move(frame));
  assert(parsed.payload().metadataSize() == 0);
  assert(bytes(*parsed.payload().buffer()) == "body");
}

#ifdef TRANSPORT_LAB_HAS_URMA
void testMemoryAllocationTelemetry(bool sharedPool, bool preferHuge) {
  namespace urma = apache::thrift::urmalab;
  namespace lab = apache::thrift::transport_lab;
  folly::EventBase evb;
  auto retirement = std::make_shared<urma::RetirementService>(2);
  auto firstProvider = std::make_unique<urma::test::FakeProvider>();
  auto secondProvider = std::make_unique<urma::test::FakeProvider>();
  firstProvider->pair(secondProvider.get());
  secondProvider->pair(firstProvider.get());
  urma::Config config{4, 4, 4096, 4};
  config.maxArenaBytes = 128 * 1024;
  if (preferHuge) {
    config.memoryMode = urma::MemoryMode::PreferHugeTlb;
    config.hugePageBytes = 2 * 1024 * 1024;
    // Huge-page rounding exceeds the budget but the logical System arena
    // fits. This fallback is deterministic without a reserved huge-page pool.
  }
  auto pool = sharedPool ? std::make_shared<urma::ProcessMemoryPool>(
      urma::PoolConfig{config, 8, 2, config.maxArenaBytes}) : nullptr;
  auto first = std::make_unique<urma::Core>(config, std::move(firstProvider), pool);
  auto second = std::make_unique<urma::Core>(config, std::move(secondProvider), pool);
  const auto allocation = first->memoryInfo();
  assert(first->connect(second->endpoint()));
  assert(second->connect(first->endpoint()));
  urma::UrmaAsyncTransport::UniquePtr sender(new urma::UrmaAsyncTransport(
      &evb, std::move(first), retirement, {}, {}, true));
  urma::UrmaAsyncTransport::UniquePtr receiver(new urma::UrmaAsyncTransport(
      &evb, std::move(second), retirement, {}, {}, true));
  for (auto* transport : {sender.get(), receiver.get()}) {
    // Server telemetry is captured while the closed transport still exists.
    transport->closeNow();
    lab::UrmaMetrics metrics;
    metrics.capture(*transport);
    std::ostringstream output;
    output << "{\"record_type\":\"transport_summary\"";
    metrics.write(output);
    output << '}';
    const auto record = folly::parseJson(output.str());
    assert(record["memory_mode"] == "system");
    assert(record["requested_memory_mode"] == (preferHuge ? "prefer_hugetlb" : "system"));
    assert(record["hugepage_bytes"].asInt() == 0);
    assert(record["requested_hugepage_bytes"].asInt() == (preferHuge ? 2 * 1024 * 1024 : 0));
    assert(record["arena_logical_bytes"].asInt() > 0);
    assert(uint64_t(record["arena_logical_bytes"].asInt()) == allocation.logicalBytes);
    assert(uint64_t(record["arena_mapped_bytes"].asInt()) == allocation.logicalBytes);
    if (preferHuge) {
      assert(!record["memory_fallback_reason"].asString().empty());
      assert(record["memory_fallback_errno"].asInt() >= 0);
    } else {
      assert(record["memory_fallback_reason"].isNull());
      assert(record["memory_fallback_errno"].asInt() == 0);
    }
    if (pool) {
      assert(allocation.logicalBytes == pool->memoryInfo().logicalBytes);
      assert(record["registered_arena_bytes"].asInt() < record["arena_logical_bytes"].asInt());
    }
  }
}

void testRegisteredOrdinaryBinary(size_t payloadBytes, bool sharedPool = false) {
  namespace urma = apache::thrift::urmalab;
  folly::EventBase evb;
  auto retirement = std::make_shared<urma::RetirementService>(2);
  auto firstProvider = std::make_unique<urma::test::FakeProvider>();
  auto secondProvider = std::make_unique<urma::test::FakeProvider>();
  firstProvider->pair(secondProvider.get());
  secondProvider->pair(firstProvider.get());
  urma::Config config;
  config.txSlots = 8;
  config.rxSlots = 1024; // A Rocket 2 MiB message retains all SEND fragments.
  config.slotBytes = 4 * 1024 * 1024;
  config.maxWrites = 8;
  config.sendChunkBytes = 4072;
  auto pool = sharedPool ? std::make_shared<urma::ProcessMemoryPool>(
      urma::PoolConfig{config, 8, 2, 64 * 1024 * 1024}) : nullptr;
  auto first = std::make_unique<urma::Core>(config, std::move(firstProvider), pool);
  auto second = std::make_unique<urma::Core>(config, std::move(secondProvider), pool);
  assert(first->connect(second->endpoint()));
  assert(second->connect(first->endpoint()));
  urma::UrmaAsyncTransport::UniquePtr sender(new urma::UrmaAsyncTransport(
      &evb, std::move(first), retirement, {}, {}, true));
  urma::UrmaAsyncTransport::UniquePtr receiver(new urma::UrmaAsyncTransport(
      &evb, std::move(second), retirement, {}, {}, true));
  struct Reader final : folly::AsyncTransport::ReadCallback {
    folly::IOBufQueue queue{folly::IOBufQueue::cacheChainLength()};
    size_t errors{0};
    void getReadBuffer(void**, size_t*) override { std::abort(); }
    void readDataAvailable(size_t) noexcept override { std::abort(); }
    bool isBufferMovable() noexcept override { return true; }
    void readBufferAvailable(
        std::unique_ptr<folly::IOBuf> data) noexcept override {
      queue.append(std::move(data));
    }
    void readEOF() noexcept override {}
    void readErr(const folly::AsyncSocketException&) noexcept override {
      ++errors;
    }
  } reader;
  struct Writer final : folly::AsyncTransport::WriteCallback {
    size_t success{0}, errors{0};
    void writeSuccess() noexcept override { ++success; }
    void writeErr(
        size_t, const folly::AsyncSocketException& error) noexcept override {
      std::cerr << error.what() << '\n';
      ++errors;
    }
  } writer;
  receiver->setReadCB(&reader);
  const auto registrations = sender->counters().registrationCalls;
  auto allocations = std::make_shared<AllocationLog>();
  auto registered = sender->makeIOBufFactory();
  auto tracked = std::make_shared<folly::IOBufFactory>(
      [registered, allocations](size_t size) {
        auto buffer = (*registered)(size);
        ++allocations->calls;
        allocations->buffers.insert(buffer->buffer());
        return buffer;
      });
  StringBody body{std::string(payloadBytes, '\0')};
  for (size_t i = 0; i < payloadBytes; ++i) {
    body.value[i] = static_cast<char>((i * 131 + 17) % 251);
  }
  const auto expectedEncoded = bytes(*ProcessorAccess::serialize(body).buffer);
  std::unique_ptr<folly::IOBuf> framed;
  auto serializer = PayloadSerializer::make<DefaultPayloadSerializerStrategy>();
  ResponseRpcMetadata expectedMetadata;
  expectedMetadata.otherMetadata().ensure().emplace("source", "registered");
  std::thread cpu([&] {
    apache::thrift::detail::ScopedResponseIOBufFactory scope(tracked);
    auto result = ProcessorAccess::serialize(body);
    assertFactoryChain(*result.buffer, *allocations);
    assert(bytes(*result.buffer) == expectedEncoded);
    auto metadata = expectedMetadata;
    auto payload = serializer.packWithFds(
        &metadata, std::move(result.buffer), {}, false, nullptr, tracked.get());
    framed =
        PayloadFrame(
            StreamId{1}, std::move(payload), Flags().next(true).complete(true))
            .serialize(tracked.get());
    assertFactoryChain(*framed, *allocations);
  });
  cpu.join();
  const auto frameBytes = framed->computeChainDataLength();
  sender->writeChain(&writer, std::move(framed));
  const auto deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while ((!writer.success || reader.queue.chainLength() != frameBytes) &&
         !writer.errors && !reader.errors &&
         std::chrono::steady_clock::now() < deadline) {
    evb.loopOnce(EVLOOP_NONBLOCK);
  }
  assert(writer.success == 1 && writer.errors == 0 && reader.errors == 0);
  assert(reader.queue.chainLength() == frameBytes);
  assert(sender->counters().copiedTxBytes == 0);
  assert(receiver->counters().copiedRxBytes == 0);
  assert(sender->counters().registrationCalls == registrations);
  if (pool) {
    assert(registrations == 0); // Registration belongs to the process owner.
    assert(pool->snapshotStats().txHighWater > 0);
    assert(pool->snapshotStats().txInUse == 0);
    assert(pool->snapshotStats().receiveWindowsInUse == 2);
  }
  auto received = reader.queue.move();
  received->trimStart(3);
  PayloadFrame parsed(std::move(received));
  auto decoded = serializer.unpack<FirstResponsePayload>(
      std::move(parsed.payload()), false);
  assert(!decoded.hasException() && decoded->metadata == expectedMetadata);
  assert(bytes(*decoded->payload) == expectedEncoded);
  CompactProtocolReader protocol;
  protocol.setInput(decoded->payload.get());
  std::string roundtrip;
  protocol.readBinary(roundtrip);
  assert(roundtrip == body.value);
  auto held = std::move(decoded->payload);
  const auto heldBefore = receiver->counters().rxHeldSlots;
  assert(heldBefore > 0);
  std::thread release([data = std::move(held)]() mutable { data.reset(); });
  release.join();
  for (unsigned i = 0; i < 8; ++i) {
    evb.loopOnce(EVLOOP_NONBLOCK);
  }
  assert(receiver->counters().rxHeldSlots == 0);
  sender->closeNow();
  receiver->closeNow();
}
#endif
} // namespace

int main() {
  currentCase = "generated response";
  testGeneratedResponseFactory();
  currentCase = "scope and lifetime";
  testScopeAndTransportLifetime();
  testMetadataAndBodyBoundaries();
  currentCase = "initial metadata push / frame";
  testFrameAndInitialMetadataPushFactory();
#ifdef TRANSPORT_LAB_HAS_URMA
  for (bool pooled : {false, true}) {
    for (bool preferHuge : {false, true}) {
      currentCase = "actual memory allocation telemetry";
      testMemoryAllocationTelemetry(pooled, preferHuge);
    }
  }
  currentCase = "registered ordinary binary 64KiB";
  testRegisteredOrdinaryBinary(64 * 1024);
  currentCase = "registered ordinary binary 2MiB";
  testRegisteredOrdinaryBinary(2 * 1024 * 1024);
  currentCase = "process pool ordinary binary 64KiB";
  testRegisteredOrdinaryBinary(64 * 1024, true);
  currentCase = "process pool ordinary binary 2MiB";
  testRegisteredOrdinaryBinary(2 * 1024 * 1024, true);
#endif
  std::cout << "response factory tests passed\n";
}
