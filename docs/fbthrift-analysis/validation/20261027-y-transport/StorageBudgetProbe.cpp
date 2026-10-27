// Validation-only allocation accounting. Link --wrap=_Znwm --wrap=_Znam.
// Counts actual C++ allocation requests made by construction, not sizeof models,
// allocator retained/RSS bytes, hugepages, or allocations on background threads.
#include "Core.h"
#include "UrmaAsyncTransport.h"
#include "tests/FakeProvider.h"
#include <folly/init/Init.h>
#include <cstdio>
#include <cstdlib>

using namespace apache::thrift::urmalab;
using apache::thrift::urmalab::test::FakeProvider;
struct Count { size_t bytes{0}, calls{0}, largest{0}; };
thread_local Count* recording = nullptr;
extern "C" void* __real__Znwm(size_t);
extern "C" void* __real__Znam(size_t);
static void note(size_t n) {
  if (recording) {
    recording->bytes += n; ++recording->calls;
    recording->largest = std::max(recording->largest, n);
  }
}
extern "C" void* __wrap__Znwm(size_t n) { note(n); return __real__Znwm(n); }
extern "C" void* __wrap__Znam(size_t n) { note(n); return __real__Znam(n); }

int main(int argc, char** argv) {
  folly::Init init(&argc, &argv);
  bool bounded = true;
  for (uint32_t writes : {128u, 512u}) {
    folly::EventBase evb;
    auto retirement = std::make_shared<RetirementService>(2);
    Config config{1040, 1040, 64, writes};
    config.maxParts = 1040; config.sendGatherParts = 8;
    auto lp = std::make_unique<FakeProvider>(), rp = std::make_unique<FakeProvider>();
    auto* l = lp.get(); auto* r = rp.get(); l->pair(r); r->pair(l);
    Core right(config, std::move(rp));
    Count coreCount, adapterCount;
    recording = &coreCount;
    auto left = std::make_unique<Core>(config, std::move(lp));
    recording = nullptr;
    if (!left->connect(right.endpoint()) || !right.connect(left->endpoint())) return 2;
    recording = &adapterCount;
    UrmaAsyncTransport::UniquePtr transport(new UrmaAsyncTransport(
        &evb, std::move(left), retirement, {}, {}, false, {},
        PollingConfig{.mode = PollingMode::Event}));
    recording = nullptr;
    std::printf("{\"tx_slots\":1040,\"max_parts\":1040,\"max_writes\":%u,"
                "\"core_new_bytes\":%zu,\"core_new_calls\":%zu,\"core_largest_new\":%zu,"
                "\"adapter_new_bytes\":%zu,\"adapter_new_calls\":%zu,\"adapter_largest_new\":%zu}\n",
                writes, coreCount.bytes, coreCount.calls, coreCount.largest,
                adapterCount.bytes, adapterCount.calls, adapterCount.largest);
    bounded &= coreCount.bytes < 2 * 1024 * 1024 && adapterCount.bytes < 3 * 1024 * 1024;
    transport->closeNow(); transport.reset(); right.close();
    if (!right.retire()) return 3;
  }
  // Old-matrix comparison intentionally exits 1 and still prints both rows.
  return bounded ? 0 : 1;
}
