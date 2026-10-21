// SPDX-License-Identifier: Apache-2.0
// Actual Rocket parser/connection lifecycle with a deterministic DMA provider.
// These tests require no URMA device and do not claim hardware validation.
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include <folly/init/Init.h>
#include <folly/io/async/AsyncSocket.h>
#include <thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h>

#include "UrmaAsyncTransport.h"
#include "tests/FakeProvider.h"

#define REQUIRE(expression)                                              \
  do {                                                                   \
    if (!(expression)) {                                                 \
      std::cerr << "failed: " #expression << " at " << __LINE__ << '\n'; \
      std::abort();                                                      \
    }                                                                    \
  } while (false)

using namespace apache::thrift;
using namespace apache::thrift::rocket;
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;

namespace {
struct Observed {
  unsigned closing{0}, destroyed{0};
  uint64_t sendWrs{0}, writeErrors{0}, copies{0};
};

class Handler final : public RocketServerHandler {
 public:
  explicit Handler(Observed& observed, UrmaAsyncTransport* transport = nullptr)
      : observed_(observed), transport_(transport) {}
  ~Handler() override {
    ++observed_.destroyed;
    if (transport_) {
      auto counters = transport_->counters();
      observed_.sendWrs = counters.sendWrs;
      observed_.writeErrors = counters.writeErrors;
      observed_.copies = counters.copiedTxBytes + counters.copiedRxBytes;
    }
  }
  void handleRequestResponseFrame(
      RequestResponseFrame&&, RocketServerFrameContext&&) override {
    std::abort();
  }
  void handleRequestFnfFrame(
      RequestFnfFrame&&, RocketServerFrameContext&&) override {
    std::abort();
  }
  void handleRequestStreamFrame(
      RequestStreamFrame&&,
      RocketServerFrameContext&&,
      RocketStreamClientCallback*) override {
    std::abort();
  }
  void handleRequestChannelFrame(
      RequestChannelFrame&&,
      RocketServerFrameContext&&,
      ChannelRequestCallbackFactory) override {
    std::abort();
  }
  void connectionClosing() override { ++observed_.closing; }

 private:
  Observed& observed_;
  UrmaAsyncTransport* transport_;
};

struct Pair {
  folly::EventBase evb;
  std::shared_ptr<RetirementService> retirement =
      std::make_shared<RetirementService>(2);
  UrmaAsyncTransport::UniquePtr client, server;
  Pair() {
    Config config{8, 8, 1024, 8};
    auto a = std::make_unique<FakeProvider>();
    auto b = std::make_unique<FakeProvider>();
    a->pair(b.get());
    b->pair(a.get());
    auto left = std::make_unique<Core>(config, std::move(a));
    auto right = std::make_unique<Core>(config, std::move(b));
    REQUIRE(left->connect(right->endpoint()));
    REQUIRE(right->connect(left->endpoint()));
    client.reset(new UrmaAsyncTransport(
        &evb, std::move(left), retirement, {}, {}, true));
    server.reset(new UrmaAsyncTransport(
        &evb, std::move(right), retirement, {}, {}, true));
  }
  void tick() {
    for (unsigned i = 0; i < 16; ++i) {
      evb.loopOnce(EVLOOP_NONBLOCK);
    }
  }
};

void registeredPeerEof() {
  Pair pair;
  Observed observed;
  MemoryTracker ingress, egress;
  auto* transport = pair.server.get();
  auto* connection = new RocketServerConnection(
      std::move(pair.server),
      std::make_unique<Handler>(observed, transport),
      ingress,
      egress);
  {
    folly::DelayedDestruction::DestructorGuard guard(connection);
    pair.client->closeGracefully();
    pair.tick();
    REQUIRE(pair.client->shutdownComplete());
    REQUIRE(transport->shutdownComplete());
    // An orderly peer EOF must retain its normal, non-error classification.
    REQUIRE(!transport->error());
    REQUIRE(observed.closing == 1);
  }
  REQUIRE(observed.destroyed == 1);
  REQUIRE(observed.sendWrs == 0 && observed.writeErrors == 0);
  REQUIRE(observed.copies == 0);
}

void registeredPoolExhaustion() {
  Pair pair;
  Observed observed;
  MemoryTracker ingress, egress;
  auto* transport = pair.server.get();
  std::vector<Lease> held;
  while (auto lease = transport->acquireRegisteredLease()) {
    held.push_back(std::move(lease));
  }
  REQUIRE(held.size() == 8 && transport->good());
  auto* connection = new RocketServerConnection(
      std::move(pair.server),
      std::make_unique<Handler>(observed, transport),
      ingress,
      egress);
  {
    folly::DelayedDestruction::DestructorGuard guard(connection);
    // Business/control sends keep reporting allocation failure: only the
    // optional connection-close notification gets best-effort handling.
    bool rejected = false;
    try {
      connection->sendError(StreamId{1}, RocketException(ErrorCode::CANCELED));
    } catch (const std::bad_alloc&) {
      rejected = true;
    }
    REQUIRE(rejected);
    connection->close({});
    REQUIRE(observed.closing == 1);
  }
  REQUIRE(observed.destroyed == 1);
  REQUIRE(observed.sendWrs == 0 && observed.writeErrors == 0);
  REQUIRE(observed.copies == 0);
}

void tcpPeerHalfClose(bool backpressure) {
  folly::EventBase evb;
  int sockets[2];
  const int listener = ::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
  REQUIRE(listener >= 0);
  sockaddr_in address{};
  address.sin_family = AF_INET;
  address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  REQUIRE(
      ::bind(
          listener, reinterpret_cast<sockaddr*>(&address), sizeof(address)) ==
      0);
  REQUIRE(::listen(listener, 1) == 0);
  socklen_t addressBytes = sizeof(address);
  REQUIRE(
      ::getsockname(
          listener, reinterpret_cast<sockaddr*>(&address), &addressBytes) == 0);
  sockets[1] = ::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
  REQUIRE(sockets[1] >= 0);
  const int smallBuffer = 4096;
  if (backpressure) {
    REQUIRE(
        ::setsockopt(
            sockets[1],
            SOL_SOCKET,
            SO_RCVBUF,
            &smallBuffer,
            sizeof(smallBuffer)) == 0);
  }
  REQUIRE(
      ::connect(
          sockets[1], reinterpret_cast<sockaddr*>(&address), sizeof(address)) ==
      0);
  sockets[0] =
      ::accept4(listener, nullptr, nullptr, SOCK_NONBLOCK | SOCK_CLOEXEC);
  REQUIRE(sockets[0] >= 0);
  ::close(listener);
  if (backpressure) {
    REQUIRE(
        ::setsockopt(
            sockets[0],
            SOL_SOCKET,
            SO_SNDBUF,
            &smallBuffer,
            sizeof(smallBuffer)) == 0);
  }
  size_t queued = 0;
  if (backpressure) {
    const std::string padding(4096, 'x');
    for (;;) {
      auto count = ::send(
          sockets[0],
          padding.data(),
          padding.size(),
          MSG_DONTWAIT | MSG_NOSIGNAL);
      if (count < 0) {
        REQUIRE(errno == EAGAIN || errno == EWOULDBLOCK);
        break;
      }
      REQUIRE(count > 0);
      queued += size_t(count);
    }
    REQUIRE(queued > 0);
  }
  auto socket = folly::AsyncSocket::UniquePtr(
      new folly::AsyncSocket(&evb, folly::NetworkSocket::fromFd(sockets[0])));
  if (backpressure) {
    REQUIRE(!socket->writable());
  }
  Observed observed;
  MemoryTracker ingress, egress;
  auto* connection = new RocketServerConnection(
      std::move(socket), std::make_unique<Handler>(observed), ingress, egress);
  std::string reply;
  {
    folly::DelayedDestruction::DestructorGuard guard(connection);
    REQUIRE(::shutdown(sockets[1], SHUT_WR) == 0);
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (std::chrono::steady_clock::now() < deadline) {
      evb.loopOnce(EVLOOP_NONBLOCK);
      char bytes[65536];
      auto count = ::recv(sockets[1], bytes, sizeof(bytes), MSG_DONTWAIT);
      if (count > 0) {
        reply.append(bytes, size_t(count));
      }
      if (reply.size() > queued && observed.closing == 1) {
        break;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    REQUIRE(observed.closing == 1);
  }
  // TCP retains the existing ability to send a Rocket close notification after
  // the peer half-closes its write direction.
  REQUIRE(reply.size() > queued);
  REQUIRE(observed.destroyed == 1);
  ::close(sockets[1]);
}
} // namespace

int main(int argc, char** argv) {
  folly::Init init(&argc, &argv);
  registeredPeerEof();
  std::cout << "PASS registered_peer_eof\n";
  registeredPoolExhaustion();
  std::cout << "PASS registered_pool_exhaustion\n";
  tcpPeerHalfClose(false);
  std::cout << "PASS tcp_peer_half_close\n";
  tcpPeerHalfClose(true);
  std::cout << "PASS tcp_peer_half_close_with_backpressure\n";
}
