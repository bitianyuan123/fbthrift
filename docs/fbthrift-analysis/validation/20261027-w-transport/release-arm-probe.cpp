/* SPDX-License-Identifier: Apache-2.0 */
// Validation-only translation unit: the replay substitutes one wrapper for each
// releaseArmed.exchange call. It counts executed RMWs, never elides an operation.
// The production library has neither this counter nor a public test interface.
#include <atomic>
#include <cstdlib>
#include <iostream>
thread_local unsigned releaseArmExchanges = 0;
bool countReleaseArmExchange(std::atomic<bool>& flag, bool value,
                             std::memory_order order) noexcept {
  ++releaseArmExchanges;
  return flag.exchange(value, order);
}
#include "instrumented-Core.cpp"
#include "tests/FakeProvider.h"
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
#define CHECK(expr) do { if (!(expr)) { \
  std::cerr << "failed: " #expr << " line=" << __LINE__ \
            << " observed_exchanges=" << releaseArmExchanges << '\n'; \
  std::exit(2); }} while (false)
int main() {
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    Config config{8, 8, 64, 8}; config.transferMode = mode; config.signalEvery = 1;
    auto a = std::make_unique<FakeProvider>();
    auto b = std::make_unique<FakeProvider>();
    a->pair(b.get()); b->pair(a.get());
    Core left(config, std::move(a)), right(config, std::move(b));
    CHECK(left.connect(right.endpoint()) && right.connect(left.endpoint()));
    releaseArmExchanges = 0;
    for (unsigned i = 0; i < 1024; ++i) right.progress(0);
    std::cout << "mode=" << unsigned(mode) << " empty_turns=1024 rmw="
              << releaseArmExchanges << '\n';
    CHECK(releaseArmExchanges == 0);
    CHECK(!right.resources()->releaseArmed.load());
    Lease held;
    right.setReadCallback([](void* ptr, Lease&& lease) noexcept {
      *static_cast<Lease*>(ptr) = std::move(lease);
    }, [](void*, Status) noexcept { CHECK(false); }, &held);
    unsigned writes = 0;
    const std::byte byte{42}; const Span span{&byte, 1};
    left.writeCopy(&span, 1, [](void* ptr, WriteResult r) noexcept {
      CHECK(r.status == Status::Ok); ++*static_cast<unsigned*>(ptr);
    }, &writes);
    for (unsigned turn = 0; turn < 16; ++turn) { left.progress(); right.progress(); }
    CHECK(held && writes == 1 && right.resources()->releaseArmed.load());
    releaseArmExchanges = 0;
    { Core::ProgressBatch outer(right);
      { Core::ProgressBatch inner(right); right.progress(0); }
    }
    CHECK(releaseArmExchanges == 2); // Outer scope only, while a producer exists.
    // Publish at the final drain boundary. The resulting stale true flag must
    // be cleared once even though collectReleased has taken the count to zero.
    { Core::ProgressBatch outer(right); held.reset(); }
    CHECK(right.snapshotCounters().rxHeldSlots == 0);
    CHECK(right.resources()->releaseArmed.load());
    releaseArmExchanges = 0;
    right.progress(0);
    CHECK(releaseArmExchanges == 1);
    CHECK(!right.resources()->releaseArmed.load());
    releaseArmExchanges = 0;
    for (unsigned turn = 0; turn < 1024; ++turn) right.progress(0);
    CHECK(releaseArmExchanges == 0);
    // Use the public graceful closure, including READ/WRITE_IMM quiescence.
    right.setReadCallback(nullptr, nullptr, nullptr);
    left.drain(); right.drain();
    for (unsigned turn = 0; turn < 100; ++turn) { left.progress(); right.progress(); }
    CHECK(left.state() == State::Closed && right.state() == State::Closed);
    CHECK(left.retire() && right.retire());
  }
  std::cout << "release-arm probe passed: three modes; idle=0, held=2, stale=1 RMW\n";
}
