// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Histogram.h"

#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <ostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>

#include <folly/io/IOBuf.h>

namespace apache::thrift::transport_lab {

using Clock = std::chrono::steady_clock;

inline uint64_t nowNs() {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(
             Clock::now().time_since_epoch())
      .count();
}

inline std::string quote(const std::string& value) {
  std::string result = "\"";
  for (unsigned char c : value) {
    if (c == '"' || c == '\\') {
      result += '\\';
      result += c;
    } else if (c < 32) {
      static const char hex[] = "0123456789abcdef";
      result += "\\u00";
      result += hex[c >> 4];
      result += hex[c & 15];
    } else {
      result += c;
    }
  }
  return result + '"';
}

inline unsigned char payloadByte(size_t index) {
  return static_cast<unsigned char>((index * 131 + 17) % 251);
}

inline folly::IOBuf makePayload(size_t size) {
  auto result = folly::IOBuf::create(size);
  for (size_t i = 0; i < size; ++i) {
    result->writableData()[i] = payloadByte(i);
  }
  result->append(size);
  return std::move(*result);
}

inline bool verifyPayload(const folly::IOBuf& data) {
  size_t index = 0;
  const auto* current = &data;
  do {
    for (size_t i = 0; i < current->length(); ++i, ++index) {
      if (current->data()[i] != payloadByte(index)) {
        return false;
      }
    }
    current = current->next();
  } while (current != &data);
  return true;
}

inline std::string makeStringPayload(size_t size) {
  std::string result(size, '\0');
  for (size_t i = 0; i < size; ++i) {
    result[i] = static_cast<char>(payloadByte(i));
  }
  return result;
}

inline bool verifyPayload(std::string_view data) {
  for (size_t i = 0; i < data.size(); ++i) {
    if (static_cast<unsigned char>(data[i]) != payloadByte(i)) {
      return false;
    }
  }
  return true;
}

inline uint64_t doWork(uint64_t value, uint32_t iterations) {
  // A data-dependent integer chain, not wall-clock sleeping. Keep its return
  // value observable in the response; the compiler cannot eliminate the loop.
  for (uint32_t i = 0; i < iterations; ++i) {
    value ^= value << 13;
    value ^= value >> 7;
    value ^= value << 17;
  }
  return value;
}

struct Counts {
  uint64_t success{0};
  uint64_t error{0};
  uint64_t timeout{0};
  uint64_t cancelled{0};
  void merge(const Counts& other) {
    success += other.success;
    error += other.error;
    timeout += other.timeout;
    cancelled += other.cancelled;
  }
  void writeJsonMembers(std::ostream& out) const {
    out << "\"success\":" << success << ",\"error\":" << error
        << ",\"timeout\":" << timeout << ",\"cancelled\":" << cancelled;
  }
};

inline void require(bool condition, const char* message) {
  if (!condition) {
    throw std::invalid_argument(message);
  }
}

} // namespace apache::thrift::transport_lab
