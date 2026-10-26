// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <memory_resource>
#include <stdexcept>
#include <vector>

#include <folly/io/IOBuf.h>
#include <thrift/transport/urmalab/FreeSlotBitmap.h>

namespace apache::thrift::transport_lab {

// Benchmark-only ordinary-memory TX pool. It does not change TCP receive
// allocation, application string storage, transport semantics, or URMA pools.
class TcpTxBufferPool final
    : public std::enable_shared_from_this<TcpTxBufferPool> {
 public:
  static constexpr size_t kMaxRetainedDataBytes = 512 * 1024 * 1024;
  static constexpr size_t kMetadataBytes = 512;
  struct Snapshot {
    uint64_t acquireCalls{0}, successfulBuffers{0}, returnedSlots{0};
    uint64_t misses{0}, oversizedRequests{0}, metadataFailures{0};
    uint64_t liveSlots{0}, peakLiveSlots{0};
    uint64_t retainedDataBytes{0}, retainedMetadataBytes{0};

    void merge(const Snapshot& other) {
      acquireCalls += other.acquireCalls;
      successfulBuffers += other.successfulBuffers;
      returnedSlots += other.returnedSlots;
      misses += other.misses;
      oversizedRequests += other.oversizedRequests;
      metadataFailures += other.metadataFailures;
      liveSlots += other.liveSlots;
      // Aggregation is a sum of worker peaks, not a simultaneous process peak.
      peakLiveSlots += other.peakLiveSlots;
      retainedDataBytes += other.retainedDataBytes;
      retainedMetadataBytes += other.retainedMetadataBytes;
    }
  };

  static void validate(size_t slots, size_t bytes) {
    if (!slots || !bytes || slots > 65536 ||
        bytes > kMaxRetainedDataBytes / slots) {
      throw std::invalid_argument("invalid bounded TCP TX pool size");
    }
  }

  TcpTxBufferPool(size_t slots, size_t bytes)
      : capacity_(checkedCapacity(slots, bytes)),
        slots_(slots),
        freeSlots_(slots) {
    for (auto& slot : slots_) {
      slot.pool = this;
      slot.payload = std::make_unique<std::byte[]>(capacity_);
      // Establish writable pages before the measurement timeline. Payload is
      // retained until the pool's last lease and factory owner have gone.
      std::memset(slot.payload.get(), 0, capacity_);
      // An optimizer may fold allocation + memset into lazy-zeroed calloc.
      // Explicit stores fault in each Linux base page (at least 4 KiB), also
      // covering a partial final page, without relying on allocator behavior.
      auto* touched = static_cast<volatile std::byte*>(slot.payload.get());
      for (size_t offset = 0; offset < capacity_; offset += 4096) {
        touched[offset] = std::byte{0};
      }
      touched[capacity_ - 1] = std::byte{0};
    }
  }

  folly::IOBufFactory makeFactory() {
    return [owner = shared_from_this()](size_t capacity) {
      return owner->allocate(capacity);
    };
  }

  std::unique_ptr<folly::IOBuf> allocate(size_t capacity) {
    acquireCalls_.fetch_add(1, std::memory_order_relaxed);
    if (capacity > capacity_) {
      oversizedRequests_.fetch_add(1, std::memory_order_relaxed);
      throw std::bad_alloc();
    }
    auto owner = shared_from_this();
    const auto index = freeSlots_.acquire();
    if (index == urmalab::FreeSlotBitmap::npos) {
      misses_.fetch_add(1, std::memory_order_relaxed);
      throw std::bad_alloc();
    }
    auto& slot = slots_[index];
    slot.owner = std::move(owner);
    const auto live = liveSlots_.fetch_add(1, std::memory_order_relaxed) + 1;
    auto peak = peakLiveSlots_.load(std::memory_order_relaxed);
    while (peak < live &&
           !peakLiveSlots_.compare_exchange_weak(
               peak, live, std::memory_order_relaxed)) {
    }
    slot.constructing = true;
    try {
      // PMR stores the IOBuf node and SharedInfo in this slot as well. Never
      // keep a cloned IOBuf in the pool: that would make writers see shared
      // backing storage and could introduce an unshare allocation/copy.
      auto buffer = folly::IOBuf::takeOwnership(
          &slot,
          slot.payload.get(),
          capacity_,
          0,
          0,
          retainPayload,
          &slot,
          false);
      slot.constructing = false;
      successfulBuffers_.fetch_add(1, std::memory_order_relaxed);
      return buffer;
    } catch (...) {
      slot.constructing = false;
      metadataFailures_.fetch_add(1, std::memory_order_relaxed);
      returnSlot(slot);
      throw;
    }
  }

  Snapshot snapshot() const noexcept {
    return {
        acquireCalls_.load(std::memory_order_relaxed),
        successfulBuffers_.load(std::memory_order_relaxed),
        returnedSlots_.load(std::memory_order_relaxed),
        misses_.load(std::memory_order_relaxed),
        oversizedRequests_.load(std::memory_order_relaxed),
        metadataFailures_.load(std::memory_order_relaxed),
        liveSlots_.load(std::memory_order_relaxed),
        peakLiveSlots_.load(std::memory_order_relaxed),
        slots_.size() * capacity_,
        slots_.size() * kMetadataBytes};
  }

 private:
  struct Slot final : std::pmr::memory_resource {
    TcpTxBufferPool* pool{nullptr};
    std::shared_ptr<TcpTxBufferPool> owner;
    std::unique_ptr<std::byte[]> payload;
    bool constructing{false}, allocated{false};
    alignas(std::max_align_t) std::array<std::byte, kMetadataBytes> metadata{};

    void* do_allocate(size_t bytes, size_t alignment) override {
      if (allocated || bytes > metadata.size() ||
          alignment > alignof(std::max_align_t)) {
        throw std::bad_alloc();
      }
      allocated = true;
      return metadata.data();
    }
    void do_deallocate(void* data, size_t, size_t) override {
      if (data != metadata.data() || !allocated) {
        std::terminate();
      }
      allocated = false;
      if (!constructing) {
        pool->returnSlot(*this);
      }
    }
    bool do_is_equal(
        const std::pmr::memory_resource& other) const noexcept override {
      return this == &other;
    }
  };

  static size_t checkedCapacity(size_t slots, size_t bytes) {
    validate(slots, bytes);
    return bytes;
  }
  static void retainPayload(void*, void*) noexcept {
    // Recycle only at PMR node+SharedInfo deallocation. unshare/coalesce can
    // release the data callback before the original IOBuf node is destroyed.
  }
  void returnSlot(Slot& slot) noexcept {
    auto keepAlive = std::move(slot.owner);
    liveSlots_.fetch_sub(1, std::memory_order_relaxed);
    returnedSlots_.fetch_add(1, std::memory_order_relaxed);
    freeSlots_.release(size_t(&slot - slots_.data()));
    // No slot access after publication; another thread may reuse it now.
  }

  const size_t capacity_;
  std::vector<Slot> slots_;
  urmalab::FreeSlotBitmap freeSlots_;
  std::atomic<uint64_t> acquireCalls_{0}, successfulBuffers_{0},
      returnedSlots_{0};
  std::atomic<uint64_t> misses_{0}, oversizedRequests_{0}, metadataFailures_{0};
  std::atomic<uint64_t> liveSlots_{0}, peakLiveSlots_{0};
};

} // namespace apache::thrift::transport_lab
