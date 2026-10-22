#include "Core.h"
#include "FakeProvider.h"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <vector>
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
int main() {
  constexpr size_t iterations = 100000;
  for (auto dimensions : {std::pair{8u, 8u}, std::pair{64u, 32u}, std::pair{256u, 64u}}) {
    Config config{dimensions.second, 4, 64, dimensions.first};
    config.maxParts = dimensions.second;
    auto provider = std::make_unique<FakeProvider>();
    auto* raw = provider.get(); raw->pair(raw);
    Core core(config, std::move(provider));
    if (!core.connect(core.endpoint())) return 1;
    raw->blockSend = true;
    auto lease = core.acquireTx(); lease.resize(1);
    if (core.write(&lease, 1, nullptr, nullptr) != Status::Ok) return 2;
    if (core.retainedWriteBytes() != 128) return 3;
    std::vector<double> samples;
    uint64_t checksum = 0;
    for (unsigned repeat = 0; repeat < 5; ++repeat) {
      const auto begin = std::chrono::steady_clock::now();
      for (size_t iteration = 0; iteration < iterations; ++iteration) {
        auto retained = core.retainedWriteBytes();
        asm volatile("" : "+r"(retained) : : "memory");
        checksum += retained;
      }
      const auto elapsed = std::chrono::steady_clock::now() - begin;
      samples.push_back(std::chrono::duration<double, std::nano>(elapsed).count() / iterations);
    }
    std::cout << "{\"max_writes\":" << dimensions.first << ",\"max_parts\":" << dimensions.second
              << ",\"tx_slots\":" << dimensions.second << ",\"retained_slots\":1,\"iterations\":" << iterations
              << ",\"repeats\":5,\"ns_per_call\":[";
    for (size_t i = 0; i < samples.size(); ++i) std::cout << (i ? "," : "") << samples[i];
    std::cout << "],\"checksum\":" << checksum << "}\n";
    core.close(); if (!core.retire()) return 4;
  }
}
