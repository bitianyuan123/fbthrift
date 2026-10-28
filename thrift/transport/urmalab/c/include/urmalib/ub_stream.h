/* SPDX-License-Identifier: BSD-3-Clause
 * Copyright (c) 2026 Contributors. */
#ifndef UB_STREAM_H
#define UB_STREAM_H

#include "ub_stats.h"
#include "ub_limits.h"
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/uio.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ub_stream ub_stream;
typedef struct ub_stream_init ub_stream_init;
/* Explicit immutable source contract, separate from ordinary write/writev.
 * Each accepted source fragment retains one owner reference through successful
 * local completion or proven DMA retirement. Retain/release are synchronous
 * bookkeeping hooks: they must not block, fork, run user callbacks or reenter
 * any stream. The first successful pin binds callbacks to the calling thread,
 * which must outlive all source leases and perform their progress/retirement.
 * With live source leases, access on another thread fails with EPERM; future
 * explicit source writes also cannot migrate this binding. An unrelated
 * quarantine reaper defers the connection until its source owner reaps it.
 * Ordinary streams without source leases retain serialized thread handoff. */
typedef struct ub_source_ref {
    void *object;
    void (*retain)(void *);
    void (*release)(void *);
} ub_source_ref;
ssize_t ub_stream_writev_sources_ready(ub_stream *, const struct iovec *, const ub_source_ref *, int count, unsigned *ready);


enum { UB_TP_RTP = 0,
       UB_TP_CTP = 1 };
enum { UB_BOND_NONE = 0,
       UB_BOND_STANDALONE_IODIE = 1,
       UB_BOND_STANDALONE_PORT = 2 };

enum { UB_CREDIT_ENV = 0,
       UB_CREDIT_TCP = 1,
       UB_CREDIT_PIGGYBACK = 2 };
enum { UB_DATA_ENV = 0,
       UB_DATA_SEND = 1,
       UB_DATA_WRITE = 2 };
/* Configured RTP payload default, not a negotiated peer capacity. */
#define UB_DEFAULT_FRAME 16384u

typedef struct ub_config {
    const char *device; /* Required by the native provider. */
    unsigned eid_index;
    unsigned tp_type;             /* UB_TP_RTP (default) or UB_TP_CTP. */
    unsigned bonding;             /* Explicit local topology; default UB_BOND_NONE. */
    unsigned frame_size;          /* v1 capacity; 0 selects RTP 16384 / CTP 4056.
                                    v2 effective payload subtracts 16; arena unchanged. */
    unsigned slots;               /* RX and TX slots, default 8. */
    unsigned handshake_ms;        /* Default 5000. */
    unsigned drain_ms;            /* FIN drain deadline, default 1000. */
    unsigned retire_ms;           /* Independent DMA retirement deadline, default 1000. */
    unsigned tx_timeout_ms;       /* Accepted SEND waiting for local CQ; 0 disables.
                                    Does not time idle, credit-only or application waits. */
    unsigned tx_post_batch;       /* 0 reads KV_URMA_TX_POST_BATCH at connection creation;
                                    unset defaults to 1. Explicit range: 1..32. */
    unsigned credit_mode;         /* UB_CREDIT_ENV reads KV_URMA_CREDIT_MODE at creation;
                                    unset means TCP. Piggyback requires v2 at both ends. */
    unsigned rx_post_batch;       /* 0 reads KV_URMA_RX_POST_BATCH at creation; default 1.
                                    1..32; only fully consumed RX slots are batched. */
    unsigned data_mode;           /* ENV reads KV_URMA_DATA_MODE; unset retains SEND. */
    unsigned write_payload_bytes; /* WRITE frame capacity, 4096..2097152; default
                                     65536. Piggyback subtracts 16, as with SEND. */
} ub_config;

/* Negotiated payload is zero until HELLO; mode/version/header are fixed at
 * creation. Frame capacity remains frame_size + 40, including in v2. */
typedef struct ub_protocol_info {
    unsigned credit_mode;
    unsigned wire_version;
    unsigned header_size;
    unsigned payload_size;
    unsigned rx_post_batch; /* Effective local policy; independent of peer. */
    unsigned data_mode;
} ub_protocol_info;
/* Owner-checked cold-path snapshot; failure leaves the destination untouched. */
int ub_stream_get_protocol(const ub_stream *stream, ub_protocol_info *info);
/* Separate cold snapshot preserves the existing protocol-info ABI. This local
 * WRITE split policy never changes target stride, HELLO or remote grants. */
typedef struct ub_write_post_info {
    unsigned data_mode, requested_bytes, effective_payload_bytes, negotiated_payload_bytes;
} ub_write_post_info;
int ub_stream_get_write_post(const ub_stream *, ub_write_post_info *);


enum {
    UB_READY_CONNECTED = 1,
    UB_READY_READ = 2,
    UB_READY_WRITE = 4,
    UB_READY_EOF = 8,
    UB_READY_ERROR = 16,
    /* Advisory after a direct source view: refresh changed watch interests. */
    UB_READY_EVENT_SOURCES_CHANGED = 32
};

void ub_config_default(ub_config *config);
/* fd is an already connected TCP control socket. Takes ownership on success,
 * leaves fd owned by caller on failure. Initialization never waits for peer.
 * server_side selects handshake role. Error text is always NUL terminated. */
ub_stream *ub_stream_create(int fd, int server_side, const ub_config *config, char *error, size_t error_size);
/* Production initialization runs on one process-wide worker with at most 64
 * admitted tasks (including cancelled DMA resources until safely reclaimed).
 * start copies config/device and takes fd ownership only on success. Creation
 * never waits for the peer. The caller enforces its connection deadline.
 * The notification fd is stable until cancel; poll it for readability only.
 * poll returns 0 pending, 1 transferring a stream, or -1 with errno/error.
 * A terminal poll still requires cancel to release the task handle. abort
 * cancels but preserves the handle for polling cleanup completion; cancel
 * aborts and releases it immediately. Neither waits for provider calls. After
 * either cancellation, a late successful initialization is safely retired and
 * can never be returned. Remove fd watches before cancel. Fork children must
 * not use inherited tasks or start new ones after this worker has started. */
ub_stream_init *ub_stream_create_start(int fd, int server_side, const ub_config *config, char *error, size_t error_size);
int ub_stream_create_fd(const ub_stream_init *task);
int ub_stream_create_poll(ub_stream_init *task, ub_stream **stream, char *error, size_t error_size);
void ub_stream_create_abort(ub_stream_init *task);
void ub_stream_create_cancel(ub_stream_init *task);
/* Pollable aggregate event fd; notifications only, never a data socket.
 * Owner must also invoke progress periodically (<=10ms) for deadlines. */
int ub_stream_event_fd(const ub_stream *stream);
/* Optional direct integration into the owner's level-triggered event loop.
 * Descriptors remain stream-owned. Remove all watches before begin_close,
 * destroy or event-fd handoff; never close these descriptors. Refresh this
 * bounded view after progress/read/write because control interests can change.
 * Event values are opaque: OR read_events/write_events for observed readiness
 * (including hangup/error as readable). No callbacks or concurrent mutations.
 * A failed/closing/retiring stream has no external sources. The aggregate fd
 * remains available for compatibility and detached close maintenance.
 * A successful query acknowledges UB_READY_EVENT_SOURCES_CHANGED; the bit
 * remains set across readiness snapshots until refreshed. Initial registration
 * requires a query; stable sources need no further query or ownership syscall.
 * Returns count or -1; insufficient capacity leaves output untouched. */
#define UB_STREAM_MAX_EVENT_SOURCES 6u
enum { UB_EVENT_SOURCE_READ = 1,
       UB_EVENT_SOURCE_WRITE = 2 };
typedef struct ub_event_source {
    int fd;
    unsigned interests;
    unsigned read_events;
    unsigned write_events;
} ub_event_source;
int ub_stream_event_sources(ub_stream *stream, ub_event_source *sources, unsigned capacity);
/* Same bounded progress and ownership/error contract as progress_ready, using
 * events already observed by the outer loop, without polling aggregate epoll.
 * Zero events still services queued work, CQ records and periodic deadlines.
 * It must run periodically (<=10ms), even without a descriptor notification. */
int ub_stream_progress_ready_events(ub_stream *stream, unsigned events, unsigned *ready);

/* Initialization-only handoff to an empty caller-owned epoll instance. The
 * owner must exclusively manage its watches and must not have registered the
 * stream's original event fd elsewhere. The target integer/open file stays
 * unchanged; the stream retains a CLOEXEC duplicate and owns all subscriptions
 * until retirement. No other watches may be added while the stream uses it.
 * On failure, original stream subscriptions and target contents are unchanged.
 * On success, the old stream event fd is closed; query event_fd again if needed.
 * No concurrent progress, handoff or close is allowed. */
int ub_stream_adopt_event_fd(ub_stream *stream, int epfd);
int ub_stream_control_fd(const ub_stream *stream);
/* Nonblocking, bounded transport progress. No user I/O callbacks; settled
 * immutable sources may invoke their leaf release bookkeeping hook. */
int ub_stream_progress(ub_stream *stream);
/* Same progress, with a readiness snapshot from that call. No callbacks or
 * intervening stream mutation may occur before using it. ready may be NULL;
 * an ownership failure returns -1 with errno=ECHILD without touching ready.
 * Other failures return -1 and publish UB_READY_ERROR when ready is non-NULL. */
int ub_stream_progress_ready(ub_stream *stream, unsigned *ready);
unsigned ub_stream_ready(const ub_stream *stream);
/* Pure owner-only advisory capacity for one nonblocking write: negotiated
 * payload, free TX slots, existing peer credit and the per-call WR budget.
 * Zero means no currently usable capacity; pending/error/closing also return
 * zero. No process validation, progress, allocation or buffer access occurs.
 * This does not reserve capacity or promise acceptance: actual I/O still
 * checks ownership and may accept a shorter prefix or fail. A zero hint needs
 * ordinary progress and error handling, never a busy loop or indefinite wait. */
size_t ub_stream_write_budget_hint(const ub_stream *stream);
/* Optional single-owner, non-nestable read turn. begin succeeds only for a
 * healthy established stream. Across native reads, full RX post batches still
 * submit immediately; a partial batch retains consumed slot indices only.
 * The owner MUST call end before leaving its bounded event-loop dispatch,
 * including when a reader pauses, changes handlers, or exhausts its budget.
 * end flushes the tail, preserves retry/error wakes, and optionally publishes
 * readiness. A close cancels the turn instead of posting to a retiring device.
 * Do not suspend/block or transfer ownership while a turn is open. Ordinary
 * callers which never begin a turn and mock reads retain per-read flushing.
 * Ownership failure leaves both stream state and ready untouched. */
/* Transient owner-only RX view. Peek does not consume, allocate, register or
 * progress. The pointer is read-only and valid only until the next consuming
 * read/consume, failure/close/destroy. Never retain it across callbacks or give
 * it to another thread. consume validates the sequence and current head; its
 * accepted prefix returns credit only through the normal successful repost
 * path. A caller using deferred=1 must keep its own buffered-RX continuation.
 * Peek: 1=data, 0=EOF, -1=error/EAGAIN; failure leaves span untouched. */
typedef struct ub_rx_span {
    const void *data;
    size_t length;
    uint64_t sequence, stream_id;
} ub_rx_span;
int ub_stream_rx_peek(ub_stream *, ub_rx_span *);
ssize_t ub_stream_rx_consume(ub_stream *, const ub_rx_span *, size_t length, int deferred, unsigned *ready);
int ub_stream_read_turn_begin(ub_stream *stream);
int ub_stream_read_turn_end(ub_stream *stream, unsigned *ready);
ssize_t ub_stream_read(ub_stream *stream, void *data, size_t size);
/* IO plus a post-mutation snapshot under the same single ownership check.
 * Fork rejection precedes accessing data/iov/ready and leaves ready untouched.
 * Other errors, including invalid input, still publish current readiness. */
ssize_t ub_stream_read_ready(ub_stream *stream, void *data, size_t size, unsigned *ready);
/* Explicit owner-scheduled reads: ready is mandatory. The owner must queue
 * another bounded read while UB_READY_READ remains set, without depending on
 * an eventfd wake for buffered RX. Only native residual-RX wakes are omitted;
 * due credit, retry, control, FIN and error notifications are retained.
 * Credit coalescing and flush conditions remain unchanged, including when
 * reads are temporarily paused.
 * Mock and the ordinary read APIs retain their existing wake semantics. */
ssize_t ub_stream_read_ready_deferred(ub_stream *stream, void *data, size_t size, unsigned *ready);
ssize_t ub_stream_writev_ready(ub_stream *stream, const struct iovec *iov, int count, unsigned *ready);
ssize_t ub_stream_write(ub_stream *stream, const void *data, size_t size);
ssize_t ub_stream_writev(ub_stream *stream, const struct iovec *iov, int count);
/* Explicit owner-only registered TX pool. The pool is prepared at connection
 * creation, never by these calls. Disabled pool: ENOTSUP; exhausted: EAGAIN.
 * acquire returns a process-unique nonzero handle and a writable region. A
 * successful registered write pins its accepted prefix through local CQ (or
 * safe retirement); do not mutate ANY byte of that buffer while busy is 1.
 * The unaccepted suffix remains caller-owned. The handle stays leased until
 * release, which is allowed after errors/close and never drops DMA references.
 * After release the pointer must not be used, even if DMA still holds it.
 * Error/closing ends write access; release is cleanup-only then. Destruction
 * invalidates handles. No cross-thread
 * use, progress, allocation, registration or implicit fallback occurs here.
 * Failure leaves acquire outputs unchanged. Reacquisition changes the handle. */
int ub_stream_tx_buffer_acquire(ub_stream *, size_t minimum, unsigned *buffer, void **data, size_t *capacity);
int ub_stream_tx_buffer_release(ub_stream *, unsigned buffer);
int ub_stream_tx_buffer_busy(const ub_stream *, unsigned buffer);
ssize_t ub_stream_write_registered_ready(ub_stream *, unsigned buffer, size_t offset, size_t length, unsigned *ready);
size_t ub_stream_pending_output(const ub_stream *stream);
size_t ub_stream_memory_usage(const ub_stream *stream);
const char *ub_stream_error(const ub_stream *stream);
int ub_stream_errno(const ub_stream *stream);
/* Detach application then progress until close_complete. graceful preserves
 * accepted bytes; abort still must retire outstanding DMA safely. */
void ub_stream_begin_close(ub_stream *stream, int graceful);
/* True after retirement succeeds/fails or its independent deadline expires.
 * Call progress periodically to move from FIN drain into retirement. */
int ub_stream_close_complete(const ub_stream *stream);
/* Safe reclamation, or quarantine if provider cannot prove DMA retirement.
 * An owner-valid call consumes the stream on both 0 and -1/EBUSY: never access
 * it or call destroy again. ECHILD (fork child) and EPERM (wrong source-owner
 * thread) reject the call without taking ownership; the original owner must
 * finish cleanup. NULL is a successful no-op. */
int ub_stream_destroy(ub_stream *stream);
/* Same ownership transfer as destroy. Copies a bounded diagnostic before
 * quarantining an owner-valid stream, or reports ECHILD/EPERM without consuming
 * it. Use the return code and errno to distinguish these ownership outcomes. */
int ub_stream_destroy_ex(ub_stream *stream, char *error, size_t error_size);
const char *ub_stream_provider_name(void);
/* Effective provider selection, not a reread of mutable environment. */
const char *ub_stream_completion_mode(void);
/* Effective RX completion ownership, without exposing provider handles. */
const char *ub_stream_rx_cq_mode(void);
const char *ub_stream_wr_place_order(void);
unsigned ub_stream_rx_replace(void);
unsigned ub_stream_rx_worker_adaptive(void);
unsigned ub_stream_rx_worker_spin_us(void);
unsigned ub_stream_write_notify_prepost(void);
size_t ub_stream_quarantine_bytes(void);
/* Nonblocking, at most budget quarantined objects checked per call. Returns
 * reclaimed object count. Only proven-safe retirement can release memory.
 * Servers call periodically; SDK users may call between operations. A stream
 * retaining object-source leases is only reclaimed on its source owner thread;
 * other entries continue to be checked within this same budget. */
size_t ub_stream_reap_quarantine(unsigned budget);
/* Safe process-wide snapshot, including counters from retired connections. */
void ub_stream_get_stats(ub_stats *stats);

/* Opt-in registered READ source. Bytes remain immutable until busy()==0;
 * local descriptor completion alone never returns the source lease. */
int ub_stream_read_offer_supported(const ub_stream *);
ssize_t ub_stream_write_read_offer(ub_stream *, unsigned buffer, size_t offset, size_t length, unsigned *ready);
/* Explicit asynchronous destination contract. On EAGAIN with pending()!=0,
 * the destination is DMA-owned and must not move or be inspected. Disposal
 * may drop allocator ownership, but the transport keeps its pin until DMA is
 * completed or proven safely retired. */
int ub_stream_read_registered_pending(const ub_stream *, void **data, size_t *length);
ssize_t ub_stream_read_registered(ub_stream *, void *data, size_t length, unsigned *ready);
/* Inline prefix and READ descriptor share one small data WR. length is the
 * remote body; a positive return counts prefix_length + length stream bytes. */
ssize_t ub_stream_write_read_offer_prefixed(ub_stream *, unsigned buffer, size_t offset, size_t prefix_length, size_t length, unsigned *ready);
#ifdef __cplusplus
}
#endif
#endif
