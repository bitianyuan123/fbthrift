/* SPDX-License-Identifier: Apache-2.0 */
#include "TransportFactory.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cstring>
#include <limits>
#include <optional>
#include <stdexcept>
#include <utility>
#include <folly/io/async/AsyncSocket.h>
#include <folly/io/async/AsyncTimeout.h>
#include <folly/logging/xlog.h>
#include <thrift/lib/cpp2/server/Cpp2Worker.h>
#include <thrift/lib/cpp2/server/ThriftServer.h>
#include <thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.h>
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#include <wangle/acceptor/ConnectionManager.h>
#include <wangle/acceptor/ManagedConnection.h>

namespace apache::thrift::urma_rpc {
namespace {

// 13 bytes are available to TransportPeekingManager. Distinct from Rocket,
// Header and TLS. The fixed endpoint record follows immediately.
constexpr std::array<uint8_t, 16> kMagic{
    'U', 'R', 'M', 'A', 'R', 'P', 'C', '3', 0, 0, 0, 3, 0, 0, 0, 0};
constexpr size_t kHelloSize = kMagic.size() + urmalab::Endpoint{}.size();

using Prepared = detail::PreparedCore;

std::unique_ptr<Prepared> makePrepared(
    urmalab::Config queues,
    urmalab::NativeConfig native,
    std::shared_ptr<urmalab::RetirementService> retirement,
    std::shared_ptr<urmalab::NativeProcessPool> processPool) {
  auto prepared = std::make_unique<Prepared>();
  prepared->retirement = std::move(retirement);
  prepared->slot = prepared->retirement->reserve();
  auto provider = processPool
      ? urmalab::makeNativeProvider(std::move(native), processPool)
      : urmalab::makeNativeProvider(std::move(native));
  prepared->core = std::make_unique<urmalab::Core>(
      queues,
      std::move(provider),
      processPool ? processPool->memoryPool() : nullptr);
  if (prepared->core->state() != urmalab::State::Prepared) {
    throw std::runtime_error(
        "URMA resource preparation failed: " + prepared->core->diagnostic());
  }
  return prepared;
}

class Handshake final : public wangle::ManagedConnection,
                        public folly::AsyncTimeout,
                        public folly::AsyncTransport::ReadCallback,
                        public folly::AsyncTransport::WriteCallback,
                        public folly::AsyncSocket::ConnectCallback,
                        public std::enable_shared_from_this<Handshake> {
 public:
  using Transport = folly::AsyncTransport;

  Handshake(folly::EventBase& evb, Options options, folly::SocketAddress peer)
      : folly::AsyncTimeout(&evb),
        evb_(evb),
        options_(std::move(options)),
        peer_(std::move(peer)) {}

  ~Handshake() override {
    if (getConnectionManager()) {
      getConnectionManager()->removeConnection(this);
    }
    if (socket_) {
      socket_->setReadCB(nullptr);
      socket_->closeNow();
    }
  }

  folly::Future<Transport::UniquePtr> startClient() {
    auto future = promise_.getFuture();
    self_ = shared_from_this();
    folly::AsyncTimeout::scheduleTimeout(options_.handshakeTimeout.count());
    try {
      prepare();
    } catch (const std::exception& error) {
      fail(error.what());
    }
    return future;
  }

  void startServer(
      Transport::UniquePtr socket,
      std::shared_ptr<Cpp2Worker> worker,
      std::shared_ptr<RocketRoutingHandler> rocket,
      const wangle::TransportInfo& info) {
    server_ = true;
    socket_ = std::move(socket);
    worker_ = std::move(worker);
    rocket_ = std::move(rocket);
    info_ = info;
    socket_->getLocalAddress(&local_);
    self_ = shared_from_this();
    folly::AsyncTimeout::scheduleTimeout(options_.handshakeTimeout.count());
    worker_->getConnectionManager()->addConnection(this, false);
    if (finished_) {
      return;
    }
    socket_->setReadCB(this);
  }

  void timeoutExpired() noexcept override { fail("URMA handshake timeout"); }
  void dropConnection(const std::string& error = "") override {
    fail(error.empty() ? "URMA handshake stopped" : error);
  }
  void describe(std::ostream& out) const override {
    out << "URMA endpoint exchange with " << peer_;
  }
  bool isBusy() const override { return true; }
  void notifyPendingShutdown() override { fail("server is stopping"); }
  void closeWhenIdle() override { fail("server is stopping"); }
  void dumpConnectionState(uint8_t) override {}
  const folly::SocketAddress& getPeerAddress() const noexcept override {
    return peer_;
  }

  void getReadBuffer(void** buffer, size_t* length) override {
    *buffer = incoming_.data() + received_;
    *length = incoming_.size() - received_;
  }
  void readDataAvailable(size_t length) noexcept override {
    auto keep = shared_from_this();
    if (finished_) {
      return;
    }
    received_ += length;
    if (received_ != incoming_.size()) {
      return;
    }
    socket_->setReadCB(nullptr);
    if (!std::equal(kMagic.begin(), kMagic.end(), incoming_.begin())) {
      fail("URMA handshake version/magic mismatch");
      return;
    }
    std::memcpy(
        peerEndpoint_.data(),
        incoming_.data() + kMagic.size(),
        peerEndpoint_.size());
    try {
      if (server_) {
        prepare();
      } else {
        bindPeer();
      }
    } catch (const std::exception& error) {
      fail(error.what());
    }
  }
  void readEOF() noexcept override { fail("control connection closed"); }
  void readErr(const folly::AsyncSocketException& error) noexcept override {
    fail(error.what());
  }
  void writeSuccess() noexcept override {
    auto keep = shared_from_this();
    if (finished_) {
      return;
    }
    if (server_) {
      establish();
    } else {
      socket_->setReadCB(this);
    }
  }
  void writeErr(
      size_t, const folly::AsyncSocketException& error) noexcept override {
    fail(error.what());
  }
  void connectSuccess() noexcept override {
    auto keep = shared_from_this();
    if (finished_) {
      return;
    }
    try {
      socket_->getLocalAddress(&local_);
      sendHello();
    } catch (const std::exception& error) {
      fail(error.what());
    }
  }
  void connectErr(const folly::AsyncSocketException& error) noexcept override {
    fail(error.what());
  }

 private:
  void prepare() {
    auto self = shared_from_this();
    auto queues = options_.queues;
    auto native = options_.native;
    auto retirement = options_.retirement;
    auto processPool = options_.processPool;
    auto preparedPool = options_.preparedPool;
    auto peer = peerEndpoint_;
    bool server = server_;
    folly::via(
        options_.setupExecutor.get(),
        [queues,
         native = std::move(native),
         peer,
         server,
         retirement,
         processPool,
         preparedPool]() mutable {
          auto prepared = preparedPool
              ? preparedPool->take()
              : makePrepared(
                    queues, std::move(native), retirement, processPool);
          // Startup/refill may have used another cold thread.
          prepared->core->bindOwner();
          if (server && !prepared->core->connect(peer)) {
            throw std::runtime_error("URMA server import/bind failed");
          }
          return prepared;
        })
        .via(&evb_)
        .thenTry([self](folly::Try<std::unique_ptr<Prepared>> result) mutable {
          if (result.hasException()) {
            self->fail(result.exception().what().toStdString());
            return;
          }
          auto prepared = std::move(result).value();
          if (self->finished_) {
            self->retirePrepared(std::move(prepared));
            return;
          }
          self->prepared_ = std::move(prepared);
          try {
            if (self->server_) {
              self->sendHello();
            } else {
              auto socket = folly::AsyncSocket::newSocket(&self->evb_);
              auto* raw = socket.get();
              self->socket_ = std::move(socket);
              raw->connect(
                  self.get(),
                  self->peer_,
                  self->options_.handshakeTimeout.count());
            }
          } catch (const std::exception& error) {
            self->fail(error.what());
          }
        });
  }

  void bindPeer() {
    auto self = shared_from_this();
    auto prepared = std::move(prepared_);
    auto peer = peerEndpoint_;
    folly::via(
        options_.setupExecutor.get(),
        [prepared = std::move(prepared), peer]() mutable {
          prepared->core->bindOwner();
          if (!prepared->core->connect(peer)) {
            throw std::runtime_error("URMA client import/bind failed");
          }
          return std::move(prepared);
        })
        .via(&evb_)
        .thenTry([self](folly::Try<std::unique_ptr<Prepared>> result) mutable {
          if (result.hasException()) {
            self->fail(result.exception().what().toStdString());
            return;
          }
          auto prepared = std::move(result).value();
          if (self->finished_) {
            self->retirePrepared(std::move(prepared));
            return;
          }
          self->prepared_ = std::move(prepared);
          self->establish();
        });
  }

  void sendHello() {
    std::copy(kMagic.begin(), kMagic.end(), outgoing_.begin());
    auto endpoint = prepared_->core->endpoint();
    std::memcpy(
        outgoing_.data() + kMagic.size(), endpoint.data(), endpoint.size());
    socket_->write(this, outgoing_.data(), outgoing_.size());
  }

  void establish() noexcept {
    auto keep = shared_from_this();
    try {
      if (worker_ && worker_->isStopping()) {
        fail("server stopped during URMA setup");
        return;
      }
      // Allocate storage before transferring the reservation: operator new
      // can fail without entering the transport's retirement guard.
      auto freeStorage = [](void* pointer) { ::operator delete(pointer); };
      std::unique_ptr<void, decltype(freeStorage)> storage(
          ::operator new(sizeof(urmalab::UrmaAsyncTransport)), freeStorage);
      const auto slot = std::exchange(prepared_->slot, std::nullopt);
      auto transport =
          Transport::UniquePtr(new (storage.get()) urmalab::UrmaAsyncTransport(
              &evb_,
              std::move(prepared_->core),
              options_.retirement,
              local_,
              peer_,
              options_.strictZeroCopy,
              slot,
              options_.polling,
              options_.yieldAfterRx,
              options_.sharedTimerDispatchLimit));
      storage.release();
      prepared_.reset();
      finished_ = true;
      folly::AsyncTimeout::cancelTimeout();
      socket_->setReadCB(nullptr);
      socket_->closeNow();
      if (getConnectionManager()) {
        getConnectionManager()->removeConnection(this);
      }
      if (server_) {
        rocket_->handleConnection(
            worker_->getConnectionManager(),
            std::move(transport),
            &peer_,
            info_,
            worker_);
      } else {
        promise_.setValue(std::move(transport));
      }
      self_.reset();
    } catch (const std::exception& error) {
      // Construction must fail before finished_ is set; routing failures close
      // the owned transport and do not fall back to TCP.
      if (finished_) {
        self_.reset();
      } else {
        fail(error.what());
      }
    }
  }

  void retirePrepared(std::unique_ptr<Prepared> prepared) {
    // Prepared only closes callbacks and publishes resources to the reserved
    // retirement slot. It does not unregister memory or call the provider.
    // Avoid submitting teardown to an executor that may already be stopping.
    prepared.reset();
  }
  void fail(const std::string& message) noexcept {
    auto keep = shared_from_this();
    if (finished_) {
      return;
    }
    finished_ = true;
    if (server_) {
      XLOG(ERR) << "URMA handshake failed for " << peer_ << ": " << message;
    }
    folly::AsyncTimeout::cancelTimeout();
    if (getConnectionManager()) {
      getConnectionManager()->removeConnection(this);
    }
    if (socket_) {
      socket_->setReadCB(nullptr);
      socket_->closeNow();
    }
    retirePrepared(std::move(prepared_));
    if (!server_) {
      promise_.setException(std::runtime_error(message));
    }
    self_.reset();
  }

  folly::EventBase& evb_;
  Options options_;
  folly::SocketAddress peer_, local_;
  bool server_{false}, finished_{false};
  std::array<uint8_t, kHelloSize> incoming_{}, outgoing_{};
  size_t received_{0};
  urmalab::Endpoint peerEndpoint_{};
  Transport::UniquePtr socket_;
  std::unique_ptr<Prepared> prepared_;
  std::shared_ptr<Handshake> self_;
  std::shared_ptr<Cpp2Worker> worker_;
  std::shared_ptr<RocketRoutingHandler> rocket_;
  wangle::TransportInfo info_;
  folly::Promise<Transport::UniquePtr> promise_;
};

class RoutingHandler final : public TransportRoutingHandler {
 public:
  RoutingHandler(ThriftServer& server, Options options)
      : options_(std::move(options)),
        rocket_(std::make_shared<RocketRoutingHandler>(server)) {}
  void stopListening() override {
    listening_ = false;
    rocket_->stopListening();
  }
  bool canAcceptConnection(
      const std::vector<uint8_t>& bytes,
      const wangle::TransportInfo&) override {
    return listening_ && bytes.size() >= 13 &&
        std::equal(bytes.begin(), bytes.begin() + 13, kMagic.begin());
  }
  bool canAcceptEncryptedConnection(const std::string&) override {
    return false;
  }
  void handleConnection(
      wangle::ConnectionManager*,
      folly::AsyncTransport::UniquePtr socket,
      const folly::SocketAddress* address,
      const wangle::TransportInfo& info,
      std::shared_ptr<Cpp2Worker> worker) override {
    if (!listening_ || worker->isStopping()) {
      return;
    }
    auto handshake = std::shared_ptr<Handshake>(
        new Handshake(*socket->getEventBase(), options_, *address),
        folly::DelayedDestruction::Destructor{});
    handshake->startServer(std::move(socket), std::move(worker), rocket_, info);
  }

 private:
  Options options_;
  std::shared_ptr<RocketRoutingHandler> rocket_;
  std::atomic<bool> listening_{true};
};

void validate(const Options& options) {
  if (!options.setupExecutor || !options.retirement ||
      options.native.device.empty() || options.handshakeTimeout.count() <= 0 ||
      options.handshakeTimeout.count() > std::numeric_limits<uint32_t>::max()) {
    throw std::invalid_argument(
        "URMA requires device, setup executor, retirement service and timeout");
  }
}
} // namespace

detail::PreparedCore::~PreparedCore() {
  if (!slot)
    return;
  if (core) {
    core->bindOwner();
    core->close();
    retirement->submit(*slot, core->resources());
    core.reset();
  } else {
    retirement->releaseReservation(*slot);
  }
}

void prewarmPrepared(Options& options, size_t capacity) {
  validate(options);
  if (!capacity || options.preparedPool) {
    throw std::invalid_argument(
        "prepared capacity must be positive and prewarm happens once");
  }
  auto executor = std::make_shared<folly::CPUThreadPoolExecutor>(1);
  // Do not capture Options/setupExecutor in the task state: the background
  // task must never become the last strong owner of its own executor.
  auto factory = [queues = options.queues,
                  native = options.native,
                  retirement = options.retirement,
                  processPool = options.processPool]() {
    return makePrepared(queues, native, retirement, processPool);
  };
  options.preparedPool = std::make_shared<PreparedCorePool>(
      capacity, std::move(executor), std::move(factory));
}

folly::Future<folly::AsyncTransport::UniquePtr> connect(
    folly::EventBase& evb,
    const folly::SocketAddress& address,
    Options options) {
  validate(options);
  evb.dcheckIsInEventBaseThread();
  return std::shared_ptr<Handshake>(
             new Handshake(evb, std::move(options), address),
             folly::DelayedDestruction::Destructor{})
      ->startClient();
}

std::unique_ptr<TransportRoutingHandler> makeRoutingHandler(
    ThriftServer& server, Options options) {
  validate(options);
  return std::make_unique<RoutingHandler>(server, std::move(options));
}
} // namespace apache::thrift::urma_rpc
