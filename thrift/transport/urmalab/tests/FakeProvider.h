/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <span>
#include <urmalab/Core.h>

namespace apache::thrift::urmalab::test {
// Deterministic DMA simulator. No TCP, no claims about real device behavior.
class FakeProvider final : public Provider {
 public:
  ~FakeProvider() override;
  bool prepare(void*, size_t, const Config&) override;
  bool preparePool(const MemoryRegion&, const Config&) override;
  Endpoint endpoint() const override;
  bool connect(const Endpoint&) override;
  PostResult send(uint64_t, const Span*, size_t) noexcept override;
  PostResult receive(uint64_t, void*, size_t) noexcept override;
  PostResult postBatch(const WorkRequest*, size_t) noexcept override;
  PostResult receiveBatch(const ReceiveRequest*, size_t) noexcept override;
  bool selectiveCompletions() const noexcept override { return true; }
  int poll(Completion*, size_t) noexcept override;
  bool arm() noexcept override { return true; }
  bool consumeEvents() noexcept override;
  int eventFd() const noexcept override { return fd_; }
  bool retire() noexcept override;
  bool retirementRetryReady() const noexcept override {
    return retireProgressHint.load() && failRetire.load();
  }
  void peerQuiesced() noexcept override { peerQuiesced_ = true; }
  const char* name() const noexcept override { return "deterministic-fake"; }
  void pair(FakeProvider* peer) { peer_ = peer; }
  void push(Completion) noexcept;
  void inject(std::span<const std::byte>);
  bool blockSend{false}, blockReceive{false}, uncertainSend{false}, failPrepare{false},
      reverseCq{false}, zeroWriteNotification{false};
  std::atomic<bool> failRetire{false};
  std::atomic<bool> retireProgressHint{false};
  void (*retireHook)(void*) noexcept{nullptr};
  void* retireHookContext{nullptr};
  uint64_t sendCalls{0}, receiveCalls{0}, batchCalls{0}, receiveBatchCalls{0};
  mutable uint64_t endpointCalls{0};
  uint64_t lastBatchFirstId{0};
  void (*emptyPollHook)(void*) noexcept{nullptr};
  void* emptyPollContext{nullptr};
  void (*afterPollHook)(void*, Completion*, size_t) noexcept{nullptr};
  void* afterPollContext{nullptr};
  size_t uncertainAfter{SIZE_MAX};
  std::atomic<uint64_t> retireCalls{0};

 private:
  struct Receive {
    void* data{nullptr};
    size_t capacity{0};
    uint64_t id{0};
    bool posted{false};
  };
  bool signal_{true};
  std::byte* arena_{nullptr};
  size_t arenaBytes_{0}, stride_{0};
  Config config_{};
  MemoryRegion region_{};
  uint64_t session_{0};
  mutable bool exposed_{false};
  bool peerQuiesced_{false};
  FakeProvider* peer_{nullptr};
  std::vector<Receive> receive_;
  std::vector<Completion> cq_;
  size_t cqHead_{0}, cqCount_{0}, receiveNext_{0};
  int fd_{-1};
};
} // namespace apache::thrift::urmalab::test
