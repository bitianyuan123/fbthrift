/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "Core.h"

namespace apache::thrift::urmalab {

// The default UDMA table-mode registration requires a 4 KiB start address.
// This is the MAPT permission granule, not Linux PAGE_SIZE or a hugepage size.
// A future hugepage allocator must separately honor mapping/unmapping rules.
// Keep this gap outside both exported TX and RX ranges; slot strides and
// per-connection window lengths remain unchanged.
constexpr uint64_t kRegistrationAlignment = 4096;
constexpr uint64_t receiveAreaOffset(uint64_t txBytes, TransferMode mode) noexcept {
  return mode == TransferMode::WriteImm
      ? (txBytes + kRegistrationAlignment - 1) & ~(kRegistrationAlignment - 1)
      : txBytes;
}

} // namespace apache::thrift::urmalab
