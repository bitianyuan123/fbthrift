// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "TcpTxBufferPool.h"

#include <cassert>
#include <cstring>
#include <iostream>
#include <limits>
#include <thread>

#include <folly/io/IOBufQueue.h>

using apache::thrift::transport_lab::TcpTxBufferPool;

namespace {
template <typename Exception, typename Callable>
void expectThrow(Callable&& callable) {
  bool thrown = false;
  try {
    callable();
  } catch (const Exception&) {
    thrown = true;
  }
  assert(thrown);
}

void testBounds() {
  for (const auto [slots, bytes] :
       {std::pair<size_t, size_t>{0, 1},
        {1, 0},
        {65537, 1},
        {1, TcpTxBufferPool::kMaxRetainedDataBytes + 1},
        {2, std::numeric_limits<size_t>::max()}}) {
    expectThrow<std::invalid_argument>(
        [&] { TcpTxBufferPool pool(slots, bytes); });
  }
  TcpTxBufferPool::validate(65536, 1);
}

void testUnsharedReuseAndBoundedFailure() {
  auto pool = std::make_shared<TcpTxBufferPool>(1, 4096);
  const uint8_t* address;
  {
    auto buffer = pool->allocate(64);
    assert(!buffer->isSharedOne());
    assert(buffer->length() == 0 && buffer->capacity() == 4096);
    address = buffer->buffer();
    for (size_t i = 0; i < buffer->capacity(); ++i) {
      assert(buffer->buffer()[i] == 0);
    }
    std::memset(buffer->writableData(), 0xA7, 64);
    buffer->append(64);
    expectThrow<std::bad_alloc>([&] { (void)pool->allocate(64); });
    expectThrow<std::bad_alloc>([&] { (void)pool->allocate(4097); });
  }
  {
    auto buffer = pool->allocate(4096);
    assert(buffer->buffer() == address);
    assert(!buffer->isSharedOne() && buffer->length() == 0);
    // Reuse preserves data; serializers own exactly what they append.
    assert(buffer->buffer()[0] == 0xA7);
  }
  const auto counters = pool->snapshot();
  assert(counters.acquireCalls == 4 && counters.successfulBuffers == 2);
  assert(counters.returnedSlots == 2 && counters.liveSlots == 0);
  assert(counters.peakLiveSlots == 1 && counters.misses == 1);
  assert(counters.oversizedRequests == 1 && counters.metadataFailures == 0);
  assert(counters.retainedDataBytes == 4096);
  assert(counters.retainedMetadataBytes == TcpTxBufferPool::kMetadataBytes);
}

void testLastReferenceAndUnshareLifetime() {
  auto pool = std::make_shared<TcpTxBufferPool>(1, 256);
  auto original = pool->allocate(8);
  std::memcpy(original->writableData(), "payload!", 8);
  original->append(8);
  auto clone = original->clone();
  original.reset();
  assert(pool->snapshot().liveSlots == 1);
  expectThrow<std::bad_alloc>([&] { (void)pool->allocate(1); });
  assert(std::memcmp(clone->data(), "payload!", 8) == 0);
  clone.reset();
  assert(pool->snapshot().liveSlots == 0);

  original = pool->allocate(8);
  original->append(8);
  clone = original->clone();
  original->unshare();
  assert(!original->isSharedOne());
  clone.reset();
  // The original PMR node still occupies the slot even though its payload
  // free callback ran. Recycling at that callback would overwrite this node.
  assert(pool->snapshot().liveSlots == 1);
  expectThrow<std::bad_alloc>([&] { (void)pool->allocate(1); });
  original.reset();
  assert(pool->snapshot().liveSlots == 0);
  auto again = pool->allocate(1);
  assert(!again->isSharedOne());
}

void testFactoryAndCrossThreadFinalRelease() {
  auto pool = std::make_shared<TcpTxBufferPool>(1, 4096);
  std::weak_ptr<TcpTxBufferPool> lifetime = pool;
  auto factory = pool->makeFactory();
  pool.reset();
  auto buffer = factory(16);
  buffer->append(16);
  auto clone = buffer->clone();
  factory = nullptr;
  buffer.reset();
  assert(!lifetime.expired());
  std::thread other([clone = std::move(clone)]() mutable { clone.reset(); });
  other.join();
  assert(lifetime.expired());
}

void testConcurrentAcquireAndRelease() {
  constexpr size_t kThreads = 4, kIterations = 10000;
  auto pool = std::make_shared<TcpTxBufferPool>(8, 256);
  std::vector<std::thread> workers;
  for (size_t worker = 0; worker < kThreads; ++worker) {
    workers.emplace_back([&, worker] {
      for (size_t i = 0; i < kIterations; ++i) {
        auto buffer = pool->allocate(64);
        assert(!buffer->isSharedOne());
        const auto pattern = static_cast<uint8_t>(worker + i);
        std::memset(buffer->writableData(), pattern, 64);
        buffer->append(64);
        auto clone = buffer->clone();
        buffer.reset();
        for (size_t n = 0; n < clone->length(); ++n) {
          assert(clone->data()[n] == pattern);
        }
      }
    });
  }
  for (auto& worker : workers) {
    worker.join();
  }
  const auto counters = pool->snapshot();
  assert(counters.acquireCalls == kThreads * kIterations);
  assert(counters.successfulBuffers == counters.acquireCalls);
  assert(counters.returnedSlots == counters.successfulBuffers);
  assert(counters.liveSlots == 0 && counters.peakLiveSlots <= kThreads);
  assert(counters.misses == 0 && counters.metadataFailures == 0);
}

void testQueueSerialization() {
  auto pool = std::make_shared<TcpTxBufferPool>(2, 131072);
  auto factory = pool->makeFactory();
  const std::string payload(65536, 'q');
  for (size_t iteration = 0; iteration < 100; ++iteration) {
    folly::IOBufQueue queue(folly::IOBufQueue::cacheChainLength());
    queue.setIOBufFactory(&factory);
    auto buffer = factory(payload.size() + 128);
    buffer->advance(128);
    queue.append(std::move(buffer));
    queue.append(payload.data(), payload.size());
    auto output = queue.move();
    assert(output->headroom() == 128);
    assert(output->length() == payload.size());
    assert(!output->isSharedOne());
    assert(std::memcmp(output->data(), payload.data(), payload.size()) == 0);
  }
  const auto counters = pool->snapshot();
  assert(counters.acquireCalls == 100 && counters.successfulBuffers == 100);
  assert(counters.returnedSlots == 100 && counters.liveSlots == 0);
}
} // namespace

int main() {
  testBounds();
  testUnsharedReuseAndBoundedFailure();
  testLastReferenceAndUnshareLifetime();
  testFactoryAndCrossThreadFinalRelease();
  testConcurrentAcquireAndRelease();
  testQueueSerialization();
  std::cout << "PASS: 6 TCP TX pool cases (bounds, reuse, clone/unshare, "
               "cross-thread lifetime, concurrency, serialization queue)\n";
}
