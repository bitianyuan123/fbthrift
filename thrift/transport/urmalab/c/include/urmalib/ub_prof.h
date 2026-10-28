/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_PROF_H
#define UB_PROF_H
#include <stddef.h>
#include <stdint.h>
#include <stdatomic.h>

#ifdef __cplusplus
extern "C" {
#endif

/* All durations are CLOCK_MONOTONIC elapsed wall time, including scheduling.
 * None measures thread CPU, hardware DMA latency, or remote execution time.
 * Stages can nest/overlap and must not be added together. Native API stages
 * include failed attempts. CQ polls include empty calls and retirement drains.
 * POST_TO_CQ ends only after a matching, validated local CQE is observed.
 * RX spans begin at stream validation, not the hardware arrival timestamp.
 * CREDIT_BLOCKED ends when owner progress observes restored remote credit;
 * idle application/owner scheduling time is included. TX_SLOT_BLOCKED starts
 * at an attempted partial write with all local slots owned and ends at a
 * validated TX completion freeing one; it may overlap credit waiting. Stream
 * read/write/progress cover the complete operation after its owner check. */
/* BENCH stages measure the common TCP/URMA benchmark callbacks, not RESP server
 * execution. READ_HANDLER is inclusive from callback entry through read-side
 * work, ending before clientDone/writeHandler handoff (which may free the
 * client, submit another pipeline or exit). BUFFER_READ includes SDK read and
 * the client library ReaderFeed/SDS work. GET_REPLY includes parsing and reply
 * allocation; READY/NULL/ERROR classify its result using the same sample and
 * elapsed span. READY means a reply object, including a RESP error object;
 * ERROR means the library call failed. REPLY_FREE includes the real object
 * destructor. READ_SYNC_EVENTS covers the callback's source refresh. These
 * views overlap stream_read and each other; do not sum or infer CPU time. */
/* STREAM_PROVIDER_POLL includes notification handling, CQ APIs and native CQ
 * validation; STREAM_COMPLETIONS covers stream frame/session/credit dispatch
 * (including an empty result). STREAM_TX_PREPARE includes slot selection,
 * headers and gather copies before posting; STREAM_READY covers owner-local
 * readiness calculation after the external owner/process gate.
 * BENCH_WRITE_HANDLER starts after the original batch/random-key preparation
 * and ends at every TCP/URMA write-handler return, before the next event callback.
 * OUTPUT_APPEND is context-obuf staging in copy mode; BUFFER_WRITE is one
 * TCP cliWriteConn, URMA BufferWrite or borrowed attempt; WRITE_SYNC_EVENTS is
 * URMA source refresh.
 * SDK_OUTPUT_COMPACT measures only the partial-write SDS suffix compaction
 * in ordinary URMA BufferWrite; it excludes progress, posting and full drains.
 * None is the server command's execution span. All overlap enclosing stages. */
/* SERVER stages select TCP and URMA clients (including diagnostic TCP clients).
 * Boundary version 2 moves READ_HANDLER to readQueryFromClient, not a transport
 * callback wrapper; thread-offloaded callbacks include only enqueue work.
 * CONNECTION_READ wraps the read into querybuf (Redis compression, when enabled,
 * is included); it cannot isolate a TCP kernel copy. READ_PREPARE covers original
 * query-buffer capacity preparation before that read. READ_HANDLER covers the connection
 * callback including query-buffer preparation/read/processing; INPUT_PROCESS
 * includes parse, commands and input cleanup; COMMAND includes processCommand
 * and commandProcessed/reset/accounting, not asynchronous command completion.
 * PARSE covers Redis inline/multibulk primitives or Valkey parseInputBuffer,
 * including parser allocation/ownership transfer; product scopes differ.
 * READ_TURN_END covers bounded consumed-slot flush and credit at the owner
 * boundary. All are inclusive wall spans, never additive CPU measurements. */
/* QUERYBUF_MOVE times only sdsrange calls shifting a nonempty suffix, excluding
 * whole-buffer clears and unchanged prefixes. QUERYBUF_ROOM is the original
 * capacity/promotion helper (including no-op checks); QUERYBUF_ALLOC creates a
 * new input SDS. ARGV_ADOPT creates an object header taking the existing SDS;
 * ARGV_COPY creates an object by copying a bulk argument. Their sampled_bytes
 * are actual suffix bytes moved / bulk payload bytes copied in the completed
 * timing samples, not estimated totals or object/allocator metadata bytes. */
#define UB_PROF_STAGE_LIST(X)                                             \
    X(NATIVE_POST, native_post)                                           \
    X(NATIVE_RECV_POST, native_recv_post)                                 \
    X(NATIVE_POST_TO_CQ, native_post_to_cq)                               \
    X(NATIVE_WAIT, native_wait)                                           \
    X(NATIVE_ACK, native_ack)                                             \
    X(NATIVE_REARM, native_rearm)                                         \
    X(NATIVE_RX_CQ_POLL, native_rx_cq_poll)                               \
    X(NATIVE_RX_CQ_POLL_EMPTY, native_rx_cq_poll_empty)                   \
    X(NATIVE_RX_CQ_POLL_NONEMPTY, native_rx_cq_poll_nonempty)             \
    X(NATIVE_RX_CQ_POLL_ERROR, native_rx_cq_poll_error)                   \
    X(NATIVE_TX_CQ_POLL, native_tx_cq_poll)                               \
    X(NATIVE_TX_CQ_POLL_EMPTY, native_tx_cq_poll_empty)                   \
    X(NATIVE_TX_CQ_POLL_NONEMPTY, native_tx_cq_poll_nonempty)             \
    X(NATIVE_TX_CQ_POLL_ERROR, native_tx_cq_poll_error)                   \
    X(NATIVE_SHARED_CQ_POLL, native_shared_cq_poll)                       \
    X(NATIVE_SHARED_CQ_POLL_EMPTY, native_shared_cq_poll_empty)           \
    X(NATIVE_SHARED_CQ_POLL_NONEMPTY, native_shared_cq_poll_nonempty)     \
    X(NATIVE_SHARED_CQ_POLL_ERROR, native_shared_cq_poll_error)           \
    X(NATIVE_RETIRE_CQ_POLL, native_retire_cq_poll)                       \
    X(NATIVE_RETIRE_CQ_POLL_EMPTY, native_retire_cq_poll_empty)           \
    X(NATIVE_RETIRE_CQ_POLL_NONEMPTY, native_retire_cq_poll_nonempty)     \
    X(NATIVE_RETIRE_CQ_POLL_ERROR, native_retire_cq_poll_error)           \
    X(STREAM_PROGRESS_DIRECT, stream_progress_direct)                     \
    X(STREAM_PROGRESS_AGGREGATE, stream_progress_aggregate)               \
    X(STREAM_READ, stream_read)                                           \
    X(STREAM_WRITE, stream_write)                                         \
    X(TX_SLOT_BLOCKED, tx_slot_blocked)                                   \
    X(STREAM_TX_COPY, stream_tx_copy)                                     \
    X(STREAM_RX_COPY, stream_rx_copy)                                     \
    X(STREAM_REPOST, stream_repost)                                       \
    X(CONTROL_READ, control_read)                                         \
    X(CONTROL_WRITE, control_write)                                       \
    X(CREDIT_BLOCKED, credit_blocked)                                     \
    X(RX_CQ_TO_CONSUMED, rx_cq_to_consumed)                               \
    X(RX_CQ_TO_REPOST, rx_cq_to_repost)                                   \
    X(NATIVE_CREATE, native_create)                                       \
    X(NATIVE_CONTEXT_CREATE, native_context_create)                       \
    X(NATIVE_REGISTER, native_register)                                   \
    X(NATIVE_IMPORT, native_import)                                       \
    X(NATIVE_BIND, native_bind)                                           \
    X(BENCH_READ_HANDLER, bench_read_handler)                             \
    X(BENCH_BUFFER_READ, bench_buffer_read)                               \
    X(BENCH_GET_REPLY, bench_get_reply)                                   \
    X(BENCH_GET_REPLY_READY, bench_get_reply_ready)                       \
    X(BENCH_GET_REPLY_NULL, bench_get_reply_null)                         \
    X(BENCH_GET_REPLY_ERROR, bench_get_reply_error)                       \
    X(BENCH_REPLY_FREE, bench_reply_free)                                 \
    X(BENCH_READ_SYNC_EVENTS, bench_read_sync_events)                     \
    X(STREAM_PROVIDER_POLL, stream_provider_poll)                         \
    X(STREAM_COMPLETIONS, stream_completions)                             \
    X(STREAM_TX_PREPARE, stream_tx_prepare)                               \
    X(STREAM_READY, stream_ready)                                         \
    X(BENCH_WRITE_HANDLER, bench_write_handler)                           \
    X(BENCH_OUTPUT_APPEND, bench_output_append)                           \
    X(BENCH_BUFFER_WRITE, bench_buffer_write)                             \
    X(BENCH_WRITE_SYNC_EVENTS, bench_write_sync_events)                   \
    X(SDK_OUTPUT_COMPACT, sdk_output_compact)                             \
    X(STREAM_READ_TURN_END, stream_read_turn_end)                         \
    X(SERVER_READ_HANDLER, server_read_handler)                           \
    X(SERVER_INPUT_PROCESS, server_input_process)                         \
    X(SERVER_PARSE, server_parse)                                         \
    X(SERVER_COMMAND, server_command)                                     \
    X(NATIVE_RX_HANDOFF, native_rx_handoff)                               \
    X(NATIVE_RX_REPOST_HANDOFF, native_rx_repost_handoff)                 \
    X(NATIVE_RX_CYCLE_POST_TO_PUBLISH, native_rx_cycle_post_to_publish)   \
    X(NATIVE_RX_CYCLE_PUBLISH_TO_OWNER, native_rx_cycle_publish_to_owner) \
    X(NATIVE_RX_CYCLE_POST_TO_OWNER, native_rx_cycle_post_to_owner)       \
    X(SERVER_READ_PREPARE, server_read_prepare)                           \
    X(READ_TO_CQ, read_to_cq)                                             \
    X(SERVER_CONNECTION_READ, server_connection_read)                     \
    X(SERVER_SOURCE_TO_DISPATCH, server_source_to_dispatch)               \
    X(SERVER_READY_TO_READ_HANDLER, server_ready_to_read_handler)         \
    X(BENCH_SOURCE_TO_DISPATCH, bench_source_to_dispatch)                 \
    X(BENCH_READY_TO_READ_HANDLER, bench_ready_to_read_handler)           \
    X(SERVER_QUERYBUF_MOVE, server_querybuf_move)                         \
    X(SERVER_QUERYBUF_ROOM, server_querybuf_room)                         \
    X(SERVER_QUERYBUF_ALLOC, server_querybuf_alloc)                       \
    X(SERVER_ARGV_ADOPT, server_argv_adopt)                               \
    X(SERVER_ARGV_COPY, server_argv_copy)
typedef enum ub_prof_stage {
#define UB_PROF_ENUM(symbol, name) UB_PROF_##symbol,
    UB_PROF_STAGE_LIST(UB_PROF_ENUM)
#undef UB_PROF_ENUM
        UB_PROF_STAGE_COUNT
} ub_prof_stage;
#define UB_PROF_BUCKETS 64u
typedef uint64_t ub_prof_token;
typedef struct ub_prof_stage_stats {
    uint64_t attempts, count, sum_ns, max_ns, cancelled, dropped, sampled_bytes;
    uint64_t hist[UB_PROF_BUCKETS];
} ub_prof_stage_stats;
typedef struct ub_prof_snapshot {
    uint32_t sample_every;
    uint32_t sample_mode; /* 0=stride, 1=stratified; fixed at process init. */
    int initialized;
    ub_prof_stage_stats stages[UB_PROF_STAGE_COUNT];
} ub_prof_snapshot;

/* Strict process-once parsing: unset/0 disables, otherwise 1..UINT32_MAX.
 * SAMPLE_MODE is stride (default) or stratified.
 * Failed parsing is sticky. An inherited initialized process must exec before
 * using the runtime. The fork guard precedes the process-once lock; concurrent
 * first callers wait only for environment parsing, never provider I/O.
 * errno is preserved on success; configuration/fork errors are EINVAL/ECHILD. */
int ub_prof_init(char *error, size_t error_size);
int ub_prof_get_snapshot(ub_prof_snapshot *out);
const char *ub_prof_stage_name(ub_prof_stage stage);
uint64_t ub_prof_bucket_upper_ns(unsigned bucket);

/* Snapshot fields are individually atomic, not a cross-field transaction.
 * hist/sum/max are published before count, but a concurrent snapshot may be
 * skewed. Quiesce for exact accounting; max is a lifetime maximum and cannot
 * be subtracted for an interval. sum saturates at UINT64_MAX. Each enabled
 * stage uses stride (attempts 1,N+1,...) by default. Optional stratified mode
 * selects one deterministic hashed offset in each N-attempt block, with a
 * separate phase per stage. It avoids a fixed phase on periodic copy/CQ work,
 * but is not a guarantee of unbiased sampling. Compare profiling-off versus
 * sampled runs to assess observer overhead. cancelled means sampled
 * spans abandoned without a matching endpoint; dropped means a clock failure.
 * Helper calls preserve errno, allocate nothing and never log. Callers must
 * obey existing runtime process/owner gates; no per-stage getpid is added. */
#ifndef __cplusplus
extern _Atomic uint32_t ub_prof_sample_every;
#endif
/* C++ consumers use an accessor rather than depending on C11 atomic layout.
 * Existing C inline instrumentation retains its single relaxed atomic load. */
uint32_t ub_prof_sample_period(void);
static inline uint32_t ub_prof_load_period(void) {
#ifdef __cplusplus
    return ub_prof_sample_period();
#else
    return atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
#endif
}
ub_prof_token ub_prof_begin_sampled(ub_prof_stage stage, uint32_t every);
void ub_prof_begin_batch_sampled(ub_prof_stage stage, uint32_t every, ub_prof_token *tokens, unsigned count);
void ub_prof_end_sampled(ub_prof_stage stage, ub_prof_token token);
void ub_prof_end_bytes_sampled(ub_prof_stage stage, ub_prof_token token, uint64_t bytes);
void ub_prof_end_at_sampled(ub_prof_stage stage, ub_prof_token token, ub_prof_token end);
void ub_prof_cancel_sampled(ub_prof_stage stage);
void ub_prof_end_classified_sampled(ub_prof_stage stage, ub_prof_stage outcome, ub_prof_token token);
/* One native RX-worker cohort: a selected, fully successful local SEND API
 * return, the next eligible validated RX CQ publication, and owner dequeue
 * after the repost-generation gate. Attempts count post API calls, not WRs.
 * All three stages share selection and terminal count/cancel/drop, but their
 * atomic snapshots can transiently skew. Pipeline/overlapping posts may be
 * conservatively cancelled. This is local connection correlation, NOT a
 * matched RESP request, DMA, RTT, actual AE arm, or remote clock measurement.
 * ACK-only worker turns and TCP control messages are not RX endpoints. */
int ub_prof_rx_cycle_select(uint32_t every);
ub_prof_token ub_prof_clock_sampled(void);
void ub_prof_rx_cycle_end(ub_prof_token post, ub_prof_token publish);
void ub_prof_rx_cycle_end_at(ub_prof_token post, ub_prof_token publish, ub_prof_token owner);
void ub_prof_rx_cycle_cancel(void);
void ub_prof_rx_cycle_drop(void);
static inline ub_prof_token ub_prof_begin(ub_prof_stage stage) {
    uint32_t every = ub_prof_load_period();
    return every ? ub_prof_begin_sampled(stage, every) : 0;
}
/* Reserve contiguous attempt numbers for an already prepared same-stage batch.
 * Each selected element still gets its own timestamp/token; callers complete
 * or cancel it independently. Attempts count elements, never provider calls.
 * The batch is one atomic reservation; inter-thread attempt order may differ
 * from scalar calls, while the same global selection policy and exact totals are preserved.
 * tokens points to count writable elements; NULL/zero count is a no-op. */
static inline void ub_prof_begin_batch(ub_prof_stage stage, ub_prof_token *tokens, unsigned count) {
    if (!tokens || !count) return;
    uint32_t every = ub_prof_load_period();
    if (every) {
        ub_prof_begin_batch_sampled(stage, every, tokens, count);
    } else {
        for (unsigned i = 0; i < count; i++) tokens[i] = 0;
    }
}
static inline void ub_prof_end(ub_prof_stage stage, ub_prof_token token) {
    if (token) ub_prof_end_sampled(stage, token);
}
static inline void ub_prof_end_bytes(ub_prof_stage stage, ub_prof_token token, uint64_t bytes) {
    if (token) ub_prof_end_bytes_sampled(stage, token, bytes);
}
/* CQ outcome attempts are counted after the call. Its histogram reuses the
 * base sample and timestamp: base and outcome are overlapping views. */
static inline void ub_prof_end_classified(ub_prof_stage stage, ub_prof_stage outcome, ub_prof_token token) {
    if (ub_prof_load_period())
        ub_prof_end_classified_sampled(stage, outcome, token);
}
static inline void ub_prof_cancel(ub_prof_stage stage, ub_prof_token token) {
    if (token) ub_prof_cancel_sampled(stage);
}
#ifdef __cplusplus
}
#endif
#endif
