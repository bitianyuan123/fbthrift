/* SPDX-License-Identifier: Apache-2.0 */
#include "ArenaMemory.h"
#include "MemoryLayout.h"

#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>
#include <atomic>
#include <bit>
#include <cerrno>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <string_view>
#include <system_error>
#include <utility>

namespace apache::thrift::urmalab {
namespace {
struct HugePageSizeUnavailable : std::runtime_error {
  explicit HugePageSizeUnavailable(int error)
      : std::runtime_error("URMA default hugetlb page size unavailable: errno=" +
                           std::to_string(error)), error(error) {}
  int error;
};
bool validHugePageSize(uint64_t bytes) noexcept {
  return bytes >= kRegistrationAlignment && bytes <= (uint64_t{1} << 62) &&
      std::has_single_bit(bytes);
}
uint64_t defaultHugePageBytes() {
  struct File {
    int fd;
    ~File() { if (fd >= 0) ::close(fd); }
  } file{::open("/proc/meminfo", O_RDONLY | O_CLOEXEC)};
  if (file.fd < 0) throw HugePageSizeUnavailable(errno);
  std::string contents;
  char buffer[4096];
  for (;;) {
    const auto bytes = ::read(file.fd, buffer, sizeof(buffer));
    if (bytes < 0) {
      if (errno == EINTR) continue;
      throw HugePageSizeUnavailable(errno);
    }
    if (!bytes) break;
    contents.append(buffer, size_t(bytes));
  }
  constexpr std::string_view key = "Hugepagesize:";
  size_t begin = 0;
  while (begin < contents.size()) {
    auto end = contents.find('\n', begin);
    if (end == std::string::npos) end = contents.size();
    std::string_view line(contents.data() + begin, end - begin);
    if (line.starts_with(key)) {
      line.remove_prefix(key.size());
      const auto value = line.find_first_not_of(" \t");
      if (value == std::string_view::npos) break;
      line.remove_prefix(value);
      uint64_t kib = 0;
      const auto parsed = std::from_chars(line.data(), line.data() + line.size(), kib);
      if (parsed.ec != std::errc{}) break;
      line.remove_prefix(size_t(parsed.ptr - line.data()));
      const auto unit = line.find_first_not_of(" \t");
      if (unit == std::string_view::npos) break;
      line.remove_prefix(unit);
      if (line != "kB" || kib > UINT64_MAX / 1024 ||
          !validHugePageSize(kib * 1024)) break;
      return kib * 1024;
    }
    begin = end + 1;
  }
  throw HugePageSizeUnavailable(ENODATA);
}
std::string allocationDetails(const MemoryAllocationInfo& info, uint64_t budget) {
  return " logical_bytes=" + std::to_string(info.logicalBytes) +
      " mapped_bytes=" + std::to_string(info.mappedBytes) +
      " huge_page_bytes=" + std::to_string(info.hugePageBytes) +
      " budget_bytes=" + std::to_string(budget);
}
bool canFallback(int error) noexcept {
  return error == ENOMEM || error == EPERM || error == EACCES ||
      error == EINVAL || error == ENOSYS || error == EOPNOTSUPP ||
      error == ENOSPC || error == ENODEV || error == EAGAIN ||
      error == ENFILE || error == EMFILE;
}
void reportFallback(const MemoryAllocationInfo& info, uint64_t attemptedPageBytes,
                    uint64_t attemptedMappedBytes) noexcept {
  static std::atomic<uint64_t> count{0};
  const auto ordinal = count.fetch_add(1, std::memory_order_relaxed);
  if (ordinal < 8) {
    std::fprintf(stderr,
        "URMA hugetlb allocation fallback: reason=%s errno=%d logical_bytes=%llu "
        "mapped_bytes=%llu requested_huge_page_bytes=%llu attempted_huge_page_bytes=%llu "
        "attempted_mapped_bytes=%llu actual_mode=system\n",
        info.fallbackReason, info.fallbackErrno,
        static_cast<unsigned long long>(info.logicalBytes),
        static_cast<unsigned long long>(info.mappedBytes),
        static_cast<unsigned long long>(info.requestedHugePageBytes),
        static_cast<unsigned long long>(attemptedPageBytes),
        static_cast<unsigned long long>(attemptedMappedBytes));
  } else if (ordinal == 8) {
    std::fprintf(stderr,
        "URMA further hugetlb fallback warnings suppressed; inspect allocation summaries\n");
  }
}
} // namespace

ArenaMemory ArenaMemory::allocate(uint64_t logicalBytes, uint64_t maxBytes,
                                 MemoryMode mode, uint64_t hugePageBytes) {
  if (unsigned(mode) > unsigned(MemoryMode::PreferHugeTlb) ||
      (mode == MemoryMode::System && hugePageBytes) ||
      (hugePageBytes && !validHugePageSize(hugePageBytes)))
    throw std::invalid_argument("invalid URMA arena memory mode or huge page size");
  if (!logicalBytes || logicalBytes > SIZE_MAX)
    throw std::invalid_argument("invalid URMA arena logical size");
  ArenaMemory result;
  result.info_ = {MemoryMode::System, logicalBytes, logicalBytes, 0,
                  mode, hugePageBytes, 0, nullptr};
  if (logicalBytes > maxBytes)
    throw std::length_error("URMA arena exceeds configured memory budget:" +
                            allocationDetails(result.info_, maxBytes));
  const auto allocateSystem = [&] {
    void* base = nullptr;
    const int error = ::posix_memalign(&base, kRegistrationAlignment, size_t(logicalBytes));
    if (error)
      throw std::system_error(error, std::generic_category(),
          "URMA system arena allocation failed:" + allocationDetails(result.info_, maxBytes));
    result.base_ = static_cast<std::byte*>(base);
    std::memset(result.base_, 0, size_t(logicalBytes));
  };
  const auto fallback = [&](const char* reason, int error) {
    const uint64_t attemptedPageBytes = result.info_.hugePageBytes;
    const uint64_t attemptedMappedBytes = result.info_.mode == MemoryMode::HugeTlb
        ? result.info_.mappedBytes : 0;
    result.info_.mode = MemoryMode::System;
    result.info_.mappedBytes = logicalBytes;
    result.info_.hugePageBytes = 0;
    result.info_.fallbackReason = reason;
    result.info_.fallbackErrno = error;
    allocateSystem();
    reportFallback(result.info_, attemptedPageBytes, attemptedMappedBytes);
  };
  if (mode == MemoryMode::System) {
    allocateSystem();
    return result;
  }
  uint64_t pageBytes = hugePageBytes;
  if (!pageBytes) {
    try { pageBytes = defaultHugePageBytes(); }
    catch (const HugePageSizeUnavailable& error) {
      if (mode != MemoryMode::PreferHugeTlb) throw;
      fallback("huge_page_size_unavailable", error.error);
      return result;
    }
  }
  if (logicalBytes > UINT64_MAX - (pageBytes - 1))
    throw std::overflow_error("URMA hugetlb mapping length overflow");
  const uint64_t mappedBytes = (logicalBytes + pageBytes - 1) & ~(pageBytes - 1);
  if (mappedBytes > SIZE_MAX)
    throw std::overflow_error("URMA hugetlb mapping exceeds addressable size");
  result.info_.mode = MemoryMode::HugeTlb;
  result.info_.mappedBytes = mappedBytes;
  result.info_.hugePageBytes = pageBytes;
  if (mappedBytes > maxBytes) {
    if (mode != MemoryMode::PreferHugeTlb)
      throw std::length_error("URMA hugetlb mapping exceeds configured memory budget:" +
                              allocationDetails(result.info_, maxBytes));
    fallback("huge_mapping_exceeds_budget", 0);
    return result;
  }
  const auto pageLog2 = unsigned(std::countr_zero(pageBytes));
  const int flags = MAP_PRIVATE | MAP_ANONYMOUS | MAP_HUGETLB |
      int(pageLog2 << MAP_HUGE_SHIFT);
  void* base = ::mmap(nullptr, size_t(mappedBytes), PROT_READ | PROT_WRITE, flags, -1, 0);
  if (base == MAP_FAILED) {
    const int error = errno;
    if (mode == MemoryMode::PreferHugeTlb && canFallback(error)) {
      fallback("hugetlb_mmap_failed", error);
      return result;
    }
    throw std::system_error(error, std::generic_category(),
        "URMA hugetlb mmap failed:" + allocationDetails(result.info_, maxBytes));
  }
  result.base_ = static_cast<std::byte*>(base);
  // A successful reservation can still fail at first touch (for example,
  // hugetlb cgroup/NUMA limits). Populate via an errno-reporting cold syscall
  // so PreferHugeTlb can recover before any ordinary access could SIGBUS.
#ifdef MADV_POPULATE_WRITE
  const int populate = ::madvise(base, size_t(mappedBytes), MADV_POPULATE_WRITE);
  const int populateError = populate ? errno : 0;
#else
  const int populateError = EOPNOTSUPP;
#endif
  if (populateError) {
    if (::munmap(base, size_t(mappedBytes))) {
      const int cleanupError = errno;
      // Keep RAII ownership for one final cleanup attempt; never allocate a
      // fallback while a failed mapping could still consume the budget.
      throw std::system_error(cleanupError, std::generic_category(),
          "URMA hugetlb prefault cleanup munmap failed: prefault_errno=" +
          std::to_string(populateError) + allocationDetails(result.info_, maxBytes));
    }
    result.base_ = nullptr;
    // MADV_POPULATE_WRITE reports a failed page fault as EFAULT instead of
    // delivering SIGBUS, unlike an unexpected EFAULT from mmap itself.
    if (mode == MemoryMode::PreferHugeTlb &&
        (canFallback(populateError) || populateError == EFAULT)) {
      fallback("hugetlb_prefault_failed", populateError);
      return result;
    }
    throw std::system_error(populateError, std::generic_category(),
        "URMA hugetlb prefault failed:" + allocationDetails(result.info_, maxBytes));
  }
  std::memset(result.base_, 0, size_t(logicalBytes));
  return result;
}
ArenaMemory::~ArenaMemory() { release(); }
ArenaMemory::ArenaMemory(ArenaMemory&& other) noexcept {
  *this = std::move(other);
}
ArenaMemory& ArenaMemory::operator=(ArenaMemory&& other) noexcept {
  if (this != &other) {
    release();
    base_ = std::exchange(other.base_, nullptr);
    info_ = other.info_;
  }
  return *this;
}
void ArenaMemory::release() noexcept {
  if (!base_) return;
  if (info_.mode == MemoryMode::HugeTlb)
    (void)::munmap(base_, size_t(info_.mappedBytes));
  else
    std::free(base_);
  base_ = nullptr;
}

} // namespace apache::thrift::urmalab
