/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_STATS_H
#define UB_STATS_H
#include <stdint.h>
#include "ub_memory_stats.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Process-lifetime statistics. They survive connection destruction and are not
 * reset by CONFIG RESETSTAT. Each field is an atomic snapshot; cross-field
 * equality is meaningful only after activity has quiesced. Native counters stay
 * zero in mock builds. No field is a physical-link or remote-execution counter.
 * init_tasks_admitted/queued/running are gauges. Admission includes unclaimed
 * results and cancelled quarantine until reclaimed, not adopted live streams.
 * queued/running include worker cleanup of cancelled unclaimed results.
 * progress/control/wake call counters count actual invocations, including
 * failed attempts. They may increase while payload counters remain idle.
 * provider_poll_credit_only_skips counts owner turns that return due credit
 * without a provider poll: real isolated software wake, native notification fd,
 * no pending TX or other work. It counts neither syscalls nor notifications.
 * Stall counters count attempted writes/receive slots encountering that
 * condition, not elapsed time, stalled connections or failures.
 * rx_repost_stalls now excludes accepted asynchronous work (old builds counted
 * it as a stall). rx_repost_async_queued counts accepted slots, ack_checks
 * counts batch checks, ack_slots counts successful slots consumed,
 * ack_wait_slots counts WAIT observations (the same slot may be observed
 * repeatedly), ack_retry_slots counts proven-unposted slots returned by checks.
 * No count is a duration; compare cumulative queued/ACK values only after
 * activity has quiesced. TX completion timeouts count streams failed by the
 * explicitly enabled per-WR CQ deadline. credit_piggyback_tx counts successful
 * post batches (including one WR) that advance the advertised grant, not
 * repeated snapshots/WRs. credit_piggyback_rx counts validated DATA snapshots
 * that advance the peer grant, excluding stale or duplicate snapshots.
 * credit_tcp_fallback counts v2 CREDIT records enqueued on TCP, not send
 * attempts; an already queued record survives a newer DATA advertisement. All
 * three counters stay zero for the default v1 TCP mode. */
#define UB_STREAM_STATS_FIELDS(X)      \
    X(init_tasks_started)              \
    X(init_tasks_completed)            \
    X(init_tasks_cancelled)            \
    X(init_tasks_rejected)             \
    X(init_tasks_admitted)             \
    X(init_tasks_queued)               \
    X(init_tasks_running)              \
    X(connections_started)             \
    X(connections_created)             \
    X(connections_established)         \
    X(connection_init_errors)          \
    X(handshake_errors)                \
    X(stream_errors)                   \
    X(connections_closed)              \
    X(connections_quarantined)         \
    X(connections_reaped)              \
    X(progress_calls)                  \
    X(progress_direct_calls)           \
    X(progress_aggregate_calls)        \
    X(provider_poll_credit_only_skips) \
    X(tx_completion_timeouts)          \
    X(tx_credit_stalls)                \
    X(tx_slot_stalls)                  \
    X(tx_provider_stalls)              \
    X(rx_repost_stalls)                \
    X(rx_repost_async_queued)          \
    X(rx_repost_ack_checks)            \
    X(rx_repost_ack_wait_slots)        \
    X(rx_repost_ack_slots)             \
    X(rx_repost_ack_retry_slots)       \
    X(credit_piggyback_tx)             \
    X(credit_piggyback_rx)             \
    X(credit_tcp_fallback)             \
    X(control_read_calls)              \
    X(control_send_calls)              \
    X(control_mod_calls)               \
    X(wake_read_calls)                 \
    X(wake_write_calls)                \
    X(tx_accepted_bytes)               \
    X(tx_object_source_frames)         \
    X(tx_object_source_bytes)          \
    X(tx_object_copy_bytes)            \
    X(tx_registered_accepted_bytes)    \
    X(tx_buffer_acquires)              \
    X(tx_buffer_releases)              \
    X(tx_buffer_stalls)                \
    X(read_offers_tx)                  \
    X(read_offer_bytes_tx)             \
    X(read_completed_bytes)            \
    X(read_direct_bytes)               \
    X(read_fallback_bytes)             \
    X(read_source_acks)                \
    X(rx_borrowed_bytes)               \
    X(rx_delivered_bytes)              \
    X(tcp_tx_bytes)                    \
    X(tcp_rx_bytes)                    \
    X(control_tx_records)              \
    X(control_rx_records)              \
    X(mock_tx_records)                 \
    X(mock_rx_records)

/* Native create/retire counters count lifecycle attempts; import/bind/post/flush
 * attempts count actual API calls. Posted/completed bytes include the transport
 * frame header (v1 40 bytes; opt-in v2 56 bytes).
 * RX post attempts count API calls (a bounded WR chain is one call); posted_wr
 * counts successfully posted receive slots. RX includes initial preposts.
 * Completion counters are published once per validated CQ batch, including a
 * valid prefix preceding an error; the snapshot remains atomic per field.
 * RX posts include preposted/reposted capacity, not received payload. CQ data
 * counters include only successful records passing provider identity/bounds
 * validation during normal progress; retirement draining is counted separately.
 * Async events count ACKed records, including retirement. Async errors count
 * fatal events during normal progress; ERROR-state retirement events are expected.
 * Library init counters count process initialization API calls. Acquire/release
 * counters count connection references, including failed connection setup.
 * Context refs/active/failed are gauges: registered providers (including
 * quarantine), healthy resident contexts, and failed cached entries (which may
 * lack a context after create failure). Zero-reference healthy contexts remain
 * cached. Context acquires/releases count provider references; reuses exclude
 * the initial acquire. Context creation includes configuration and event worker
 * startup. Pool rejections count capacity exhaustion only. Async queue/context
 * errors count faults, not affected providers; queue errors include expected
 * retirement events, and context errors include event consumer failures. Unknown
 * events have unrecognized types or queue ownership.
 * Completion error categories partition native_completion_errors: status is a
 * non-success CR status, the other categories are adapter validation failures.
 * Arena cache entries/bytes/unusable_bytes/limit_bytes are process gauges.
 * Bytes include idle registered memory, including frozen failed-context cache;
 * they exclude live/quarantined connection arenas and count toward admission.
 * Cache activity is lifecycle work, not an established connection datapath.
 * poll/wait/rearm/notify counters include initialization and retirement calls;
 * poll_empty counts normal zero-result CQ polls, wait_events counts notifications
 * consumed (not CQ records). These measure work, not time or hardware traffic.
 * Directional RX/TX poll calls/empty and notified_rx observations apply only to
 * separate CQs during normal progress, excluding retirement; shared stays zero.
 * Directional calls include failed API attempts; empty requires a zero return.
 * notified_rx_polls counts at most once per progress that successfully consumes
 * a notification, polls RX, and passes all CQ result/completion validation;
 * notified_rx_empty means all its RX polls returned zero. These observations
 * describe notification/CQ correlation, not interrupts or elapsed time.
 * cq_short_polls counts normal poll APIs returning 0 < count < requested.
 * cq_short_followup_nonempty counts immediate same-CQ continuations after a
 * short result that also return positive: evidence that short did not mean
 * empty. Both count API results before CQE validation, excluding retirement;
 * they are not completion, interrupt, delay or failure counters.
 * tx_poll_drained_skips counts separate-TX follow-up polls avoided after all
 * outstanding SENDs were fetched in this owner turn, before CQE validation.
 * The first TX probe stays; RX/shared/retirement are excluded. Not a DMA fence. */
/* native_inline_limit_bytes is parsed process policy, not a device-capability
 * measurement. Inline posted counters include full SEND frames accepted by the
 * provider; slots remain pinned until CQ/retirement even for inline SENDs. */
#define UB_NATIVE_STATS_FIELDS(X)                   \
    X(native_arena_register_attempts)               \
    X(native_arena_register_successes)              \
    X(native_arena_register_errors)                 \
    X(native_arena_unregister_attempts)             \
    X(native_arena_unregister_errors)               \
    X(native_arena_cache_hits)                      \
    X(native_arena_cache_misses)                    \
    X(native_arena_cache_puts)                      \
    X(native_arena_cache_full)                      \
    X(native_arena_cache_entries)                   \
    X(native_arena_cache_bytes)                     \
    X(native_arena_cache_unusable_bytes)            \
    X(native_arena_cache_limit_bytes)               \
    X(native_create_attempts)                       \
    X(native_create_successes)                      \
    X(native_write_connections_created)             \
    X(native_object_source_sge_2_connections)       \
    X(native_object_source_sge_3_connections)       \
    X(native_object_source_sge_4_connections)       \
    X(native_object_source_sge_5_connections)       \
    X(native_object_source_unsupported_connections) \
    X(native_write_posted_wr)                       \
    X(native_write_completed_tx)                    \
    X(native_write_notify_prepost)                  \
    X(native_write_notify_preposted_wr)             \
    X(native_write_notify_released_slots)           \
    X(native_write_notify_release_calls)            \
    X(native_write_completed_rx)                    \
    X(native_create_errors)                         \
    X(native_import_attempts)                       \
    X(native_import_successes)                      \
    X(native_import_errors)                         \
    X(native_bind_attempts)                         \
    X(native_bind_successes)                        \
    X(native_bind_errors)                           \
    X(native_tx_post_attempts)                      \
    X(native_tx_posted_wr)                          \
    X(native_tx_posted_bytes)                       \
    X(native_inline_limit_bytes)                    \
    X(native_tx_inline_posted_wr)                   \
    X(native_tx_inline_posted_bytes)                \
    X(native_tx_post_errors)                        \
    X(native_tx_post_uncertain)                     \
    X(native_rx_post_attempts)                      \
    X(native_rx_posted_wr)                          \
    X(native_rx_post_errors)                        \
    X(native_rx_post_uncertain)                     \
    X(native_tx_completed_wr)                       \
    X(native_tx_completed_bytes)                    \
    X(native_rx_completed_wr)                       \
    X(native_rx_completed_bytes)                    \
    X(native_poll_calls)                            \
    X(native_poll_empty)                            \
    X(native_cq_short_polls)                        \
    X(native_cq_short_followup_nonempty)            \
    X(native_tx_poll_drained_skips)                 \
    X(native_rx_poll_calls)                         \
    X(native_rx_poll_empty)                         \
    X(native_tx_poll_calls)                         \
    X(native_tx_poll_empty)                         \
    X(native_notified_rx_polls)                     \
    X(native_notified_rx_empty)                     \
    X(native_wait_calls)                            \
    X(native_wait_events)                           \
    X(native_rearm_calls)                           \
    X(native_notify_reads)                          \
    X(native_poll_errors)                           \
    X(native_completion_errors)                     \
    X(native_completion_status_errors)              \
    X(native_completion_identity_errors)            \
    X(native_completion_generation_errors)          \
    X(native_completion_peer_errors)                \
    X(native_completion_length_errors)              \
    X(native_completion_duplicate_errors)           \
    X(native_retire_attempts)                       \
    X(native_retire_successes)                      \
    X(native_retire_errors)                         \
    X(native_retire_polled_cqe)                     \
    X(native_flush_attempts)                        \
    X(native_flush_cqe)                             \
    X(native_flush_errors)                          \
    X(native_async_events)                          \
    X(native_async_errors)                          \
    X(native_library_init_attempts)                 \
    X(native_library_init_successes)                \
    X(native_library_init_errors)                   \
    X(native_library_acquires)                      \
    X(native_library_releases)                      \
    X(native_context_create_attempts)               \
    X(native_context_create_successes)              \
    X(native_context_create_errors)                 \
    X(native_context_reuses)                        \
    X(native_context_acquires)                      \
    X(native_context_releases)                      \
    X(native_context_refs)                          \
    X(native_context_active)                        \
    X(native_context_failed)                        \
    X(native_context_pool_rejections)               \
    X(native_async_queue_errors)                    \
    X(native_async_context_errors)                  \
    X(native_async_unknown_events)                  \
    X(native_tx_pool_chunks)                        \
    X(native_tx_pool_chunk_bytes)                   \
    X(native_tx_registered_posted_wr)               \
    X(native_tx_registered_posted_bytes)            \
    X(native_rx_worker_threads)                     \
    X(native_rx_worker_connections)                 \
    X(native_rx_worker_turns)                       \
    X(native_rx_worker_cq_published)                \
    X(native_rx_worker_cq_delivered)                \
    X(native_rx_worker_owner_wakes)                 \
    X(native_rx_worker_command_wakes)               \
    X(native_rx_worker_repost_queued)               \
    X(native_rx_worker_repost_acked)                \
    X(native_rx_worker_queue_full)                  \
    X(native_rx_worker_spin_us)                     \
    X(native_rx_worker_adaptive)                    \
    X(native_rx_worker_adaptive_updates)            \
    X(native_rx_worker_adaptive_budget_us)          \
    X(native_rx_worker_spin_turns)                  \
    X(native_rx_worker_spin_polls)                  \
    X(native_rx_worker_spin_cq)                     \
    X(native_rx_worker_spin_expired)                \
    X(native_rx_worker_spin_usec)                   \
    X(native_rx_worker_spin_clock_reads)            \
    X(native_rx_worker_rearm_deferred)              \
    X(native_rx_worker_rearm_idle)                  \
    X(native_rx_worker_rearm_checks)                \
    X(native_rx_worker_rearm_found)                 \
    X(native_rx_worker_rearm_empty)                 \
    X(native_rx_replace)                            \
    X(native_rx_replace_posted)                     \
    X(native_rx_replace_returned)                   \
    X(native_rx_replace_stalls)                     \
    X(native_rx_replace_retries)                    \
    X(native_rx_worker_errors)                      \
    UB_MEMORY_STATS_FIELDS(X, native_memory_)

#define UB_LOG_STATS_FIELDS(X) X(log_dropped) X(log_errors)
#define UB_STATS_FIELDS(X) UB_STREAM_STATS_FIELDS(X) UB_NATIVE_STATS_FIELDS(X) UB_LOG_STATS_FIELDS(X)
typedef struct ub_stats {
#define UB_STATS_MEMBER(name) uint64_t name;
    UB_STATS_FIELDS(UB_STATS_MEMBER)
#undef UB_STATS_MEMBER
} ub_stats;
#ifdef __cplusplus
}
#endif
#endif
