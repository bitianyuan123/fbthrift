/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <urmalab/FollyTransport.h>
#include <thrift/lib/cpp2/transport/core/BufferedTransport.h>
#include <thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h>

namespace apache::thrift::urmalab {

// Only Thrift capability discovery and Rocket protocol identity live here.
// The installed library owns IOBuf leases, EventBase/CQ progress and shutdown.
class UrmaAsyncTransport final : public FollyTransport,
                                 public apache::thrift::BufferedTransport,
                                 public apache::thrift::IOBufFactoryProvider {
 public:
  using UniquePtr = std::unique_ptr<
      UrmaAsyncTransport, folly::DelayedDestruction::Destructor>;
  using FollyTransport::FollyTransport;
  std::shared_ptr<folly::IOBufFactory> getIOBufFactory() const override {
    return FollyTransport::getIOBufFactory();
  }
  void setBufferCallback(BufferCallback* callback) override {
    FollyTransport::setBufferCallback(callback);
  }
  std::string getApplicationProtocol() const noexcept override { return "rs"; }
};
} // namespace apache::thrift::urmalab
