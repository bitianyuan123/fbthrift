// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "Common.h"

#include <algorithm>
#include <atomic>
#include <memory>
#include <mutex>
#include <vector>

#include <folly/Demangle.h>
#include <folly/executors/IOThreadPoolExecutor.h>
#include <folly/executors/ThreadPoolExecutor.h>
#include <folly/io/async/EventBase.h>
#include <folly/system/ThreadId.h>
#include <thrift/lib/cpp2/server/ThriftServer.h>

namespace apache::thrift::transport_lab {

class SchedulingProfile {
 private:
  struct TaskRecord {
    uint64_t executorIndex, taskId, rootId, tid, observedEnd;
    uint64_t wait, run;
    bool expired;
  };
  struct TaskState {
    explicit TaskState(size_t maxRecords) : capacity(maxRecords) {
      records.resize(capacity);
      records.clear();
    }
    std::mutex mutex;
    size_t capacity;
    uint64_t dropped{0}, sampled{0};
    Histogram wait, run;
    std::vector<TaskRecord> records;
  };
  struct ExecutorState {
    folly::Executor* identity{nullptr}; // Setup-time deduplication only.
    uint64_t index{0}, configuredThreads{0};
    std::string type;
    std::vector<std::string> resourcePools;
    bool observerInstalled{false};
    std::atomic<uint64_t> processed{0};
    uint64_t sampled{0}, dropped{0}; // Protected by TaskState::mutex.
    Histogram wait, run;
  };
  struct PoolBinding {
    std::string name;
    int64_t executorIndex{-1};
  };
  class Tasks final : public folly::ThreadPoolExecutor::TaskObserver {
   public:
    Tasks(
        uint32_t every,
        std::shared_ptr<TaskState> state,
        std::shared_ptr<ExecutorState> executor)
        : every_(every),
          state_(std::move(state)),
          executor_(std::move(executor)) {}
    void taskProcessed(const folly::ThreadPoolExecutor::ProcessedTaskInfo&
                           info) noexcept override {
      // Folly taskId is a process-wide ID shared with other allocations, not
      // an executor-local sequence. Modulo taskId can miss every task when
      // the ID stride aliases the sampling interval.
      const auto ordinal =
          executor_->processed.fetch_add(1, std::memory_order_relaxed);
      if (ordinal % every_) {
        return;
      }
      const auto end = nowNs();
      const auto tid = folly::getOSThreadID();
      std::lock_guard lock(state_->mutex);
      state_->wait.add(info.waitTime.count());
      state_->run.add(info.runTime.count());
      ++state_->sampled;
      ++executor_->sampled;
      executor_->wait.add(info.waitTime.count());
      executor_->run.add(info.runTime.count());
      if (state_->records.size() < state_->capacity) {
        state_->records.push_back(
            {executor_->index,
             info.taskId,
             info.requestId,
             tid,
             end,
             static_cast<uint64_t>(info.waitTime.count()),
             static_cast<uint64_t>(info.runTime.count()),
             info.expired});
      } else {
        ++state_->dropped;
        ++executor_->dropped;
      }
    }

   private:
    uint32_t every_;
    std::shared_ptr<TaskState> state_;
    std::shared_ptr<ExecutorState> executor_;
  };
  class Loops final : public folly::EventBaseObserver {
   public:
    explicit Loops(uint32_t every) : every_(every) {}
    uint32_t getSampleRate() const override { return every_; }
    void loopSample(int64_t busyUs, int64_t idleUs) override {
      std::lock_guard lock(mutex);
      // Folly EventBase.cpp passes truncated integer microseconds.
      busy.add(std::max(int64_t{0}, busyUs) * 1000);
      idle.add(std::max(int64_t{0}, idleUs) * 1000);
    }
    Histogram busy, idle;
    std::mutex mutex;
    uint64_t tid{0};

   private:
    uint32_t every_;
  };

 public:
  SchedulingProfile(uint32_t every, size_t maxRecords)
      : every_(every), tasks_(std::make_shared<TaskState>(maxRecords)) {}

  // Called in preServe after normal server executors exist. No executor is
  // replaced or reconfigured to obtain observations.
  void install(apache::thrift::ThriftServer& server) {
    resourcePoolMode_ = !server.resourcePoolSet().empty();
    if (resourcePoolMode_) {
      server.resourcePoolSet().forEachResourcePool(
          [&](apache::thrift::ResourcePool* pool) {
            if (!pool) {
              ++missingResourcePoolEntries_;
              return;
            }
            const auto executor = pool->executor();
            PoolBinding binding{std::string(pool->name()), -1};
            if (executor) {
              binding.executorIndex =
                  installExecutor(&executor->get(), binding.name);
            } else {
              ++resourcePoolsWithoutExecutor_;
            }
            resourcePools_.push_back(std::move(binding));
          });
    } else {
      auto executor = server.getHandlerExecutorKeepAlive();
      if (executor) {
        installExecutor(executor.get(), "");
      }
    }
    auto ioPool = server.getIOThreadPool();
    if (!ioPool) {
      return;
    }
    for (auto& eventBase : ioPool->getAllEventBases()) {
      auto loop = std::make_shared<Loops>(every_);
      bool installed = false;
      eventBase->runInEventBaseThreadAndWait([&] {
        if (!eventBase->getObserver()) {
          loop->tid = folly::getOSThreadID();
          eventBase->setObserver(loop);
          installed = true;
        }
      });
      if (installed) {
        loops_.push_back(std::move(loop));
      } else {
        ++existingLoopObservers_;
      }
    }
  }

  void write(std::ostream& out, const std::string& runId) {
    std::lock_guard lock(tasks_->mutex);
    for (const auto& record : tasks_->records) {
      out << "{\"schema_version\":1,\"record_type\":\"executor_sample\""
          << ",\"run_id\":" << quote(runId)
          << ",\"executor_index\":" << record.executorIndex
          << ",\"task_id\":" << record.taskId
          << ",\"request_context_root_id\":" << record.rootId
          << ",\"tid\":" << record.tid
          << ",\"observed_end_ns\":" << record.observedEnd
          << ",\"wait_ns\":" << record.wait << ",\"run_wall_ns\":" << record.run
          << ",\"expired\":" << (record.expired ? "true" : "false") << "}\n";
    }
    out << "{\"schema_version\":1,\"record_type\":\"executor_summary\""
        << ",\"run_id\":" << quote(runId)
        << ",\"phase\":\"server_lifetime\",\"sample_every\":" << every_
        << ",\"cpu_observer_installed\":"
        << (executorObserversInstalled_ ? "true" : "false")
        << ",\"sampling\":\"first_and_every_N_processed_callbacks_per_executor\""
        << ",\"tasks_processed\":" << processedTasks()
        << ",\"tasks_sampled\":" << tasks_->sampled
        << ",\"records_dropped\":" << tasks_->dropped << ",\"wait_ns\":";
    tasks_->wait.writeJson(out);
    out << ",\"run_wall_ns\":";
    tasks_->run.writeJson(out);
    out << ",\"executors\":[";
    bool firstExecutor = true;
    for (const auto& executor : executors_) {
      if (!firstExecutor) {
        out << ',';
      }
      firstExecutor = false;
      const auto processed =
          executor->processed.load(std::memory_order_relaxed);
      out << "{\"executor_index\":" << executor->index
          << ",\"type\":" << quote(executor->type)
          << ",\"configured_threads\":" << executor->configuredThreads
          << ",\"observer_installed\":"
          << (executor->observerInstalled ? "true" : "false")
          << ",\"tasks_processed\":" << processed
          << ",\"tasks_sampled\":" << executor->sampled
          << ",\"records_dropped\":" << executor->dropped << ",\"observation\":"
          << quote(
                 !executor->observerInstalled ? "unsupported_executor"
                     : processed              ? "tasks_observed"
                                              : "installed_no_tasks_observed")
          << ",\"resource_pools\":[";
      bool firstPool = true;
      for (const auto& name : executor->resourcePools) {
        if (!firstPool) {
          out << ',';
        }
        firstPool = false;
        out << quote(name);
      }
      out << "],\"wait_ns\":";
      executor->wait.writeJson(out);
      out << ",\"run_wall_ns\":";
      executor->run.writeJson(out);
      out << '}';
    }
    out << "]}\n";
    for (const auto& loop : loops_) {
      std::lock_guard loopLock(loop->mutex);
      out << "{\"schema_version\":1,\"record_type\":\"eventbase_summary\""
          << ",\"run_id\":" << quote(runId)
          << ",\"phase\":\"server_lifetime\",\"sample_every\":" << every_
          << ",\"tid\":" << loop->tid
          << ",\"input_resolution_ns\":1000,\"busy_wall_ns\":";
      loop->busy.writeJson(out);
      out << ",\"idle_wall_ns\":";
      loop->idle.writeJson(out);
      out << "}\n";
    }
    out << "{\"schema_version\":1,\"record_type\":\"scheduler_coverage\""
        << ",\"run_id\":" << quote(runId)
        << ",\"resource_pool_mode\":" << (resourcePoolMode_ ? "true" : "false")
        << ",\"executors_detected\":" << executors_.size()
        << ",\"executor_observers_installed\":" << executorObserversInstalled_
        << ",\"executors_with_tasks\":"
        << std::count_if(
               executors_.begin(),
               executors_.end(),
               [](const auto& executor) {
                 return executor->processed.load(std::memory_order_relaxed) > 0;
               })
        << ",\"tasks_processed\":" << processedTasks()
        << ",\"tasks_sampled\":" << tasks_->sampled
        << ",\"resource_pools_without_executor\":"
        << resourcePoolsWithoutExecutor_
        << ",\"missing_resource_pool_entries\":" << missingResourcePoolEntries_
        << ",\"eventbase_observers_installed\":" << loops_.size()
        << ",\"eventbases_with_existing_observer\":" << existingLoopObservers_
        << ",\"resource_pools\":[";
    bool firstPool = true;
    for (const auto& pool : resourcePools_) {
      if (!firstPool) {
        out << ',';
      }
      firstPool = false;
      out << "{\"name\":" << quote(pool.name) << ",\"executor_index\":";
      if (pool.executorIndex < 0) {
        out << "null";
      } else {
        out << pool.executorIndex;
      }
      out << '}';
    }
    out << "]}\n";
  }

 private:
  uint64_t installExecutor(
      folly::Executor* executor, const std::string& poolName) {
    for (const auto& state : executors_) {
      if (state->identity == executor) {
        if (!poolName.empty()) {
          state->resourcePools.push_back(poolName);
        }
        return state->index;
      }
    }
    auto state = std::make_shared<ExecutorState>();
    state->identity = executor;
    state->index = executors_.size();
    state->type = folly::demangle(typeid(*executor)).toStdString();
    if (!poolName.empty()) {
      state->resourcePools.push_back(poolName);
    }
    if (auto* pool = dynamic_cast<folly::ThreadPoolExecutor*>(executor)) {
      state->configuredThreads = pool->numThreads();
      pool->addTaskObserver(std::make_unique<Tasks>(every_, tasks_, state));
      state->observerInstalled = true;
      ++executorObserversInstalled_;
    }
    executors_.push_back(state);
    return state->index;
  }
  uint64_t processedTasks() const {
    uint64_t count = 0;
    for (const auto& executor : executors_) {
      count += executor->processed.load(std::memory_order_relaxed);
    }
    return count;
  }
  uint32_t every_;
  std::shared_ptr<TaskState> tasks_;
  std::vector<std::shared_ptr<ExecutorState>> executors_;
  std::vector<PoolBinding> resourcePools_;
  std::vector<std::shared_ptr<Loops>> loops_;
  bool resourcePoolMode_{false};
  size_t executorObserversInstalled_{0};
  size_t resourcePoolsWithoutExecutor_{0}, missingResourcePoolEntries_{0};
  size_t existingLoopObservers_{0};
};

} // namespace apache::thrift::transport_lab
