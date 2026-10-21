/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "Core.h"

namespace apache::thrift::urmalab {

// Cold allocation owner. Registration uses logicalBytes, while allocation,
// budget checks and munmap use mappedBytes. Unknown DMA ownership calls abandon.
class ArenaMemory {
 public:
  ArenaMemory() = default;
  ~ArenaMemory();
  ArenaMemory(ArenaMemory&&) noexcept;
  ArenaMemory& operator=(ArenaMemory&&) noexcept;
  ArenaMemory(const ArenaMemory&) = delete;
  ArenaMemory& operator=(const ArenaMemory&) = delete;
  static ArenaMemory allocate(uint64_t logicalBytes, uint64_t maxBytes,
                              MemoryMode mode, uint64_t hugePageBytes = 0);
  std::byte* data() const noexcept { return base_; }
  MemoryAllocationInfo info() const noexcept { return info_; }
  void abandon() noexcept { base_ = nullptr; }

 private:
  void release() noexcept;
  std::byte* base_{nullptr};
  MemoryAllocationInfo info_;
};

} // namespace apache::thrift::urmalab
