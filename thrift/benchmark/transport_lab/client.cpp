// SPDX-License-Identifier: Apache-2.0
#include "Common.h"
#include "ClientStageProfile.h"
#include "RequestSampling.h"
#include "RetirementWait.h"
#include "TcpTxBufferPool.h"
#include "TransportConfig.h"
#include "UrmaMetrics.h"

#include <sys/resource.h>
#include <sys/timerfd.h>
#include <unistd.h>
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <iostream>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

#include <folly/SocketAddress.h>
#include <folly/futures/Future.h>
#include <folly/init/Init.h>
#include <folly/io/async/AsyncSocket.h>
#include <folly/io/async/EventBase.h>
#include <folly/io/async/EventHandler.h>
#include <thrift/benchmark/transport_lab/gen-cpp2/TransportLab.h>
#include <thrift/lib/cpp/TApplicationException.h>
#include <thrift/lib/cpp/transport/TTransportException.h>
#include <thrift/lib/cpp2/async/RequestCallback.h>
#include <thrift/lib/cpp2/async/RocketClientChannel.h>
#include <thrift/lib/cpp2/async/RpcOptions.h>

DEFINE_string(host, "127.0.0.1", "Server address");
DEFINE_int32(port, 18181, "Server TCP port");
DEFINE_uint32(io_threads, 1, "Client EventBase threads");
DEFINE_uint32(
    tcp_tx_pool_slots, 0,
    "Ordinary-memory TX IOBuf slots per client IO worker; 0 disables");
DEFINE_uint32(
    tcp_tx_pool_bytes, 0,
    "Bytes per TCP TX pool slot; set together with tcp_tx_pool_slots");
DEFINE_uint32(
    connections, 1, "Total Rocket connections, independent of in-flight");
DEFINE_uint32(
    connection_rounds, 1, "Same-process connect/load/drain/close rounds");
DEFINE_uint32(
    connection_round_pause_ms,
    0,
    "Pause between connection rounds, outside measurement");
DEFINE_uint32(
    urma_retirement_wait_ms,
    0,
    "Final control-thread retirement observation budget; 0 disables; requires URMA process pool without prepared connections");
DEFINE_uint32(inflight, 1, "Total maximum in-flight RPCs across all threads");
DEFINE_string(load_model, "closed_loop", "closed_loop|open_loop");
DEFINE_uint64(
    rate_rps, 0, "Global scheduled arrivals/s; required for open_loop");
DEFINE_string(
    method,
    "echo_cpu",
    "noop_evb|noop_cpu|echo_evb|echo_cpu|serialize_evb|serialize_cpu");
DEFINE_string(
    iobuf_mode,
    "shared",
    "echo_* binary encoding: shared|serialize_copy; serialize_* uses ordinary binary");
DEFINE_uint32(
    request_bytes, 64, "Request payload bytes, excluding RPC framing");
DEFINE_uint32(
    response_bytes, 64, "Response payload bytes, excluding RPC framing");
DEFINE_uint32(
    work_iterations, 0, "Data-dependent integer operations in handler");
DEFINE_uint32(
    warmup_ms, 1000, "Warmup duration, excluded from measured cohort");
DEFINE_uint32(duration_ms, 5000, "Measurement duration");
DEFINE_uint32(timeout_ms, 2000, "Per-request timeout including drain");
DEFINE_bool(
    verify_payload, false, "Read and verify every response payload byte");
DEFINE_uint32(
    sample_every, 0,
    "Deterministic hash sampling at expected rate 1/N per attempt; 0 off, 1 all");
DEFINE_uint32(
    max_samples, 100000, "Maximum retained raw samples per IO thread");
DEFINE_string(run_id, "manual", "Run identifier in JSONL");
DEFINE_string(output, "-", "JSONL output path, or - for stdout");

namespace apache::thrift::transport_lab {
namespace {

using Client = TransportLabAsyncClient;
using apache::thrift::ClientReceiveState;
using apache::thrift::RequestCallback;
using apache::thrift::RocketClientChannel;

enum class Method {
  NoopEvb,
  NoopCpu,
  EchoEvb,
  EchoCpu,
  SerializeEvb,
  SerializeCpu
};
enum class Status { Success, Error, Timeout };

const char* statusName(Status status) {
  switch (status) {
    case Status::Success:
      return "success";
    case Status::Error:
      return "error";
    case Status::Timeout:
      return "timeout";
  }
  return "error";
}

void addStatus(Counts& counts, Status status) {
  switch (status) {
    case Status::Success:
      ++counts.success;
      break;
    case Status::Error:
      ++counts.error;
      break;
    case Status::Timeout:
      ++counts.timeout;
      break;
  }
}

Status classify(const folly::exception_wrapper& error) {
  if (const auto* ex = error.get_exception<
                       apache::thrift::transport::TTransportException>()) {
    if (ex->getType() ==
        apache::thrift::transport::TTransportException::TIMED_OUT) {
      return Status::Timeout;
    }
  }
  if (const auto* ex =
          error.get_exception<apache::thrift::TApplicationException>()) {
    if (ex->getType() == apache::thrift::TApplicationException::TIMEOUT) {
      return Status::Timeout;
    }
  }
  return Status::Error;
}

struct Timeline {
  uint64_t warmupBegin{0};
  uint64_t measureBegin{0};
  uint64_t measureEnd{0};
  std::mutex mutex;
  std::condition_variable readyCondition;
  size_t ready{0};
  bool go{false};
};

struct ResourceSnapshot {
  uint64_t begin{0};
  uint64_t end{0};
  rusage usage{};
  bool available{false};

  void capture() {
    begin = nowNs();
    available = getrusage(RUSAGE_SELF, &usage) == 0;
    end = nowNs();
  }
};

uint64_t cpuNs(const timeval& time) {
  return uint64_t(time.tv_sec) * 1000000000 + uint64_t(time.tv_usec) * 1000;
}

struct Sample {
  uint64_t requestId;
  uint64_t scheduled;
  uint64_t start;
  uint64_t sent;
  uint64_t replyReceived;
  uint64_t end;
  Status status;
  ClientChannelTimingSample channelTiming;
};

struct ConnectionSample {
  uint64_t id{0}, attemptBegin{0}, ready{0}, closeBegin{0}, closed{0};
  const char* status{"error"};
  const char* closeStatus{"not_started"};
  std::string error;
};

struct Statistics {
  uint64_t attempt{0};
  Counts cohort;
  Counts window;
  Counts warmup;
  uint64_t inflightAtBegin{0};
  uint64_t inflightAtEnd{0};
  uint64_t drainEnd{0};
  uint64_t samplesDropped{0};
  uint64_t scheduled{0};
  uint64_t droppedInflight{0};
  uint64_t droppedGeneratorLate{0};
  uint64_t shutdownAttempt{0}, shutdownSuccess{0}, shutdownTimeout{0},
      shutdownUnavailable{0}, shutdownErrors{0};
  Histogram successLatency;
  Histogram errorLatency;
  Histogram timeoutLatency;
  Histogram scheduledLatency;
  Histogram generatorLag;
  std::vector<Sample> samples;
  std::vector<ConnectionSample> connectionSamples;
  std::vector<std::string> transportRecords;
  std::string firstError;
  TcpTxBufferPool::Snapshot tcpTxPool;
  uint64_t tcpTxPoolWorkers{0};

  void merge(const Statistics& other) {
    attempt += other.attempt;
    cohort.merge(other.cohort);
    window.merge(other.window);
    warmup.merge(other.warmup);
    inflightAtBegin += other.inflightAtBegin;
    inflightAtEnd += other.inflightAtEnd;
    drainEnd = std::max(drainEnd, other.drainEnd);
    samplesDropped += other.samplesDropped;
    scheduled += other.scheduled;
    droppedInflight += other.droppedInflight;
    droppedGeneratorLate += other.droppedGeneratorLate;
    shutdownAttempt += other.shutdownAttempt;
    shutdownSuccess += other.shutdownSuccess;
    shutdownTimeout += other.shutdownTimeout;
    shutdownUnavailable += other.shutdownUnavailable;
    shutdownErrors += other.shutdownErrors;
    successLatency.merge(other.successLatency);
    errorLatency.merge(other.errorLatency);
    timeoutLatency.merge(other.timeoutLatency);
    tcpTxPool.merge(other.tcpTxPool);
    tcpTxPoolWorkers += other.tcpTxPoolWorkers;
    scheduledLatency.merge(other.scheduledLatency);
    generatorLag.merge(other.generatorLag);
    if (firstError.empty()) {
      firstError = other.firstError;
    }
  }
};

class Worker : public folly::EventBase::LoopCallback {
 public:
  Worker(
      size_t id,
      Method method,
      Timeline& timeline,
      uint32_t round,
      const std::string& processInstance
#ifdef TRANSPORT_LAB_HAS_URMA
      ,
      std::shared_ptr<apache::thrift::urma_rpc::Options> urmaOptions
#endif
      )
      : id_(id),
        method_(method),
        timeline_(timeline),
        round_(round),
        processInstance_(processInstance),
        sampling_(FLAGS_sample_every, id, round)
#ifdef TRANSPORT_LAB_HAS_URMA
        ,
        urmaOptions_(std::move(urmaOptions))
#endif
  {
  }

  void run() noexcept {
    try {
      const size_t connectionCount = FLAGS_connections / FLAGS_io_threads +
          (id_ < FLAGS_connections % FLAGS_io_threads);
      const size_t slotCount = FLAGS_inflight / FLAGS_io_threads +
          (id_ < FLAGS_inflight % FLAGS_io_threads);
      if (FLAGS_tcp_tx_pool_slots) {
        tcpTxPool_ = std::make_shared<TcpTxBufferPool>(
            FLAGS_tcp_tx_pool_slots, FLAGS_tcp_tx_pool_bytes);
        stats.tcpTxPoolWorkers = 1;
      }
      folly::SocketAddress address(FLAGS_host, FLAGS_port);
      stats.connectionSamples.reserve(connectionCount);
      for (size_t i = 0; i < connectionCount; ++i) {
        auto& sample = stats.connectionSamples.emplace_back();
        sample.id =
            uint64_t(round_) * FLAGS_connections + i * FLAGS_io_threads + id_;
        sample.attemptBegin = nowNs();
        folly::AsyncTransport::UniquePtr transport;
        apache::thrift::GeneratedAsyncClient::Options clientOptions;
#ifdef TRANSPORT_LAB_HAS_URMA
        if (urmaOptions_) {
          // This is the cold setup phase, before the common load timeline.
          transport = apache::thrift::urma_rpc::connect(
                          eventBase_, address, *urmaOptions_)
                          .getVia(&eventBase_);
          auto* urma =
              dynamic_cast<apache::thrift::urmalab::UrmaAsyncTransport*>(
                  transport.get());
          require(
              urma != nullptr, "URMA factory returned another transport type");
          clientOptions.setIOBufFactory(urma->makeIOBufFactory());
        } else
#endif
        {
          if (tcpTxPool_) {
            clientOptions.setIOBufFactory(tcpTxPool_->makeFactory());
          }
          auto socket = folly::AsyncSocket::newSocket(&eventBase_);
          TcpConnect callback;
          auto connected = callback.promise.getFuture();
          socket->connect(&callback, address, FLAGS_timeout_ms);
          std::move(connected).getVia(&eventBase_);
          transport = std::move(socket);
        }
        auto channel = RocketClientChannel::newChannel(std::move(transport));
        channel->setTimeout(FLAGS_timeout_ms);
        clients_.push_back(std::make_unique<Client>(
            std::move(channel), std::move(clientOptions)));
        sample.ready = nowNs();
        sample.status = "success";
      }
      payload_ = makePayload(FLAGS_request_bytes);
      const bool ordinaryBinary =
          method_ == Method::SerializeEvb || method_ == Method::SerializeCpu;
      const auto stringPayload = ordinaryBinary
          ? makeStringPayload(FLAGS_request_bytes)
          : std::string{};
      slots_.resize(slotCount);
      pending_.reserve(slotCount);
      executing_.reserve(slotCount);
      if (FLAGS_sample_every) {
        // Value-initialize and then clear to fault in retained sample storage
        // before starting the common load timeline.
        stats.samples.resize(FLAGS_max_samples);
        stats.samples.clear();
      }
      for (size_t i = 0; i < slotCount; ++i) {
        if (FLAGS_iobuf_mode == "serialize_copy") {
          slots_[i].request.data() = folly::IOBuf(
              folly::IOBuf::WRAP_BUFFER, payload_.data(), payload_.length());
        } else {
          slots_[i].request.data() = payload_.cloneAsValue();
        }
        slots_[i].request.response_bytes() = FLAGS_response_bytes;
        slots_[i].request.work_iterations() = FLAGS_work_iterations;
        if (ordinaryBinary) {
          slots_[i].serializedRequest.data() = stringPayload;
          slots_[i].serializedRequest.response_bytes() = FLAGS_response_bytes;
          slots_[i].serializedRequest.work_iterations() = FLAGS_work_iterations;
          // Reuse this slot's application decode storage between replies.
          slots_[i].serializedResponse.data()->reserve(FLAGS_response_bytes);
        }
        slots_[i].options.setTimeout(
            std::chrono::milliseconds(FLAGS_timeout_ms));
        pending_.push_back(i);
      }
      if (FLAGS_load_model == "open_loop") {
        timerFd_ = timerfd_create(CLOCK_MONOTONIC, TFD_NONBLOCK | TFD_CLOEXEC);
        require(timerFd_ >= 0, "timerfd_create failed");
        arrivalTimer_ =
            std::make_unique<ArrivalTimer>(*this, eventBase_, timerFd_);
        require(
            arrivalTimer_->registerHandler(
                folly::EventHandler::READ | folly::EventHandler::PERSIST),
            "register timerfd with EventBase failed");
      }
    } catch (const std::exception& ex) {
      setupError = ex.what();
      if (!stats.connectionSamples.empty() &&
          !stats.connectionSamples.back().ready) {
        stats.connectionSamples.back().error = setupError;
      }
    }
    {
      std::unique_lock lock(timeline_.mutex);
      ++timeline_.ready;
      timeline_.readyCondition.notify_all();
      timeline_.readyCondition.wait(lock, [&] { return timeline_.go; });
    }
    if (!setupError.empty()) {
      arrivalTimer_.reset();
      if (timerFd_ >= 0) {
        close(timerFd_);
        timerFd_ = -1;
      }
      shutdownTransports();
      clients_.clear();
      captureTcpTxPool();
      return;
    }
    if (FLAGS_load_model == "open_loop") {
      armTimer();
    } else {
      eventBase_.runInLoop(this);
    }
    eventBase_.loopForever();
    captureTransports();
    shutdownTransports();
    arrivalTimer_.reset();
    if (timerFd_ >= 0) {
      close(timerFd_);
      timerFd_ = -1;
    }
    clients_.clear(); // Every callback has completed before stopping the loop.
    captureTcpTxPool();
  }

  Statistics stats;
  std::string setupError;

 private:
  void captureTcpTxPool() noexcept {
    if (tcpTxPool_) {
      stats.tcpTxPool = tcpTxPool_->snapshot();
    }
  }

  class TcpConnect final : public folly::AsyncSocket::ConnectCallback {
   public:
    void connectSuccess() noexcept override { promise.setValue(); }
    void connectErr(
        const folly::AsyncSocketException& exception) noexcept override {
      promise.setException(exception);
    }
    folly::Promise<folly::Unit> promise;
  };

  struct Slot {
    Request request;
    Response response;
    SerializedRequest serializedRequest;
    SerializedResponse serializedResponse;
    apache::thrift::RpcOptions options;
    uint64_t requestId{0};
    uint64_t scheduled{0};
    uint64_t start{0};
    uint64_t sent{0};
    uint64_t replyReceived{0};
    ClientChannelTimingSample channelTiming;
    bool sampled{false};
    bool active{false};
  };

  class ArrivalTimer final : public folly::EventHandler {
   public:
    ArrivalTimer(Worker& owner, folly::EventBase& eventBase, int fd)
        : folly::EventHandler(&eventBase, folly::NetworkSocket::fromFd(fd)),
          owner_(owner),
          fd_(fd) {}
    void handlerReady(uint16_t) noexcept override {
      uint64_t expirations;
      (void)read(fd_, &expirations, sizeof(expirations));
      owner_.arrivals();
    }

   private:
    Worker& owner_;
    int fd_;
  };

  class Callback : public RequestCallback {
   public:
    Callback(Worker& owner, size_t slot)
        : owner_(owner), slot_(slot), requestId_(owner.slots_[slot].requestId) {}
    void requestSent() override {
      if (current() && owner_.slots_[slot_].sampled) {
        owner_.slots_[slot_].sent = nowNs();
      }
    }
    void replyReceived(ClientReceiveState&& state) override {
      if (!current()) {
        return;
      }
      // Keep control runs unchanged: this clock read is only for requests
      // whose raw client stages were explicitly requested.
      auto& slot = owner_.slots_[slot_];
      if (slot.sampled) {
        slot.replyReceived = nowNs();
        const auto& timing = state.getRpcTransportStats();
        slot.channelTiming = {
            timing.requestMetadataAndPayloadSizeBytes != 0,
            timing.requestWriteLatency.count(),
            timing.responseRoundTripLatency.count(),
            timing.firstResponsePayloadFrameLatency.count()};
      }
      auto status = Status::Success;
      try {
        switch (owner_.method_) {
          case Method::NoopEvb:
            Client::recv_noopEvb(state);
            break;
          case Method::NoopCpu:
            Client::recv_noopCpu(state);
            break;
          case Method::EchoEvb:
            Client::recv_echoEvb(slot.response, state);
            break;
          case Method::EchoCpu:
            Client::recv_echoCpu(slot.response, state);
            break;
          case Method::SerializeEvb:
            Client::recv_serializeEvb(slot.serializedResponse, state);
            break;
          case Method::SerializeCpu:
            Client::recv_serializeCpu(slot.serializedResponse, state);
            break;
        }
        if (owner_.method_ == Method::SerializeEvb ||
            owner_.method_ == Method::SerializeCpu) {
          if (*slot.serializedResponse.sequence() !=
                  *slot.serializedRequest.sequence() ||
              slot.serializedResponse.data()->size() != FLAGS_response_bytes ||
              (FLAGS_verify_payload &&
               !verifyPayload(*slot.serializedResponse.data()))) {
            throw std::runtime_error("ordinary binary response mismatch");
          }
        }
        if (owner_.method_ == Method::EchoEvb ||
            owner_.method_ == Method::EchoCpu) {
          if (*slot.response.sequence() != *slot.request.sequence() ||
              slot.response.data()->computeChainDataLength() !=
                  FLAGS_response_bytes ||
              (FLAGS_verify_payload && !verifyPayload(*slot.response.data()))) {
            throw std::runtime_error(
                "response sequence, length or payload mismatch");
          }
        }
      } catch (...) {
        auto error = folly::exception_wrapper(std::current_exception());
        status = classify(error);
        owner_.recordError(error.what().toStdString());
      }
      // Release received IOBuf leases before replenishing this slot. Retaining
      // one previous response per slot can exhaust a bounded URMA RX pool and
      // deadlock the next batch even though all previous RPCs completed.
      owner_.slots_[slot_].response = Response{};
      owner_.complete(slot_, status, requestId_);
    }
    void requestError(ClientReceiveState&& state) override {
      if (!current()) {
        return;
      }
      owner_.recordError(state.exception().what().toStdString());
      owner_.complete(slot_, classify(state.exception()), requestId_);
    }

   private:
    Worker& owner_;
    size_t slot_;
    uint64_t requestId_;

    bool current() const noexcept {
      const auto& slot = owner_.slots_[slot_];
      return slot.active && slot.requestId == requestId_;
    }
  };

  void recordError(std::string error) {
    if (stats.firstError.empty()) {
      stats.firstError = std::move(error);
    }
  }

  void captureTransports() {
    for (size_t index = 0; index < clients_.size(); ++index) {
      auto* channel =
          dynamic_cast<RocketClientChannel*>(clients_[index]->getChannel());
      auto* transport = channel ? channel->getTransport() : nullptr;
      std::ostringstream record;
      record
          << "{\"schema_version\":1,\"record_type\":\"transport_summary\""
          << ",\"run_id\":" << quote(FLAGS_run_id)
          << ",\"round_index\":" << round_
          << ",\"process_instance\":" << quote(processInstance_)
          << ",\"connection_id\":" << stats.connectionSamples[index].id
          << ",\"transport\":" << quote(FLAGS_transport)
          << ",\"role\":\"client\",\"phase\":\"connection_lifetime\""
          << ",\"capture_point\":\"after_rpc_drain_before_transport_shutdown\""
          << ",\"io_thread\":" << id_ << ",\"connection_index\":" << index
          << ",\"available\":" << (transport ? "true" : "false");
      if (transport) {
        record << ",\"app_tx_bytes\":" << transport->getAppBytesWritten()
               << ",\"app_rx_bytes\":" << transport->getAppBytesReceived()
               << ",\"raw_tx_bytes\":" << transport->getRawBytesWritten()
               << ",\"raw_rx_bytes\":" << transport->getRawBytesReceived();
#ifdef TRANSPORT_LAB_HAS_URMA
        if (auto* urma =
                dynamic_cast<apache::thrift::urmalab::UrmaAsyncTransport*>(
                    transport)) {
          record << ",\"diagnostic\":" << quote(urma->diagnostic());
          UrmaMetrics metrics;
          metrics.capture(*urma);
          metrics.write(record);
        }
#endif
      }
      record << "}";
      stats.transportRecords.push_back(record.str());
    }
  }

  void shutdownTransports() {
#ifdef TRANSPORT_LAB_HAS_URMA
    if (urmaOptions_) {
      using Transport = apache::thrift::urmalab::UrmaAsyncTransport;
      struct Result {
        Transport* transport{nullptr};
        ConnectionSample* sample{nullptr};
        bool finished{false}, success{false}, unavailable{false},
            timedOut{false};
      };
      std::vector<Result> results(clients_.size());
      stats.shutdownAttempt = clients_.size();
      for (size_t i = 0; i < clients_.size(); ++i) {
        auto* channel =
            dynamic_cast<RocketClientChannel*>(clients_[i]->getChannel());
        auto* transport = channel
            ? dynamic_cast<Transport*>(channel->getTransport())
            : nullptr;
        auto& result = results[i];
        result.transport = transport;
        result.sample = &stats.connectionSamples[i];
        result.sample->closeBegin = nowNs();
        if (!transport) {
          result.finished = result.unavailable = true;
          result.sample->closeStatus = "unavailable";
        } else {
          transport->closeGracefully(
              [](void* context, bool success) noexcept {
                auto& outcome = *static_cast<Result*>(context);
                outcome.finished = true;
                outcome.success = success;
                outcome.sample->closed = nowNs();
                outcome.sample->closeStatus = success ? "success" : "error";
              },
              &result);
        }
      }
      const auto deadline = nowNs() + uint64_t{6000} * 1000000;
      while (nowNs() < deadline &&
             std::any_of(results.begin(), results.end(), [](const auto& r) {
               return !r.finished;
             })) {
        eventBase_.loopOnce(EVLOOP_NONBLOCK);
      }
      for (auto& result : results) {
        if (!result.finished) {
          result.timedOut = true;
          result.transport->closeNow(); // Callback contexts remain alive.
          result.sample->closeStatus = "timeout";
        }
        stats.shutdownSuccess += result.success;
        stats.shutdownTimeout += result.timedOut;
        stats.shutdownUnavailable += result.unavailable;
        stats.shutdownErrors +=
            !result.success && !result.timedOut && !result.unavailable;
      }
      return;
    }
#endif
    for (size_t i = 0; i < clients_.size(); ++i) {
      auto& sample = stats.connectionSamples[i];
      sample.closeBegin = nowNs();
      auto* channel =
          dynamic_cast<RocketClientChannel*>(clients_[i]->getChannel());
      auto* transport = channel ? channel->getTransport() : nullptr;
      if (transport) {
        // TCP records local close return; it does not claim peer-side teardown.
        transport->close();
        sample.closed = nowNs();
        sample.closeStatus = "success";
      } else {
        sample.closeStatus = "unavailable";
      }
    }
  }

  void runLoopCallback() noexcept override {
    executing_.clear();
    executing_.swap(pending_);
    for (size_t slot : executing_) {
      if (nowNs() < timeline_.measureEnd) {
        issue(slot, 0);
      }
    }
    executing_.clear();
    if (active_ == 0 && pending_.empty()) {
      eventBase_.terminateLoopSoon();
    }
  }

  uint64_t scheduledAt(uint64_t localOrdinal) const {
    const auto globalOrdinal =
        static_cast<unsigned __int128>(localOrdinal) * FLAGS_io_threads + id_;
    return timeline_.warmupBegin +
        static_cast<uint64_t>(globalOrdinal * 1000000000 / FLAGS_rate_rps);
  }

  uint64_t localArrivalsBefore(uint64_t deadline) const {
    const auto delta = deadline - timeline_.warmupBegin;
    const auto globalCount =
        (static_cast<unsigned __int128>(delta) * FLAGS_rate_rps + 999999999) /
        1000000000;
    if (globalCount <= id_) {
      return 0;
    }
    return static_cast<uint64_t>(
        (globalCount - id_ + FLAGS_io_threads - 1) / FLAGS_io_threads);
  }

  void armTimer() noexcept {
    const auto deadline =
        std::min(scheduledAt(nextArrival_), timeline_.measureEnd);
    itimerspec spec{};
    spec.it_value.tv_sec = deadline / 1000000000;
    spec.it_value.tv_nsec = deadline % 1000000000;
    if (timerfd_settime(timerFd_, TFD_TIMER_ABSTIME, &spec, nullptr) != 0) {
      setupError = "timerfd_settime failed";
      openFinished_ = true;
      if (active_ == 0) {
        eventBase_.terminateLoopSoon();
      }
    }
  }

  void arrivals() noexcept {
    // At most 64 arrivals in one callback, so a late generator does not
    // monopolize the EventBase. Re-arm the original absolute schedule.
    for (size_t batch = 0; batch < 64; ++batch) {
      const auto now = nowNs();
      if (now >= timeline_.measureEnd) {
        const auto endOrdinal = localArrivalsBefore(timeline_.measureEnd);
        const auto beginOrdinal = localArrivalsBefore(timeline_.measureBegin);
        const auto remaining = endOrdinal -
            std::min(endOrdinal, std::max(nextArrival_, beginOrdinal));
        stats.scheduled += remaining;
        stats.droppedGeneratorLate += remaining;
        nextArrival_ = endOrdinal;
        openFinished_ = true;
        if (active_ == 0) {
          eventBase_.terminateLoopSoon();
        }
        return;
      }
      const uint64_t scheduled = scheduledAt(nextArrival_);
      if (scheduled > now || scheduled >= timeline_.measureEnd) {
        break;
      }
      ++nextArrival_;
      const bool measured = scheduled >= timeline_.measureBegin;
      stats.scheduled += measured;
      if (pending_.empty()) {
        stats.droppedInflight += measured;
        continue;
      }
      const auto slot = pending_.back();
      pending_.pop_back();
      if (!issue(slot, scheduled)) {
        pending_.push_back(slot);
        stats.droppedGeneratorLate += measured;
      }
    }
    armTimer();
  }

  bool issue(size_t index, uint64_t scheduled) noexcept {
    auto& slot = slots_[index];
    slot.requestId = (static_cast<uint64_t>(id_) << 48) | ++sequence_;
    slot.request.sequence() = static_cast<int64_t>(slot.requestId);
    slot.serializedRequest.sequence() = static_cast<int64_t>(slot.requestId);
    slot.start = nowNs();
    if (slot.start >= timeline_.measureEnd) {
      return false;
    }
    slot.scheduled = scheduled;
    slot.sent = 0;
    slot.replyReceived = 0;
    // Control (sample_every=0) retains its short-circuit and does no hash work.
    slot.sampled = FLAGS_sample_every && sampling_.select(sequence_);
    if (slot.sampled) {
      slot.channelTiming = {};
    }
    const auto populationTime = scheduled ? scheduled : slot.start;
    if (populationTime >= timeline_.measureBegin &&
        populationTime < timeline_.measureEnd) {
      ++stats.attempt;
      if (scheduled) {
        stats.generatorLag.add(slot.start - scheduled);
      }
    }
    ++active_;
    slot.active = true;
    const uint64_t requestId = slot.requestId;
    auto* client = clients_[nextConnection_++ % clients_.size()].get();
    try {
      auto callback = std::make_unique<Callback>(*this, index);
      switch (method_) {
        case Method::NoopEvb:
          client->noopEvb(slot.options, std::move(callback));
          break;
        case Method::NoopCpu:
          client->noopCpu(slot.options, std::move(callback));
          break;
        case Method::EchoEvb:
          client->echoEvb(slot.options, std::move(callback), slot.request);
          break;
        case Method::EchoCpu:
          client->echoCpu(slot.options, std::move(callback), slot.request);
          break;
        case Method::SerializeEvb:
          client->serializeEvb(
              slot.options, std::move(callback), slot.serializedRequest);
          break;
        case Method::SerializeCpu:
          client->serializeCpu(
              slot.options, std::move(callback), slot.serializedRequest);
          break;
      }
    } catch (...) {
      auto error = folly::exception_wrapper(std::current_exception());
      recordError(error.what().toStdString());
      complete(index, classify(error), requestId);
    }
    return true;
  }

  void complete(size_t index, Status status, uint64_t requestId) noexcept {
    auto& slot = slots_[index];
    // Serialization can throw after RequestClientCallback::Ptr has already
    // delivered its detach error from its deleter. Do not complete twice from
    // that callback and issue()'s catch, or decrement active_ for an old slot.
    if (!slot.active || slot.requestId != requestId) {
      return;
    }
    slot.active = false;
    const uint64_t end = nowNs();
    const auto populationTime = slot.scheduled ? slot.scheduled : slot.start;
    const bool inCohort = populationTime >= timeline_.measureBegin &&
        populationTime < timeline_.measureEnd;
    if (inCohort) {
      addStatus(stats.cohort, status);
      auto& histogram = status == Status::Success ? stats.successLatency
          : status == Status::Timeout             ? stats.timeoutLatency
                                                  : stats.errorLatency;
      histogram.add(end - slot.start);
      if (slot.scheduled && status == Status::Success) {
        stats.scheduledLatency.add(end - slot.scheduled);
      }
      if (slot.sampled) {
        if (stats.samples.size() < FLAGS_max_samples) {
          stats.samples.push_back(
              {slot.requestId,
               slot.scheduled,
               slot.start,
               slot.sent,
               slot.replyReceived,
               end,
               status,
               slot.channelTiming});
        } else {
          ++stats.samplesDropped;
        }
      }
    } else {
      addStatus(stats.warmup, status);
    }
    if (end >= timeline_.measureBegin && end < timeline_.measureEnd) {
      addStatus(stats.window, status);
    }
    // Derived after drain from request intervals, so timer delivery delay does
    // not shift the measurement boundaries or boundary in-flight counts.
    stats.inflightAtBegin +=
        slot.start < timeline_.measureBegin && end >= timeline_.measureBegin;
    stats.inflightAtEnd +=
        slot.start < timeline_.measureEnd && end >= timeline_.measureEnd;
    stats.drainEnd = std::max(stats.drainEnd, end);
    --active_;
    if (FLAGS_load_model == "open_loop") {
      pending_.push_back(index);
      if (openFinished_ && active_ == 0) {
        eventBase_.terminateLoopSoon();
      }
    } else if (end < timeline_.measureEnd) {
      pending_.push_back(index);
      eventBase_.runInLoop(this);
    } else if (active_ == 0 && pending_.empty()) {
      eventBase_.terminateLoopSoon();
    }
  }

  size_t id_;
  Method method_;
  Timeline& timeline_;
  uint32_t round_;
  const std::string& processInstance_;
  const RequestSampling sampling_;
  folly::EventBase eventBase_;
  std::shared_ptr<TcpTxBufferPool> tcpTxPool_;
  std::vector<std::unique_ptr<Client>> clients_;
  folly::IOBuf payload_;
  std::vector<Slot> slots_;
  std::vector<size_t> pending_;
  std::vector<size_t> executing_;
  uint64_t sequence_{0};
  uint64_t nextConnection_{0};
  size_t active_{0};
  std::unique_ptr<ArrivalTimer> arrivalTimer_;
  int timerFd_{-1};
  uint64_t nextArrival_{0};
  bool openFinished_{false};
#ifdef TRANSPORT_LAB_HAS_URMA
  std::shared_ptr<apache::thrift::urma_rpc::Options> urmaOptions_;
#endif
};

void writeConnectionRecords(
    std::ostream& out,
    const std::vector<std::unique_ptr<Worker>>& workers,
    uint32_t round,
    const std::string& processInstance) {
  uint64_t attempted = 0;
  for (const auto& worker : workers) {
    for (const auto& sample : worker->stats.connectionSamples) {
      ++attempted;
      out << "{\"schema_version\":1,\"record_type\":\"connection_sample\""
          << ",\"run_id\":" << quote(FLAGS_run_id)
          << ",\"role\":\"client\",\"process_instance\":"
          << quote(processInstance) << ",\"pid\":" << getpid()
          << ",\"round_index\":" << round << ",\"connection_id\":" << sample.id
          << ",\"transport\":" << quote(FLAGS_transport)
          << ",\"phase\":" << quote(round ? "churn" : "cold")
          << ",\"status\":" << quote(sample.status)
          << ",\"close_status\":" << quote(sample.closeStatus)
          << ",\"attempt_begin_ns\":" << sample.attemptBegin
          << ",\"ready_semantics\":\"transport_established_and_Rocket_channel_constructed\""
          << ",\"close_semantics\":"
          << quote(
                 FLAGS_transport == "tcp" ? "local_close_return"
                                          : "protocol_shutdown_callback");
      if (sample.ready)
        out << ",\"ready_ns\":" << sample.ready;
      if (sample.closeBegin)
        out << ",\"close_begin_ns\":" << sample.closeBegin;
      if (sample.closed)
        out << ",\"closed_ns\":" << sample.closed;
      if (!sample.error.empty())
        out << ",\"error\":" << quote(sample.error);
      out << "}\n";
    }
  }
  out << "{\"schema_version\":1,\"record_type\":\"connection_coverage\""
      << ",\"run_id\":" << quote(FLAGS_run_id)
      << ",\"role\":\"client\",\"process_instance\":" << quote(processInstance)
      << ",\"round_index\":" << round << ",\"planned\":" << FLAGS_connections
      << ",\"attempted\":" << attempted << ",\"records\":" << attempted
      << ",\"dropped\":0,\"complete\":"
      << (attempted == FLAGS_connections ? "true" : "false") << "}\n";
}

void writeResults(
    std::ostream& out,
    const Timeline& timeline,
    const Statistics& stats,
    const std::vector<std::unique_ptr<Worker>>& workers,
    const ResourceSnapshot& resourceBegin,
    const ResourceSnapshot& resourceEnd,
    uint32_t round,
    const std::string& processInstance) {
  out << std::setprecision(20);
  ClientStageProfile clientStages;
  ClientChannelTimingProfile clientChannelTiming;
  for (const auto& worker : workers) {
    for (const auto& record : worker->stats.transportRecords) {
      out << record << '\n';
    }
    for (const auto& sample : worker->stats.samples) {
      clientStages.add(
          sample.status == Status::Success, sample.start, sample.sent,
          sample.replyReceived, sample.end);
      clientChannelTiming.add(
          sample.status == Status::Success, sample.channelTiming);
      out << "{\"schema_version\":1,\"record_type\":\"request\",\"run_id\":"
          << quote(FLAGS_run_id) << ",\"transport\":" << quote(FLAGS_transport)
          << ",\"round_index\":" << round
          << ",\"process_instance\":" << quote(processInstance)
          << ",\"phase\":\"measure\""
          << ",\"request_id\":" << sample.requestId
          << ",\"status\":" << quote(statusName(sample.status))
          << ",\"start_ns\":" << sample.start << ",\"end_ns\":" << sample.end;
      if (sample.scheduled) {
        out << ",\"scheduled_ns\":" << sample.scheduled;
      }
      out << ",\"request_sent_ns\":" << sample.sent
          << ",\"reply_received_ns\":" << sample.replyReceived
          << ",\"channel_timing\":";
      sample.channelTiming.writeJson(out);
      out << "}\n";
    }
  }
  const uint64_t elapsed = timeline.measureEnd - timeline.measureBegin;
  out << "{\"schema_version\":1,\"record_type\":\"summary\",\"run_id\":"
      << quote(FLAGS_run_id) << ",\"transport\":" << quote(FLAGS_transport)
      << ",\"round_index\":" << round
      << ",\"connection_rounds\":" << FLAGS_connection_rounds
      << ",\"process_instance\":" << quote(processInstance)
      << ",\"phase\":\"measure\",\"load_model\":" << quote(FLAGS_load_model)
      << ",\"rate_rps\":" << FLAGS_rate_rps
      << ",\"method\":" << quote(FLAGS_method)
      << ",\"iobuf_mode\":" << quote(FLAGS_iobuf_mode)
      << ",\"transport_shutdown\":{\"attempt\":" << stats.shutdownAttempt
      << ",\"success\":" << stats.shutdownSuccess
      << ",\"timeout\":" << stats.shutdownTimeout
      << ",\"unavailable\":" << stats.shutdownUnavailable
      << ",\"error\":" << stats.shutdownErrors << "}"
      << ",\"io_threads\":" << FLAGS_io_threads
      << ",\"tcp_tx_pool\":{\"enabled\":"
      << (FLAGS_tcp_tx_pool_slots ? "true" : "false")
      << ",\"status\":" << quote(!FLAGS_tcp_tx_pool_slots ? "disabled"
          : stats.tcpTxPoolWorkers == FLAGS_io_threads ? "available" : "incomplete")
      << ",\"slots_per_worker\":" << FLAGS_tcp_tx_pool_slots
      << ",\"bytes_per_slot\":" << FLAGS_tcp_tx_pool_bytes
      << ",\"initialized_workers\":" << stats.tcpTxPoolWorkers
      << ",\"acquire_calls\":" << stats.tcpTxPool.acquireCalls
      << ",\"successful_buffers\":" << stats.tcpTxPool.successfulBuffers
      << ",\"returned_slots\":" << stats.tcpTxPool.returnedSlots
      << ",\"misses\":" << stats.tcpTxPool.misses
      << ",\"oversized_requests\":" << stats.tcpTxPool.oversizedRequests
      << ",\"metadata_failures\":" << stats.tcpTxPool.metadataFailures
      << ",\"live_slots\":" << stats.tcpTxPool.liveSlots
      << ",\"peak_live_slots_sum\":" << stats.tcpTxPool.peakLiveSlots
      << ",\"retained_data_bytes\":" << stats.tcpTxPool.retainedDataBytes
      << ",\"retained_metadata_bytes\":" << stats.tcpTxPool.retainedMetadataBytes
      << ",\"scope\":\"worker pool lifetime incl warmup/drain; snapshot after client teardown; peak is sum of worker peaks; TX encoding only, no RX/application allocation claim\"}"
      << ",\"connections\":" << FLAGS_connections
      << ",\"inflight\":" << FLAGS_inflight
      << ",\"request_bytes\":" << FLAGS_request_bytes
      << ",\"response_bytes\":" << FLAGS_response_bytes
      << ",\"work_iterations\":" << FLAGS_work_iterations
      << ",\"warmup_ms\":" << FLAGS_warmup_ms
      << ",\"duration_ms\":" << FLAGS_duration_ms
      << ",\"timeout_ms\":" << FLAGS_timeout_ms
      << ",\"verify_payload\":" << (FLAGS_verify_payload ? "true" : "false")
      << ",\"elapsed_ns\":" << elapsed << ",\"attempt\":" << stats.attempt
      << ",";
  stats.cohort.writeJsonMembers(out);
  out << ",\"success_rps\":"
      << static_cast<long double>(stats.window.success) * 1000000000.0L /
          elapsed
      << ",\"window\":{\"begin_ns\":" << timeline.measureBegin
      << ",\"end_ns\":" << timeline.measureEnd
      << ",\"inflight_at_begin\":" << stats.inflightAtBegin
      << ",\"inflight_at_end\":" << stats.inflightAtEnd << ",";
  stats.window.writeJsonMembers(out);
  out << "},\"cohort\":{\"attempt\":" << stats.attempt << ",";
  stats.cohort.writeJsonMembers(out);
  out << ",\"drain_ns\":"
      << (stats.drainEnd > timeline.measureEnd
              ? stats.drainEnd - timeline.measureEnd
              : 0)
      << "},\"warmup\":{";
  stats.warmup.writeJsonMembers(out);
  out << "},\"scheduled\":" << stats.scheduled
      << ",\"dropped_inflight\":" << stats.droppedInflight
      << ",\"dropped_generator_late\":" << stats.droppedGeneratorLate
      << ",\"latency_population\":"
      << quote(
             FLAGS_load_model == "open_loop"
                 ? "accepted successful requests scheduled in measurement window"
                 : "successful requests started in measurement window")
      << ",\"latency_ns\":";
  stats.successLatency.writeJson(out);
  out << ",\"error_latency_ns\":";
  stats.errorLatency.writeJson(out);
  out << ",\"timeout_latency_ns\":";
  stats.timeoutLatency.writeJson(out);
  out << ",\"scheduled_latency_ns\":";
  stats.scheduledLatency.writeJson(out);
  out << ",\"generator_lag_ns\":";
  stats.generatorLag.writeJson(out);
  out << ",\"client_stages\":";
  clientStages.writeJson(out);
  out << ",\"client_channel_timing\":";
  clientChannelTiming.writeJson(out);
  out << ",\"sample_every\":" << FLAGS_sample_every
      << ",\"sample_policy\":{\"name\":\"splitmix64_threshold_v1\""
      << ",\"enabled\":" << (FLAGS_sample_every ? "true" : "false")
      << ",\"seed_scope\":\"fixed_base_worker_and_round\""
      << ",\"selection\":\"issue-time expected 1/N, not periodic or fixed count\""
      << ",\"max_samples_per_worker\":" << FLAGS_max_samples
      << ",\"retained\":" << clientStages.retainedSamples
      << ",\"selected_in_cohort\":"
      << clientStages.retainedSamples + stats.samplesDropped
      << ",\"scope\":\"completed measurement-cohort attempts; retention in completion order; cap may bias retained population\"}"
      << ",\"samples_dropped\":" << stats.samplesDropped
      << ",\"first_error\":" << quote(stats.firstError);
  if (resourceBegin.available && resourceEnd.available) {
    const auto& begin = resourceBegin.usage;
    const auto& end = resourceEnd.usage;
    out << ",\"resource_window\":{\"source\":\"getrusage_RUSAGE_SELF\""
        << ",\"begin_monotonic_ns\":" << resourceBegin.begin
        << ",\"begin_read_end_ns\":" << resourceBegin.end
        << ",\"end_monotonic_ns\":" << resourceEnd.begin
        << ",\"end_read_end_ns\":" << resourceEnd.end
        << ",\"user_cpu_ns\":" << cpuNs(end.ru_utime) - cpuNs(begin.ru_utime)
        << ",\"system_cpu_ns\":" << cpuNs(end.ru_stime) - cpuNs(begin.ru_stime)
        << ",\"voluntary_context_switches\":" << end.ru_nvcsw - begin.ru_nvcsw
        << ",\"involuntary_context_switches\":"
        << end.ru_nivcsw - begin.ru_nivcsw
        << ",\"minor_faults\":" << end.ru_minflt - begin.ru_minflt
        << ",\"major_faults\":" << end.ru_majflt - begin.ru_majflt << "}";
  }
  out << "}\n";
}

} // namespace
} // namespace apache::thrift::transport_lab

int main(int argc, char** argv) {
  const folly::Init init(&argc, &argv);
  using namespace apache::thrift::transport_lab;
  try {
    validateTransport();
    require(
        bool(FLAGS_tcp_tx_pool_slots) == bool(FLAGS_tcp_tx_pool_bytes),
        "tcp_tx_pool_slots and tcp_tx_pool_bytes must both be zero or positive");
    if (FLAGS_tcp_tx_pool_slots) {
      require(FLAGS_transport == "tcp", "TCP TX pool is supported only with tcp");
      TcpTxBufferPool::validate(FLAGS_tcp_tx_pool_slots, FLAGS_tcp_tx_pool_bytes);
      const uint64_t perWorker =
          uint64_t(FLAGS_tcp_tx_pool_slots) * FLAGS_tcp_tx_pool_bytes;
      require(
          FLAGS_io_threads > 0 &&
              FLAGS_io_threads <= TcpTxBufferPool::kMaxRetainedDataBytes / perWorker,
          "TCP TX pool process retained data exceeds 512 MiB");
    }
    require(
        !FLAGS_urma_retirement_wait_ms ||
            (FLAGS_transport == "urma" && FLAGS_urma_process_pool &&
             !FLAGS_urma_prepared_connections),
        "urma_retirement_wait_ms requires URMA process pool and prepared_connections=0");
    require(
        FLAGS_io_threads > 0 && FLAGS_io_threads < 32768, "invalid io_threads");
    require(
        FLAGS_connections >= FLAGS_io_threads,
        "connections must be at least io_threads");
    require(
        FLAGS_inflight >= FLAGS_io_threads,
        "inflight must be at least io_threads");
    require(
        FLAGS_duration_ms > 0 && FLAGS_timeout_ms > 0,
        "duration and timeout must be positive");
    require(
        FLAGS_load_model == "closed_loop" || FLAGS_load_model == "open_loop",
        "invalid load_model");
    require(
        FLAGS_load_model != "open_loop" ||
            (FLAGS_rate_rps > 0 && FLAGS_rate_rps <= 1000000000ULL),
        "open_loop requires 0 < rate_rps <= 1e9");
    require(
        FLAGS_load_model != "closed_loop" || FLAGS_rate_rps == 0,
        "closed_loop does not accept rate_rps");
    require(FLAGS_port > 0 && FLAGS_port <= 65535, "invalid port");
    require(
        FLAGS_request_bytes <= INT32_MAX && FLAGS_response_bytes <= INT32_MAX,
        "payload length exceeds IDL i32 range");
    require(
        FLAGS_work_iterations <= INT32_MAX, "work_iterations exceeds IDL i32");
    require(
        FLAGS_iobuf_mode == "shared" || FLAGS_iobuf_mode == "serialize_copy",
        "iobuf_mode must be shared or serialize_copy");
    Method method;
    if (FLAGS_method == "noop_evb")
      method = Method::NoopEvb;
    else if (FLAGS_method == "noop_cpu")
      method = Method::NoopCpu;
    else if (FLAGS_method == "echo_evb")
      method = Method::EchoEvb;
    else if (FLAGS_method == "echo_cpu")
      method = Method::EchoCpu;
    else if (FLAGS_method == "serialize_evb")
      method = Method::SerializeEvb;
    else if (FLAGS_method == "serialize_cpu")
      method = Method::SerializeCpu;
    else
      throw std::invalid_argument("unknown method");
    require(
        (method != Method::NoopEvb && method != Method::NoopCpu) ||
            (FLAGS_request_bytes == 0 && FLAGS_response_bytes == 0 &&
             FLAGS_work_iterations == 0),
        "noop requires request_bytes=0 response_bytes=0 work_iterations=0");
    std::ofstream outputFile;
    if (FLAGS_output != "-") {
      outputFile.open(FLAGS_output);
      require(outputFile.good(), "cannot open output");
    }
    require(FLAGS_connection_rounds > 0, "connection_rounds must be positive");
    auto& output = FLAGS_output == "-" ? std::cout : outputFile;
    const auto processInstance =
        std::to_string(getpid()) + "-" + std::to_string(nowNs());
#ifdef TRANSPORT_LAB_HAS_URMA
    require(
        FLAGS_transport != "urma" ||
            FLAGS_urma_max_connections >= FLAGS_connections,
        "urma_max_connections must cover all client connections");
    auto urmaOptions = makeUrmaOptions();
    writeProcessPoolSnapshot(
        output,
        urmaOptions,
        FLAGS_run_id,
        processInstance,
        "client",
        "after_prewarm");
#endif
    int result = 0;
    for (uint32_t round = 0; round < FLAGS_connection_rounds; ++round) {
#ifdef TRANSPORT_LAB_HAS_URMA
      writeProcessPoolSnapshot(
          output,
          urmaOptions,
          FLAGS_run_id,
          processInstance,
          "client",
          "before_round",
          round);
#endif
      Timeline timeline;
      std::vector<std::unique_ptr<Worker>> workers;
      std::vector<std::thread> threads;
      for (size_t i = 0; i < FLAGS_io_threads; ++i) {
        workers.push_back(std::make_unique<Worker>(
            i,
            method,
            timeline,
            round,
            processInstance
#ifdef TRANSPORT_LAB_HAS_URMA
            ,
            urmaOptions
#endif
            ));
        threads.emplace_back(
            [worker = workers.back().get()] { worker->run(); });
      }
      {
        std::unique_lock lock(timeline.mutex);
        timeline.readyCondition.wait(
            lock, [&] { return timeline.ready == FLAGS_io_threads; });
        timeline.warmupBegin = nowNs();
        timeline.measureBegin =
            timeline.warmupBegin + uint64_t(FLAGS_warmup_ms) * 1000000;
        timeline.measureEnd =
            timeline.measureBegin + uint64_t(FLAGS_duration_ms) * 1000000;
        timeline.go = true;
        timeline.readyCondition.notify_all();
      }
      ResourceSnapshot resourceBegin;
      ResourceSnapshot resourceEnd;
      std::this_thread::sleep_until(
          Clock::time_point(std::chrono::nanoseconds(timeline.measureBegin)));
      resourceBegin.capture();
      std::this_thread::sleep_until(
          Clock::time_point(std::chrono::nanoseconds(timeline.measureEnd)));
      resourceEnd.capture();
      for (auto& thread : threads) {
        thread.join();
      }
      writeConnectionRecords(output, workers, round, processInstance);
#ifdef TRANSPORT_LAB_HAS_URMA
      writeProcessPoolSnapshot(
          output,
          urmaOptions,
          FLAGS_run_id,
          processInstance,
          "client",
          "after_connections_closed",
          round);
#endif
      Statistics combined;
      for (const auto& worker : workers) {
        if (!worker->setupError.empty()) {
          throw std::runtime_error(
              "worker setup failed: " + worker->setupError);
        }
        combined.merge(worker->stats);
      }
      require(
          combined.attempt ==
              combined.cohort.success + combined.cohort.error +
                  combined.cohort.timeout + combined.cohort.cancelled,
          "cohort accounting failed after drain");
      require(
          FLAGS_load_model != "open_loop" ||
              combined.scheduled ==
                  combined.attempt + combined.droppedInflight +
                      combined.droppedGeneratorLate,
          "open-loop arrival accounting failed after drain");
      writeResults(
          output,
          timeline,
          combined,
          workers,
          resourceBegin,
          resourceEnd,
          round,
          processInstance);
      output.flush();
      result |= combined.cohort.error || combined.cohort.timeout ||
              combined.shutdownTimeout || combined.shutdownUnavailable ||
              combined.shutdownErrors || combined.cohort.success == 0
          ? 2
          : 0;
      workers.clear();
#ifdef TRANSPORT_LAB_HAS_URMA
      writeProcessPoolSnapshot(
          output,
          urmaOptions,
          FLAGS_run_id,
          processInstance,
          "client",
          "after_workers_destroyed",
          round);
#endif
      if (result)
        break;
      if (round + 1 < FLAGS_connection_rounds &&
          FLAGS_connection_round_pause_ms) {
        std::this_thread::sleep_for(
            std::chrono::milliseconds(FLAGS_connection_round_pause_ms));
      }
    }
#ifdef TRANSPORT_LAB_HAS_URMA
    if (FLAGS_urma_retirement_wait_ms) {
      // All worker EventBases and their registered IOBuf factories are gone.
      // Keep Options (including RetirementService and the process pool) alive
      // while its background owner drains notifications and releases leases.
      writeProcessPoolSnapshot(
          output,
          urmaOptions,
          FLAGS_run_id,
          processInstance,
          "client",
          "before_retirement_wait");
      output.flush();
      const auto wait = waitForRetirement(
          uint64_t{FLAGS_urma_retirement_wait_ms} * 1000000,
          [&] {
            RetirementObservation observation;
            observation.pendingRetirements =
                urmaOptions->retirement->quarantined();
            const auto native = urmaOptions->processPool->snapshotStats();
            const auto memory =
                urmaOptions->processPool->memoryPool()->snapshotStats();
            observation.connectionsActive = native.connectionsActive;
            observation.importedActiveRefs = native.importedActiveRefs;
            for (const auto count : native.retirePending) {
              observation.retirePendingTotal += count;
            }
            observation.txInUse = memory.txInUse;
            observation.receiveWindowsInUse = memory.receiveWindowsInUse;
            observation.quarantinedTxSlots = memory.quarantinedTxSlots;
            observation.quarantinedReceiveWindows =
                memory.quarantinedReceiveWindows;
            observation.retireCompletions = native.retireCompletions;
            observation.failed = native.failed;
            observation.asyncConsumerDead = native.asyncConsumerDead;
            observation.asyncFaults = native.asyncFaults;
            observation.retireWaitErrors = native.retireWaitErrors;
            observation.retireNotifyFdErrors = native.retireNotifyFdErrors;
            return observation;
          },
          [] { return nowNs(); },
          [](uint64_t ns) {
            std::this_thread::sleep_for(std::chrono::nanoseconds(ns));
          });
      const auto& metrics = wait.final;
      output << "{\"schema_version\":1,\"record_type\":\"retirement_wait\""
             << ",\"run_id\":" << quote(FLAGS_run_id)
             << ",\"process_instance\":" << quote(processInstance)
             << ",\"role\":\"client\",\"stage\":\"after_retirement_wait\""
             << ",\"status\":" << quote(retirementWaitStatusName(wait.status))
             << ",\"budget_ms\":" << FLAGS_urma_retirement_wait_ms
             << ",\"begin_ns\":" << wait.beginNs << ",\"end_ns\":" << wait.endNs
             << ",\"elapsed_ns\":" << wait.endNs - wait.beginNs
             << ",\"samples\":" << wait.samples
             << ",\"metrics\":{\"pending_retirements\":"
             << metrics.pendingRetirements
             << ",\"connections_active\":" << metrics.connectionsActive
             << ",\"imported_active_refs\":" << metrics.importedActiveRefs
             << ",\"retire_pending_total\":" << metrics.retirePendingTotal
             << ",\"tx_in_use\":" << metrics.txInUse
             << ",\"receive_windows_in_use\":" << metrics.receiveWindowsInUse
             << ",\"quarantined_tx_slots\":" << metrics.quarantinedTxSlots
             << ",\"quarantined_receive_windows\":"
             << metrics.quarantinedReceiveWindows
             << ",\"retire_completions\":" << metrics.retireCompletions
             << ",\"failed\":" << (metrics.failed ? "true" : "false")
             << ",\"async_consumer_dead\":"
             << (metrics.asyncConsumerDead ? "true" : "false")
             << ",\"async_faults\":" << metrics.asyncFaults
             << ",\"retire_wait_errors\":" << metrics.retireWaitErrors
             << ",\"retire_notify_fd_errors\":" << metrics.retireNotifyFdErrors
             << "}}\n";
      writeProcessPoolSnapshot(
          output,
          urmaOptions,
          FLAGS_run_id,
          processInstance,
          "client",
          "after_retirement_wait");
      output.flush();
      if (wait.status != RetirementWaitStatus::Complete) {
        result |= 2;
      }
    }
#endif
    return result;
  } catch (const std::exception& ex) {
    std::cerr << "transport_lab_client: " << ex.what() << '\n';
    return 1;
  }
}
