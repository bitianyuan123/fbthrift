/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/Core.h>
#include <urmalab/ProcessMemoryPool.h>
#include <algorithm>
#include <cstring>
#include <iostream>
#include <poll.h>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace u = apache::thrift::urmalab;
#define REQUIRE(x) do { if (!(x)) { \
  std::cerr << "failed: " #x " at line " << __LINE__ << '\n'; std::abort(); \
} } while (false)

// SEND-only, single-owner, in-process provider. The copies model DMA; this is
// neither a socket transport nor an implementation of Redis's URMA protocol.
// All queue storage is allocated in prepare(). No external devices are opened.
class LocalSendProvider final : public u::Provider {
 public:
  LocalSendProvider* peer{nullptr};
  bool blocked{false};
  bool prepare(void*, size_t, const u::Config& config) override {
    slots_.resize(config.rxSlots);
    cq_.resize((config.rxSlots + config.txSlots) * 4);
    return config.transferMode == u::TransferMode::Send;
  }
  bool preparePool(const u::MemoryRegion& r, const u::Config& c) override {
    return prepare(r.base, r.bytes, c);
  }
  u::Endpoint endpoint() const override {
    u::Endpoint result{};
    u::put32(result.data(), 0x53494d31); // SIM1, never a native endpoint.
    u::put32(result.data() + 40, slots_.size());
    return result;
  }
  bool connect(const u::Endpoint& e) override {
    return peer && u::get32(e.data()) == 0x53494d31;
  }
  u::PostResult send(uint64_t id, const u::Span* spans, size_t count) noexcept override {
    if (blocked) return u::PostResult::Unposted;
    if (retired_ || !peer || peer->retired_) return u::PostResult::Uncertain;
    for (size_t offset = 0; offset < peer->slots_.size(); ++offset) {
      auto index = (peer->next_ + offset) % peer->slots_.size();
      auto& slot = peer->slots_[index];
      if (!slot.posted) continue;
      size_t bytes = 0;
      for (size_t i = 0; i < count; ++i) bytes += spans[i].size;
      if (bytes > slot.capacity) return u::PostResult::Unposted;
      auto* p = static_cast<std::byte*>(slot.data);
      for (size_t i = 0; i < count; ++i) {
        std::memcpy(p, spans[i].data, spans[i].size);
        p += spans[i].size;
      }
      slot.posted = false;
      peer->next_ = (index + 1) % peer->slots_.size();
      peer->push({slot.id, uint32_t(bytes), true, true});
      push({id, uint32_t(bytes), false, true});
      return u::PostResult::Accepted;
    }
    return u::PostResult::Unposted;
  }
  u::PostResult receive(uint64_t id, void* data, size_t size) noexcept override {
    auto index = id & 65535;
    if (retired_ || index >= slots_.size() || slots_[index].posted)
      return u::PostResult::Uncertain;
    slots_[index] = {id, data, size, true};
    return u::PostResult::Accepted;
  }
  int poll(u::Completion* out, size_t budget) noexcept override {
    size_t n = std::min(budget, queued_);
    for (size_t i = 0; i < n; ++i) out[i] = cq_[(head_ + i) % cq_.size()];
    head_ = (head_ + n) % cq_.size();
    queued_ -= n;
    return int(n);
  }
  bool arm() noexcept override { return true; }
  bool consumeEvents() noexcept override { return true; }
  int eventFd() const noexcept override { return -1; }
  bool retire() noexcept override { retired_ = true; return true; }
  const char* name() const noexcept override { return "software-send-example"; }
 private:
  struct Slot { uint64_t id; void* data; size_t capacity; bool posted; };
  std::vector<Slot> slots_;
  std::vector<u::Completion> cq_;
  size_t head_{0}, queued_{0}, next_{0};
  bool retired_{false};
  void push(u::Completion c) noexcept {
    REQUIRE(queued_ < cq_.size());
    cq_[(head_ + queued_) % cq_.size()] = c;
    ++queued_;
  }
};

struct Inbox {
  std::string bytes;
  u::Lease held;
  bool hold{false};
  static void read(void* context, u::Lease&& lease) noexcept {
    auto& self = *static_cast<Inbox*>(context);
    self.bytes.append(reinterpret_cast<const char*>(lease.data()), lease.size());
    if (self.hold) { REQUIRE(!self.held); self.held = std::move(lease); }
  }
  static void error(void*, u::Status) noexcept { REQUIRE(false); }
};
struct Written {
  unsigned count{0};
  u::Status status{u::Status::Invalid};
  size_t bytes{0};
  static void complete(void* context, u::WriteResult result) noexcept {
    auto& self = *static_cast<Written*>(context);
    ++self.count; self.status = result.status; self.bytes = result.bytes;
  }
};
void submit(u::Core& core, std::string_view text, Written& written) {
  auto lease = core.acquireTx();
  REQUIRE(lease && text.size() <= lease.capacity());
  // This example copies command text into the final TX lease. Native memory
  // registration and application allocator/serializer integration are separate.
  std::memcpy(lease.mutableData(), text.data(), text.size());
  REQUIRE(lease.resize(text.size()));
  REQUIRE(core.write(&lease, 1, Written::complete, &written) == u::Status::Ok);
  REQUIRE(!lease); // Accepted into Core, not necessarily posted/completed.
}
void turn(u::Core& a, u::Core& b) {
  // Bounded and always ended before yielding/sleeping. A real loop must also
  // reschedule buffered Unposted work, even when no new CQ event can arrive.
  { u::Core::ProgressBatch batch(a); a.progress(8); }
  { u::Core::ProgressBatch batch(b); b.progress(8); }
}

int main() {
  u::Config config{2, 2, 128, 2};
  config.sendChunkBytes = 64;
  config.batchSize = 1;
  config.signalEvery = 1;
  auto clientPool = std::make_shared<u::ProcessMemoryPool>(u::PoolConfig{config, 2, 1, 1 << 20});
  auto serverPool = std::make_shared<u::ProcessMemoryPool>(u::PoolConfig{config, 2, 1, 1 << 20});
  auto a = std::make_unique<LocalSendProvider>(), b = std::make_unique<LocalSendProvider>();
  auto* clientProvider = a.get(); a->peer = b.get(); b->peer = a.get();
  auto client = std::make_unique<u::Core>(config, std::move(a), clientPool);
  auto server = std::make_unique<u::Core>(config, std::move(b), serverPool);
  REQUIRE(client->state() == u::State::Prepared && server->state() == u::State::Prepared);
  REQUIRE(client->connect(server->endpoint()) && server->connect(client->endpoint()));
  client->bindOwner(); server->bindOwner();
  Inbox requests, responses;
  requests.hold = true;
  server->setReadCallback(Inbox::read, Inbox::error, &requests);
  client->setReadCallback(Inbox::read, Inbox::error, &responses);

  constexpr std::string_view set = "*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n";
  Written setWrite;
  clientProvider->blocked = true;
  submit(*client, set, setWrite);
  turn(*client, *server);
  REQUIRE(requests.bytes.empty() && setWrite.count == 0);
  clientProvider->blocked = false;
  for (unsigned i = 0; i < 8; ++i) turn(*client, *server);
  REQUIRE(requests.bytes == set && requests.held);
  REQUIRE(setWrite.count == 1 && setWrite.status == u::Status::Ok && setWrite.bytes == set.size());
  Written okWrite;
  submit(*server, "+OK\r\n", okWrite);
  for (unsigned i = 0; i < 8; ++i) turn(*client, *server);
  REQUIRE(responses.bytes == "+OK\r\n" && okWrite.count == 1);

  // Only Lease::reset crosses threads. Core APIs and application callbacks
  // remain on the owner; this does not authorize Redis robj refcount migration.
  server->consumeReleaseEvents();
  auto posts = server->counters().receivePosts;
  std::thread releaser([lease = std::move(requests.held)]() mutable { lease.reset(); });
  releaser.join();
  pollfd released{server->releaseFd(), POLLIN, 0};
  REQUIRE(::poll(&released, 1, 0) == 1 && (released.revents & POLLIN));
  server->consumeReleaseEvents();
  for (unsigned i = 0; i < 8; ++i) turn(*client, *server);
  REQUIRE(server->counters().receivePosts > posts);

  requests.hold = false; requests.bytes.clear(); responses.bytes.clear(); responses.hold = true;
  constexpr std::string_view get = "*2\r\n$3\r\nGET\r\n$1\r\nk\r\n";
  Written getWrite, valueWrite;
  submit(*client, get, getWrite);
  for (unsigned i = 0; i < 8; ++i) turn(*client, *server);
  REQUIRE(requests.bytes == get && getWrite.count == 1);
  submit(*server, "$1\r\nv\r\n", valueWrite);
  for (unsigned i = 0; i < 8; ++i) turn(*client, *server);
  REQUIRE(responses.bytes == "$1\r\nv\r\n" && responses.held && valueWrite.count == 1);

  // Cancellation cannot replay an accepted operation. The completion is once,
  // and a received lease keeps its window alive after Core destruction.
  Written cancelled;
  clientProvider->blocked = true;
  submit(*client, get, cancelled);
  client->setReadCallback(nullptr, nullptr, nullptr);
  server->setReadCallback(nullptr, nullptr, nullptr);
  client->close(); server->close();
  REQUIRE(cancelled.count == 1 && cancelled.status == u::Status::Cancelled);
  REQUIRE(client->retire() && server->retire());
  client.reset(); server.reset();
  REQUIRE(cancelled.count == 1);
  REQUIRE(clientPool->snapshotStats().txInUse == 0);
  REQUIRE(clientPool->snapshotStats().receiveWindowsInUse == 1);
  REQUIRE(serverPool->snapshotStats().receiveWindowsInUse == 0);
  REQUIRE(clientPool->acquireWindow() == u::ProcessMemoryPool::invalid);
  std::thread finalRelease([lease = std::move(responses.held)]() mutable {
    REQUIRE(std::string_view(reinterpret_cast<const char*>(lease.data()), lease.size()) == "$1\r\nv\r\n");
    lease.reset();
  });
  finalRelease.join();
  REQUIRE(clientPool->snapshotStats().receiveWindowsInUse == 0);
  auto window = clientPool->acquireWindow();
  REQUIRE(window != u::ProcessMemoryPool::invalid);
  clientPool->releaseWindow(window);
  std::cout << "RESP-shaped SEND, Unposted retry, cross-thread RX release, cancellation and retained-window reuse passed; software only, no Redis/device/performance validation\n";
}
