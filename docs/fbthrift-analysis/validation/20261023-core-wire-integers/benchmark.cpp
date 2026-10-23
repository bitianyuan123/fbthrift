/* SPDX-License-Identifier: Apache-2.0 */
#include "Core.h"
#include <array>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <time.h>
using namespace apache::thrift::urmalab;
uint64_t threadCpuNs() {
  timespec t;
  if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t)) std::abort();
  return uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
template <class F> void measure(const char* name, F&& operation) {
  constexpr size_t iterations = 3000000, repeats = 7;
  uint64_t checksum = 0;
  for (size_t n = 0; n < 10000; ++n) checksum += operation(n);
  double cpuNs[repeats];
  std::cout << "{\"operation\":\"" << name << "\",\"iterations\":" << iterations
            << ",\"ns_per_operation\":[";
  for (size_t repeat = 0; repeat < repeats; ++repeat) {
    const auto cpuBegin = threadCpuNs();
    const auto begin = std::chrono::steady_clock::now();
    for (size_t n = 0; n < iterations; ++n) checksum += operation(n);
    const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now() - begin).count();
    cpuNs[repeat] = double(threadCpuNs() - cpuBegin) / iterations;
    if (repeat) std::cout << ',';
    std::cout << double(ns) / iterations;
  }
  std::cout << "],\"thread_cpu_ns_per_operation\":[";
  for (size_t repeat = 0; repeat < repeats; ++repeat) {
    if (repeat) std::cout << ',';
    std::cout << cpuNs[repeat];
  }
  std::cout << "],\"checksum\":" << checksum << "}\n";
}
int main() {
  std::array<std::byte, 128> input{}, output{};
  for (size_t i = 0; i < input.size(); ++i) input[i] = std::byte((i * 31) & 255);
  measure("get32", [&](size_t n) { return get32(input.data() + (n & 15)); });
  measure("get64", [&](size_t n) { return get64(input.data() + (n & 15)); });
  measure("put32", [&](size_t n) {
    put32(output.data() + (n & 15), uint32_t(n)); return uint64_t(output[n & 15]);
  });
  measure("put64", [&](size_t n) {
    put64(output.data() + (n & 15), 0x0123456789abcdefULL + n);
    return uint64_t(output[n & 15]);
  });
  measure("send_header_decode", [&](size_t n) {
    const auto* p = input.data() + (n & 15);
    return get32(p) + uint64_t(get32(p + 4)) + get64(p + 8) + get64(p + 16);
  });
  measure("read_offer_decode", [&](size_t n) {
    const auto* p = input.data() + (n & 15);
    return get32(p) + uint64_t(get32(p + 4)) + get64(p + 8) + get64(p + 16) +
           get64(p + 24) + get64(p + 32) + get64(p + 40);
  });
}
