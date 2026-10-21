/* SPDX-License-Identifier: Apache-2.0 */
#include "PreparedReservoir.h"

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <thread>
#include <folly/executors/CPUThreadPoolExecutor.h>

using apache::thrift::urma_rpc::PreparedReservoir;
using namespace std::chrono_literals;

#define REQUIRE(condition)                                     \
  do {                                                         \
    if (!(condition)) {                                        \
      throw std::runtime_error("require failed: " #condition); \
    }                                                          \
  } while (false)

namespace {
struct Counts {
  std::atomic<unsigned> created{0}, destroyed{0};
};
struct Item {
  explicit Item(std::shared_ptr<Counts> counts) : counts(std::move(counts)) {
    ++this->counts->created;
  }
  ~Item() { ++counts->destroyed; }
  std::shared_ptr<Counts> counts;
};
class ManualExecutor final : public folly::Executor {
 public:
  void add(folly::Func task) override {
    if (reject)
      throw std::runtime_error("executor stopped");
    tasks.push_back(std::move(task));
  }
  void runOne() {
    REQUIRE(!tasks.empty());
    auto task = std::move(tasks.front());
    tasks.pop_front();
    task();
  }
  bool reject{false};
  std::deque<folly::Func> tasks;
};
template <class F>
void requireThrows(F&& fn) {
  bool thrown = false;
  try {
    fn();
  } catch (const std::exception&) {
    thrown = true;
  }
  REQUIRE(thrown);
}
auto factory(std::shared_ptr<Counts> counts) {
  return [counts] { return std::make_unique<Item>(counts); };
}

void boundedCheckout() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<ManualExecutor>();
  {
    PreparedReservoir<Item> pool(2, executor, factory(counts));
    REQUIRE(pool.snapshotStats().ready == 2);
    auto first = pool.take();
    auto second = pool.take();
    requireThrows([&] { pool.take(); });
    REQUIRE(executor->tasks.size() == 1);
    REQUIRE(counts->created == 2); // Checkout never constructs synchronously.
    executor->runOne();
    auto snapshot = pool.snapshotStats();
    REQUIRE(snapshot.ready == 2 && snapshot.checkoutHits == 2);
    REQUIRE(snapshot.checkoutMisses == 1 && snapshot.prepared == 4);
    first.reset();
    second.reset();
    REQUIRE(pool.snapshotStats().ready == 2); // Used entries never return.
    pool.stop();
    REQUIRE(counts->destroyed == 4);
    requireThrows([&] { pool.take(); });
  }
  REQUIRE(counts->created == counts->destroyed);
}

void destroyWithQueuedRefill() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<ManualExecutor>();
  {
    PreparedReservoir<Item> pool(2, executor, factory(counts));
    auto item = pool.take();
    REQUIRE(executor->tasks.size() == 1);
  }
  REQUIRE(counts->created == counts->destroyed);
  executor->runOne(); // Only State is retained, and it is marked stopped.
  REQUIRE(counts->created == 2 && counts->destroyed == 2);
}

void refillFailureCanRetry() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<ManualExecutor>();
  bool fail = false;
  PreparedReservoir<Item> pool(1, executor, [&] {
    if (fail)
      throw std::runtime_error("injected preparation failure");
    return std::make_unique<Item>(counts);
  });
  auto item = pool.take();
  fail = true;
  executor->runOne();
  REQUIRE(pool.snapshotStats().refillErrors == 1);
  REQUIRE(!pool.snapshotStats().refillScheduled);
  requireThrows([&] { pool.take(); });
  REQUIRE(counts->created == 1);
  fail = false;
  executor->runOne();
  REQUIRE(pool.snapshotStats().ready == 1 && counts->created == 2);
}

void startupFailureReleasesEarlierEntries() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<ManualExecutor>();
  requireThrows([&] {
    PreparedReservoir<Item> pool(3, executor, [&] {
      if (counts->created == 2) {
        throw std::runtime_error("injected startup failure");
      }
      return std::make_unique<Item>(counts);
    });
  });
  REQUIRE(counts->created == 2 && counts->destroyed == 2);
  REQUIRE(executor->tasks.empty());
}

void executorRejectDoesNotLoseCheckedOutEntry() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<ManualExecutor>();
  PreparedReservoir<Item> pool(1, executor, factory(counts));
  executor->reject = true;
  auto item = pool.take();
  REQUIRE(item != nullptr);
  REQUIRE(pool.snapshotStats().refillErrors == 1);
  REQUIRE(!pool.snapshotStats().refillScheduled);
  requireThrows([&] { pool.take(); });
  REQUIRE(counts->created == 1);
}

void stopWhilePreparing() {
  auto counts = std::make_shared<Counts>();
  auto executor = std::make_shared<folly::CPUThreadPoolExecutor>(1);
  std::mutex mutex;
  std::condition_variable cv;
  bool preparing = false, proceed = false;
  std::atomic<unsigned> calls{0};
  auto pool = std::make_unique<PreparedReservoir<Item>>(1, executor, [&] {
    if (calls.fetch_add(1) > 0) {
      std::unique_lock lock(mutex);
      preparing = true;
      cv.notify_all();
      if (!cv.wait_for(lock, 3s, [&] { return proceed; })) {
        throw std::runtime_error("test preparation gate timed out");
      }
    }
    return std::make_unique<Item>(counts);
  });
  auto item = pool->take();
  {
    std::unique_lock lock(mutex);
    REQUIRE(cv.wait_for(lock, 3s, [&] { return preparing; }));
  }
  pool->stop();
  pool.reset(); // Task owns State, not the reservoir or executor.
  {
    std::lock_guard lock(mutex);
    proceed = true;
  }
  cv.notify_all();
  executor->join();
  REQUIRE(counts->created == 2 && counts->destroyed == 1);
  item.reset();
  REQUIRE(counts->created == counts->destroyed);
}

void invalidAndNullFactoriesFail() {
  auto executor = std::make_shared<ManualExecutor>();
  auto counts = std::make_shared<Counts>();
  requireThrows(
      [&] { PreparedReservoir<Item> pool(0, executor, factory(counts)); });
  requireThrows(
      [&] { PreparedReservoir<Item> pool(1, nullptr, factory(counts)); });
  requireThrows([&] {
    PreparedReservoir<Item> pool(
        1, executor, [] { return std::unique_ptr<Item>{}; });
  });
}
} // namespace

int main() {
  const std::pair<const char*, void (*)()> cases[]{
      {"bounded_checkout", boundedCheckout},
      {"destroy_with_queued_refill", destroyWithQueuedRefill},
      {"refill_failure_retry", refillFailureCanRetry},
      {"startup_failure_cleanup", startupFailureReleasesEarlierEntries},
      {"executor_reject_preserves_checkout",
       executorRejectDoesNotLoseCheckedOutEntry},
      {"stop_while_preparing", stopWhilePreparing},
      {"invalid_factory", invalidAndNullFactoriesFail}};
  try {
    for (auto [name, test] : cases) {
      test();
      std::cout << "PASS " << name << '\n';
    }
  } catch (const std::exception& error) {
    std::cerr << "FAIL " << error.what() << '\n';
    return 1;
  }
}
