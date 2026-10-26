// Local callback-lifetime harness. This validates the public callback/default
// and WriteBatchContext ownership contracts, not Rocket's full flush wiring.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <cassert>
#include <deque>
#include <thrift/lib/cpp2/transport/rocket/server/detail/WriteBatchTypes.h>
using apache::thrift::MessageChannel;
using apache::thrift::rocket::WriteBatchContext;
struct Counts { int submitted{0}, errors{0}, sent{0}, destroyed{0}; };
struct Callback : MessageChannel::SendCallback {
  Counts& counts;
  bool* destroy;
  Callback(Counts& c, bool* d = nullptr) : counts(c), destroy(d) {}
  ~Callback() override { ++counts.destroyed; }
  void sendQueued() override {}
  void sendSubmitted() noexcept override {
    ++counts.submitted;
    if (destroy) *destroy = true;
  }
  void messageSent() override { ++counts.sent; delete this; }
  void messageSendError(folly::exception_wrapper&&) override {
    ++counts.errors; delete this;
  }
};
struct Legacy : MessageChannel::SendCallback {
  void sendQueued() override {}
  void messageSent() override {}
  void messageSendError(folly::exception_wrapper&&) override {}
};
WriteBatchContext batch(Counts& counts, bool* destroy = nullptr) {
  WriteBatchContext result;
  result.sendCallbacks.emplace_back(new Callback(counts, destroy));
  return result;
}
void observeThenMove(std::deque<WriteBatchContext>& inflight,
                     WriteBatchContext&& context, bool& destroy) {
  for (auto& cb : context.sendCallbacks) {
    cb->sendSubmitted();
    if (destroy) return;
  }
  inflight.push_back(std::move(context));
}
int main() {
  Legacy legacy;
  legacy.sendSubmitted(); // Existing derived callbacks remain source-compatible.
  std::deque<WriteBatchContext> inflight;
  Counts first, second;
  bool destroy = false;
  observeThenMove(inflight, batch(first), destroy);
  observeThenMove(inflight, batch(second), destroy);
  assert(inflight.size() == 2 && first.submitted == 1 && second.submitted == 1);
  assert(first.destroyed == 0 && second.destroyed == 0);
  for (auto& context : inflight) {
    for (auto& cb : context.sendCallbacks) cb.release()->messageSent();
  }
  inflight.clear();
  assert(first.sent == 1 && second.sent == 1 && first.errors == 0 && second.errors == 0);
  assert(first.destroyed == 1 && second.destroyed == 1);
  Counts closes, untouched;
  {
    auto context = batch(closes, &destroy);
    context.sendCallbacks.emplace_back(new Callback(untouched));
    observeThenMove(inflight, std::move(context), destroy);
    assert(inflight.empty() && closes.submitted == 1 && untouched.submitted == 0);
    assert(closes.errors == 0 && untouched.errors == 0);
  }
  assert(closes.errors == 1 && untouched.errors == 1);
  assert(closes.destroyed == 1 && untouched.destroyed == 1);
}
