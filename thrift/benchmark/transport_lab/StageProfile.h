// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Common.h"

#include <array>
#include <cstring>
#include <memory>
#include <mutex>
#include <vector>

#include <folly/io/async/Request.h>
#include <folly/system/ThreadId.h>
#include <thrift/lib/cpp/TProcessorEventHandler.h>
#include <thrift/lib/cpp2/server/ServerModule.h>

namespace apache::thrift::transport_lab {

// All contexts and retained event storage are allocated before serve().
// This observer is optional: sampling still adds clock reads and pool locks.
class StageProfile final : public apache::thrift::TProcessorEventHandler {
 public:
  StageProfile(uint32_t every, size_t contextCount, size_t recordCount)
      : every_(every),
        contexts_(std::make_unique<Context[]>(contextCount)),
        capacity_(contextCount),
        maxRecords_(recordCount) {
    free_.reserve(contextCount);
    records_.resize(recordCount);
    records_.clear();
    for (size_t i = 0; i < contextCount; ++i) {
      free_.push_back(i);
    }
  }

  void* getServiceContext(
      std::string_view,
      std::string_view method,
      apache::thrift::TConnectionContext*) override {
    thread_local uint64_t ordinal = 0;
    if (!every_ || ++ordinal % every_ != 0) {
      return nullptr;
    }
    std::lock_guard lock(mutex_);
    if (free_.empty()) {
      ++poolMisses_;
      return nullptr;
    }
    const auto index = free_.back();
    free_.pop_back();
    auto& context = contexts_[index];
    context = {};
    context.id = ++nextId_;
    context.rootId = folly::RequestContext::get()->getRootId();
    const auto length = std::min(method.size(), context.method.size() - 1);
    std::memcpy(context.method.data(), method.data(), length);
    context.methodTruncated = length != method.size();
    return &context;
  }

  void preRead(void* pointer, std::string_view) override {
    if (auto* context = static_cast<Context*>(pointer)) {
      context->readTid = folly::getOSThreadID();
      context->preRead = nowNs();
    }
  }

  void postRead(
      void* pointer,
      std::string_view,
      apache::thrift::transport::THeader*,
      uint32_t bytes) override {
    if (auto* context = static_cast<Context*>(pointer)) {
      context->postRead = nowNs();
      context->readBytes = bytes;
    }
  }

  void preWrite(void* pointer, std::string_view) override {
    if (auto* context = static_cast<Context*>(pointer)) {
      context->writeTid = folly::getOSThreadID();
      context->preWrite = nowNs();
    }
  }

  void postWrite(void* pointer, std::string_view, uint32_t bytes) override {
    if (auto* context = static_cast<Context*>(pointer)) {
      context->postWrite = nowNs();
      context->writeBytes = bytes;
    }
  }

  void handlerError(void* pointer, std::string_view) override {
    if (auto* context = static_cast<Context*>(pointer)) {
      context->error = true;
    }
  }

  void userException(
      void* pointer,
      std::string_view,
      std::string_view,
      std::string_view) override {
    handlerError(pointer, {});
  }

  void freeContext(void* pointer, std::string_view) override {
    auto* context = static_cast<Context*>(pointer);
    if (!context) {
      return;
    }
    std::lock_guard lock(mutex_);
    add(decode_, context->preRead, context->postRead);
    add(encode_, context->preWrite, context->postWrite);
    if (context->postRead && context->preWrite) {
      add(between_, context->postRead, context->preWrite);
    }
    if (records_.size() < maxRecords_) {
      records_.push_back(*context);
    } else {
      ++recordsDropped_;
    }
    free_.push_back(static_cast<size_t>(context - contexts_.get()));
  }

  void write(std::ostream& out, const std::string& runId) {
    std::lock_guard lock(mutex_);
    for (const auto& record : records_) {
      out << "{\"schema_version\":1,\"record_type\":\"processor_sample\""
          << ",\"run_id\":" << quote(runId) << ",\"context_id\":" << record.id
          << ",\"request_context_root_id\":" << record.rootId
          << ",\"method\":" << quote(record.method.data())
          << ",\"method_truncated\":"
          << (record.methodTruncated ? "true" : "false")
          << ",\"pre_read_ns\":" << record.preRead
          << ",\"post_read_ns\":" << record.postRead
          << ",\"pre_write_ns\":" << record.preWrite
          << ",\"post_write_ns\":" << record.postWrite
          << ",\"read_tid\":" << record.readTid
          << ",\"write_tid\":" << record.writeTid
          << ",\"read_bytes\":" << record.readBytes
          << ",\"write_bytes\":" << record.writeBytes
          << ",\"handler_error\":" << (record.error ? "true" : "false")
          << "}\n";
    }
    out << "{\"schema_version\":1,\"record_type\":\"processor_summary\""
        << ",\"run_id\":" << quote(runId)
        << ",\"phase\":\"server_lifetime\",\"sample_every\":" << every_
        << ",\"sampled_contexts\":" << nextId_
        << ",\"context_pool_capacity\":" << capacity_
        << ",\"context_pool_misses\":" << poolMisses_
        << ",\"contexts_live\":" << capacity_ - free_.size()
        << ",\"records_dropped\":" << recordsDropped_
        << ",\"invalid_timestamps\":" << invalid_
        << ",\"stages_ns\":{\"pre_read_to_post_read\":";
    decode_.writeJson(out);
    out << ",\"pre_write_to_post_write\":";
    encode_.writeJson(out);
    out << ",\"post_read_to_pre_write\":";
    between_.writeJson(out);
    out << "}}\n";
  }

 private:
  struct Context {
    uint64_t id{0};
    intptr_t rootId{0};
    uint64_t preRead{0}, postRead{0}, preWrite{0}, postWrite{0};
    uint64_t readTid{0}, writeTid{0};
    uint32_t readBytes{0}, writeBytes{0};
    std::array<char, 128> method{};
    bool error{false}, methodTruncated{false};
  };

  void add(Histogram& histogram, uint64_t begin, uint64_t end) {
    if (!begin || end < begin) {
      ++invalid_;
    } else {
      histogram.add(end - begin);
    }
  }

  uint32_t every_;
  std::unique_ptr<Context[]> contexts_;
  size_t capacity_, maxRecords_;
  std::vector<size_t> free_;
  std::vector<Context> records_;
  std::mutex mutex_;
  uint64_t nextId_{0}, poolMisses_{0}, recordsDropped_{0}, invalid_{0};
  Histogram decode_, encode_, between_;
};

class StageProfileModule final : public apache::thrift::ServerModule {
 public:
  explicit StageProfileModule(std::shared_ptr<StageProfile> observer)
      : observer_(std::move(observer)) {}
  std::string getName() const override { return "transport_lab_stage_profile"; }
  std::vector<std::shared_ptr<apache::thrift::TProcessorEventHandler>>
  getLegacyEventHandlers() override {
    return {observer_};
  }

 private:
  std::shared_ptr<StageProfile> observer_;
};

} // namespace apache::thrift::transport_lab
