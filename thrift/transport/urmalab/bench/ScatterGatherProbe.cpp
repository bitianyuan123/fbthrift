// SPDX-License-Identifier: Apache-2.0
// Offline CPU/shape probe. This does not register memory or execute URMA I/O.
// Build: c++ -std=c++20 -O3 -DNDEBUG ScatterGatherProbe.cpp -o sg-probe
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <string_view>
#include <time.h>
#include <vector>

namespace {
constexpr size_t kHeader = 24;
constexpr size_t kMaxBytes = 64 * 1024 * 1024;
struct Config {
  size_t bytes{2048}, fields{4}, sge{2}, payload{4072}, slot{8192};
  size_t peerRx{4072}, providerMessage{4096};
  size_t offset{0}, threshold{512}, iterations{10000};
  std::string policy{"hybrid"}, ownership{"eligible"};
};
struct Lease {
  size_t field, offset, length;
  bool eligible;
  std::vector<uint8_t> memory;
};
struct Range {
  bool staging;
  size_t lease, offset, length;
};
struct Copy {
  size_t source, sourceOffset, destination, destinationOffset, length;
};
struct Frame { std::vector<Range> ranges; size_t bytes{0}; };
struct Plan {
  std::vector<Frame> frames;
  std::vector<Copy> copies;
  std::vector<std::vector<uint8_t>> staging;
  size_t copiedBytes{0}, borrowedBytes{0}, borrowedLeases{0};
  size_t copiedSmallFields{0}, copiedIneligibleFields{0};
};
struct Descriptor { const uint8_t* address; uint32_t length; uint32_t lease; };
void require(bool value, const char* why) {
  if (!value) throw std::runtime_error(why);
}
uint8_t pattern(size_t index) {
  return uint8_t((index * 131 + (index >> 8) * 17 + 29) & 255);
}
void validate(const Config& c) {
  require(c.bytes && c.bytes <= kMaxBytes, "total-bytes outside 1..64MiB");
  require(c.fields && c.fields <= 4096, "fields outside 1..4096");
  require(c.sge >= 2 && c.sge <= 64, "max-sge outside 2..64 (header uses one)");
  require(c.slot && c.slot <= kMaxBytes, "slot-bytes outside 1..64MiB");
  require(c.offset < c.slot, "source offset outside lease capacity");
  require(c.payload && c.payload <= 4072 && c.payload <= c.slot,
          "payload-limit outside 1..min(4072,slot-bytes)");
  require(c.peerRx && c.peerRx <= kMaxBytes, "peer-rx-bytes outside 1..64MiB");
  require(c.providerMessage > kHeader && c.providerMessage <= UINT32_MAX,
          "provider-max-message must exceed header and fit uint32");
  require(c.iterations && c.iterations <= 100000000, "iterations outside 1..100000000");
  require(c.policy == "copy" || c.policy == "gather" || c.policy == "hybrid", "unknown policy");
  require(c.ownership == "eligible" || c.ownership == "ineligible" ||
          c.ownership == "alternating", "unknown ownership");
}
size_t fieldBytes(const Config& c, size_t field) {
  return c.bytes / c.fields + (field < c.bytes % c.fields);
}
size_t framePayloadLimit(const Config& c) {
  return std::min({c.payload, c.slot, c.peerRx, c.providerMessage - kHeader});
}
std::vector<Lease> makeSources(const Config& c) {
  std::vector<Lease> result;
  size_t stream = 0;
  for (size_t field = 0; field < c.fields; ++field) {
    size_t left = fieldBytes(c, field);
    while (left) {
      const size_t n = std::min(left, c.slot - c.offset);
      require(result.size() < 65536, "source lease count exceeds offline limit");
      require(result.size() < kMaxBytes / c.slot,
              "source pool capacity exceeds offline 64MiB budget");
      Lease l{field, c.offset, n,
          c.ownership == "eligible" || (c.ownership == "alternating" && !(field & 1)),
          std::vector<uint8_t>(c.slot)};
      for (size_t i = 0; i < n; ++i) l.memory[c.offset + i] = pattern(stream++);
      result.push_back(std::move(l));
      left -= n;
    }
  }
  return result;
}
void addRange(Plan& p, Range range, const Config& c) {
  const auto payload = framePayloadLimit(c);
  auto nextFrame = [&] {
    require(p.frames.size() < 65536, "frame count exceeds offline limit");
    p.frames.push_back({});
  };
  while (range.length) {
    if (p.frames.empty() || p.frames.back().bytes == payload)
      nextFrame();
    auto* f = &p.frames.back();
    bool adjacent = !f->ranges.empty() &&
        f->ranges.back().staging == range.staging &&
        f->ranges.back().lease == range.lease &&
        f->ranges.back().offset + f->ranges.back().length == range.offset;
    if (!adjacent && f->ranges.size() == c.sge - 1) {
      nextFrame();
      f = &p.frames.back();
    }
    size_t n = std::min(range.length, payload - f->bytes);
    if (adjacent) f->ranges.back().length += n;
    else f->ranges.push_back({range.staging, range.lease, range.offset, n});
    f->bytes += n;
    range.offset += n;
    range.length -= n;
  }
}
Plan makePlan(const Config& c, const std::vector<Lease>& sources) {
  validate(c);
  Plan p;
  size_t staged = 0, previousField = std::numeric_limits<size_t>::max();
  size_t observedBytes = 0, expectedField = 0, expectedFieldBytes = 0;
  for (size_t id = 0; id < sources.size(); ++id) {
    const auto& l = sources[id];
    require(l.field < c.fields && l.offset <= l.memory.size() && l.length &&
            l.length <= l.memory.size() - l.offset, "invalid source lease range");
    while (expectedField < c.fields && expectedFieldBytes == fieldBytes(c, expectedField)) {
      ++expectedField;
      expectedFieldBytes = 0;
    }
    require(l.field == expectedField &&
            l.length <= fieldBytes(c, expectedField) - expectedFieldBytes,
            "source fields out of order or wrong length");
    expectedFieldBytes += l.length;
    observedBytes += l.length;
    const bool small = fieldBytes(c, l.field) < c.threshold;
    const bool borrow = c.policy == "gather" ||
        (c.policy == "hybrid" && !small && l.eligible);
    if (borrow) {
      require(l.eligible, "gather-only input is not eligible; no hidden copy");
      addRange(p, {false, id, l.offset, l.length}, c);
      p.borrowedBytes += l.length;
      ++p.borrowedLeases;
    } else {
      if (c.policy == "hybrid" && previousField != l.field) {
        if (small) ++p.copiedSmallFields;
        else if (!l.eligible) ++p.copiedIneligibleFields;
      }
      size_t srcOffset = l.offset, left = l.length;
      while (left) {
        const size_t destination = staged / c.slot, offset = staged % c.slot;
        if (destination == p.staging.size()) {
          require(destination < kMaxBytes / c.slot,
                  "staging pool capacity exceeds offline 64MiB budget");
          p.staging.emplace_back(c.slot);
        }
        const size_t n = std::min(left, c.slot - offset);
        p.copies.push_back({id, srcOffset, destination, offset, n});
        addRange(p, {true, destination, offset, n}, c);
        staged += n;
        srcOffset += n;
        left -= n;
      }
      p.copiedBytes += l.length;
    }
    previousField = l.field;
  }
  require(observedBytes == c.bytes, "source total differs from requested bytes");
  return p;
}
void copyPayload(const Plan& p, const std::vector<Lease>& sources,
                 std::vector<std::vector<uint8_t>>& destination) {
  for (const auto& c : p.copies)
    std::memcpy(destination[c.destination].data() + c.destinationOffset,
                sources[c.source].memory.data() + c.sourceOffset, c.length);
}
size_t descriptorCount(const Plan& p) {
  size_t n = p.frames.size();
  for (const auto& f : p.frames) n += f.ranges.size();
  return n;
}
void buildDescriptors(const Plan& p, const std::vector<Lease>& sources,
    const std::vector<std::vector<uint8_t>>& staging, const std::vector<uint8_t>& headers,
    std::vector<Descriptor>& destination) {
  size_t n = 0;
  for (size_t i = 0; i < p.frames.size(); ++i) {
    destination[n++] = {headers.data() + i * kHeader, uint32_t(kHeader), UINT32_MAX};
    for (const auto& r : p.frames[i].ranges) {
      const auto* base = r.staging ? staging[r.lease].data() : sources[r.lease].memory.data();
      destination[n++] = {base + r.offset, uint32_t(r.length), uint32_t(r.lease)};
    }
  }
}
void verifyDescriptors(const Config& c, const Plan& p,
                       const std::vector<Descriptor>& descriptors) {
  size_t n = 0, stream = 0;
  for (const auto& frame : p.frames) {
    require(descriptors.at(n++).length == kHeader, "descriptor header length mismatch");
    for (const auto& range : frame.ranges) {
      const auto& d = descriptors.at(n++);
      require(d.length == range.length, "descriptor payload length mismatch");
      for (size_t j = 0; j < d.length; ++j)
        require(d.address[j] == pattern(stream++), "descriptor byte stream mismatch");
    }
  }
  require(n == descriptors.size() && stream == c.bytes, "descriptor count mismatch");
}
uint64_t verify(const Config& c, const Plan& p, const std::vector<Lease>& sources) {
  auto staging = p.staging;
  copyPayload(p, sources, staging);
  size_t stream = 0;
  uint64_t hash = 14695981039346656037ULL;
  for (const auto& f : p.frames) {
    require(!f.ranges.empty() && f.ranges.size() + 1 <= c.sge &&
            f.bytes <= framePayloadLimit(c),
            "frame exceeds SGE or payload budget");
    size_t frameBytes = 0;
    for (const auto& r : f.ranges) {
      const auto& memory = r.staging ? staging.at(r.lease) : sources.at(r.lease).memory;
      require(r.offset <= memory.size() && r.length <= memory.size() - r.offset,
              "planned range outside allocation");
      for (size_t j = 0; j < r.length; ++j) {
        const auto byte = memory[r.offset + j];
        require(byte == pattern(stream++), "payload stream differs from input");
        hash = (hash ^ byte) * 1099511628211ULL;
      }
      frameBytes += r.length;
    }
    require(frameBytes == f.bytes, "frame byte count mismatch");
  }
  require(stream == c.bytes && p.copiedBytes + p.borrowedBytes == c.bytes,
          "payload accounting mismatch");
  return hash;
}
uint64_t threadNs() {
  timespec t{};
  require(clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t) == 0, "thread clock unavailable");
  return uint64_t(t.tv_sec) * 1000000000 + uint64_t(t.tv_nsec);
}
// Compiler barrier keeps each iteration's actual stores observable. This is
// only a compiler barrier, not a CPU fence, DMA completion or cache flush.
void observable(const void* p) {
#if defined(__GNUC__) || defined(__clang__)
  asm volatile("" : : "g"(p) : "memory");
#else
#error "This probe requires GCC or Clang for its documented compiler barrier"
#endif
}
template <class F> void measure(const char* name, size_t iterations, F&& f) {
  for (size_t i = 0; i < 100; ++i) f();
  auto begin = std::chrono::steady_clock::now();
  const auto cpuBegin = threadNs();
  for (size_t i = 0; i < iterations; ++i) f();
  const auto cpu = threadNs() - cpuBegin;
  const auto wall = std::chrono::duration_cast<std::chrono::nanoseconds>(
      std::chrono::steady_clock::now() - begin).count();
  std::cout << '"' << name << "\":{\"thread_cpu_ns_per_iteration\":"
            << double(cpu) / iterations << ",\"wall_ns_per_iteration\":"
            << double(wall) / iterations << '}';
}
void run(const Config& c, bool timing) {
  validate(c);
  auto sources = makeSources(c);
  auto plan = makePlan(c, sources);
  const auto hash = verify(c, plan, sources);
  std::vector<Descriptor> descriptors(descriptorCount(plan));
  std::vector<uint8_t> headers(plan.frames.size() * kHeader);
  copyPayload(plan, sources, plan.staging);
  buildDescriptors(plan, sources, plan.staging, headers, descriptors);
  verifyDescriptors(c, plan, descriptors);
  size_t maxSge = 0;
  for (const auto& f : plan.frames) maxSge = std::max(maxSge, f.ranges.size() + 1);
  std::cout << std::fixed << std::setprecision(3)
      << "{\"schema_version\":1,\"record_type\":\"offline_sg_probe\","
      << "\"scope\":\"offline_cpu_only_no_urma_no_registration_no_dma\","
      << "\"planner\":\"" << (c.sge == 2 ? "current_2sge_limit_model" : "planned_multisource_model")
      << "\",\"compiler\":\"" << __VERSION__ << "\","
      << "\"policy\":\"" << c.policy << "\",\"ownership_model\":\"" << c.ownership
      << "\",\"total_bytes\":" << c.bytes << ",\"fields\":" << c.fields
      << ",\"field_bytes_floor\":" << c.bytes / c.fields
      << ",\"source_leases\":" << sources.size()
      << ",\"source_offset\":" << c.offset << ",\"slot_bytes\":" << c.slot
      << ",\"max_sge\":" << c.sge << ",\"payload_limit\":" << c.payload
      << ",\"modeled_peer_rx_bytes\":" << c.peerRx
      << ",\"modeled_provider_max_message\":" << c.providerMessage
      << ",\"effective_frame_payload_limit\":" << framePayloadLimit(c)
      << ",\"threshold\":" << c.threshold
      << ",\"frames\":" << plan.frames.size() << ",\"sges\":" << descriptors.size()
      << ",\"max_actual_sge\":" << maxSge
      << ",\"wire_header_bytes\":" << plan.frames.size() * kHeader
      << ",\"copied_bytes\":" << plan.copiedBytes
      << ",\"borrowed_bytes\":" << plan.borrowedBytes
      << ",\"borrowed_leases\":" << plan.borrowedLeases
      << ",\"source_capacity_bytes\":" << sources.size() * c.slot
      << ",\"staging_capacity_bytes\":" << plan.staging.size() * c.slot
      << ",\"copied_small_fields\":" << plan.copiedSmallFields
      << ",\"copied_ineligible_fields\":" << plan.copiedIneligibleFields
      << ",\"verified_stream_fnv1a64\":\"" << std::hex << hash << std::dec << '"';
  if (timing) {
    std::cout << ",\"iterations\":" << c.iterations
      << ",\"measurement\":{\"working_set\":\"repeated_prefaulted_buffers_not_cold_random_objects\","
      << "\"excludes\":\"planning,allocation,registration,reference_counting,protocol_encoding,post,CQE,DMA\",";
    if (plan.copiedBytes) {
      measure("memcpy_phase", c.iterations, [&] {
        copyPayload(plan, sources, plan.staging);
        observable(plan.staging.data());
      });
    } else std::cout << "\"memcpy_phase\":null";
    std::cout << ',';
    measure("descriptor_phase", c.iterations, [&] {
      buildDescriptors(plan, sources, plan.staging, headers, descriptors);
      observable(descriptors.data());
    });
    std::cout << '}';
  }
  std::cout << "}\n";
}
void expectFailure(auto f) {
  try { f(); } catch (const std::runtime_error&) { return; }
  throw std::runtime_error("expected rejection did not happen");
}
void selfTest() {
  Config c;
  for (size_t sge : {size_t(2), size_t(4), size_t(16)}) {
    for (size_t fields : {size_t(1), size_t(4), size_t(32)}) {
      for (const auto* policy : {"copy", "gather", "hybrid"}) {
        c.sge = sge; c.fields = fields; c.policy = policy;
        auto src = makeSources(c);
        (void)verify(c, makePlan(c, src), src);
      }
    }
  }
  c = Config{};
  auto src = makeSources(c);
  src[0].length = src[0].memory.size() + 1;
  expectFailure([&] { (void)makePlan(c, src); });
  src = makeSources(c); std::swap(src[0], src[1]);
  expectFailure([&] { (void)makePlan(c, src); });
  src = makeSources(c); src.pop_back();
  expectFailure([&] { (void)makePlan(c, src); });
  c.policy = "gather"; c.ownership = "ineligible";
  src = makeSources(c);
  expectFailure([&] { (void)makePlan(c, src); });
  c = Config{}; c.sge = 1;
  expectFailure([&] { validate(c); });
  std::cout << "{\"record_type\":\"self_test\",\"status\":\"passed\","
               "\"scope\":\"planner_and_byte_stream_only\"}\n";
}
size_t number(std::string_view v) {
  require(!v.empty() && v.front() != '-', "invalid unsigned argument");
  size_t consumed = 0;
  const auto n = std::stoull(std::string(v), &consumed);
  require(consumed == v.size() && n <= std::numeric_limits<size_t>::max(), "invalid number");
  return size_t(n);
}
} // namespace
int main(int argc, char** argv) {
  try {
    Config c;
    bool matrix = false, timing = true;
    for (int i = 1; i < argc; ++i) {
      std::string_view arg(argv[i]);
      if (arg == "--self-test") { selfTest(); return 0; }
      if (arg == "--matrix") { matrix = true; continue; }
      if (arg == "--no-timing") { timing = false; continue; }
      if (arg == "--help") {
        std::cout << "Offline shape/CPU probe; never measures DMA or RPC.\n"
          "--matrix --no-timing --self-test\n"
          "--total-bytes=N --fields=N --max-sge=N --payload-limit=N --slot-bytes=N\n"
          "--peer-rx-bytes=N --provider-max-message=N\n"
          "--offset=N --threshold=N --iterations=N\n"
          "--policy=copy|gather|hybrid --ownership=eligible|ineligible|alternating\n";
        return 0;
      }
      const auto pos = arg.find('=');
      require(pos != std::string_view::npos, "use --name=value");
      auto key = arg.substr(0, pos), value = arg.substr(pos + 1);
      if (key == "--policy") c.policy = value;
      else if (key == "--ownership") c.ownership = value;
      else if (key == "--total-bytes") c.bytes = number(value);
      else if (key == "--fields") c.fields = number(value);
      else if (key == "--max-sge") c.sge = number(value);
      else if (key == "--payload-limit") c.payload = number(value);
      else if (key == "--slot-bytes") c.slot = number(value);
      else if (key == "--peer-rx-bytes") c.peerRx = number(value);
      else if (key == "--provider-max-message") c.providerMessage = number(value);
      else if (key == "--offset") c.offset = number(value);
      else if (key == "--threshold") c.threshold = number(value);
      else if (key == "--iterations") c.iterations = number(value);
      else throw std::runtime_error("unknown argument");
    }
    if (matrix) {
      for (size_t fields : {size_t(1), size_t(2), size_t(4), size_t(8), size_t(16), size_t(32)})
        for (const auto* policy : {"copy", "gather", "hybrid"}) {
          c.fields = fields; c.policy = policy; run(c, timing);
        }
    } else run(c, timing);
    return 0;
  } catch (const std::exception& e) {
    std::cerr << "offline_sg_probe: " << e.what() << '\n';
    return 2;
  }
}
