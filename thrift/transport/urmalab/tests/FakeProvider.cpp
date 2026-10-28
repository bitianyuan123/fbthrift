/* SPDX-License-Identifier: Apache-2.0 */
#include "FakeProvider.h"
#include <urmalab/MemoryLayout.h>
#include <sys/eventfd.h>
#include <unistd.h>
#include <cassert>
#include <cstring>

namespace apache::thrift::urmalab::test {
FakeProvider::~FakeProvider() {
  if (fd_ >= 0)
    ::close(fd_);
}
bool FakeProvider::prepare(void* arena, size_t bytes, const Config& c) {
  static std::atomic<uint64_t> generations{1};
  arena_ = static_cast<std::byte*>(arena);
  arenaBytes_ = bytes;
  config_ = c;
  stride_ = (size_t(c.slotBytes) + kWireHeader + 63) & ~size_t(63);
  session_ = generations.fetch_add(1);
  receive_.resize(c.rxSlots);
  cq_.resize((c.txSlots + c.rxSlots) * 4);
  fd_ = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
  return fd_ >= 0 && !failPrepare;
}
bool FakeProvider::preparePool(const MemoryRegion& region, const Config& c) {
  region_ = region;
  return prepare(region.base, region.bytes, c);
}
Endpoint FakeProvider::endpoint() const {
  ++endpointCalls;
  Endpoint e{};
  put32(e.data(), 0x46414b45);
  put32(e.data() + 4, region_.owner ? 3 : 2);
  put32(e.data() + 36, config_.slotBytes);
  put32(e.data() + 40, config_.rxSlots);
  put32(e.data() + 56, uint32_t(config_.transferMode));
  put32(e.data() + 60, config_.txSlots);
  put64(e.data() + 64, session_);
  put64(e.data() + 120, stride_);
  if (region_.owner) {
    put64(e.data() + 104, config_.transferMode == TransferMode::Read
        ? region_.txBytes : region_.rxBytes);
    put64(e.data() + 132, region_.poolEpoch);
    put64(e.data() + 140, region_.receiveWindowOffset);
    put64(e.data() + 148, region_.receiveWindowBytes);
  }
  exposed_ = config_.transferMode != TransferMode::Send;
  return e;
}
bool FakeProvider::connect(const Endpoint& e) {
  return peer_ && get32(e.data()) == 0x46414b45 &&
      get32(e.data() + 56) == uint32_t(config_.transferMode);
}
void FakeProvider::push(Completion c) noexcept {
  assert(cqCount_ < cq_.size());
  cq_[(cqHead_ + cqCount_) % cq_.size()] = c;
  ++cqCount_;
  (void)eventfd_write(fd_, 1);
}
PostResult FakeProvider::send(
    uint64_t id, const Span* spans, size_t n) noexcept {
  ++sendCalls;
  if (blockSend)
    return PostResult::Unposted;
  if (uncertainSend)
    return PostResult::Uncertain;
  if (!peer_)
    return PostResult::Uncertain;
  for (size_t i = 0; i < peer_->receive_.size(); ++i) {
    size_t index = (peer_->receiveNext_ + i) % peer_->receive_.size();
    auto& r = peer_->receive_[index];
    if (!r.posted)
      continue;
    size_t bytes = 0;
    for (size_t p = 0; p < n; ++p)
      bytes += spans[p].size;
    if (bytes > r.capacity)
      return PostResult::Uncertain;
    auto* dst = static_cast<std::byte*>(r.data);
    for (size_t p = 0; p < n; ++p) {
      std::memcpy(dst, spans[p].data, spans[p].size);
      dst += spans[p].size;
    }
    r.posted = false;
    peer_->receiveNext_ = (index + 1) % peer_->receive_.size();
    peer_->push({r.id, uint32_t(bytes), true, true});
    if (signal_) push({id, uint32_t(bytes), false, true});
    return PostResult::Accepted;
  }
  return PostResult::Unposted;
}
PostResult FakeProvider::postBatch(const WorkRequest* requests, size_t n) noexcept {
  ++batchCalls;
  if (n) lastBatchFirstId = requests[0].id;
  if (blockSend) return PostResult::Unposted;
  if (!peer_) return PostResult::Uncertain;
  size_t needed = 0, available = 0;
  for (size_t i = 0; i < n; ++i) needed += requests[i].kind != WorkKind::Read;
  for (const auto& r : peer_->receive_) available += r.posted;
  // Model an entirely unposted list on receive pressure. Do not pretend that
  // a partially executed software loop is a successful native batch.
  if (needed > available) return PostResult::Unposted;
  for (size_t i = 0; i < n; ++i) {
    if (i == uncertainAfter) return PostResult::Uncertain;
    const auto& w = requests[i];
    signal_ = w.signaled;
    if (w.kind == WorkKind::Send) {
      auto result = send(w.id, w.spans.data(), w.count);
      signal_ = true;
      if (result != PostResult::Accepted) return i ? PostResult::Uncertain : result;
      continue;
    }
    ++sendCalls;
    if (uncertainSend) return PostResult::Uncertain;
    size_t bytes = 0;
    for (size_t j = 0; j < w.count; ++j) bytes += w.spans[j].size;
    size_t window = peer_->stride_ * (w.kind == WorkKind::WriteImm ? peer_->config_.rxSlots : peer_->config_.txSlots);
    if (peer_->region_.owner)
      window = w.kind == WorkKind::WriteImm
          ? peer_->region_.receiveWindowBytes : peer_->region_.txBytes;
    if (w.remoteOffset > window || bytes > window - w.remoteOffset) return PostResult::Uncertain;
    auto* remote = peer_->arena_ + w.remoteOffset +
        (w.kind == WorkKind::WriteImm
            ? receiveAreaOffset(peer_->stride_ * peer_->config_.txSlots, peer_->config_.transferMode) : 0);
    if (peer_->region_.owner)
      remote = peer_->arena_ + w.remoteOffset + (w.kind == WorkKind::WriteImm
          ? peer_->region_.rxOffset + peer_->region_.receiveWindowOffset
          : peer_->region_.txOffset);
    if (w.kind == WorkKind::Read) {
      if (w.count != 1) return PostResult::Uncertain;
      std::memcpy(const_cast<std::byte*>(w.spans[0].data), remote, bytes);
    } else {
      auto* dst = remote;
      for (size_t j = 0; j < w.count; ++j) {
        std::memcpy(dst, w.spans[j].data, w.spans[j].size);
        dst += w.spans[j].size;
      }
      size_t slot = 0;
      while (slot < peer_->receive_.size() && !peer_->receive_[slot].posted) ++slot;
      auto& r = peer_->receive_[slot];
      r.posted = false;
      peer_->push({r.id, peer_->zeroWriteNotification ? 0u : uint32_t(bytes), true, true, WorkKind::WriteImm, w.immediate});
    }
    if (w.signaled) push({w.id, uint32_t(bytes), false, true, w.kind});
    signal_ = true;
  }
  return PostResult::Accepted;
}
PostResult FakeProvider::receiveBatch(const ReceiveRequest* requests, size_t n) noexcept {
  ++receiveBatchCalls;
  if (blockReceive) return PostResult::Unposted;
  return Provider::receiveBatch(requests, n);
}
PostResult FakeProvider::receive(uint64_t id, void* p, size_t n) noexcept {
  ++receiveCalls;
  const size_t slot = id & 65535;
  if (slot >= receive_.size() || receive_[slot].posted)
    return PostResult::Uncertain;
  receive_[slot] = {p, n, id, true};
  return PostResult::Accepted;
}
int FakeProvider::poll(Completion* out, size_t n) noexcept {
  size_t count = std::min(n, cqCount_);
  if (!count && emptyPollHook) {
    auto callback = emptyPollHook;
    emptyPollHook = nullptr;
    callback(emptyPollContext);
  }
  for (size_t i = 0; i < count; ++i) {
    if (reverseCq) {
      out[i] = cq_[(cqHead_ + cqCount_ - 1) % cq_.size()];
      --cqCount_;
    } else {
      out[i] = cq_[cqHead_];
      cqHead_ = (cqHead_ + 1) % cq_.size();
      --cqCount_;
    }
  }
  if (afterPollHook) afterPollHook(afterPollContext, out, count);
  return int(count);
}
bool FakeProvider::consumeEvents() noexcept {
  eventfd_t value;
  while (eventfd_read(fd_, &value) == 0) {
  }
  return true;
}
bool FakeProvider::retire() noexcept {
  ++retireCalls;
  if (retireHook) retireHook(retireHookContext);
  return !failRetire && (!exposed_ || peerQuiesced_);
}
void FakeProvider::inject(std::span<const std::byte> data) {
  for (auto& r : receive_)
    if (r.posted) {
      assert(data.size() <= r.capacity);
      std::memcpy(r.data, data.data(), data.size());
      r.posted = false;
      push({r.id, uint32_t(data.size()), true, true});
      return;
    }
  assert(false);
}
} // namespace apache::thrift::urmalab::test
