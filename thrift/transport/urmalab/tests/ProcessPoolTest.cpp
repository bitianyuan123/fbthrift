/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/Core.h>
#include <urmalab/ProcessMemoryPool.h>
#include "FakeProvider.h"
#include <algorithm>
#include <cassert>
#include <cstring>
#include <iostream>
#include <set>
#include <thread>

#define REQUIRE(x) do { if (!(x)) { \
  std::cerr << "failed " #x " line " << __LINE__ << '\n'; std::abort(); \
} } while (false)
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;

namespace {
Config config(TransferMode mode = TransferMode::Send) {
  Config c{4, 4, 128, 4};
  c.sendChunkBytes = 128;
  c.transferMode = mode;
  return c;
}
std::shared_ptr<ProcessMemoryPool> pool(Config c, uint32_t tx = 8, uint32_t windows = 16) {
  return std::make_shared<ProcessMemoryPool>(PoolConfig{c, tx, windows, 1 << 20});
}
struct Pair {
  FakeProvider* a{};
  FakeProvider* b{};
  std::unique_ptr<Core> left, right;
  Pair(Config c, const std::shared_ptr<ProcessMemoryPool>& l,
       const std::shared_ptr<ProcessMemoryPool>& r) {
    auto x = std::make_unique<FakeProvider>();
    auto y = std::make_unique<FakeProvider>();
    a = x.get(); b = y.get(); a->pair(b); b->pair(a);
    left = std::make_unique<Core>(c, std::move(x), l);
    right = std::make_unique<Core>(c, std::move(y), r);
    REQUIRE(left->connect(right->endpoint()));
    REQUIRE(right->connect(left->endpoint()));
  }
  void step() { left->progress(); right->progress(); }
  void stop() {
    if (left->config().transferMode != TransferMode::Send) {
      left->setReadCallback(nullptr, nullptr, nullptr);
      right->setReadCallback(nullptr, nullptr, nullptr);
      left->drain(); right->drain();
      for (int i = 0; i < 100; ++i) step();
      REQUIRE(left->state() == State::Closed);
      REQUIRE(right->state() == State::Closed);
    }
    left->close(); right->close();
    REQUIRE(left->retire()); REQUIRE(right->retire());
    left.reset(); right.reset();
  }
};
void written(void* p, WriteResult r) noexcept {
  REQUIRE(r.status == Status::Ok);
  ++*static_cast<unsigned*>(p);
}
void receive(void* p, Lease&& l) noexcept {
  static_cast<std::string*>(p)->append(reinterpret_cast<const char*>(l.data()), l.size());
}
void hold(void* p, Lease&& l) noexcept { *static_cast<Lease*>(p) = std::move(l); }
void error(void*, Status) noexcept { REQUIRE(false); }
void send(Core& core, std::string_view data, unsigned& calls) {
  auto lease = core.acquireTx();
  REQUIRE(lease);
  std::memcpy(lease.mutableData(), data.data(), data.size());
  REQUIRE(lease.resize(data.size()));
  REQUIRE(core.write(&lease, 1, written, &calls) == Status::Ok);
}

void dynamicSharing() {
  auto c = config();
  auto l = pool(c, 4), r = pool(c, 4);
  std::vector<std::unique_ptr<Pair>> connections;
  for (int i = 0; i < 16; ++i) connections.push_back(std::make_unique<Pair>(c, l, r));
  REQUIRE(l->snapshotStats().txInUse == 0);
  REQUIRE(l->snapshotStats().receiveWindowsInUse == 16);
  std::vector<Lease> leases;
  for (int i = 0; i < 4; ++i) leases.push_back(connections[i]->left->acquireTx());
  REQUIRE(l->snapshotStats().txInUse == 4);
  REQUIRE(!connections[4]->left->acquireTx());
  auto previous = leases[0].data();
  leases[0].reset();
  auto reused = connections[4]->left->acquireTx();
  REQUIRE(reused && reused.data() == previous);
  reused.reset(); leases.clear();
  for (auto& p : connections) p->stop();
  REQUIRE(l->snapshotStats().receiveWindowsInUse == 0);
  REQUIRE(l->snapshotStats().txInUse == 0);
}
void functionalModes() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    auto c = config(mode);
    auto l = pool(c), r = pool(c);
    Pair first(c, l, r), second(c, l, r);
    // Occupy a global TX slot from a different connection. READ must use its
    // actual global address, not the connection's local slot index.
    auto occupied = first.left->acquireTx();
    std::string firstOutput, secondOutput;
    first.right->setReadCallback(receive, error, &firstOutput);
    second.right->setReadCallback(receive, error, &secondOutput);
    unsigned done = 0;
    send(*second.left, "second-window", done);
    send(*first.left, "first-window", done);
    for (int i = 0; i < 30; ++i) { first.step(); second.step(); }
    REQUIRE(done == 2);
    REQUIRE(firstOutput == "first-window" && secondOutput == "second-window");
    REQUIRE(l->snapshotStats().txInUse == 1);
    occupied.reset();
    first.stop(); second.stop();
    REQUIRE(l->snapshotStats().txInUse == 0);
    REQUIRE(r->snapshotStats().receiveWindowsInUse == 0);
  }
}
void heldReceiveSurvivesConnection() {
  auto c = config(TransferMode::WriteImm);
  auto l = pool(c), r = pool(c);
  Pair p(c, l, r);
  Lease retained;
  p.right->setReadCallback(hold, error, &retained);
  unsigned done = 0;
  send(*p.left, "retained", done);
  for (int i = 0; i < 20; ++i) p.step();
  REQUIRE(retained);
  p.stop();
  REQUIRE(r->snapshotStats().receiveWindowsInUse == 1);
  REQUIRE(std::string(reinterpret_cast<const char*>(retained.data()), retained.size()) == "retained");
  retained.reset();
  REQUIRE(r->snapshotStats().receiveWindowsInUse == 0);
}
void uncertainDmaCannotRecycle() {
  auto c = config();
  auto l = pool(c, 1), r = pool(c);
  Pair p(c, l, r);
  auto resources = p.left->resources();
  p.a->uncertainSend = true;
  p.a->failRetire = true;
  auto lease = p.left->acquireTx();
  REQUIRE(lease.resize(1));
  REQUIRE(p.left->write(&lease, 1, nullptr, nullptr) == Status::Ok);
  REQUIRE(p.left->state() == State::Failed);
  p.left.reset(); // Outstanding Lease destructor must not return global memory.
  REQUIRE(l->snapshotStats().txInUse == 1);
  REQUIRE(l->snapshotStats().quarantinedTxSlots == 1);
  REQUIRE(!Core::retireResources(resources));
  REQUIRE(l->snapshotStats().quarantinedReceiveWindows == 1);
  REQUIRE(l->acquireTx() == ProcessMemoryPool::invalid);
  p.a->failRetire = false;
  REQUIRE(Core::retireResources(resources));
  resources.reset();
  REQUIRE(l->snapshotStats().txInUse == 0);
  REQUIRE(l->snapshotStats().quarantinedTxSlots == 0);
  REQUIRE(l->snapshotStats().quarantinedReceiveWindows == 0);
  p.right->close(); REQUIRE(p.right->retire()); p.right.reset();
}
void concurrentSuballocation() {
  auto p = pool(config(), 128);
  std::vector<std::atomic<bool>> held(128);
  for (auto& h : held) h.store(false);
  std::vector<std::thread> threads;
  for (int i = 0; i < 8; ++i) threads.emplace_back([&] {
    for (int j = 0; j < 10000; ++j) {
      auto id = p->acquireTx();
      if (id == ProcessMemoryPool::invalid) continue;
      REQUIRE(!held[id].exchange(true));
      p->txSlot(id)[0] = std::byte{42};
      REQUIRE(p->txSlot(id)[0] == std::byte{42});
      REQUIRE(held[id].exchange(false));
      p->releaseTx(id);
    }
  });
  for (auto& t : threads) t.join();
  REQUIRE(p->snapshotStats().txInUse == 0);
  std::set<uint32_t> ids;
  for (int i = 0; i < 128; ++i) REQUIRE(ids.insert(p->acquireTx()).second);
  REQUIRE(!ids.contains(ProcessMemoryPool::invalid));
  REQUIRE(p->acquireTx() == ProcessMemoryPool::invalid);
  for (auto id : ids) p->releaseTx(id);
}
void boundedWindowsAndBudget() {
  auto c = config();
  auto p = pool(c, 4, 1);
  auto id = p->acquireWindow();
  REQUIRE(id != ProcessMemoryPool::invalid);
  REQUIRE(p->acquireWindow() == ProcessMemoryPool::invalid);
  p->releaseWindow(id);
  REQUIRE(p->acquireWindow() == id);
  p->releaseWindow(id);
  bool rejected = false;
  try { auto invalid = std::make_shared<ProcessMemoryPool>(PoolConfig{c, 4, 1, 1}); }
  catch (const std::invalid_argument&) { rejected = true; }
  REQUIRE(rejected);
  // The legacy private-arena budget must not reject a shared pool because of
  // hypothetical private TX reservations that are no longer allocated.
  c.maxArenaBytes = 1;
  auto left = pool(c), right = pool(c);
  Pair shared(c, left, right);
  shared.stop();
}
void alignedBulkRegionsExcludePadding() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    auto c = config(mode);
    // Five global TX slots differ from the four-slot connection quota.
    // TX occupies 960 bytes; WRITE_IMM adds 3136 bytes before the RX region.
    const size_t rxOffset = mode == TransferMode::WriteImm ? 4096 : 960;
    const size_t bytes = rxOffset + 1536 + 1024;
    bool rejected = false;
    try { auto invalid = std::make_shared<ProcessMemoryPool>(PoolConfig{c, 5, 2, bytes - 1}); }
    catch (const std::invalid_argument&) { rejected = true; }
    REQUIRE(rejected);
    auto l = std::make_shared<ProcessMemoryPool>(PoolConfig{c, 5, 2, bytes});
    auto r = std::make_shared<ProcessMemoryPool>(PoolConfig{c, 5, 2, bytes});
    for (const auto& memory : {l, r}) {
      const auto region = memory->region();
      REQUIRE(reinterpret_cast<uintptr_t>(region.base) % 4096 == 0);
      REQUIRE(region.txOffset == 0 && region.txBytes == 960);
      REQUIRE(region.rxOffset == rxOffset && region.rxBytes == 1536);
      REQUIRE(region.bytes == bytes && memory->snapshotStats().capacityBytes == bytes);
      REQUIRE(memory->txSlot(4) + 192 == region.base + region.txBytes);
      REQUIRE(memory->rxSlot(0, 0) == region.base + region.rxOffset);
      REQUIRE(memory->rxSlot(1, 3) + 192 == region.base + region.rxOffset + region.rxBytes);
      REQUIRE(memory->control(0, 0, false) == region.base + region.rxOffset + region.rxBytes);
      REQUIRE(memory->region(1).receiveWindowOffset == 768);
      REQUIRE(memory->region(1).receiveWindowBytes == 768);
      REQUIRE(memory->windowReservedBytes() == 1280);
      std::fill(region.base + region.txBytes, region.base + region.rxOffset, std::byte{0x5a});
    }
    Pair first(c, l, r), second(c, l, r);
    std::string firstOutput, secondOutput;
    first.right->setReadCallback(receive, error, &firstOutput);
    second.right->setReadCallback(receive, error, &secondOutput);
    unsigned done = 0;
    send(*first.left, "first-window", done);
    send(*second.left, "second-window", done);
    for (int i = 0; i < 30; ++i) { first.step(); second.step(); }
    REQUIRE(done == 2 && firstOutput == "first-window" && secondOutput == "second-window");
    for (const auto& memory : {l, r}) {
      const auto region = memory->region();
      REQUIRE(std::all_of(region.base + region.txBytes, region.base + region.rxOffset,
                          [](std::byte b) { return b == std::byte{0x5a}; }));
    }
    first.stop(); second.stop();
  }
}
}
int main() {
  dynamicSharing();
  functionalModes();
  heldReceiveSurvivesConnection();
  uncertainDmaCannotRecycle();
  concurrentSuballocation();
  boundedWindowsAndBudget();
  alignedBulkRegionsExcludePadding();
  std::cout << "7 process-pool scenarios passed (SEND/WRITE/READ, simulated DMA)\n";
}
