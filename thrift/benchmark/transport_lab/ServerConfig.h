/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <thrift/lib/cpp2/server/ThriftServer.h>

namespace apache::thrift::transport_lab {

inline void configureServerDebugPayloadRetention(ThriftServer& server) {
  // Recent-request payload clones can retain bounded transport RX leases
  // after an RPC completes. Keep the TCP and URMA workload baselines equal;
  // finished-request metadata remains available under its normal limit.
  server.setMaxDebugPayloadMemoryPerRequest(0);
  server.setMaxDebugPayloadMemoryPerWorker(0);
}

} // namespace apache::thrift::transport_lab
