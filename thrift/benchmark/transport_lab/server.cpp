// SPDX-License-Identifier: Apache-2.0
#include "Common.h"
#include "SchedulingProfile.h"
#include "ServerConfig.h"
#include "ServerStageProfile.h"
#include "ServerTransportProfile.h"
#include "StageProfile.h"
#include "TransportConfig.h"

#include <unistd.h>
#include <atomic>
#include <csignal>
#include <iostream>
#include <memory>
#include <mutex>
#include <thread>

#include <folly/SocketAddress.h>
#include <folly/init/Init.h>
#include <folly/io/async/AsyncSocketTransport.h>
#include <folly/system/ThreadId.h>
#include <thrift/benchmark/transport_lab/gen-cpp2/TransportLab.h>
#include <thrift/lib/cpp/server/TServerEventHandler.h>
#include <thrift/lib/cpp/server/TServerObserver.h>
#include <thrift/lib/cpp2/server/Cpp2ConnContext.h>
#include <thrift/lib/cpp2/server/ThriftServer.h>

DEFINE_string(host, "127.0.0.1", "Address on which to listen");
DEFINE_int32(port, 18181, "Server TCP port");
DEFINE_uint32(io_threads, 1, "Server EventBase threads");
DEFINE_uint32(cpu_threads, 1, "Server CPU executor threads");
DEFINE_uint32(max_connections, 128, "Server connection admission limit");
DEFINE_uint32(max_requests, 4096, "Server outstanding request admission limit");
DEFINE_uint32(
    transport_records,
    4096,
    "Preallocated server connection transport snapshots");
DEFINE_uint32(max_request_bytes, 1048576, "Maximum accepted request payload");
DEFINE_uint32(
    max_response_bytes, 1048576, "Prebuilt immutable response payload");
DEFINE_uint32(max_work_iterations, 100000000, "Maximum accepted CPU work");
DEFINE_bool(verify_request, false, "Read and verify every input payload byte");
DEFINE_string(
    iobuf_mode,
    "shared",
    "echo_* binary encoding: shared|serialize_copy; serialize_* uses ordinary binary");
DEFINE_bool(
    enable_observer, true, "Enable health counters and sampled stage timing");
DEFINE_uint32(
    sample_every, 1000, "Server observer interval N, 0 disables timing");
DEFINE_uint32(
    observer_records, 0,
    "Preallocated retained same-call server stage timestamps; 0 disables");
DEFINE_uint32(
    profile_every, 0, "Processor decode/encode sampling interval, 0 disables");
DEFINE_uint32(
    profile_contexts, 4096, "Preallocated concurrent sampled contexts");
DEFINE_uint32(
    profile_records, 100000, "Preallocated retained processor samples");
DEFINE_uint32(
    scheduler_sample_every, 0, "CPU task and IO loop sample interval, 0 off");
DEFINE_uint32(
    duration_ms, 0, "Stop this process after N ms serving; 0 waits for signal");
DEFINE_string(run_id, "manual", "Run identifier");
DEFINE_string(output, "-", "Final server JSONL path, or - for stdout");
DEFINE_string(ready_file, "", "Write readiness JSON after preServe");

namespace apache::thrift::transport_lab {
namespace {

volatile std::sig_atomic_t stopRequested = 0;
void signalHandler(int) {
  stopRequested = 1;
}

struct ConnectionCounts {
  std::atomic<uint64_t> tcp{0}, urma{0}, other{0}, rejectedTransport{0};
  std::string observed() const {
    if (tcp.load() && !urma.load() && !other.load()) {
      return "tcp";
    }
    if (urma.load() && !tcp.load() && !other.load()) {
      return "urma";
    }
    return tcp.load() || urma.load() || other.load() ? "mixed" : "none";
  }
};

#ifdef TRANSPORT_LAB_HAS_URMA
// This follows the URMA preface handler and precedes the default handlers
// appended by ThriftServer. URMA->Rocket routing calls its handler directly.
class RejectOtherTransports final
    : public apache::thrift::TransportRoutingHandler {
 public:
  explicit RejectOtherTransports(std::shared_ptr<ConnectionCounts> counts)
      : counts_(std::move(counts)) {}
  void stopListening() override {}
  bool canAcceptConnection(
      const std::vector<uint8_t>&, const wangle::TransportInfo&) override {
    return true;
  }
  bool canAcceptEncryptedConnection(const std::string&) override {
    return true;
  }
  void handleConnection(
      wangle::ConnectionManager*,
      folly::AsyncTransport::UniquePtr socket,
      const folly::SocketAddress*,
      const wangle::TransportInfo&,
      std::shared_ptr<apache::thrift::Cpp2Worker>) override {
    ++counts_->rejectedTransport;
    socket->closeNow();
  }

 private:
  std::shared_ptr<ConnectionCounts> counts_;
};
#endif

class Handler final : public apache::thrift::ServiceHandler<TransportLab> {
 public:
  Handler()
      : response_(makePayload(FLAGS_max_response_bytes)),
        stringResponse_(makeStringPayload(FLAGS_max_response_bytes)) {}

  void async_eb_noopEvb(
      apache::thrift::HandlerCallbackPtr<void> callback) override {
    callback->done();
  }

  void sync_noopCpu() override {}

  void async_eb_echoEvb(
      apache::thrift::HandlerCallbackPtr<std::unique_ptr<Response>> callback,
      std::unique_ptr<Request> request) override {
    try {
      auto result = std::make_unique<Response>();
      fill(*result, *request);
      callback->result(std::move(result));
    } catch (...) {
      callback->exception(std::current_exception());
    }
  }

  void sync_echoCpu(
      Response& response, std::unique_ptr<Request> request) override {
    fill(response, *request);
  }

  void async_eb_serializeEvb(
      apache::thrift::HandlerCallbackPtr<std::unique_ptr<SerializedResponse>>
          callback,
      std::unique_ptr<SerializedRequest> request) override {
    try {
      auto result = std::make_unique<SerializedResponse>();
      fillSerialized(*result, *request);
      callback->result(std::move(result));
    } catch (...) {
      callback->exception(std::current_exception());
    }
  }

  void sync_serializeCpu(
      SerializedResponse& response,
      std::unique_ptr<SerializedRequest> request) override {
    fillSerialized(response, *request);
  }

 private:
  void fillSerialized(
      SerializedResponse& response, const SerializedRequest& request) const {
    require(
        *request.response_bytes() >= 0 &&
            uint32_t(*request.response_bytes()) <= FLAGS_max_response_bytes,
        "response_bytes outside server pool limit");
    require(
        *request.work_iterations() >= 0 &&
            uint32_t(*request.work_iterations()) <= FLAGS_max_work_iterations,
        "work_iterations outside server limit");
    require(
        request.data()->size() <= FLAGS_max_request_bytes,
        "request payload outside server limit");
    require(
        !FLAGS_verify_request || verifyPayload(*request.data()),
        "request payload mismatch");
    response.sequence() = *request.sequence();
    response.work_result() = static_cast<int64_t>(doWork(
        static_cast<uint64_t>(*request.sequence()),
        *request.work_iterations()));
    // Normal application string construction is separate from transport
    // staging. The generated serializer writes this field into its factory.
    response.data()->assign(stringResponse_.data(), *request.response_bytes());
  }

  void fill(Response& response, const Request& request) const {
    require(
        *request.response_bytes() >= 0 &&
            uint32_t(*request.response_bytes()) <= FLAGS_max_response_bytes,
        "response_bytes outside server pool limit");
    require(
        *request.work_iterations() >= 0 &&
            uint32_t(*request.work_iterations()) <= FLAGS_max_work_iterations,
        "work_iterations outside server limit");
    require(
        request.data()->computeChainDataLength() <= FLAGS_max_request_bytes,
        "request payload outside server limit");
    require(
        !FLAGS_verify_request || verifyPayload(*request.data()),
        "request payload mismatch");
    response.sequence() = *request.sequence();
    response.work_result() = static_cast<int64_t>(doWork(
        static_cast<uint64_t>(*request.sequence()),
        *request.work_iterations()));
    if (FLAGS_iobuf_mode == "serialize_copy") {
      // An unmanaged immutable view makes COPY_EXTERNAL_BUFFER encode into
      // the final output. response_ remains alive for the entire server.
      response.data() = folly::IOBuf(
          folly::IOBuf::WRAP_BUFFER,
          response_.data(),
          *request.response_bytes());
    } else {
      response.data() = response_.cloneAsValue();
      response.data()->trimEnd(
          FLAGS_max_response_bytes - *request.response_bytes());
    }
  }

  const folly::IOBuf response_;
  const std::string stringResponse_;
};

class Observer final : public apache::thrift::server::TServerObserver {
 public:
  Observer(uint32_t sampleEvery, std::shared_ptr<ConnectionCounts> connections)
      : TServerObserver(sampleEvery),
        stages_(FLAGS_enable_observer && sampleEvery ? FLAGS_observer_records : 0),
        connections_(std::move(connections)) {}

  void receivedRequest(const std::string*) override { ++received_; }
  void admittedRequest(const std::string*) override { ++admitted_; }
  void sentReply() override { ++replies_; }
  void taskTimeout() override { ++taskTimeout_; }
  void queueTimeout() override { ++queueTimeout_; }
  void protocolError() override { ++protocolError_; }
  void serverOverloaded(apache::thrift::LoadShedder) override { ++overload_; }

  void callCompleted(const CallTimestamps& timestamps) override {
    // These callbacks can run on several EventBases. Only sampled events take
    // this lock; timestamp arithmetic uses raw steady_clock durations, avoiding
    // the observer's microsecond truncation helpers.
    std::lock_guard lock(mutex_);
    add(queue_, timestamps.readEnd, timestamps.processBegin);
    add(process_, timestamps.processBegin, timestamps.processEnd);
    add(replyToWrite_, timestamps.processEnd, timestamps.writeBegin);
    add(write_, timestamps.writeBegin, timestamps.writeEnd);
    add(total_, timestamps.readEnd, timestamps.writeEnd);
    stages_.add(
        {timestampNs(timestamps.readEnd), timestampNs(timestamps.processBegin),
         timestampNs(timestamps.processEnd), timestampNs(timestamps.writeBegin),
         timestampNs(timestamps.writeEnd)},
        stages_.needsRecord() ? folly::getOSThreadID() : 0,
        stages_.needsRecord() ? timestampNs(timestamps.replyReady.load()) : 0,
        stages_.needsRecord() ? timestampNs(timestamps.writeSubmitted) : 0);
  }

  void write(std::ostream& out, uint64_t begin, uint64_t end,
             const apache::thrift::ThriftServer& server) {
    for (const auto& sample : stages_.records()) {
      out << "{\"schema_version\":1,\"record_type\":\"server_stage_sample\""
          << ",\"run_id\":" << quote(FLAGS_run_id)
          << ",\"phase\":\"server_lifetime\",\"sample_id\":" << sample.id
          << ",\"completed_tid\":" << sample.completedTid
          << ",\"read_end_ns\":" << sample.times[0]
          << ",\"process_begin_ns\":" << sample.times[1]
          << ",\"process_end_ns\":" << sample.times[2]
          << ",\"reply_ready_ns\":" << sample.replyReady
          << ",\"write_begin_ns\":" << sample.times[3]
          << ",\"write_submitted_ns\":" << sample.writeSubmitted
          << ",\"write_end_ns\":" << sample.times[4]
          << ",\"ordered_complete\":"
          << (sample.orderedComplete ? "true" : "false") << "}\n";
    }
    out << std::setprecision(20)
        << "{\"schema_version\":1,\"record_type\":\"server_summary\",\"run_id\":"
        << quote(FLAGS_run_id)
        << ",\"transport\":" << quote(connections_->observed())
        << ",\"configured_transport\":" << quote(FLAGS_transport)
        << ",\"observed_transports\":{\"tcp\":" << connections_->tcp.load()
        << ",\"urma\":" << connections_->urma.load()
        << ",\"other\":" << connections_->other.load() << "}"
        << ",\"rejected_transport_connections\":"
        << connections_->rejectedTransport.load()
        << ",\"phase\":\"server_lifetime\""
        << ",\"begin_ns\":" << begin << ",\"end_ns\":" << end
        << ",\"io_threads\":" << FLAGS_io_threads
        << ",\"cpu_threads\":" << FLAGS_cpu_threads
        << ",\"iobuf_mode\":" << quote(FLAGS_iobuf_mode)
        << ",\"max_connections\":" << FLAGS_max_connections
        << ",\"max_requests\":" << FLAGS_max_requests
        << ",\"sample_every\":" << FLAGS_sample_every
        << ",\"observer_enabled\":"
        << (FLAGS_enable_observer ? "true" : "false")
        << ",\"request_debug_payload\":{\"enabled\":"
        << (server.getMaxDebugPayloadMemoryPerRequest() &&
                    server.getMaxDebugPayloadMemoryPerWorker() ? "true" : "false")
        << ",\"max_bytes_per_request\":"
        << server.getMaxDebugPayloadMemoryPerRequest()
        << ",\"max_bytes_per_worker\":"
        << server.getMaxDebugPayloadMemoryPerWorker()
        << ",\"finished_requests_limit\":"
        << server.getMaxFinishedDebugPayloadsPerWorker() << "}"
        << ",\"received\":" << received_.load()
        << ",\"admitted\":" << admitted_.load()
        << ",\"sent_reply\":" << replies_.load()
        << ",\"task_timeout\":" << taskTimeout_.load()
        << ",\"queue_timeout\":" << queueTimeout_.load()
        << ",\"overload\":" << overload_.load()
        << ",\"protocol_error\":" << protocolError_.load()
        << ",\"invalid_stage_timestamps\":" << invalid_
        << ",\"stage_population\":\"sampled requests that started processing; write errors may be included\""
        << ",\"stage_samples\":";
    stages_.writeCoverage(out);
    out << ",\"stages_ns\":{\"read_end_to_process_begin\":";
    queue_.writeJson(out);
    out << ",\"process_begin_to_process_end\":";
    process_.writeJson(out);
    out << ",\"process_end_to_write_begin\":";
    replyToWrite_.writeJson(out);
    out << ",\"write_begin_to_write_end\":";
    write_.writeJson(out);
    out << ",\"read_end_to_write_end\":";
    total_.writeJson(out);
    out << "}}\n";
  }

 private:
  static uint64_t timestampNs(Clock::time_point time) {
    return time == Clock::time_point{} ? 0 :
        std::chrono::duration_cast<std::chrono::nanoseconds>(time.time_since_epoch())
            .count();
  }

  void add(
      Histogram& histogram, Clock::time_point begin, Clock::time_point end) {
    if (begin == Clock::time_point{} || end == Clock::time_point{} ||
        end < begin) {
      ++invalid_;
      return;
    }
    histogram.add(
        std::chrono::duration_cast<std::chrono::nanoseconds>(end - begin)
            .count());
  }

  std::atomic<uint64_t> received_{0};
  std::atomic<uint64_t> admitted_{0};
  std::atomic<uint64_t> replies_{0};
  std::atomic<uint64_t> taskTimeout_{0};
  std::atomic<uint64_t> queueTimeout_{0};
  std::atomic<uint64_t> overload_{0};
  std::atomic<uint64_t> protocolError_{0};
  std::mutex mutex_;
  Histogram queue_;
  Histogram process_;
  Histogram replyToWrite_;
  Histogram write_;
  Histogram total_;
  ServerStageProfile stages_;
  uint64_t invalid_{0};
  std::shared_ptr<ConnectionCounts> connections_;
};

class ReadyHandler final : public apache::thrift::server::TServerEventHandler {
 public:
  ReadyHandler(
      std::atomic<uint64_t>& servingSince,
      apache::thrift::ThriftServer& server,
      std::shared_ptr<SchedulingProfile> schedulingProfile,
      std::shared_ptr<ConnectionCounts> connections,
      std::shared_ptr<ServerTransportProfile> transportProfile)
      : servingSince_(servingSince),
        server_(server),
        schedulingProfile_(std::move(schedulingProfile)),
        connections_(std::move(connections)),
        transportProfile_(std::move(transportProfile)) {}
  void newConnection(
      apache::thrift::server::TConnectionContext* context) override {
    auto* connection = dynamic_cast<apache::thrift::Cpp2ConnContext*>(context);
    const auto* transport = connection ? connection->getTransport() : nullptr;
#ifdef TRANSPORT_LAB_HAS_URMA
    if (dynamic_cast<const apache::thrift::urmalab::UrmaAsyncTransport*>(
            transport)) {
      ++connections_->urma;
      return;
    }
#endif
    if (dynamic_cast<const folly::AsyncSocketTransport*>(transport)) {
      ++connections_->tcp;
    } else {
      ++connections_->other;
    }
  }
  void connectionDestroyed(
      apache::thrift::server::TConnectionContext* context) override {
    transportProfile_->capture(context);
  }
  void preServe(const folly::SocketAddress* address) override {
    if (schedulingProfile_) {
      schedulingProfile_->install(server_);
    }
    const auto begin = nowNs();
    std::ostringstream message;
    message << "{\"schema_version\":1,\"record_type\":\"ready\",\"transport\":"
            << quote(FLAGS_transport) << ",\"run_id\":" << quote(FLAGS_run_id)
            << ",\"address\":" << quote(address ? address->describe() : "")
            << ",\"begin_ns\":" << begin << "}\n";
    if (!FLAGS_ready_file.empty()) {
      std::ofstream ready(FLAGS_ready_file);
      if (!ready) {
        throw std::runtime_error("cannot write ready_file");
      }
      ready << message.str();
      ready.close();
    }
    std::cerr << message.str();
    servingSince_.store(begin);
  }

 private:
  std::atomic<uint64_t>& servingSince_;
  apache::thrift::ThriftServer& server_;
  std::shared_ptr<SchedulingProfile> schedulingProfile_;
  std::shared_ptr<ConnectionCounts> connections_;
  std::shared_ptr<ServerTransportProfile> transportProfile_;
};

} // namespace
} // namespace apache::thrift::transport_lab

int main(int argc, char** argv) {
  const folly::Init init(&argc, &argv);
  using namespace apache::thrift::transport_lab;
  try {
    validateTransport();
    require(
        FLAGS_iobuf_mode == "shared" || FLAGS_iobuf_mode == "serialize_copy",
        "iobuf_mode must be shared or serialize_copy");
    require(
        FLAGS_io_threads > 0 && FLAGS_cpu_threads > 0,
        "IO and CPU thread counts must be positive");
    require(FLAGS_port > 0 && FLAGS_port <= 65535, "invalid port");
    require(FLAGS_max_response_bytes <= INT32_MAX, "response pool too large");
    require(FLAGS_max_connections > 0, "max_connections must be positive");
    require(FLAGS_max_requests > 0, "max_requests must be positive");
    require(FLAGS_transport_records > 0, "transport_records must be positive");
    require(
        FLAGS_transport != "urma" ||
            FLAGS_max_connections <= FLAGS_urma_max_connections,
        "URMA retirement capacity must cover server max_connections");
    std::ofstream outputFile;
    if (FLAGS_output != "-") {
      outputFile.open(FLAGS_output);
      require(outputFile.good(), "cannot open output");
    }
    std::signal(SIGINT, signalHandler);
    std::signal(SIGTERM, signalHandler);
    auto connections = std::make_shared<ConnectionCounts>();
    auto transportProfile =
        std::make_shared<ServerTransportProfile>(FLAGS_transport_records);
    auto observer = std::make_shared<Observer>(FLAGS_sample_every, connections);
    std::shared_ptr<StageProfile> stageProfile;
    std::shared_ptr<SchedulingProfile> schedulingProfile;
    std::atomic<uint64_t> servingSince{0};
    std::atomic<bool> finished{false};
    apache::thrift::ThriftServer server;
    configureServerDebugPayloadRetention(server);
    server.setAddress(FLAGS_host, FLAGS_port);
    server.setNumIOWorkerThreads(FLAGS_io_threads);
    server.setNumCPUWorkerThreads(FLAGS_cpu_threads);
    server.setMaxConnections(FLAGS_max_connections);
    server.setMaxRequests(FLAGS_max_requests);
    server.setInterface(std::make_shared<Handler>());
    if (FLAGS_profile_every) {
      stageProfile = std::make_shared<StageProfile>(
          FLAGS_profile_every, FLAGS_profile_contexts, FLAGS_profile_records);
      server.addModule(std::make_unique<StageProfileModule>(stageProfile));
    }
    if (FLAGS_scheduler_sample_every) {
      schedulingProfile = std::make_shared<SchedulingProfile>(
          FLAGS_scheduler_sample_every, FLAGS_profile_records);
    }
    server.addServerEventHandler(std::make_shared<ReadyHandler>(
        servingSince,
        server,
        schedulingProfile,
        connections,
        transportProfile));
    server.setIdleTimeout(std::chrono::milliseconds(0));
#ifdef TRANSPORT_LAB_HAS_URMA
    const auto processInstance =
        std::to_string(getpid()) + "-" + std::to_string(nowNs());
    auto urmaOptions = makeUrmaOptions();
    writeProcessPoolSnapshot(
        FLAGS_output == "-" ? std::cout : outputFile,
        urmaOptions,
        FLAGS_run_id,
        processInstance,
        "server",
        "after_prewarm");
    if (urmaOptions) {
      server.addRoutingHandler(
          apache::thrift::urma_rpc::makeRoutingHandler(server, *urmaOptions));
      server.addRoutingHandler(
          std::make_unique<RejectOtherTransports>(connections));
    }
#endif
    if (FLAGS_enable_observer) {
      server.setObserver(observer);
    }
    std::thread stopThread([&] {
      while (!finished.load()) {
        const auto begin = servingSince.load();
        if (begin &&
            (stopRequested ||
             (FLAGS_duration_ms &&
              nowNs() - begin >= uint64_t(FLAGS_duration_ms) * 1000000))) {
          server.stop();
          return;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
      }
    });
    try {
      server.serve();
    } catch (...) {
      finished.store(true);
      stopThread.join();
      throw;
    }
    finished.store(true);
    stopThread.join();
    observer->write(
        FLAGS_output == "-" ? std::cout : outputFile,
        servingSince.load(),
        nowNs(),
        server);
    transportProfile->write(
        FLAGS_output == "-" ? std::cout : outputFile,
        FLAGS_run_id,
        connections->tcp.load() + connections->urma.load() +
            connections->other.load());
    if (stageProfile) {
      stageProfile->write(
          FLAGS_output == "-" ? std::cout : outputFile, FLAGS_run_id);
    }
    if (schedulingProfile) {
      schedulingProfile->write(
          FLAGS_output == "-" ? std::cout : outputFile, FLAGS_run_id);
    }
#ifdef TRANSPORT_LAB_HAS_URMA
    writeProcessPoolSnapshot(
        FLAGS_output == "-" ? std::cout : outputFile,
        urmaOptions,
        FLAGS_run_id,
        processInstance,
        "server",
        "after_serve");
#endif
    return 0;
  } catch (const std::exception& ex) {
    std::cerr << "transport_lab_server: " << ex.what() << '\n';
    return 1;
  }
}
