/* SPDX-License-Identifier: Apache-2.0 */
#include "ProcessMemoryPool.h"
#include "MemoryLayout.h"
#include <sys/random.h>
#include <algorithm>
#include <bit>
#include <cassert>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <stdexcept>

namespace apache::thrift::urmalab {
namespace {
PoolConfig checked(PoolConfig c) {
  auto& q = c.connection;
  if (!q.maxParts) q.maxParts = q.txSlots;
  if (!c.txSlots || c.txSlots > 4 * 1024 * 1024 ||
      !c.receiveWindows || c.receiveWindows > 65536 ||
      !q.txSlots || q.txSlots > 65536 || !q.rxSlots || q.rxSlots > 65536 ||
      q.slotBytes < 64 || q.slotBytes > 16 * 1024 * 1024 ||
      !q.sendChunkBytes || q.sendChunkBytes > 16 * 1024 * 1024 ||
      unsigned(q.transferMode) > 2 ||
      unsigned(q.memoryMode) > unsigned(MemoryMode::PreferHugeTlb) ||
      (q.memoryMode == MemoryMode::System && q.hugePageBytes))
    throw std::invalid_argument("invalid process memory pool bounds");
  return c;
}
size_t align64(size_t n) { return (n + 63) & ~size_t(63); }
}

ProcessMemoryPool::Bitmap::Bitmap(uint32_t capacity)
    : capacity_(capacity), free_((capacity + 63) / 64) {
  for (auto& word : free_) word.store(UINT64_MAX);
  if (capacity % 64) free_.back().store((uint64_t{1} << (capacity % 64)) - 1);
}
uint32_t ProcessMemoryPool::Bitmap::acquire() noexcept {
  const auto begin = cursor_.fetch_add(1, std::memory_order_relaxed) % free_.size();
  for (size_t j = 0; j < free_.size(); ++j) {
    size_t i = (begin + j) % free_.size();
    auto available = free_[i].load(std::memory_order_relaxed);
    while (available) {
      auto bit = std::countr_zero(available);
      auto next = available & ~(uint64_t{1} << bit);
      if (free_[i].compare_exchange_weak(
              available, next, std::memory_order_acquire))
        return uint32_t(i * 64 + bit);
    }
  }
  return invalid;
}
void ProcessMemoryPool::Bitmap::release(uint32_t index) noexcept {
  assert(index < capacity_);
  const auto mask = uint64_t{1} << (index % 64);
  const auto previous = free_[index / 64].fetch_or(mask, std::memory_order_release);
  assert(!(previous & mask));
  (void)previous;
}
ProcessMemoryPool::ProcessMemoryPool(PoolConfig c)
    : config_(checked(c)), txFree_(config_.txSlots),
      windowsFree_(config_.receiveWindows) {
  const auto& q = config_.connection;
  txStride_ = align64(size_t(q.slotBytes) + kWireHeader);
  rxStride_ = align64((q.transferMode == TransferMode::Send
      ? std::min(q.slotBytes, q.sendChunkBytes) : q.slotBytes) + kWireHeader);
  rxWindowBytes_ = rxStride_ * q.rxSlots;
  controlWindowBytes_ = kControlBytes * (size_t(q.txSlots) + q.rxSlots);
  const uint64_t tx = uint64_t(txStride_) * config_.txSlots;
  const uint64_t rxOffset = receiveAreaOffset(tx, q.transferMode);
  const uint64_t rx = uint64_t(rxWindowBytes_) * config_.receiveWindows;
  const uint64_t controls = uint64_t(controlWindowBytes_) * config_.receiveWindows;
  if (rxOffset > SIZE_MAX || rx > SIZE_MAX - rxOffset ||
      controls > SIZE_MAX - rxOffset - rx ||
      rxOffset + rx + controls > config_.maxBytes)
    throw std::invalid_argument("process registered memory budget exceeded");
  rxOffset_ = size_t(rxOffset);
  controlOffset_ = size_t(rxOffset + rx);
  bytes_ = size_t(rxOffset + rx + controls);
  ssize_t result;
  do { result = getrandom(&epoch_, sizeof(epoch_), 0); }
  while (result < 0 && errno == EINTR);
  if (result != sizeof(epoch_) || !epoch_)
    throw std::runtime_error("process pool generation failed");
  memory_ = ArenaMemory::allocate(bytes_, config_.maxBytes, q.memoryMode, q.hugePageBytes);
  arena_ = memory_.data();
}
ProcessMemoryPool::~ProcessMemoryPool() {
  // A lost owner with DMA uncertainty is not permission to free its memory.
  if (txUsed_.load() || windowsUsed_.load()) memory_.abandon();
}
MemoryRegion ProcessMemoryPool::region() const {
  return {arena_, bytes_,
      std::const_pointer_cast<ProcessMemoryPool>(shared_from_this()), epoch_,
      0, txStride_ * config_.txSlots, rxOffset_, controlOffset_ - rxOffset_, 0, 0};
}
MemoryRegion ProcessMemoryPool::region(uint32_t window) const {
  if (window >= config_.receiveWindows) throw std::out_of_range("RX window");
  auto view = region();
  view.receiveWindowOffset = size_t(window) * rxWindowBytes_;
  view.receiveWindowBytes = rxWindowBytes_;
  return view;
}
bool ProcessMemoryPool::compatible(const Config& q) const noexcept {
  const auto& c = config_.connection;
  return q.txSlots == c.txSlots && q.rxSlots == c.rxSlots &&
      q.slotBytes == c.slotBytes && q.transferMode == c.transferMode &&
      q.sendChunkBytes == c.sendChunkBytes && q.memoryMode == c.memoryMode &&
      q.hugePageBytes == c.hugePageBytes;
}
void ProcessMemoryPool::updatePeak(std::atomic<uint64_t>& peak, uint64_t value) noexcept {
  auto old = peak.load(std::memory_order_relaxed);
  while (old < value && !peak.compare_exchange_weak(old, value, std::memory_order_relaxed)) {}
}
uint32_t ProcessMemoryPool::acquireTx() noexcept {
  auto id = txFree_.acquire();
  if (id == invalid) ++txMisses_;
  else updatePeak(txPeak_, txUsed_.fetch_add(1) + 1);
  return id;
}
void ProcessMemoryPool::releaseTx(uint32_t id) noexcept {
  --txUsed_;
  txFree_.release(id);
}
uint32_t ProcessMemoryPool::acquireWindow() noexcept {
  auto id = windowsFree_.acquire();
  if (id == invalid) ++windowMisses_;
  else updatePeak(windowsPeak_, windowsUsed_.fetch_add(1) + 1);
  return id;
}
void ProcessMemoryPool::releaseWindow(uint32_t id) noexcept {
  --windowsUsed_;
  windowsFree_.release(id);
}
void ProcessMemoryPool::quarantineTx(uint32_t) noexcept { ++quarantinedTx_; }
void ProcessMemoryPool::unquarantineTx(uint32_t) noexcept { --quarantinedTx_; }
void ProcessMemoryPool::quarantineWindow(uint32_t) noexcept { ++quarantinedWindows_; }
void ProcessMemoryPool::unquarantineWindow(uint32_t) noexcept { --quarantinedWindows_; }
std::byte* ProcessMemoryPool::txSlot(uint32_t slot) const noexcept {
  assert(slot < config_.txSlots);
  return arena_ + slot * txStride_;
}
std::byte* ProcessMemoryPool::rxSlot(uint32_t window, uint32_t slot) const noexcept {
  assert(window < config_.receiveWindows && slot < config_.connection.rxSlots);
  return arena_ + rxOffset_ + size_t(window) * rxWindowBytes_ + slot * rxStride_;
}
std::byte* ProcessMemoryPool::control(uint32_t window, uint32_t slot, bool receive) const noexcept {
  return arena_ + controlOffset_ + size_t(window) * controlWindowBytes_ +
      kControlBytes * (slot + (receive ? config_.connection.txSlots : 0));
}
ProcessMemoryPool::Snapshot ProcessMemoryPool::snapshotStats() const noexcept {
  return {bytes_, config_.txSlots, txUsed_.load(), txPeak_.load(), txMisses_.load(),
      config_.receiveWindows, windowsUsed_.load(), windowsPeak_.load(),
      windowMisses_.load(), quarantinedTx_.load(), quarantinedWindows_.load()};
}
} // namespace apache::thrift::urmalab
