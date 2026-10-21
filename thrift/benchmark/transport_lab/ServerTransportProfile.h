// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Common.h"
#include "UrmaMetrics.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <memory>

#include <folly/io/async/AsyncSocketTransport.h>
#include <folly/system/ThreadId.h>
#include <thrift/lib/cpp2/server/Cpp2ConnContext.h>

#ifdef TRANSPORT_LAB_HAS_URMA
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#endif

namespace apache::thrift::transport_lab {

// Capture only at connection destruction on the owning EventBase. The Rocket
// connection closes socket_ in its destructor body, then destroys frameHandler_
// (which invokes connectionDestroyed), then destroys socket_. A null context
// transport is reported as unavailable, never interpreted as zero counters.
class ServerTransportProfile {
 public:
  explicit ServerTransportProfile(size_t capacity)
      : capacity_(capacity), records_(std::make_unique<Record[]>(capacity)) {}

  void capture(apache::thrift::server::TConnectionContext* context) noexcept {
    const uint64_t index = attempts_.fetch_add(1, std::memory_order_relaxed);
    if (index >= capacity_) {
      return;
    }
    auto& record = records_[index];
    record.captureNs = nowNs();
    record.tid = folly::getOSThreadID();
    try {
      const auto* connection =
          dynamic_cast<const apache::thrift::Cpp2ConnContext*>(context);
      const auto* transport = connection ? connection->getTransport() : nullptr;
      if (transport) {
        record.transport =
            dynamic_cast<const folly::AsyncSocketTransport*>(transport)
            ? Kind::Tcp
            : Kind::Other;
        record.appTxBytes = transport->getAppBytesWritten();
        record.appRxBytes = transport->getAppBytesReceived();
        record.rawTxBytes = transport->getRawBytesWritten();
        record.rawRxBytes = transport->getRawBytesReceived();
#ifdef TRANSPORT_LAB_HAS_URMA
        if (const auto* urma = dynamic_cast<
                const apache::thrift::urmalab::UrmaAsyncTransport*>(
                transport)) {
          record.transport = Kind::Urma;
          record.metrics.capture(*urma);
          const auto diagnostic = urma->diagnostic();
          const auto count =
              std::min(diagnostic.size(), record.diagnostic.size() - 1);
          std::copy_n(diagnostic.data(), count, record.diagnostic.data());
          record.diagnosticTruncated = count != diagnostic.size();
        }
#endif
        record.available = true;
      }
    } catch (...) {
      // Event handler callbacks run during destruction. A reporting failure
      // must not unwind through the connection destructor.
      record.captureError = true;
    }
    record.ready.store(true, std::memory_order_release);
  }

  void write(
      std::ostream& out,
      const std::string& runId,
      uint64_t observedConnections) const {
    const auto attempts = attempts_.load(std::memory_order_acquire);
    uint64_t emitted = 0, unavailable = 0, errors = 0, pending = 0;
    for (uint64_t index = 0; index < std::min<uint64_t>(attempts, capacity_);
         ++index) {
      const auto& record = records_[index];
      if (!record.ready.load(std::memory_order_acquire)) {
        ++pending;
        continue;
      }
      ++emitted;
      unavailable += !record.available;
      errors += record.captureError;
      out << "{\"schema_version\":1,\"record_type\":\"transport_summary\""
          << ",\"run_id\":" << quote(runId)
          << ",\"role\":\"server\",\"phase\":\"connection_lifetime\""
          << ",\"connection_index\":" << index
          << ",\"capture_ns\":" << record.captureNs
          << ",\"capture_tid\":" << record.tid
          << ",\"capture_point\":\"connection_destroyed_before_transport_destruction\""
          << ",\"transport\":" << quote(kindName(record.transport))
          << ",\"available\":" << (record.available ? "true" : "false")
          << ",\"capture_error\":" << (record.captureError ? "true" : "false");
      if (record.available) {
        out << ",\"app_tx_bytes\":" << record.appTxBytes
            << ",\"app_rx_bytes\":" << record.appRxBytes
            << ",\"raw_tx_bytes\":" << record.rawTxBytes
            << ",\"raw_rx_bytes\":" << record.rawRxBytes;
#ifdef TRANSPORT_LAB_HAS_URMA
        if (record.transport == Kind::Urma) {
          out << ",\"diagnostic\":" << quote(record.diagnostic.data())
              << ",\"diagnostic_truncated\":"
              << (record.diagnosticTruncated ? "true" : "false");
          record.metrics.write(out);
        }
#endif
      }
      out << "}\n";
    }
    const auto dropped = attempts > capacity_ ? attempts - capacity_ : 0;
    out << "{\"schema_version\":1,\"record_type\":\"transport_coverage\""
        << ",\"run_id\":" << quote(runId)
        << ",\"role\":\"server\",\"phase\":\"server_lifetime\""
        << ",\"capacity\":" << capacity_
        << ",\"observed_connections\":" << observedConnections
        << ",\"capture_attempts\":" << attempts << ",\"records\":" << emitted
        << ",\"records_dropped\":" << dropped
        << ",\"unavailable_records\":" << unavailable
        << ",\"capture_errors\":" << errors
        << ",\"pending_captures\":" << pending << ",\"complete\":"
        << (observedConnections == attempts && !dropped && !unavailable &&
                    !errors && !pending
                ? "true"
                : "false")
        << "}\n";
  }

 private:
  enum class Kind { Unavailable, Tcp, Urma, Other };
  static const char* kindName(Kind kind) {
    switch (kind) {
      case Kind::Tcp:
        return "tcp";
      case Kind::Urma:
        return "urma";
      case Kind::Other:
        return "other";
      default:
        return "unavailable";
    }
  }
  struct Record {
    std::atomic<bool> ready{false};
    bool available{false}, captureError{false};
    Kind transport{Kind::Unavailable};
    uint64_t captureNs{0}, tid{0};
    uint64_t appTxBytes{0}, appRxBytes{0}, rawTxBytes{0}, rawRxBytes{0};
#ifdef TRANSPORT_LAB_HAS_URMA
    UrmaMetrics metrics;
    std::array<char, 512> diagnostic{};
    bool diagnosticTruncated{false};
#endif
  };
  const size_t capacity_;
  std::unique_ptr<Record[]> records_;
  std::atomic<uint64_t> attempts_{0};
};

} // namespace apache::thrift::transport_lab
