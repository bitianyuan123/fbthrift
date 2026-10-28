/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_STREAM_ADAPTER_H
#define UB_STREAM_ADAPTER_H

#include "ub_stream.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Advanced adapter transaction entry points. These preserve the existing
 * one-live-PID-per-call fast path; ordinary applications should use stream APIs.
 * The caller must obtain current_pid with getpid() in THIS call, reject its
 * own process and
 * instance mismatch, then pass it immediately. Never retain/cache a PID for
 * these calls, including across fork. The stream still checks its own owner
 * before touching readiness, user buffers, notifications or native resources.
 * Public stream APIs independently obtain a live PID and remain fork-safe. */
/* Owner-only advisory snapshot, no polling/PID check. The adapter must have
 * verified its current owner. Align only a ceiling-truncated window to the
 * negotiated payload; zero/short credit remains zero/short. */
size_t ub_stream_write_batch_hint(const ub_stream *, size_t ceiling);
typedef struct ub_stream_activity {
  uint64_t rx_frames, tx_completions;
} ub_stream_activity;
/* Monotonic validated completion counters, owner-only, no progress or polling.
 * Failure leaves output untouched. Readiness alone does not indicate work. */
int
ub_stream_activity_snapshot_checked_pid(const ub_stream *, pid_t,
                                        ub_stream_activity *);
int ub_stream_progress_ready_checked_pid(ub_stream *, pid_t current_pid, unsigned *ready);
int ub_stream_progress_ready_events_checked_pid(ub_stream *, pid_t current_pid, unsigned events, unsigned *ready);
ssize_t ub_stream_read_ready_checked_pid(ub_stream *, pid_t current_pid, void *data, size_t size, unsigned *ready);
ssize_t ub_stream_read_ready_deferred_checked_pid(ub_stream *, pid_t current_pid, void *data, size_t size, unsigned *ready);
ssize_t ub_stream_writev_ready_checked_pid(ub_stream *, pid_t current_pid, const struct iovec *, int count, unsigned *ready);
ssize_t ub_stream_write_registered_ready_checked_pid(ub_stream *, pid_t current_pid, unsigned buffer, size_t offset, size_t length, unsigned *ready);
/* The span lease does not carry a PID: obtain a new live PID for consume,
 * especially after an application chunk callback that may fork. */
int ub_stream_rx_peek_checked_pid(ub_stream *, pid_t current_pid, ub_rx_span *);
ssize_t ub_stream_rx_consume_checked_pid(ub_stream *, pid_t current_pid, const ub_rx_span *, size_t length, int deferred, unsigned *ready);
/* Returned wire bytes include prefix; only body bytes are copied to data.
 * Requires 0 < prefix < span.length and body > 0. Ownership must be refreshed
 * after allocator callbacks before passing the previously peeked span. */
ssize_t ub_stream_rx_read_prefix_checked_pid(
    ub_stream *, pid_t, const ub_rx_span *, size_t prefix, void *data,
    size_t body, unsigned *ready);
int ub_stream_errno_checked_pid(const ub_stream *, pid_t current_pid);
ssize_t ub_stream_writev_sources_ready_checked_pid(ub_stream *, pid_t, const struct iovec *, const ub_source_ref *, int, unsigned *);

#ifdef __cplusplus
}
#endif
#endif
