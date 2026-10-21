/*
 * Copyright (c) Meta Platforms, Inc. and affiliates.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
#pragma once

#include <folly/io/async/AsyncSocket.h>
#include <folly/io/async/AsyncTransport.h>

namespace apache::thrift {

// Optional capability for transports that do not wrap AsyncSocket. Byte
// accounting and send timeouts already belong to AsyncTransport; registering
// its BufferCallback does not. This keeps Folly's vtable unchanged.
class BufferedTransport {
 public:
  virtual ~BufferedTransport() = default;
  virtual void setBufferCallback(
      folly::AsyncTransport::BufferCallback* callback) = 0;
};

inline void setTransportBufferCallback(
    folly::AsyncTransport& transport,
    folly::AsyncTransport::BufferCallback* callback) {
  if (auto* buffered = dynamic_cast<BufferedTransport*>(&transport)) {
    buffered->setBufferCallback(callback);
  } else if (auto* socket =
                 transport.getUnderlyingTransport<folly::AsyncSocket>()) {
    socket->setBufferCallback(callback);
  }
}

// Preserve the existing TCP/TLS accounting source. A transport with no socket
// reports its own retained bytes, including payload awaiting DMA retirement.
inline folly::AsyncTransport& getEgressAccountingTransport(
    folly::AsyncTransport& transport) {
  if (auto* socket =
          transport.getUnderlyingTransport<folly::AsyncSocket>()) {
    return *socket;
  }
  return transport;
}

} // namespace apache::thrift
