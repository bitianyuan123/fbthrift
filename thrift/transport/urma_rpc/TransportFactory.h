/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <chrono>
#include <memory>
#include <optional>
#include <folly/SocketAddress.h>
#include <folly/executors/CPUThreadPoolExecutor.h>
#include <folly/futures/Future.h>
#include <folly/io/async/AsyncTransport.h>
#include <thrift/lib/cpp2/server/TransportRoutingHandler.h>
#include <thrift/transport/urma_rpc/PreparedReservoir.h>
#include <thrift/transport/urmalab/Core.h>
#include <thrift/transport/urmalab/NativeProvider.h>
#include <thrift/transport/urmalab/PollingPolicy.h>

namespace apache::thrift {
class ThriftServer;
namespace urma_rpc {

namespace detail {
struct PreparedCore {
  std::unique_ptr<urmalab::Core> core;
  std::shared_ptr<urmalab::RetirementService> retirement;
  std::optional<size_t> slot;
  ~PreparedCore();
};
} // namespace detail
using PreparedCorePool = PreparedReservoir<detail::PreparedCore>;

struct Options {
  urmalab::Config queues;
  urmalab::NativeConfig native;
  urmalab::PollingConfig polling;
  std::chrono::milliseconds handshakeTimeout{5000};
  bool strictZeroCopy{false};
  // Opt-in owner-loop yield after RX delivery; does not change CQ policy.
  bool yieldAfterRx{false};
  // All shared-timer connections on an EventBase must use the same 1..16 budget.
  uint32_t sharedTimerDispatchLimit{16};
  // Created before listening. Registration/import/bind/destruction run here.
  // The application retains these until all EventBases/connections have
  // stopped, then destroys them off the EventBase (their destructors join).
  std::shared_ptr<folly::CPUThreadPoolExecutor> setupExecutor;
  std::shared_ptr<urmalab::RetirementService> retirement;
  // Explicitly prewarm before listening/connecting. All Options copies in one
  // process share this owner; nullptr retains the per-connection resource path.
  std::shared_ptr<urmalab::NativeProcessPool> processPool;
  std::shared_ptr<PreparedCorePool> preparedPool;
};

// Startup-only queue/resource prewarming on a dedicated refill worker.
// Idle entries reserve retirement admission and an RX window. Keep headroom
// for active and retiring connections; checkout never falls back to creation.
void prewarmPrepared(Options& options, size_t capacity);

// Must be called on evb. Completion is delivered on evb; failure is explicit,
// and never replays a request over TCP. TCP carries only the endpoint exchange.
folly::Future<folly::AsyncTransport::UniquePtr> connect(
    folly::EventBase& evb,
    const folly::SocketAddress& address,
    Options options);

// Register before ThriftServer::serve(). Existing admission/peeking code
// selects the handler, then the established URMA transport enters
// RocketRoutingHandler.
std::unique_ptr<TransportRoutingHandler> makeRoutingHandler(
    ThriftServer& server, Options options);

} // namespace urma_rpc
} // namespace apache::thrift
