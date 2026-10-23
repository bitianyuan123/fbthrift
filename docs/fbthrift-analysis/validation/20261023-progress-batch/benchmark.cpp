/* SPDX-License-Identifier: Apache-2.0 */
#include "Core.h"
#include "FakeProvider.h"
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <time.h>
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;

static uint64_t cpuNs() {
  timespec t{};
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
  return uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
template <bool Batch, class T> static size_t turn(T& core, size_t polls) {
  size_t done = 0;
  if constexpr (Batch && requires { typename T::ProgressBatch; }) {
    typename T::ProgressBatch batch(core);
    for (size_t n = 0; n < polls; ++n) done += core.progress(64);
  } else {
    for (size_t n = 0; n < polls; ++n) done += core.progress(64);
  }
  return done;
}
int main(int argc, char** argv) {
  const size_t iterations = argc == 2 ? std::stoull(argv[1]) : 4000000;
  auto provider = std::make_unique<FakeProvider>();
  provider->pair(provider.get());
  Core core(Config{64, 64, 128, 8}, std::move(provider));
  if (!core.connect(core.endpoint())) std::abort();
  auto measure = [&]<bool Batch>(size_t polls) {
    size_t done = 0;
    for (size_t n = 0; n < 10000; ++n) done += turn<Batch>(core, polls);
    const auto beforePolls = core.counters().pollCalls;
    const auto cpu = cpuNs();
    const auto start = std::chrono::steady_clock::now();
    const size_t turns = iterations / polls;
    for (size_t n = 0; n < turns; ++n) done += turn<Batch>(core, polls);
    const auto elapsed = std::chrono::duration<double, std::nano>(
        std::chrono::steady_clock::now() - start).count();
    const auto cpuElapsed = cpuNs() - cpu;
    const auto calls = core.counters().pollCalls - beforePolls;
    if (calls != turns * polls || done) std::abort();
    std::cout << "{\"scope\":\"" << (Batch ? "outer_batch" : "standalone")
      << "\",\"polls_per_turn\":" << polls << ",\"turns\":" << turns
      << ",\"poll_calls\":" << calls << ",\"cpu_ns_per_progress\":"
      << double(cpuElapsed) / calls << ",\"wall_ns_per_progress\":"
      << elapsed / calls << ",\"completed\":" << done << "}\n";
  };
  measure.template operator()<false>(1);
  for (size_t polls : {1, 8, 32, 64}) measure.template operator()<true>(polls);
  core.close();
  if (!core.retire()) std::abort();
}
