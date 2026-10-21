/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <algorithm>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <vector>

#include <folly/Executor.h>

namespace apache::thrift::urma_rpc {

// Cold resource construction is isolated from checkout. A checked-out resource
// is never returned here: it may have acquired peer/DMA state. Destroying the
// reservoir retires unused resources through T's ordinary destructor.
template <class T>
class PreparedReservoir final {
 public:
  using Factory = std::function<std::unique_ptr<T>()>;
  struct Snapshot {
    uint64_t capacity{}, ready{}, checkoutHits{}, checkoutMisses{}, prepared{},
        refillErrors{};
    bool refillScheduled{}, stopped{};
  };

  // Explicit startup prewarm. Failure propagates before listening or
  // connecting.
  PreparedReservoir(
      size_t capacity,
      std::shared_ptr<folly::Executor> executor,
      Factory factory)
      : executor_(std::move(executor)),
        state_(std::make_shared<State>(capacity, std::move(factory))) {
    if (!capacity || !executor_) {
      throw std::invalid_argument(
          "prepared reservoir needs capacity and executor");
    }
    for (size_t i = 0; i < capacity; ++i) {
      auto item = state_->factory();
      if (!item) {
        throw std::runtime_error("prepared resource factory returned nullptr");
      }
      state_->ready.push_back(std::move(item));
      ++state_->prepared;
    }
  }

  ~PreparedReservoir() {
    stop();
    // A refill task only owns State, never this executor. A dedicated thread
    // pool can therefore be joined by this cold owner, never by its own task.
    executor_.reset();
  }

  std::unique_ptr<T> take() {
    auto state = state_;
    std::unique_ptr<T> item;
    bool refill = false;
    {
      std::lock_guard lock(state->mutex);
      if (state->stopped) {
        throw std::runtime_error("prepared reservoir stopped");
      }
      if (!state->ready.empty()) {
        item = std::move(state->ready.back());
        state->ready.pop_back();
        ++state->checkoutHits;
      } else {
        ++state->checkoutMisses;
      }
      if (!state->refillScheduled) {
        state->refillScheduled = true;
        refill = true;
      }
    }
    if (refill) {
      try {
        executor_->add([state] { replenish(state); });
      } catch (...) {
        std::lock_guard lock(state->mutex);
        state->refillScheduled = false;
        ++state->refillErrors;
      }
    }
    if (!item) {
      throw std::runtime_error("prepared URMA resources exhausted");
    }
    return item;
  }

  void stop() noexcept {
    std::vector<std::unique_ptr<T>> unused;
    {
      std::lock_guard lock(state_->mutex);
      state_->stopped = true;
      unused.swap(state_->ready);
    }
    // Destruction can retire resources; never do it while holding the mutex.
  }

  Snapshot snapshotStats() const {
    std::lock_guard lock(state_->mutex);
    return {
        state_->capacity,
        state_->ready.size(),
        state_->checkoutHits,
        state_->checkoutMisses,
        state_->prepared,
        state_->refillErrors,
        state_->refillScheduled,
        state_->stopped};
  }

 private:
  struct State {
    State(size_t count, Factory create)
        : capacity(count), factory(std::move(create)) {
      ready.reserve(count);
    }
    const size_t capacity;
    const Factory factory;
    std::mutex mutex;
    std::vector<std::unique_ptr<T>> ready;
    uint64_t checkoutHits{0}, checkoutMisses{0}, prepared{0}, refillErrors{0};
    bool refillScheduled{false}, stopped{false};
  };

  static void replenish(const std::shared_ptr<State>& state) noexcept {
    // One task prepares at most capacity items, even if concurrent checkout
    // consumes every replacement. It never spins indefinitely under churn.
    for (size_t i = 0; i < state->capacity; ++i) {
      {
        std::lock_guard lock(state->mutex);
        if (state->stopped || state->ready.size() == state->capacity) {
          break;
        }
      }
      std::unique_ptr<T> item;
      try {
        item = state->factory();
        if (!item) {
          throw std::runtime_error(
              "prepared resource factory returned nullptr");
        }
      } catch (...) {
        std::lock_guard lock(state->mutex);
        ++state->refillErrors;
        break;
      }
      {
        std::lock_guard lock(state->mutex);
        ++state->prepared;
        if (!state->stopped) {
          state->ready.push_back(std::move(item));
        }
      }
      // If stop raced with preparation, the unused result retires here.
    }
    std::lock_guard lock(state->mutex);
    state->refillScheduled = false;
  }

  // State intentionally has no strong reference to executor_.
  std::shared_ptr<folly::Executor> executor_;
  std::shared_ptr<State> state_;
};
} // namespace apache::thrift::urma_rpc
