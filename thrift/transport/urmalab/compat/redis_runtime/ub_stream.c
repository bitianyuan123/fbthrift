/* SPDX-License-Identifier: BSD-3-Clause */
#define _GNU_SOURCE
#include "ub_provider.h"
#include "ub_stream_internal.h"
#include "ub_log.h"
#include "ub_prof.h"
#include <inttypes.h>
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <fcntl.h>
#include <time.h>
#include <unistd.h>

#define UB_VERSION 1u
#define UB_VERSION_PIGGYBACK 2u
#define UB_VERSION_WRITE 3u
#define UB_VERSION_WRITE_PIGGYBACK 4u
#define UB_VERSION_READ 5u
#define UB_VERSION_READ_PIGGYBACK 6u
#define UB_CREDIT_EXTENSION 16u
#define UB_MAGIC 0x55425331u
#define UB_CONTROL_MAX 4096u
#define UB_RECORD_HEADER 8u
#define UB_INPUT_BUFFER 4096u
#define UB_PROGRESS_RECORDS 64u
#define UB_PROGRESS_BYTES (1024u * 1024u)
#define UB_DEFAULT_SLOTS 8u
#define UB_DEFAULT_HANDSHAKE 5000u
#define UB_DEFAULT_DRAIN 1000u
#define UB_DEFAULT_RETIRE 1000u
#define UB_CONTROL_RESERVE 16u
#define UB_INIT_LIMIT 64u
#define UB_TX_FREE_WORDS ((UB_MAX_SLOTS + 63u) / 64u)
#define UB_REPOST_ASYNC_WORDS ((UB_MAX_SLOTS + 63u) / 64u)

typedef struct ub_init_token {
    atomic_uint refs;
} ub_init_token;
static atomic_uint init_admitted;
static void init_token_release(ub_init_token *token) {
    if (token && atomic_fetch_sub_explicit(&token->refs, 1, memory_order_acq_rel) == 1) {
        atomic_fetch_sub_explicit(&init_admitted, 1, memory_order_relaxed);
        free(token);
    }
}

enum {
    UB_MSG_HELLO = 1,
    UB_MSG_ENDPOINT,
    UB_MSG_READY,
    UB_MSG_CREDIT,
    UB_MSG_FIN,
    UB_MSG_FIN_ACK,
    UB_MSG_WRITE_WINDOW,
    UB_MSG_READ_WINDOW,
    UB_MSG_MOCK_READ_REQUEST,
    UB_MSG_MOCK_READ_DATA,
    UB_MSG_DATA = 100
};
typedef struct ub_out {
    unsigned char header[UB_RECORD_HEADER];
    unsigned char small[64];
    const unsigned char *data;
    size_t length, offset;
    unsigned type, slot;
} ub_out;
typedef struct ub_rx {
    /* Borrowed only after envelope validation and until this slot is consumed.
     * The provider arena stays pinned; repost never retains this ring entry. */
    const unsigned char *payload;
    unsigned slot, length, consumed;
    unsigned read_offer, source_chunk, source_offset, prefix_length;
    uint64_t read_id;
} ub_rx;
typedef struct ub_source_slot {
    ub_registered_span spans[2];
    ub_source_ref owners[2];
    unsigned count;
} ub_source_slot;
struct ub_stream {
    pid_t owner;
    int fd, epfd, wakefd, saved_errno;
    uint32_t control_events;
    int sources_observed, sources_changed;
    int provider_fds[4], provider_fd_count;
    int server, hello_received, endpoint_received, local_ready, peer_ready, established;
    int closing, graceful, fin_sent, fin_received, fin_ack_sent, fin_acked, retired;
    int control_eof, credit_pending, wake_pending, created, retire_requested, retire_failed;
    unsigned wake_reasons; /* Owner-only; GENERAL subsumes isolated CREDIT work. */
    unsigned frame_size, slots, peer_slots, peer_frame_size, payload_size, profile;
    unsigned credit_mode, wire_version, header_size, data_mode;
    unsigned write_post_bytes, tx_payload_size;
    int write_window_received, read_enabled, read_window_received;
    uint64_t read_sent, read_received, read_ack, read_peer_ack, read_advertised_ack;
    uint64_t offer_id[UB_MAX_SLOTS];
    unsigned offer_offset[UB_MAX_SLOTS], offer_length[UB_MAX_SLOTS];
    unsigned char offer_mock_requested[UB_MAX_SLOTS];
    unsigned char offer_local_done[UB_MAX_SLOTS], tx_is_read[UB_MAX_SLOTS];
    unsigned read_active, read_done, read_direct, read_tx_slot;
    void *read_destination;
    size_t read_length;
    ub_registered_span read_pin;
    ub_prof_token read_prof;

    unsigned handshake_ms, drain_ms, retire_ms, tx_timeout_ms, tx_drain_batches, tx_post_batch, rx_post_batch;
    uint64_t log_id, started, close_started, retire_started;
    unsigned char nonce[16], session[16];
    uint64_t sent_bytes, sent_frames, received_bytes, received_frames, consumed_bytes;
    uint64_t tx_completions;
    uint64_t peer_slot_grant, peer_byte_grant, slot_grant, byte_grant, advertised_slot_grant, remote_fin;
    ub_provider *provider;
    unsigned char tx_busy[UB_MAX_SLOTS], repost_pending[UB_MAX_SLOTS];
    /* pending: 1 = proven-unposted retry, 2 = accepted asynchronous work. */
    unsigned repost_pending_count, repost_async_count;
    int repost_notify_enabled;
    /* Owner-only accepted-slot index: ACK checks visit pending work rather
     * than every configured receive slot. No allocation on the data path. */
    uint64_t repost_async[UB_REPOST_ASYNC_WORDS];
    /* Only an explicit bounded owner read turn may retain a partial RX batch.
     * These are consumed-slot indices, never application buffer pointers. */
    unsigned read_turn_active, read_turn_count;
    unsigned read_turn_slots[UB_RECV_BATCH_MAX], read_turn_lengths[UB_RECV_BATCH_MAX];
    uint64_t tx_free[UB_TX_FREE_WORDS];
    unsigned tx_busy_count;
    /* 0 in tx_buffer means the ordinary copied path; otherwise pool index+1.
     * Caller handles are never recycled within this process. DMA references
     * survive caller release and ambiguous posts until safe retirement. */
    unsigned tx_buffer[UB_MAX_SLOTS];
    ub_source_slot *tx_sources; /* Cold allocation only when provider supports sources. */
    /* Bind at the first successful pin, not connection creation: initialization
     * can run on another thread. A source callback owner never migrates. Only
     * live source leases restrict ordinary serialized stream access/reaping. */
    pthread_t source_owner;
    unsigned source_owner_set, source_pins, source_sge_capacity;
    unsigned tx_buffer_handles[UB_TX_POOL_MAX], tx_buffer_refs[UB_TX_POOL_MAX];
    unsigned tx_length[UB_MAX_SLOTS], repost_length[UB_MAX_SLOTS];
    uint64_t tx_started[UB_MAX_SLOTS];
    ub_prof_token rx_consumed_prof[UB_MAX_SLOTS], rx_repost_prof[UB_MAX_SLOTS], credit_prof, slot_prof;
    int prof_credit_blocked, prof_slot_blocked;
    unsigned char tx_deadline_drains[UB_MAX_SLOTS];
    size_t pending_bytes;
    ub_rx *rx;
    unsigned rx_head, rx_count;
    ub_out *out;
    unsigned out_head, out_count, out_capacity;
    unsigned char in_header[UB_RECORD_HEADER];
    /* Coalesce small TCP control records without allocating in progress. The
     * inline storage is included in ub_stream_memory_usage via sizeof(*s). */
    unsigned char in_buffer[UB_INPUT_BUFFER];
    size_t in_buffer_start, in_buffer_end;
    unsigned char *in_body;
    size_t in_capacity;
    size_t in_header_used, in_used, in_length;
    unsigned in_type;
    char error[256];
    struct ub_stream *quarantine_next;
    ub_init_token *init_token;
};
static _Atomic size_t retained_bytes;
static _Atomic uint64_t tx_buffer_next_handle = 1;
static _Atomic(ub_stream *) retained_streams;
static _Atomic pid_t quarantine_owner;
static atomic_flag reaper_lock = ATOMIC_FLAG_INIT;
/* Only the owning process's lock holder accesses these lists. The incoming
 * stack remains lock-free, including while providers are being reclaimed. */
static ub_stream *reap_pending, *reap_retry, *reap_terminal;
static int reap_prefer_retry;
#define UB_STATS_ATOMIC(name) static _Atomic uint64_t stats_##name;
UB_STREAM_STATS_FIELDS(UB_STATS_ATOMIC)
#undef UB_STATS_ATOMIC
#define STATS_ADD(name, value) atomic_fetch_add_explicit(&stats_##name, (uint64_t)(value), memory_order_relaxed)

void ub_stream_get_stats(ub_stats *stats) {
    if (!stats) return;
    memset(stats, 0, sizeof(*stats));
#define UB_STATS_LOAD(name) stats->name = atomic_load_explicit(&stats_##name, memory_order_relaxed);
    UB_STREAM_STATS_FIELDS(UB_STATS_LOAD)
#undef UB_STATS_LOAD
    stats->init_tasks_admitted = atomic_load_explicit(&init_admitted, memory_order_relaxed);
    ub_provider_get_stats(stats);
    ub_log_get_stats(&stats->log_dropped, &stats->log_errors);
}
static uint64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000 + (unsigned long)t.tv_nsec / 1000000;
}
static uint16_t get16(const void *v) {
    uint16_t n;
    memcpy(&n, v, 2);
    return ntohs(n);
}
static uint32_t get32(const void *v) {
    uint32_t n;
    memcpy(&n, v, 4);
    return ntohl(n);
}
static uint64_t get64(const void *v) {
    const unsigned char *b = v;
    return ((uint64_t)get32(b) << 32) | get32(b + 4);
}
static void put16(void *v, uint16_t n) {
    n = htons(n);
    memcpy(v, &n, 2);
}
static void put32(void *v, uint32_t n) {
    n = htonl(n);
    memcpy(v, &n, 4);
}
static void put64(void *v, uint64_t n) {
    put32(v, (uint32_t)(n >> 32));
    put32((char *)v + 4, (uint32_t)n);
}
static int stream_owner_pid(const ub_stream *s, pid_t current_pid) {
    if (!s || current_pid <= 0 || s->owner != current_pid) {
        errno = ECHILD;
        return 0;
    }
    if (s->source_pins && !pthread_equal(s->source_owner, pthread_self())) {
        errno = EPERM;
        return 0;
    }
    return 1;
}
static int owner(const ub_stream *s) {
    return stream_owner_pid(s, getpid());
}
int ub_stream_get_protocol(const ub_stream *s, ub_protocol_info *info) {
    if (!owner(s)) return -1;
    if (!info) {
        errno = EINVAL;
        return -1;
    }
    *info = (ub_protocol_info){s->credit_mode, s->wire_version, s->header_size,
                               s->payload_size, s->rx_post_batch, s->data_mode};
    return 0;
}
int ub_stream_get_write_post(const ub_stream *s, ub_write_post_info *info) {
    if (!owner(s)) return -1;
    if (!info) {
        errno = EINVAL;
        return -1;
    }
    *info = (ub_write_post_info){s->data_mode, s->write_post_bytes,
                                 s->tx_payload_size, s->payload_size};
    return 0;
}
static int nonblock(int fd) {
    int f = fcntl(fd, F_GETFL);
    if (f < 0 || fcntl(fd, F_SETFL, f | O_NONBLOCK)) return -1;
    f = fcntl(fd, F_GETFD);
    return f < 0 ? -1 : fcntl(fd, F_SETFD, f | FD_CLOEXEC);
}
enum { UB_WAKE_GENERAL = 1,
       UB_WAKE_CREDIT = 2 };
static void wake_reason(ub_stream *s, unsigned reason) {
    /* Coalescing the eventfd write must not lose a later CQ-budget, RX, retry,
     * write or close reason. A general wake can never become credit-only. */
    s->wake_reasons |= reason;
    if (s->wake_pending || s->wakefd < 0) return;
    uint64_t one = 1;
    STATS_ADD(wake_write_calls, 1);
    if (write(s->wakefd, &one, sizeof(one)) == sizeof(one)) s->wake_pending = 1;
}
static void wake(ub_stream *s) {
    wake_reason(s, UB_WAKE_GENERAL);
}
static void wake_credit(ub_stream *s) {
    wake_reason(s, s->profile != UB_PROFILE_MOCK && s->provider_fd_count > 0 ? UB_WAKE_CREDIT : UB_WAKE_GENERAL);
}
static void update_repost_notify(ub_stream *s) {
    /* The peer can consume its already advertised window without another
     * credit. Keep successful ACKs silent while more than half remains;
     * the next DATA turn can collect them and a reply can piggyback them.
     * At/below half a window, or during close, ACKs independently wake us:
     * one-way streams must never depend on reverse application data.
     * Update at advertisement/lifecycle mutations and after the only CQ
     * completion batch that advances received_frames, before yielding.
     * Bytes cannot exhaust first: each advertised slot initially covers one
     * maximum payload and every returned slot carries its actual byte count.
     */
    uint64_t remaining = s->advertised_slot_grant > s->received_frames
                             ? s->advertised_slot_grant - s->received_frames
                             : 0;
    int enabled = s->closing || s->fin_received || remaining <= (s->slots + 1) / 2;
    if (!s->provider || enabled == s->repost_notify_enabled) return;
    s->repost_notify_enabled = enabled;
    ub_provider_repost_notify(s->provider, enabled);
}
static void prof_cancel_stream(ub_stream *s) {
    ub_prof_cancel(UB_PROF_READ_TO_CQ, s->read_prof);
    s->read_prof = 0;
    ub_prof_cancel(UB_PROF_CREDIT_BLOCKED, s->credit_prof);
    ub_prof_cancel(UB_PROF_TX_SLOT_BLOCKED, s->slot_prof);
    s->credit_prof = 0;
    s->slot_prof = 0;
    s->prof_credit_blocked = 0;
    s->prof_slot_blocked = 0;
    for (unsigned i = 0; i < s->slots; i++) {
        ub_prof_cancel(UB_PROF_RX_CQ_TO_CONSUMED, s->rx_consumed_prof[i]);
        ub_prof_cancel(UB_PROF_RX_CQ_TO_REPOST, s->rx_repost_prof[i]);
        s->rx_consumed_prof[i] = s->rx_repost_prof[i] = 0;
    }
}
static void fail(ub_stream *s, int e, const char *text) {
    if (!s->saved_errno) {
        prof_cancel_stream(s);
        STATS_ADD(stream_errors, 1);
        if (!s->established) STATS_ADD(handshake_errors, 1);
        s->saved_errno = e ? e : EIO;
        snprintf(s->error, sizeof(s->error), "%s", text);
        UB_LOG(UB_LOG_ERROR, s->log_id, "stream_error",
               "errno=%d reason=%.128s established=%d closing=%d eof=%d fin_sent=%d fin_acked=%d tx=%" PRIu64
               " rx=%" PRIu64 " delivered=%" PRIu64 " pending=%zu control_out=%u",
               s->saved_errno, s->error, s->established, s->closing, s->control_eof, s->fin_sent, s->fin_acked,
               s->sent_bytes, s->received_bytes, s->consumed_bytes, s->pending_bytes, s->out_count);
    }
    s->read_turn_active = s->read_turn_count = 0;
    s->closing = 1;
    update_repost_notify(s);
    s->graceful = 0;
    if (!s->close_started) s->close_started = now_ms();
    wake(s);
}
static int mod_control(ub_stream *s) {
    struct epoll_event ev = {0};
    ev.events = EPOLLIN | EPOLLRDHUP;
    if (s->out_count) ev.events |= EPOLLOUT;
    ev.data.fd = s->fd;
    /* Progress may visit an idle output queue several times per command.
     * Keep the last successfully registered mask, including the initial ADD. */
    if (ev.events == s->control_events) return 0;
    STATS_ADD(control_mod_calls, 1);
    int result = epoll_ctl(s->epfd, EPOLL_CTL_MOD, s->fd, &ev);
    if (!result) {
        s->control_events = ev.events;
        s->sources_changed |= s->sources_observed;
    }
    return result;
}
static void del_control(ub_stream *s) {
    if (!s->control_events) return;
    epoll_ctl(s->epfd, EPOLL_CTL_DEL, s->fd, NULL);
    /* The owner stops control progress after EOF or retirement. A later
     * connection, even with a recycled descriptor, must start with ADD. */
    s->control_events = 0;
    s->sources_changed |= s->sources_observed;
}
static int queue(ub_stream *s, unsigned type, const void *data, size_t n, unsigned slot) {
    if (s->out_count == s->out_capacity) {
        errno = EAGAIN;
        return -1;
    }
    ub_out *o = &s->out[(s->out_head + s->out_count) % s->out_capacity];
    memset(o, 0, sizeof(*o));
    o->type = type;
    o->slot = slot;
    o->length = n;
    put32(o->header, (uint32_t)n);
    put16(o->header + 4, (uint16_t)type);
    put16(o->header + 6, (uint16_t)s->wire_version);
    if (type == UB_MSG_DATA || type == UB_MSG_MOCK_READ_DATA)
        o->data = data;
    else {
        if (n > sizeof(o->small)) {
            errno = EINVAL;
            return -1;
        }
        memcpy(o->small, data, n);
        o->data = o->small;
    }
    s->out_count++;
    /* Most controls are queued and flushed by the same progress call. Arm
     * EPOLLOUT only after output has tried sending and still has work, avoiding
     * an enable/disable pair for each immediately writable CREDIT record.
     * Callers outside progress arrange their own wake (initial HELLO, mock
     * SEND and close) or bounded output attempt (isolated read-tail CREDIT);
     * backpressure/budget continuation is owned by output. */
    return 0;
}
static int mock_send(void *arg, unsigned slot, const void *data, size_t n) {
    ub_stream *s = arg;
    if (s->out_count >= s->out_capacity - UB_CONTROL_RESERVE) {
        errno = EAGAIN;
        return -1;
    }
    return queue(s, UB_MSG_DATA, data, n, slot);
}
static int control32(ub_stream *s, unsigned type, uint64_t a, uint64_t b) {
    unsigned char data[40];
    memcpy(data, s->session, 16);
    put64(data + 16, a);
    put64(data + 24, b);
    if (s->read_enabled) put64(data + 32, s->read_ack);
    int result = queue(s, type, data, s->read_enabled ? 40 : 32, 0);
    if (!result && s->read_enabled) s->read_advertised_ack = s->read_ack;
    return result;
}
static int control24(ub_stream *s, unsigned type, uint64_t a) {
    unsigned char data[24];
    memcpy(data, s->session, 16);
    put64(data + 16, a);
    return queue(s, type, data, sizeof(data), 0);
}
void ub_config_default(ub_config *c) {
    memset(c, 0, sizeof(*c));
    c->frame_size = 0;
    c->slots = UB_DEFAULT_SLOTS;
    c->handshake_ms = UB_DEFAULT_HANDSHAKE;
    c->drain_ms = UB_DEFAULT_DRAIN;
    c->retire_ms = UB_DEFAULT_RETIRE;
}
static int add_fd(ub_stream *s, int fd) {
    struct epoll_event ev = {0};
    ev.events = EPOLLIN;
    ev.data.fd = fd;
    int result = epoll_ctl(s->epfd, EPOLL_CTL_ADD, fd, &ev);
    if (!result && fd == s->fd) s->control_events = ev.events;
    return result;
}
int ub_stream_adopt_event_fd(ub_stream *s, int epfd) {
    if (!owner(s)) return -1;
    if (s->closing || s->retire_requested || s->saved_errno) {
        errno = EINVAL;
        return -1;
    }
    /* The SDK owns an empty epoll already registered by its caller. Keep that
     * open file description, and retain our own reference for retirement. Do
     * not replace its integer fd with dup2: outer epoll watches the old open
     * file description, not the integer subsequently installed there. */
    int retained = fcntl(epfd, F_DUPFD_CLOEXEC, 0);
    if (retained < 0) return -1;
    int fds[6] = {s->fd, s->wakefd};
    unsigned count = 2, added = 0;
    for (int i = 0; i < s->provider_fd_count; i++) fds[count++] = s->provider_fds[i];
    for (; added < count; added++) {
        struct epoll_event event = {.events = added ? EPOLLIN : s->control_events, .data.fd = fds[added]};
        if (epoll_ctl(retained, EPOLL_CTL_ADD, fds[added], &event) < 0) {
            int saved = errno;
            while (added) epoll_ctl(retained, EPOLL_CTL_DEL, fds[--added], NULL);
            close(retained);
            errno = saved;
            return -1;
        }
    }
    /* Original subscriptions survive every failure above. Success transfers
     * them only after all new watches exist, preserving queued LT readiness. */
    close(s->epfd);
    s->epfd = retained;
    return 0;
}
static void release_sources(ub_stream *s, unsigned slot) {
    if (!s->tx_sources) return;
    ub_source_slot *lease = &s->tx_sources[slot];
    while (lease->count) {
        unsigned i = --lease->count;
        ub_source_ref ref = lease->owners[i];
        /* Free may now run, but the source allocator still owns the pin until
         * the following unpin. Both happen only after completion/retirement. */
        ref.release(ref.object);
        ub_registered_unpin(&lease->spans[i]);
        s->source_pins--;
        memset(&lease->owners[i], 0, sizeof(lease->owners[i]));
    }
}
static void release_heap(ub_stream *s) {
    for (unsigned i = 0; i < s->slots; ++i) release_sources(s, i);
    if (s->read_pin.allocation) ub_registered_unpin(&s->read_pin);
    ub_prof_cancel(UB_PROF_READ_TO_CQ, s->read_prof);
    free(s->tx_sources);
    prof_cancel_stream(s);
    if (s->fd >= 0) close(s->fd);
    if (s->epfd >= 0) close(s->epfd);
    if (s->wakefd >= 0) close(s->wakefd);
    free(s->rx);
    free(s->out);
    free(s->in_body);
    init_token_release(s->init_token);
    free(s);
}
static void quarantine(ub_stream *s) {
    prof_cancel_stream(s);
    STATS_ADD(connections_quarantined, 1);
    UB_LOG(UB_LOG_WARNING, s->log_id, "quarantine", "terminal=%d retired=%d retained_bytes=%zu",
           s->retire_failed, s->retired, ub_stream_memory_usage(s));
    pid_t unset = 0;
    atomic_compare_exchange_strong(&quarantine_owner, &unset, getpid());
    if (s->fd >= 0) {
        close(s->fd);
        s->fd = -1;
    }
    if (s->epfd >= 0) {
        close(s->epfd);
        s->epfd = -1;
    }
    if (s->wakefd >= 0) {
        close(s->wakefd);
        s->wakefd = -1;
    }
    atomic_fetch_add(&retained_bytes, ub_stream_memory_usage(s));
    ub_stream *head = atomic_load(&retained_streams);
    do {
        s->quarantine_next = head;
    } while (!atomic_compare_exchange_weak(&retained_streams, &head, s));
}
static ub_stream *stream_create(int fd, int server, const ub_config *input, char *err, size_t en, ub_init_token *token) {
    if (ub_prof_init(err, en)) return NULL;
    STATS_ADD(connections_started, 1);
    uint64_t log_id = ub_log_next_id();
    ub_config c;
    ub_config_default(&c);
    if (input) {
        c = *input;
        if (!c.slots) c.slots = UB_DEFAULT_SLOTS;
        if (!c.handshake_ms) c.handshake_ms = UB_DEFAULT_HANDSHAKE;
        if (!c.drain_ms) c.drain_ms = UB_DEFAULT_DRAIN;
        if (!c.retire_ms) c.retire_ms = UB_DEFAULT_RETIRE;
    }
    if (en) err[0] = 0;
    ub_resource_config resources;
    if (ub_resource_config_read(&resources, err, en))
        return NULL;
    if (c.data_mode == UB_DATA_ENV)
        c.data_mode = resources.data_mode;
    if (c.data_mode != UB_DATA_SEND && c.data_mode != UB_DATA_WRITE) {
        errno = EINVAL;
        if (en)
            snprintf(err, en, "invalid URMA data mode");
        return NULL;
    }
    if (resources.write_post_bytes && c.data_mode != UB_DATA_WRITE) {
        errno = EINVAL;
        if (en) snprintf(err, en, "KV_URMA_WRITE_POST_BYTES requires WRITE");
        return NULL;
    }
    if (c.data_mode == UB_DATA_WRITE) {
        if (!c.write_payload_bytes)
            c.write_payload_bytes = resources.write_payload_bytes;
        if (c.write_payload_bytes < 4096 ||
            c.write_payload_bytes > UB_WRITE_MAX_PAYLOAD ||
            resources.rx_replace) {
            errno = EINVAL;
            if (en)
                snprintf(err, en,
                         "WRITE requires payload 4096..2097152 "
                         "and RX_REPLACE=0");
            return NULL;
        }
        c.frame_size = c.write_payload_bytes;
    } else if (!c.frame_size)
        c.frame_size = c.tp_type == UB_TP_CTP ? UB_CTP_MAX_PAYLOAD : UB_DEFAULT_FRAME;
    if (!c.tx_post_batch) {
        const char *batch = getenv("KV_URMA_TX_POST_BATCH");
        if (!batch)
            c.tx_post_batch = 1;
        else {
            for (const char *p = batch; *p; p++) {
                if (*p < '0' || *p > '9' || c.tx_post_batch > UB_SEND_BATCH_MAX / 10) {
                    c.tx_post_batch = UB_SEND_BATCH_MAX + 1;
                    break;
                }
                c.tx_post_batch = c.tx_post_batch * 10 + (unsigned)(*p - '0');
            }
        }
    }
    if (!c.tx_post_batch || c.tx_post_batch > UB_SEND_BATCH_MAX) {
        STATS_ADD(connection_init_errors, 1);
        errno = EINVAL;
        if (en) snprintf(err, en, "KV_URMA_TX_POST_BATCH / tx_post_batch must be an integer from 1 to %u", UB_SEND_BATCH_MAX);
        return NULL;
    }
    if (c.credit_mode == UB_CREDIT_ENV) {
        const char *mode = getenv("KV_URMA_CREDIT_MODE");
        if (!mode || !strcmp(mode, "tcp"))
            c.credit_mode = UB_CREDIT_TCP;
        else if (!strcmp(mode, "piggyback"))
            c.credit_mode = UB_CREDIT_PIGGYBACK;
    }
    if (!c.rx_post_batch) {
        const char *batch = getenv("KV_URMA_RX_POST_BATCH");
        if (!batch)
            c.rx_post_batch = 1;
        else {
            for (const char *p = batch; *p; p++) {
                if (*p < '0' || *p > '9' || c.rx_post_batch > UB_RECV_BATCH_MAX / 10) {
                    c.rx_post_batch = UB_RECV_BATCH_MAX + 1;
                    break;
                }
                c.rx_post_batch = c.rx_post_batch * 10 + (unsigned)(*p - '0');
            }
        }
    }
    if (!c.rx_post_batch || c.rx_post_batch > UB_RECV_BATCH_MAX) {
        STATS_ADD(connection_init_errors, 1);
        errno = EINVAL;
        if (en) snprintf(err, en, "KV_URMA_RX_POST_BATCH / rx_post_batch must be an integer from 1 to %u", UB_RECV_BATCH_MAX);
        return NULL;
    }
    if ((c.credit_mode != UB_CREDIT_TCP && c.credit_mode != UB_CREDIT_PIGGYBACK) ||
        (c.credit_mode == UB_CREDIT_PIGGYBACK && c.frame_size <= UB_CREDIT_EXTENSION)) {
        STATS_ADD(connection_init_errors, 1);
        errno = EINVAL;
        if (en) snprintf(err, en, "KV_URMA_CREDIT_MODE must be tcp or piggyback; piggyback frame_size must exceed 16");
        return NULL;
    }
    if (fd < 0 || c.frame_size > (c.data_mode == UB_DATA_WRITE ? UB_WRITE_MAX_PAYLOAD : UB_MAX_PAYLOAD) ||
        c.slots > UB_MAX_SLOTS || c.tp_type > UB_TP_CTP || c.bonding > UB_BOND_STANDALONE_PORT ||
        (c.bonding == UB_BOND_STANDALONE_IODIE && c.tp_type != UB_TP_CTP) ||
        (c.data_mode != UB_DATA_WRITE && c.tp_type == UB_TP_CTP && c.frame_size > UB_CTP_MAX_PAYLOAD)) {
        STATS_ADD(connection_init_errors, 1);
        errno = EINVAL;
        if (en)
            snprintf(err, en, "invalid URMA profile/frame/slot configuration");
        UB_LOG(UB_LOG_ERROR, log_id, "create_error", "errno=%d reason=invalid profile/frame/slot configuration",
               EINVAL);
        return NULL;
    }
    ub_stream *s = calloc(1, sizeof(*s));
    if (!s) {
        STATS_ADD(connection_init_errors, 1);
        UB_LOG(UB_LOG_ERROR, log_id, "create_error", "errno=%d reason=stream allocation failed", errno);
        return NULL;
    }
    s->owner = getpid();
    s->repost_notify_enabled = 1; /* Provider default until READY advertises a window. */
    s->init_token = token;
    if (token) atomic_fetch_add_explicit(&token->refs, 1, memory_order_relaxed);
    s->log_id = log_id;
    UB_LOG(UB_LOG_INFO, log_id, "create", "role=%s provider=%s device=%.63s eid_index=%u tp=%u bonding=%u frame=%u slots=%u handshake_ms=%u drain_ms=%u retire_ms=%u tx_post_batch=%u credit_mode=%s rx_post_batch=%u",
           server ? "server" : "client", ub_provider_name(), c.device ? c.device : "auto", c.eid_index, c.tp_type,
           c.bonding, c.frame_size, c.slots, c.handshake_ms, c.drain_ms, c.retire_ms, c.tx_post_batch,
           c.credit_mode == UB_CREDIT_PIGGYBACK ? "piggyback" : "tcp", c.rx_post_batch);
    s->fd = fd;
    s->epfd = s->wakefd = -1;
    s->server = !!server;
    s->frame_size = c.frame_size;
    s->credit_mode = c.credit_mode;
    s->data_mode = c.data_mode;
    s->write_post_bytes = resources.write_post_bytes;
    s->wire_version = c.credit_mode == UB_CREDIT_PIGGYBACK ? UB_VERSION_PIGGYBACK : UB_VERSION;
    if (s->data_mode == UB_DATA_WRITE)
        s->wire_version = c.credit_mode == UB_CREDIT_PIGGYBACK ? UB_VERSION_WRITE_PIGGYBACK : UB_VERSION_WRITE;
    const char *read_mode = getenv("KV_URMA_READ_RENDEZVOUS");
    if (read_mode && strcmp(read_mode, "0") && strcmp(read_mode, "1")) {
        errno = EINVAL;
        goto error;
    }
    s->read_enabled = read_mode && !strcmp(read_mode, "1");
    if (s->read_enabled) {
        if (s->data_mode != UB_DATA_WRITE || c.slots < 2) {
            errno = EINVAL;
            goto error;
        }
        s->wire_version = c.credit_mode == UB_CREDIT_PIGGYBACK ? UB_VERSION_READ_PIGGYBACK : UB_VERSION_READ;
    }
    s->header_size = UB_FRAME_HEADER + (c.credit_mode == UB_CREDIT_PIGGYBACK ? UB_CREDIT_EXTENSION : 0) + (s->read_enabled ? 8 : 0);
    s->slots = c.slots;
    for (unsigned i = 0; i < s->slots; i++) s->tx_free[i / 64u] |= UINT64_C(1) << (i % 64u);
    s->handshake_ms = c.handshake_ms;
    s->drain_ms = c.drain_ms;
    s->retire_ms = c.retire_ms;
    s->tx_timeout_ms = c.tx_timeout_ms;
    s->tx_post_batch = c.tx_post_batch;
    s->rx_post_batch = c.rx_post_batch;
    /* Match the native CQ capacity upper bound; mock uses no more entries. */
    unsigned cq_depth = 1;
    while (cq_depth < c.slots * 2 + 4) cq_depth <<= 1;
    s->tx_drain_batches = (cq_depth + UB_COMPLETION_BUDGET - 1) / UB_COMPLETION_BUDGET;
    s->profile = ub_provider_profile(&c);
    s->started = now_ms();
    s->out_capacity = c.slots * 2 + UB_CONTROL_RESERVE;
    s->rx = calloc(c.slots, sizeof(*s->rx));
    s->out = calloc(s->out_capacity, sizeof(*s->out));
    s->in_capacity = c.frame_size + UB_FRAME_HEADER;
    if (s->in_capacity < UB_CONTROL_MAX)
        s->in_capacity = UB_CONTROL_MAX;
    s->in_body = malloc(s->in_capacity);
    if (!s->rx || !s->out || !s->in_body) goto error;
    s->epfd = epoll_create1(EPOLL_CLOEXEC);
    s->wakefd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (s->epfd < 0 || s->wakefd < 0 || nonblock(fd) || add_fd(s, fd) || add_fd(s, s->wakefd)) goto error;
    size_t off = 0;
    while (off < sizeof(s->nonce)) {
        ssize_t n = getrandom(s->nonce + off, sizeof(s->nonce) - off, 0);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) goto error;
        off += (size_t)n;
    }
    s->provider = ub_provider_create(&c, mock_send, s, err, en, log_id);
    if (!s->provider) goto error;
    s->source_sge_capacity = ub_provider_source_sge_capacity(s->provider);
    if (s->source_sge_capacity >= 2) {
        s->tx_sources = calloc(s->slots, sizeof(*s->tx_sources));
        if (!s->tx_sources) goto error;
    }
    int count = ub_provider_fds(s->provider, s->provider_fds, 4);
    if (count < 0 || count > 4) goto error;
    for (int i = 0; i < count; i++) {
        if (add_fd(s, s->provider_fds[i])) goto error;
        s->provider_fd_count++;
    }
    unsigned char hello[32];
    put32(hello, s->profile);
    put32(hello + 4, c.frame_size);
    put32(hello + 8, c.slots);
    put32(hello + 12, (unsigned)s->server);
    memcpy(hello + 16, s->nonce, 16);
    if (queue(s, UB_MSG_HELLO, hello, sizeof(hello), 0)) goto error;
    /* The initial HELLO has not tried its socket yet, so it has no EPOLLOUT
     * watch. Publish a real event before handing the stream to its owner. */
    wake(s);
    if (!s->wake_pending) goto error;
    s->created = 1;
    STATS_ADD(connections_created, 1);
    UB_LOG(UB_LOG_INFO, s->log_id, "created", "profile=%u provider_fds=%d hello_queued=1", s->profile, s->provider_fd_count);
    return s;
error: {
    int saved_errno = errno ? errno : EIO;
    STATS_ADD(connection_init_errors, 1);
    if (en && !err[0]) snprintf(err, en, "URMA initialization: %s", strerror(errno ? errno : ENOMEM));
    UB_LOG(UB_LOG_ERROR, s->log_id, "create_error", "errno=%d reason=%.255s", errno, en ? err : "initialization failed");
    s->fd = -1;
    if (s->provider && ub_provider_destroy(s->provider))
        quarantine(s);
    else
        release_heap(s);
    errno = saved_errno;
    return NULL;
}
}
ub_stream *ub_stream_create(int fd, int server, const ub_config *input, char *err, size_t en) {
    return stream_create(fd, server, input, err, en, NULL);
}

struct ub_stream_init {
    pid_t owner;
    int fd, notifyfd, server, cancelled, done, taken, saved_errno, completed;
    uint64_t log_id, started;
    unsigned refs;
    ub_config config;
    char *device;
    char error[256];
    ub_stream *stream;
    ub_init_token *token;
    struct ub_stream_init *next;
};
static pthread_mutex_t init_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t init_condition = PTHREAD_COND_INITIALIZER;
static _Atomic pid_t init_owner;
static pthread_t init_thread;
static int init_started;
static ub_stream_init *init_head, **init_tail = &init_head;

static void init_unref(ub_stream_init *task) {
    if (--task->refs) return;
    if (task->fd >= 0) close(task->fd);
    close(task->notifyfd);
    init_token_release(task->token);
    free(task->device);
    free(task);
}
static void init_enqueue(ub_stream_init *task) {
    task->next = NULL;
    *init_tail = task;
    init_tail = &task->next;
    STATS_ADD(init_tasks_queued, 1);
    pthread_cond_signal(&init_condition);
}
static void *init_worker(void *unused) {
    (void)unused;
    for (;;) {
        pthread_mutex_lock(&init_lock);
        while (!init_head) pthread_cond_wait(&init_condition, &init_lock);
        ub_stream_init *task = init_head;
        init_head = task->next;
        if (!init_head) init_tail = &init_head;
        STATS_ADD(init_tasks_queued, -1);
        STATS_ADD(init_tasks_running, 1);
        int cancelled = task->cancelled;
        ub_stream *stream = task->stream;
        task->stream = NULL;
        pthread_mutex_unlock(&init_lock);
        UB_LOG(UB_LOG_INFO, task->log_id, "init_run", "cancelled=%d queue_ms=%llu", cancelled,
               (unsigned long long)(now_ms() - task->started));

        char error[256] = {0};
        int code = 0;
        if (!cancelled) {
            errno = 0;
            stream = stream_create(task->fd, task->server, &task->config, error, sizeof(error), task->token);
            if (!stream) code = errno ? errno : EIO;
        }
        pthread_mutex_lock(&init_lock);
        if (stream) task->fd = -1; /* Ownership is now solely the stream's. */
        cancelled = task->cancelled;
        pthread_mutex_unlock(&init_lock);
        if (cancelled && stream) {
            /* Destructive provider calls remain on the retirement worker.
             * If DMA cannot yet be proven stopped, quarantine retains the
             * admission token along with the complete resource closure. */
            ub_stream_begin_close(stream, 0);
            ub_stream_destroy(stream);
            stream = NULL;
        }
        pthread_mutex_lock(&init_lock);
        /* Cancellation may have raced the preceding unlocked retirement.
         * Requeue its result, without publishing it to the caller. */
        if (task->cancelled && !cancelled && stream) {
            task->stream = stream;
            STATS_ADD(init_tasks_running, -1);
            init_enqueue(task);
            pthread_mutex_unlock(&init_lock);
            continue;
        }
        task->stream = stream;
        task->saved_errno = task->cancelled ? ECANCELED : code;
        snprintf(task->error, sizeof(task->error), "%s", task->cancelled ? "URMA initialization cancelled" : error);
        task->done = 1;
        STATS_ADD(init_tasks_running, -1);
        if (!task->completed) {
            task->completed = 1;
            STATS_ADD(init_tasks_completed, 1);
        }
        UB_LOG(task->saved_errno ? UB_LOG_WARNING : UB_LOG_INFO, task->log_id, "init_result",
               "errno=%d elapsed_ms=%llu stream_id=%llu", task->saved_errno,
               (unsigned long long)(now_ms() - task->started), (unsigned long long)(stream ? stream->log_id : 0));
        uint64_t one = 1;
        ssize_t n;
        do {
            n = write(task->notifyfd, &one, sizeof(one));
        } while (n < 0 && errno == EINTR);
        init_unref(task);
        pthread_mutex_unlock(&init_lock);
    }
    return NULL;
}
ub_stream_init *ub_stream_create_start(int fd, int server, const ub_config *config, char *error, size_t error_size) {
    if (error && error_size) error[0] = '\0';
    pid_t unset = 0;
    atomic_compare_exchange_strong_explicit(&init_owner, &unset, getpid(), memory_order_acq_rel, memory_order_acquire);
    if (atomic_load_explicit(&init_owner, memory_order_acquire) != getpid()) {
        errno = ECHILD;
        goto fail;
    }
    if (ub_prof_init(error, error_size)) {
        STATS_ADD(init_tasks_rejected, 1);
        return NULL; /* Admission and fd ownership have not transferred. */
    }
    if (fd < 0) {
        errno = EINVAL;
        goto fail;
    }
    unsigned admitted = atomic_load_explicit(&init_admitted, memory_order_relaxed);
    do {
        if (admitted >= UB_INIT_LIMIT) {
            errno = EAGAIN;
            goto fail;
        }
    } while (!atomic_compare_exchange_weak_explicit(&init_admitted, &admitted, admitted + 1, memory_order_relaxed, memory_order_relaxed));
    ub_stream_init *task = calloc(1, sizeof(*task));
    ub_init_token *token = malloc(sizeof(*token));
    if (!task || !token) {
        free(task);
        free(token);
        atomic_fetch_sub_explicit(&init_admitted, 1, memory_order_relaxed);
        errno = ENOMEM;
        goto fail;
    }
    atomic_init(&token->refs, 1);
    task->token = token;
    task->refs = 1;
    task->fd = -1;
    task->notifyfd = -1;
    task->owner = getpid();
    task->log_id = ub_log_next_id();
    task->started = now_ms();
    task->server = server;
    ub_config_default(&task->config);
    if (config) task->config = *config;
    if (task->config.device) {
        task->device = strdup(task->config.device);
        if (!task->device) goto free_task;
        task->config.device = task->device;
    }
    task->notifyfd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (task->notifyfd < 0) goto free_task;
    pthread_mutex_lock(&init_lock);
    if (!init_started) {
        pthread_attr_t attr;
        int rc = pthread_attr_init(&attr);
        if (!rc) {
            size_t stack = 256 * 1024;
            if (stack < (size_t)PTHREAD_STACK_MIN) stack = (size_t)PTHREAD_STACK_MIN;
            rc = pthread_attr_setstacksize(&attr, stack);
            if (!rc) rc = pthread_create(&init_thread, &attr, init_worker, NULL);
            pthread_attr_destroy(&attr);
        }
        if (rc) {
            pthread_mutex_unlock(&init_lock);
            errno = rc;
            goto free_task;
        }
        init_started = 1; /* Process lifetime worker; no application callbacks. */
    }
    task->fd = fd;
    task->refs++; /* Queue/worker ownership. */
    STATS_ADD(init_tasks_started, 1);
    UB_LOG(UB_LOG_INFO, task->log_id, "init_queued", "role=%s admitted=%u limit=%u", server ? "server" : "client",
           atomic_load_explicit(&init_admitted, memory_order_relaxed), UB_INIT_LIMIT);
    init_enqueue(task);
    pthread_mutex_unlock(&init_lock);
    return task;
free_task: {
    int saved = errno ? errno : ENOMEM;
    init_unref(task);
    errno = saved;
}
fail:
    STATS_ADD(init_tasks_rejected, 1);
    if (error && error_size) snprintf(error, error_size, "URMA initialization admission: %s", strerror(errno));
    return NULL;
}
int ub_stream_create_fd(const ub_stream_init *task) {
    if (!task || task->owner != getpid()) {
        errno = ECHILD;
        return -1;
    }
    return task->notifyfd;
}
int ub_stream_create_poll(ub_stream_init *task, ub_stream **stream, char *error, size_t error_size) {
    if (stream) *stream = NULL;
    if (!task || task->owner != getpid() || !stream) {
        errno = task && task->owner != getpid() ? ECHILD : EINVAL;
        return -1;
    }
    pthread_mutex_lock(&init_lock);
    if (!task->done) {
        pthread_mutex_unlock(&init_lock);
        return 0;
    }
    int code = task->taken ? EALREADY : task->saved_errno;
    if (!code && task->stream) {
        *stream = task->stream;
        task->stream = NULL;
        task->taken = 1;
        init_token_release((*stream)->init_token);
        (*stream)->init_token = NULL;
    } else {
        if (!code) code = EIO;
        if (error && error_size) snprintf(error, error_size, "%s", task->error[0] ? task->error : strerror(code));
    }
    pthread_mutex_unlock(&init_lock);
    if (code) errno = code;
    return code ? -1 : 1;
}
/* init_lock is held. Worker ownership protects tasks after caller detachment. */
static void init_abort(ub_stream_init *task) {
    if (task->taken || task->cancelled || (task->done && !task->stream)) return;
    task->cancelled = 1;
    STATS_ADD(init_tasks_cancelled, 1);
    UB_LOG(UB_LOG_INFO, task->log_id, "init_cancel", "completed=%d elapsed_ms=%llu", task->completed,
           (unsigned long long)(now_ms() - task->started));
    if (task->fd >= 0) shutdown(task->fd, SHUT_RDWR);
    if (task->done) {
        if (task->stream) {
            task->done = 0;
            task->refs++;
            init_enqueue(task);
        } else {
            task->saved_errno = ECANCELED;
            snprintf(task->error, sizeof(task->error), "URMA initialization cancelled");
        }
    }
}
void ub_stream_create_abort(ub_stream_init *task) {
    if (!task || task->owner != getpid()) return;
    pthread_mutex_lock(&init_lock);
    init_abort(task);
    pthread_mutex_unlock(&init_lock);
}
void ub_stream_create_cancel(ub_stream_init *task) {
    if (!task || task->owner != getpid()) return;
    pthread_mutex_lock(&init_lock);
    init_abort(task);
    init_unref(task);
    pthread_mutex_unlock(&init_lock);
}
static int valid_session(ub_stream *s, size_t n, size_t expected) {
    return n == expected && s->hello_received && !memcmp(s->session, s->in_body, 16);
}
static void offer_release(ub_stream *s, unsigned slot) {
    if (!s->offer_id[slot] || !s->offer_local_done[slot] || s->offer_id[slot] > s->read_peer_ack) return;
    unsigned index = s->tx_buffer[slot] - 1;
    if (index >= UB_TX_POOL_MAX || !s->tx_buffer_refs[index]) {
        fail(s, EPROTO, "READ source reference mismatch");
        return;
    }
    s->tx_buffer_refs[index]--;
    s->tx_buffer[slot] = 0;
    s->offer_id[slot] = 0;
    s->offer_mock_requested[slot] = 0;
    s->offer_local_done[slot] = 0;
    s->tx_busy[slot] = 0;
    s->tx_free[slot / 64u] |= UINT64_C(1) << (slot % 64u);
    s->tx_busy_count--;
    s->pending_bytes -= s->tx_length[slot];
    s->tx_length[slot] = 0;
    s->tx_started[slot] = 0;
    s->tx_deadline_drains[slot] = 0;
    STATS_ADD(read_source_acks, 1);
}
static int read_acknowledge(ub_stream *s, uint64_t ack) {
    if (ack > s->read_sent) return -1;
    if (ack <= s->read_peer_ack) return 0;
    s->read_peer_ack = ack;
    for (unsigned i = 0; i < s->slots; i++) offer_release(s, i);
    return s->saved_errno ? -1 : 0;
}
static int grant(ub_stream *s, uint64_t slots, uint64_t bytes) {
    uint64_t initial = (uint64_t)s->peer_slots * s->payload_size;
    /* TCP and DATA can deliver cumulative snapshots out of order in v2.
     * Ignore wholly older snapshots, but never accept a crossed tuple as old:
     * a successful repost increases both counters together. Preserve v1. */
    if (s->credit_mode == UB_CREDIT_PIGGYBACK &&
        ((slots < s->peer_slot_grant) != (bytes < s->peer_byte_grant) ||
         (slots > s->peer_slot_grant) != (bytes > s->peer_byte_grant))) return -1;
    if (slots < s->peer_slot_grant || bytes < s->peer_byte_grant) return 0;
    if (slots < s->sent_frames || bytes < s->sent_bytes || slots - s->sent_frames > s->peer_slots ||
        bytes - s->sent_bytes > initial) return -1;
    s->peer_slot_grant = slots;
    s->peer_byte_grant = bytes;
    if (s->prof_credit_blocked && slots > s->sent_frames && bytes > s->sent_bytes) {
        ub_prof_end(UB_PROF_CREDIT_BLOCKED, s->credit_prof);
        s->credit_prof = 0;
        s->prof_credit_blocked = 0;
    }
    return 0;
}
static int message(ub_stream *s) {
    unsigned char *b = s->in_body;
    size_t n = s->in_length;
    switch (s->in_type) {
    case UB_MSG_HELLO: {
        if (s->hello_received || n != 32 || get32(b) != s->profile || get32(b + 12) != (unsigned)!s->server) return -1;
        s->peer_slots = get32(b + 8);
        unsigned peer_frame = get32(b + 4);
        if (!s->peer_slots || s->peer_slots > UB_MAX_SLOTS || !peer_frame ||
            peer_frame > (s->data_mode == UB_DATA_WRITE ? UB_WRITE_MAX_PAYLOAD : UB_MAX_PAYLOAD))
            return -1;
        s->peer_frame_size = peer_frame;
        unsigned capacity = peer_frame < s->frame_size ? peer_frame : s->frame_size;
        unsigned extension = s->header_size - UB_FRAME_HEADER;
        if (capacity <= extension) return -1;
        s->payload_size = capacity - extension;
        s->tx_payload_size = s->payload_size;
        if (s->data_mode == UB_DATA_WRITE && s->write_post_bytes &&
            s->tx_payload_size > s->write_post_bytes - extension)
            s->tx_payload_size = s->write_post_bytes - extension;

        for (unsigned i = 0; i < 16; i++) s->session[i] = s->nonce[i] ^ b[16 + i];
        s->hello_received = 1;
        UB_LOG(UB_LOG_INFO, s->log_id, "hello_received", "profile=%u peer_frame=%u peer_slots=%u payload=%u",
               s->profile, peer_frame, s->peer_slots, s->payload_size);
        s->slot_grant = s->slots;
        s->byte_grant = (uint64_t)s->slots * s->payload_size;
        unsigned char endpoint[UB_ENDPOINT_SIZE];
        ub_provider_endpoint(s->provider, endpoint);
        if (queue(s, UB_MSG_ENDPOINT, endpoint, sizeof(endpoint), 0))
            return -1;
        if (s->data_mode == UB_DATA_WRITE) {
            unsigned char window[UB_WRITE_WINDOW_SIZE];
            if (ub_provider_window(s->provider, window))
                return -1;
            if (queue(s, UB_MSG_WRITE_WINDOW, window, sizeof(window), 0)) return -1;
            if (s->read_enabled) {
                if (!ub_provider_read_supported(s->provider) || ub_provider_read_window(s->provider, window)) return -1;
                return queue(s, UB_MSG_READ_WINDOW, window, sizeof(window), 0);
            }
            return 0;
        }
        return 0;
    }
    case UB_MSG_ENDPOINT:
        if (!s->hello_received || s->endpoint_received || n != UB_ENDPOINT_SIZE) return -1;
        s->endpoint_received = 1;
        UB_LOG(UB_LOG_INFO, s->log_id, "endpoint_received", "profile=%u", s->profile);
        return ub_provider_connect(s->provider, b);
    case UB_MSG_WRITE_WINDOW:
        if (s->data_mode != UB_DATA_WRITE || !s->endpoint_received || s->write_window_received || s->peer_ready ||
            n != UB_WRITE_WINDOW_SIZE || get32(b + 8) != s->peer_frame_size + UB_FRAME_HEADER ||
            get32(b + 12) != s->peer_slots)
            return -1;
        if (ub_provider_import_window(s->provider, b))
            return -1;
        s->write_window_received = 1;
        return 0;
    case UB_MSG_READ_WINDOW:
        if (!s->read_enabled || !s->endpoint_received || s->read_window_received || s->peer_ready || n != UB_WRITE_WINDOW_SIZE) return -1;
        if (ub_provider_import_read_window(s->provider, b)) return -1;
        s->read_window_received = 1;
        return 0;
    case UB_MSG_READY:
        if (!s->endpoint_received || s->peer_ready || !valid_session(s, n, s->read_enabled ? 40 : 32) ||
            (s->read_enabled && (!s->read_window_received || get64(b + 32))) ||
            get64(b + 16) != s->peer_slots || get64(b + 24) != (uint64_t)s->peer_slots * s->payload_size) return -1;
        if (grant(s, get64(b + 16), get64(b + 24))) return -1;
        s->peer_ready = 1;
        UB_LOG(UB_LOG_INFO, s->log_id, "peer_ready", "slot_grant=%" PRIu64 " byte_grant=%" PRIu64,
               s->peer_slot_grant, s->peer_byte_grant);
        return 0;
    case UB_MSG_CREDIT:
        if (!s->peer_ready || !valid_session(s, n, s->read_enabled ? 40 : 32)) return -1;
        if (s->read_enabled && read_acknowledge(s, get64(b + 32))) return -1;
        return grant(s, get64(b + 16), get64(b + 24));
    case UB_MSG_FIN:
        if (!s->peer_ready || !valid_session(s, n, 24) || s->fin_received || get64(b + 16) < s->received_bytes) return -1;
        s->fin_received = 1;
        if (s->data_mode == UB_DATA_WRITE)
            ub_provider_peer_quiesced(s->provider);
        update_repost_notify(s);
        s->remote_fin = get64(b + 16);
        UB_LOG(UB_LOG_INFO, s->log_id, "fin_received", "offset=%" PRIu64 " rx=%" PRIu64 " delivered=%" PRIu64,
               s->remote_fin, s->received_bytes, s->consumed_bytes);
        return 0;
    case UB_MSG_FIN_ACK:
        if (!s->fin_sent || !valid_session(s, n, 24) || get64(b + 16) != s->sent_bytes) return -1;
        s->fin_acked = 1;
        if (s->data_mode == UB_DATA_WRITE)
            ub_provider_peer_quiesced(s->provider);
        UB_LOG(UB_LOG_INFO, s->log_id, "fin_ack_received", "tx=%" PRIu64 " pending=%zu", s->sent_bytes, s->pending_bytes);
        return 0;
    case UB_MSG_MOCK_READ_REQUEST: {
        if (s->profile != UB_PROFILE_MOCK || !s->read_enabled || !s->established || n != 24) return -1;
        unsigned chunk = get32(b), offset = get32(b + 4), length = get32(b + 8);
        uint64_t id = get64(b + 16);
        if (get32(b + 12) || !id || id > s->read_sent || chunk >= ub_provider_tx_pool_count(s->provider) ||
            !length || offset > ub_provider_tx_pool_capacity(s->provider) || length > ub_provider_tx_pool_capacity(s->provider) - offset) return -1;
        unsigned found = s->slots;
        for (unsigned i = 0; i < s->slots; i++)
            if (s->offer_id[i] == id && s->tx_buffer[i] == chunk + 1) found = i;
        if (found == s->slots || s->offer_mock_requested[found] ||
            s->offer_offset[found] != offset || s->offer_length[found] != length) return -1;
        s->offer_mock_requested[found] = 1;
        return queue(s, UB_MSG_MOCK_READ_DATA, (char *)ub_provider_tx_pool_data(s->provider, chunk) + offset, length, 0);
    }
    case UB_MSG_MOCK_READ_DATA:
        if (s->profile != UB_PROFILE_MOCK || !s->read_active || s->read_done || n != s->read_length) return -1;
        return ub_provider_mock_read_complete(s->provider, s->read_tx_slot, b, n);
    case UB_MSG_DATA:
        if (s->profile != UB_PROFILE_MOCK || !s->local_ready || !s->peer_ready) return -1;
        return ub_provider_mock_receive(s->provider, b, n);
    default: return -1;
    }
}
static void input(ub_stream *s) {
    size_t bytes = 0;
    unsigned records = 0;
    /* Native carries only small controls on this level-triggered socket.
     * Parse a short read completely, including a buffer carried across the
     * record budget, without another recv solely to discover EAGAIN. A short
     * read does not prove the socket empty: bytes/EOF arriving meanwhile keep
     * the descriptor readable for the next turn. Mock DATA retains draining. */
    int short_buffer = s->profile != UB_PROFILE_MOCK && s->in_buffer_start < s->in_buffer_end &&
                       s->in_buffer_end < sizeof(s->in_buffer);
    while (!s->saved_errno && !s->control_eof && bytes < UB_PROGRESS_BYTES && records < UB_PROGRESS_RECORDS) {
        if (s->in_buffer_start == s->in_buffer_end) {
            if (short_buffer) break;
            s->in_buffer_start = s->in_buffer_end = 0;
            size_t space = sizeof(s->in_buffer);
            if (space > UB_PROGRESS_BYTES - bytes) space = UB_PROGRESS_BYTES - bytes;
            STATS_ADD(control_read_calls, 1);
            ub_prof_token sample = ub_prof_begin(UB_PROF_CONTROL_READ);
            ssize_t n = recv(s->fd, s->in_buffer, space, 0);
            ub_prof_end(UB_PROF_CONTROL_READ, sample);
            if (n < 0) {
                if (errno == EINTR) continue;
                if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                fail(s, errno, "control receive failed");
                break;
            }
            if (!n) {
                s->control_eof = 1;
                UB_LOG(UB_LOG_INFO, s->log_id, "control_eof", "fin_sent=%d fin_acked=%d fin_received=%d fin_ack_sent=%d rx=%" PRIu64 " delivered=%" PRIu64 " pending=%zu partial_header=%zu partial_body=%zu",
                       s->fin_sent, s->fin_acked, s->fin_received, s->fin_ack_sent, s->received_bytes, s->consumed_bytes,
                       s->pending_bytes, s->in_header_used, s->in_used);
                /* Buffered records are parsed before observing EOF. CQ records
                 * may still arrive after the final control record; validate
                 * drain after processing them without spinning on this EOF. */
                del_control(s);
                break;
            }
            s->in_buffer_end = (size_t)n;
            short_buffer = s->profile != UB_PROFILE_MOCK && (size_t)n < space;
            STATS_ADD(tcp_rx_bytes, n);
        }
        int header = s->in_header_used < UB_RECORD_HEADER;
        void *dst = header ? (void *)(s->in_header + s->in_header_used) : (void *)(s->in_body + s->in_used);
        size_t need = header ? UB_RECORD_HEADER - s->in_header_used : s->in_length - s->in_used;
        size_t n = s->in_buffer_end - s->in_buffer_start;
        if (n > need) n = need;
        if (n > UB_PROGRESS_BYTES - bytes) n = UB_PROGRESS_BYTES - bytes;
        memcpy(dst, s->in_buffer + s->in_buffer_start, n);
        s->in_buffer_start += n;
        /* Charge bytes parsed, including carry-over from a previous call, so
         * both byte and record budgets bound work independently of recv size. */
        bytes += n;
        if (header) {
            s->in_header_used += n;
            if (s->in_header_used < UB_RECORD_HEADER) continue;
            s->in_length = get32(s->in_header);
            s->in_type = get16(s->in_header + 4);
            size_t limit = (s->in_type == UB_MSG_DATA || s->in_type == UB_MSG_MOCK_READ_DATA) ? s->frame_size + UB_FRAME_HEADER : UB_CONTROL_MAX;
            if (get16(s->in_header + 6) != s->wire_version) {
                fail(s, EPROTO, "URMA credit mode / wire version mismatch; configure both peers identically");
                break;
            }
            if (!s->in_length || s->in_length > limit) {
                fail(s, EPROTO, "invalid control frame length or version");
                break;
            }
        } else {
            s->in_used += n;
            if (s->in_used == s->in_length) {
                if (message(s)) {
                    fail(s, EPROTO, "invalid handshake, profile, credit or frame");
                    break;
                }
                if (s->in_type == UB_MSG_DATA)
                    STATS_ADD(mock_rx_records, 1);
                else
                    STATS_ADD(control_rx_records, 1);
                UB_LOG(UB_LOG_DEBUG, s->log_id, "control_rx", "type=%u bytes=%zu", s->in_type, s->in_length + UB_RECORD_HEADER);
                s->in_header_used = s->in_used = s->in_length = 0;
                records++;
            }
        }
    }
    if (bytes >= UB_PROGRESS_BYTES || records >= UB_PROGRESS_RECORDS) wake(s);
}
/* A nonzero attempt limit is used only by the read-tail control fast path.
 * Normal progress keeps its existing byte budget and EINTR retry behavior. */
static void output_limited(ub_stream *s, unsigned attempts) {
    size_t budget = UB_PROGRESS_BYTES;
    unsigned sent = 0;
    while (s->out_count && budget && !s->saved_errno) {
        if (attempts && sent++ == attempts) break;
        ub_out *o = &s->out[s->out_head];
        struct iovec iov[2];
        int count = 0;
        if (o->offset < UB_RECORD_HEADER) {
            iov[count].iov_base = o->header + o->offset;
            iov[count++].iov_len = UB_RECORD_HEADER - o->offset;
        }
        size_t body_off = o->offset > UB_RECORD_HEADER ? o->offset - UB_RECORD_HEADER : 0;
        if (body_off < o->length) {
            iov[count].iov_base = (void *)(o->data + body_off);
            iov[count++].iov_len = o->length - body_off;
        }
        struct msghdr msg = {0};
        msg.msg_iov = iov;
        msg.msg_iovlen = (size_t)count;
        STATS_ADD(control_send_calls, 1);
        ub_prof_token sample = ub_prof_begin(UB_PROF_CONTROL_WRITE);
        ssize_t n = sendmsg(s->fd, &msg, MSG_NOSIGNAL);
        ub_prof_end(UB_PROF_CONTROL_WRITE, sample);
        if (n < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            fail(s, errno, "control send failed");
            break;
        }
        if (!n) break;
        STATS_ADD(tcp_tx_bytes, n);
        o->offset += (size_t)n;
        budget = (size_t)n >= budget ? 0 : budget - (size_t)n;
        if (o->offset == UB_RECORD_HEADER + o->length) {
            UB_LOG(UB_LOG_DEBUG, s->log_id, "control_tx", "type=%u bytes=%zu", o->type, o->length + UB_RECORD_HEADER);
            if (o->type == UB_MSG_DATA)
                STATS_ADD(mock_tx_records, 1);
            else
                STATS_ADD(control_tx_records, 1);
            if (o->type == UB_MSG_DATA && ub_provider_mock_sent(s->provider, o->slot)) {
                fail(s, EIO, "mock completion overflow");
                break;
            }
            s->out_head = (s->out_head + 1) % s->out_capacity;
            s->out_count--;
        }
    }
    if (!s->saved_errno && mod_control(s)) fail(s, errno, "control event update failed");
}
static void output(ub_stream *s) {
    output_limited(s, 0);
}
/* Owner-only mirrors. An uncertain batch remains held until safe retirement. */
static void tx_hold(ub_stream *s, unsigned slot, unsigned bytes) {
    s->tx_busy[slot] = 1;
    s->tx_free[slot / 64u] &= ~(UINT64_C(1) << (slot % 64u));
    s->tx_busy_count++;
    s->tx_length[slot] = bytes;
}
int ub_stream_activity_snapshot_checked_pid(const ub_stream *s,
                                            pid_t current_pid,
                                            ub_stream_activity *out) {
    if (!stream_owner_pid(s, current_pid))
        return -1;
    if (!out) {
        errno = EINVAL;
        return -1;
    }
    *out = (ub_stream_activity){s->received_frames, s->tx_completions};
    return 0;
}
static void complete(ub_stream *s, const ub_completion *c, uint32_t prof_every, int completion_debug) {
    if (completion_debug)
        ub_log_event(UB_LOG_DEBUG, s->log_id, "completion", "receive=%d slot=%u length=%u error=%d",
                     c->receive, c->slot, c->length, c->error);
    if (c->error || c->slot >= s->slots) {
        fail(s, EIO, "URMA completion error");
        return;
    }
    if (!c->receive) {
        if (!s->tx_busy[c->slot]) {
            fail(s, EPROTO, "duplicate TX completion");
            return;
        }
        if (s->tx_is_read[c->slot]) {
            if (!s->read_active || s->read_done || c->slot != s->read_tx_slot || c->length != s->read_length) {
                fail(s, EPROTO, "READ completion mismatch");
                return;
            }
            if (s->read_direct && ub_registered_validate(&s->read_pin, ub_provider_source_context(s->provider))) {
                fail(s, ESTALE, "READ target epoch changed before completion; no command executed");
                return;
            }
            s->read_done = 1;
            STATS_ADD(read_completed_bytes, s->read_length);
            ub_prof_end(UB_PROF_READ_TO_CQ, s->read_prof);
            s->read_prof = 0;
            s->tx_is_read[c->slot] = 0;
            /* The target pin remains until the owner consumes or retires it. */
        } else if (s->offer_id[c->slot]) {
            if (s->offer_local_done[c->slot]) {
                fail(s, EPROTO, "duplicate READ offer completion");
                return;
            }
            s->offer_local_done[c->slot] = 1;
            s->tx_completions++;
            offer_release(s, c->slot);
            return;
        }
        release_sources(s, c->slot);
        s->tx_busy[c->slot] = 0;
        s->tx_free[c->slot / 64u] |= UINT64_C(1) << (c->slot % 64u);
        s->tx_busy_count--;
        if (s->tx_buffer[c->slot]) {
            unsigned index = s->tx_buffer[c->slot] - 1;
            if (index >= UB_TX_POOL_MAX || !s->tx_buffer_refs[index]) {
                fail(s, EPROTO, "registered TX reference mismatch");
                return;
            }
            s->tx_buffer_refs[index]--;
            s->tx_buffer[c->slot] = 0;
        }
        if (s->prof_slot_blocked) {
            ub_prof_end(UB_PROF_TX_SLOT_BLOCKED, s->slot_prof);
            s->slot_prof = 0;
            s->prof_slot_blocked = 0;
        }
        s->pending_bytes -= s->tx_length[c->slot];
        s->tx_length[c->slot] = 0;
        s->tx_started[c->slot] = 0;
        s->tx_deadline_drains[c->slot] = 0;
        s->tx_completions++;
        return;
    }
    unsigned char *b = ub_provider_rx(s->provider, c->slot);
    if (!s->local_ready || c->length < s->header_size || c->length > s->frame_size + UB_FRAME_HEADER ||
        get32(b) != UB_MAGIC || b[4] != s->wire_version || (b[5] != 1 && !(s->read_enabled && b[5] == 2)) || get16(b + 6) ||
        memcmp(b + 8, s->session, 16) || get16(b + 36) != s->header_size || get16(b + 38)) {
        fail(s, EPROTO, "invalid URMA data header");
        return;
    }
    uint32_t n = get32(b + 32);
    uint64_t offset = get64(b + 24);
    if (!n || n > s->payload_size || (b[5] == 1 ? n != c->length - s->header_size : (c->length < s->header_size + 20 || get32(b + s->header_size + 16) > 1024 || get32(b + s->header_size + 16) >= n || c->length != s->header_size + 20 + get32(b + s->header_size + 16))) || offset != s->received_bytes ||
        s->received_frames >= s->slot_grant || s->received_bytes > s->byte_grant ||
        n > s->byte_grant - s->received_bytes || UINT64_MAX - s->received_bytes < n ||
        (s->fin_received && n > s->remote_fin - s->received_bytes) || s->rx_count == s->slots) {
        fail(s, EPROTO, "invalid URMA sequence, length or receive credit");
        return;
    }
    /* Validate the complete DATA envelope before its credit can affect WRITE
     * readiness. DATA may precede peer READY on the independent control socket;
     * HELLO/local READY already established the bounds and session here. */
    if (s->credit_mode == UB_CREDIT_PIGGYBACK) {
        uint64_t old_slots = s->peer_slot_grant, old_bytes = s->peer_byte_grant;
        if (grant(s, get64(b + 40), get64(b + 48))) {
            fail(s, EPROTO, "invalid piggyback credit");
            return;
        }
        if (s->peer_slot_grant != old_slots || s->peer_byte_grant != old_bytes)
            STATS_ADD(credit_piggyback_rx, 1);
    }
    if (s->read_enabled && read_acknowledge(s, get64(b + s->header_size - 8))) {
        fail(s, EPROTO, "invalid READ source acknowledgment");
        return;
    }
    if (b[5] == 2 && (get64(b + s->header_size + 8) != s->read_received + 1 || s->read_received == UINT64_MAX)) {
        fail(s, EPROTO, "invalid READ offer sequence");
        return;
    }
    unsigned tail = (s->rx_head + s->rx_count++) % s->slots;
    s->rx[tail] = (ub_rx){.payload = b + s->header_size, .slot = c->slot, .length = n};
    if (b[5] == 2) {
        s->rx[tail].read_offer = 1;
        s->rx[tail].source_chunk = get32(b + s->header_size);
        s->rx[tail].source_offset = get32(b + s->header_size + 4);
        s->rx[tail].read_id = ++s->read_received;
        s->rx[tail].prefix_length = get32(b + s->header_size + 16);
        s->rx[tail].payload = b + s->header_size + 20;
    }
    if (prof_every) {
        s->rx_consumed_prof[c->slot] = ub_prof_begin_sampled(UB_PROF_RX_CQ_TO_CONSUMED, prof_every);
        s->rx_repost_prof[c->slot] = ub_prof_begin_sampled(UB_PROF_RX_CQ_TO_REPOST, prof_every);
    }
    s->received_bytes += n;
    s->received_frames++;
}
/* Bounded consumed-slot work from owner reads. A whole successful post is
 * required before advertising any grant.
 * The provider cannot portably prove a bad_wr prefix through all translators.
 */
static void grant_reposts(ub_stream *s, const unsigned *slots, const unsigned *bytes, unsigned count, uint32_t prof_every) {
    uint64_t total = 0;
    for (unsigned i = 0; i < count; i++)
        total += bytes[i];
    if (UINT64_MAX - s->slot_grant < count ||
        UINT64_MAX - s->byte_grant < total) {
        fail(s, EOVERFLOW, "credit counter exhausted");
        return;
    }
    for (unsigned i = 0; i < count; i++) {
        unsigned slot = slots[i];
        if (prof_every) {
            ub_prof_end(UB_PROF_RX_CQ_TO_REPOST, s->rx_repost_prof[slot]);
            s->rx_repost_prof[slot] = 0;
        }
        if (s->repost_pending[slot] == 2) {
            s->repost_async_count--;
            s->repost_async[slot / 64u] &= ~(UINT64_C(1) << (slot % 64u));
        }
        if (s->repost_pending[slot])
            s->repost_pending_count--;
        s->repost_pending[slot] = 0;
    }
    s->slot_grant += count;
    s->byte_grant += total;
    s->credit_pending = 1;
}
static int repost_many(ub_stream *s, const unsigned *slots, const unsigned *bytes, unsigned count, uint32_t prof_every) {
    uint64_t total = 0;
    for (unsigned i = 0; i < count; i++) total += bytes[i];
    if (UINT64_MAX - s->slot_grant < count || UINT64_MAX - s->byte_grant < total) {
        fail(s, EOVERFLOW, "credit counter exhausted");
        return -1;
    }
    ub_prof_token sample = prof_every ? ub_prof_begin_sampled(UB_PROF_STREAM_REPOST, prof_every) : 0;
    int result = count == 1 ? ub_provider_repost(s->provider, slots[0])
                            : ub_provider_repost_batch(s->provider, slots, count);
    ub_prof_end(UB_PROF_STREAM_REPOST, sample);
    if (result) {
        if (result != UB_REPOST_PENDING &&
            (result == -2 || (errno != EAGAIN && errno != ENOMEM && errno != ENOSPC))) {
            fail(s, errno ? errno : EIO, result == -2 ? "receive repost acceptance uncertain" : "receive repost failed");
            return -1;
        }
        unsigned pending = result == UB_REPOST_PENDING ? 2 : 1;
        if (pending == 2)
            STATS_ADD(rx_repost_async_queued, count);
        else
            STATS_ADD(rx_repost_stalls, count);
        for (unsigned i = 0; i < count; i++) {
            if (!s->repost_pending[slots[i]]) s->repost_pending_count++;
            if (s->repost_pending[slots[i]] == 2)
                s->repost_async_count--;
            s->repost_pending[slots[i]] = (unsigned char)pending;
            if (pending == 2) {
                s->repost_async_count++;
                s->repost_async[slots[i] / 64u] |= UINT64_C(1) << (slots[i] % 64u);
            } else {
                s->repost_async[slots[i] / 64u] &= ~(UINT64_C(1) << (slots[i] % 64u));
            }
            s->repost_length[slots[i]] = bytes[i];
        }
        return (int)pending;
    }
    grant_reposts(s, slots, bytes, count, prof_every);
    return 0;
}
static void collect_repost_acks(ub_stream *s, uint32_t prof_every) {
    if (!s->repost_async_count || s->saved_errno)
        return;
    unsigned slots[UB_MAX_SLOTS], done[UB_MAX_SLOTS], bytes[UB_MAX_SLOTS];
    unsigned char states[UB_MAX_SLOTS];
    unsigned count = 0;
    for (unsigned word = 0; word < UB_REPOST_ASYNC_WORDS; word++) {
        uint64_t pending = s->repost_async[word];
        while (pending) {
            unsigned slot = word * 64u + (unsigned)__builtin_ctzll(pending);
            pending &= pending - 1;
            if (slot >= s->slots || s->repost_pending[slot] != 2) {
                fail(s, EPROTO, "receive ACK bookkeeping mismatch");
                return;
            }
            slots[count++] = slot;
        }
    }
    if (!count || count != s->repost_async_count) {
        fail(s, EPROTO, "receive ACK bookkeeping mismatch");
        return;
    }
    STATS_ADD(rx_repost_ack_checks, 1);
    ub_prof_token sample =
        prof_every ? ub_prof_begin_sampled(UB_PROF_STREAM_REPOST, prof_every) : 0;
    int result = ub_provider_repost_check(s->provider, slots, states, count);
    ub_prof_end(UB_PROF_STREAM_REPOST, sample);
    if (result) {
        fail(s, errno ? errno : EIO, "receive ACK check failed");
        return;
    }
    for (unsigned j = 0; j < count; j++) {
        if (states[j] > UB_REPOST_RETRY) {
            fail(s, EPROTO, "invalid receive ACK outcome");
            return;
        }
    }
    unsigned granted = 0, retry = 0, waiting = 0;
    for (unsigned j = 0; j < count; j++) {
        unsigned slot = slots[j];
        if (states[j] == UB_REPOST_DONE) {
            done[granted] = slot;
            bytes[granted++] = s->repost_length[slot];
        } else if (states[j] == UB_REPOST_RETRY) {
            s->repost_pending[slot] = 1;
            s->repost_async_count--;
            s->repost_async[slot / 64u] &= ~(UINT64_C(1) << (slot % 64u));
            retry++;
        } else
            waiting++;
    }
    if (granted) {
        grant_reposts(s, done, bytes, granted, prof_every);
        STATS_ADD(rx_repost_ack_slots, granted);
    }
    if (waiting)
        STATS_ADD(rx_repost_ack_wait_slots, waiting);
    if (retry) {
        STATS_ADD(rx_repost_ack_retry_slots, retry);
        STATS_ADD(rx_repost_stalls, retry);
        wake(s);
    }
}
static int repost(ub_stream *s, unsigned slot, unsigned bytes, uint32_t prof_every) {
    return repost_many(s, &slot, &bytes, 1, prof_every) < 0 ? -1 : 0;
}
static int credit_due(const ub_stream *s) {
    if (!s->credit_pending) return 0;
    /* Credits are cumulative. Return half a receive window per record, but
     * immediately return any freed slot if all previously advertised slots
     * have arrived (e.g. a slow consumer frees just one slot). This preserves
     * forward progress without a batching timer or a one-credit-per-frame TCP
     * exchange. Partial reads never grant an unreposted receive buffer. */
    return (s->read_enabled && s->read_ack > s->read_advertised_ack) || s->slot_grant - s->advertised_slot_grant >= (s->slots + 1) / 2 ||
           s->received_frames >= s->advertised_slot_grant || s->closing || s->fin_received;
}
static void flush_read_credit(ub_stream *s) {
    /* Only move otherwise isolated CREDIT work into this read. Buffered RX,
     * retry work, queued controls and FIN still use the normal progress path.
     * Do not emit per-repost records or clear an already published wake. */
    /* v2 gives a subsequent business write the chance to carry this grant.
     * credit_due still publishes a wake; the next progress sends TCP CREDIT if
     * no successful DATA post has advertised it. Never wait for reverse data. */
    if (s->credit_mode == UB_CREDIT_PIGGYBACK || s->profile == UB_PROFILE_MOCK ||
        !s->established || s->saved_errno || s->closing || s->fin_received ||
        s->control_eof || s->retire_requested || s->retired || s->rx_count || s->out_count || s->wake_pending || !credit_due(s)) return;
    if (s->repost_pending_count) return;
    if (control32(s, UB_MSG_CREDIT, s->slot_grant, s->byte_grant)) return;
    /* Grants become advertised on enqueue, exactly as in progress. A partial
     * send keeps that record/offset; never rebuild it from a newer grant. */
    s->advertised_slot_grant = s->slot_grant;
    update_repost_notify(s);
    s->credit_pending = 0;
    /* At most one nonblocking sendmsg, including EINTR. output owns EPOLLOUT
     * continuation when any bytes remain; fatal errors retain fail's wake. */
    output_limited(s, 1);
}
static void validate_control_eof(ub_stream *s) {
    int own_fin_acked = s->closing && s->graceful && s->fin_sent && s->fin_acked;
    int peer_fin_drained = s->fin_received && s->fin_ack_sent && s->received_bytes == s->remote_fin;
    /* The responder may close immediately after acknowledging our FIN. A
     * matching FIN_ACK proves remote receipt of accepted bytes, so a delayed
     * local TX CQ record must still be allowed to complete. The responder path
     * retains the peer-FIN checks; neither path accepts unread RX or truncation. */
    if (s->in_header_used || s->in_used || s->rx_count || s->consumed_bytes != s->received_bytes || s->out_count ||
        (s->fin_received ? !peer_fin_drained : !own_fin_acked) ||
        (s->fin_sent && !s->fin_acked) || (!own_fin_acked && s->pending_bytes))
        fail(s, ECONNRESET, "control connection lost before drain");
}
static int retire(ub_stream *s) {
    if (s->retired) return 1;
    if (s->retire_failed) return -1;
    if (!s->retire_requested) {
        prof_cancel_stream(s);
        s->retire_requested = 1;
        s->retire_started = now_ms();
        UB_LOG(UB_LOG_INFO, s->log_id, "retire_begin", "graceful=%d errno=%d fin_sent=%d fin_acked=%d tx=%" PRIu64 " rx=%" PRIu64 " delivered=%" PRIu64 " pending=%zu retire_ms=%u",
               s->graceful, s->saved_errno, s->fin_sent, s->fin_acked, s->sent_bytes, s->received_bytes,
               s->consumed_bytes, s->pending_bytes, s->retire_ms);
        /* The worker now owns provider progress. Do not poll the same CQ, or
         * spin on a control EOF/JFC notification while waiting for retirement. */
        if (s->epfd >= 0) {
            del_control(s);
            /* Failed connect state can make provider_fds unavailable. Retain
             * the descriptors actually registered before any worker starts. */
            for (int i = 0; i < s->provider_fd_count; i++) epoll_ctl(s->epfd, EPOLL_CTL_DEL, s->provider_fds[i], NULL);
        }
    }
    int result = ub_provider_retire(s->provider);
    if (result > 0)
        s->retired = 1;
    else if (result < 0)
        s->retire_failed = 1;
    if (result != 0)
        UB_LOG(result > 0 ? UB_LOG_INFO : UB_LOG_WARNING, s->log_id, "retire_result", "result=%d elapsed_ms=%" PRIu64,
               result, now_ms() - s->retire_started);
    return result;
}
/* A healthy unrelated completion must not reset another slot's deadline.
 * Check after polling so a queued successful CQ wins over scheduler delay.
 * The owner's existing maintenance tick drives this; it creates no thread,
 * wake loop or heartbeat and does not infer remote command execution. */
static void check_tx_deadline(ub_stream *s, int completions) {
    if (!s->tx_timeout_ms || !s->tx_busy_count || s->saved_errno || s->closing) return;
    uint64_t now = now_ms();
    for (unsigned i = 0; i < s->slots; i++) {
        if (!s->tx_busy[i] || now - s->tx_started[i] < s->tx_timeout_ms) continue;
        /* A full poll can leave this slot's CQ behind earlier records. Allow
         * one bounded queue-depth worth of continuation, never an unbounded
         * wait for an empty CQ. New traffic cannot reset this slot's debt. */
        if (completions == (int)UB_COMPLETION_BUDGET && s->tx_deadline_drains[i] < s->tx_drain_batches) {
            s->tx_deadline_drains[i]++;
            continue;
        }
        char detail[160];
        snprintf(detail, sizeof(detail), "local TX completion timeout slot=%u age_ms=%llu pending_bytes=%zu; result unknown, do not replay",
                 i, (unsigned long long)(now - s->tx_started[i]), s->pending_bytes);
        STATS_ADD(tx_completion_timeouts, 1);
        fail(s, ETIMEDOUT, detail);
        return;
    }
}
static unsigned ready_owned(const ub_stream *s);
/* These tokens are private; external loops carry them without decoding. */
enum { UB_EVENT_CONTROL_READ = 1,
       UB_EVENT_CONTROL_WRITE = 2,
       UB_EVENT_WAKE = 4,
       UB_EVENT_PROVIDER_SHIFT = 3 };
int ub_stream_event_sources(ub_stream *s, ub_event_source *sources, unsigned capacity) {
    if (!owner(s)) return -1;
    unsigned count = s->saved_errno || s->closing || s->retire_requested
                         ? 0
                         : 1 + !!s->control_events + s->provider_fd_count;
    if (capacity < count || (count && !sources)) {
        errno = EINVAL;
        return -1;
    }
    s->sources_observed = count != 0;
    s->sources_changed = 0;
    if (!count) return 0;
    unsigned index = 0;
    if (s->control_events) {
        sources[index++] = (ub_event_source){s->fd,
                                             UB_EVENT_SOURCE_READ | ((s->control_events & EPOLLOUT) ? UB_EVENT_SOURCE_WRITE : 0),
                                             UB_EVENT_CONTROL_READ, UB_EVENT_CONTROL_WRITE};
    }
    sources[index++] = (ub_event_source){s->wakefd, UB_EVENT_SOURCE_READ, UB_EVENT_WAKE, 0};
    for (int i = 0; i < s->provider_fd_count; i++)
        sources[index++] = (ub_event_source){s->provider_fds[i], UB_EVENT_SOURCE_READ,
                                             1u << (UB_EVENT_PROVIDER_SHIFT + i), 0};
    return (int)index;
}
static int progress_owned(ub_stream *s, unsigned events, unsigned *ready) {
    STATS_ADD(progress_calls, 1);
    unsigned provider_events = events >> UB_EVENT_PROVIDER_SHIFT;
    int control_readable = !!(events & UB_EVENT_CONTROL_READ);
    int wake_ready = s->wake_pending || (events & UB_EVENT_WAKE);
    unsigned wake_reasons = s->wake_reasons;
    int wake_consumed = 0;
    if (wake_ready) {
        /* A non-semaphore eventfd read drains its whole counter. Only this
         * owner writes wakefd; do not probe it on every idle progress call. */
        uint64_t ticks;
        ssize_t result;
        do {
            STATS_ADD(wake_read_calls, 1);
            result = read(s->wakefd, &ticks, sizeof(ticks));
        } while (result < 0 && errno == EINTR);
        wake_consumed = result == sizeof(ticks);
        s->wake_pending = 0;
        s->wake_reasons = 0;
    }
    /* A real, isolated credit wake needs no speculative CQ probe. RX remains
     * watched through the provider fd and a mixed event always polls. Separate
     * TX CQs have no notification: even one pending SEND forbids this shortcut,
     * including when the TX deadline is disabled. Timers (events == 0), stale
     * wake tokens, buffered work and lifecycle work retain normal progress. */
    int credit_only = wake_consumed && events == UB_EVENT_WAKE && wake_reasons == UB_WAKE_CREDIT &&
                      s->profile != UB_PROFILE_MOCK && s->provider_fd_count > 0 && s->established &&
                      !s->saved_errno && !s->closing && !s->retire_requested && !s->retired &&
                      !s->fin_received && !s->control_eof && !s->pending_bytes && !s->tx_busy_count &&
                      !s->rx_count && !s->repost_pending_count && !s->out_count &&
                      s->in_buffer_start == s->in_buffer_end && !s->in_header_used && !s->in_used && credit_due(s);
    if (!s->saved_errno && !s->retire_requested && (!s->closing || s->graceful)) {
        if (!s->control_eof && s->out_count) output(s);
        /* A record budget can leave complete records in our buffer after the
         * socket became empty. The budget wake must run that work as well. */
        if (control_readable || s->in_buffer_start < s->in_buffer_end) input(s);
        int ready = ub_provider_ready(s->provider);
        if (ready < 0) fail(s, EIO, ub_provider_error(s->provider));
        if (!s->saved_errno && s->endpoint_received && ready > 0 && !s->local_ready) {
            if (!control32(s, UB_MSG_READY, s->slot_grant, s->byte_grant)) {
                s->local_ready = 1;
                s->advertised_slot_grant = s->slot_grant;
                update_repost_notify(s);
                UB_LOG(UB_LOG_INFO, s->log_id, "local_ready", "slot_grant=%" PRIu64 " byte_grant=%" PRIu64,
                       s->slot_grant, s->byte_grant);
            } else if (errno != EAGAIN)
                fail(s, errno, "READY enqueue failed");
        }
        if (s->local_ready && s->peer_ready && !s->established) {
            s->established = 1;
            STATS_ADD(connections_established, 1);
            UB_LOG(UB_LOG_INFO, s->log_id, "established", "profile=%u payload=%u elapsed_ms=%" PRIu64, s->profile,
                   s->payload_size, now_ms() - s->started);
        }
        ub_completion c[UB_COMPLETION_BUDGET];
        int count = 0;
        int skip_poll = credit_only && ready > 0 && !s->saved_errno;
        if (skip_poll) {
            STATS_ADD(provider_poll_credit_only_skips, 1);
        } else {
            ub_prof_token poll_sample = ub_prof_begin(UB_PROF_STREAM_PROVIDER_POLL);
            count = ub_provider_poll(s->provider, c, UB_COMPLETION_BUDGET, provider_events);
            ub_prof_end(UB_PROF_STREAM_PROVIDER_POLL, poll_sample);
        }
        if (count < 0) fail(s, EIO, ub_provider_error(s->provider));
        /* Both policies are configured once. Snapshot once per owner turn;
         * disabled profiling leaves the zero-initialized per-slot tokens alone.
         * Enabled timestamps still begin after each complete envelope check. */
        uint32_t prof_every = atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
        int completion_debug = count > 0 && ub_log_enabled(UB_LOG_DEBUG);
        ub_prof_token complete_sample = prof_every && !skip_poll ? ub_prof_begin_sampled(UB_PROF_STREAM_COMPLETIONS, prof_every) : 0;
        for (int i = 0; i < count && !s->saved_errno; i++) complete(s, &c[i], prof_every, completion_debug);
        if (count > 0) update_repost_notify(s);
        ub_prof_end(UB_PROF_STREAM_COMPLETIONS, complete_sample);
        check_tx_deadline(s, count);
        if (count == (int)UB_COMPLETION_BUDGET) wake(s);
        if (s->control_eof && !s->saved_errno) validate_control_eof(s);
        /* Poll drains the worker notification before this acquire: an ACK
         * published later keeps its future event. Accepted work is checked
         * once per batch; only proven-unposted slots re-enter the post API. */
        collect_repost_acks(s, prof_every);
        for (unsigned i = 0; s->repost_pending_count > s->repost_async_count &&
                             i < s->slots && !s->saved_errno;
             i++)
            if (s->repost_pending[i] == 1)
                repost(s, i, s->repost_length[i], prof_every);
        if (!s->control_eof && credit_due(s) && !control32(s, UB_MSG_CREDIT, s->slot_grant, s->byte_grant)) {
            if (s->credit_mode == UB_CREDIT_PIGGYBACK) STATS_ADD(credit_tcp_fallback, 1);
            s->advertised_slot_grant = s->slot_grant;
            update_repost_notify(s);
            s->credit_pending = 0;
        }
        if (!s->control_eof && s->fin_received && !s->fin_ack_sent && s->consumed_bytes == s->remote_fin &&
            !s->rx_count && (s->data_mode != UB_DATA_WRITE || !s->tx_busy_count)) {
            if (!control24(s, UB_MSG_FIN_ACK, s->remote_fin)) {
                s->fin_ack_sent = 1;
                UB_LOG(UB_LOG_INFO, s->log_id, "fin_ack_queued", "offset=%" PRIu64, s->remote_fin);
            }
        }
        if (!s->control_eof && s->closing && s->graceful && s->established && !s->fin_sent &&
            (s->data_mode != UB_DATA_WRITE || !s->tx_busy_count)) {
            if (!control24(s, UB_MSG_FIN, s->sent_bytes)) {
                s->fin_sent = 1;
                UB_LOG(UB_LOG_INFO, s->log_id, "fin_queued", "tx=%" PRIu64 " pending=%zu", s->sent_bytes, s->pending_bytes);
            }
        }
        if (!s->control_eof && s->out_count) output(s);
        if (!s->established && now_ms() - s->started >= s->handshake_ms) fail(s, ETIMEDOUT, "URMA handshake timed out");
        if (s->closing && s->graceful && (!s->fin_acked || s->pending_bytes || s->out_count) &&
            now_ms() - s->close_started >= s->drain_ms) fail(s, ETIMEDOUT, "URMA drain timed out");
    }
    /* A fatal completion can begin closing inside this call. An external
     * owner still has raw descriptor watches until this call returns. Wait
     * for its explicit begin_close/destroy after detachment before letting a
     * retirement worker release provider fds and permit descriptor reuse. */
    if (s->closing && !s->sources_observed && !s->retired &&
        (!s->graceful || (s->fin_acked && !s->pending_bytes && !s->out_count))) {
        if (retire(s) < 0 && !s->saved_errno) fail(s, EIO, "URMA retirement incomplete");
    }
    if (ready) *ready = ready_owned(s);
    return s->saved_errno ? -1 : 0;
}
int ub_stream_progress_ready_events(ub_stream *s, unsigned events, unsigned *ready) {
    return ub_stream_progress_ready_events_checked_pid(s, getpid(), events, ready);
}
int ub_stream_progress_ready_events_checked_pid(ub_stream *s, pid_t current_pid, unsigned events, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_PROGRESS_DIRECT);
    STATS_ADD(progress_direct_calls, 1);
    int result = progress_owned(s, events, ready);
    ub_prof_end(UB_PROF_STREAM_PROGRESS_DIRECT, sample);
    return result;
}
int ub_stream_progress_ready(ub_stream *s, unsigned *ready) {
    return ub_stream_progress_ready_checked_pid(s, getpid(), ready);
}
int ub_stream_progress_ready_checked_pid(ub_stream *s, pid_t current_pid, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_PROGRESS_AGGREGATE);
    STATS_ADD(progress_aggregate_calls, 1);
    struct epoll_event events[16];
    int ne = epoll_wait(s->epfd, events, 16, 0);
    if (ne < 0 && errno != EINTR) fail(s, errno, "aggregate event poll failed");
    unsigned observed = 0;
    for (int i = 0; i < ne; i++) {
        int fd = events[i].data.fd;
        if (fd == s->fd) {
            if (events[i].events & (EPOLLIN | EPOLLRDHUP | EPOLLHUP | EPOLLERR)) observed |= UB_EVENT_CONTROL_READ;
            if (events[i].events & EPOLLOUT) observed |= UB_EVENT_CONTROL_WRITE;
        }
        if (fd == s->wakefd) observed |= UB_EVENT_WAKE;
        for (int j = 0; j < s->provider_fd_count; j++)
            if (fd == s->provider_fds[j]) observed |= 1u << (UB_EVENT_PROVIDER_SHIFT + j);
    }
    int result = progress_owned(s, observed, ready);
    ub_prof_end(UB_PROF_STREAM_PROGRESS_AGGREGATE, sample);
    return result;
}
int ub_stream_progress(ub_stream *s) {
    return ub_stream_progress_ready(s, NULL);
}
static int writeable(const ub_stream *s) {
    if (s->data_mode == UB_DATA_WRITE && s->fin_ack_sent)
        return 0;
    if (!s->established || s->closing || s->saved_errno || s->control_eof || s->sent_frames >= s->peer_slot_grant || s->sent_bytes >= s->peer_byte_grant) return 0;
    if (s->profile == UB_PROFILE_MOCK && s->out_count >= s->out_capacity - UB_CONTROL_RESERVE) return 0;
    return s->tx_busy_count + (s->read_enabled ? 1u : 0u) < s->slots;
}
/* Advisory owner snapshot only. Like readiness hints, this never progresses,
 * touches application buffers or authorizes I/O. Provider failures can still
 * yield a shorter accepted prefix than this currently available capacity. */
size_t ub_stream_write_budget_hint(const ub_stream *s) {
    if (!s || !writeable(s)) return 0;
    uint64_t frames = s->slots - s->tx_busy_count - (s->read_enabled ? 1u : 0u);
    if (frames > s->peer_slot_grant - s->sent_frames) frames = s->peer_slot_grant - s->sent_frames;
    if (frames > UB_COMPLETION_BUDGET) frames = UB_COMPLETION_BUDGET;
    if (s->profile == UB_PROFILE_MOCK && frames > s->out_capacity - UB_CONTROL_RESERVE - s->out_count)
        frames = s->out_capacity - UB_CONTROL_RESERVE - s->out_count;
    uint64_t bytes = frames * s->tx_payload_size;
    if (bytes > s->peer_byte_grant - s->sent_bytes) bytes = s->peer_byte_grant - s->sent_bytes;
    return (size_t)bytes; /* Bounded by 64 WRs of the negotiated payload. */
}
/* Only a configured ceiling may split a fully available frame. Align that
 * artificial boundary; retain any genuinely short credit window and let the
 * writer accept a shorter final application suffix without waiting. */
size_t ub_stream_write_batch_hint(const ub_stream *s, size_t ceiling) {
    size_t available = ub_stream_write_budget_hint(s);
    if (available <= ceiling) return available;
    if (ceiling >= s->tx_payload_size && s->tx_payload_size)
        return ceiling - ceiling % s->tx_payload_size;
    return ceiling;
}
/* One READ at a time preserves ordinary byte-stream order. It reserves a TX
 * slot but consumes no outbound stream credit: the offer already owns one RX
 * credit. Allocation/registration never occurs here. */
static int read_offer_start(ub_stream *s, void *destination, size_t capacity) {
    /* FIN is a promise of no further remote memory access. Never revoke that
     * proof by starting a READ after publishing FIN/FIN_ACK. */
    if (s->fin_sent || s->fin_ack_sent || s->retire_requested) {
        fail(s, EPIPE, "READ offer arrived after local DMA quiescence");
        errno = EPIPE;
        return -1;
    }
    if (s->read_active || !s->rx_count || !s->rx[s->rx_head].read_offer) {
        errno = EINVAL;
        return -1;
    }
    ub_rx *r = &s->rx[s->rx_head];
    if (r->consumed != r->prefix_length) {
        errno = EINVAL;
        return -1;
    }
    size_t body_length = r->length - r->prefix_length;
    unsigned slot = s->slots;
    for (unsigned w = 0; w < UB_TX_FREE_WORDS; w++)
        if (s->tx_free[w]) {
            slot = w * 64u + (unsigned)__builtin_ctzll(s->tx_free[w]);
            break;
        }
    if (slot >= s->slots) {
        errno = EAGAIN;
        return -1;
    }
    int direct = destination && capacity >= body_length &&
                 !ub_registered_pin(destination, body_length, ub_provider_source_context(s->provider), &s->read_pin);
    ub_prof_token prof = ub_prof_begin(UB_PROF_READ_TO_CQ);
    int result = direct ? ub_provider_read(s->provider, slot, r->source_chunk, r->source_offset, &s->read_pin, body_length)
                        : ub_provider_read_scratch(s->provider, slot, r->source_chunk, r->source_offset, r->slot, body_length);
    if (result == -1) {
        if (direct) {
            ub_registered_unpin(&s->read_pin);
            memset(&s->read_pin, 0, sizeof(s->read_pin));
        }
        ub_prof_cancel(UB_PROF_READ_TO_CQ, prof);
        if (errno != EAGAIN && errno != ENOMEM && errno != ENOSPC) fail(s, errno, "READ post rejected");
        return -1;
    }
    s->read_active = 1;
    s->read_done = 0;
    s->read_direct = direct;
    s->read_destination = direct ? destination : (char *)ub_provider_rx(s->provider, r->slot) + s->header_size;
    s->read_length = body_length;
    s->read_tx_slot = slot;
    s->read_prof = prof;
    s->tx_is_read[slot] = 1;
    tx_hold(s, slot, 0);
    s->tx_started[slot] = s->tx_timeout_ms ? now_ms() : 0;
    if (result == -2) {
        fail(s, EIO, "READ acceptance uncertain; target retained until retirement");
        return -1;
    }
    if (s->profile == UB_PROFILE_MOCK) {
        unsigned char request[24];
        put32(request, r->source_chunk);
        put32(request + 4, r->source_offset);
        put32(request + 8, body_length);
        put32(request + 12, 0);
        put64(request + 16, r->read_id);
        if (queue(s, UB_MSG_MOCK_READ_REQUEST, request, sizeof(request), 0)) {
            fail(s, EIO, "mock READ request queue full");
            return -1;
        }
        wake(s);
    }
    errno = EAGAIN;
    return 0;
}
static void read_offer_release(ub_stream *s) {
    s->read_ack = s->rx[s->rx_head].read_id;
    s->credit_pending = 1;
    if (s->read_pin.allocation) ub_registered_unpin(&s->read_pin);
    memset(&s->read_pin, 0, sizeof(s->read_pin));
    s->read_active = s->read_done = s->read_direct = 0;
    s->read_destination = NULL;
    s->read_length = 0;
}
int ub_stream_read_registered_pending(const ub_stream *s, void **data, size_t *length) {
    if (!s || !owner(s)) return 0;
    if (!s->read_active || !s->read_direct) return 0;
    if (data) *data = s->read_destination;
    if (length) *length = s->read_length;
    return 1;
}
static unsigned ready_owned(const ub_stream *s) {
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READY);
    unsigned ready = UB_READY_ERROR;
    if (!s->saved_errno) {
        ready = s->established ? UB_READY_CONNECTED : 0;
        if (s->sources_changed) ready |= UB_READY_EVENT_SOURCES_CHANGED;
        if (s->established && s->rx_count && (!s->read_active || s->read_done)) ready |= UB_READY_READ;
        if (writeable(s)) ready |= UB_READY_WRITE;
        if (s->established && s->fin_received && s->consumed_bytes == s->remote_fin && !s->rx_count) ready |= UB_READY_EOF;
    }
    ub_prof_end(UB_PROF_STREAM_READY, sample);
    return ready;
}
unsigned ub_stream_ready(const ub_stream *s) {
    return owner(s) ? ready_owned(s) : UB_READY_ERROR;
}
static ssize_t read_owned_mode(ub_stream *s, void *v, size_t n, int deferred_rx, int borrow, size_t prefix) {
    if (!n)
        return 0;
    if (!v && !borrow) {
        errno = EINVAL;
        return -1;
    }
    if (s->saved_errno) {
        errno = s->saved_errno;
        return -1;
    }
    if (!s->established) {
        errno = EAGAIN;
        return -1;
    }
    /* A nonblocking client can consume already-ready bytes without another
     * full progress pass. Preserve the fatal provider/context check first. */
    if (ub_provider_ready(s->provider) < 0) {
        fail(s, EIO, ub_provider_error(s->provider));
        errno = s->saved_errno;
        return -1;
    }
    if (n > (size_t)SSIZE_MAX)
        n = SSIZE_MAX;
    /* The private prefix reader has validated a live first-span lease, and
     * requires at least one body byte in that span. Advance only after the
     * provider health check; the ordinary body loop then owns slot retirement.
     * Keeping this outside the copy loop adds no per-fragment prefix branch. */
    if (prefix) {
        s->rx[s->rx_head].consumed += (unsigned)prefix;
        s->consumed_bytes += prefix;
        STATS_ADD(rx_delivered_bytes, prefix);
        STATS_ADD(rx_borrowed_bytes, prefix);
    }
    size_t copied = 0;
    uint32_t prof_every =
        atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
    int retry_repost = 0;
    unsigned local_slots[UB_RECV_BATCH_MAX], local_lengths[UB_RECV_BATCH_MAX];
    int turn = s->read_turn_active && s->profile != UB_PROFILE_MOCK;
    unsigned *consumed_slots = turn ? s->read_turn_slots : local_slots;
    unsigned *consumed_lengths = turn ? s->read_turn_lengths : local_lengths;
    unsigned consumed_count = turn ? s->read_turn_count : 0;
    while (s->rx_count && copied < n) {
        ub_rx *r = &s->rx[s->rx_head];
        if (r->read_offer && r->consumed < r->prefix_length) {
            size_t prefix_bytes = r->prefix_length - r->consumed;
            if (prefix_bytes > n - copied) prefix_bytes = n - copied;
            if (!borrow) memcpy((char *)v + copied, r->payload + r->consumed, prefix_bytes);
            r->consumed += (unsigned)prefix_bytes;
            s->consumed_bytes += prefix_bytes;
            copied += prefix_bytes;
            break; /* Publish header to parser before attempting its destination. */
        }
        if (r->read_offer) {
            /* Return the RESP prefix before beginning READ, allowing the parser to
             * provide its final registered destination on the following callback. */
            if (copied) break;
            if (!s->read_active && read_offer_start(s, NULL, 0) < 0) break;
            if (!s->read_done) break;
            if (s->read_direct && !borrow) {
                fail(s, EBUSY, "registered READ requires its destination owner");
                break;
            }
            r->payload = s->read_destination;
            r->read_offer = 0;
            if (!s->read_direct) STATS_ADD(read_fallback_bytes, r->length - r->prefix_length);
        }
        size_t take = r->length - r->consumed;
        if (take > n - copied)
            take = n - copied;
        if (!borrow) {
            ub_prof_token sample =
                prof_every ? ub_prof_begin_sampled(UB_PROF_STREAM_RX_COPY, prof_every)
                           : 0;
            memcpy((char *)v + copied, r->payload + r->consumed - (r->read_id ? r->prefix_length : 0), take);
            ub_prof_end(UB_PROF_STREAM_RX_COPY, sample);
        }
        r->consumed += (unsigned)take;
        copied += take;
        s->consumed_bytes += take;
        if (r->consumed == r->length) {
            unsigned slot = r->slot, len = r->length;
            if (r->read_id) read_offer_release(s);
            if (prof_every) {
                ub_prof_end(UB_PROF_RX_CQ_TO_CONSUMED, s->rx_consumed_prof[slot]);
                s->rx_consumed_prof[slot] = 0;
            }
            s->rx_head = (s->rx_head + 1) % s->slots;
            s->rx_count--;
            consumed_slots[consumed_count] = slot;
            consumed_lengths[consumed_count++] = len;
            if (consumed_count == s->rx_post_batch) {
                int result = repost_many(s, consumed_slots, consumed_lengths,
                                         consumed_count, prof_every);
                consumed_count = 0;
                if (result < 0)
                    break;
                retry_repost |= result == 1;
            }
        }
    }
    /* Ordinary reads retain the per-call liveness contract. The explicit
     * bounded owner turn flushes its tail before returning to the event loop,
     * even when a reader pauses or the read budget expires. */
    if (turn)
        s->read_turn_count = s->saved_errno ? 0 : consumed_count;
    if (!turn && consumed_count && !s->saved_errno) {
        int result = repost_many(s, consumed_slots, consumed_lengths,
                                 consumed_count, prof_every);
        if (result == 1)
            retry_repost = 1;
    }
    if (copied) {
        STATS_ADD(rx_delivered_bytes, copied);
        if (borrow)
            STATS_ADD(rx_borrowed_bytes, copied);
        flush_read_credit(s);
        /* A deferred reader queues its own buffered-RX continuation. Credit
         * and retry work must still progress independently when that reader
         * pauses; a sub-threshold credit alone is not runnable work. */
        if ((s->rx_count && !deferred_rx && (!s->read_active || s->read_done)) || retry_repost ||
            (s->fin_received && s->consumed_bytes == s->remote_fin))
            wake(s);
        else if (credit_due(s))
            wake_credit(s);
        return (ssize_t)copied;
    }
    if (s->fin_received && s->consumed_bytes == s->remote_fin)
        return 0;
    errno = s->saved_errno ? s->saved_errno : EAGAIN;
    return -1;
}
static ssize_t read_owned(ub_stream *s, void *v, size_t n, int deferred_rx) {
    return read_owned_mode(s, v, n, deferred_rx, 0, 0);
}
ssize_t ub_stream_read_registered(ub_stream *s, void *data, size_t length, unsigned *ready) {
    if (!owner(s)) return -1;
    ssize_t result = -1;
    if (s->saved_errno || s->closing) {
        errno = s->saved_errno ? s->saved_errno : EPIPE;
        goto out;
    }
    if (s->read_active && s->read_direct) {
        if (data != s->read_destination || length < s->read_length) {
            errno = EINVAL;
            goto out;
        }
    } else if (s->rx_count && s->rx[s->rx_head].read_offer && !s->read_active &&
               s->rx[s->rx_head].consumed == s->rx[s->rx_head].prefix_length) {
        if (read_offer_start(s, data, length) < 0) goto out;
    }
    if (s->read_active && s->read_direct) {
        if (!s->read_done) {
            errno = EAGAIN;
            goto out;
        }
        if (ub_registered_validate(&s->read_pin, ub_provider_source_context(s->provider))) {
            fail(s, ESTALE, "READ target epoch changed before consumption; no command executed");
            errno = ESTALE;
            goto out;
        }
        size_t n = s->read_length;
        result = read_owned_mode(s, NULL, n, s->profile != UB_PROFILE_MOCK, 1, 0);
        if (result > 0) STATS_ADD(read_direct_bytes, result);
    } else {
        result = read_owned(s, data, length, s->profile != UB_PROFILE_MOCK);
    }
out:
    if (ready) *ready = ready_owned(s);
    return result;
}
static size_t rx_view_length(const ub_rx *r) {
    return r->read_offer && r->consumed < r->prefix_length ? r->prefix_length - r->consumed : r->length - r->consumed;
}
static const void *rx_view_data(const ub_rx *r) {
    return r->payload + r->consumed - (r->read_id && !r->read_offer ? r->prefix_length : 0);
}
int ub_stream_rx_peek(ub_stream *s, ub_rx_span *span) {
    return ub_stream_rx_peek_checked_pid(s, getpid(), span);
}
int ub_stream_rx_peek_checked_pid(ub_stream *s, pid_t current_pid, ub_rx_span *span) {
    if (!stream_owner_pid(s, current_pid))
        return -1;
    if (!span) {
        errno = EINVAL;
        return -1;
    }
    if (s->saved_errno || !s->established) {
        errno = s->saved_errno ? s->saved_errno : EAGAIN;
        return -1;
    }
    if (ub_provider_ready(s->provider) < 0) {
        fail(s, EIO, ub_provider_error(s->provider));
        errno = s->saved_errno;
        return -1;
    }
    if (!s->rx_count) {
        if (s->fin_received && s->consumed_bytes == s->remote_fin)
            return 0;
        errno = EAGAIN;
        return -1;
    }
    ub_rx *r = &s->rx[s->rx_head];
    if (r->read_offer && r->consumed == r->prefix_length) {
        if (!s->read_active && read_offer_start(s, NULL, 0) < 0) return -1;
        if (!s->read_done) {
            errno = EAGAIN;
            return -1;
        }
        if (s->read_direct) {
            errno = EBUSY;
            return -1;
        }
        r->payload = s->read_destination;
        r->read_offer = 0;
        STATS_ADD(read_fallback_bytes, r->length - r->prefix_length);
    }
    *span = (ub_rx_span){rx_view_data(r), rx_view_length(r),
                         s->consumed_bytes, s->log_id};
    return 1;
}
ssize_t ub_stream_rx_consume(ub_stream *s, const ub_rx_span *span, size_t length, int deferred, unsigned *ready) {
    return ub_stream_rx_consume_checked_pid(s, getpid(), span, length, deferred,
                                            ready);
}
ssize_t ub_stream_rx_consume_checked_pid(ub_stream *s, pid_t current_pid, const ub_rx_span *span, size_t length, int deferred, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid))
        return -1;
    if (!span || !length || (deferred != 0 && deferred != 1) || !s->rx_count) {
        errno = EINVAL;
        return -1;
    }
    ub_rx *r = &s->rx[s->rx_head];
    if (span->stream_id != s->log_id || span->sequence != s->consumed_bytes ||
        span->data != rx_view_data(r) ||
        span->length != rx_view_length(r) || length > span->length) {
        errno = EINVAL;
        return -1;
    }
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READ);
    ssize_t result = read_owned_mode(
        s, NULL, length, deferred && s->profile != UB_PROFILE_MOCK, 1, 0);
    if (ready)
        *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_READ, sample);
    return result;
}
/* Parse-only prefix bytes and owned body bytes share one receive traversal.
 * No callback, progress or allocation occurs here. A span ending at the
 * prefix boundary uses the ordinary reader instead, so a successful prefix
 * consumption always has at least one body byte and cannot return EAGAIN. */
ssize_t ub_stream_rx_read_prefix_checked_pid(ub_stream *s, pid_t current_pid, const ub_rx_span *span, size_t prefix, void *data, size_t body, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid))
        return -1;
    if (!span || !prefix || !body || !data || !s->rx_count ||
        prefix >= span->length || body > (size_t)SSIZE_MAX - prefix) {
        errno = EINVAL;
        return -1;
    }
    ub_rx *r = &s->rx[s->rx_head];
    if (span->stream_id != s->log_id || span->sequence != s->consumed_bytes ||
        span->data != rx_view_data(r) ||
        span->length != rx_view_length(r)) {
        errno = EINVAL;
        return -1;
    }
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READ);
    ssize_t result =
        read_owned_mode(s, data, body, s->profile != UB_PROFILE_MOCK, 0, prefix);
    if (result > 0)
        result += (ssize_t)prefix;
    if (ready)
        *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_READ, sample);
    return result;
}
int ub_stream_read_turn_begin(ub_stream *s) {
    if (!owner(s)) return -1;
    if (s->read_turn_active) {
        errno = EBUSY;
        return -1;
    }
    if (s->saved_errno || s->closing || s->retire_requested || !s->established) {
        errno = s->saved_errno ? s->saved_errno : EAGAIN;
        return -1;
    }
    s->read_turn_active = 1;
    return 0;
}
int ub_stream_read_turn_end(ub_stream *s, unsigned *ready) {
    if (!owner(s)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READ_TURN_END);
    unsigned count = s->read_turn_count;
    s->read_turn_active = s->read_turn_count = 0;
    if (count && !s->saved_errno && !s->closing && !s->retire_requested && !s->retired) {
        /* A failure after a provider-accepted prefix cannot be retried. The
         * existing repost contract fails/retains such resources for retirement;
         * only a proven-unposted whole batch enters the bounded retry list. */
        uint32_t every = atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
        int result = repost_many(s, s->read_turn_slots, s->read_turn_lengths, count, every);
        flush_read_credit(s);
        if (result == 1)
            wake(s);
        else if (credit_due(s))
            wake_credit(s);
    }
    if (ready) *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_READ_TURN_END, sample);
    if (s->saved_errno) {
        errno = s->saved_errno;
        return -1;
    }
    return 0;
}
ssize_t ub_stream_read_ready(ub_stream *s, void *v, size_t n, unsigned *ready) {
    return ub_stream_read_ready_checked_pid(s, getpid(), v, n, ready);
}
ssize_t ub_stream_read_ready_checked_pid(ub_stream *s, pid_t current_pid, void *v, size_t n, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READ);
    ssize_t result = read_owned(s, v, n, 0);
    if (ready) *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_READ, sample);
    return result;
}
ssize_t ub_stream_read_ready_deferred(ub_stream *s, void *v, size_t n, unsigned *ready) {
    return ub_stream_read_ready_deferred_checked_pid(s, getpid(), v, n, ready);
}
ssize_t ub_stream_read_ready_deferred_checked_pid(ub_stream *s, pid_t current_pid, void *v, size_t n, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    if (!ready) {
        errno = EINVAL;
        return -1;
    }
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_READ);
    ssize_t result = read_owned(s, v, n, s->profile != UB_PROFILE_MOCK);
    *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_READ, sample);
    return result;
}
ssize_t ub_stream_read(ub_stream *s, void *v, size_t n) {
    return ub_stream_read_ready(s, v, n, NULL);
}
typedef struct ub_write_cursor {
    const struct iovec *iov;
    const ub_source_ref *sources;
    int index;
    size_t offset;
} ub_write_cursor;
/* The caller has bounded the total to the valid iovec prefix. Empty vectors
 * are skipped without reading their base, and no intermediate buffer exists. */
static void gather_write(unsigned char *to, size_t n, ub_write_cursor *cursor) {
    while (n) {
        const struct iovec *part = &cursor->iov[cursor->index];
        size_t available = part->iov_len - cursor->offset;
        if (!available) {
            cursor->index++;
            cursor->offset = 0;
            continue;
        }
        size_t take = n < available ? n : available;
        memcpy(to, (const char *)part->iov_base + cursor->offset, take);
        cursor->offset += take;
        to += take;
        n -= take;
    }
}
/* Preserve existing frame boundaries. Small headers/trailers and unsupported
 * sources use scratch at their original offsets; up to two immutable spans
 * bypass the scratch copy within the actual Jetty SGE capacity. Reserve one
 * scratch suffix for all not-yet-examined bytes: a later copied tail or failed
 * pin cannot inflate this frame beyond capacity. No extra frame/WR or RPC. */
static void gather_sources(ub_stream *s, unsigned char *frame, size_t n, ub_write_cursor *cursor, ub_send_request *request) {
    size_t offset = s->header_size, source_end = 0;
    unsigned source_sges = 0;
    ub_source_slot *lease = s->tx_sources ? &s->tx_sources[request->slot] : NULL;
    while (n) {
        const struct iovec *part = &cursor->iov[cursor->index];
        size_t available = part->iov_len - cursor->offset;
        if (!available) {
            cursor->index++;
            cursor->offset = 0;
            continue;
        }
        size_t take = n < available ? n : available;
        const char *data = (const char *)part->iov_base + cursor->offset;
        const ub_source_ref *source = &cursor->sources[cursor->index];
        int pinned = 0;
        unsigned needed_sges = source_sges + (offset != source_end) + 1 + (take < n);
        if (source->object && lease && lease->count < 2 && take >= 1024 &&
            needed_sges <= s->source_sge_capacity) {
            unsigned i = lease->count;
            if (!ub_registered_pin(data, take, ub_provider_source_context(s->provider), &lease->spans[i])) {
                if (!s->source_owner_set) {
                    s->source_owner = pthread_self();
                    s->source_owner_set = 1;
                }
                s->source_pins++;
                source->retain(source->object);
                lease->owners[i] = *source;
                lease->count++;
                request->external_source[i] = &lease->spans[i];
                request->external_offset[i] = offset;
                request->external_count++;
                source_sges += (offset != source_end) + 1;
                source_end = offset + take;
                pinned = 1;
            }
        }
        if (!pinned) {
            ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_TX_COPY);
            memcpy(frame + offset, data, take);
            ub_prof_end(UB_PROF_STREAM_TX_COPY, sample);
            if (source->object) STATS_ADD(tx_object_copy_bytes, take);
        }
        cursor->offset += take;
        offset += take;
        n -= take;
    }
}
/* Public entry points validate process ownership once, before inspecting user
 * buffers. Scalar writes pass no cursor and retain one memcpy per frame. */
static ssize_t write_buffers_owned(ub_stream *s, const void *v, size_t n, ub_write_cursor *cursor, unsigned registered_buffer, size_t registered_offset) {
    if (!n) return 0;
    if (!v && !cursor && !registered_buffer) {
        errno = EINVAL;
        return -1;
    }
    if (s->saved_errno || s->closing || s->control_eof || (s->data_mode == UB_DATA_WRITE && s->fin_ack_sent)) {
        errno = s->saved_errno ? s->saved_errno : EPIPE;
        return -1;
    }
    /* A reply can carry ACKs that arrived since its request was consumed.
     * Never wait for them. Retain a bounded fallback wake if this write cannot
     * advertise the newly granted credit (backpressure or failed post). */
    unsigned checked_reposts = s->repost_async_count != 0;
    if (checked_reposts) {
        collect_repost_acks(
            s, atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed));
        if (s->saved_errno) {
            errno = s->saved_errno;
            return -1;
        }
    }
    size_t accepted = 0;
    unsigned budget = UB_COMPLETION_BUDGET;
    if (n > (size_t)SSIZE_MAX) n = SSIZE_MAX;
    while (accepted < n && budget && writeable(s)) {
        ub_prof_token prepare_sample = ub_prof_begin(UB_PROF_STREAM_TX_PREPARE);
        ub_send_request requests[UB_SEND_BATCH_MAX];
        unsigned count = 0, limit = s->tx_post_batch;
        size_t prepared = 0;
        /* One owner, one cumulative snapshot for all WRs in this batch. */
        uint64_t carried_slots = s->slot_grant, carried_bytes = s->byte_grant;
        if (limit > budget) limit = budget;
        /* Reserve one local WR slot for incoming READ offers. Otherwise two
         * peers with only unacknowledged sources could wait on each other. */
        unsigned free_data_slots = s->slots - s->tx_busy_count - (s->read_enabled ? 1u : 0u);
        if (limit > free_data_slots) limit = free_data_slots;
        if (s->profile == UB_PROFILE_MOCK && limit > s->out_capacity - UB_CONTROL_RESERVE - s->out_count)
            limit = s->out_capacity - UB_CONTROL_RESERVE - s->out_count;
        /* Reserve only existing local slots and already granted remote credit.
         * No waiting to fill a batch, no new protocol roundtrip or allocation. */
        unsigned word = 0;
        uint64_t available = s->tx_free[0];
        while (count < limit && prepared < n - accepted) {
            while (!available && ++word < UB_TX_FREE_WORDS) available = s->tx_free[word];
            if (!available) break;
            unsigned slot = word * 64u + (unsigned)__builtin_ctzll(available);
            available &= available - 1;
            if (count >= s->peer_slot_grant - s->sent_frames || prepared >= s->peer_byte_grant - s->sent_bytes) break;
            size_t take = n - accepted - prepared;
            if (take > s->tx_payload_size) take = s->tx_payload_size;
            uint64_t credit = s->peer_byte_grant - s->sent_bytes - prepared;
            if (take > credit) take = (size_t)credit;
            if (UINT64_MAX - s->sent_bytes - prepared < take || count >= UINT64_MAX - s->sent_frames) {
                fail(s, EOVERFLOW, "stream counter exhausted");
                break;
            }
            unsigned char *b = ub_provider_tx(s->provider, slot);
            put32(b, UB_MAGIC);
            b[4] = (unsigned char)s->wire_version;
            b[5] = 1;
            put16(b + 6, 0);
            memcpy(b + 8, s->session, 16);
            put64(b + 24, s->sent_bytes + prepared);
            put32(b + 32, (uint32_t)take);
            put16(b + 36, (uint16_t)s->header_size);
            put16(b + 38, 0);
            if (s->credit_mode == UB_CREDIT_PIGGYBACK) {
                put64(b + 40, carried_slots);
                put64(b + 48, carried_bytes);
            }
            if (s->read_enabled) put64(b + s->header_size - 8, s->read_ack);
            ub_send_request *request = &requests[count++];
            *request = (ub_send_request){.slot = slot, .length = take + s->header_size, .registered_buffer = registered_buffer, .registered_offset = registered_buffer ? registered_offset + accepted + prepared : 0, .registered_length = registered_buffer ? take : 0};
            if (cursor && cursor->sources) {
                gather_sources(s, b, take, cursor, request);
            } else if (!registered_buffer) {
                ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_TX_COPY);
                if (cursor)
                    gather_write(b + s->header_size, take, cursor);
                else
                    memcpy(b + s->header_size, (const char *)v + accepted + prepared, take);
                ub_prof_end(UB_PROF_STREAM_TX_COPY, sample);
            }
            prepared += take;
        }
        ub_prof_end(UB_PROF_STREAM_TX_PREPARE, prepare_sample);
        if (!count || s->saved_errno) {
            for (unsigned j = 0; j < count; j++) release_sources(s, requests[j].slot);
            break;
        }
        int ret = count == 1 && !registered_buffer && !requests[0].external_count ? ub_provider_send(s->provider, requests[0].slot, requests[0].length)
                                                                                  : ub_provider_send_batch(s->provider, requests, count);
        if (ret) {
            if (ret == -2) {
                for (unsigned j = 0; j < count; j++) {
                    tx_hold(s, requests[j].slot, (unsigned)(requests[j].length - s->header_size));
                    if (registered_buffer) {
                        s->tx_buffer[requests[j].slot] = registered_buffer;
                        s->tx_buffer_refs[registered_buffer - 1]++;
                    }
                }
                s->pending_bytes += prepared;
                fail(s, EIO, "post result uncertain; reconnect without replay");
            } else {
                int saved = errno;
                for (unsigned j = 0; j < count; j++) release_sources(s, requests[j].slot);
                errno = saved;
                if (errno != EAGAIN && errno != ENOMEM && errno != ENOSPC)
                    fail(s, errno, "URMA SEND failed");
                else
                    STATS_ADD(tx_provider_stalls, 1);
            }
            break;
        }
        /* The same accepted batch shares its deadline start. Completion and
         * generation validation still release each slot independently. */
        uint64_t started = s->tx_timeout_ms ? now_ms() : 0;
        for (unsigned j = 0; j < count; j++) {
            unsigned slot = requests[j].slot;
            tx_hold(s, slot, (unsigned)(requests[j].length - s->header_size));
            if (registered_buffer) {
                s->tx_buffer[slot] = registered_buffer;
                s->tx_buffer_refs[registered_buffer - 1]++;
            }
            s->tx_started[slot] = started;
            if (requests[j].external_count) {
                STATS_ADD(tx_object_source_frames, 1);
                for (unsigned k = 0; k < requests[j].external_count; k++)
                    STATS_ADD(tx_object_source_bytes, requests[j].external_source[k]->length);
            }
        }
        if (s->credit_mode == UB_CREDIT_PIGGYBACK && carried_slots > s->advertised_slot_grant) {
            /* Only a wholly successful post advertises credit. Retain already
             * queued/partially sent TCP snapshots: the peer ignores stale ones.
             * An ambiguous post fails the stream above without granting locally. */
            s->advertised_slot_grant = carried_slots;
            update_repost_notify(s);
            if (s->slot_grant == carried_slots && s->byte_grant == carried_bytes) s->credit_pending = 0;
            STATS_ADD(credit_piggyback_tx, 1);
        }
        if (s->read_enabled) s->read_advertised_ack = s->read_ack;
        s->pending_bytes += prepared;
        s->sent_frames += count;
        s->sent_bytes += prepared;
        accepted += prepared;
        budget -= count;
    }
    /* Do not leave an eventfd token behind a successful piggyback. A blocked
     * or partial write that did not advertise the grant still needs progress.
     */
    if (checked_reposts && !s->saved_errno && credit_due(s))
        wake_credit(s);
    /* One interval per observed credit exhaustion, including a fully accepted
     * write that used the last credit. Repeated EAGAIN attempts do not restart
     * it. This is owner-observed elapsed time, including application idleness. */
    if (atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed) &&
        !s->prof_credit_blocked && s->established && !s->saved_errno && !s->closing && !s->control_eof &&
        (s->sent_frames >= s->peer_slot_grant || s->sent_bytes >= s->peer_byte_grant)) {
        s->prof_credit_blocked = 1;
        s->credit_prof = ub_prof_begin(UB_PROF_CREDIT_BLOCKED);
    }
    if (accepted < n && s->established && !s->saved_errno && !s->closing && !s->control_eof) {
        int credit_blocked = s->sent_frames >= s->peer_slot_grant || s->sent_bytes >= s->peer_byte_grant;
        int prof_enabled = atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed) != 0;
        if (credit_blocked) STATS_ADD(tx_credit_stalls, 1);
        if (!credit_blocked || prof_enabled) {
            if (s->tx_busy_count == s->slots) {
                if (!credit_blocked) STATS_ADD(tx_slot_stalls, 1);
                if (prof_enabled && !s->prof_slot_blocked) {
                    s->prof_slot_blocked = 1;
                    s->slot_prof = ub_prof_begin(UB_PROF_TX_SLOT_BLOCKED);
                }
            }
        }
    }
    if (accepted) {
        STATS_ADD(tx_accepted_bytes, accepted);
        if (registered_buffer) STATS_ADD(tx_registered_accepted_bytes, accepted);
        /* Native CQ/control descriptors discover progress after a full write.
         * A partial write blocked on remote credit cannot resume through its
         * own software wake: a remote CREDIT or v2 DATA grant must arrive on
         * a watched descriptor; that progress also polls local TX CQEs.
         * Preserve wakes for TX-slot/provider/budget limits, mock/no-FD paths,
         * and separate FIN/error/buffered-RX/CQ-budget continuation rules. */
        int credit_blocked = s->sent_frames >= s->peer_slot_grant || s->sent_bytes >= s->peer_byte_grant;
        if ((accepted < n && !credit_blocked) || s->profile == UB_PROFILE_MOCK || !s->provider_fd_count)
            wake(s);
        return (ssize_t)accepted;
    }
    errno = s->saved_errno ? s->saved_errno : EAGAIN;
    return -1;
}
static ssize_t write_owned(ub_stream *s, const void *v, size_t n) {
    return write_buffers_owned(s, v, n, NULL, 0, 0);
}
static int tx_buffer_index(const ub_stream *s, unsigned buffer) {
    if (buffer)
        for (unsigned i = 0; i < UB_TX_POOL_MAX; i++)
            if (s->tx_buffer_handles[i] == buffer) return (int)i;
    errno = EINVAL;
    return -1;
}
int ub_stream_read_offer_supported(const ub_stream *s) {
    return s && owner(s) && s->read_enabled && s->established && s->read_window_received && !s->saved_errno && !s->closing;
}
ssize_t ub_stream_write_read_offer_prefixed(ub_stream *s, unsigned buffer, size_t offset, size_t prefix_length, size_t length, unsigned *ready) {
    if (!owner(s)) return -1;
    ssize_t accepted = -1;
    int index = tx_buffer_index(s, buffer);
    if (index < 0) goto out;
    if (!ub_stream_read_offer_supported(s)) {
        errno = s->saved_errno ? s->saved_errno : ENOTSUP;
        goto out;
    }
    size_t capacity = ub_provider_tx_pool_capacity(s->provider);
    if (!length || prefix_length > 1024 || offset > capacity || prefix_length > capacity - offset ||
        length > capacity - offset - prefix_length || offset + prefix_length > UINT32_MAX) {
        errno = EINVAL;
        goto out;
    }
    size_t logical_length = prefix_length + length;
    if (logical_length > s->payload_size || s->header_size + 20 + prefix_length > s->frame_size + UB_FRAME_HEADER) {
        errno = EMSGSIZE;
        goto out;
    }
    if (!writeable(s) || logical_length > s->peer_byte_grant - s->sent_bytes) {
        errno = EAGAIN;
        goto out;
    }
    if (s->read_sent == UINT64_MAX || s->sent_frames == UINT64_MAX || logical_length > UINT64_MAX - s->sent_bytes) {
        fail(s, EOVERFLOW, "READ source sequence exhausted");
        goto out;
    }
    unsigned slot = 0;
    for (unsigned w = 0; w < UB_TX_FREE_WORDS; w++)
        if (s->tx_free[w]) {
            slot = w * 64u + __builtin_ctzll(s->tx_free[w]);
            break;
        }
    unsigned char *b = ub_provider_tx(s->provider, slot);
    put32(b, UB_MAGIC);
    b[4] = s->wire_version;
    b[5] = 2;
    put16(b + 6, 0);
    memcpy(b + 8, s->session, 16);
    put64(b + 24, s->sent_bytes);
    put32(b + 32, (uint32_t)logical_length);
    put16(b + 36, s->header_size);
    put16(b + 38, 0);
    if (s->credit_mode == UB_CREDIT_PIGGYBACK) {
        put64(b + 40, s->slot_grant);
        put64(b + 48, s->byte_grant);
    }
    put64(b + s->header_size - 8, s->read_ack);
    put32(b + s->header_size, index);
    put32(b + s->header_size + 4, offset + prefix_length);
    put64(b + s->header_size + 8, s->read_sent + 1);
    put32(b + s->header_size + 16, prefix_length);
    if (prefix_length) memcpy(b + s->header_size + 20,
                              (char *)ub_provider_tx_pool_data(s->provider, index) + offset, prefix_length);
    int posted = ub_provider_send(s->provider, slot, s->header_size + 20 + prefix_length);
    if (posted == -1) goto out;
    tx_hold(s, slot, (unsigned)logical_length);
    s->tx_buffer[slot] = (unsigned)index + 1;
    s->tx_buffer_refs[index]++;
    s->offer_id[slot] = ++s->read_sent;
    s->offer_offset[slot] = (unsigned)(offset + prefix_length);
    s->offer_length[slot] = (unsigned)length;
    s->tx_started[slot] = s->tx_timeout_ms ? now_ms() : 0;
    s->pending_bytes += logical_length;
    if (posted == -2) {
        fail(s, EIO, "READ offer acceptance uncertain; source retained");
        goto out;
    }
    s->sent_bytes += logical_length;
    s->sent_frames++;
    s->read_advertised_ack = s->read_ack;
    if (s->credit_mode == UB_CREDIT_PIGGYBACK) {
        s->advertised_slot_grant = s->slot_grant;
        s->credit_pending = 0;
        update_repost_notify(s);
    }
    STATS_ADD(read_offers_tx, 1);
    STATS_ADD(read_offer_bytes_tx, length);
    STATS_ADD(tx_accepted_bytes, logical_length);
    STATS_ADD(tx_registered_accepted_bytes, logical_length);
    if (s->profile == UB_PROFILE_MOCK) wake(s);
    accepted = (ssize_t)logical_length;
out:
    if (ready) *ready = ready_owned(s);
    return accepted;
}
ssize_t ub_stream_write_read_offer(ub_stream *s, unsigned buffer, size_t offset, size_t length, unsigned *ready) {
    return ub_stream_write_read_offer_prefixed(s, buffer, offset, 0, length, ready);
}
int ub_stream_tx_buffer_acquire(ub_stream *s, size_t minimum, unsigned *buffer, void **data, size_t *capacity) {
    if (!owner(s)) return -1;
    if (!buffer || !data || !capacity || !minimum) {
        errno = EINVAL;
        return -1;
    }
    if (s->saved_errno || s->closing || s->retire_requested) {
        errno = s->saved_errno ? s->saved_errno : EPIPE;
        return -1;
    }
    if (!s->established) {
        errno = EAGAIN;
        return -1;
    }
    unsigned count = ub_provider_tx_pool_count(s->provider);
    if (!count) {
        errno = ENOTSUP;
        return -1;
    }
    size_t bytes = ub_provider_tx_pool_capacity(s->provider);
    if (minimum > bytes) {
        errno = EMSGSIZE;
        return -1;
    }
    if (count > UB_TX_POOL_MAX) {
        errno = EPROTO;
        return -1;
    }
    for (unsigned i = 0; i < count; i++) {
        if (s->tx_buffer_handles[i] || s->tx_buffer_refs[i]) continue;
        void *address = ub_provider_tx_pool_data(s->provider, i);
        if (!address) {
            errno = EIO;
            return -1;
        }
        uint64_t ticket = atomic_load_explicit(&tx_buffer_next_handle, memory_order_relaxed);
        do {
            if (ticket > UINT_MAX) {
                errno = EOVERFLOW;
                return -1;
            }
        } while (!atomic_compare_exchange_weak_explicit(&tx_buffer_next_handle, &ticket, ticket + 1,
                                                        memory_order_relaxed, memory_order_relaxed));
        s->tx_buffer_handles[i] = (unsigned)ticket;
        *buffer = (unsigned)ticket;
        *data = address;
        *capacity = bytes;
        STATS_ADD(tx_buffer_acquires, 1);
        return 0;
    }
    STATS_ADD(tx_buffer_stalls, 1);
    errno = EAGAIN;
    return -1;
}
int ub_stream_tx_buffer_release(ub_stream *s, unsigned buffer) {
    if (!owner(s)) return -1;
    int index = tx_buffer_index(s, buffer);
    if (index < 0) return -1;
    /* Cleanup does not inspect provider memory, which may already be retired. */
    s->tx_buffer_handles[index] = 0;
    STATS_ADD(tx_buffer_releases, 1);
    return 0;
}
int ub_stream_tx_buffer_busy(const ub_stream *s, unsigned buffer) {
    if (!owner(s)) return -1;
    int index = tx_buffer_index(s, buffer);
    if (index < 0) return -1;
    if (s->saved_errno || s->closing || s->retire_requested) {
        errno = s->saved_errno ? s->saved_errno : EPIPE;
        return -1;
    }
    return s->tx_buffer_refs[index] != 0;
}
ssize_t ub_stream_write_registered_ready(ub_stream *s, unsigned buffer, size_t offset, size_t length, unsigned *ready) {
    return ub_stream_write_registered_ready_checked_pid(s, getpid(), buffer, offset, length, ready);
}
ssize_t ub_stream_write_registered_ready_checked_pid(ub_stream *s, pid_t current_pid, unsigned buffer, size_t offset, size_t length, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    ssize_t result = -1;
    int index = tx_buffer_index(s, buffer);
    if (index >= 0) {
        if (s->saved_errno || s->closing || s->retire_requested) {
            errno = s->saved_errno ? s->saved_errno : EPIPE;
        } else {
            size_t capacity = ub_provider_tx_pool_capacity(s->provider);
            if (offset > capacity || length > capacity - offset) {
                errno = EINVAL;
            } else {
                ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_WRITE);
                result = write_buffers_owned(s, NULL, length, NULL, (unsigned)index + 1, offset);
                ub_prof_end(UB_PROF_STREAM_WRITE, sample);
            }
        }
    }
    if (ready) *ready = ready_owned(s);
    return result;
}
ssize_t ub_stream_write(ub_stream *s, const void *v, size_t n) {
    if (!owner(s)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_WRITE);
    ssize_t result = write_owned(s, v, n);
    ub_prof_end(UB_PROF_STREAM_WRITE, sample);
    return result;
}
static ssize_t writev_sources_owned(ub_stream *s, const struct iovec *iov, const ub_source_ref *sources, int count) {
    if (count < 0 || (count && !iov)) {
        errno = EINVAL;
        return -1;
    }
    if (count == 1 && !sources) return write_owned(s, iov[0].iov_base, iov[0].iov_len);
    if (sources) {
        /* Even after all prior CQEs completed, a later explicit source write
         * must not silently transfer retain/release callbacks to another
         * thread. Ordinary copied writes retain their existing contract. */
        if (s->source_owner_set && !pthread_equal(s->source_owner, pthread_self())) {
            errno = EPERM;
            return -1;
        }
        for (int i = 0; i < count; i++) {
            if (sources[i].object && (!sources[i].retain || !sources[i].release)) {
                errno = EINVAL;
                return -1;
            }
        }
    }
    size_t total = 0;
    int invalid = 0;
    for (int i = 0; i < count; i++) {
        if (!iov[i].iov_len) continue;
        if (!iov[i].iov_base) {
            invalid = 1;
            break;
        }
        size_t n = iov[i].iov_len;
        if (n > (size_t)SSIZE_MAX - total) n = (size_t)SSIZE_MAX - total;
        total += n;
        if (total == (size_t)SSIZE_MAX) break;
    }
    if (!total) {
        if (!invalid) return 0;
        errno = EINVAL;
        return -1;
    }
    ub_write_cursor cursor = {.iov = iov, .sources = sources};
    /* One writev has one 64-WR owner budget. The cursor can advance into a
     * prepared but unposted batch: it is local to this call, and only successful
     * batches contribute to the returned byte prefix. An uncertain batch is
     * pinned/fatal by the shared send path and is never retried here. */
    ssize_t accepted = write_buffers_owned(s, NULL, total, &cursor, 0, 0);
    if (invalid && accepted == (ssize_t)total) errno = EINVAL;
    return accepted;
}
ssize_t ub_stream_writev_ready(ub_stream *s, const struct iovec *iov, int count, unsigned *ready) {
    return ub_stream_writev_ready_checked_pid(s, getpid(), iov, count, ready);
}
ssize_t ub_stream_writev_ready_checked_pid(ub_stream *s, pid_t current_pid, const struct iovec *iov, int count, unsigned *ready) {
    if (!stream_owner_pid(s, current_pid)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_WRITE);
    ssize_t result = writev_sources_owned(s, iov, NULL, count);
    if (ready) *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_WRITE, sample);
    return result;
}
ssize_t ub_stream_writev_sources_ready_checked_pid(ub_stream *s, pid_t pid, const struct iovec *iov, const ub_source_ref *sources, int count, unsigned *ready) {
    if (!stream_owner_pid(s, pid)) return -1;
    ub_prof_token sample = ub_prof_begin(UB_PROF_STREAM_WRITE);
    ssize_t result = writev_sources_owned(s, iov, sources, count);
    if (ready) *ready = ready_owned(s);
    ub_prof_end(UB_PROF_STREAM_WRITE, sample);
    return result;
}
ssize_t ub_stream_writev_sources_ready(ub_stream *s, const struct iovec *iov, const ub_source_ref *sources, int count, unsigned *ready) {
    return ub_stream_writev_sources_ready_checked_pid(s, getpid(), iov, sources, count, ready);
}
ssize_t ub_stream_writev(ub_stream *s, const struct iovec *iov, int count) {
    return ub_stream_writev_ready(s, iov, count, NULL);
}
int ub_stream_event_fd(const ub_stream *s) {
    return owner(s) ? s->epfd : -1;
}
int ub_stream_control_fd(const ub_stream *s) {
    return owner(s) ? s->fd : -1;
}
size_t ub_stream_pending_output(const ub_stream *s) {
    return owner(s) ? s->pending_bytes : 0;
}
size_t ub_stream_memory_usage(const ub_stream *s) {
    if (!s) return 0;
    return sizeof(*s) + (s->tx_sources ? s->slots * sizeof(*s->tx_sources) : 0) + s->slots * sizeof(ub_rx) + s->out_capacity * sizeof(ub_out) + s->in_capacity +
           (s->provider ? ub_provider_memory(s->provider) : 0);
}
const char *ub_stream_error(const ub_stream *s) {
    if (owner(s)) return s->error;
    return errno == EPERM ? "URMA source leases belong to another thread" : "URMA connection inherited across fork";
}
int ub_stream_errno(const ub_stream *s) {
    return ub_stream_errno_checked_pid(s, getpid());
}
int ub_stream_errno_checked_pid(const ub_stream *s, pid_t current_pid) {
    return stream_owner_pid(s, current_pid) ? s->saved_errno : errno;
}
void ub_stream_begin_close(ub_stream *s, int graceful) {
    if (!owner(s)) return;
    /* The public close contract requires external watches to be detached.
     * Acknowledge that even if fail() already marked the stream closing. */
    s->sources_changed |= s->sources_observed;
    s->sources_observed = 0;
    /* Closing does not need more receive credit. Never post a deferred tail
     * to a failed/retiring provider; CQ span cancellation belongs to
     * retirement. */
    s->read_turn_active = s->read_turn_count = 0;
    if (s->closing) return;
    s->closing = 1;
    update_repost_notify(s);
    s->graceful = graceful && s->established && !s->saved_errno;
    s->close_started = now_ms();
    UB_LOG(UB_LOG_INFO, s->log_id, "close_begin", "graceful=%d tx=%" PRIu64 " rx=%" PRIu64 " delivered=%" PRIu64,
           s->graceful, s->sent_bytes, s->received_bytes, s->consumed_bytes);
    wake(s);
}
int ub_stream_close_complete(const ub_stream *s) {
    return owner(s) && s->closing &&
           (s->retired || s->retire_failed || (s->retire_requested && now_ms() - s->retire_started >= s->retire_ms));
}
int ub_stream_destroy_ex(ub_stream *s, char *error, size_t error_size) {
    if (error && error_size) error[0] = '\0';
    if (!s) return 0;
    if (!owner(s)) {
        if (error && error_size)
            snprintf(error, error_size, "%s", errno == EPERM ? "URMA source leases belong to another thread" : "URMA connection inherited across fork");
        return -1;
    }
    if (!s->closing) ub_stream_begin_close(s, 0);
    retire(s);
    int retained = !s->retired;
    if (!retained && ub_provider_destroy(s->provider)) retained = s->retire_failed = 1;
    if (retained) {
        if (error && error_size) {
            char detail[384];
            ub_provider_retirement_diagnostic(s->provider, detail, sizeof(detail));
            snprintf(error, error_size, "%s; close_ms=%llu retire_ms=%llu fin_sent=%d fin_acked=%d pending_bytes=%zu",
                     detail, (unsigned long long)(now_ms() - s->close_started),
                     (unsigned long long)(now_ms() - s->retire_started), s->fin_sent, s->fin_acked, s->pending_bytes);
        }
        if (s->fd >= 0) {
            close(s->fd);
            s->fd = -1;
        }
        if (s->epfd >= 0) {
            close(s->epfd);
            s->epfd = -1;
        }
        if (s->wakefd >= 0) {
            close(s->wakefd);
            s->wakefd = -1;
        }
        quarantine(s);
        errno = EBUSY;
        return -1;
    }
    s->provider = NULL;
    STATS_ADD(connections_closed, 1);
    UB_LOG(UB_LOG_INFO, s->log_id, "destroy", "errno=%d tx=%" PRIu64 " rx=%" PRIu64 " delivered=%" PRIu64,
           s->saved_errno, s->sent_bytes, s->received_bytes, s->consumed_bytes);
    release_heap(s);
    return 0;
}
int ub_stream_destroy(ub_stream *s) {
    return ub_stream_destroy_ex(s, NULL, 0);
}
const char *ub_stream_completion_mode(void) {
    return ub_provider_completion_mode();
}
const char *ub_stream_provider_name(void) {
    return ub_provider_name();
}
size_t ub_stream_quarantine_bytes(void) {
    return atomic_load(&retained_bytes);
}
size_t ub_stream_reap_quarantine(unsigned budget) {
    /* A fork child must not touch inherited locks or parent provider handles. */
    if (!budget || atomic_load(&quarantine_owner) != getpid() || atomic_flag_test_and_set_explicit(&reaper_lock, memory_order_acquire)) return 0;
    if (!reap_pending) {
        if (reap_prefer_retry && reap_retry) {
            reap_pending = reap_retry;
            reap_retry = NULL;
        } else {
            reap_pending = atomic_exchange(&retained_streams, NULL);
            if (!reap_pending) {
                reap_pending = reap_retry;
                reap_retry = NULL;
            }
        }
        reap_prefer_retry = !reap_prefer_retry;
    }
    size_t reclaimed = 0;
    while (budget-- && reap_pending) {
        ub_stream *s = reap_pending;
        reap_pending = s->quarantine_next;
        /* A global SDK reaper may run on a different thread from application
         * object callbacks. Keep its full closure untouched until that owner
         * reaps, but continue this bounded pass over unrelated connections. */
        if (s->source_pins && !pthread_equal(s->source_owner, pthread_self())) {
            s->quarantine_next = reap_retry;
            reap_retry = s;
            continue;
        }
        int result = s->retire_failed ? -1 : retire(s);
        if (result > 0) {
            size_t bytes = ub_stream_memory_usage(s);
            if (!ub_provider_destroy(s->provider)) {
                s->provider = NULL;
                atomic_fetch_sub(&retained_bytes, bytes);
                if (s->created) STATS_ADD(connections_closed, 1);
                STATS_ADD(connections_reaped, 1);
                UB_LOG(UB_LOG_INFO, s->log_id, "quarantine_reaped", "bytes=%zu", bytes);
                release_heap(s);
                reclaimed++;
                continue;
            }
            result = -1;
        }
        if (result < 0) {
            /* Failed destructive operations are terminal, even if a later
             * provider probe could appear to succeed. Keep the whole closure. */
            s->retire_failed = 1;
            s->quarantine_next = reap_terminal;
            reap_terminal = s;
        } else {
            s->quarantine_next = reap_retry;
            reap_retry = s;
        }
    }
    atomic_flag_clear_explicit(&reaper_lock, memory_order_release);
    return reclaimed;
}
