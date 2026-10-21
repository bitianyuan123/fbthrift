// SPDX-License-Identifier: Apache-2.0
// Actual Rocket parser/connection lifecycle with a deterministic DMA provider.
// These tests require no URMA device and do not claim hardware validation.
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include <folly/init/Init.h>
#include <folly/io/async/AsyncSocket.h>
#ifdef TRANSPORT_LAB_RETENTION_TEST
#include <thrift/benchmark/transport_lab/ServerConfig.h>
#include <thrift/benchmark/transport_lab/gen-cpp2/TransportLab.h>
#include <thrift/benchmark/transport_lab/gen-cpp2/TransportLabAsyncClient.h>
#include <thrift/lib/cpp2/async/RocketClientChannel.h>
#include <thrift/lib/cpp2/server/Cpp2Worker.h>
#endif
#include <thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h>
#ifdef TRANSPORT_LAB_RETENTION_TEST
#include <thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.h>
#endif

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
  explicit Pair(Config config = Config{8, 8, 1024, 8}) {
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

#ifdef TRANSPORT_LAB_RETENTION_TEST
class LargeHandler final
    : public ServiceHandler<transport_lab::TransportLab> {
 public:
  std::atomic<unsigned> calls{0};
  void sync_serializeCpu(
      transport_lab::SerializedResponse& response,
      std::unique_ptr<transport_lab::SerializedRequest> request) override {
    REQUIRE(request->data()->size() == 2 * 1024 * 1024);
    REQUIRE(*request->data() == std::string(2 * 1024 * 1024, 'x'));
    response.sequence() = *request->sequence();
    response.data() = *request->data();
    ++calls;
  }
};

void registeredDebugPayloadRetention(bool disablePayloads) {
  ThriftServer server;
  server.setAddress("127.0.0.1", 0);
  server.setNumIOWorkerThreads(1);
  server.setNumCPUWorkerThreads(1);
  if (disablePayloads) {
    transport_lab::configureServerDebugPayloadRetention(server);
  }
  auto handler = std::make_shared<LargeHandler>();
  server.setInterface(handler);
  server.setup();
  {
    Pair pair(Config{16, 1024, 4 * 1024 * 1024, 64});
    auto worker = Cpp2Worker::create(&server, &pair.evb);
    pair.tick();
    REQUIRE(worker->getRequestsRegistry());
    const std::vector<std::unique_ptr<SetupFrameHandler>> setupHandlers;
    const std::vector<std::unique_ptr<SetupFrameInterceptor>> setupInterceptors;
    folly::SocketAddress peer("127.0.0.1", 1);
    auto* clientTransport = pair.client.get();
    auto* serverTransport = pair.server.get();
    MemoryTracker ingress, egress;
    auto* connection = new RocketServerConnection(
        std::move(pair.server),
        std::make_unique<ThriftRocketServerHandler>(
            worker, peer, serverTransport, setupHandlers, setupInterceptors),
        ingress, egress);
    folly::DelayedDestruction::DestructorGuard guard(connection);
    std::shared_ptr<RocketClientChannel> channel =
        RocketClientChannel::newChannel(std::move(pair.client));
    channel->setTimeout(30000);
    Client<transport_lab::TransportLab>::Options clientOptions;
    clientOptions.setIOBufFactory(clientTransport->makeIOBufFactory());
    auto client = std::make_unique<Client<transport_lab::TransportLab>>(
        channel, std::move(clientOptions));
    transport_lab::SerializedRequest request;
    request.response_bytes() = 2 * 1024 * 1024;
    request.data() = std::string(2 * 1024 * 1024, 'x');
    uint64_t retainedFirst{0};
    auto driveUntil = [&](const char* stage, auto predicate) {
      const auto until =
          std::chrono::steady_clock::now() + std::chrono::seconds(10);
      while (!predicate() && std::chrono::steady_clock::now() < until) {
        pair.tick();
        std::this_thread::sleep_for(std::chrono::microseconds(50));
      }
      if (!predicate()) {
        const auto counters = serverTransport->counters();
        std::cerr << "timed out: " << stage << " disable_payloads="
                  << disablePayloads << " handler_calls=" << handler->calls
                  << " rx_held=" << counters.rxHeldSlots
                  << " rx_ready=" << counters.rxReadySlots << '\n';
        std::abort();
      }
    };
    for (unsigned round = 0; round < (disablePayloads ? 3u : 2u); ++round) {
      request.sequence() = round;
      auto response = client->semifuture_serializeCpu(request).via(&pair.evb);
      if (!disablePayloads && round == 1) {
        // FakeProvider accepts or refuses an entire list on RX pressure;
        // hardware can complete a partial list before waiting for more RQEs.
        const auto stalledHeld =
            retainedFirst + ((1024 - retainedFirst) / 16) * 16;
        driveUntil("debug payload exhausts RX capacity", [&] {
          return serverTransport->counters().rxHeldSlots == stalledHeld;
        });
        REQUIRE(!response.isReady());
        REQUIRE(handler->calls == 1);
        REQUIRE(serverTransport->counters().rxReadySlots == 0);
        std::cout << "retained debug payload: first=" << retainedFirst
                  << " second 2MiB request blocked at " << stalledHeld
                  << "/1024 RX leases (fake requires a complete 16-WR list)\n";
        continue;
      }
      driveUntil("large RPC response", [&] { return response.isReady(); });
      auto result = std::move(response).get();
      REQUIRE(*result.sequence() == round);
      REQUIRE(*result.data() == *request.data());
      pair.tick();
      if (disablePayloads) {
        driveUntil("completed RPC releases RX slots", [&] {
          return serverTransport->counters().rxHeldSlots == 0;
        });
      } else {
        retainedFirst = serverTransport->counters().rxHeldSlots;
        REQUIRE(retainedFirst >= 516 && retainedFirst < 1024);
        REQUIRE(worker->getRequestsRegistry()->getFinished().size() == 1);
      }
    }
    if (disablePayloads) {
      REQUIRE(handler->calls == 3);
      REQUIRE(worker->getRequestsRegistry()->getFinished().size() == 3);
      REQUIRE(serverTransport->counters().copiedRxBytes == 0);
      REQUIRE(clientTransport->counters().copiedRxBytes == 0);
      REQUIRE(serverTransport->counters().writeErrors == 0);
    }
    if (auto* transport = channel->getTransport()) {
      transport->closeNow();
    }
    connection->close({});
    pair.tick();
    client.reset();
    channel.reset();
  }
  server.cleanUp();
}
#endif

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
#ifdef TRANSPORT_LAB_RETENTION_TEST
  registeredDebugPayloadRetention(false);
  std::cout << "PASS registered_debug_payload_retention_reproduced\n";
  registeredDebugPayloadRetention(true);
  std::cout << "PASS registered_debug_payload_disabled_three_large_rpcs\n";
#endif
  tcpPeerHalfClose(false);
  std::cout << "PASS tcp_peer_half_close\n";
  tcpPeerHalfClose(true);
  std::cout << "PASS tcp_peer_half_close_with_backpressure\n";
}
