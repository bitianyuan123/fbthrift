/* SPDX-License-Identifier: Apache-2.0 */
#include "NativeShim.h"
#include <urma_api.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstring>
#include <mutex>
#include <condition_variable>
#include <chrono>
#include <sys/eventfd.h>
#include <unistd.h>

namespace {
std::recursive_mutex mutex;
std::condition_variable_any condition;
std::array<uint64_t, SHIM_STAT_COUNT> stats{};
struct Registered {
  urma_target_seg_t* target{};
  urma_token_t token{};
};
std::array<Registered, 128> segments{};
std::array<urma_target_seg_t*, 128> imports{};
std::array<urma_jetty_t*, 128> jetties{};
struct AsyncRecord { urma_async_event_t event{}; unsigned state{0}; };
std::array<AsyncRecord, 128> events{};
urma_device_t device{};
uint32_t nextId = 1;
uint32_t expectedOpcode{}, expectedCount{}, expectedSignal{}, expectedFence{};
int32_t failPrefix = -1;
bool failModeration = false;
bool failImport = false;
bool failAsyncGet = false;
bool blockImport = false;
bool blockFlush = false;
int32_t failUnimport = 0;
uint32_t unimportAsyncJetty = 0;
uint32_t failRegisterAt = 0;
int32_t registerErrno = 0, cleanupErrno = 0;
uint32_t extensionAt = 0, extensionFlags = 0, extensionLength = 0;
uint64_t maxMessage = 65536;
uint32_t maxRead = 268435456, maxWrite = 268435456;
uint32_t maxSge = 2, createdSge = 2;
urma_jfc_t* notificationJfc = nullptr;
uint32_t pendingNotifications = 0;
uint32_t notificationBatchLimit = UINT32_MAX;
uint32_t nullNotificationIndex = UINT32_MAX;
urma_cr_t completion{};
bool completionPending = false;
uint32_t retireFault = 0, retireFaultCount = 0;
uint64_t retireFaultPollBaseline = 0;
bool failRetirement(uint32_t operation) {
  if (retireFault != operation || !retireFaultCount) return false;
  --retireFaultCount;
  return true;
}

bool check(bool valid) {
  if (!valid)
    ++stats[SHIM_VIOLATIONS];
  return valid;
}
template <class T>
T* create() {
  auto* object = new T{};
  ++stats[SHIM_LIVE_OBJECTS];
  return object;
}
template <class T>
urma_status_t destroy(T* object) {
  if (!check(object != nullptr && stats[SHIM_LIVE_OBJECTS] != 0))
    return URMA_EINVAL;
  --stats[SHIM_LIVE_OBJECTS];
  delete object;
  if (cleanupErrno) errno = cleanupErrno;
  return URMA_SUCCESS;
}
bool within(const urma_sge_t& sge, urma_target_seg_t* target) {
  if (!check(target && sge.tseg == target && !sge.user_tseg))
    return false;
  const auto base = target->seg.ubva.va;
  return check(sge.addr >= base && sge.addr - base <= target->seg.len &&
               sge.len <= target->seg.len - (sge.addr - base));
}
uint64_t validateSg(const urma_sg_t& sg, urma_context_t* context, bool remote) {
  if (!check(sg.sge && sg.num_sge > 0 && sg.num_sge <= maxSge))
    return 0;
  uint64_t bytes = 0;
  for (uint32_t i = 0; i < sg.num_sge; ++i) {
    auto* target = sg.sge[i].tseg;
    bool found = false;
    if (remote) {
      for (auto* imported : imports) if (imported && target == imported) found = true;
    } else {
      for (const auto& entry : segments)
        if (entry.target && target == entry.target &&
            target->seg.attr.bs.access == URMA_ACCESS_LOCAL_ONLY) found = true;
    }
    check(found && target && target->urma_ctx == context);
    if (found) within(sg.sge[i], target);
    if (remote) stats[SHIM_LAST_REMOTE_ADDR] = sg.sge[i].addr;
    bytes += sg.sge[i].len;
    auto key = remote ? SHIM_MAX_REMOTE_SGE_BYTES : SHIM_MAX_LOCAL_SGE_BYTES;
    stats[key] = std::max(stats[key], uint64_t(sg.sge[i].len));
  }
  return bytes;
}
} // namespace

extern "C" {
void urmalab_shim_reset() {
  std::lock_guard guard(mutex);
  if (stats[SHIM_LIVE_OBJECTS]) {
    ++stats[SHIM_VIOLATIONS];
    return;
  }
  stats = {};
  segments = {};
  imports = {}; jetties = {}; events = {};
  device = {};
  device.type = URMA_TRANSPORT_UB;
  std::strcpy(device.name, "urmalab-test-only");
  expectedOpcode = expectedCount = expectedSignal = expectedFence = 0;
  failPrefix = -1;
  failModeration = false;
  failImport = false;
  failAsyncGet = false;
  blockImport = false; failUnimport = 0; unimportAsyncJetty = 0;
  blockFlush = false;
  failRegisterAt = 0;
  registerErrno = cleanupErrno = 0;
  extensionAt = extensionFlags = extensionLength = 0;
  maxMessage = 65536;
  maxSge = createdSge = 2;
  maxRead = maxWrite = 268435456;
  notificationJfc = nullptr; pendingNotifications = 0;
  notificationBatchLimit = UINT32_MAX;
  nullNotificationIndex = UINT32_MAX;
  completion = {}; completionPending = false;
  retireFault = retireFaultCount = 0;
}
void urmalab_shim_expect(
    uint32_t opcode, uint32_t count, uint32_t signal_mask, uint32_t fence) {
  std::lock_guard guard(mutex);
  expectedOpcode = opcode;
  expectedCount = count;
  expectedSignal = signal_mask;
  expectedFence = fence;
}
void urmalab_shim_sge_limits(uint32_t device_limit, uint32_t created_limit) {
  std::lock_guard guard(mutex);
  maxSge = device_limit;
  createdSge = created_limit;
}
uint64_t urmalab_shim_stat(uint32_t key) {
  std::lock_guard guard(mutex);
  return key < stats.size() ? stats[key] : 0;
}
void urmalab_shim_fail_after(int32_t prefix) {
  std::lock_guard guard(mutex);
  failPrefix = prefix;
}
void urmalab_shim_fail_moderation(int32_t enabled) {
  std::lock_guard guard(mutex);
  failModeration = enabled != 0;
}
void urmalab_shim_fail_import(int32_t enabled) {
  std::lock_guard guard(mutex); failImport = enabled != 0; }
void urmalab_shim_block_import(int32_t enabled) {
  std::lock_guard guard(mutex);
  blockImport = enabled != 0;
  condition.notify_all();
}
void urmalab_shim_unimport_wait_async(uint32_t id) {
  std::lock_guard guard(mutex);
  unimportAsyncJetty = id;
}
void urmalab_shim_fail_unimport(int32_t count) {
  std::lock_guard guard(mutex);
  failUnimport = count;
}
void urmalab_shim_fail_register(uint32_t call) {
  std::lock_guard guard(mutex);
  failRegisterAt = call;
  registerErrno = 0;
}
void urmalab_shim_fail_register_errno(uint32_t call, int32_t error) {
  std::lock_guard guard(mutex);
  failRegisterAt = call;
  registerErrno = error;
}
void urmalab_shim_register_extension(uint32_t call, uint32_t flags, uint32_t length) {
  std::lock_guard guard(mutex);
  extensionAt = call;
  extensionFlags = flags;
  extensionLength = length;
}
void urmalab_shim_cleanup_errno(int32_t error) {
  std::lock_guard guard(mutex);
  cleanupErrno = error;
}
void urmalab_shim_fail_async_get(int32_t enabled) {
  std::lock_guard guard(mutex);
  failAsyncGet = enabled != 0;
}
void urmalab_shim_retire_fault(uint32_t operation, uint32_t count) {
  std::lock_guard guard(mutex);
  retireFault = operation;
  retireFaultCount = count;
  retireFaultPollBaseline = stats[SHIM_POLL_CALLS];
}
void urmalab_shim_block_flush(int32_t enabled) {
  std::lock_guard guard(mutex);
  blockFlush = enabled != 0;
  condition.notify_all();
}
void urmalab_shim_limits(uint64_t message, uint32_t read, uint32_t write) {
  std::lock_guard guard(mutex);
  maxMessage = message;
  maxRead = read;
  maxWrite = write;
}

urma_status_t urma_init(urma_init_attr_t*) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_INIT_CALLS];
  return URMA_SUCCESS;
}
urma_device_t* urma_get_device_by_name(char* name) {
  std::lock_guard guard(mutex);
  return check(name && *name) ? &device : nullptr;
}
urma_status_t urma_query_device(urma_device_t* dev, urma_device_attr_t* attr) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_QUERY_CALLS];
  if (!check(dev == &device && attr))
    return URMA_EINVAL;
  *attr = {};
  auto& c = attr->dev_cap;
  c.trans_mode = URMA_TM_RC;
  c.max_msg_size = maxMessage;
  c.max_read_size = maxRead;
  c.max_write_size = maxWrite;
  c.max_jfs_depth = c.max_jfr_depth = 8192;
  c.max_jfc_depth = 16384;
  c.max_jfs_sge = maxSge;
  c.max_jfr_sge = c.max_jfs_rsge = 1;
  c.rc_order_cap.bs.ol = 1;
  c.rc_tp_cap.bs.ctp = c.rc_tp_cap.bs.rtp = 1;
  c.priority_info[0].tp_type.bs.ctp = 1;
  c.priority_info[1].tp_type.bs.rtp = 1;
  return URMA_SUCCESS;
}
urma_context_t* urma_create_context(urma_device_t* dev, uint32_t index) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_CONTEXT_CREATE_CALLS];
  auto* c = create<urma_context_t>();
  c->dev = dev;
  c->eid_index = index;
  c->uasid = 42;
  std::memset(c->eid.raw, 0x42, sizeof(c->eid.raw));
  c->aggr_mode = URMA_AGGR_MODE_STANDALONE;
  c->async_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC | EFD_SEMAPHORE);
  if (c->async_fd < 0) {
    destroy(c);
    return nullptr;
  }
  return c;
}
urma_status_t urma_delete_context(urma_context_t* c) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_CONTEXT_DELETE_CALLS];
  if (c)
    close(c->async_fd);
  return destroy(c);
}
urma_status_t urma_set_context_opt(
    urma_context_t* c, urma_opt_name_t name, const void* value, size_t length) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_CONTEXT_OPTION_CALLS];
  if (!check(c && name == URMA_OPT_AGGR_MODE && value &&
             length == sizeof(urma_context_aggr_mode_t)))
    return URMA_EINVAL;
  c->aggr_mode = *static_cast<const urma_context_aggr_mode_t*>(value);
  return URMA_SUCCESS;
}
urma_jfce_t* urma_create_jfce(urma_context_t* c) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFCE_CREATE_CALLS];
  auto* e = create<urma_jfce_t>();
  e->urma_ctx = c;
  e->fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
  if (e->fd < 0) {
    destroy(e);
    return nullptr;
  }
  return e;
}
urma_status_t urma_delete_jfce(urma_jfce_t* e) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFCE_DELETE_CALLS];
  if (e)
    close(e->fd);
  return destroy(e);
}
urma_jfc_t* urma_create_jfc(urma_context_t* c, urma_jfc_cfg_t* config) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFC_CREATE_CALLS];
  if (!check(c && config && config->jfce && config->flag.bs.non_blocking))
    return nullptr;
  auto* j = create<urma_jfc_t>();
  j->urma_ctx = c;
  j->jfc_cfg = *config;
  return j;
}
urma_status_t urma_modify_jfc(urma_jfc_t* j, urma_jfc_attr_t* attr) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_MODERATION_CALLS];
  if (!check(j && attr))
    return URMA_EINVAL;
  stats[SHIM_MODERATION_MASK] = attr->mask;
  stats[SHIM_MODERATION_COUNT] = attr->moderate_count;
  stats[SHIM_MODERATION_PERIOD_US] = attr->moderate_period;
  return failModeration ? URMA_FAIL : URMA_SUCCESS;
}
urma_status_t urma_delete_jfc(urma_jfc_t* j) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFC_DELETE_CALLS];
  if (notificationJfc == j) {
    check(pendingNotifications == 0);
    notificationJfc = nullptr;
  }
  return destroy(j);
}
urma_jfr_t* urma_create_jfr(urma_context_t* c, urma_jfr_cfg_t* config) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFR_CREATE_CALLS];
  if (!check(c && config && config->jfc && config->max_sge == 1 &&
             config->trans_mode == URMA_TM_RC && config->flag.bs.order_type == URMA_OL))
    return nullptr;
  auto* j = create<urma_jfr_t>();
  j->urma_ctx = c;
  j->jfr_cfg = *config;
  j->jfr_id = {c->eid, c->uasid, nextId++};
  return j;
}
urma_status_t urma_delete_jfr(urma_jfr_t* j) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JFR_DELETE_CALLS];
  return destroy(j);
}
urma_jetty_t* urma_create_jetty(urma_context_t* c, urma_jetty_cfg_t* config) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JETTY_CREATE_CALLS];
  if (!check(c && config && config->shared.jfr &&
             config->jfs_cfg.max_sge >= 2 && config->jfs_cfg.max_sge <= maxSge))
    return nullptr;
  auto* j = create<urma_jetty_t>();
  j->urma_ctx = c;
  j->jetty_cfg = *config;
  j->jetty_cfg.jfs_cfg.max_sge = std::min<uint32_t>(config->jfs_cfg.max_sge, createdSge);
  stats[SHIM_LAST_JFS_MAX_SGE] = j->jetty_cfg.jfs_cfg.max_sge;
  j->jetty_id = {c->eid, c->uasid, nextId++};
  for (auto*& entry : jetties) if (!entry) { entry = j; return j; }
  check(false);
  return j;
}
urma_status_t urma_modify_jetty(urma_jetty_t* j, urma_jetty_attr_t* attr) {
  std::lock_guard guard(mutex);
  if (failRetirement(SHIM_RETIRE_MODIFY_JETTY)) return URMA_FAIL;
  return check(j && attr && (attr->mask & JETTY_STATE) &&
               attr->state == URMA_JETTY_STATE_ERROR) ? URMA_SUCCESS : URMA_EINVAL;
}
urma_status_t urma_delete_jetty(urma_jetty_t* j) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_JETTY_DELETE_CALLS];
  if (failRetirement(SHIM_RETIRE_DELETE_JETTY)) return URMA_FAIL;
  check(j && !j->remote_jetty);
  for (const auto& record : events)
    if (record.state && record.event.element.jetty == j) return URMA_FAIL;
  for (auto*& entry : jetties) if (entry == j) entry = nullptr;
  return destroy(j);
}
urma_target_jetty_t* urma_import_jetty(
    urma_context_t* c, urma_rjetty_t* r, urma_token_t* token) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_IMPORT_JETTY_CALLS];
  if (!check(c && r && token && r->trans_mode == URMA_TM_RC &&
             r->flag.bs.order_type == URMA_OL))
    return nullptr;
  auto* j = create<urma_target_jetty_t>();
  j->urma_ctx = c;
  j->id = r->jetty_id;
  j->trans_mode = r->trans_mode;
  j->type = r->type;
  j->flag = r->flag;
  j->tp_type = r->tp_type;
  return j;
}
urma_status_t urma_unimport_jetty(urma_target_jetty_t* j) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_UNIMPORT_JETTY_CALLS];
  return destroy(j);
}
urma_status_t urma_bind_jetty(urma_jetty_t* j, urma_target_jetty_t* r) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_BIND_CALLS];
  if (!check(j && r && !j->remote_jetty))
    return URMA_EINVAL;
  j->remote_jetty = r;
  return URMA_SUCCESS;
}
urma_status_t urma_unbind_jetty(urma_jetty_t* j) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_UNBIND_CALLS];
  if (failRetirement(SHIM_RETIRE_UNBIND)) return URMA_FAIL;
  if (!check(j && j->remote_jetty))
    return URMA_EINVAL;
  j->remote_jetty = nullptr;
  return URMA_SUCCESS;
}
int urma_flush_jetty(urma_jetty_t* jetty, int count, urma_cr_t*) {
  std::unique_lock guard(mutex);
  ++stats[SHIM_FLUSH_CALLS];
  if (blockFlush) {
    ++stats[SHIM_FLUSH_WAITING];
    condition.wait(guard, [] { return !blockFlush; });
    --stats[SHIM_FLUSH_WAITING];
  }
  if (failRetirement(SHIM_RETIRE_FLUSH_ERROR)) return -1;
  if (failRetirement(SHIM_RETIRE_FLUSH_FULL)) return count;
  if (failRetirement(SHIM_RETIRE_FLUSH_OVERSIZE)) return count + 1;
  if (failRetirement(SHIM_RETIRE_FLUSH_NOTIFY)) {
    check(urmalab_shim_notify(jetty->jetty_id.id, 1) == 0);
  }
  return 0;
}
urma_target_seg_t* urma_register_seg(urma_context_t* c, urma_seg_cfg_t* config) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_REGISTER_CALLS];
  if (stats[SHIM_REGISTER_CALLS] == failRegisterAt) {
    if (registerErrno) errno = registerErrno;
    return nullptr;
  }
  if (!check(c && config && config->va && config->len))
    return nullptr;
  // The supported SDK's table-token protection region requires a 4 KiB VA.
  // Local-only registrations do not allocate that protection-table region.
  if ((config->flag.bs.access & (URMA_ACCESS_READ | URMA_ACCESS_WRITE | URMA_ACCESS_ATOMIC)) &&
      config->va % 4096) {
    errno = EINVAL;
    return nullptr;
  }
  for (auto& entry : segments) {
    if (entry.target)
      continue;
    auto* s = create<urma_target_seg_t>();
    s->urma_ctx = c;
    s->seg.ubva = {c->eid, c->uasid, config->va};
    s->seg.len = config->len;
    s->seg.attr.bs.access = config->flag.bs.access;
    s->seg.attr.bs.token_policy = config->flag.bs.token_policy;
    s->seg.token_id = nextId++;
    if (stats[SHIM_REGISTER_CALLS] == extensionAt) {
      s->seg.ext.flag.value = extensionFlags;
      s->seg.ext.length = extensionLength;
    }
    entry = {s, config->token_value};
    return s;
  }
  check(false);
  return nullptr;
}
urma_status_t urma_unregister_seg(urma_target_seg_t* s) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_UNREGISTER_CALLS];
  for (auto& entry : segments) {
    if (entry.target == s) {
      entry = {};
      return destroy(s);
    }
  }
  check(false);
  return URMA_EINVAL;
}
urma_target_seg_t* urma_import_seg(
    urma_context_t* c, urma_seg_t* seg, urma_token_t* token,
    uint64_t address, urma_import_seg_flag_t flag) {
  std::unique_lock guard(mutex);
  ++stats[SHIM_IMPORT_SEG_CALLS];
  if (blockImport) {
    stats[SHIM_IMPORT_WAITING] = 1;
    condition.wait(guard, [] { return !blockImport; });
    stats[SHIM_IMPORT_WAITING] = 0;
  }
  if (failImport) return nullptr;
  if (!check(c && seg && token && !address && flag.bs.mapping == URMA_SEG_NOMAP &&
             flag.bs.access == seg->attr.bs.access))
    return nullptr;
  // Tests loop back the endpoint; verify token/rights survived wire encoding.
  bool found = false;
  for (const auto& entry : segments) {
    if (entry.target && entry.target->seg.token_id == seg->token_id) {
      found = check(entry.target->seg.ubva.va == seg->ubva.va &&
                    entry.target->seg.len == seg->len &&
                    entry.target->seg.attr.value == seg->attr.value &&
                    entry.token.token == token->token);
      break;
    }
  }
  if (!check(found))
    return nullptr;
  auto* s = create<urma_target_seg_t>();
  s->urma_ctx = c;
  s->seg = *seg;
  for (auto*& entry : imports) if (!entry) { entry = s; return s; }
  check(false);
  return s;
}
urma_status_t urma_unimport_seg(urma_target_seg_t* s) {
  std::unique_lock guard(mutex);
  ++stats[SHIM_UNIMPORT_SEG_CALLS];
  if (failUnimport > 0) { --failUnimport; return URMA_FAIL; }
  if (unimportAsyncJetty) {
    auto id = unimportAsyncJetty;
    unimportAsyncJetty = 0;
    auto acknowledgements = stats[SHIM_ASYNC_ACK_CALLS];
    if (!check(urmalab_shim_emit_async(URMA_EVENT_JETTY_ERR, id) == 0))
      return URMA_FAIL;
    if (!check(condition.wait_for(guard, std::chrono::seconds(1), [&] {
          return stats[SHIM_ASYNC_ACK_CALLS] > acknowledgements;
        }))) return URMA_FAIL;
  }
  for (auto*& entry : imports) if (entry == s) entry = nullptr;
  return destroy(s);
}
urma_status_t urma_post_jetty_send_wr(
    urma_jetty_t* j, urma_jfs_wr_t* first, urma_jfs_wr_t** bad) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_POST_CALLS];
  const auto violationsBefore = stats[SHIM_VIOLATIONS];
  if (!check(j && first && bad && j->remote_jetty))
    return URMA_EINVAL;
  *bad = nullptr;
  uint32_t count = 0, signals = 0, fences = 0;
  for (auto* wr = first; wr && count < 32; wr = wr->next, ++count) {
    if (int32_t(count) == failPrefix)
      *bad = wr;
    check(wr->tjetty == j->remote_jetty && wr->flag.bs.place_order == 2 &&
          wr->flag.bs.comp_order == 1);
    auto unusedFlags = wr->flag;
    unusedFlags.bs.place_order = unusedFlags.bs.comp_order = 0;
    unusedFlags.bs.complete_enable = unusedFlags.bs.fence = 0;
    check(unusedFlags.value == 0);
    if (wr->flag.bs.complete_enable)
      signals |= uint32_t{1} << count;
    if (wr->flag.bs.fence)
      fences |= uint32_t{1} << count;
    stats[SHIM_LAST_OPCODE] = uint32_t(wr->opcode);
    if (expectedCount) {
      check(uint32_t(wr->opcode) == expectedOpcode);
      check(wr->flag.bs.fence == expectedFence);
    }
    if (wr->opcode == URMA_OPC_SEND) {
      check(wr->send.target_hint == 0 && wr->send.imm_data == 0 && !wr->send.tseg);
      // SEND occupies less than the largest union member. The provider's
      // descriptor initialization must also clear this inactive tail.
      const auto* bytes = reinterpret_cast<const unsigned char*>(&wr->rw);
      for (size_t i = sizeof(urma_send_wr_t); i < sizeof(urma_rw_wr_t); ++i)
        check(bytes[i] == 0);
      check(wr->send.src.num_sge <= j->jetty_cfg.jfs_cfg.max_sge);
      validateSg(wr->send.src, j->urma_ctx, false);
      stats[SHIM_LAST_SRC_COUNT] = wr->send.src.num_sge;
      stats[SHIM_LAST_DST_COUNT] = 0;
    } else if (wr->opcode == URMA_OPC_WRITE_IMM || wr->opcode == URMA_OPC_READ) {
      check(wr->rw.target_hint == 0);
      bool read = wr->opcode == URMA_OPC_READ;
      const auto source = validateSg(wr->rw.src, j->urma_ctx, read);
      const auto dest = validateSg(wr->rw.dst, j->urma_ctx, !read);
      check(source == dest && wr->rw.dst.num_sge == 1);
      if (read)
        check(wr->rw.src.num_sge == 1);
      stats[SHIM_LAST_SRC_COUNT] = wr->rw.src.num_sge;
      stats[SHIM_LAST_DST_COUNT] = wr->rw.dst.num_sge;
      stats[SHIM_LAST_IMMEDIATE] = wr->rw.notify_data;
    } else {
      check(false);
    }
    if (count == 31)
      check(!wr->next);
  }
  stats[SHIM_LAST_BATCH] = count;
  stats[SHIM_LAST_SIGNAL_MASK] = signals;
  stats[SHIM_LAST_FENCE_MASK] = fences;
  stats[SHIM_POSTED_WRS] += count; // observed WRs, not a receipt of acceptance
  if (expectedCount)
    check(count == expectedCount && signals == expectedSignal);
  return failPrefix >= 0 || stats[SHIM_VIOLATIONS] != violationsBefore
      ? URMA_FAIL : URMA_SUCCESS;
}
urma_status_t urma_post_jfr_wr(
    urma_jfr_t* j, urma_jfr_wr_t* first, urma_jfr_wr_t** bad) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_RECEIVE_POST_CALLS];
  if (!check(j && first && bad))
    return URMA_EINVAL;
  *bad = nullptr;
  uint32_t count = 0;
  for (auto* wr = first; wr && count < 32; wr = wr->next, ++count) {
    check(wr->src.num_sge == 1);
    validateSg(wr->src, j->urma_ctx, false);
    if (count == 31)
      check(!wr->next);
  }
  stats[SHIM_RECEIVE_WRS] += count;
  return URMA_SUCCESS;
}
int urma_poll_jfc(urma_jfc_t*, int capacity, urma_cr_t* out) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_POLL_CALLS];
  if (failRetirement(SHIM_RETIRE_POLL_ERROR)) return -1;
  if (failRetirement(SHIM_RETIRE_POLL_FULL)) return capacity;
  if (failRetirement(SHIM_RETIRE_POLL_OVERSIZE)) return capacity + 1;
  if (completionPending && capacity > 0) {
    out[0].user_ctx = completion.user_ctx;
    out[0].completion_len = completion.completion_len;
    out[0].flag.bs.s_r = completion.flag.bs.s_r;
    out[0].status = completion.status;
    if (completion.flag.bs.s_r) {
      out[0].opcode = completion.opcode;
      if (completion.opcode == URMA_CR_OPC_WRITE_WITH_IMM)
        out[0].imm_data = completion.imm_data;
    }
    completionPending = false;
    return 1;
  }
  return 0;
}
urma_status_t urma_rearm_jfc(urma_jfc_t*, bool) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_ARM_CALLS];
  return URMA_SUCCESS;
}
int urma_wait_jfc(urma_jfce_t* jfce, uint32_t capacity, int timeout, urma_jfc_t* out[]) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_WAIT_CALLS];
  stats[SHIM_LAST_WAIT_CAPACITY] = capacity;
  check(timeout == 0);
  if (failRetirement(SHIM_RETIRE_WAIT_ERROR)) { errno = EIO; return -1; }
  // URMA documents zero plus ERESTARTSYS as interrupted, not an empty proof.
  if (failRetirement(SHIM_RETIRE_WAIT_INTERRUPTED)) { errno = 512; return 0; }
  if (failRetirement(SHIM_RETIRE_WAIT_AGAIN)) { errno = EAGAIN; return -1; }
  if (!notificationJfc || notificationJfc->jfc_cfg.jfce != jfce) return 0;
  // Model a notification source that remains active until its CQ progresses.
  // A retirement implementation that gates poll on wait returning zero never
  // advances; a bounded CQ/flush pass does. No hardware completion is modeled.
  if (stats[SHIM_POLL_CALLS] == retireFaultPollBaseline &&
      failRetirement(SHIM_RETIRE_WAIT_UNTIL_POLL)) {
    pendingNotifications = 1;
    eventfd_t ignored;
    (void)eventfd_read(jfce->fd, &ignored);
    check(eventfd_write(jfce->fd, 1) == 0);
  }
  auto n = std::min({capacity, pendingNotifications, notificationBatchLimit});
  for (uint32_t i = 0; i < n; ++i)
    out[i] = i == nullNotificationIndex ? nullptr : notificationJfc;
  if (n) nullNotificationIndex = UINT32_MAX;
  pendingNotifications -= n;
  if (!pendingNotifications) {
    eventfd_t ignored;
    (void)eventfd_read(jfce->fd, &ignored);
  }
  return int(n);
}
void urma_ack_jfc(urma_jfc_t* cq[], uint32_t count[], uint32_t n) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_ACK_CALLS];
  for (uint32_t i = 0; i < n; ++i) {
    check(cq[i] == notificationJfc);
    stats[SHIM_ACKED_EVENTS] += count[i];
  }
}
int32_t urmalab_shim_notify(uint32_t id, uint32_t count) {
  std::lock_guard guard(mutex);
  for (auto* jetty : jetties) {
    if (!jetty || jetty->jetty_id.id != id) continue;
    notificationJfc = jetty->jetty_cfg.jfs_cfg.jfc;
    pendingNotifications = count;
    eventfd_t ignored;
    (void)eventfd_read(notificationJfc->jfc_cfg.jfce->fd, &ignored);
    if (count) check(eventfd_write(notificationJfc->jfc_cfg.jfce->fd, 1) == 0);
    return 0;
  }
  return -1;
}
void urmalab_shim_null_notification(uint32_t index) {
  std::lock_guard guard(mutex);
  nullNotificationIndex = index;
}
void urmalab_shim_notification_batch_limit(uint32_t count) {
  std::lock_guard guard(mutex);
  notificationBatchLimit = count ? count : UINT32_MAX;
}
void urmalab_shim_completion(uint64_t id, uint32_t bytes, uint32_t receive,
    uint32_t opcode, uint64_t immediate, uint32_t status) {
  std::lock_guard guard(mutex);
  completion = {};
  completion.user_ctx = id;
  completion.completion_len = bytes;
  completion.flag.bs.s_r = receive != 0;
  completion.opcode = static_cast<urma_cr_opcode_t>(opcode);
  completion.imm_data = immediate;
  completion.status = static_cast<urma_cr_status_t>(status);
  completionPending = true;
}
int32_t urmalab_shim_emit_async(uint32_t type, uint32_t id) {
  std::lock_guard guard(mutex);
  for (auto* jetty : jetties) {
    if (!jetty || jetty->jetty_id.id != id) continue;
    for (auto& record : events) {
      if (record.state) continue;
      record.event.urma_ctx = jetty->urma_ctx;
      record.event.event_type = static_cast<urma_async_event_type_t>(type);
      record.event.element.jetty = jetty;
      if (type == URMA_EVENT_JFC_ERR) record.event.element.jfc = jetty->jetty_cfg.jfs_cfg.jfc;
      if (type == URMA_EVENT_JFR_ERR) record.event.element.jfr = jetty->jetty_cfg.shared.jfr;
      record.state = 1;
      return eventfd_write(jetty->urma_ctx->async_fd, 1) == 0 ? 0 : -1;
    }
  }
  return -1;
}
urma_status_t urma_get_async_event(urma_context_t* context, urma_async_event_t* out) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_ASYNC_GET_CALLS];
  if (failAsyncGet) { errno = EIO; return URMA_FAIL; }
  for (auto& record : events) {
    if (record.state != 1 || record.event.urma_ctx != context) continue;
    eventfd_t value;
    if (eventfd_read(context->async_fd, &value) != 0) return URMA_FAIL;
    *out = record.event;
    record.state = 2;
    return URMA_SUCCESS;
  }
  errno = EAGAIN;
  return URMA_FAIL;
}
void urma_ack_async_event(urma_async_event_t* event) {
  std::lock_guard guard(mutex);
  ++stats[SHIM_ASYNC_ACK_CALLS];
  for (auto& record : events) {
    if (record.state == 2 && record.event.urma_ctx == event->urma_ctx &&
        record.event.event_type == event->event_type &&
        record.event.element.jetty == event->element.jetty) {
      record = {};
      condition.notify_all();
      return;
    }
  }
  check(false);
}
} // extern "C"
