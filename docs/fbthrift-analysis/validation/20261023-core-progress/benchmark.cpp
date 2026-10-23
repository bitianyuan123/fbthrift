/* SPDX-License-Identifier: Apache-2.0 */
#include "Core.h"
#include "FakeProvider.h"
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <time.h>
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
uint64_t threadCpuNs() {
  timespec t;
  if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t)) std::abort();
  return uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
int main() {
  constexpr size_t iterations = 1000000, repeats = 5;
  for (auto mode : {TransferMode::Send, TransferMode::WriteImm, TransferMode::Read}) {
    for (size_t budget : {size_t(0), size_t(1), size_t(64)}) {
      Config config{64, 128, 8192, 64}; config.transferMode = mode;
      auto lp = std::make_unique<FakeProvider>(), rp = std::make_unique<FakeProvider>();
      auto* leftProvider = lp.get(); auto* rightProvider = rp.get();
      leftProvider->pair(rightProvider); rightProvider->pair(leftProvider);
      Core left(config, std::move(lp)), right(config, std::move(rp));
      if (!left.connect(right.endpoint()) || !right.connect(left.endpoint())) std::abort();
      for (size_t n = 0; n < 10000; ++n) left.progress(budget);
      std::cout << "{\"mode\":" << unsigned(mode) << ",\"budget\":" << budget
                << ",\"iterations\":" << iterations << ",\"ns_per_progress\":[";
      double cpuNs[repeats];
      for (size_t repeat = 0; repeat < repeats; ++repeat) {
        const auto cpuBegin = threadCpuNs();
        const auto begin = std::chrono::steady_clock::now();
        for (size_t n = 0; n < iterations; ++n) {
          const auto done = left.progress(budget);
          if (done) std::abort();
        }
        const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now() - begin).count();
        cpuNs[repeat] = double(threadCpuNs() - cpuBegin) / iterations;
        if (repeat) std::cout << ',';
        std::cout << double(ns) / iterations;
      }
      const auto counters = left.counters();
      const auto expected = budget ? iterations * repeats + 10000 : 0;
      if (counters.pollCalls != expected || counters.emptyPolls != expected) std::abort();
      std::cout << "],\"thread_cpu_ns_per_progress\":[";
      for (size_t repeat = 0; repeat < repeats; ++repeat) {
        if (repeat) std::cout << ',';
        std::cout << cpuNs[repeat];
      }
      std::cout << "],\"poll_calls\":" << counters.pollCalls << "}\n";
      if (mode != TransferMode::Send) {
        left.drain(); right.drain();
        for (size_t i = 0; i < 100; ++i) { left.progress(); right.progress(); }
        if (left.state() != State::Closed || right.state() != State::Closed) std::abort();
      }
      left.close(); right.close();
      if (!left.retire() || !right.retire()) std::abort();
    }
  }
}
