/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "Core.h"
#include "ArenaMemory.h"

namespace apache::thrift::urmalab {

struct PoolConfig {
  Config connection;
  uint32_t txSlots{256};
  uint32_t receiveWindows{64};
  uint64_t maxBytes{uint64_t{1} << 30};
};

// One application/device/NUMA policy domain. Create and prefault before serve.
// TX capacity is shared by active requests; txSlots in Config is a per-connection
// quota, not a private payload reservation. RX windows guarantee posted credit.
class ProcessMemoryPool final
    : public std::enable_shared_from_this<ProcessMemoryPool> {
 public:
  static constexpr uint32_t invalid = UINT32_MAX;
  struct Snapshot {
    uint64_t capacityBytes{}, txCapacity{}, txInUse{}, txHighWater{},
        txAcquireMisses{}, receiveWindowCapacity{}, receiveWindowsInUse{},
        receiveWindowsHighWater{}, receiveWindowMisses{}, quarantinedTxSlots{},
        quarantinedReceiveWindows{};
  };
  explicit ProcessMemoryPool(PoolConfig);
  ~ProcessMemoryPool();
  ProcessMemoryPool(const ProcessMemoryPool&) = delete;
  ProcessMemoryPool& operator=(const ProcessMemoryPool&) = delete;
  const Config& connectionConfig() const noexcept { return config_.connection; }
  MemoryRegion region() const;
  MemoryRegion region(uint32_t window) const;
  Snapshot snapshotStats() const noexcept;
  MemoryAllocationInfo memoryInfo() const noexcept { return memory_.info(); }
  bool compatible(const Config&) const noexcept;
  uint32_t acquireTx() noexcept;
  void releaseTx(uint32_t) noexcept;
  uint32_t acquireWindow() noexcept;
  void releaseWindow(uint32_t) noexcept;
  void quarantineTx(uint32_t) noexcept;
  void unquarantineTx(uint32_t) noexcept;
  void quarantineWindow(uint32_t) noexcept;
  void unquarantineWindow(uint32_t) noexcept;
  std::byte* txSlot(uint32_t) const noexcept;
  std::byte* rxSlot(uint32_t window, uint32_t slot) const noexcept;
  std::byte* control(uint32_t window, uint32_t slot, bool receive) const noexcept;
  size_t txStride() const noexcept { return txStride_; }
  size_t rxStride() const noexcept { return rxStride_; }
  size_t windowReservedBytes() const noexcept {
    return rxWindowBytes_ + controlWindowBytes_;
  }

 private:
  class Bitmap {
   public:
    explicit Bitmap(uint32_t capacity);
    uint32_t acquire() noexcept;
    void release(uint32_t) noexcept;
   private:
    uint32_t capacity_;
    std::vector<std::atomic<uint64_t>> free_;
    std::atomic<uint64_t> cursor_{0};
  };
  static void updatePeak(std::atomic<uint64_t>&, uint64_t) noexcept;
  PoolConfig config_;
  size_t bytes_{0}, txStride_{0}, rxStride_{0}, rxOffset_{0},
      controlOffset_{0}, rxWindowBytes_{0}, controlWindowBytes_{0};
  std::byte* arena_{nullptr};
  ArenaMemory memory_;
  uint64_t epoch_{0};
  Bitmap txFree_, windowsFree_;
  std::atomic<uint64_t> txUsed_{0}, txPeak_{0}, txMisses_{0},
      windowsUsed_{0}, windowsPeak_{0}, windowMisses_{0},
      quarantinedTx_{0}, quarantinedWindows_{0};
};
} // namespace apache::thrift::urmalab
