// SPDX-License-Identifier: Apache-2.0
#ifdef NDEBUG
#undef NDEBUG
#endif

#include "Histogram.h"

#include <cassert>
#include <limits>
#include <sstream>

using apache::thrift::transport_lab::Histogram;

int main() {
  Histogram all;
  Histogram even;
  Histogram odd;
  for (uint64_t value = 0; value < 1000000; ++value) {
    const auto index = Histogram::index(value);
    assert(index < Histogram::kBuckets);
    assert(Histogram::upperBound(index) >= value);
    assert(index == 0 || Histogram::upperBound(index - 1) < value);
    all.add(value);
    (value % 2 ? odd : even).add(value);
  }
  for (unsigned bit = 0; bit < 64; ++bit) {
    for (uint64_t value : {(1ULL << bit), (1ULL << bit) - 1}) {
      const auto index = Histogram::index(value);
      assert(index < Histogram::kBuckets);
      assert(Histogram::upperBound(index) >= value);
      assert(index == 0 || Histogram::upperBound(index - 1) < value);
    }
  }
  assert(
      Histogram::index(std::numeric_limits<uint64_t>::max()) <
      Histogram::kBuckets);
  assert(
      Histogram::upperBound(Histogram::kBuckets - 1) ==
      std::numeric_limits<uint64_t>::max());
  even.merge(odd);
  std::ostringstream expected;
  std::ostringstream actual;
  all.writeJson(expected);
  even.writeJson(actual);
  assert(expected.str() == actual.str());
}
