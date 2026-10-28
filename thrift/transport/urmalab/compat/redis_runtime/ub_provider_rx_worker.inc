/* SPDX-License-Identifier: BSD-3-Clause
 * Private native implementation: one process RX owner, bounded SPSC handoffs.
 * Payload stays in the registered arena until stream consumption and repost. */
#define UB_RX_WORKER_CONNECTIONS 1024u
#define UB_RX_RING (UB_MAX_SLOTS + 1u)
#include "ub_poll_policy.h"
/* Direct empty CQ turns are worker-local until a bounded/safe boundary.
 * Snapshot visibility can lag by at most 15 completed direct turns; each
 * physical CQ call still performs its original PROF and failure checks.
 * Normal event turns (including worker budget 0) publish immediately. */
#define UB_RX_STATS_TURNS 16u
struct rx_deferred_statistics {
    struct ub_rx_poll_observation polls;
    unsigned turns;
};
static _Thread_local struct rx_deferred_statistics rx_deferred_stats;
static void rx_direct_stats_add(const struct ub_rx_poll_observation *polls) {
#define RX_STATS_ADD(field) rx_deferred_stats.polls.field += polls->field
    RX_STATS_ADD(calls);
    RX_STATS_ADD(completions);
    RX_STATS_ADD(short_polls);
    RX_STATS_ADD(short_followup_nonempty);
    RX_STATS_ADD(tx_fetched);
    RX_STATS_ADD(tx_drained_skips);
    RX_STATS_ADD(poll_calls);
    RX_STATS_ADD(rx_poll_calls);
    RX_STATS_ADD(tx_poll_calls);
    RX_STATS_ADD(poll_empty);
    RX_STATS_ADD(rx_poll_empty);
    RX_STATS_ADD(tx_poll_empty);
#undef RX_STATS_ADD
}
static void rx_direct_stats_flush(void) {
    if (!rx_deferred_stats.turns)
        return;
    STAT_ADD(native_rx_worker_turns, rx_deferred_stats.turns);
    publish_poll_observation(&rx_deferred_stats.polls);
    memset(&rx_deferred_stats, 0, sizeof(rx_deferred_stats));
}
enum rx_repost_state {
    RX_SLOT_IDLE,
    RX_SLOT_QUEUED,
    RX_SLOT_ACK,
    RX_SLOT_POSTED,
    RX_SLOT_RETRY,
    RX_SLOT_FREE,
    RX_SLOT_RETURNED,
    RX_SLOT_NOTIFY_READY
};
struct rx_cycle_span {
    ub_prof_token post, publish;
};
struct rx_cycle_poll {
    uint64_t sequence, marker;
    int enabled;
};
#define RX_CYCLE_BUSY UINT64_C(1)
struct ub_rx_executor {
    ub_completion cq[UB_RX_RING];
    ub_prof_token cq_prof[UB_RX_RING], repost_prof[UB_MAX_SLOTS];
    struct rx_cycle_span cq_cycle[UB_RX_RING];
    _Atomic uint64_t cycle_marker, cycle_sequence;
    unsigned commands[UB_RX_RING];
    atomic_uint cq_head, cq_tail, command_head, command_tail;
    atomic_uchar repost[UB_MAX_SLOTS];
    atomic_int attached, fault, owner_pending, command_pending;
    atomic_int cq_space_waiting, replace_space_waiting;
    /* Worker-only free stacks; the owner returns consumed leases via commands.
     * Lease IDs stay within slots even when one hardware RQ slot completes
     * again before its previous payload is consumed. */
    unsigned free_buffers[UB_MAX_SLOTS], free_leases[UB_MAX_SLOTS];
    unsigned free_buffer_head, free_buffer_count, free_lease_count;
    unsigned lease_hw[UB_MAX_SLOTS];
    unsigned char lease_replaced[UB_MAX_SLOTS];
    atomic_int repost_notify;
    int owner_fd, command_fd;
    /* Worker-only: an ACKed channel stays unarmed during bounded direct CQ
     * polling. Before releasing the active pin, arm then recheck the CQ. */
    unsigned rearm_pending;
    ub_poll_policy poll_policy;
    unsigned registry_slot;
    atomic_uint stopping;
    uint64_t registry_generation;
    char error[256];
};
/* The owner is the sole post caller. Profiling is process-once; disabled
 * callers skip these helpers, including every new clock and marker atomic.
 * Sequence is odd before changing a pending marker and even after API return.
 * It is an identity guard: equal CLOCK_MONOTONIC values are not unique IDs. */
static int rx_cycle_post_begin(ub_provider *p, uint32_t every) {
    struct ub_rx_executor *r = p->rx_exec;
    atomic_fetch_add_explicit(&r->cycle_sequence, 1, memory_order_acq_rel);
    uint64_t old = atomic_exchange_explicit(&r->cycle_marker, RX_CYCLE_BUSY, memory_order_acq_rel);
    if (old > RX_CYCLE_BUSY) ub_prof_rx_cycle_cancel();
    return ub_prof_rx_cycle_select(every);
}
static void rx_cycle_post_end(ub_provider *p, int selected, int success, uint64_t timestamp) {
    /* Take t0 immediately after a fully successful API return, before the
     * existing completion ownership bookkeeping. Unknown acceptance is never
     * called a success, even if the provider may have accepted a prefix. */
    struct ub_rx_executor *r = p->rx_exec;
    uint64_t expected = RX_CYCLE_BUSY;
    if (selected && success && timestamp > RX_CYCLE_BUSY) {
        if (!atomic_compare_exchange_strong_explicit(&r->cycle_marker, &expected, timestamp, memory_order_acq_rel,
                                                     memory_order_acquire))
            ub_prof_rx_cycle_cancel(); /* Valid RX already observed during post. */
    } else {
        atomic_compare_exchange_strong_explicit(&r->cycle_marker, &expected, 0, memory_order_acq_rel,
                                                memory_order_acquire);
        if (selected) {
            if (success)
                ub_prof_rx_cycle_drop();
            else
                ub_prof_rx_cycle_cancel();
        }
    }
    atomic_fetch_add_explicit(&r->cycle_sequence, 1, memory_order_release);
}
static struct rx_cycle_poll rx_cycle_poll_begin(struct ub_rx_executor *r) {
    struct rx_cycle_poll poll = {0};
    if (!atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed)) return poll;
    poll.enabled = 1;
    poll.sequence = atomic_load_explicit(&r->cycle_sequence, memory_order_acquire);
    poll.marker = atomic_load_explicit(&r->cycle_marker, memory_order_acquire);
    return poll;
}
static struct rx_cycle_span rx_cycle_publish(struct ub_rx_executor *r, struct rx_cycle_poll poll) {
    struct rx_cycle_span span = {0};
    if (!poll.enabled) return span;
    uint64_t sequence = atomic_load_explicit(&r->cycle_sequence, memory_order_acquire);
    if ((poll.sequence & 1) || sequence != poll.sequence) {
        /* A post overlapped this CQ poll. Do not associate a newly installed
         * timestamp with an RX already taken from the CQ. Claim/cancel a
         * timestamp, or clear BUSY so its owner cancels on failed publication.
         * A post beginning after this exchange can arm its next RX normally. */
        uint64_t old = atomic_exchange_explicit(&r->cycle_marker, 0, memory_order_acq_rel);
        if (old > RX_CYCLE_BUSY) ub_prof_rx_cycle_cancel();
        return span;
    }
    if (poll.marker <= RX_CYCLE_BUSY) return span;
    /* t1 is immediately before the SPSC publication, after native CQ identity,
     * generation, peer and length checks. It is not hardware arrival time or
     * stream/RESP validation. ACK commands and TCP FIN/credit never enter here.
     */
    uint64_t timestamp = ub_prof_clock_sampled();
    uint64_t expected = poll.marker;
    if (!atomic_compare_exchange_strong_explicit(&r->cycle_marker, &expected, 0, memory_order_acq_rel,
                                                 memory_order_acquire))
        return span;
    if (atomic_load_explicit(&r->cycle_sequence, memory_order_acquire) != poll.sequence) {
        ub_prof_rx_cycle_cancel();
    } else if (!timestamp || timestamp < poll.marker) {
        ub_prof_rx_cycle_drop();
    } else {
        span.post = poll.marker;
        span.publish = timestamp;
    }
    return span;
}
struct rx_registry_entry {
    ub_provider *provider;
    uint64_t generation;
    int processing;
};
static struct {
    pthread_mutex_t lock;
    struct rx_registry_entry entries[UB_RX_WORKER_CONNECTIONS];
    pthread_t thread;
    int epfd, started;
    atomic_int failed;
    uint64_t generation;
} rx_registry = {.lock = PTHREAD_MUTEX_INITIALIZER, .epfd = -1};
static unsigned rx_next(unsigned value) { return (value + 1) % UB_RX_RING; }
static unsigned rx_used(unsigned head, unsigned tail) {
    return (tail + UB_RX_RING - head) % UB_RX_RING;
}
static int rx_event_write(int fd, atomic_int *pending, int command) {
    if (atomic_exchange_explicit(pending, 1, memory_order_acq_rel))
        return 0;
    uint64_t one = 1;
    ssize_t n;
    do {
        n = write(fd, &one, sizeof(one));
    } while (n < 0 && errno == EINTR);
    if (n != sizeof(one) && !(n < 0 && errno == EAGAIN)) {
        atomic_store_explicit(pending, 0, memory_order_release);
        if (n >= 0)
            errno = EIO;
        return -1;
    }
    if (command)
        STAT_INC(native_rx_worker_command_wakes);
    else
        STAT_INC(native_rx_worker_owner_wakes);
    return 0;
}
static int rx_event_drain(int fd) {
    uint64_t value;
    ssize_t n;
    do {
        n = read(fd, &value, sizeof(value));
    } while (n < 0 && errno == EINTR);
    if (n == sizeof(value) || (n < 0 && errno == EAGAIN))
        return 0;
    if (n >= 0)
        errno = EIO;
    return -1;
}
static int rx_event_read(int fd, atomic_int *pending) {
    /* Drain before disarming, then acquire queue tails. A producer before
     * disarm is observed in this turn; one after it writes a future wake.
     * Reversing these operations can consume a new write while leaving the
     * coalescing bit set, suppressing all later notifications. */
    int result = rx_event_drain(fd);
    (void)atomic_exchange_explicit(pending, 0, memory_order_acq_rel);
    return result;
}
static void rx_owner_wake(ub_provider *p) {
    if (rx_event_write(p->rx_exec->owner_fd, &p->rx_exec->owner_pending, 0))
        rx_executor_fail(p, "RX owner notification write failed", errno);
}
static void rx_executor_repost_notify(ub_provider *p, int enabled) {
    /* Early notification repost has no owner/worker ACK transaction. */
    if (p->write_notify_prepost)
        return;
    struct ub_rx_executor *r = p->rx_exec;
    enabled = !!enabled;
    int old = atomic_exchange_explicit(&r->repost_notify, enabled,
                                       memory_order_acq_rel);
    if (!enabled || old || r->stopping || p->retire_started)
        return;
    /* The worker publishes ACK, then does an RMW on this same level. If its
     * RMW wins, this acquire observes that publication in the recheck. If our
     * RMW wins, the worker observes interest and writes a future wake. Plain
     * stores/loads on separate atomics would allow both sides to miss it. */
    for (unsigned i = 0; i < p->slots; i++) {
        unsigned state = atomic_load_explicit(&r->repost[i], memory_order_acquire);
        if (state == RX_SLOT_ACK || state == RX_SLOT_RETRY) {
            rx_owner_wake(p);
            break;
        }
    }
}
static void rx_repost_complete_notify(ub_provider *p, int retry) {
    /* Keep interest armed until the owner changes its receive window/lifecycle
     * policy. A single wake may cover only one of several command batches. */
    int requested = atomic_fetch_or_explicit(&p->rx_exec->repost_notify, 0,
                                             memory_order_acq_rel);
    if (retry || requested)
        rx_owner_wake(p);
}
static void rx_command_wake(ub_provider *p) {
    if (rx_event_write(p->rx_exec->command_fd, &p->rx_exec->command_pending, 1))
        rx_executor_fail(p, "RX worker command write failed", errno);
}
static int rx_executor_owner_fd(ub_provider *p) { return p->rx_exec->owner_fd; }
static int rx_executor_attached(ub_provider *p) {
    return p->rx_exec &&
           atomic_load_explicit(&p->rx_exec->attached, memory_order_acquire);
}
static int rx_executor_fail(ub_provider *p, const char *text, int code) {
    struct ub_rx_executor *r = p->rx_exec;
    int expected = 0;
    if (atomic_compare_exchange_strong_explicit(&r->fault, &expected, -1,
                                                memory_order_acq_rel,
                                                memory_order_acquire)) {
        /* The winner owns error text. -1 prevents a reader from accessing it
         * before publication; eventfd faults may originate on either owner. */
        snprintf(r->error, sizeof(r->error), "%s", text);
        atomic_store_explicit(&r->fault, code ? code : EIO, memory_order_release);
        STAT_INC(native_rx_worker_errors);
        if (rx_event_write(r->owner_fd, &r->owner_pending, 0))
            signal_worker(p);
    }
    errno = code ? code : EIO;
    return -1;
}
static int rx_executor_error(ub_provider *p) {
    if (!p->rx_exec)
        return 0;
    int code = atomic_load_explicit(&p->rx_exec->fault, memory_order_acquire);
    if (!code)
        return 0;
    snprintf(p->error, sizeof(p->error), "%s",
             code < 0 ? "RX worker fault publication pending"
                      : p->rx_exec->error);
    errno = code < 0 ? EIO : code;
    return -1;
}
static int rx_executor_prepare(ub_provider *p) {
    struct ub_rx_executor *r = calloc(1, sizeof(*r));
    if (!r)
        return set_error(p, "RX owner queues", ENOMEM);
    p->rx_exec = r;
    r->owner_fd = r->command_fd = -1;
    r->owner_fd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    r->command_fd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    if (r->owner_fd < 0 || r->command_fd < 0)
        return set_error(p, "RX owner eventfd", errno);
    atomic_init(&r->stopping, 0);
    atomic_init(&r->cq_space_waiting, 0);
    atomic_init(&r->replace_space_waiting, 0);
    atomic_init(&r->repost_notify, 1);
    atomic_init(&r->cycle_marker, 0);
    atomic_init(&r->cycle_sequence, 0);
    for (unsigned i = 0; i < p->slots; i++) {
        atomic_init(&r->repost[i], p->rx_replace ? RX_SLOT_FREE : RX_SLOT_POSTED);
        r->free_buffers[i] = p->slots + i;
        r->free_leases[i] = p->slots - 1 - i;
    }
    if (p->rx_replace)
        r->free_buffer_count = r->free_lease_count = p->slots;
    return 0;
}
static size_t rx_executor_memory(ub_provider *p) {
    /* Conservatively charge the shared process stack and registry to each
     * user of this mode; admission uses the matching documented upper bound. */
    return p->rx_exec
               ? sizeof(*p->rx_exec) + sizeof(rx_registry) + UB_CONTROL_STACK_SIZE
               : 0;
}
static void rx_executor_cancel_prof(ub_provider *p) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!r)
        return;
    /* Only after detach quiescence: no worker may still publish a token. */
    if (atomic_exchange_explicit(&r->cycle_marker, 0, memory_order_relaxed) > RX_CYCLE_BUSY) ub_prof_rx_cycle_cancel();
    for (unsigned i = 0; i < UB_RX_RING; i++) {
        ub_prof_cancel(UB_PROF_NATIVE_RX_HANDOFF, r->cq_prof[i]);
        r->cq_prof[i] = 0;
        if (r->cq_cycle[i].post) ub_prof_rx_cycle_cancel();
        r->cq_cycle[i] = (struct rx_cycle_span){0};
    }
    for (unsigned i = 0; i < p->slots; i++) {
        ub_prof_cancel(UB_PROF_NATIVE_RX_REPOST_HANDOFF, r->repost_prof[i]);
        r->repost_prof[i] = 0;
    }
}
static void rx_executor_free(ub_provider *p) {
    if (!p->rx_exec)
        return;
    rx_executor_cancel_prof(p);
    if (p->rx_exec->owner_fd >= 0)
        close(p->rx_exec->owner_fd);
    if (p->rx_exec->command_fd >= 0)
        close(p->rx_exec->command_fd);
    free(p->rx_exec);
    p->rx_exec = NULL;
}
/* Caller has verified that each lease was consumed and its replacement RQ
 * post succeeded. Publication returns ownership, never protocol credit itself.
 * Queue capacity is bounded by live leases, independently of hardware slots. */
static int rx_replace_return(ub_provider *p, const unsigned *slots, unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    unsigned head = atomic_load_explicit(&r->command_head, memory_order_acquire);
    unsigned tail = atomic_load_explicit(&r->command_tail, memory_order_relaxed);
    if (count > UB_MAX_SLOTS - rx_used(head, tail))
        return rx_executor_fail(p, "RX replacement return queue overflow", EOVERFLOW);
    for (unsigned j = 0; j < count; j++) {
        unsigned lease = slots[j];
        ub_prof_end(UB_PROF_NATIVE_RX_REPOST_HANDOFF, r->repost_prof[lease]);
        r->repost_prof[lease] = 0;
        atomic_store_explicit(&r->repost[lease], RX_SLOT_RETURNED, memory_order_release);
        r->commands[tail] = lease;
        tail = rx_next(tail);
    }
    atomic_store_explicit(&r->command_tail, tail, memory_order_release);
    STAT_ADD(native_rx_worker_repost_acked, count);
    /* Only an exhausted pool needs a return wake. Otherwise the next CQ turn
     * drains these returns first. RMW pairs with the worker's arm/recheck. */
    if (atomic_exchange_explicit(&r->replace_space_waiting, 0, memory_order_acq_rel))
        rx_command_wake(p);
    return 0;
}
static int rx_replace_repost(ub_provider *p, const unsigned *slots, unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    unsigned char seen[UB_MAX_SLOTS] = {0};
    unsigned states[UB_RECV_BATCH_MAX], ready = 0, fresh = 0;
    for (unsigned j = 0; j < count; j++) {
        unsigned lease = slots[j];
        if (lease >= p->slots || seen[lease]) {
            errno = EINVAL;
            return -1;
        }
        seen[lease] = 1;
        unsigned state = states[j] = atomic_load_explicit(&r->repost[lease], memory_order_acquire);
        if (state != RX_SLOT_IDLE && state != RX_SLOT_ACK && state != RX_SLOT_QUEUED && state != RX_SLOT_RETRY) {
            errno = EINVAL;
            return -1;
        }
        ready += state == RX_SLOT_ACK || (state == RX_SLOT_IDLE && r->lease_replaced[lease]);
        fresh += state == RX_SLOT_RETRY || (state == RX_SLOT_IDLE && !r->lease_replaced[lease]);
    }
    if (ready == count) {
        for (unsigned j = 0; j < count; j++)
            if (states[j] == RX_SLOT_IDLE)
                r->repost_prof[slots[j]] = ub_prof_begin(UB_PROF_NATIVE_RX_REPOST_HANDOFF);
        return rx_replace_return(p, slots, count);
    }
    unsigned head = atomic_load_explicit(&r->command_head, memory_order_acquire);
    unsigned tail = atomic_load_explicit(&r->command_tail, memory_order_relaxed);
    if (fresh > UB_MAX_SLOTS - rx_used(head, tail)) {
        errno = EAGAIN;
        return -1;
    }
    /* Keep the complete owner batch pending until all ACKs are known. Returning
     * an already-replaced subset here could let its lease be reused before the
     * stream records the remaining pending batch. */
    for (unsigned j = 0; j < count; j++) {
        unsigned lease = slots[j], state = states[j];
        if (state != RX_SLOT_IDLE && state != RX_SLOT_RETRY)
            continue;
        if (state == RX_SLOT_IDLE)
            r->repost_prof[lease] = ub_prof_begin(UB_PROF_NATIVE_RX_REPOST_HANDOFF);
        if (r->lease_replaced[lease]) {
            atomic_store_explicit(&r->repost[lease], RX_SLOT_ACK, memory_order_release);
            continue;
        }
        atomic_store_explicit(&r->repost[lease], RX_SLOT_QUEUED, memory_order_release);
        r->commands[tail] = lease;
        tail = rx_next(tail);
    }
    if (fresh) {
        atomic_store_explicit(&r->command_tail, tail, memory_order_release);
        STAT_ADD(native_rx_worker_repost_queued, fresh);
        STAT_ADD(native_rx_replace_retries, fresh);
        rx_command_wake(p);
    }
    return UB_REPOST_PENDING;
}
/* WRITE target memory is separate from the tiny notification RQ buffers.
 * The worker claims each target after CQ identity/sequence checks. Reposting
 * its notification never grants peer credit: only application consumption can
 * release the target below. This also rejects premature target reuse even
 * though another notification WQE is already available to the hardware. */
static int rx_write_target_claim(ub_provider *p, unsigned slot) {
    if (!p->rx_exec || atomic_load_explicit(&p->rx_exec->repost[slot], memory_order_acquire) != RX_SLOT_POSTED)
        return -1;
    atomic_store_explicit(&p->rx_exec->repost[slot], RX_SLOT_NOTIFY_READY, memory_order_release);
    return 0;
}
static int rx_write_target_release(ub_provider *p, const unsigned *slots, unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    unsigned char seen[UB_MAX_SLOTS] = {0};
    /* Validate the whole batch before giving the stream any reusable credit. */
    for (unsigned j = 0; j < count; j++) {
        unsigned slot = slots[j];
        if (slot >= p->slots || seen[slot] ||
            atomic_load_explicit(&r->repost[slot], memory_order_acquire) != RX_SLOT_IDLE) {
            errno = EINVAL;
            return -1;
        }
        seen[slot] = 1;
    }
    for (unsigned j = 0; j < count; j++)
        atomic_store_explicit(&r->repost[slots[j]], RX_SLOT_POSTED, memory_order_release);
    STAT_ADD(native_write_notify_released_slots, count);
    STAT_INC(native_write_notify_release_calls);
    return 0;
}
/* Run only on the RX worker. Physical RQ generations and target-to-RQ maps
 * remain worker-owned. No DATA is published until every post succeeds; on
 * any failure the connection faults, preserving all possibly accepted WQEs
 * and exposed target memory until normal quiescence/retirement proves safety. */
static int rx_write_notify_prepost(ub_provider *p, const ub_completion *out, unsigned count) {
    for (unsigned first = 0; first < count; first += UB_RECV_BATCH_MAX) {
        unsigned slots[UB_RECV_BATCH_MAX];
        unsigned n = count - first;
        if (n > UB_RECV_BATCH_MAX)
            n = UB_RECV_BATCH_MAX;
        for (unsigned j = 0; j < n; j++)
            slots[j] = p->write_rq[out[first + j].slot];
        int result = repost_batch_direct(p, slots, n);
        if (result)
            return rx_executor_fail(p, "WRITE notification prepost failed before DATA publication", errno ? errno : EIO);
        STAT_ADD(native_write_notify_preposted_wr, n);
    }
    return 0;
}
static int rx_executor_repost(ub_provider *p, const unsigned *slots,
                              unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!slots || !count || count > UB_RECV_BATCH_MAX || r->stopping ||
        p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    if (rx_executor_error(p) || provider_async_error(p))
        return -1;
    if (p->rx_replace)
        return rx_replace_repost(p, slots, count);
    if (p->write_notify_prepost)
        return rx_write_target_release(p, slots, count);
    unsigned char seen[UB_MAX_SLOTS] = {0};
    unsigned states[UB_RECV_BATCH_MAX], fresh = 0, ack = 0;
    for (unsigned j = 0; j < count; j++) {
        unsigned i = slots[j];
        if (i >= p->slots || seen[i]) {
            errno = EINVAL;
            return -1;
        }
        seen[i] = 1;
        states[j] = atomic_load_explicit(&r->repost[i], memory_order_acquire);
        if (states[j] == RX_SLOT_POSTED) {
            errno = EINVAL;
            return -1;
        }
        fresh += states[j] == RX_SLOT_IDLE || states[j] == RX_SLOT_RETRY;
        ack += states[j] == RX_SLOT_ACK;
    }
    if (ack == count) {
        for (unsigned j = 0; j < count; j++) {
            ub_prof_end(UB_PROF_NATIVE_RX_REPOST_HANDOFF, r->repost_prof[slots[j]]);
            r->repost_prof[slots[j]] = 0;
            atomic_store_explicit(&r->repost[slots[j]], RX_SLOT_POSTED,
                                  memory_order_release);
        }
        STAT_ADD(native_rx_worker_repost_acked, count);
        return 0;
    }
    unsigned head = atomic_load_explicit(&r->command_head, memory_order_acquire);
    unsigned tail = atomic_load_explicit(&r->command_tail, memory_order_relaxed);
    if (fresh > UB_MAX_SLOTS - rx_used(head, tail)) {
        STAT_INC(native_rx_worker_queue_full);
        errno = EAGAIN;
        return -1;
    }
    for (unsigned j = 0; j < count; j++) {
        if (states[j] != RX_SLOT_IDLE && states[j] != RX_SLOT_RETRY)
            continue;
        if (states[j] == RX_SLOT_IDLE)
            r->repost_prof[slots[j]] =
                ub_prof_begin(UB_PROF_NATIVE_RX_REPOST_HANDOFF);
        atomic_store_explicit(&r->repost[slots[j]], RX_SLOT_QUEUED,
                              memory_order_release);
        r->commands[tail] = slots[j];
        tail = rx_next(tail);
    }
    if (fresh) {
        atomic_store_explicit(&r->command_tail, tail, memory_order_release);
        STAT_ADD(native_rx_worker_repost_queued, fresh);
        rx_command_wake(p);
    }
    return UB_REPOST_PENDING;
}
static int rx_replace_commands(ub_provider *p, unsigned *posted) {
    struct ub_rx_executor *r = p->rx_exec;
    unsigned slots[UB_RECV_BATCH_MAX], leases[UB_RECV_BATCH_MAX], count = 0, consumed = 0, returned = 0;
    unsigned head = atomic_load_explicit(&r->command_head, memory_order_relaxed);
    unsigned tail = atomic_load_explicit(&r->command_tail, memory_order_acquire);
    /* RETURNED only transfers local ownership; it is not a RECV WR. Drain
     * at most the connection's lease window per call, independently
     * of the physical retry-post chain limit. Preserve queue order and leave
     * a continuation only if this bounded drain leaves commands. A worker
     * turn can drain again while rechecking replacement-pool space. */
    while (head != tail && consumed < p->slots) {
        unsigned lease = r->commands[head];
        unsigned state = atomic_load_explicit(&r->repost[lease], memory_order_acquire);
        if (state == RX_SLOT_RETURNED) {
            if (r->free_buffer_count >= p->slots || r->free_lease_count >= p->slots)
                return rx_executor_fail(p, "RX replacement duplicate return", EPROTO);
            unsigned buffer_tail = r->free_buffer_head + r->free_buffer_count;
            if (buffer_tail >= p->slots)
                buffer_tail -= p->slots;
            r->free_buffers[buffer_tail] = p->rx_lease_buffer[lease];
            r->free_buffer_count++;
            r->free_leases[r->free_lease_count++] = lease;
            atomic_store_explicit(&r->repost[lease], RX_SLOT_FREE, memory_order_release);
            returned++;
        } else if (state == RX_SLOT_QUEUED) {
            if (count == UB_RECV_BATCH_MAX)
                break;
            leases[count] = lease;
            slots[count++] = r->lease_hw[lease];
        } else {
            return rx_executor_fail(p, "RX replacement invalid return state", EPROTO);
        }
        consumed++;
        head = rx_next(head);
    }
    atomic_store_explicit(&r->command_head, head, memory_order_release);
    if (returned)
        STAT_ADD(native_rx_replace_returned, returned);
    if (count) {
        int result = repost_batch_direct(p, slots, count), code = errno;
        if (result == -2 || (result && code != EAGAIN && code != ENOMEM && code != ENOSPC))
            return rx_executor_fail(p, "RX replacement retry failed; resources retained", code);
        for (unsigned j = 0; j < count; j++) {
            if (!result)
                r->lease_replaced[leases[j]] = 1;
            atomic_store_explicit(&r->repost[leases[j]], result ? RX_SLOT_RETRY : RX_SLOT_ACK, memory_order_release);
        }
        if (!result) {
            *posted += count;
            STAT_ADD(native_rx_replace_posted, count);
        }
        rx_repost_complete_notify(p, result != 0);
    }
    if (head != atomic_load_explicit(&r->command_tail, memory_order_acquire))
        rx_command_wake(p);
    return 0;
}
/* All completions have passed native identity/generation/length validation.
 * Prepost spare buffers before releasing old buffers as software leases. A
 * failed batch has unknown acceptance and retains the entire registered arena.
 * KV_URMA_RX_POST_BATCH bounds stream/owner consumption returns, not this CQ
 * worker prepost chain. Here the bound is verified CQ count/free-pool capacity
 * and UB_RECV_BATCH_MAX; native post-call/WR counters show the actual batching. */
static int rx_replace_completions(ub_provider *p, ub_completion *out, unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    for (unsigned base = 0; base < count;) {
        unsigned n = count - base, slots[UB_RECV_BATCH_MAX], leases[UB_RECV_BATCH_MAX];
        if (n > UB_RECV_BATCH_MAX)
            n = UB_RECV_BATCH_MAX;
        for (unsigned j = 0; j < n; j++) {
            unsigned slot = out[base + j].slot, lease = r->free_leases[--r->free_lease_count];
            /* FIFO retains initial/return order instead of reversing every
             * newly posted batch. Buffers remain unavailable until consumed;
             * arbitrary completion/return order still has no address promise. */
            unsigned buffer = r->free_buffers[r->free_buffer_head];
            if (++r->free_buffer_head == p->slots)
                r->free_buffer_head = 0;
            r->free_buffer_count--;
            slots[j] = slot;
            leases[j] = lease;
            p->rx_lease_buffer[lease] = p->rx_buffer_id[slot];
            r->lease_hw[lease] = slot;
            p->rx_buffer_id[slot] = buffer;
            p->rx_sge[slot].addr = (uintptr_t)native_rx_buffer(p, buffer);
        }
        int result = repost_batch_direct(p, slots, n), code = errno;
        if (result == -2 || (result && code != EAGAIN && code != ENOMEM && code != ENOSPC))
            return rx_executor_fail(p, "RX replacement post failed; resources retained", code);
        if (!result)
            STAT_ADD(native_rx_replace_posted, n);
        for (unsigned j = 0; j < n; j++) {
            unsigned lease = leases[j];
            r->lease_replaced[lease] = !result;
            atomic_store_explicit(&r->repost[lease], RX_SLOT_POSTED, memory_order_release);
            out[base + j].slot = lease;
        }
        base += n;
    }
    return 0;
}
static unsigned rx_replace_quota(ub_provider *p, unsigned quota) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!r->free_buffer_count || !r->free_lease_count) {
        /* Return producer publishes tail before clearing this same flag. If
         * it wins first, the acquire tail recheck finds it; if we win first,
         * the producer leaves a command wake. No permanent empty-pool stall. */
        (void)atomic_exchange_explicit(&r->replace_space_waiting, 1, memory_order_acq_rel);
        unsigned ignored = 0;
        if (rx_replace_commands(p, &ignored))
            return 0;
        if (r->free_buffer_count && r->free_lease_count)
            (void)atomic_exchange_explicit(&r->replace_space_waiting, 0, memory_order_acq_rel);
        else
            STAT_INC(native_rx_replace_stalls);
    }
    if (quota > r->free_buffer_count)
        quota = r->free_buffer_count;
    if (quota > r->free_lease_count)
        quota = r->free_lease_count;
    return quota;
}
static int rx_process_commands(ub_provider *p, unsigned *posted) {
    if (p->rx_replace)
        return rx_replace_commands(p, posted);
    struct ub_rx_executor *r = p->rx_exec;
    unsigned slots[UB_RECV_BATCH_MAX], count = 0;
    unsigned head = atomic_load_explicit(&r->command_head, memory_order_relaxed);
    unsigned tail = atomic_load_explicit(&r->command_tail, memory_order_acquire);
    while (head != tail && count < UB_RECV_BATCH_MAX) {
        slots[count++] = r->commands[head];
        head = rx_next(head);
    }
    if (!count)
        return 0;
    /* Commands name stream target slots. WRITE's consumed notification RQ
     * can be a different index; only this worker resolves and clears it. ACK
     * stays unpublished on retry/uncertain acceptance, so no credit escapes. */
    int result = p->write_mode ? repost_write_batch_direct(p, slots, count)
                               : repost_batch_direct(p, slots, count);
    int code = errno;
    atomic_store_explicit(&r->command_head, head, memory_order_release);
    if (result == -2 ||
        (result && code != EAGAIN && code != ENOMEM && code != ENOSPC)) {
        if (!atomic_load_explicit(&r->fault, memory_order_relaxed))
            rx_executor_fail(p, "RX worker repost failed; resources retained", code);
        return -1;
    }
    for (unsigned j = 0; j < count; j++)
        atomic_store_explicit(&r->repost[slots[j]],
                              result ? RX_SLOT_RETRY : RX_SLOT_ACK,
                              memory_order_release);
    if (!result) *posted = count;
    rx_repost_complete_notify(p, result != 0);
    if (head != atomic_load_explicit(&r->command_tail, memory_order_acquire))
        rx_command_wake(p);
    return 0;
}
static unsigned rx_cq_wait_space(ub_provider *p, unsigned tail) {
    struct ub_rx_executor *r = p->rx_exec;
    /* The owner publishes its new head, then clears this flag with an RMW.
     * Our RMW either precedes it (the owner wakes us) or acquires that release
     * sequence (the head recheck sees the freed space). A plain flag store
     * followed by a head load would permit both sides to miss one another. */
    (void)atomic_exchange_explicit(&r->cq_space_waiting, 1, memory_order_acq_rel);
    unsigned head = atomic_load_explicit(&r->cq_head, memory_order_acquire);
    unsigned quota = UB_MAX_SLOTS - rx_used(head, tail);
    if (quota)
        (void)atomic_exchange_explicit(&r->cq_space_waiting, 0,
                                       memory_order_acq_rel);
    return quota;
}
struct rx_turn_result {
    unsigned activity, polls, cq, blocked;
};
/* source 0 = JFCE event, 1 = command event, 2 = bounded direct CQ pass.
 * Direct passes never invent a completion-channel readiness hint. */
static struct rx_turn_result rx_process_turn(ub_provider *p, int source, uint32_t events) {
    struct rx_turn_result result = {0};
    struct ub_rx_executor *r = p->rx_exec;
    if (source != 2)
        STAT_INC(native_rx_worker_turns);
    rx_worker_call = 1;
    if (source == 1 || (source == 2 && atomic_load_explicit(&r->command_pending, memory_order_acquire))) {
        if (rx_event_read(r->command_fd, &r->command_pending)) {
            rx_executor_fail(p, "RX worker command read failed", errno);
            goto done;
        }
    } else if (source == 0)
        p->pending_events |= UB_PROVIDER_EVENT_COMPLETION;
    if (atomic_load_explicit(&r->fault, memory_order_acquire))
        goto done;
    if (events & (EPOLLERR | EPOLLHUP)) {
        rx_executor_fail(p, "RX worker descriptor failed", EIO);
        goto done;
    }
    if (provider_async_error(p) || rx_process_commands(p, &result.activity)) goto done;
    unsigned consumed = 0;
    if (source != 2) {
        int defer_rearm = resource_config.rx_worker_spin_us != 0;
        if (notifications_collect(p, 1, 0, &consumed, !defer_rearm)) goto done;
        if (defer_rearm && consumed) {
            r->rearm_pending = 1;
            STAT_INC(native_rx_worker_rearm_deferred);
        }
    }
    unsigned head = atomic_load_explicit(&r->cq_head, memory_order_acquire);
    unsigned tail = atomic_load_explicit(&r->cq_tail, memory_order_relaxed);
    unsigned quota = UB_MAX_SLOTS - rx_used(head, tail);
    if (!quota)
        quota = rx_cq_wait_space(p, tail);
    if (p->rx_replace)
        quota = rx_replace_quota(p, quota);
    if (!quota) {
        STAT_INC(native_rx_worker_queue_full);
        result.blocked = 1;
        goto done;
    }
    if (quota > UB_COMPLETION_BUDGET)
        quota = UB_COMPLETION_BUDGET;
    urma_cr_t cr[UB_COMPLETION_BUDGET] = {0};
    unsigned char directions[UB_COMPLETION_BUDGET];
    ub_completion out[UB_COMPLETION_BUDGET];
    struct ub_rx_poll_observation observation = {0};
    unsigned count = 0;
    struct rx_cycle_poll cycle_poll = rx_cycle_poll_begin(r);
    int failed =
        drain_completions(p, p->jfc, cr, directions, &count, quota, &observation);
    if (source == 2)
        rx_direct_stats_add(&observation);
    else
        publish_poll_observation(&observation);
    result.polls = observation.calls;
    if (validate_completions(p, cr, directions, count, out) || failed)
        goto done;
    if (consumed && observation.calls) {
        STAT_INC(native_notified_rx_polls);
        if (!count)
            STAT_INC(native_notified_rx_empty);
    }
    if (p->write_notify_prepost && count && rx_write_notify_prepost(p, out, count))
        goto done;
    if (p->rx_replace && count && rx_replace_completions(p, out, count))
        goto done;
    unsigned first_tail = tail;
    for (unsigned i = 0; i < count; i++) {
        r->cq[tail] = out[i];
        r->cq_prof[tail] = ub_prof_begin(UB_PROF_NATIVE_RX_HANDOFF);
        tail = rx_next(tail);
    }
    if (count) {
        result.activity += count;
        result.cq = count;
        r->cq_cycle[first_tail] = rx_cycle_publish(r, cycle_poll);
        atomic_store_explicit(&r->cq_tail, tail, memory_order_release);
        STAT_ADD(native_rx_worker_cq_published, count);
        rx_owner_wake(p);
        if (count == quota) {
            /* A full published ring can stop this turn without another CQ
             * event. Arm its space handoff now, before the owner consumes it. */
            head = atomic_load_explicit(&r->cq_head, memory_order_acquire);
            unsigned space = rx_used(head, tail) < UB_MAX_SLOTS || rx_cq_wait_space(p, tail);
            /* A replacement pool limit is not proof that another CQ pass
             * can run. Arm/recheck the existing return handoff now, instead
             * of waking solely to discover an empty pool in the next turn.
             * If returns won the race, leave the normal continuation. */
            if (p->rx_replace && !rx_replace_quota(p, space ? 1 : 0))
                result.blocked = 1;
            else if (space)
                rx_command_wake(p);
        }
    }
done:
    if (source == 2) {
        rx_deferred_stats.turns++;
        if (rx_deferred_stats.turns >= UB_RX_STATS_TURNS || result.cq || result.blocked ||
            atomic_load_explicit(&r->fault, memory_order_acquire) ||
            atomic_load_explicit(&r->stopping, memory_order_acquire))
            rx_direct_stats_flush();
    }
    rx_worker_call = 0;
    return result;
}
/* Leave a bounded active interval with race-free interrupt readiness. An
 * arrival before arm is found by the CQ recheck; an arrival after arm is
 * either found there or leaves a readable JFCE. A full software ring/pool
 * already arms the owner-return handoff in rx_process_turn(), so inability
 * to poll here cannot lose the pending CQ. No arm is needed after stop/fault:
 * the processing pin still protects resources until retirement takes over. */
static void rx_prepare_idle(ub_provider *p) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!r->rearm_pending || atomic_load_explicit(&r->stopping, memory_order_acquire) ||
        atomic_load_explicit(&r->fault, memory_order_acquire) ||
        atomic_load_explicit(&rx_registry.failed, memory_order_acquire))
        return;
    rx_worker_call = 1;
    int failed = notifications_rearm(p);
    rx_worker_call = 0;
    if (failed)
        return;
    r->rearm_pending = 0;
    STAT_INC(native_rx_worker_rearm_idle);
    if (atomic_load_explicit(&r->stopping, memory_order_acquire) ||
        atomic_load_explicit(&r->fault, memory_order_acquire))
        return;
    struct rx_turn_result turn = rx_process_turn(p, 2, 0);
    if (turn.polls) {
        STAT_INC(native_rx_worker_rearm_checks);
        if (turn.cq)
            STAT_ADD(native_rx_worker_rearm_found, turn.cq);
        else
            STAT_INC(native_rx_worker_rearm_empty);
    }
}
/* Worker-only fixed active set. Each member holds its registry processing pin
 * across direct passes; detach publishes stopping and waits for pin release.
 * Never scan all idle connections or hold registry.lock across CQ APIs. */
struct rx_active_set {
    ub_provider *provider[UB_RX_WORKER_CONNECTIONS];
    uint64_t deadline[UB_RX_WORKER_CONNECTIONS];
    unsigned slots[UB_RX_WORKER_CONNECTIONS], position[UB_RX_WORKER_CONNECTIONS];
    unsigned count, cursor;
};
static void rx_release_pin(unsigned slot, ub_provider *p) {
    /* This also handles stale/empty event turns which never joined the
     * active set. Keep the pin throughout rearm and its mandatory CQ check. */
    rx_prepare_idle(p);
    /* Publish before detach can observe processing == 0 and free p. */
    rx_direct_stats_flush();
    pthread_mutex_lock(&rx_registry.lock);
    struct rx_registry_entry *entry = &rx_registry.entries[slot];
    if (entry->generation == p->rx_exec->registry_generation) entry->processing = 0;
    pthread_mutex_unlock(&rx_registry.lock);
    /* A successful detach may free p immediately after this unlock. */
}
static void rx_active_remove(struct rx_active_set *set, unsigned slot) {
    ub_provider *p = set->provider[slot];
    unsigned position = set->position[slot];
    unsigned last = set->slots[--set->count];
    if (position < set->count) {
        set->slots[position] = last;
        set->position[last] = position;
    }
    set->provider[slot] = NULL;
    set->deadline[slot] = 0;
    if (set->count)
        set->cursor %= set->count;
    else
        set->cursor = 0;
    rx_release_pin(slot, p);
}
static void rx_active_touch(struct rx_active_set *set, unsigned slot, ub_provider *p, uint64_t now, unsigned received) {
    if (!set->provider[slot]) {
        set->provider[slot] = p;
        set->position[slot] = set->count;
        set->slots[set->count++] = slot;
    }
    unsigned budget = resource_config.rx_worker_spin_us;
    if (resource_config.rx_worker_adaptive) {
        budget = ub_poll_policy_budget(&p->rx_exec->poll_policy, budget, now, received);
        STAT_INC(native_rx_worker_adaptive_updates);
        STAT_ADD(native_rx_worker_adaptive_budget_us, budget);
    }
    uint64_t span = (uint64_t)budget * 1000;
    set->deadline[slot] = UINT64_MAX - now < span ? UINT64_MAX : now + span;
}
static int rx_active_stopped(ub_provider *p) {
    return atomic_load_explicit(&p->rx_exec->stopping, memory_order_acquire) ||
           atomic_load_explicit(&p->rx_exec->fault, memory_order_acquire);
}
static void *rx_worker_main(void *unused) {
    (void)unused;
    pthread_setname_np(pthread_self(), "kv_urma_rx");
    struct epoll_event events[64];
    struct rx_active_set active = {0};
    for (;;) {
        /* Includes idle sleep, normal event handling and an epoll error/exit. */
        rx_direct_stats_flush();
        /* One zero-time readiness inspection per at most 16 direct turns.
         * This services JFCE ACK/rearm, new connections and control commands
         * without making every empty CQ poll another syscall. Blocking epoll
         * after expiry preserves level readiness for the final CQ boundary. */
        int count = epoll_wait(rx_registry.epfd, events, 64, active.count ? 0 : -1);
        if (count < 0 && errno == EINTR)
            continue;
        if (count < 0) {
            atomic_store_explicit(&rx_registry.failed, 1, memory_order_release);
            pthread_mutex_lock(&rx_registry.lock);
            for (unsigned i = 0; i < UB_RX_WORKER_CONNECTIONS; i++) {
                ub_provider *p = rx_registry.entries[i].provider;
                if (p)
                    rx_executor_fail(p, "process RX epoll failed", EIO);
            }
            pthread_mutex_unlock(&rx_registry.lock);
            while (active.count) rx_active_remove(&active, active.slots[active.count - 1]);
            return NULL;
        }
        for (int i = 0; i < count; i++) {
            uint64_t tag = events[i].data.u64;
            unsigned slot = (unsigned)((tag >> 1) % UB_RX_WORKER_CONNECTIONS);
            uint64_t generation = (tag >> 1) / UB_RX_WORKER_CONNECTIONS;
            pthread_mutex_lock(&rx_registry.lock);
            struct rx_registry_entry *entry = &rx_registry.entries[slot];
            ub_provider *p = entry->generation == generation ? entry->provider : NULL;
            if (p)
                entry->processing = 1;
            pthread_mutex_unlock(&rx_registry.lock);
            if (!p)
                continue;
            struct rx_turn_result turn = rx_process_turn(p, tag & 1, events[i].events);
            int stopped = rx_active_stopped(p) || turn.blocked;
            if (resource_config.rx_worker_spin_us && turn.activity && !stopped) {
                uint64_t now = retirement_now_ns();
                if (now) rx_active_touch(&active, slot, p, now, turn.cq);
            }
            if (active.provider[slot]) {
                if (stopped) rx_active_remove(&active, slot);
            } else {
                rx_release_pin(slot, p);
            }
        }
        uint64_t turns = 0, polls = 0, cq = 0, expired = 0;
        uint64_t batch_start = 0, clock_reads = 0;
        /* Round-robin across live entries, at most 16 passes before the next
         * event inspection. Successful CQ publication/repost renews its own
         * deadline; empty polls, stale events and clocks never renew it. */
        for (unsigned pass = 0; pass < 16 && active.count; pass++) {
            unsigned slot = active.slots[active.cursor++ % active.count];
            ub_provider *p = active.provider[slot];
            uint64_t before = retirement_now_ns();
            clock_reads++;
            if (!batch_start)
                batch_start = before;
            if (!before || rx_active_stopped(p) || before >= active.deadline[slot]) {
                expired += before && before >= active.deadline[slot];
                rx_active_remove(&active, slot);
                continue;
            }
            struct rx_turn_result turn = rx_process_turn(p, 2, 0);
            turns++;
            polls += turn.polls;
            cq += turn.cq;
            if (rx_active_stopped(p) || turn.blocked) {
                rx_active_remove(&active, slot);
            } else if (turn.activity) {
                /* Only real work renews the deadline. Empty polls do not need
                 * a second clock read: the next pass always obtains a fresh
                 * time BEFORE polling, including after a preemption or a
                 * different connection's work. Do not reuse a previous pass's
                 * timestamp as that admission check. */
                uint64_t after = retirement_now_ns();
                clock_reads++;
                if (after)
                    rx_active_touch(&active, slot, p, after, turn.cq);
                else
                    rx_active_remove(&active, slot);
            }
        }
        /* Account one scheduling batch, including its bounded bookkeeping.
         * This is elapsed wall time, not CPU time or a sum of CQ API times.
         * Timing the batch avoids another clock read on every empty poll. */
        if (batch_start) {
            uint64_t after = retirement_now_ns();
            clock_reads++;
            if (after >= batch_start)
                STAT_ADD(native_rx_worker_spin_usec, (after - batch_start + 500) / 1000);
        }
        if (turns) STAT_ADD(native_rx_worker_spin_turns, turns);
        if (polls) STAT_ADD(native_rx_worker_spin_polls, polls);
        if (cq) STAT_ADD(native_rx_worker_spin_cq, cq);
        if (expired) STAT_ADD(native_rx_worker_spin_expired, expired);
        if (clock_reads)
            STAT_ADD(native_rx_worker_spin_clock_reads, clock_reads);
        /* Event turns ACK promptly but defer rearm while the active pin
         * guarantees direct polling. Every pin-release path arms and polls
         * again before blocking epoll. Direct polls never invent JFCE events. */
    }
}
static int rx_executor_attach(ub_provider *p) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!r || rx_executor_attached(p) || p->retire_counted)
        return 0;
    pthread_mutex_lock(&rx_registry.lock);
    int code = 0;
    if (atomic_load_explicit(&rx_registry.failed, memory_order_acquire)) {
        code = EIO;
        goto fail;
    }
    if (!rx_registry.started) {
        rx_registry.epfd = epoll_create1(EPOLL_CLOEXEC);
        if (rx_registry.epfd < 0) {
            code = errno;
            goto fail;
        }
        code = create_small_thread(&rx_registry.thread, rx_worker_main, NULL);
        if (code) {
            close(rx_registry.epfd);
            rx_registry.epfd = -1;
            goto fail;
        }
        rx_registry.started = 1;
        STAT_INC(native_rx_worker_threads);
    }
    unsigned slot = 0;
    for (; slot < UB_RX_WORKER_CONNECTIONS; slot++)
        if (!rx_registry.entries[slot].provider &&
            !rx_registry.entries[slot].processing)
            break;
    if (slot == UB_RX_WORKER_CONNECTIONS) {
        code = ENOSPC;
        goto fail;
    }
    if (rx_registry.generation >=
        UINT64_MAX / (2 * UB_RX_WORKER_CONNECTIONS) - 1) {
        code = EOVERFLOW;
        goto fail;
    }
    uint64_t generation = ++rx_registry.generation;
    uint64_t tag = (generation * UB_RX_WORKER_CONNECTIONS + slot) * 2;
    struct epoll_event event = {.events = EPOLLIN, .data.u64 = tag};
    if (epoll_ctl(rx_registry.epfd, EPOLL_CTL_ADD, p->jfce->fd, &event)) {
        code = errno;
        goto fail;
    }
    event.data.u64 = tag | 1;
    if (epoll_ctl(rx_registry.epfd, EPOLL_CTL_ADD, r->command_fd, &event)) {
        code = errno;
        epoll_ctl(rx_registry.epfd, EPOLL_CTL_DEL, p->jfce->fd, NULL);
        goto fail;
    }
    r->registry_slot = slot;
    r->registry_generation = generation;
    rx_registry.entries[slot] = (struct rx_registry_entry){p, generation, 0};
    atomic_store_explicit(&r->attached, 1, memory_order_release);
    STAT_INC(native_rx_worker_connections);
    pthread_mutex_unlock(&rx_registry.lock);
    rx_command_wake(p);
    return 0;
fail:
    pthread_mutex_unlock(&rx_registry.lock);
    return set_error(p, "process RX owner registration", code);
}
static int rx_executor_detach(ub_provider *p) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!r || !rx_executor_attached(p))
        return 1;
    pthread_mutex_lock(&rx_registry.lock);
    struct rx_registry_entry *entry = &rx_registry.entries[r->registry_slot];
    if (!r->stopping) {
        r->stopping = 1;
        entry->provider = NULL;
        epoll_ctl(rx_registry.epfd, EPOLL_CTL_DEL, p->jfce->fd, NULL);
        epoll_ctl(rx_registry.epfd, EPOLL_CTL_DEL, r->command_fd, NULL);
    }
    int stopped =
        entry->generation != r->registry_generation || !entry->processing;
    if (stopped) {
        atomic_store_explicit(&r->attached, 0, memory_order_release);
        STAT_ADD(native_rx_worker_connections, -1);
    }
    pthread_mutex_unlock(&rx_registry.lock);
    if (stopped)
        rx_executor_cancel_prof(p);
    return stopped;
}
static int rx_owner_poll_tx(ub_provider *p, ub_completion *out,
                            unsigned quota) {
    urma_cr_t cr[UB_COMPLETION_BUDGET] = {0};
    unsigned char directions[UB_COMPLETION_BUDGET];
    struct ub_rx_poll_observation observation = {0};
    unsigned count = 0;
    int error = drain_completions(p, p->tx_jfc, cr, directions, &count, quota,
                                  &observation);
    publish_poll_observation(&observation);
    if (validate_completions(p, cr, directions, count, out) || error)
        return -1;
    return (int)count;
}
static unsigned rx_owner_pop(ub_provider *p, ub_completion *out,
                             unsigned quota) {
    struct ub_rx_executor *r = p->rx_exec;
    unsigned head = atomic_load_explicit(&r->cq_head, memory_order_relaxed);
    unsigned tail = atomic_load_explicit(&r->cq_tail, memory_order_acquire);
    unsigned delivered = 0;
    while (head != tail && delivered < quota) {
        unsigned slot = r->cq[head].slot;
        /* A new CQE may exist before the owner collects the preceding repost
         * ACK. Preserve success-before-credit and generation handoff order. */
        unsigned state =
            atomic_load_explicit(&r->repost[slot], memory_order_acquire);
        if (state != (p->write_notify_prepost ? RX_SLOT_NOTIFY_READY : RX_SLOT_POSTED))
            break;
        atomic_store_explicit(&r->repost[slot], RX_SLOT_IDLE, memory_order_release);
        out[delivered++] = r->cq[head];
        if (r->cq_cycle[head].post) {
            /* Capture the owner endpoint once, before any cohort aggregation;
             * the existing handoff span keeps its original endpoint too. */
            uint64_t owner = ub_prof_clock_sampled();
            ub_prof_end_at_sampled(UB_PROF_NATIVE_RX_HANDOFF, r->cq_prof[head], owner);
            ub_prof_rx_cycle_end_at(r->cq_cycle[head].post, r->cq_cycle[head].publish, owner);
            r->cq_cycle[head] = (struct rx_cycle_span){0};
        } else
            ub_prof_end(UB_PROF_NATIVE_RX_HANDOFF, r->cq_prof[head]);
        r->cq_prof[head] = 0;
        head = rx_next(head);
    }
    if (delivered) {
        atomic_store_explicit(&r->cq_head, head, memory_order_release);
        STAT_ADD(native_rx_worker_cq_delivered, delivered);
        /* Ordinary delivery needs no worker turn. Only a worker paused for
         * ring space needs this resume; repost commands signal separately. */
        if (atomic_exchange_explicit(&r->cq_space_waiting, 0,
                                     memory_order_acq_rel))
            rx_command_wake(p);
    }
    return delivered;
}
static int rx_owner_poll_finish(ub_provider *p, int result, int held_wake) {
    struct ub_rx_executor *r = p->rx_exec;
    if (held_wake) {
        /* Preposted notifications have no repost ACK transaction. Keep the
         * wake coalesced through this bounded pop, then disarm BEFORE checking
         * publication again. The producer publishes CQ/fault before an RMW on
         * this same bit, even when already set: publication before our RMW is
         * acquired here; publication after it writes its own future wake.
         * Never drain the fd after this exchange. */
        (void)atomic_exchange_explicit(&r->owner_pending, 0, memory_order_acq_rel);
        if (rx_executor_error(p))
            return -1;
    }
    if (result >= 0 &&
        atomic_load_explicit(&r->cq_head, memory_order_relaxed) !=
            atomic_load_explicit(&r->cq_tail, memory_order_acquire))
        rx_owner_wake(p);
    return result;
}
static int rx_executor_poll(ub_provider *p, ub_completion *out, unsigned n,
                            unsigned events) {
    struct ub_rx_executor *r = p->rx_exec;
    if (events & UB_PROVIDER_EVENT_CONTROL) {
        uint64_t value;
        STAT_INC(native_notify_reads);
        ssize_t result;
        do {
            result = read(p->notifyfd, &value, sizeof(value));
        } while (result < 0 && errno == EINTR);
        if (result < 0 && errno != EAGAIN)
            return set_error(p, "provider notification read", errno);
    }
    if (p->retire_started || r->stopping)
        return 0;
    int ready = ub_provider_ready(p);
    if (ready <= 0)
        return ready < 0 ? -1 : 0;
    if (rx_executor_error(p))
        return -1;
    int held_wake = 0;
    if ((events & UB_PROVIDER_EVENT_COMPLETION) ||
        atomic_load_explicit(&r->owner_pending, memory_order_acquire)) {
        held_wake = p->write_notify_prepost;
        int error = held_wake ? rx_event_drain(r->owner_fd)
                              : rx_event_read(r->owner_fd, &r->owner_pending);
        if (error) {
            if (held_wake)
                (void)atomic_exchange_explicit(&r->owner_pending, 0, memory_order_acq_rel);
            rx_executor_fail(p, "RX owner notification read failed", errno);
            return rx_executor_error(p);
        }
    }
    if (n > UB_COMPLETION_BUDGET)
        n = UB_COMPLETION_BUDGET;
    if (!n)
        return held_wake ? rx_owner_poll_finish(p, 0, held_wake) : 0;
    /* As in owner mode, alternate the first direction, reserve half a turn
     * for each, and let a busy direction reclaim an unused second quota. */
    unsigned first_quota = (n + 1) / 2, count = 0;
    int tx_first = p->poll_tx_first;
    p->poll_tx_first = !p->poll_tx_first;
    if (tx_first) {
        int got = rx_owner_poll_tx(p, out, first_quota);
        if (got < 0)
            return rx_owner_poll_finish(p, -1, held_wake);
        count = (unsigned)got;
        count += rx_owner_pop(p, out + count, n - count);
        if (count < n && (unsigned)got == first_quota) {
            got = rx_owner_poll_tx(p, out + count, n - count);
            if (got < 0)
                return rx_owner_poll_finish(p, -1, held_wake);
            count += (unsigned)got;
        }
    } else {
        unsigned got = rx_owner_pop(p, out, first_quota);
        count = got;
        int tx = rx_owner_poll_tx(p, out + count, n - count);
        if (tx < 0)
            return rx_owner_poll_finish(p, -1, held_wake);
        count += (unsigned)tx;
        if (count < n && got == first_quota)
            count += rx_owner_pop(p, out + count, n - count);
    }
    return rx_owner_poll_finish(p, (int)count, held_wake);
}
/* Consume successful ACKs in one owner batch, without re-entering the post
 * path per slot. The worker cannot advance ACK/RETRY until this owner acts;
 * QUEUED may advance after our acquire, in which case a later wake collects it.
 */
static int rx_executor_repost_check(ub_provider *p, const unsigned *slots, unsigned char *states, unsigned count) {
    struct ub_rx_executor *r = p->rx_exec;
    if (!slots || !states || !count || count > UB_MAX_SLOTS || r->stopping ||
        p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    if (rx_executor_error(p) || provider_async_error(p))
        return -1;
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned slot = slots[j];
        if (slot >= p->slots || seen[slot]) {
            errno = EINVAL;
            return -1;
        }
        seen[slot] = 1;
        unsigned state =
            atomic_load_explicit(&r->repost[slot], memory_order_acquire);
        if (state != RX_SLOT_QUEUED && state != RX_SLOT_ACK &&
            state != RX_SLOT_RETRY) {
            errno = EPROTO;
            return -1;
        }
        states[j] = state == RX_SLOT_ACK     ? UB_REPOST_DONE
                    : state == RX_SLOT_RETRY ? UB_REPOST_RETRY
                                             : UB_REPOST_WAIT;
    }
    if (p->rx_replace) {
        unsigned completed[UB_MAX_SLOTS], n = 0;
        for (unsigned j = 0; j < count; j++)
            if (states[j] == UB_REPOST_DONE)
                completed[n++] = slots[j];
        return n ? rx_replace_return(p, completed, n) : 0;
    }
    unsigned acked = 0;
    for (unsigned j = 0; j < count; j++) {
        if (states[j] != UB_REPOST_DONE)
            continue;
        unsigned slot = slots[j];
        ub_prof_end(UB_PROF_NATIVE_RX_REPOST_HANDOFF, r->repost_prof[slot]);
        r->repost_prof[slot] = 0;
        atomic_store_explicit(&r->repost[slot], RX_SLOT_POSTED,
                              memory_order_release);
        acked++;
    }
    if (acked)
        STAT_ADD(native_rx_worker_repost_acked, acked);
    return 0;
}
