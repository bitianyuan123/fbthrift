/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <stdint.h>

// Test-only liburma ABI recorder. Explicitly injected completion/notification
// records exercise API decoding; no device, DMA or network is simulated.
// Calls are serialized to allow the process-pool async dispatcher.
// Callers must retire every object before reset.
enum UrmalabShimStat {
  SHIM_VIOLATIONS,
  SHIM_INIT_CALLS,
  SHIM_QUERY_CALLS,
  SHIM_CONTEXT_CREATE_CALLS,
  SHIM_CONTEXT_DELETE_CALLS,
  SHIM_CONTEXT_OPTION_CALLS,
  SHIM_JFCE_CREATE_CALLS,
  SHIM_JFCE_DELETE_CALLS,
  SHIM_JFC_CREATE_CALLS,
  SHIM_JFC_DELETE_CALLS,
  SHIM_JFR_CREATE_CALLS,
  SHIM_JFR_DELETE_CALLS,
  SHIM_JETTY_CREATE_CALLS,
  SHIM_JETTY_DELETE_CALLS,
  SHIM_REGISTER_CALLS,
  SHIM_UNREGISTER_CALLS,
  SHIM_IMPORT_SEG_CALLS,
  SHIM_UNIMPORT_SEG_CALLS,
  SHIM_IMPORT_JETTY_CALLS,
  SHIM_UNIMPORT_JETTY_CALLS,
  SHIM_BIND_CALLS,
  SHIM_UNBIND_CALLS,
  SHIM_POST_CALLS,
  SHIM_POSTED_WRS,
  SHIM_RECEIVE_POST_CALLS,
  SHIM_RECEIVE_WRS,
  SHIM_POLL_CALLS,
  SHIM_FLUSH_CALLS,
  SHIM_MODERATION_CALLS,
  SHIM_MODERATION_MASK,
  SHIM_MODERATION_COUNT,
  SHIM_MODERATION_PERIOD_US,
  SHIM_LAST_OPCODE,
  SHIM_LAST_BATCH,
  SHIM_LAST_SIGNAL_MASK,
  SHIM_LAST_FENCE_MASK,
  SHIM_LAST_SRC_COUNT,
  SHIM_LAST_DST_COUNT,
  SHIM_LAST_IMMEDIATE,
  SHIM_MAX_LOCAL_SGE_BYTES,
  SHIM_MAX_REMOTE_SGE_BYTES,
  SHIM_ARM_CALLS,
  SHIM_WAIT_CALLS,
  SHIM_ACK_CALLS,
  SHIM_ASYNC_GET_CALLS,
  SHIM_ASYNC_ACK_CALLS,
  SHIM_LAST_REMOTE_ADDR,
  SHIM_IMPORT_WAITING,
  SHIM_FLUSH_WAITING,
  SHIM_LAST_WAIT_CAPACITY,
  SHIM_ACKED_EVENTS,
  SHIM_LIVE_OBJECTS,
  SHIM_LAST_JFS_MAX_SGE,
  SHIM_STAT_COUNT
};
enum UrmalabShimRetireFault {
  SHIM_RETIRE_MODIFY_JETTY = 1, SHIM_RETIRE_WAIT_ERROR,
  SHIM_RETIRE_WAIT_INTERRUPTED, SHIM_RETIRE_POLL_ERROR, SHIM_RETIRE_POLL_FULL,
  SHIM_RETIRE_FLUSH_ERROR, SHIM_RETIRE_FLUSH_FULL, SHIM_RETIRE_UNBIND,
  SHIM_RETIRE_DELETE_JETTY, SHIM_RETIRE_WAIT_AGAIN,
  SHIM_RETIRE_WAIT_UNTIL_POLL, SHIM_RETIRE_FLUSH_NOTIFY,
  SHIM_RETIRE_POLL_OVERSIZE, SHIM_RETIRE_FLUSH_OVERSIZE
};

#ifdef __cplusplus
extern "C" {
#endif
void urmalab_shim_reset(void);
void urmalab_shim_expect(
    uint32_t opcode, uint32_t count, uint32_t signal_mask, uint32_t fence);
uint64_t urmalab_shim_stat(uint32_t key);
// >=0: fail post, pointing bad_wr at that index when it exists; -1: disable.
// This does NOT assert that earlier WRs were accepted by a real device.
void urmalab_shim_fail_after(int32_t prefix);
void urmalab_shim_fail_moderation(int32_t enabled);
void urmalab_shim_limits(
    uint64_t max_msg, uint32_t max_read, uint32_t max_write);
void urmalab_shim_sge_limits(uint32_t device_limit, uint32_t created_limit);
// Inject one SDK async record for a created Jetty; jetty_id identifies its
// context even for a context-wide event. No completion or DMA is generated.
int32_t urmalab_shim_emit_async(uint32_t event_type, uint32_t jetty_id);
void urmalab_shim_fail_import(int32_t enabled);
void urmalab_shim_block_import(int32_t enabled);
void urmalab_shim_unimport_wait_async(uint32_t jetty_id);
void urmalab_shim_fail_unimport(int32_t count);
void urmalab_shim_fail_register(uint32_t call_number);
// A zero error leaves errno untouched, as SDK paths without errno may do.
void urmalab_shim_fail_register_errno(uint32_t call_number, int32_t error_number);
void urmalab_shim_register_extension(
    uint32_t call_number, uint32_t flags, uint32_t length);
// Successful destruction overwrites errno to expose late diagnostic reads.
void urmalab_shim_cleanup_errno(int32_t error_number);
void urmalab_shim_fail_async_get(int32_t enabled);
// Inject this cold retirement operation's next count failures; 0 disables.
void urmalab_shim_retire_fault(uint32_t operation, uint32_t count);
void urmalab_shim_block_flush(int32_t enabled);
// Inject a bounded notification count for the Jetty's send CQ.
int32_t urmalab_shim_notify(uint32_t jetty_id, uint32_t count);
// Limit the number returned by one SDK wait, independently of its requested
// capacity. One models bonding with one ready physical JFCE; zero resets.
void urmalab_shim_notification_batch_limit(uint32_t count);
// Replace one entry of the next nonempty notification batch with nullptr.
void urmalab_shim_null_notification(uint32_t batch_index);
// The poll hook deliberately overwrites only opcode-valid fields, like the
// SDK. In particular SEND does not initialize imm_data.
void urmalab_shim_completion(uint64_t id, uint32_t bytes, uint32_t receive,
    uint32_t opcode, uint64_t immediate, uint32_t status);
#ifdef __cplusplus
}
#endif
