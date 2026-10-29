/* SPDX-License-Identifier: Apache-2.0 */
#include <thrift/transport/urmalab/UrmaAsyncTransport.h>
#include "FakeProvider.h"
#include <folly/init/Init.h>
#include <cstdlib>
#include <cstring>
#include <iostream>

using namespace apache::thrift::urmalab;
#define REQUIRE(v) do { if (!(v)) std::abort(); } while (false)
int main(int argc, char** argv) {
  folly::init(&argc, &argv);
  folly::EventBase evb;
  auto retirement = std::make_shared<RetirementService>(2);
  auto a = std::make_unique<test::FakeProvider>();
  auto b = std::make_unique<test::FakeProvider>();
  a->pair(b.get()); b->pair(a.get());
  Config config{8, 8, 1024, 8};
  auto left = std::make_unique<Core>(config, std::move(a));
  auto right = std::make_unique<Core>(config, std::move(b));
  REQUIRE(left->connect(right->endpoint()));
  REQUIRE(right->connect(left->endpoint()));
  UrmaAsyncTransport::UniquePtr transport(new UrmaAsyncTransport(
      &evb, std::move(left), retirement, {}, {}));
  folly::AsyncTransport& async = *transport;
  REQUIRE(async.getApplicationProtocol() == "rs");
  REQUIRE(dynamic_cast<apache::thrift::BufferedTransport*>(&async));
  REQUIRE(dynamic_cast<apache::thrift::IOBufFactoryProvider*>(&async));
  auto factory = apache::thrift::getTransportIOBufFactory(async);
  REQUIRE(factory);
  auto buffer = (*factory)(32);
  REQUIRE(buffer && buffer->capacity() >= 32);
  std::memcpy(buffer->writableData(), "binding", 7);
  buffer->append(7);
  REQUIRE(std::memcmp(buffer->data(), "binding", 7) == 0);
  buffer.reset();
  apache::thrift::setTransportBufferCallback(async, nullptr);
  transport.reset();
  right->close();
  std::cout << "installed Folly transport Thrift capabilities passed\n";
}
