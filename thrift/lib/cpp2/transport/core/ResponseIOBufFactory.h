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

#include <memory>
#include <utility>

#include <folly/io/IOBuf.h>
#include <folly/io/async/AsyncTransport.h>

namespace apache::thrift {

// Optional transport capability. The returned callable owns its allocation
// resources independently of the transport and supports CPU executor threads.
// A closed/exhausted factory throws; it must not silently use another allocator.
class IOBufFactoryProvider {
 public:
  virtual ~IOBufFactoryProvider() = default;
  virtual std::shared_ptr<folly::IOBufFactory> getIOBufFactory() const = 0;
};

inline std::shared_ptr<folly::IOBufFactory> getTransportIOBufFactory(
    const folly::AsyncTransport& transport) {
  auto* provider = dynamic_cast<const IOBufFactoryProvider*>(&transport);
  return provider ? provider->getIOBufFactory() : nullptr;
}

namespace detail {
inline thread_local folly::IOBufFactory* responseIOBufFactory = nullptr;

// Only surround a synchronous generated serialization call. Never retain this
// scope across co_await, executor dispatch, or sendReply(). Nested calls restore
// the previous factory, including when serialization throws.
class ScopedResponseIOBufFactory {
 public:
  explicit ScopedResponseIOBufFactory(
      std::shared_ptr<folly::IOBufFactory> factory) noexcept
      : owner_(std::move(factory)),
        previous_(std::exchange(responseIOBufFactory, owner_.get())) {}
  ~ScopedResponseIOBufFactory() {
    responseIOBufFactory = previous_;
  }
  ScopedResponseIOBufFactory(const ScopedResponseIOBufFactory&) = delete;
  ScopedResponseIOBufFactory& operator=(const ScopedResponseIOBufFactory&) =
      delete;

 private:
  std::shared_ptr<folly::IOBufFactory> owner_;
  folly::IOBufFactory* previous_;
};

inline folly::IOBufFactory* getResponseIOBufFactory() noexcept {
  return responseIOBufFactory;
}
} // namespace detail
} // namespace apache::thrift
