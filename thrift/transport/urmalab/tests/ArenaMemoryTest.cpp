/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/ArenaMemory.h>
#include <urmalab/ProcessMemoryPool.h>
#include "FakeProvider.h"

#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>
#include <array>
#include <cerrno>
#include <cstdarg>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <system_error>

using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
#define REQUIRE(x) do { if (!(x)) { \
  std::cerr << "arena test failed: " #x " line " << __LINE__ << '\n'; std::abort(); \
} } while (false)

namespace {
constexpr uint64_t kHuge = 2 * 1024 * 1024;
struct Mapping { void* base{nullptr}; size_t bytes{0}; };
std::array<Mapping, 16> mappings;
bool mockHuge{true};
int mapError{0}, defaultError{0}, lastFlags{0}, populateError{0}, unmapErrorOnce{0};
bool requireUnmappedBeforeSystem{false};
const char* defaultContents{nullptr};
size_t mapCalls{0}, unmapCalls{0}, lastLength{0}, populateCalls{0};
void reset() {
  for (const auto& map : mappings) REQUIRE(!map.base);
  mockHuge = true;
  mapError = defaultError = lastFlags = 0;
  populateError = unmapErrorOnce = 0;
  requireUnmappedBeforeSystem = false;
  defaultContents = nullptr;
  mapCalls = unmapCalls = lastLength = 0;
  populateCalls = 0;
}
template<class Exception, class Function>
void rejects(Function function) {
  bool failed = false;
  try { function(); }
  catch (const Exception&) { failed = true; }
  REQUIRE(failed);
}
}
extern "C" {
void* __real_mmap(void*, size_t, int, int, int, off_t);
int __real_munmap(void*, size_t);
int __real_madvise(void*, size_t, int);
int __real_posix_memalign(void**, size_t, size_t);
int __real_open(const char*, int, ...);
void* __wrap_mmap(void* address, size_t bytes, int protection, int flags, int fd, off_t offset) {
  if (!mockHuge || !(flags & MAP_HUGETLB))
    return __real_mmap(address, bytes, protection, flags, fd, offset);
  ++mapCalls;
  lastLength = bytes;
  lastFlags = flags;
  REQUIRE(address == nullptr && fd == -1 && offset == 0);
  REQUIRE(protection == (PROT_READ | PROT_WRITE));
  REQUIRE((flags & (MAP_PRIVATE | MAP_ANONYMOUS)) == (MAP_PRIVATE | MAP_ANONYMOUS));
  if (mapError) { errno = mapError; return MAP_FAILED; }
  const unsigned shift = (uint32_t(flags) >> MAP_HUGE_SHIFT) & MAP_HUGE_MASK;
  REQUIRE(shift >= 12 && shift < 30);
  void* memory = nullptr;
  REQUIRE(__real_posix_memalign(&memory, size_t{1} << shift, bytes) == 0);
  std::memset(memory, 0xcc, bytes);
  for (auto& map : mappings) if (!map.base) {
    map = {memory, bytes};
    return memory;
  }
  std::abort();
}
int __wrap_munmap(void* memory, size_t bytes) {
  for (auto& map : mappings) if (map.base == memory) {
    REQUIRE(bytes == map.bytes);
    if (unmapErrorOnce) {
      errno = unmapErrorOnce;
      unmapErrorOnce = 0;
      return -1;
    }
    ++unmapCalls;
    std::free(memory);
    map = {};
    return 0;
  }
  return __real_munmap(memory, bytes);
}
int __wrap_madvise(void* memory, size_t bytes, int advice) {
#ifdef MADV_POPULATE_WRITE
  for (const auto& map : mappings) if (map.base == memory) {
    REQUIRE(bytes == map.bytes && advice == MADV_POPULATE_WRITE);
    ++populateCalls;
    if (populateError) { errno = populateError; return -1; }
    return 0;
  }
#endif
  return __real_madvise(memory, bytes, advice);
}
int __wrap_posix_memalign(void** memory, size_t alignment, size_t bytes) {
  if (requireUnmappedBeforeSystem)
    for (const auto& map : mappings) REQUIRE(!map.base);
  return __real_posix_memalign(memory, alignment, bytes);
}
int __wrap_open(const char* path, int flags, ...) {
  if (std::strcmp(path, "/proc/meminfo") == 0) {
    if (defaultError) { errno = defaultError; return -1; }
    if (defaultContents) {
      int descriptor = ::memfd_create("urmalab-meminfo-test", MFD_CLOEXEC);
      REQUIRE(descriptor >= 0);
      const auto size = std::strlen(defaultContents);
      REQUIRE(::write(descriptor, defaultContents, size) == ssize_t(size));
      REQUIRE(::lseek(descriptor, 0, SEEK_SET) == 0);
      return descriptor;
    }
  }
  mode_t mode = 0;
  if (flags & O_CREAT) {
    va_list args;
    va_start(args, flags);
    mode = va_arg(args, mode_t);
    va_end(args);
  }
  return __real_open(path, flags, mode);
}
} // extern "C"

namespace {
void systemAllocation() {
  reset();
  auto memory = ArenaMemory::allocate(4097, 4097, MemoryMode::System);
  REQUIRE(reinterpret_cast<uintptr_t>(memory.data()) % 4096 == 0);
  REQUIRE(memory.data()[0] == std::byte{0} && memory.data()[4096] == std::byte{0});
  auto info = memory.info();
  REQUIRE(info.mode == MemoryMode::System && info.requestedMode == MemoryMode::System);
  REQUIRE(info.logicalBytes == 4097 && info.mappedBytes == 4097 && info.hugePageBytes == 0);
  REQUIRE(!info.fallbackReason && !info.fallbackErrno && mapCalls == 0);
}
void hugeRoundingAndLifetime() {
  reset();
  {
    auto first = ArenaMemory::allocate(kHuge + 1, 2 * kHuge, MemoryMode::HugeTlb, kHuge);
    const auto info = first.info();
    REQUIRE(info.mode == MemoryMode::HugeTlb && info.logicalBytes == kHuge + 1);
    REQUIRE(info.mappedBytes == 2 * kHuge && info.hugePageBytes == kHuge);
    REQUIRE(lastLength == 2 * kHuge && ((uint32_t(lastFlags) >> MAP_HUGE_SHIFT) & MAP_HUGE_MASK) == 21);
    REQUIRE(populateCalls == 1);
    REQUIRE(first.data()[kHuge] == std::byte{0});
    auto* base = first.data();
    ArenaMemory moved(std::move(first));
    REQUIRE(!first.data() && moved.data() == base);
    auto second = ArenaMemory::allocate(1, kHuge, MemoryMode::HugeTlb, kHuge);
    second = std::move(moved);
    REQUIRE(unmapCalls == 1 && !moved.data() && second.data() == base);
    REQUIRE(second.info().mappedBytes == 2 * kHuge);
  }
  REQUIRE(mapCalls == 2 && unmapCalls == 2);
  {
    auto memory = ArenaMemory::allocate(1, kHuge, MemoryMode::HugeTlb, kHuge);
    auto* base = memory.data();
    memory.abandon();
    REQUIRE(!memory.data() && memory.info().mappedBytes == kHuge);
    REQUIRE(unmapCalls == 2);
    REQUIRE(__wrap_munmap(base, kHuge) == 0); // Test-only proof: no DMA exists.
  }
  REQUIRE(unmapCalls == 3);
}
void budgetsAndInvalidConfiguration() {
  reset();
  rejects<std::length_error>([] { ArenaMemory::allocate(4097, 4097, MemoryMode::HugeTlb, kHuge); });
  REQUIRE(mapCalls == 0);
  auto fallback = ArenaMemory::allocate(4097, 4097, MemoryMode::PreferHugeTlb, kHuge);
  REQUIRE(fallback.info().mode == MemoryMode::System && fallback.info().mappedBytes == 4097);
  REQUIRE(std::strcmp(fallback.info().fallbackReason, "huge_mapping_exceeds_budget") == 0);
  REQUIRE(mapCalls == 0);
  rejects<std::length_error>([] { ArenaMemory::allocate(4097, 4096, MemoryMode::PreferHugeTlb, kHuge); });
  for (auto mode : {MemoryMode::HugeTlb, MemoryMode::PreferHugeTlb}) {
    rejects<std::invalid_argument>([&] { ArenaMemory::allocate(1, kHuge, mode, 3 * 4096); });
    rejects<std::invalid_argument>([&] { ArenaMemory::allocate(1, UINT64_MAX, mode, uint64_t{1} << 63); });
    if (SIZE_MAX == UINT64_MAX)
      rejects<std::overflow_error>([&] { ArenaMemory::allocate(UINT64_MAX - 4, UINT64_MAX, mode, kHuge); });
  }
  rejects<std::invalid_argument>([] { ArenaMemory::allocate(1, kHuge, MemoryMode::System, kHuge); });
  REQUIRE(mapCalls == 0);
}
void defaultSizeAndFailures() {
  reset();
  defaultContents = "MemTotal: 102400 kB\nHugepagesize:       2048 kB\n";
  {
    auto memory = ArenaMemory::allocate(4097, kHuge, MemoryMode::HugeTlb);
    REQUIRE(memory.info().hugePageBytes == kHuge && memory.info().requestedHugePageBytes == 0);
  }
  REQUIRE(mapCalls == 1 && unmapCalls == 1);
  mapError = ENOMEM;
  {
    auto memory = ArenaMemory::allocate(4097, kHuge, MemoryMode::PreferHugeTlb);
    REQUIRE(memory.info().requestedHugePageBytes == 0 && memory.info().hugePageBytes == 0);
    REQUIRE(memory.info().mode == MemoryMode::System && memory.info().fallbackErrno == ENOMEM);
    REQUIRE(std::strcmp(memory.info().fallbackReason, "hugetlb_mmap_failed") == 0);
    REQUIRE(lastLength == kHuge);
  }
  mapError = 0;
  defaultError = ENOENT;
  rejects<std::runtime_error>([] { ArenaMemory::allocate(1, kHuge, MemoryMode::HugeTlb); });
  auto fallback = ArenaMemory::allocate(1, kHuge, MemoryMode::PreferHugeTlb);
  REQUIRE(fallback.info().fallbackErrno == ENOENT && fallback.info().hugePageBytes == 0);
  REQUIRE(std::strcmp(fallback.info().fallbackReason, "huge_page_size_unavailable") == 0);
  defaultError = 0;
  defaultContents = "Hugepagesize: 3 kB\n";
  auto malformed = ArenaMemory::allocate(1, kHuge, MemoryMode::PreferHugeTlb);
  REQUIRE(malformed.info().fallbackErrno == ENODATA);
  REQUIRE(mapCalls == 2);
}
void mmapFailuresAreExplicit() {
  for (int error : {ENOMEM, EPERM, EINVAL, EOPNOTSUPP}) {
    reset();
    mapError = error;
    bool failed = false;
    try { ArenaMemory::allocate(4097, kHuge, MemoryMode::HugeTlb, kHuge); }
    catch (const std::system_error& exception) {
      failed = true;
      REQUIRE(exception.code().value() == error);
      REQUIRE(std::string(exception.what()).find("mapped_bytes=2097152") != std::string::npos);
    }
    REQUIRE(failed && mapCalls == 1 && unmapCalls == 0);
    auto memory = ArenaMemory::allocate(4097, kHuge, MemoryMode::PreferHugeTlb, kHuge);
    auto info = memory.info();
    REQUIRE(info.mode == MemoryMode::System && info.requestedMode == MemoryMode::PreferHugeTlb);
    REQUIRE(info.requestedHugePageBytes == kHuge && info.hugePageBytes == 0);
    REQUIRE(info.fallbackErrno == error && std::strcmp(info.fallbackReason, "hugetlb_mmap_failed") == 0);
    REQUIRE(mapCalls == 2 && unmapCalls == 0);
  }
  reset();
  mapError = EFAULT; // Unexpected programmer/argument failure is not hidden.
  rejects<std::system_error>([] { ArenaMemory::allocate(1, kHuge, MemoryMode::PreferHugeTlb, kHuge); });
}
void prefaultFailuresAreRecoverable() {
  for (int error : {ENOMEM, EFAULT, EINVAL, EOPNOTSUPP}) {
    for (auto mode : {MemoryMode::HugeTlb, MemoryMode::PreferHugeTlb}) {
      reset();
      populateError = error;
      requireUnmappedBeforeSystem = true;
      if (mode == MemoryMode::HugeTlb) {
        bool failed = false;
        try { ArenaMemory::allocate(kHuge + 1, 2 * kHuge, mode, kHuge); }
        catch (const std::system_error& exception) {
          failed = true;
          REQUIRE(exception.code().value() == error);
          REQUIRE(std::string(exception.what()).find("hugetlb prefault failed") != std::string::npos);
        }
        REQUIRE(failed);
      } else {
        auto memory = ArenaMemory::allocate(kHuge + 1, 2 * kHuge, mode, kHuge);
        REQUIRE(memory.info().mode == MemoryMode::System && memory.info().mappedBytes == kHuge + 1);
        REQUIRE(memory.info().fallbackErrno == error);
        REQUIRE(std::strcmp(memory.info().fallbackReason, "hugetlb_prefault_failed") == 0);
      }
      REQUIRE(mapCalls == 1 && populateCalls == 1 && unmapCalls == 1);
    }
  }
  reset();
  populateError = ENOMEM;
  unmapErrorOnce = EINVAL;
  bool failed = false;
  try { ArenaMemory::allocate(1, kHuge, MemoryMode::PreferHugeTlb, kHuge); }
  catch (const std::system_error& exception) {
    failed = true;
    REQUIRE(exception.code().value() == EINVAL);
    REQUIRE(std::string(exception.what()).find("cleanup munmap failed") != std::string::npos);
  }
  REQUIRE(failed && mapCalls == 1 && unmapCalls == 1); // RAII retries cleanup; no fallback.
}
struct Probe { void* base{nullptr}; size_t bytes{0}; bool retire{true}; };
class ProbeProvider final : public Provider {
 public:
  explicit ProbeProvider(Probe& probe) : probe_(probe) {}
  bool prepare(void* base, size_t bytes, const Config&) override {
    probe_.base = base; probe_.bytes = bytes; return true;
  }
  Endpoint endpoint() const override { return {}; }
  bool connect(const Endpoint&) override { return false; }
  PostResult send(uint64_t, const Span*, size_t) noexcept override { return PostResult::Unposted; }
  PostResult receive(uint64_t, void*, size_t) noexcept override { return PostResult::Unposted; }
  int poll(Completion*, size_t) noexcept override { return 0; }
  bool arm() noexcept override { return false; }
  bool consumeEvents() noexcept override { return false; }
  int eventFd() const noexcept override { return -1; }
  bool retire() noexcept override { return probe_.retire; }
  const char* name() const noexcept override { return "memory-lifetime-probe"; }
 private:
  Probe& probe_;
};
void coreLogicalRegistrationAndQuarantine() {
  reset();
  Config config{32, 32, 262144, 4};
  config.transferMode = TransferMode::WriteImm;
  config.memoryMode = MemoryMode::HugeTlb;
  config.hugePageBytes = kHuge;
  config.maxArenaBytes = 18 * 1024 * 1024;
  Probe probe;
  {
    Core core(config, std::make_unique<ProbeProvider>(probe));
    REQUIRE(core.state() == State::Prepared);
    REQUIRE(probe.bytes == 16787456 && core.memoryInfo().logicalBytes == probe.bytes);
    REQUIRE(core.memoryInfo().mappedBytes == config.maxArenaBytes);
    REQUIRE(core.reservedBytes() == probe.bytes);
    core.close(); REQUIRE(core.retire());
    REQUIRE(core.memoryInfo().mappedBytes == config.maxArenaBytes);
  }
  REQUIRE(unmapCalls == 1);
  config.maxArenaBytes--;
  rejects<std::length_error>([&] { Core core(config, std::make_unique<ProbeProvider>(probe)); });
  REQUIRE(mapCalls == 1);
  config.memoryMode = MemoryMode::PreferHugeTlb;
  {
    Core core(config, std::make_unique<ProbeProvider>(probe));
    REQUIRE(core.memoryInfo().mode == MemoryMode::System);
    REQUIRE(core.memoryInfo().mappedBytes == probe.bytes && probe.bytes == 16787456);
    REQUIRE(std::strcmp(core.memoryInfo().fallbackReason, "huge_mapping_exceeds_budget") == 0);
    core.close(); REQUIRE(core.retire());
  }
  REQUIRE(mapCalls == 1 && unmapCalls == 1);
  config.memoryMode = MemoryMode::HugeTlb;
  config.maxArenaBytes++;
  probe.retire = false;
  auto provider = std::make_unique<ProbeProvider>(probe);
  auto* raw = provider.get();
  {
    Core core(config, std::move(provider));
    core.close(); REQUIRE(!core.retire());
  }
  REQUIRE(mapCalls == 2 && unmapCalls == 1);
  // The real quarantine intentionally survives process lifetime. This test
  // provider cannot perform DMA, so only the test may reclaim its abandoned map.
  delete raw;
  REQUIRE(__wrap_munmap(probe.base, size_t(config.maxArenaBytes)) == 0);
}
void pooledBudgetAndQuarantine() {
  reset();
  Config config{4, 4, 128, 4};
  config.transferMode = TransferMode::WriteImm;
  config.memoryMode = MemoryMode::HugeTlb;
  config.hugePageBytes = kHuge;
  rejects<std::length_error>([&] {
    ProcessMemoryPool pool(PoolConfig{config, 5, 2, kHuge - 1});
  });
  config.memoryMode = MemoryMode::PreferHugeTlb;
  {
    ProcessMemoryPool pool(PoolConfig{config, 5, 2, 6656});
    REQUIRE(pool.memoryInfo().mappedBytes == 6656 && pool.memoryInfo().logicalBytes == 6656);
    REQUIRE(pool.memoryInfo().mode == MemoryMode::System);
    REQUIRE(std::strcmp(pool.memoryInfo().fallbackReason, "huge_mapping_exceeds_budget") == 0);
  }
  rejects<std::invalid_argument>([&] {
    ProcessMemoryPool pool(PoolConfig{config, 5, 2, 6655});
  });
  REQUIRE(mapCalls == 0);
  config.memoryMode = MemoryMode::HugeTlb;
  for (bool window : {false, true}) {
    auto pool = std::make_shared<ProcessMemoryPool>(PoolConfig{config, 5, 2, kHuge});
    auto* base = pool->txSlot(0);
    const auto id = window ? pool->acquireWindow() : pool->acquireTx();
    REQUIRE(id != ProcessMemoryPool::invalid);
    const auto previousUnmaps = unmapCalls;
    pool.reset();
    REQUIRE(unmapCalls == previousUnmaps);
    REQUIRE(__wrap_munmap(base, kHuge) == 0); // No real provider/DMA in this test.
  }
  REQUIRE(mapCalls == 2 && unmapCalls == 2);
}
void pooledTwoWindowsAndLeaseLifetime() {
  for (auto transfer : {TransferMode::WriteImm, TransferMode::Read}) {
    for (auto mode : {MemoryMode::HugeTlb, MemoryMode::PreferHugeTlb}) {
      reset();
      if (mode == MemoryMode::PreferHugeTlb) mapError = ENOMEM;
      Config config{4, 4, 128, 4};
      config.transferMode = transfer;
      config.memoryMode = mode;
      config.hugePageBytes = kHuge;
      auto pool = std::make_shared<ProcessMemoryPool>(PoolConfig{config, 5, 2, kHuge});
      const auto logicalBytes = transfer == TransferMode::WriteImm ? 6656 : 3520;
      REQUIRE(pool->memoryInfo().logicalBytes == uint64_t(logicalBytes));
      REQUIRE(pool->snapshotStats().capacityBytes == uint64_t(logicalBytes));
      REQUIRE(pool->memoryInfo().mappedBytes == (mode == MemoryMode::HugeTlb ? kHuge : logicalBytes));
      REQUIRE(pool->region().txBytes == 960 && pool->region().rxBytes == 1536);
      auto different = config;
      different.hugePageBytes *= 2;
      REQUIRE(!pool->compatible(different));
      different = config; different.memoryMode = MemoryMode::System;
      REQUIRE(!pool->compatible(different));
      auto leftProvider = std::make_unique<FakeProvider>();
      auto rightProvider = std::make_unique<FakeProvider>();
      leftProvider->pair(rightProvider.get()); rightProvider->pair(leftProvider.get());
      auto left = std::make_unique<Core>(config, std::move(leftProvider), pool);
      auto right = std::make_unique<Core>(config, std::move(rightProvider), pool);
      REQUIRE(left->connect(right->endpoint()) && right->connect(left->endpoint()));
      REQUIRE(left->memoryInfo().mappedBytes == pool->memoryInfo().mappedBytes);
      REQUIRE(pool->snapshotStats().receiveWindowsInUse == 2);
      Lease held;
      right->setReadCallback([](void* ptr, Lease&& lease) noexcept {
        *static_cast<Lease*>(ptr) = std::move(lease);
      }, nullptr, &held);
      auto source = left->acquireTx();
      REQUIRE(source.resize(5));
      std::memcpy(source.mutableData(), "hello", 5);
      REQUIRE(left->write(&source, 1, nullptr, nullptr) == Status::Ok);
      for (int i = 0; i < 30; ++i) { left->progress(); right->progress(); }
      REQUIRE(held && std::memcmp(held.data(), "hello", 5) == 0);
      left->setReadCallback(nullptr, nullptr, nullptr);
      right->setReadCallback(nullptr, nullptr, nullptr);
      left->drain(); right->drain();
      for (int i = 0; i < 30; ++i) { left->progress(); right->progress(); }
      REQUIRE(left->state() == State::Closed && right->state() == State::Closed);
      REQUIRE(left->retire() && right->retire());
      left.reset(); right.reset(); pool.reset();
      REQUIRE(unmapCalls == 0 && std::memcmp(held.data(), "hello", 5) == 0);
      held.reset();
      REQUIRE(unmapCalls == (mode == MemoryMode::HugeTlb ? 1 : 0));
    }
  }
}
void realHugeProbe() {
  reset();
  std::ifstream meminfo("/proc/meminfo");
  std::string line;
  uint64_t freePages = 0;
  while (std::getline(meminfo, line))
    if (line.starts_with("HugePages_Free:")) freePages = std::strtoull(line.c_str() + 15, nullptr, 10);
  if (!freePages) {
    std::cout << "real hugetlb mapping skipped: no free default hugetlb pages\n";
    return;
  }
  mockHuge = false;
  try {
    auto memory = ArenaMemory::allocate(4096, uint64_t{1} << 40, MemoryMode::HugeTlb);
    REQUIRE(memory.info().mode == MemoryMode::HugeTlb);
    memory.data()[0] = std::byte{7};
    std::cout << "real hugetlb mapping and prefault passed\n";
  } catch (const std::system_error& error) {
    std::cout << "real hugetlb mapping skipped: " << error.what() << '\n';
  }
}
#ifndef MADV_POPULATE_WRITE
void unsupportedPrefaultAdvice() {
  for (auto mode : {MemoryMode::HugeTlb, MemoryMode::PreferHugeTlb}) {
    reset();
    requireUnmappedBeforeSystem = true;
    if (mode == MemoryMode::HugeTlb) {
      bool failed = false;
      try { ArenaMemory::allocate(4097, kHuge, mode, kHuge); }
      catch (const std::system_error& error) {
        failed = true;
        REQUIRE(error.code().value() == EOPNOTSUPP);
      }
      REQUIRE(failed);
    } else {
      auto memory = ArenaMemory::allocate(4097, kHuge, mode, kHuge);
      REQUIRE(memory.info().mode == MemoryMode::System);
      REQUIRE(memory.info().fallbackErrno == EOPNOTSUPP);
      REQUIRE(std::strcmp(memory.info().fallbackReason, "hugetlb_prefault_failed") == 0);
    }
    REQUIRE(mapCalls == 1 && unmapCalls == 1 && populateCalls == 0);
  }
}
#endif
} // namespace
int main() {
  systemAllocation();
#ifdef MADV_POPULATE_WRITE
  hugeRoundingAndLifetime();
  budgetsAndInvalidConfiguration();
  defaultSizeAndFailures();
  mmapFailuresAreExplicit();
  prefaultFailuresAreRecoverable();
  coreLogicalRegistrationAndQuarantine();
  pooledBudgetAndQuarantine();
  pooledTwoWindowsAndLeaseLifetime();
  realHugeProbe();
  std::cout << "9 deterministic arena scenarios passed; real probe separately reported\n";
#else
  budgetsAndInvalidConfiguration();
  mmapFailuresAreExplicit();
  unsupportedPrefaultAdvice();
  std::cout << "4 deterministic arena scenarios passed; real hugetlb probe skipped: headers lack MADV_POPULATE_WRITE\n";
#endif
}
