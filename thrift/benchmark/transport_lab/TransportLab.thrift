// SPDX-License-Identifier: Apache-2.0
include "thrift/annotation/cpp.thrift"

package "fbthrift.dev/benchmark/transport_lab"
namespace cpp2 apache.thrift.transport_lab

// Payload bytes may be shared by the serializer. The IOBuf backing storage is
// immutable for the entire lifetime of every outstanding request.
@cpp.Type{name = "folly::IOBuf"}
typedef binary Buffer

struct Request {
  1: i64 sequence;
  2: i32 response_bytes;
  3: i32 work_iterations;
  4: Buffer data;
}

struct Response {
  1: i64 sequence;
  2: i64 work_result;
  3: Buffer data;
}

// Ordinary IDL binary fields use std::string. Their encoding writes into the
// serializer's output factory; it never inserts an application IOBuf chain.
struct SerializedRequest {
  1: i64 sequence;
  2: i32 response_bytes;
  3: i32 work_iterations;
  4: binary data;
}

struct SerializedResponse {
  1: i64 sequence;
  2: i64 work_result;
  3: binary data;
}

service TransportLab {
  @cpp.ProcessInEbThreadUnsafe
  void noopEvb();
  void noopCpu();

  @cpp.ProcessInEbThreadUnsafe
  Response echoEvb(1: Request request);
  Response echoCpu(1: Request request);

  @cpp.ProcessInEbThreadUnsafe
  SerializedResponse serializeEvb(1: SerializedRequest request);
  SerializedResponse serializeCpu(1: SerializedRequest request);
}
