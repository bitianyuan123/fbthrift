/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_TRANSPORT_MOCK
#define _GNU_SOURCE
#include "ub_provider.h"
#include "ub_log.h"
#include "ub_prof.h"
#include "ub_memory.h"
#include <urma_api.h>
/* PORT selection is a provider extension: compile it only against the matching
 * installed header; never reproduce its private opcode or structure layout. */
#if defined(__has_include)
#if __has_include(<urma_ubagg.h>)
#include <urma_ubagg.h>
#ifdef BONDP_USER_CTL_BONDING
#define UB_HAVE_BOND_PORT 1
#endif
#endif
#endif
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define UB_RX_ID (UINT64_C(1) << 63)
#define UB_RETIRE_ATTEMPTS 128u
#define UB_MAX_CONTROL_WORKERS 16u
#define UB_CONTROL_STACK_SIZE (512u * 1024u)
#define UB_MAX_SHARED_CONTEXTS 8u
#define UB_ARENA_CACHE_SLOTS 4u
#define UB_ARENA_CACHE_MAX_MIB 64u
#define UB_NOTIFICATION_BATCH 16u
static size_t arena_cache_limit, arena_cache_bytes;
static int separate_tx_cq;
static uint32_t requested_inline_bytes;
static ub_resource_config resource_config;
static _Thread_local int rx_worker_call;
static urma_place_order_t wr_place_order = URMA_STRONG_ORDER;
// clang-format off
#define UB_API_LIST(X) \
    X(init) \
    X(uninit) \
    X(get_device_by_name) \
    X(query_device) \
    X(create_context) \
    X(delete_context) \
    X(create_jfce) \
    X(delete_jfce) \
    X(create_jfc) \
    X(delete_jfc) \
    X(create_jfr) \
    X(delete_jfr) \
    X(create_jetty) \
    X(delete_jetty) \
    X(modify_jetty) \
    X(import_jetty) \
    X(unimport_jetty) \
    X(bind_jetty) \
    X(unbind_jetty) \
    X(register_seg) \
    X(unregister_seg) \
    X(import_seg) \
    X(unimport_seg) \
    X(post_jetty_send_wr) \
    X(post_jetty_recv_wr) \
    X(poll_jfc) \
    X(rearm_jfc) \
    X(wait_jfc) \
    X(ack_jfc) \
    X(get_async_event) \
    X(ack_async_event) \
    X(flush_jetty)
// clang-format on
struct ub_api {
#define DECLARE(name) __typeof__(&urma_##name) name;
    UB_API_LIST(DECLARE)
    __typeof__(&urma_set_context_opt) set_context_opt;
    __typeof__(&urma_user_ctl) user_ctl;
    urma_status_t (*register_log_func)(void (*callback)(int, char *));
#undef DECLARE
};
static struct ub_api api;
static void *library;
static pthread_mutex_t library_lock = PTHREAD_MUTEX_INITIALIZER;
static atomic_uint library_refs;
static atomic_int library_initialized;
static int library_complete, library_init_error;
const char *ub_provider_completion_mode(void) {
    if (atomic_load_explicit(&library_initialized, memory_order_acquire) <= 0) return "uninitialized";
    return separate_tx_cq ? "separate" : "shared";
}
const char *ub_provider_wr_place_order(void) {
    if (atomic_load_explicit(&library_initialized, memory_order_acquire) <= 0) return "uninitialized";
    return wr_place_order == URMA_NO_ORDER ? "none" : "strong";
}
const char *ub_provider_rx_cq_mode(void) {
    if (atomic_load_explicit(&library_initialized, memory_order_acquire) <= 0)
        return "uninitialized";
    return resource_config.rx_cq_thread ? "thread" : "owner";
}
unsigned ub_provider_rx_worker_spin_us(void) {
    return atomic_load_explicit(&library_initialized, memory_order_acquire) > 0 ? resource_config.rx_worker_spin_us : 0;
}
unsigned ub_provider_rx_worker_adaptive(void) {
    return atomic_load_explicit(&library_initialized, memory_order_acquire) > 0 ? resource_config.rx_worker_adaptive : 0;
}
unsigned ub_provider_write_notify_prepost(void) {
    return atomic_load_explicit(&library_initialized, memory_order_acquire) > 0 ? resource_config.write_notify_prepost : 0;
}
unsigned ub_provider_rx_replace(void) {
    return atomic_load_explicit(&library_initialized, memory_order_acquire) > 0 ? resource_config.rx_replace : 0;
}
static atomic_uint control_workers;
static _Atomic pid_t library_owner;
static struct {
#define DECLARE_STAT(name) _Atomic uint64_t name;
    UB_NATIVE_STATS_FIELDS(DECLARE_STAT)
#undef DECLARE_STAT
} native_stats;
#define STAT_ADD(name, value) atomic_fetch_add_explicit(&native_stats.name, (uint64_t)(value), memory_order_relaxed)
#define STAT_INC(name) STAT_ADD(name, 1)
static enum ub_memory_policy native_memory_policy;
static int configure_memory(char *error, size_t n) {
    if (ub_memory_policy_parse(getenv("KV_URMA_MEMORY_POLICY"), &native_memory_policy)) {
        if (n)
            snprintf(error, n, "KV_URMA_MEMORY_POLICY must be default, huge or base");
        return -1;
    }
    atomic_store_explicit(&native_stats.native_memory_policy, native_memory_policy, memory_order_relaxed);
    return 0;
}
static void *native_memory_map(size_t bytes) {
    ub_memory_observation observation;
    void *memory = ub_memory_map(bytes, 1, native_memory_policy, &observation);
#define NATIVE_MEMORY_POLICY(name)                                                                                     \
    atomic_store_explicit(&native_stats.native_memory_##name, observation.name, memory_order_relaxed);
    UB_MEMORY_POLICY_FIELDS(NATIVE_MEMORY_POLICY, )
#undef NATIVE_MEMORY_POLICY
#define NATIVE_MEMORY_COUNTER(name) STAT_ADD(native_memory_##name, observation.name);
    UB_MEMORY_COUNTER_FIELDS(NATIVE_MEMORY_COUNTER, )
#undef NATIVE_MEMORY_COUNTER
    return memory;
}
void ub_provider_get_stats(ub_stats *out) {
    if (!out) return;
#define LOAD_STAT(name) out->name = atomic_load_explicit(&native_stats.name, memory_order_relaxed);
    UB_NATIVE_STATS_FIELDS(LOAD_STAT)
#undef LOAD_STAT
}
enum retirement_stage {
    RETIRE_IDLE,
    RETIRE_WAIT_CONNECT,
    RETIRE_WAIT_WORKER,
    RETIRE_MODIFY_ERROR,
    RETIRE_NOTIFICATIONS,
    RETIRE_POLL,
    RETIRE_FLUSH,
    RETIRE_UNBIND,
    RETIRE_DELETE_JETTY,
    RETIRE_UNIMPORT,
    RETIRE_DELETE_JFR,
    RETIRE_UNREGISTER_SEG,
    RETIRE_FINAL_NOTIFICATIONS,
    RETIRE_DELETE_RX_JFC,
    RETIRE_DELETE_TX_JFC,
    RETIRE_DELETE_JFCE,
    RETIRE_RELEASE_CONTEXT,
    RETIRE_RELEASE_LIBRARY,
    RETIRE_COMPLETE
};
enum shared_context_state { CONTEXT_UNUSED,
                            CONTEXT_INITIALIZING,
                            CONTEXT_READY,
                            CONTEXT_FAILED };
enum context_fault_reason {
    CONTEXT_FAULT_POLL = -1,
    CONTEXT_FAULT_FD = -2,
    CONTEXT_FAULT_GET = -3,
    CONTEXT_FAULT_INIT = -4,
    CONTEXT_FAULT_UNKNOWN = -5
};
static const char *context_fault_name(int reason) {
    switch (reason) {
    case CONTEXT_FAULT_POLL: return "async_poll";
    case CONTEXT_FAULT_FD: return "async_fd";
    case CONTEXT_FAULT_GET: return "get_async_event";
    case CONTEXT_FAULT_INIT: return "initialization";
    case CONTEXT_FAULT_UNKNOWN: return "unknown_event";
    default: return "async_event";
    }
}
struct ub_cached_arena {
    void *memory;
    urma_target_seg_t *segment;
    size_t size, stride;
    unsigned slots, tx_pool_count;
    size_t tx_pool_capacity, tx_pool_stride;
};
/* Entries, including failed initialization attempts, are process-owned and
 * never reused. A healthy idle context deliberately remains resident. */
struct ub_shared_context {
    char device[URMA_MAX_NAME];
    uint32_t eid_index, profile;
    urma_context_t *context;
    atomic_int state, stop;
    pthread_t thread;
    int async_started, device_failed;
    uint64_t refs;
    struct ub_provider *providers;
    struct ub_cached_arena arenas[UB_ARENA_CACHE_SLOTS];
};
static struct ub_shared_context shared_contexts[UB_MAX_SHARED_CONTEXTS];
static pthread_mutex_t context_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t next_route_id;
struct ub_provider {
    uint64_t log_id;
    struct ub_shared_context *shared;
    struct ub_provider *context_next;
    uint64_t route_id;
    atomic_int async_fault, async_retiring;
    urma_context_t *context;
    urma_jfce_t *jfce;
    urma_jfce_t *read_jfce; /* Owner-only wake for local READ completions. */
    urma_jfc_t *jfc;    /* RX CQ, or the original shared TX/RX CQ. */
    urma_jfc_t *tx_jfc; /* Separate TX CQ; armed only for explicit READ. */
    unsigned poll_tx_first;
    urma_jfr_t *jfr;
    urma_jetty_t *jetty;
    urma_target_jetty_t *target;
    urma_target_seg_t *segment;
    urma_token_t token;
    unsigned char endpoint[UB_ENDPOINT_SIZE];
    void *arena;
    size_t arena_size, stride;
    size_t tx_pool_offset, tx_pool_stride, tx_pool_capacity;
    unsigned tx_pool_count, rx_replace;
    unsigned write_mode, write_peer_slots, write_notify_prepost;
    size_t write_target_size, write_peer_stride;
    void *write_target;
    urma_target_seg_t *write_segment, *write_remote_segment;
    urma_seg_t write_peer_segment;
    urma_token_t write_token, write_peer_token;
    urma_sge_t write_dst[UB_MAX_SLOTS];
    /* TX sequence belongs to the application owner. Once attached, the RX
     * sequence, target-to-notification mapping and active bits belong only to
     * the RX worker. With early notification repost, atomic target leases replace
     * the owner-to-worker repost command; physical RQ ownership stays here. */
    uint64_t write_tx_sequence, write_rx_sequence;
    unsigned write_rq[UB_MAX_SLOTS];
    unsigned char write_active[UB_MAX_SLOTS];
    int write_exposed, write_import_ready, write_peer_quiet;
    unsigned read_enabled, read_peer_count, read_peer_capacity;
    size_t read_peer_stride;
    uint64_t max_read_size;
    int read_exposed, read_import_ready, read_events_pending;
    urma_target_seg_t *read_segment, *read_remote_segment;
    urma_seg_t read_peer_segment;
    urma_token_t read_token, read_peer_token;
    unsigned char tx_is_read[UB_MAX_SLOTS];
    /* Worker owns hardware RQ -> buffer. A published software lease owns its
     * old buffer until the application returns it through the SPSC queue. */
    unsigned rx_buffer_id[UB_MAX_SLOTS], rx_lease_buffer[UB_MAX_SLOTS];
    struct ub_rx_executor *rx_exec;
    urma_sge_t rx_sge[UB_MAX_SLOTS];
    urma_jfr_wr_t rx_wr[UB_MAX_SLOTS];
    urma_sge_t tx_sge[UB_MAX_SLOTS][5];
    unsigned source_sge_capacity, frame_header_size;
    urma_jfs_wr_t tx_wr[UB_MAX_SLOTS];
    unsigned slots, pending_events;
    /* Owner-thread accounting for accepted or uncertain, still pinned SENDs.
     * Every SEND requests its own completion. This is not a DMA retirement
     * barrier: cleanup must still poll/flush and successfully delete Jetty. */
    unsigned tx_outstanding;
    uint32_t inline_bytes; /* Whole SEND frame, including the stream header. */
    urma_tp_type_t tp_type;
    unsigned char rx_posted[UB_MAX_SLOTS], tx_posted[UB_MAX_SLOTS];
    size_t tx_posted_length[UB_MAX_SLOTS];
    uint64_t rx_generation[UB_MAX_SLOTS], tx_generation[UB_MAX_SLOTS];
    ub_prof_token tx_prof[UB_MAX_SLOTS];
    int notifyfd, acquired, bound, error_mode;
    int worker_started, worker_joined, retire_started, connect_requested;
    pthread_t worker;
    atomic_int connect_state, retire_state;
    int retire_counted;
    atomic_int retire_result_counted;
    atomic_int retire_stage, retire_last_poll, retire_last_flush;
    atomic_uint retire_attempts, retire_flush_batch;
    /* Cold-path single writer: owner before worker creation, then retirement
     * worker. Diagnostics must not pair a new stage with an old timestamp. */
    atomic_uint retire_metadata_seq;
    atomic_uint_fast64_t retire_stage_started_ns;
    atomic_int retire_worker_tid;
    char error[256];
};
static void signal_worker(ub_provider *p);
static int rx_executor_prepare(ub_provider *p);
static int rx_write_target_claim(ub_provider *p, unsigned slot);
static int rx_executor_attach(ub_provider *p);
static int rx_executor_detach(ub_provider *p);
static void rx_executor_free(ub_provider *p);
static size_t rx_executor_memory(ub_provider *p);
static int rx_executor_attached(ub_provider *p);
static int rx_executor_error(ub_provider *p);
static int rx_executor_fail(ub_provider *p, const char *text, int code);
static int rx_executor_repost(ub_provider *p, const unsigned *slots, unsigned count);
static int rx_executor_repost_check(ub_provider *p, const unsigned *slots, unsigned char *states, unsigned count);
static void rx_executor_repost_notify(ub_provider *p, int enabled);
static int rx_executor_poll(ub_provider *p, ub_completion *out, unsigned n, unsigned events);
static int rx_executor_owner_fd(ub_provider *p);
static int rx_cycle_post_begin(ub_provider *p, uint32_t every);
static void rx_cycle_post_end(ub_provider *p, int selected, int success, uint64_t timestamp);
static int create_small_thread(pthread_t *thread, void *(*entry)(void *), void *arg);
static int context_acquire(ub_provider *p, const ub_config *c, urma_device_t *dev);
static void context_release(ub_provider *p);
static void retirement_result(ub_provider *p, int result) {
    if (atomic_exchange_explicit(&p->retire_result_counted, 1, memory_order_relaxed)) return;
    if (result > 0)
        STAT_INC(native_retire_successes);
    else
        STAT_INC(native_retire_errors);
}
static const char *retirement_stage_name(int stage) {
    static const char *const names[] = {
        "not_started", "wait_connect", "wait_worker",
        "modify_jetty(ERROR)", "notifications", "poll_jfc", "flush_jetty",
        "unbind_jetty", "delete_jetty", "unimport_jetty", "delete_jfr",
        "unregister_seg", "final_notifications", "delete_rx_jfc", "delete_tx_jfc", "delete_jfce",
        "release_context", "release_library", "complete"};
    return stage >= 0 && (unsigned)stage < sizeof(names) / sizeof(names[0]) ? names[stage] : "unknown";
}
static uint64_t retirement_now_ns(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}
static void retirement_stage(ub_provider *p, enum retirement_stage stage) {
    /* Repeated wait_connect/wait_worker probes must preserve the start of the
     * wait, rather than resetting its age on each maintenance tick. */
    if (atomic_load(&p->retire_stage) == (int)stage) return;
    uint64_t started = retirement_now_ns();
    atomic_fetch_add(&p->retire_metadata_seq, 1);
    atomic_store(&p->retire_stage, stage);
    atomic_store(&p->retire_stage_started_ns, started);
    atomic_fetch_add(&p->retire_metadata_seq, 1);
    UB_LOG(UB_LOG_DEBUG, p->log_id, "retire_stage", "stage=%s", retirement_stage_name(stage));
}
struct retirement_metadata {
    int stage, worker_tid;
    uint64_t started_ns;
};
static int retirement_metadata_snapshot(ub_provider *p, struct retirement_metadata *out) {
    /* Sequentially consistent atomics make the cold-path sequence proof
     * explicit. Bounded retries never stall the owner behind a descheduled
     * writer; unknown is preferable to a mixed stage/time/TID snapshot. */
    for (unsigned attempt = 0; attempt < 8; attempt++) {
        unsigned before = atomic_load(&p->retire_metadata_seq);
        if (before & 1) continue;
        struct retirement_metadata snapshot = {
            .stage = atomic_load(&p->retire_stage),
            .worker_tid = atomic_load(&p->retire_worker_tid),
            .started_ns = atomic_load(&p->retire_stage_started_ns)};
        if (before == atomic_load(&p->retire_metadata_seq)) {
            *out = snapshot;
            return 1;
        }
    }
    return 0;
}
void ub_provider_retirement_diagnostic(ub_provider *p, char *error, size_t size) {
    if (!error || !size) return;
    if (!p) {
        snprintf(error, size, "retirement: no provider");
        return;
    }
    int state = atomic_load_explicit(&p->retire_state, memory_order_acquire);
    struct retirement_metadata metadata = {.stage = -1};
    int consistent = retirement_metadata_snapshot(p, &metadata);
    char age[32] = "unknown", tid[24] = "unknown";
    uint64_t now = retirement_now_ns();
    if (consistent && metadata.started_ns && now >= metadata.started_ns)
        snprintf(age, sizeof(age), "%llu", (unsigned long long)((now - metadata.started_ns) / UINT64_C(1000000)));
    if (consistent && metadata.worker_tid > 0)
        snprintf(tid, sizeof(tid), "%d", metadata.worker_tid);
    unsigned attempts = atomic_load_explicit(&p->retire_attempts, memory_order_relaxed);
    int polled = atomic_load_explicit(&p->retire_last_poll, memory_order_relaxed);
    int flushed = atomic_load_explicit(&p->retire_last_flush, memory_order_relaxed);
    unsigned batch = atomic_load_explicit(&p->retire_flush_batch, memory_order_relaxed);
    /* Pending diagnostics use only atomics, never worker-owned pointers or error
     * text. A terminal release/acquire publishes the worker's final error. */
    const char *detail = state < 0 ? p->error : "";
    snprintf(error, size, "retirement %s: stage=%s stage_age_ms=%s worker_tid=%s attempts=%u poll=%d flush=%d batch=%u%s%s",
             state < 0 ? "failed" : state > 0 ? "complete"
                                              : "pending",
             retirement_stage_name(metadata.stage), age, tid, attempts, polled, flushed, batch,
             detail[0] ? ": " : "", detail);
}
static void put32(void *v, uint32_t n) {
    n = htonl(n);
    memcpy(v, &n, sizeof(n));
}
static uint32_t get32(const void *v) {
    uint32_t n;
    memcpy(&n, v, sizeof(n));
    return ntohl(n);
}
static uint64_t window_get64(const void *v) {
    return ((uint64_t)get32(v) << 32) | get32((const char *)v + 4);
}
static void window_put64(void *v, uint64_t n) {
    put32(v, (uint32_t)(n >> 32));
    put32((char *)v + 4, (uint32_t)n);
}
static int set_error(ub_provider *p, const char *op, int code) {
    errno = code > 0 && code < URMA_FAIL ? code : EIO;
    if (rx_worker_call) {
        char text[256];
        snprintf(text, sizeof(text), "%s failed (status=%d, errno=%d)", op, code,
                 errno);
        return rx_executor_fail(p, text, errno);
    }
    snprintf(p->error, sizeof(p->error), "%s failed (status=%d, errno=%d)", op, code, errno);
    UB_LOG(UB_LOG_ERROR, p->log_id, "native_error", "%s", p->error);
    return -1;
}
/* Called only by the current provider owner: the connect worker while it owns
 * setup, or the event loop after acquiring its completed state. The context
 * consumer publishes only an atomic reason and never touches error text. */
static int provider_async_error(ub_provider *p) {
    int reason = atomic_load_explicit(&p->async_fault, memory_order_acquire);
    if (!reason) return 0;
    char operation[160];
    snprintf(operation, sizeof(operation), "URMA asynchronous fault source=%s event_type=%d%s", context_fault_name(reason), reason > 0 ? reason - 1 : -1,
             p->shared && atomic_load_explicit(&p->shared->state, memory_order_acquire) == CONTEXT_FAILED
                 ? " context failed; process restart required"
                 : " connection failed");
    return set_error(p, operation, EIO);
}
static int require_capability(ub_provider *p, const char *field, uint64_t reported, uint64_t required, int mask) {
    if (mask ? (reported & required) == required : reported >= required) return 0;
    errno = ENOTSUP;
    snprintf(p->error, sizeof(p->error), "URMA capability %s: reported=%llu, %s%llu (errno=%d)",
             field, (unsigned long long)reported, mask ? "required_mask=" : "required>=",
             (unsigned long long)required, errno);
    UB_LOG(UB_LOG_ERROR, p->log_id, "capability_error", "%s", p->error);
    return -1;
}
static int library_failed(char *error, size_t n) {
    if (n) snprintf(error, n, "urma_init failed (status=%d); process restart required", library_init_error);
    errno = ENODEV;
    return -1;
}
/* The callback is process-global and can run on provider threads. Register once
 * before init, never route through serverLog or call back into URMA. */
static void library_log_callback(int level, char *message) {
    int saved = errno;
    int mapped = level <= 3 ? UB_LOG_ERROR : level <= 4 ? UB_LOG_WARNING
                                         : level <= 6   ? UB_LOG_INFO
                                                        : UB_LOG_DEBUG;
    ub_log_external(mapped, "liburma", message ? message : "");
    errno = saved;
}
static void configure_library_logging(void) {
    const char *capture = getenv("KV_URMA_CAPTURE_URMA_LOG");
    if (!capture || strcmp(capture, "1")) return;
    const char *directory = getenv("KV_URMA_LOG_DIR");
    const char *failure = NULL;
    if (!directory || !*directory || !ub_log_file_ready())
        failure = "private transport log file unavailable";
    else if (!api.register_log_func)
        failure = "liburma does not export urma_register_log_func";
    else if (api.register_log_func(library_log_callback))
        failure = "urma_register_log_func rejected callback";
    if (failure) {
        /* Explicit capture failures must remain visible even with tracing off. */
        ub_log_capture_warning(failure);
        UB_LOG(UB_LOG_WARNING, 0, "library_log_capture", "enabled=0 reason=%s", failure);
    } else {
        UB_LOG(UB_LOG_INFO, 0, "library_log_capture", "enabled=1 source=liburma,bond UDMA_requires_syslog=1");
    }
}
static void format_eid(char out[33], const unsigned char eid[16]) {
    static const char digits[] = "0123456789abcdef";
    for (unsigned i = 0; i < 16; i++) {
        out[i * 2] = digits[eid[i] >> 4];
        out[i * 2 + 1] = digits[eid[i] & 15];
    }
    out[32] = 0;
}
/* Startup-only process policy; zero retains the original no-cache behavior. */
static int configure_arena_cache(char *error, size_t n) {
    const char *text = getenv("KV_URMA_ARENA_CACHE_MIB");
    unsigned mib = 0;
    if (text) {
        if (!*text) goto invalid;
        for (const char *c = text; *c; c++) {
            if (*c < '0' || *c > '9' || mib > UB_ARENA_CACHE_MAX_MIB / 10) goto invalid;
            mib = mib * 10 + (unsigned)(*c - '0');
            if (mib > UB_ARENA_CACHE_MAX_MIB) goto invalid;
        }
    }
    arena_cache_limit = (size_t)mib * 1024 * 1024;
    atomic_store_explicit(&native_stats.native_arena_cache_limit_bytes, arena_cache_limit, memory_order_relaxed);
    UB_LOG(UB_LOG_INFO, 0, "arena_cache_config", "limit_bytes=%zu slots_per_context=%u", arena_cache_limit, UB_ARENA_CACHE_SLOTS);
    return 0;
invalid:
    if (n) snprintf(error, n, "KV_URMA_ARENA_CACHE_MIB must be an integer from 0 to %u", UB_ARENA_CACHE_MAX_MIB);
    errno = EINVAL;
    return -1;
}
/* Startup-only experiment: TX CQEs remain mandatory; only their notification
 * FD is omitted. Quiet TX reclamation therefore needs the public <=10ms owner
 * progress contract, just like other maintenance work. */
static int configure_tx_cq(char *error, size_t n) {
    const char *mode = getenv("KV_URMA_TX_CQ_MODE");
    if (!mode || !strcmp(mode, "shared"))
        separate_tx_cq = 0;
    else if (!strcmp(mode, "separate"))
        separate_tx_cq = 1;
    else {
        if (n) snprintf(error, n, "KV_URMA_TX_CQ_MODE must be shared or separate");
        errno = EINVAL;
        return -1;
    }
    UB_LOG(UB_LOG_INFO, 0, "tx_cq_config", "mode=%s tx_notification=%u",
           separate_tx_cq ? "separate" : "shared", !separate_tx_cq);
    return 0;
}
/* Startup-only diagnostic experiment. Receiver CQ ordering and one local CQE
 * per SEND remain mandatory; only cross-WR execution ordering is selectable.
 * The default retains the established hardware behavior. */
static int configure_wr_place_order(char *error, size_t n) {
    const char *order = getenv("KV_URMA_WR_PLACE_ORDER");
    if (!order || !strcmp(order, "strong"))
        wr_place_order = URMA_STRONG_ORDER;
    else if (!strcmp(order, "none"))
        wr_place_order = URMA_NO_ORDER;
    else {
        if (n) snprintf(error, n, "KV_URMA_WR_PLACE_ORDER must be strong or none");
        errno = EINVAL;
        return -1;
    }
    return 0;
}
/* Startup-only opt-in. Zero disables our inline flag even when the provider
 * assigns a nonzero default max_inline_data. Device and returned Jetty limits
 * are checked before this connection can post any SEND. */
static int configure_inline(char *error, size_t n) {
    const char *text = getenv("KV_URMA_INLINE_BYTES");
    uint32_t bytes = 0;
    if (text) {
        if (!*text)
            goto invalid;
        for (const char *c = text; *c; c++) {
            if (*c < '0' || *c > '9')
                goto invalid;
            unsigned digit = (unsigned)(*c - '0');
            if (bytes > (UINT32_MAX - digit) / 10)
                goto invalid;
            bytes = bytes * 10 + digit;
        }
    }
    requested_inline_bytes = bytes;
    /* Parsed process policy, not a claim about every device's capability. */
    atomic_store_explicit(&native_stats.native_inline_limit_bytes, bytes, memory_order_relaxed);
    return 0;
invalid:
    if (n)
        snprintf(error, n, "KV_URMA_INLINE_BYTES must be an integer from 0 to %u", UINT32_MAX);
    errno = EINVAL;
    return -1;
}
static int library_acquire(char *error, size_t n) {
    pid_t pid = getpid(), expected = 0;
    atomic_compare_exchange_strong(&library_owner, &expected, pid);
    if (atomic_load(&library_owner) != pid) {
        if (n) snprintf(error, n, "liburma cannot be initialized after fork; exec a new process");
        errno = ECHILD;
        return -1;
    }
    if (ub_prof_init(error, n)) return -1;
    int initialized = atomic_load_explicit(&library_initialized, memory_order_acquire);
    if (initialized > 0) goto acquired;
    if (initialized < 0) return library_failed(error, n);
    int lock = pthread_mutex_trylock(&library_lock);
    if (lock) {
        /* A first initializer may have published success just before unlock. */
        initialized = atomic_load_explicit(&library_initialized, memory_order_acquire);
        if (initialized > 0) goto acquired;
        if (initialized < 0) return library_failed(error, n);
        if (n) snprintf(error, n, "liburma initialization busy or unavailable (lock=%d)", lock);
        errno = lock == EBUSY ? EAGAIN : lock;
        return -1;
    }
    initialized = atomic_load_explicit(&library_initialized, memory_order_acquire);
    if (initialized) {
        pthread_mutex_unlock(&library_lock);
        if (initialized < 0) return library_failed(error, n);
        goto acquired;
    }
    if (configure_arena_cache(error, n) || configure_tx_cq(error, n) ||
        configure_wr_place_order(error, n) || configure_inline(error, n) ||
        ub_resource_config_read(&resource_config, error, n) || configure_memory(error, n)) {
        pthread_mutex_unlock(&library_lock);
        return -1;
    }
    atomic_store(&native_stats.native_rx_worker_spin_us, resource_config.rx_worker_spin_us);
    atomic_store(&native_stats.native_rx_worker_adaptive, resource_config.rx_worker_adaptive);
    atomic_store(&native_stats.native_rx_replace, resource_config.rx_replace);
    atomic_store(&native_stats.native_write_notify_prepost, resource_config.write_notify_prepost);
    atomic_store(&native_stats.native_tx_pool_chunks,
                 resource_config.tx_pool_chunks);
    atomic_store(&native_stats.native_tx_pool_chunk_bytes,
                 resource_config.tx_pool_chunk_bytes);
    if (!library) {
        library = dlopen("liburma.so.0", RTLD_NOW | RTLD_LOCAL);
        if (!library) library = dlopen("liburma.so", RTLD_NOW | RTLD_LOCAL);
        if (!library) {
            if (n) snprintf(error, n, "liburma unavailable: %s", dlerror());
            goto fail;
        }
    }
    if (!library_complete) {
#define LOAD(name)                                                       \
    do {                                                                 \
        void *symbol = dlsym(library, "urma_" #name);                    \
        if (!symbol) {                                                   \
            if (n) snprintf(error, n, "liburma missing urma_%s", #name); \
            goto fail;                                                   \
        }                                                                \
        memcpy(&api.name, &symbol, sizeof(symbol));                      \
    } while (0);
        UB_API_LIST(LOAD)
#undef LOAD
        /* Optional APIs must not make an existing physical RTP deployment
         * depend on a newer aggregation extension. Selection checks them. */
        void *option = dlsym(library, "urma_set_context_opt");
        memcpy(&api.set_context_opt, &option, sizeof(option));
        option = dlsym(library, "urma_user_ctl");
        memcpy(&api.user_ctl, &option, sizeof(option));
        option = dlsym(library, "urma_register_log_func");
        memcpy(&api.register_log_func, &option, sizeof(option));
        library_complete = 1;
    }
    configure_library_logging();
    if (ub_log_enabled(UB_LOG_INFO)) {
        Dl_info info = {0};
        void *symbol = NULL;
        memcpy(&symbol, &api.init, sizeof(symbol));
        dladdr(symbol, &info);
        ub_log_event(UB_LOG_INFO, 0, "library_init", "library=%s", info.dli_fname ? info.dli_fname : "unknown");
        /* Build-time evidence for comparison with the installed SDK/tools;
         * matching sizes and offsets alone do not establish ABI compatibility. */
        ub_log_event(UB_LOG_INFO, 0, "compiled_abi",
                     "cr_size=%zu cr_status_offset=%zu cr_user_ctx_offset=%zu cr_flag_offset=%zu "
                     "cr_local_id_offset=%zu cr_remote_id_offset=%zu jetty_id_size=%zu eid_size=%zu",
                     sizeof(urma_cr_t), offsetof(urma_cr_t, status), offsetof(urma_cr_t, user_ctx),
                     offsetof(urma_cr_t, flag), offsetof(urma_cr_t, local_id), offsetof(urma_cr_t, remote_id),
                     sizeof(urma_jetty_id_t), sizeof(urma_eid_t));
    }
    urma_init_attr_t config = {0};
    STAT_INC(native_library_init_attempts);
    int ret = api.init(&config);
    UB_LOG(ret ? UB_LOG_ERROR : UB_LOG_INFO, 0, "library_init_result", "status=%d", ret);
    if (ret) {
        STAT_INC(native_library_init_errors);
        /* Init may have partially modified provider-global state. Do not
         * repeatedly initialize that uncertain instance on later accepts. */
        library_init_error = ret;
        atomic_store_explicit(&library_initialized, -1, memory_order_release);
        pthread_mutex_unlock(&library_lock);
        return library_failed(error, n);
    }
    STAT_INC(native_library_init_successes);
    /* API pointers and provider-global initialization become immutable after
     * publication. They outlive every connection; last-close never tears down
     * provider threads or unloads their DSOs while a new connection arrives. */
    atomic_store_explicit(&library_initialized, 1, memory_order_release);
    pthread_mutex_unlock(&library_lock);
acquired:
    atomic_fetch_add_explicit(&library_refs, 1, memory_order_relaxed);
    STAT_INC(native_library_acquires);
    return 0;
fail:
    pthread_mutex_unlock(&library_lock);
    errno = ENODEV;
    return -1;
}
static void library_release(void) {
    atomic_fetch_sub_explicit(&library_refs, 1, memory_order_relaxed);
    STAT_INC(native_library_releases);
    /* The initialized library and its provider-global resources are owned by
     * the process, not this last connection. OS process exit reclaims them.
     * No atexit handler may run URMA cleanup in a persistence fork child. */
}
static int nonblock(int fd) {
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK)) return -1;
    flags = fcntl(fd, F_GETFD);
    return flags < 0 ? -1 : fcntl(fd, F_SETFD, flags | FD_CLOEXEC);
}
uint32_t ub_provider_profile(const ub_config *c) {
    if (!c || (c->tp_type == UB_TP_RTP && c->bonding == UB_BOND_NONE)) return UB_PROFILE_NATIVE;
    if (c->tp_type > UB_TP_CTP) return 0;
    if (c->bonding == UB_BOND_NONE) return UB_PROFILE_NATIVE_CTP;
    if (c->bonding == UB_BOND_STANDALONE_IODIE) return c->tp_type == UB_TP_CTP ? UB_PROFILE_BOND_IODIE_CTP : 0;
    if (c->bonding == UB_BOND_STANDALONE_PORT) return c->tp_type == UB_TP_CTP ? UB_PROFILE_BOND_PORT_CTP : UB_PROFILE_BOND_PORT_RTP;
    return 0;
}
const char *ub_provider_name(void) {
    return "native-liburma-rc-ol";
}
void *ub_provider_tx(ub_provider *p, unsigned i) {
    return (char *)p->arena + i * p->stride;
}
static void *native_rx_buffer(ub_provider *p, unsigned i) {
    return (char *)p->arena + p->slots * p->stride + i * (p->write_mode ? 64u : p->stride);
}
void *ub_provider_rx(ub_provider *p, unsigned i) {
    if (p->write_mode)
        return (char *)p->write_target + i * p->stride;
    return native_rx_buffer(p, p->rx_replace ? p->rx_lease_buffer[i] : i);
}
static void initialize_wr_templates(ub_provider *p) {
    for (unsigned i = 0; i < p->slots; i++) {
        p->rx_buffer_id[i] = p->rx_lease_buffer[i] = i;
        p->rx_sge[i].addr = (uintptr_t)native_rx_buffer(p, i);
        p->rx_sge[i].len = p->write_mode ? 8u : (uint32_t)p->stride;
        p->rx_sge[i].tseg = p->segment;
        p->rx_wr[i].src.sge = &p->rx_sge[i];
        p->rx_wr[i].src.num_sge = 1;
        p->tx_sge[i][0].addr = (uintptr_t)ub_provider_tx(p, i);
        p->tx_sge[i][0].tseg = p->segment;
        p->tx_sge[i][1].tseg = p->segment;
        p->tx_wr[i].opcode = URMA_OPC_SEND;
        p->tx_wr[i].flag.bs.complete_enable = 1;
        p->tx_wr[i].flag.bs.comp_order = 1;
        p->tx_wr[i].flag.bs.place_order = wr_place_order;
        p->tx_wr[i].send.src.sge = p->tx_sge[i];
    }
}
static int repost_direct(ub_provider *p, unsigned i) {
    if (provider_async_error(p))
        return -1;
    if (!p->jetty || i >= p->slots || p->rx_posted[i] || p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    urma_jfr_wr_t *wr = &p->rx_wr[i], *bad = NULL;
    wr->next = NULL;
    if (p->rx_generation[i] == (UB_RX_ID >> 8) - 1) {
        errno = EOVERFLOW;
        return -1;
    }
    wr->user_ctx = UB_RX_ID | ((p->rx_generation[i] + 1) << 8) | i;
    STAT_INC(native_rx_post_attempts);
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_RECV_POST);
    int ret = api.post_jetty_recv_wr(p->jetty, wr, &bad);
    ub_prof_end(UB_PROF_NATIVE_RECV_POST, sample);
    if (ret) {
        STAT_INC(native_rx_post_errors);
        UB_LOG(UB_LOG_ERROR, p->log_id, "rx_post_error",
               "slot=%u status=%d acceptance_known=%d", i, ret, bad == wr);
        if (bad != wr) {
            STAT_INC(native_rx_post_uncertain);
            p->rx_posted[i] = 1;
            set_error(p, "receive post acceptance uncertain", EIO);
            return -2;
        }
        errno = ret > 0 && ret < URMA_FAIL ? ret : EIO;
        return -1;
    }
    p->rx_generation[i]++;
    p->rx_posted[i] = 1;
    STAT_INC(native_rx_posted_wr);
    UB_LOG(UB_LOG_DEBUG, p->log_id, "rx_post",
           "slot=%u generation=%llu capacity=%zu", i,
           (unsigned long long)p->rx_generation[i], p->stride);
    return 0;
}
static int repost_batch_direct(ub_provider *p, const unsigned *slots, unsigned count) {
    if (!slots || !count || count > UB_RECV_BATCH_MAX) {
        errno = EINVAL;
        return -1;
    }
    if (count == 1)
        return repost_direct(p, slots[0]);
    if (provider_async_error(p))
        return -1;
    if (!p->jetty || p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned i = slots[j];
        if (i >= p->slots || p->rx_posted[i] || seen[i]) {
            errno = EINVAL;
            return -1;
        }
        if (p->rx_generation[i] == (UB_RX_ID >> 8) - 1) {
            errno = EOVERFLOW;
            return -1;
        }
        seen[i] = 1;
    }
    urma_jfr_wr_t *wr = &p->rx_wr[slots[0]], *bad = NULL;
    for (unsigned j = 0; j < count; j++) {
        unsigned i = slots[j];
        p->rx_wr[i].user_ctx = UB_RX_ID | ((p->rx_generation[i] + 1) << 8) | i;
        p->rx_wr[i].next = j + 1 < count ? &p->rx_wr[slots[j + 1]] : NULL;
    }
    STAT_INC(native_rx_post_attempts);
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_RECV_POST);
    int ret = api.post_jetty_recv_wr(p->jetty, wr, &bad);
    ub_prof_end(UB_PROF_NATIVE_RECV_POST, sample);
    if (ret) {
        /* Translated/prevalidated bad_wr is not a portable prefix receipt.
         * Freeze the whole batch; retirement proves every potential DMA ended. */
        for (unsigned j = 0; j < count; j++)
            p->rx_posted[slots[j]] = 1;
        STAT_INC(native_rx_post_errors);
        STAT_INC(native_rx_post_uncertain);
        UB_LOG(UB_LOG_ERROR, p->log_id, "rx_batch_post_error",
               "count=%u status=%d acceptance_known=0", count, ret);
        set_error(p, "receive batch post acceptance uncertain", EIO);
        return -2;
    }
    for (unsigned j = 0; j < count; j++) {
        p->rx_generation[slots[j]]++;
        p->rx_posted[slots[j]] = 1;
    }
    STAT_ADD(native_rx_posted_wr, count);
    UB_LOG(UB_LOG_DEBUG, p->log_id, "rx_batch_post", "count=%u capacity=%zu",
           count, p->stride);
    return 0;
}
/* WRITE completions identify a target slot independently of the notification
 * RQ slot. After attach these mappings and hardware RQ state are worker-only;
 * the owner submits target-slot returns and waits for a successful post ACK. */
static int repost_write_batch_direct(ub_provider *p, const unsigned *slots, unsigned count) {
    if (!slots || !count || count > UB_RECV_BATCH_MAX) {
        errno = EINVAL;
        return -1;
    }
    unsigned mapped[UB_RECV_BATCH_MAX];
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned slot = slots[j];
        if (slot >= p->slots || !p->write_active[slot] || seen[slot]) {
            errno = EINVAL;
            return -1;
        }
        seen[slot] = 1;
        mapped[j] = p->write_rq[slot];
    }
    int result = repost_batch_direct(p, mapped, count);
    if (!result)
        for (unsigned j = 0; j < count; j++)
            p->write_active[slots[j]] = 0;
    return result;
}
int ub_provider_repost(ub_provider *p, unsigned slot) {
    if (rx_executor_attached(p))
        return rx_executor_repost(p, &slot, 1);
    if (p->write_mode)
        return repost_write_batch_direct(p, &slot, 1);
    return repost_direct(p, slot);
}
int ub_provider_repost_batch(ub_provider *p, const unsigned *slots, unsigned count) {
    if (rx_executor_attached(p))
        return rx_executor_repost(p, slots, count);
    if (p->write_mode)
        return repost_write_batch_direct(p, slots, count);
    return repost_batch_direct(p, slots, count);
}
int ub_provider_repost_check(ub_provider *p, const unsigned *slots, unsigned char *states, unsigned count) {
    if (!p->rx_exec) {
        errno = EINVAL;
        return -1;
    }
    return rx_executor_repost_check(p, slots, states, count);
}
void ub_provider_repost_notify(ub_provider *p, int enabled) {
    if (p && p->rx_exec)
        rx_executor_repost_notify(p, enabled);
}
unsigned ub_provider_tx_pool_count(ub_provider *p) {
    return p->tx_pool_count;
}
size_t ub_provider_tx_pool_capacity(ub_provider *p) {
    return p->tx_pool_capacity;
}
void *ub_provider_tx_pool_data(ub_provider *p, unsigned i) {
    return i < p->tx_pool_count
               ? (char *)p->arena + p->tx_pool_offset + i * p->tx_pool_stride
               : NULL;
}
/* READ completes locally without a peer RX event. Its dedicated JFCE belongs
 * only to the application owner; the RX worker never drains or arms it. */
static int read_notifications(ub_provider *p, int drain) {
    if (!p->read_jfce || (!drain && !p->read_events_pending))
        return 0;
    for (unsigned turn = 0; turn < (drain ? UB_COMPLETION_BUDGET : 1u); turn++) {
        urma_jfc_t *queues[UB_NOTIFICATION_BATCH] = {0};
        STAT_INC(native_wait_calls);
        errno = 0;
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_WAIT);
        int n = api.wait_jfc(p->read_jfce, UB_NOTIFICATION_BATCH, 0, queues);
        ub_prof_end(UB_PROF_NATIVE_WAIT, sample);
        if (n < 0 && errno == EINTR)
            return 0;
        if (n < 0 && errno != EAGAIN)
            return set_error(p, "READ TX notification wait", errno);
        if (n <= 0) {
            p->read_events_pending = 0;
            return 0;
        }
        if ((unsigned)n > UB_NOTIFICATION_BATCH)
            return set_error(p, "READ TX event count", EPROTO);
        uint32_t ones[UB_NOTIFICATION_BATCH];
        int foreign = 0;
        for (int i = 0; i < n; i++) {
            ones[i] = 1;
            foreign |= queues[i] != p->tx_jfc;
        }
        /* ACK every non-null observed entry, including duplicates. */
        sample = ub_prof_begin(UB_PROF_NATIVE_ACK);
        for (int i = 0; i < n; i++)
            if (queues[i])
                api.ack_jfc(&queues[i], &ones[i], 1);
        ub_prof_end(UB_PROF_NATIVE_ACK, sample);
        STAT_ADD(native_wait_events, n);
        if (foreign)
            return set_error(p, "foreign READ TX JFC event", EPROTO);
        if (!drain && !p->retire_started) {
            /* A preceding WRITE may have consumed the one-shot arm before
             * READ completes. Rearm before CQ polling while any READ remains
             * pending; its later completion must have its own wakeup. */
            int pending_read = 0;
            for (unsigned i = 0; i < p->slots; i++)
                pending_read |= p->tx_posted[i] && p->tx_is_read[i];
            if (pending_read) {
                STAT_INC(native_rearm_calls);
                sample = ub_prof_begin(UB_PROF_NATIVE_REARM);
                int ret = api.rearm_jfc(p->tx_jfc, false);
                ub_prof_end(UB_PROF_NATIVE_REARM, sample);
                if (ret)
                    return set_error(p, "READ TX notification rearm", ret);
            }
        }
        if ((unsigned)n < UB_NOTIFICATION_BATCH) {
            p->read_events_pending = 0;
            return 0;
        }
    }
    return 0;
}
static int notifications_rearm(ub_provider *p) {
    STAT_INC(native_rearm_calls);
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_REARM);
    int ret = api.rearm_jfc(p->jfc, false);
    ub_prof_end(UB_PROF_NATIVE_REARM, sample);
    return ret ? set_error(p, "urma_rearm_jfc", ret) : 0;
}
static int notifications_collect(ub_provider *p, int arm, int ignore_faults, unsigned *consumed_out, int rearm) {
    if (consumed_out) *consumed_out = 0;
    (void)ignore_faults; /* Shared context consumer owns every asynchronous ACK. */
    unsigned consumed = 0;
    /* Retirement drains unconditionally. Steady-state progress only touches
     * the kernel notification queue when epoll reported it ready, or an
     * earlier drain exhausted its budget/was interrupted. */
    if (arm && !(p->pending_events & UB_PROVIDER_EVENT_COMPLETION))
        return 0;
    if (p->jfc && p->jfce) {
        unsigned capacity = arm ? UB_NOTIFICATION_BATCH : 1;
        for (unsigned i = 0; i < (arm ? 1u : UB_COMPLETION_BUDGET); i++) {
            urma_jfc_t *jfcs[UB_NOTIFICATION_BATCH] = {0};
            STAT_INC(native_wait_calls);
            errno = 0;
            ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_WAIT);
            int n = api.wait_jfc(p->jfce, capacity, 0, jfcs);
            ub_prof_end(UB_PROF_NATIVE_WAIT, sample);
            /* Some providers report interrupted waits as zero plus errno. */
            if (n <= 0 && (errno == EINTR || errno == 512))
                break;
            if (n < 0) {
                if (errno == EAGAIN) {
                    p->pending_events &= ~UB_PROVIDER_EVENT_COMPLETION;
                    break;
                }
                return set_error(p, "urma_wait_jfc", errno);
            }
            if (!n) {
                p->pending_events &= ~UB_PROVIDER_EVENT_COMPLETION;
                break;
            }
            if ((unsigned)n > capacity)
                return set_error(p, "invalid JFC event count", EPROTO);
            STAT_ADD(native_wait_events, n);
            int foreign = 0;
            for (int j = 0; j < n; j++) foreign |= jfcs[j] != p->jfc;
            if (foreign) {
                uint32_t one = 1;
                for (int j = 0; j < n; j++)
                    if (jfcs[j]) {
                        sample = ub_prof_begin(UB_PROF_NATIVE_ACK);
                        api.ack_jfc(&jfcs[j], &one, 1);
                        ub_prof_end(UB_PROF_NATIVE_ACK, sample);
                    }
                return set_error(p, "foreign or null JFC event", EPROTO);
            }
            /* Preserve duplicate entries: UDMA advances arm_sn once per ACK
             * array entry, not by nevents. Bonding may return this logical
             * JFC for several physical CQs, each requiring its own entry. */
            uint32_t acknowledged[UB_NOTIFICATION_BATCH];
            for (int j = 0; j < n; j++) acknowledged[j] = 1;
            sample = ub_prof_begin(UB_PROF_NATIVE_ACK);
            api.ack_jfc(jfcs, acknowledged, (uint32_t)n);
            ub_prof_end(UB_PROF_NATIVE_ACK, sample);
            consumed += (unsigned)n;
            if (arm && (unsigned)n < capacity)
                p->pending_events &= ~UB_PROVIDER_EVENT_COMPLETION;
        }
    }
    if (arm && consumed && p->jfc) {
        /* Event-only owners arm before polling CQ. A bounded direct-poll
         * worker may defer this until idle, where it must arm and poll again.
         * A stale epoll event never issues an unnecessary MMIO doorbell. */
        if (rearm && notifications_rearm(p))
            return -1;
    }
    /* The stream registers JFCE with level-triggered EPOLLIN. A short positive
     * batch is not proof of an empty channel: remaining/new events keep its FD
     * readable. Do not add a second empty wait merely to sample that state.
     * Full batches and interrupted waits retain the continuation hint. CQ is
     * still polled after rearm, and retirement above still drains to its budget. */
    if (consumed_out) *consumed_out = consumed;
    return 0;
}
static int notifications(ub_provider *p, int arm, int ignore_faults, unsigned *consumed_out) {
    return notifications_collect(p, arm, ignore_faults, consumed_out, 1);
}
static int arena_cache_take(ub_provider *p) {
    if (!arena_cache_limit || !p->shared) return 0;
    pthread_mutex_lock(&context_lock);
    struct ub_shared_context *shared = p->shared;
    int found = 0;
    if (atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_READY) {
        for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS; i++) {
            struct ub_cached_arena *arena = &shared->arenas[i];
            if (!arena->segment || arena->size != p->arena_size ||
                arena->stride != p->stride || arena->slots != p->slots ||
                arena->tx_pool_count != p->tx_pool_count ||
                arena->tx_pool_capacity != p->tx_pool_capacity ||
                arena->tx_pool_stride != p->tx_pool_stride)
                continue;
            p->arena = arena->memory;
            p->segment = arena->segment;
            arena_cache_bytes -= arena->size;
            STAT_ADD(native_arena_cache_bytes, -arena->size);
            STAT_ADD(native_arena_cache_entries, -1);
            memset(arena, 0, sizeof(*arena));
            found = 1;
            break;
        }
    }
    pthread_mutex_unlock(&context_lock);
    if (found) {
        /* Clear prior-session payload outside the registry lock and before
         * posting any receive or exposing the newly created connection. */
        memset(p->arena, 0, p->arena_size);
        STAT_INC(native_arena_cache_hits);
    } else {
        STAT_INC(native_arena_cache_misses);
    }
    return found;
}
static int arena_cache_put(ub_provider *p) {
    if (!arena_cache_limit || !p->segment || !p->shared) return 0;
    /* Successful deletion of every queue is the DMA-safety proof. Flush zero,
     * a timeout, an empty CQ or a failed delete never authorizes pool return. */
    if (p->jetty || p->jfr || p->jfc || p->tx_jfc || p->jfce || p->target || p->bound) return 0;
    int cached = 0, full = 0;
    pthread_mutex_lock(&context_lock);
    struct ub_shared_context *shared = p->shared;
    if (atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_READY &&
        !atomic_load_explicit(&p->async_fault, memory_order_acquire)) {
        full = 1;
        if (p->arena_size <= arena_cache_limit - arena_cache_bytes) {
            for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS; i++) {
                struct ub_cached_arena *arena = &shared->arenas[i];
                if (arena->segment) continue;
                *arena = (struct ub_cached_arena){
                    .memory = p->arena,
                    .segment = p->segment,
                    .size = p->arena_size,
                    .stride = p->stride,
                    .slots = p->slots,
                    .tx_pool_count = p->tx_pool_count,
                    .tx_pool_capacity = p->tx_pool_capacity,
                    .tx_pool_stride = p->tx_pool_stride};
                arena_cache_bytes += p->arena_size;
                STAT_ADD(native_arena_cache_bytes, p->arena_size);
                STAT_INC(native_arena_cache_entries);
                p->arena = NULL;
                p->segment = NULL;
                /* Keep arena_size as this closure's original reservation:
                 * quarantine accounting must not shrink before destruction. */
                cached = 1;
                full = 0;
                break;
            }
        }
    }
    pthread_mutex_unlock(&context_lock);
    if (cached) {
        STAT_INC(native_arena_cache_puts);
        UB_LOG(UB_LOG_DEBUG, p->log_id, "arena_cache_return", "bytes=%zu", p->arena_size);
    } else if (full) {
        STAT_INC(native_arena_cache_full);
    }
    return cached;
}
static int unregister_arena(ub_provider *p) {
    retirement_stage(p, RETIRE_UNREGISTER_SEG);
    STAT_INC(native_arena_unregister_attempts);
    int ret = api.unregister_seg(p->segment);
    if (ret) {
        STAT_INC(native_arena_unregister_errors);
        return set_error(p, "urma_unregister_seg", ret);
    }
    p->segment = NULL;
    return 0;
}
static int cleanup_once(ub_provider *p) {
    int ret;
    /* Local Jetty deletion does not revoke another peer's imported segment.
     * Keep the entire closure when the WRITE protocol did not prove the peer
     * stopped posting and observed all its source completions. */
    if (((p->write_mode && p->write_exposed) || p->read_exposed) && !p->write_peer_quiet)
        return set_error(p, "remote memory retained: peer DMA quiescence not proven", EBUSY);
    if (p->jetty && !p->error_mode) {
        urma_jetty_attr_t attr = {0};
        attr.mask = JETTY_STATE;
        attr.state = URMA_JETTY_STATE_ERROR;
        retirement_stage(p, RETIRE_MODIFY_ERROR);
        ret = api.modify_jetty(p->jetty, &attr);
        if (ret) return set_error(p, "urma_modify_jetty(ERROR)", ret);
        p->error_mode = 1;
    }
    retirement_stage(p, RETIRE_NOTIFICATIONS);
    if (notifications(p, 0, 1, NULL) || read_notifications(p, 1))
        return -1;
    int full_cq = 0;
    urma_jfc_t *queues[] = {p->jfc, p->tx_jfc};
    for (unsigned i = 0; i < 2; i++) {
        if (!queues[i]) continue;
        urma_cr_t completions[UB_COMPLETION_BUDGET] = {0};
        retirement_stage(p, RETIRE_POLL);
        STAT_INC(native_poll_calls);
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_RETIRE_CQ_POLL);
        ret = api.poll_jfc(queues[i], UB_COMPLETION_BUDGET, completions);
        ub_prof_end_classified(UB_PROF_NATIVE_RETIRE_CQ_POLL,
                               ret < 0 || ret > (int)UB_COMPLETION_BUDGET ? UB_PROF_NATIVE_RETIRE_CQ_POLL_ERROR : ret ? UB_PROF_NATIVE_RETIRE_CQ_POLL_NONEMPTY
                                                                                                                      : UB_PROF_NATIVE_RETIRE_CQ_POLL_EMPTY,
                               sample);
        if (!ret) STAT_INC(native_poll_empty);
        atomic_store_explicit(&p->retire_last_poll, ret, memory_order_relaxed);
        if (ret < 0 || ret > (int)UB_COMPLETION_BUDGET) {
            STAT_INC(native_poll_errors);
            return ret < 0 ? set_error(p, "retirement poll", ret) : set_error(p, "retirement poll count exceeds batch", EPROTO);
        }
        STAT_ADD(native_retire_polled_cqe, ret);
        full_cq |= ret == (int)UB_COMPLETION_BUDGET;
    }
    if (full_cq) return 1;
    if (p->jetty) {
        urma_cr_t flushed[UB_COMPLETION_BUDGET] = {0};
        unsigned batch = p->jetty->jetty_cfg.jfs_cfg.depth;
        if (batch > UB_COMPLETION_BUDGET) batch = UB_COMPLETION_BUDGET;
        atomic_store_explicit(&p->retire_flush_batch, batch, memory_order_relaxed);
        retirement_stage(p, RETIRE_FLUSH);
        if (!batch) return set_error(p, "urma_flush_jetty zero JFS depth", EINVAL);
        /* liburma rejects a count above this Jetty's actual JFS depth. A zero
         * result alone does not prove DMA stopped; successful deletion below is
         * still required before the registered arena can be released. */
        STAT_INC(native_flush_attempts);
        ret = api.flush_jetty(p->jetty, (int)batch, flushed);
        atomic_store_explicit(&p->retire_last_flush, ret, memory_order_relaxed);
        if (ret < 0 || (unsigned)ret > batch) {
            STAT_INC(native_flush_errors);
            return ret < 0 ? set_error(p, "urma_flush_jetty", ret) : set_error(p, "urma_flush_jetty count exceeds batch", EPROTO);
        }
        STAT_ADD(native_flush_cqe, ret);
        if ((unsigned)ret == batch) return 1;
    }
    if (p->bound) {
        retirement_stage(p, RETIRE_UNBIND);
        ret = api.unbind_jetty(p->jetty);
        if (ret) return set_error(p, "urma_unbind_jetty", ret);
        p->bound = 0;
    }
    if (p->jetty) {
        retirement_stage(p, RETIRE_DELETE_JETTY);
        ret = api.delete_jetty(p->jetty);
        if (ret) return set_error(p, "urma_delete_jetty", ret);
        p->jetty = NULL;
    }
    if (p->target) {
        retirement_stage(p, RETIRE_UNIMPORT);
        ret = api.unimport_jetty(p->target);
        if (ret) return set_error(p, "urma_unimport_jetty", ret);
        p->target = NULL;
    }
    if (p->jfr) {
        retirement_stage(p, RETIRE_DELETE_JFR);
        ret = api.delete_jfr(p->jfr);
        if (ret) return set_error(p, "urma_delete_jfr", ret);
        p->jfr = NULL;
    }
    if (p->read_remote_segment) {
        ret = api.unimport_seg(p->read_remote_segment);
        if (ret)
            return set_error(p, "urma_unimport_seg(READ source)", ret);
        p->read_remote_segment = NULL;
    }
    if (p->read_segment) {
        STAT_INC(native_arena_unregister_attempts);
        ret = api.unregister_seg(p->read_segment);
        if (ret) {
            STAT_INC(native_arena_unregister_errors);
            return set_error(p, "urma_unregister_seg(READ source)", ret);
        }
        p->read_segment = NULL;
    }
    if (p->write_remote_segment) {
        ret = api.unimport_seg(p->write_remote_segment);
        if (ret)
            return set_error(p, "urma_unimport_seg(WRITE)", ret);
        p->write_remote_segment = NULL;
    }
    if (p->write_segment) {
        STAT_INC(native_arena_unregister_attempts);
        ret = api.unregister_seg(p->write_segment);
        if (ret) {
            STAT_INC(native_arena_unregister_errors);
            return set_error(p, "urma_unregister_seg(WRITE)", ret);
        }
        p->write_segment = NULL;
    }
    if (p->segment && !arena_cache_limit && unregister_arena(p)) return -1;
    retirement_stage(p, RETIRE_FINAL_NOTIFICATIONS);
    if (notifications(p, 0, 1, NULL) || read_notifications(p, 1))
        return -1;
    if (p->jfc) {
        retirement_stage(p, RETIRE_DELETE_RX_JFC);
        ret = api.delete_jfc(p->jfc);
        if (ret) return set_error(p, "urma_delete_jfc", ret);
        p->jfc = NULL;
    }
    if (p->tx_jfc) {
        retirement_stage(p, RETIRE_DELETE_TX_JFC);
        ret = api.delete_jfc(p->tx_jfc);
        if (ret) return set_error(p, "urma_delete_jfc(TX)", ret);
        p->tx_jfc = NULL;
    }
    if (p->read_jfce) {
        ret = api.delete_jfce(p->read_jfce);
        if (ret)
            return set_error(p, "urma_delete_jfce(READ TX)", ret);
        p->read_jfce = NULL;
    }
    if (p->jfce) {
        retirement_stage(p, RETIRE_DELETE_JFCE);
        ret = api.delete_jfce(p->jfce);
        if (ret) return set_error(p, "urma_delete_jfce", ret);
        p->jfce = NULL;
    }
    if (p->segment && !arena_cache_put(p) && unregister_arena(p)) return -1;
    retirement_stage(p, RETIRE_RELEASE_CONTEXT);
    context_release(p);
    retirement_stage(p, RETIRE_COMPLETE);
    return 0;
}
static void signal_worker(ub_provider *p) {
    int saved = errno;
    uint64_t one = 1;
    ssize_t ret;
    do {
        ret = write(p->notifyfd, &one, sizeof(one));
    } while (ret < 0 && errno == EINTR);
    /* EAGAIN means this nonblocking eventfd already has a pending wakeup. */
    errno = saved;
}
static void *connect_worker(void *arg) {
    ub_provider *p = arg;
    if (p->write_mode) {
        urma_import_seg_flag_t flag = {0};
        flag.bs.access = URMA_ACCESS_READ | URMA_ACCESS_WRITE;
        flag.bs.mapping = URMA_SEG_NOMAP;
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_IMPORT);
        p->write_remote_segment = api.import_seg(p->context, &p->write_peer_segment, &p->write_peer_token, 0, flag);
        ub_prof_end(UB_PROF_NATIVE_IMPORT, sample);
        if (!p->write_remote_segment) {
            set_error(p, "urma_import_seg(WRITE)", errno);
            atomic_store_explicit(&p->connect_state, -1, memory_order_release);
            signal_worker(p);
            atomic_fetch_sub(&control_workers, 1);
            return NULL;
        }
    }
    if (p->read_enabled) {
        urma_import_seg_flag_t flag = {0};
        flag.bs.access = URMA_ACCESS_READ;
        flag.bs.mapping = URMA_SEG_NOMAP;
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_IMPORT);
        p->read_remote_segment = api.import_seg(p->context, &p->read_peer_segment, &p->read_peer_token, 0, flag);
        ub_prof_end(UB_PROF_NATIVE_IMPORT, sample);
        if (!p->read_remote_segment) {
            set_error(p, "urma_import_seg(READ source)", errno);
            atomic_store_explicit(&p->connect_state, -1, memory_order_release);
            signal_worker(p);
            atomic_fetch_sub(&control_workers, 1);
            return NULL;
        }
    }
    urma_rjetty_t remote = {0};
    memcpy(remote.jetty_id.eid.raw, p->endpoint, 16);
    remote.jetty_id.uasid = get32(p->endpoint + 16);
    remote.jetty_id.id = get32(p->endpoint + 20);
    remote.trans_mode = URMA_TM_RC;
    remote.type = URMA_JETTY;
    remote.tp_type = p->tp_type;
    remote.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
    remote.flag.bs.order_type = URMA_OL;
    urma_token_t token = {.token = get32(p->endpoint + 24)};
    UB_LOG(UB_LOG_INFO, p->log_id, "connect_start", "peer_jetty=%u tp=%u", remote.jetty_id.id, (unsigned)p->tp_type);
    STAT_INC(native_import_attempts);
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_IMPORT);
    p->target = api.import_jetty(p->context, &remote, &token);
    ub_prof_end(UB_PROF_NATIVE_IMPORT, sample);
    int result = -1;
    if (!p->target) {
        STAT_INC(native_import_errors);
        set_error(p, "urma_import_jetty", errno);
    } else {
        STAT_INC(native_import_successes);
        STAT_INC(native_bind_attempts);
        sample = ub_prof_begin(UB_PROF_NATIVE_BIND);
        int ret = api.bind_jetty(p->jetty, p->target);
        ub_prof_end(UB_PROF_NATIVE_BIND, sample);
        if (ret) {
            STAT_INC(native_bind_errors);
            set_error(p, "urma_bind_jetty", ret);
        } else {
            STAT_INC(native_bind_successes);
            p->bound = 1;
            result = 1;
            /* Bonding selects its physical receive path from the bound peer.
             * Publishing READY before these WRs exist would race peer SEND. */
            for (unsigned i = 0; i < p->slots; i++) {
                if (repost_direct(p, i)) {
                    if (!p->error[0]) set_error(p, "initial RX post after bind", errno);
                    result = -1;
                    break;
                }
            }
        }
    }
    UB_LOG(result > 0 ? UB_LOG_INFO : UB_LOG_ERROR, p->log_id, "connect_result", "result=%d detail=%s", result, p->error);
    atomic_store_explicit(&p->connect_state, result, memory_order_release);
    signal_worker(p);
    atomic_fetch_sub(&control_workers, 1);
    return NULL;
}
static int create_small_thread(pthread_t *thread, void *(*entry)(void *), void *arg) {
    pthread_attr_t attr;
    int ret = pthread_attr_init(&attr);
    if (!ret) {
        ret = pthread_attr_setstacksize(&attr, UB_CONTROL_STACK_SIZE);
        if (!ret) ret = pthread_create(thread, &attr, entry, arg);
        pthread_attr_destroy(&attr);
    }
    return ret;
}
static void *retire_worker(void *arg) {
    ub_provider *p = arg;
    long tid = syscall(SYS_gettid);
    atomic_fetch_add(&p->retire_metadata_seq, 1);
    atomic_store(&p->retire_worker_tid, tid > 0 && tid <= INT_MAX ? (int)tid : 0);
    atomic_fetch_add(&p->retire_metadata_seq, 1);
    int result = -1, cleanup = 1;
    /* The process-owned context consumer remains alive while a provider delete
     * waits for its asynchronous events to be acknowledged. */
    for (unsigned i = 0; i < UB_RETIRE_ATTEMPTS; i++) {
        atomic_store_explicit(&p->retire_attempts, i + 1, memory_order_relaxed);
        cleanup = cleanup_once(p);
        if (!cleanup) {
            result = 1;
            break;
        }
        /* A failed delete may already have destroyed the kernel handle. */
        if (cleanup < 0) break;
        struct timespec pause = {0, 1000000};
        nanosleep(&pause, NULL);
    }
    if (cleanup > 0) {
        char operation[128];
        snprintf(operation, sizeof(operation), "retirement attempts exhausted at %s",
                 retirement_stage_name(atomic_load_explicit(&p->retire_stage, memory_order_relaxed)));
        set_error(p, operation, ETIMEDOUT);
    }
    if (result > 0 && p->acquired) {
        retirement_stage(p, RETIRE_RELEASE_LIBRARY);
        library_release();
        p->acquired = 0;
    }
    if (result > 0) retirement_stage(p, RETIRE_COMPLETE);
    retirement_result(p, result);
    UB_LOG(result > 0 ? UB_LOG_INFO : UB_LOG_ERROR, p->log_id, "retire_result", "result=%d detail=%s", result, p->error);
    atomic_store_explicit(&p->retire_state, result, memory_order_release);
    signal_worker(p);
    atomic_fetch_sub(&control_workers, 1);
    return NULL;
}
static int start_worker(ub_provider *p, void *(*entry)(void *)) {
    unsigned cost = 1;
    unsigned count = atomic_load(&control_workers);
    do {
        if (count > UB_MAX_CONTROL_WORKERS - cost) return 0;
    } while (!atomic_compare_exchange_weak(&control_workers, &count, count + cost));
    int ret = create_small_thread(&p->worker, entry, p);
    if (ret) {
        atomic_fetch_sub(&control_workers, cost);
        return set_error(p, "control worker creation", ret);
    }
    p->worker_started = 1;
    p->worker_joined = 0;
    return 1;
}
int ub_provider_retire(ub_provider *p) {
    atomic_store_explicit(&p->async_retiring, 1, memory_order_release);
    if (!p->retire_counted) {
        p->retire_counted = 1;
        for (unsigned i = 0; i < p->slots; i++) {
            ub_prof_cancel(UB_PROF_NATIVE_POST_TO_CQ, p->tx_prof[i]);
            p->tx_prof[i] = 0;
        }
        STAT_INC(native_retire_attempts);
        UB_LOG(UB_LOG_INFO, p->log_id, "retire_start", "connect_requested=%d", p->connect_requested);
    }
    if (p->retire_started) {
        int state = atomic_load_explicit(&p->retire_state, memory_order_acquire);
        if (state && p->worker_started && !p->worker_joined) {
            int ret = pthread_tryjoin_np(p->worker, NULL);
            if (ret == EBUSY) return 0;
            /* A failed cleanup still leaves a terminated joinable worker.
             * Reclaim its stack without releasing or retrying the quarantined
             * DMA closure. The worker already counted its cleanup result. */
            if (ret) {
                set_error(p, "retirement worker join", ret);
                atomic_store_explicit(&p->retire_state, -1, memory_order_release);
                return -1;
            }
            p->worker_joined = 1;
        }
        return state;
    }
    if (p->worker_started && !p->worker_joined) {
        retirement_stage(p, RETIRE_WAIT_CONNECT);
        if (atomic_load_explicit(&p->connect_state, memory_order_acquire) == 0) return 0;
        int ret = pthread_tryjoin_np(p->worker, NULL);
        if (ret == EBUSY) return 0;
        if (ret) {
            retirement_result(p, -1);
            set_error(p, "connect worker join", ret);
            p->retire_started = 1;
            atomic_store_explicit(&p->retire_state, -1, memory_order_release);
            return -1;
        }
        p->worker_joined = 1;
    }
    if (!rx_executor_detach(p))
        return 0;
    if (!p->context) {
        context_release(p);
        if (p->acquired) {
            library_release();
            p->acquired = 0;
        }
        p->retire_started = 1;
        retirement_stage(p, RETIRE_COMPLETE);
        retirement_result(p, 1);
        atomic_store(&p->retire_state, 1);
        return 1;
    }
    p->retire_started = 1;
    retirement_stage(p, RETIRE_WAIT_WORKER);
    int ret = start_worker(p, retire_worker);
    if (!ret) {
        p->retire_started = 0;
        return 0;
    }
    if (ret < 0) {
        retirement_result(p, -1);
        atomic_store(&p->retire_state, -1);
        return -1;
    }
    return 0;
}
int ub_provider_destroy(ub_provider *p) {
    if (!p) return 0;
    if (ub_provider_retire(p) != 1) return -1;
    if (p->worker_started && !p->worker_joined) {
        int ret = pthread_tryjoin_np(p->worker, NULL);
        if (ret) return -1;
        p->worker_joined = 1;
    }
    if (p->arena && p->arena != MAP_FAILED) munmap(p->arena, p->arena_size);
    if (p->write_target && p->write_target != MAP_FAILED)
        munmap(p->write_target, p->write_target_size);
    if (p->notifyfd >= 0) close(p->notifyfd);
    rx_executor_free(p);
    free(p);
    return 0;
}
static int configure_bonding(ub_provider *p, const ub_config *c) {
    if (c->bonding == UB_BOND_NONE) {
        if (p->context->aggr_mode != URMA_AGGR_MODE_STANDALONE)
            return set_error(p, "physical context is not standalone", ENOTSUP);
        return 0;
    }
    if (!api.set_context_opt) return set_error(p, "bonding requires urma_set_context_opt provider verification", ENOTSUP);
    /* This public operation verifies the actual aggregation provider, including
     * devices with custom names. It selects IODIE on this supported UMDK ABI.
     * PORT then performs a second explicit switch while no queues/segments exist;
     * a private opcode is never sent to an unverified physical provider. */
    urma_context_aggr_mode_t aggr_mode = URMA_AGGR_MODE_STANDALONE;
    int ret = api.set_context_opt(p->context, URMA_OPT_AGGR_MODE, &aggr_mode, sizeof(aggr_mode));
    if (ret) return set_error(p, "bonding provider/standalone IODIE context option", ret);
    if (c->bonding == UB_BOND_STANDALONE_IODIE) return 0;
#ifdef UB_HAVE_BOND_PORT
    if (!api.user_ctl) return set_error(p, "bonding PORT requires urma_user_ctl", ENOTSUP);
    bondp_set_bonding_mode_in_t mode = {
        .bonding_mode = BONDP_BONDING_MODE_STANDALONE,
        .bonding_level = BONDP_BONDING_LEVEL_PORT};
    urma_user_ctl_in_t in = {
        .addr = (uint64_t)(uintptr_t)&mode,
        .len = sizeof(mode),
        .opcode = BONDP_USER_CTL_SET_BONDING_MODE};
    urma_user_ctl_out_t out = {0};
    ret = api.user_ctl(p->context, &in, &out);
    return ret ? set_error(p, "bonding standalone/PORT context control", ret) : 0;
#else
    return set_error(p, "bonding PORT requires matching urma_ubagg.h at build time", ENOTSUP);
#endif
}
/* The registry lock protects membership, route tokens, and context state
 * transitions, never an URMA call. Config user_ctx is set before create: an
 * event may arrive before create returns the object to its owner. The token
 * identifies that owner without dereferencing a possibly retiring provider.
 * The URMA provider must publish a fully initialized resource in a successful
 * get_async_event and keep it valid through ACK. Successful deletion waits for
 * those ACKs. We cannot serialize the whole create against this consumer:
 * provider creation failure may itself delete resources and wait for ACK. */
static void provider_publish_fault_locked(ub_provider *p, int reason) {
    int expected = 0;
    atomic_compare_exchange_strong_explicit(&p->async_fault, &expected, reason,
                                            memory_order_release, memory_order_relaxed);
    signal_worker(p);
}
static void context_fail_locked(struct ub_shared_context *shared, int reason) {
    int prior = atomic_load_explicit(&shared->state, memory_order_relaxed);
    if (prior != CONTEXT_FAILED) {
        atomic_store_explicit(&shared->state, CONTEXT_FAILED, memory_order_release);
        if (prior == CONTEXT_READY) STAT_ADD(native_context_active, -1);
        STAT_INC(native_context_failed);
        /* Idle registrations on a failed context stay frozen and charged.
         * The async ACK owner must not perform potentially blocking cleanup. */
        for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS; i++)
            if (shared->arenas[i].segment) STAT_ADD(native_arena_cache_unusable_bytes, shared->arenas[i].size);
    }
    for (ub_provider *p = shared->providers; p; p = p->context_next)
        provider_publish_fault_locked(p, reason);
}
static void device_fail_locked(struct ub_shared_context *origin, int reason) {
    for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
        struct ub_shared_context *entry = &shared_contexts[i];
        if (atomic_load_explicit(&entry->state, memory_order_relaxed) == CONTEXT_UNUSED || strcmp(entry->device, origin->device)) continue;
        entry->device_failed = 1;
        context_fail_locked(entry, reason);
    }
}
static void context_mark_failed(struct ub_shared_context *shared, int reason) {
    pthread_mutex_lock(&context_lock);
    context_fail_locked(shared, reason);
    pthread_mutex_unlock(&context_lock);
    UB_LOG(UB_LOG_ERROR, 0, "context_failed", "device=%s eid_index=%u profile=%u source=%s event_type=%d restart_required=1",
           shared->device, shared->eid_index, shared->profile, context_fault_name(reason), reason > 0 ? reason - 1 : -1);
}
static void context_dispatch_event(struct ub_shared_context *shared, urma_async_event_t *event) {
    uint64_t route = 0, log_id = 0;
    int fatal = 1, queue = 0, unknown = 0, retiring = 0, device_fatal = 0;
    int type = event->event_type;
    int reason = type >= 0 && type < INT_MAX ? type + 1 : CONTEXT_FAULT_UNKNOWN;
    /* A context-wide event does not necessarily carry a resource, but every
     * successfully retrieved event must identify the context it came from.
     * Never dereference a foreign queue to discover a route token. */
    if (event->urma_ctx != shared->context) {
        unknown = 1;
    } else
        switch (type) {
        case URMA_EVENT_PORT_ACTIVE:
        case URMA_EVENT_JFR_LIMIT:
        case URMA_EVENT_JETTY_LIMIT:
            fatal = 0;
            break;
        case URMA_EVENT_JFC_ERR:
            queue = 1;
            if (event->element.jfc) route = event->element.jfc->jfc_cfg.user_ctx;
            break;
        case URMA_EVENT_JFR_ERR:
            queue = 1;
            if (event->element.jfr) route = event->element.jfr->jfr_cfg.user_ctx;
            break;
        case URMA_EVENT_JETTY_ERR:
            queue = 1;
            if (event->element.jetty) route = event->element.jetty->jetty_cfg.user_ctx;
            break;
        case URMA_EVENT_PORT_DOWN:
        case URMA_EVENT_EID_CHANGE:
            break;
        case URMA_EVENT_DEV_FATAL:
            device_fatal = 1;
            break;
        default:
            /* This adapter does not create standalone JFS or Jetty groups. New
             * event kinds and resources without an owner are unsafe to ignore. */
            unknown = 1;
            break;
        }
    if (fatal) {
        pthread_mutex_lock(&context_lock);
        ub_provider *owner = NULL;
        if (queue && route) {
            for (owner = shared->providers; owner && owner->route_id != route; owner = owner->context_next) {
            }
        }
        if (owner) {
            log_id = owner->log_id;
            retiring = atomic_load_explicit(&owner->async_retiring, memory_order_acquire);
            provider_publish_fault_locked(owner, reason);
            STAT_INC(native_async_queue_errors);
            if (!retiring) STAT_INC(native_async_errors);
        } else {
            if (queue) unknown = 1;
            int active = 0;
            for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
                struct ub_shared_context *entry = &shared_contexts[i];
                if (entry != shared && (!device_fatal || strcmp(entry->device, shared->device))) continue;
                for (ub_provider *p = entry->providers; p; p = p->context_next)
                    if (!atomic_load_explicit(&p->async_retiring, memory_order_acquire)) active = 1;
            }
            if (device_fatal)
                device_fail_locked(shared, reason);
            else
                context_fail_locked(shared, reason);
            STAT_INC(native_async_context_errors);
            if (active) STAT_INC(native_async_errors);
        }
        if (unknown) STAT_INC(native_async_unknown_events);
        pthread_mutex_unlock(&context_lock);
    }
    /* No provider may be accessed after dropping the membership lock. Do not
     * hold it while ACK wakes an URMA delete running on a retirement worker. */
    api.ack_async_event(event);
    STAT_INC(native_async_events);
    UB_LOG(fatal && !retiring ? UB_LOG_ERROR : UB_LOG_DEBUG, log_id, "async_event",
           "device=%s eid_index=%u profile=%u type=%d queue=%d route=%llu unknown=%d retiring=%d device_fatal=%d context_failed=%d",
           shared->device, shared->eid_index, shared->profile, type, queue, (unsigned long long)route, unknown, retiring, device_fatal,
           atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_FAILED);
}
static void *context_async_worker(void *arg) {
    struct ub_shared_context *shared = arg;
    struct pollfd fd = {shared->context->async_fd, POLLIN, 0};
    while (!atomic_load_explicit(&shared->stop, memory_order_acquire)) {
        int count = poll(&fd, 1, 10);
        if (count < 0) {
            if (errno == EINTR) continue;
            UB_LOG(UB_LOG_ERROR, 0, "context_consumer_error", "device=%s operation=poll errno=%d", shared->device, errno);
            context_mark_failed(shared, CONTEXT_FAULT_POLL);
            STAT_INC(native_async_context_errors);
            break;
        }
        if (!count) continue;
        if (fd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            UB_LOG(UB_LOG_ERROR, 0, "context_consumer_error", "device=%s operation=poll revents=%u", shared->device, (unsigned)fd.revents);
            context_mark_failed(shared, CONTEXT_FAULT_FD);
            STAT_INC(native_async_context_errors);
            break;
        }
        if (!(fd.revents & POLLIN)) continue;
        /* A bonding fd aggregates physical fds. Some provider versions require
         * readiness before each get rather than returning EAGAIN when empty. */
        urma_async_event_t event = {0};
        errno = 0;
        int ret = api.get_async_event(shared->context, &event);
        if (ret) {
            if (ret == URMA_EAGAIN || errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
                /* Spurious persistent readiness must not spin a dedicated
                 * consumer at full CPU. Only this event thread sleeps. */
                struct timespec pause = {0, 1000000};
                nanosleep(&pause, NULL);
                continue;
            }
            UB_LOG(UB_LOG_ERROR, 0, "context_consumer_error", "device=%s operation=get_async_event status=%d errno=%d", shared->device, ret, errno);
            context_mark_failed(shared, CONTEXT_FAULT_GET);
            STAT_INC(native_async_context_errors);
            break;
        }
        context_dispatch_event(shared, &event);
    }
    return NULL;
}
static int object_pool_healthy(void *cookie) {
    struct ub_shared_context *shared = cookie;
    return atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_READY;
}
static void *object_pool_register(void *cookie, void *base, size_t bytes) {
    struct ub_shared_context *shared = cookie;
    if (!object_pool_healthy(cookie)) {
        errno = ENODEV;
        return NULL;
    }
    urma_seg_cfg_t segment = {0};
    segment.va = (uintptr_t)base;
    segment.len = bytes;
    segment.flag.bs.access = URMA_ACCESS_LOCAL_ONLY;
    return api.register_seg(shared->context, &segment);
}
static int object_pool_unregister(void *cookie, void *segment) {
    (void)cookie;
    return api.unregister_seg(segment);
}
void *ub_provider_source_context(ub_provider *p) {
    return p ? p->context : NULL;
}
int ub_provider_source_supported(ub_provider *p) {
    return ub_provider_source_sge_capacity(p) != 0;
}
unsigned ub_provider_source_sge_capacity(ub_provider *p) {
    return p && !p->retire_started ? p->source_sge_capacity : 0;
}
static int context_acquire(ub_provider *p, const ub_config *c, urma_device_t *dev) {
    struct ub_shared_context *shared = NULL, *vacant = NULL;
    uint32_t profile = ub_provider_profile(c);
    pthread_mutex_lock(&context_lock);
    int device_failed = 0;
    for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
        struct ub_shared_context *entry = &shared_contexts[i];
        int state = atomic_load_explicit(&entry->state, memory_order_acquire);
        if (state == CONTEXT_UNUSED) {
            if (!vacant) vacant = entry;
        } else if (!strcmp(entry->device, c->device)) {
            if (entry->device_failed) device_failed = 1;
            if (entry->eid_index == c->eid_index && entry->profile == profile) shared = entry;
        }
    }
    if (device_failed) {
        pthread_mutex_unlock(&context_lock);
        return set_error(p, "URMA device failed; process restart required", ENODEV);
    }
    int initialize = !shared;
    if (shared) {
        int state = atomic_load_explicit(&shared->state, memory_order_acquire);
        if (state != CONTEXT_READY) {
            pthread_mutex_unlock(&context_lock);
            return set_error(p, state == CONTEXT_INITIALIZING ? "shared context initialization in progress; retry connection" : "shared context failed; process restart required",
                             state == CONTEXT_INITIALIZING ? EAGAIN : ENODEV);
        }
    } else if (!vacant) {
        pthread_mutex_unlock(&context_lock);
        STAT_INC(native_context_pool_rejections);
        return set_error(p, "resident context pool exhausted; process restart required", ENOSPC);
    }
    if (next_route_id == UINT64_MAX) {
        pthread_mutex_unlock(&context_lock);
        return set_error(p, "asynchronous event route identifiers exhausted", EOVERFLOW);
    }
    if (initialize) {
        shared = vacant;
        snprintf(shared->device, sizeof(shared->device), "%s", c->device);
        shared->eid_index = c->eid_index;
        shared->profile = profile;
        atomic_store_explicit(&shared->state, CONTEXT_INITIALIZING, memory_order_release);
    }
    p->shared = shared;
    p->route_id = ++next_route_id;
    p->context_next = shared->providers;
    shared->providers = p;
    shared->refs++;
    STAT_INC(native_context_refs);
    STAT_INC(native_context_acquires);
    p->context = shared->context;
    pthread_mutex_unlock(&context_lock);
    if (!initialize) {
        STAT_INC(native_context_reuses);
        UB_LOG(UB_LOG_INFO, p->log_id, "context_acquire", "reused=1 device=%s eid_index=%u profile=%u route=%llu",
               shared->device, shared->eid_index, shared->profile, (unsigned long long)p->route_id);
        return 0;
    }
    STAT_INC(native_context_create_attempts);
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_CONTEXT_CREATE);
    p->context = api.create_context(dev, c->eid_index);
    ub_prof_end(UB_PROF_NATIVE_CONTEXT_CREATE, sample);
    shared->context = p->context;
    if (!p->context) {
        set_error(p, "urma_create_context", errno);
        goto fail;
    }
    if (atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_FAILED) {
        set_error(p, "URMA device failed during context initialization", ENODEV);
        goto fail;
    }
    if (configure_bonding(p, c)) goto fail;
    if (nonblock(p->context->async_fd)) {
        set_error(p, "async event fd", errno);
        goto fail;
    }
    int ret = create_small_thread(&shared->thread, context_async_worker, shared);
    if (ret) {
        set_error(p, "shared context event worker", ret);
        goto fail;
    }
    shared->async_started = 1;
    pthread_mutex_lock(&context_lock);
    int failed = shared->device_failed || atomic_load_explicit(&shared->state, memory_order_acquire) == CONTEXT_FAILED;
    if (!failed) {
        atomic_store_explicit(&shared->state, CONTEXT_READY, memory_order_release);
        STAT_INC(native_context_active);
    }
    pthread_mutex_unlock(&context_lock);
    if (failed) {
        set_error(p, "shared context failed during initialization", EIO);
        goto fail;
    }
    STAT_INC(native_context_create_successes);
    UB_LOG(UB_LOG_INFO, p->log_id, "context_acquire", "reused=0 device=%s eid_index=%u profile=%u route=%llu pool_limit=%u",
           shared->device, shared->eid_index, shared->profile, (unsigned long long)p->route_id, UB_MAX_SHARED_CONTEXTS);
    return 0;
fail:
    STAT_INC(native_context_create_errors);
    context_mark_failed(shared, CONTEXT_FAULT_INIT);
    /* Retain uncertain initialization state and its key until process exit.
     * No connection resources exist yet; provider retirement drops only refs. */
    return -1;
}
static void context_release(ub_provider *p) {
    struct ub_shared_context *shared = p->shared;
    if (!shared) return;
    pthread_mutex_lock(&context_lock);
    ub_provider **link = &shared->providers;
    while (*link && *link != p) link = &(*link)->context_next;
    if (*link) {
        *link = p->context_next;
        shared->refs--;
        STAT_ADD(native_context_refs, -1);
        STAT_INC(native_context_releases);
    }
    uint64_t refs = shared->refs;
    p->shared = NULL;
    p->context = NULL;
    p->context_next = NULL;
    pthread_mutex_unlock(&context_lock);
    UB_LOG(UB_LOG_INFO, p->log_id, "context_release", "device=%s eid_index=%u profile=%u refs=%llu retained=1",
           shared->device, shared->eid_index, shared->profile, (unsigned long long)refs);
}
ub_provider *ub_provider_create(const ub_config *c, ub_mock_send_fn ignored, void *arg, char *error, size_t n, uint64_t log_id) {
    (void)ignored;
    (void)arg;
    if (ub_prof_init(error, n)) return NULL;
    ub_prof_token create_sample = ub_prof_begin(UB_PROF_NATIVE_CREATE);
    STAT_INC(native_create_attempts);
    UB_LOG(UB_LOG_INFO, log_id, "native_create", "device=%s eid_index=%u tp=%u bonding=%u slots=%u payload=%u", c->device ? c->device : "", c->eid_index, c->tp_type, c->bonding, c->slots, c->frame_size);
    const char *invalid = NULL;
    if (!c->device || !c->device[0])
        invalid = "native URMA requires an explicit device";
    else if (strlen(c->device) >= URMA_MAX_NAME)
        invalid = "native URMA device name is too long";
    else if (!ub_provider_profile(c))
        invalid = "unsupported URMA TP/bonding combination (IODIE requires CTP)";
    else if (strstr(c->device, "bonding") && c->bonding == UB_BOND_NONE)
        invalid = "bonding devices require explicit standalone-iodie or standalone-port configuration";
    else if (!c->slots || c->slots > UB_MAX_SLOTS || !c->frame_size ||
             c->frame_size > (c->data_mode == UB_DATA_WRITE ? UB_WRITE_MAX_PAYLOAD : UB_MAX_PAYLOAD))
        invalid = "invalid native URMA slot or payload size";
    else if (c->data_mode != UB_DATA_WRITE && c->tp_type == UB_TP_CTP && c->frame_size > UB_CTP_MAX_PAYLOAD)
        invalid = "CTP requires payload <= 4056 bytes (4096 including the frame header)";
    if (invalid) {
        STAT_INC(native_create_errors);
        if (n) snprintf(error, n, "%s", invalid);
        UB_LOG(UB_LOG_ERROR, log_id, "native_create_error", "%s", invalid);
        errno = EINVAL;
        ub_prof_end(UB_PROF_NATIVE_CREATE, create_sample);
        return NULL;
    }
    ub_provider *p = calloc(1, sizeof(*p));
    if (!p) {
        STAT_INC(native_create_errors);
        ub_prof_end(UB_PROF_NATIVE_CREATE, create_sample);
        return NULL;
    }
    p->log_id = log_id;
    p->notifyfd = -1;
    p->slots = c->slots;
    p->write_mode = c->data_mode == UB_DATA_WRITE;
    p->tp_type = c->tp_type == UB_TP_CTP ? URMA_CTP : URMA_RTP;
    p->stride = c->frame_size + UB_FRAME_HEADER;
    if (library_acquire(error, n)) {
        UB_LOG(UB_LOG_ERROR, log_id, "library_acquire_error", "%s", n ? error : "unavailable");
        STAT_INC(native_create_errors);
        free(p);
        ub_prof_end(UB_PROF_NATIVE_CREATE, create_sample);
        return NULL;
    }
    p->acquired = 1;
    const char *read_setting = getenv("KV_URMA_READ_RENDEZVOUS");
    if (read_setting && strcmp(read_setting, "0") && strcmp(read_setting, "1")) {
        set_error(p, "KV_URMA_READ_RENDEZVOUS must be 0 or 1", EINVAL);
        goto fail;
    }
    p->read_enabled = read_setting && !strcmp(read_setting, "1");
    if (p->read_enabled && (!p->write_mode || !separate_tx_cq || !resource_config.tx_pool_chunks)) {
        set_error(p, "READ rendezvous requires WRITE, separate TX CQ and a registered TX pool", ENOTSUP);
        goto fail;
    }
    if (resource_config.write_notify_prepost && !p->write_mode) {
        set_error(p, "notification prepost requires a WRITE connection", ENOTSUP);
        goto fail;
    }
    p->write_notify_prepost = resource_config.write_notify_prepost;
    if (p->write_mode && (resource_config.rx_replace || requested_inline_bytes || arena_cache_limit ||
                          wr_place_order != URMA_STRONG_ORDER || !api.import_seg || !api.unimport_seg)) {
        set_error(p, "WRITE requires strong order, replacement/inline/arena cache disabled and segment import API",
                  ENOTSUP);
        goto fail;
    }
    urma_device_t *dev = api.get_device_by_name((char *)c->device);
    urma_device_attr_t attr = {0};
    if (!dev || dev->type != URMA_TRANSPORT_UB || api.query_device(dev, &attr)) {
        set_error(p, "UB device discovery", ENODEV);
        goto fail;
    }
    unsigned depth = 1;
    while (depth < c->slots * 2 + 4) depth <<= 1;
    urma_device_cap_t *cap = &attr.dev_cap;
    p->max_read_size = cap->max_read_size;
    if (p->read_enabled && !p->max_read_size) {
        set_error(p, "device max_read_size unavailable", ENOTSUP);
        goto fail;
    }
    UB_LOG(UB_LOG_INFO, p->log_id, "capabilities",
           "trans_mode=%u rc_order=%u rc_tp=%u max_message=%llu max_read=%llu "
           "max_write=%llu data_mode=%s frame_bytes=%zu jfs_depth=%u "
           "jfr_depth=%u jfc_depth=%u",
           (unsigned)cap->trans_mode, (unsigned)cap->rc_order_cap.value, (unsigned)cap->rc_tp_cap.value,
           (unsigned long long)cap->max_msg_size, (unsigned long long)cap->max_read_size,
           (unsigned long long)cap->max_write_size, p->write_mode ? "write" : "send", p->stride, cap->max_jfs_depth,
           cap->max_jfr_depth, cap->max_jfc_depth);
    urma_order_type_cap_t ol = {0};
    urma_tp_type_cap_t tp = {0};
    ol.bs.ol = 1;
    if (c->tp_type == UB_TP_CTP)
        tp.bs.ctp = 1;
    else
        tp.bs.rtp = 1;
    /* Some deployed UDMA stacks leave the extended order/TP masks zero despite
     * supporting the requested RC/OL TP. Treat zero masks as unreported, and nonzero masks as
     * authoritative. Base RC/queue limits and an exclusive matching priority remain
     * mandatory. Creation/import/bind still request the selected TP explicitly and
     * must succeed before the stream becomes ready; there is no TP fallback. */
    if (require_capability(p, "trans_mode", cap->trans_mode, URMA_TM_RC, 1) ||
        (cap->rc_order_cap.value && require_capability(p, "rc_order_cap", cap->rc_order_cap.value, ol.value, 1)) ||
        (cap->rc_tp_cap.value && require_capability(p, "rc_tp_cap", cap->rc_tp_cap.value, tp.value, 1)) ||
        require_capability(p, p->write_mode ? "max_write_size" : "max_msg_size",
                           p->write_mode ? cap->max_write_size : cap->max_msg_size, p->stride, 0) ||
        (p->read_enabled && require_capability(p, "max_read_size", cap->max_read_size,
                                               c->frame_size - (c->credit_mode == UB_CREDIT_PIGGYBACK ? 16u : 0u) - 8u, 0)) ||
        require_capability(p, "max_jfs_depth", cap->max_jfs_depth, c->slots, 0) ||
        require_capability(p, "max_jfr_depth", cap->max_jfr_depth, c->slots, 0) ||
        require_capability(p, "max_jfc_depth", cap->max_jfc_depth, depth, 0) ||
        require_capability(p, "max_jfs_sge", cap->max_jfs_sge, resource_config.tx_pool_chunks ? 2 : 1, 0) ||
        require_capability(p, "max_jfr_sge", cap->max_jfr_sge, 1, 0) ||
        (requested_inline_bytes &&
         require_capability(p, "max_jfs_inline_len", cap->max_jfs_inline_len, requested_inline_bytes, 0)))
        goto fail;
    /* A priority selects an SL with its own TP type; priority zero may be CTP. */
    union urma_tp_type_en selected_tp = {0};
    if (c->tp_type == UB_TP_CTP)
        selected_tp.bs.ctp = 1;
    else
        selected_tp.bs.rtp = 1;
    int priority = -1;
    for (unsigned i = 0; i < URMA_MAX_PRIORITY_CNT; i++) {
        if (attr.dev_cap.priority_info[i].tp_type.value == selected_tp.value) {
            priority = (int)i;
            break;
        }
    }
    if (priority < 0) {
        set_error(p, c->tp_type == UB_TP_CTP ? "no device priority mapped exclusively to CTP" : "no device priority mapped exclusively to RTP", ENOTSUP);
        goto fail;
    }
    UB_LOG(UB_LOG_INFO, p->log_id, "queue_priority", "priority=%d", priority);
    p->notifyfd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (p->notifyfd < 0) {
        set_error(p, "connection notification eventfd", errno);
        goto fail;
    }
    if (context_acquire(p, c, dev)) goto fail;
    ub_registered_backend object_backend = {.context = p->context, .cookie = p->shared, .register_memory = object_pool_register, .unregister_memory = object_pool_unregister, .healthy = object_pool_healthy};
    if (ub_registered_pool_bind(&object_backend)) {
        set_error(p, "database source pool initialization", errno);
        goto fail;
    }
    p->frame_header_size = UB_FRAME_HEADER + (c->credit_mode == UB_CREDIT_PIGGYBACK ? 16u : 0u) + (p->read_enabled ? 8u : 0u);
    p->jfce = api.create_jfce(p->context);
    if (!p->jfce || nonblock(p->jfce->fd)) {
        set_error(p, "JFCE/eventfd", errno);
        goto fail;
    }
    urma_jfc_cfg_t jfc = {0};
    jfc.depth = depth;
    jfc.jfce = p->jfce;
    jfc.flag.bs.non_blocking = 1;
    jfc.user_ctx = p->route_id;
    p->jfc = api.create_jfc(p->context, &jfc);
    if (!p->jfc) {
        set_error(p, "urma_create_jfc", errno);
        goto fail;
    }
    if (separate_tx_cq) {
        if (p->read_enabled) {
            p->read_jfce = api.create_jfce(p->context);
            if (!p->read_jfce || nonblock(p->read_jfce->fd)) {
                set_error(p, "READ TX JFCE", errno);
                goto fail;
            }
        }
        jfc.jfce = p->read_jfce;
        p->tx_jfc = api.create_jfc(p->context, &jfc);
        if (!p->tx_jfc) {
            set_error(p, "urma_create_jfc(TX)", errno);
            goto fail;
        }
    }
    UB_LOG(UB_LOG_INFO, p->log_id, "completion_topology",
           "mode=%s rx_jfce=1 tx_jfce=%u depth=%u wr_place_order=%s comp_order=1 complete_enable=1",
           p->tx_jfc ? "separate" : "shared", !p->tx_jfc || p->read_jfce != NULL, depth, ub_provider_wr_place_order());
    ssize_t random;
    do {
        random = getrandom(&p->token.token, sizeof(p->token.token), 0);
    } while (random < 0 && errno == EINTR);
    if (random != sizeof(p->token.token)) {
        set_error(p, "jetty token entropy", EIO);
        goto fail;
    }
    urma_jfr_cfg_t jfr = {0};
    jfr.depth = c->slots;
    jfr.trans_mode = URMA_TM_RC;
    jfr.max_sge = 1;
    jfr.min_rnr_timer = 12;
    jfr.jfc = p->jfc;
    jfr.token_value = p->token;
    jfr.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
    jfr.flag.bs.order_type = URMA_OL;
    jfr.flag.bs.non_blocking = 1;
    jfr.user_ctx = p->route_id;
    p->jfr = api.create_jfr(p->context, &jfr);
    if (!p->jfr) {
        set_error(p, "urma_create_jfr", errno);
        goto fail;
    }
    urma_jetty_cfg_t jetty = {0};
    jetty.user_ctx = p->route_id;
    jetty.flag.bs.share_jfr = 1;
    jetty.flag.bs.non_blocking = 1;
    jetty.shared.jfr = p->jfr;
    jetty.shared.jfc = p->jfc;
    jetty.jfs_cfg.depth = c->slots;
    jetty.jfs_cfg.trans_mode = URMA_TM_RC;
    jetty.jfs_cfg.priority = (uint8_t)priority;
    unsigned baseline_sge = resource_config.tx_pool_chunks ? 2 : 1;
    jetty.jfs_cfg.max_sge = baseline_sge;
    if (ub_registered_pool_enabled() && cap->max_jfs_sge >= 2)
        jetty.jfs_cfg.max_sge = cap->max_jfs_sge < 5 ? cap->max_jfs_sge : 5;
    unsigned source_requested_sge = jetty.jfs_cfg.max_sge;
    unsigned source_attempt_sge = source_requested_sge;
    jetty.jfs_cfg.max_inline_data = requested_inline_bytes;
    jetty.jfs_cfg.jfc = p->tx_jfc ? p->tx_jfc : p->jfc;
    jetty.jfs_cfg.flag.bs.order_type = URMA_OL;
    jetty.jfs_cfg.flag.bs.non_blocking = 1;
    jetty.jfs_cfg.rnr_retry = 3;
    jetty.jfs_cfg.err_timeout = 18;
    p->jetty = api.create_jetty(p->context, &jetty);
    while (!p->jetty && source_attempt_sge > baseline_sge) {
        /* Optional source capacity must not disable a working copied path.
         * NULL publishes no Jetty: at most try 5/4/3 -> 2 -> baseline 1.
         * Never retry an already created Jetty or a submitted WR. */
        unsigned failed_sge = source_attempt_sge;
        int source_error = errno;
        source_attempt_sge = failed_sge > 2 ? 2 : baseline_sge;
        jetty.jfs_cfg.max_sge = source_attempt_sge;
        p->jetty = api.create_jetty(p->context, &jetty);
        UB_LOG(UB_LOG_WARNING, p->log_id, "object_source_fallback",
               "requested_sge=%u effective_requested_sge=%u source_errno=%d retry_ok=%d",
               failed_sge, source_attempt_sge, source_error, p->jetty != NULL);
    }
    if (!p->jetty) {
        set_error(p, "urma_create_jetty", errno);
        goto fail;
    }
    if (requested_inline_bytes &&
        require_capability(p, "jetty.max_inline_data", p->jetty->jetty_cfg.jfs_cfg.max_inline_data,
                           requested_inline_bytes, 0)) goto fail;
    if (resource_config.tx_pool_chunks &&
        require_capability(p, "jetty.max_sge",
                           p->jetty->jetty_cfg.jfs_cfg.max_sge, 2, 0))
        goto fail;
    unsigned source_sge = p->jetty->jetty_cfg.jfs_cfg.max_sge;
    /* Bound even an optimistic returned value by both requested and advertised
     * capacity. One SGE cannot hold the required scratch header plus a source. */
    if (source_sge > source_attempt_sge) source_sge = source_attempt_sge;
    if (source_sge > cap->max_jfs_sge) source_sge = cap->max_jfs_sge;
    p->source_sge_capacity = ub_registered_pool_enabled() && source_sge >= 2 ? source_sge : 0;
    if (ub_registered_pool_enabled())
        UB_LOG(UB_LOG_INFO, p->log_id, "object_source_policy",
               "device_sge=%u requested_sge=%u retry_requested_sge=%u returned_sge=%u effective_sge=%u",
               cap->max_jfs_sge, source_requested_sge, source_attempt_sge,
               p->jetty->jetty_cfg.jfs_cfg.max_sge, p->source_sge_capacity);
    p->inline_bytes = requested_inline_bytes;
    UB_LOG(UB_LOG_INFO, p->log_id, "inline_policy",
           "requested_bytes=%u device_cap_bytes=%u jetty_cap_bytes=%u effective_bytes=%u length_includes_header=1 cq_required=1",
           requested_inline_bytes, cap->max_jfs_inline_len, p->jetty->jetty_cfg.jfs_cfg.max_inline_data, p->inline_bytes);
    size_t page = ub_memory_page_size();
    if (!page) {
        set_error(p, "registered arena page size", errno);
        goto fail;
    }
    p->rx_replace = resource_config.rx_replace;
    size_t slot_bytes = p->write_mode ? p->slots * (p->stride + 64u) : p->stride * p->slots * (p->rx_replace ? 3 : 2);
    p->tx_pool_offset = (slot_bytes + page - 1) / page * page;
    p->tx_pool_count = resource_config.tx_pool_chunks;
    p->tx_pool_capacity = resource_config.tx_pool_chunk_bytes;
    p->tx_pool_stride = (p->tx_pool_capacity + page - 1) / page * page;
    p->arena_size = p->tx_pool_offset + p->tx_pool_count * p->tx_pool_stride;
    if (!arena_cache_take(p)) {
        p->arena = native_memory_map(p->arena_size);
        if (p->arena == MAP_FAILED) {
            set_error(p, "registered arena allocation", errno);
            goto fail;
        }
        /* Pay anonymous-page allocation on the initialization worker, before
         * registration/READY. Include the complete RX/TX arena and TX chunks;
         * one volatile write per page prevents relying on provider pinning or
         * a later first SEND to materialize pages. NUMA placement follows this
         * worker's inherited CPU/memory policy; cache reuse clears cold above. */
        volatile unsigned char *resident = p->arena;
        for (size_t offset = 0; offset < p->arena_size; offset += page)
            resident[offset] = 0;
        urma_seg_cfg_t segment = {0};
        segment.va = (uintptr_t)p->arena;
        segment.len = p->arena_size;
        segment.flag.bs.access = URMA_ACCESS_LOCAL_ONLY;
        STAT_INC(native_arena_register_attempts);
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_REGISTER);
        p->segment = api.register_seg(p->context, &segment);
        ub_prof_end(UB_PROF_NATIVE_REGISTER, sample);
        if (!p->segment) {
            STAT_INC(native_arena_register_errors);
            set_error(p, "urma_register_seg", errno);
            goto fail;
        }
        STAT_INC(native_arena_register_successes);
    }
    if (p->read_enabled) {
        urma_seg_cfg_t source = {.va = (uintptr_t)p->arena + p->tx_pool_offset,
                                 .len = (uint64_t)p->tx_pool_count * p->tx_pool_stride};
        source.flag.bs.access = URMA_ACCESS_READ;
        source.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
        ssize_t got;
        do {
            got = getrandom(&source.token_value, sizeof(source.token_value), 0);
        } while (got < 0 && errno == EINTR);
        if (got != sizeof(source.token_value)) {
            set_error(p, "READ source token entropy", EIO);
            goto fail;
        }
        p->read_token = source.token_value;
        STAT_INC(native_arena_register_attempts);
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_REGISTER);
        p->read_segment = api.register_seg(p->context, &source);
        ub_prof_end(UB_PROF_NATIVE_REGISTER, sample);
        if (!p->read_segment) {
            STAT_INC(native_arena_register_errors);
            set_error(p, "urma_register_seg(READ source)", errno);
            goto fail;
        }
        STAT_INC(native_arena_register_successes);
        if (p->read_segment->seg.ext.flag.value || p->read_segment->seg.ext.length) {
            set_error(p, "READ source extended descriptor unsupported", ENOTSUP);
            goto fail;
        }
    }
    if (p->write_mode) {
        p->write_target_size = (p->slots * p->stride + page - 1) / page * page;
        p->write_target = native_memory_map(p->write_target_size);
        if (p->write_target == MAP_FAILED) {
            set_error(p, "WRITE target allocation", errno);
            goto fail;
        }
        volatile unsigned char *resident = p->write_target;
        for (size_t offset = 0; offset < p->write_target_size; offset += page)
            resident[offset] = 0;
        urma_seg_cfg_t target = {.va = (uintptr_t)p->write_target, .len = p->write_target_size};
        /* URMA core requires READ with WRITE. Only this dedicated target
         * segment receives remote WRITE rights. Opt-in READ sources use a
         * separate READ-only segment over just the TX pool. */
        target.flag.bs.access = URMA_ACCESS_READ | URMA_ACCESS_WRITE;
        target.flag.bs.token_policy = URMA_TOKEN_PLAIN_TEXT;
        ssize_t got;
        do {
            got = getrandom(&target.token_value, sizeof(target.token_value), 0);
        } while (got < 0 && errno == EINTR);
        if (got != sizeof(target.token_value)) {
            set_error(p, "WRITE segment token entropy", EIO);
            goto fail;
        }
        p->write_token = target.token_value;
        STAT_INC(native_arena_register_attempts);
        ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_REGISTER);
        p->write_segment = api.register_seg(p->context, &target);
        ub_prof_end(UB_PROF_NATIVE_REGISTER, sample);
        if (!p->write_segment) {
            STAT_INC(native_arena_register_errors);
            set_error(p, "urma_register_seg(WRITE target)", errno);
            goto fail;
        }
        STAT_INC(native_arena_register_successes);
        if (p->write_segment->seg.ext.flag.value || p->write_segment->seg.ext.length) {
            set_error(p, "WRITE target extended segment descriptor unsupported", ENOTSUP);
            goto fail;
        }
    }
    initialize_wr_templates(p);
    if (resource_config.rx_cq_thread && rx_executor_prepare(p))
        goto fail;
    STAT_INC(native_rearm_calls);
    ub_prof_token rearm_sample = ub_prof_begin(UB_PROF_NATIVE_REARM);
    int rearm_result = api.rearm_jfc(p->jfc, false);
    ub_prof_end(UB_PROF_NATIVE_REARM, rearm_sample);
    if (rearm_result) {
        set_error(p, "initial rearm", EIO);
        goto fail;
    }
    if (provider_async_error(p)) goto fail;
    if (ub_log_enabled(UB_LOG_INFO)) {
        char eid[33];
        format_eid(eid, p->jetty->jetty_id.eid.raw);
        ub_log_event(UB_LOG_INFO, p->log_id, "local_endpoint", "eid=%s jetty=%u uasid=%u registered_bytes=%zu",
                     eid, p->jetty->jetty_id.id, p->jetty->jetty_id.uasid, p->arena_size);
    }
    STAT_INC(native_create_successes);
    if (ub_registered_pool_enabled()) {
        switch (p->source_sge_capacity) {
        case 2: STAT_INC(native_object_source_sge_2_connections); break;
        case 3: STAT_INC(native_object_source_sge_3_connections); break;
        case 4: STAT_INC(native_object_source_sge_4_connections); break;
        case 5: STAT_INC(native_object_source_sge_5_connections); break;
        default: STAT_INC(native_object_source_unsupported_connections); break;
        }
    }
    if (p->write_mode)
        STAT_INC(native_write_connections_created);
    ub_prof_end(UB_PROF_NATIVE_CREATE, create_sample);
    return p;
fail:
    STAT_INC(native_create_errors);
    if (n) snprintf(error, n, "%s", p->error);
    /* Return the failed resource closure to the engine so its quarantine accounting owns it. */
    atomic_store(&p->connect_state, -1);
    ub_prof_end(UB_PROF_NATIVE_CREATE, create_sample);
    return p;
}
void ub_provider_endpoint(ub_provider *p, unsigned char e[UB_ENDPOINT_SIZE]) {
    memset(e, 0, UB_ENDPOINT_SIZE);
    if (!p->jetty) return;
    memcpy(e, p->jetty->jetty_id.eid.raw, 16);
    put32(e + 16, p->jetty->jetty_id.uasid);
    put32(e + 20, p->jetty->jetty_id.id);
    put32(e + 24, p->token.token);
    put32(e + 28, URMA_TM_RC);
    put32(e + 32, URMA_OL);
}
int ub_provider_window(ub_provider *p, unsigned char out[UB_WRITE_WINDOW_SIZE]) {
    if (!p->write_mode || !p->write_segment || p->write_exposed || p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    const urma_seg_t *seg = &p->write_segment->seg;
    memset(out, 0, UB_WRITE_WINDOW_SIZE);
    put32(out, 0x55425731u);
    put32(out + 4, 1);
    put32(out + 8, (uint32_t)p->stride);
    put32(out + 12, p->slots);
    memcpy(out + 16, seg->ubva.eid.raw, 16);
    put32(out + 32, seg->ubva.uasid);
    put32(out + 36, seg->attr.value);
    window_put64(out + 40, seg->ubva.va);
    window_put64(out + 48, seg->len);
    put32(out + 56, seg->token_id);
    put32(out + 60, p->write_token.token);
    /* Conservatively exposed before queuing: a partial control send can
     * disclose enough authorization for peer DMA. Only FIN proof releases it. */
    p->write_exposed = 1;
    return 0;
}
int ub_provider_import_window(ub_provider *p, const unsigned char in[UB_WRITE_WINDOW_SIZE]) {
    if (!p->write_mode || p->write_import_ready || p->worker_started || p->retire_started || get32(in) != 0x55425731u ||
        get32(in + 4) != 1) {
        errno = EPROTO;
        return -1;
    }
    unsigned stride = get32(in + 8), slots = get32(in + 12);
    urma_seg_t seg = {0};
    /* Preserve register_seg's object address independently of the Jetty
     * endpoint. The same connection's control channel carries both provider
     * descriptors; do not assume their EIDs must be identical in bonding.
     * Segment rights are checked again by import_seg. */
    memcpy(seg.ubva.eid.raw, in + 16, 16);
    seg.ubva.uasid = get32(in + 32);
    seg.attr.value = get32(in + 36);
    seg.ubva.va = window_get64(in + 40);
    seg.len = window_get64(in + 48);
    seg.token_id = get32(in + 56);
    if (!slots || slots > UB_MAX_SLOTS || stride < 4096u + UB_FRAME_HEADER ||
        stride > UB_WRITE_MAX_PAYLOAD + UB_FRAME_HEADER || !seg.ubva.va || seg.ubva.va > UINT64_MAX - seg.len ||
        seg.len < (uint64_t)stride * slots || !(seg.attr.bs.access & URMA_ACCESS_WRITE) ||
        seg.attr.bs.token_policy != URMA_TOKEN_PLAIN_TEXT || seg.attr.bs.reserved || seg.attr.bs.dsva ||
        seg.attr.bs.non_pin || seg.attr.bs.user_iova) {
        errno = EPROTO;
        return -1;
    }
    p->write_peer_stride = stride;
    p->write_peer_slots = slots;
    p->write_peer_segment = seg;
    p->write_peer_token.token = get32(in + 60);
    p->write_import_ready = 1;
    return 0;
}
int ub_provider_read_supported(ub_provider *p) {
    return p && p->read_enabled && p->read_segment && !p->retire_started;
}
int ub_provider_read_window(ub_provider *p, unsigned char out[UB_READ_WINDOW_SIZE]) {
    if (!out || !ub_provider_read_supported(p) || p->read_exposed) {
        errno = EINVAL;
        return -1;
    }
    const urma_seg_t *seg = &p->read_segment->seg;
    memset(out, 0, UB_READ_WINDOW_SIZE);
    put32(out, 0x55425231u);
    put32(out + 4, 1);
    put32(out + 8, (uint32_t)p->tx_pool_capacity);
    put32(out + 12, p->tx_pool_count);
    memcpy(out + 16, seg->ubva.eid.raw, 16);
    put32(out + 32, seg->ubva.uasid);
    put32(out + 36, seg->attr.value);
    window_put64(out + 40, seg->ubva.va);
    window_put64(out + 48, seg->len);
    put32(out + 56, seg->token_id);
    put32(out + 60, p->read_token.token);
    p->read_exposed = 1;
    return 0;
}
int ub_provider_import_read_window(ub_provider *p, const unsigned char in[UB_READ_WINDOW_SIZE]) {
    if (!in || !p->read_enabled || p->read_import_ready || p->worker_started || p->retire_started ||
        get32(in) != 0x55425231u || get32(in + 4) != 1) {
        errno = EPROTO;
        return -1;
    }
    unsigned capacity = get32(in + 8), count = get32(in + 12);
    urma_seg_t seg = {0};
    memcpy(seg.ubva.eid.raw, in + 16, 16);
    seg.ubva.uasid = get32(in + 32);
    seg.attr.value = get32(in + 36);
    seg.ubva.va = window_get64(in + 40);
    seg.len = window_get64(in + 48);
    seg.token_id = get32(in + 56);
    if (!count || count > UB_TX_POOL_MAX || capacity < 4096 || capacity > UB_TX_POOL_MAX_CHUNK_BYTES ||
        !seg.ubva.va || seg.ubva.va > UINT64_MAX - seg.len || seg.len % count ||
        seg.len / count < capacity || seg.len / count > UB_TX_POOL_MAX_CHUNK_BYTES + 65536u ||
        seg.attr.bs.access != URMA_ACCESS_READ || seg.attr.bs.token_policy != URMA_TOKEN_PLAIN_TEXT ||
        seg.attr.bs.reserved || seg.attr.bs.dsva || seg.attr.bs.non_pin || seg.attr.bs.user_iova) {
        errno = EPROTO;
        return -1;
    }
    p->read_peer_count = count;
    p->read_peer_capacity = capacity;
    p->read_peer_stride = seg.len / count;
    p->read_peer_segment = seg;
    p->read_peer_token.token = get32(in + 60);
    p->read_import_ready = 1;
    return 0;
}
void ub_provider_peer_quiesced(ub_provider *p) {
    if (p->write_mode || p->read_enabled)
        p->write_peer_quiet = 1;
}
int ub_provider_connect(ub_provider *p, const unsigned char e[UB_ENDPOINT_SIZE]) {
    if (atomic_load_explicit(&p->connect_state, memory_order_acquire) < 0 || p->worker_started ||
        get32(e + 28) != URMA_TM_RC || get32(e + 32) != URMA_OL || get32(e + 36) || !get32(e + 20)) {
        errno = EPROTO;
        return -1;
    }
    memcpy(p->endpoint, e, UB_ENDPOINT_SIZE);
    if (ub_log_enabled(UB_LOG_INFO)) {
        char eid[33];
        format_eid(eid, e);
        ub_log_event(UB_LOG_INFO, p->log_id, "peer_endpoint", "eid=%s jetty=%u uasid=%u", eid, get32(e + 20), get32(e + 16));
    }
    p->connect_requested = 1;
    return 0;
}
int ub_provider_ready(ub_provider *p) {
    if (p->connect_requested && !p->worker_started && !p->retire_started && (!p->write_mode || p->write_import_ready) &&
        (!p->read_enabled || p->read_import_ready)) {
        if (provider_async_error(p)) return -1;
        if (start_worker(p, connect_worker) < 0) atomic_store_explicit(&p->connect_state, -1, memory_order_release);
    }
    int state = atomic_load_explicit(&p->connect_state, memory_order_acquire);
    if (!p->retire_started && (!p->worker_started || state) && provider_async_error(p)) return -1;
    if (state == 1 && !p->retire_started) {
        if (rx_executor_error(p) || rx_executor_attach(p))
            return -1;
    }
    return state;
}
int ub_provider_fds(ub_provider *p, int *fds, unsigned n) {
    if (n < (p->read_jfce ? 3u : 2u) || !p->jfce || !p->context || p->notifyfd < 0 || atomic_load(&p->connect_state) < 0) {
        errno = ENODEV;
        return -1;
    }
    fds[0] = p->rx_exec ? rx_executor_owner_fd(p) : p->jfce->fd;
    fds[1] = p->notifyfd;
    if (p->read_jfce)
        fds[2] = p->read_jfce->fd;
    return p->read_jfce ? 3 : 2;
}
int ub_provider_send(ub_provider *p, unsigned i, size_t length) {
    if (p->write_mode) {
        ub_send_request request = {.slot = i, .length = length};
        return ub_provider_send_batch(p, &request, 1);
    }
    int ready = ub_provider_ready(p);
    if (ready < 0) return -1;
    if (ready != 1 || p->retire_started || i >= p->slots || p->tx_posted[i] || length > p->stride) {
        errno = EINVAL;
        return -1;
    }
    if (p->tx_generation[i] == (UB_RX_ID >> 8) - 1) {
        errno = EOVERFLOW;
        return -1;
    }
    urma_jfs_wr_t *wr = &p->tx_wr[i], *bad = NULL;
    p->tx_sge[i][0].len = (uint32_t)length;
    wr->flag.bs.inline_flag = p->inline_bytes && length <= p->inline_bytes;
    wr->tjetty = p->target;
    wr->user_ctx = ((p->tx_generation[i] + 1) << 8) | i;
    wr->send.src.num_sge = 1;
    wr->next = NULL;
    STAT_INC(native_tx_post_attempts);
    ub_prof_token cq_sample = ub_prof_begin(UB_PROF_NATIVE_POST_TO_CQ);
    uint32_t cycle_every = p->rx_exec ? atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed) : 0;
    int cycle_selected = cycle_every ? rx_cycle_post_begin(p, cycle_every) : 0;
    ub_prof_token post_sample = ub_prof_begin(UB_PROF_NATIVE_POST);
    int ret = api.post_jetty_send_wr(p->jetty, wr, &bad);
    uint64_t cycle_time = cycle_selected && !ret ? ub_prof_clock_sampled() : 0;
    if (cycle_selected && !ret)
        ub_prof_end_at_sampled(UB_PROF_NATIVE_POST, post_sample, cycle_time);
    else
        ub_prof_end(UB_PROF_NATIVE_POST, post_sample);
    if (cycle_every) rx_cycle_post_end(p, cycle_selected, !ret, cycle_time);
    if (ret) {
        ub_prof_cancel(UB_PROF_NATIVE_POST_TO_CQ, cq_sample);
        STAT_INC(native_tx_post_errors);
        UB_LOG(UB_LOG_ERROR, p->log_id, "tx_post_error",
               "slot=%u length=%zu status=%d acceptance_known=%d", i, length,
               ret, bad == wr);
        errno = ret > 0 && ret < URMA_FAIL ? ret : EIO;
        if (bad != wr) {
            STAT_INC(native_tx_post_uncertain);
            p->tx_posted[i] = 1;
            p->tx_outstanding++;
            return -2;
        }
        return -1;
    }
    p->tx_generation[i]++;
    p->tx_posted[i] = 1;
    p->tx_outstanding++;
    p->tx_posted_length[i] = length;
    p->tx_prof[i] = cq_sample;
    STAT_INC(native_tx_posted_wr);
    STAT_ADD(native_tx_posted_bytes, length);
    if (wr->flag.bs.inline_flag) {
        STAT_INC(native_tx_inline_posted_wr);
        STAT_ADD(native_tx_inline_posted_bytes, length);
    }
    UB_LOG(UB_LOG_DEBUG, p->log_id, "tx_post", "slot=%u generation=%llu length=%zu", i, (unsigned long long)p->tx_generation[i], length);
    return 0;
}
int ub_provider_send_batch(ub_provider *p, const ub_send_request *requests, unsigned count) {
    if (!requests || !count || count > UB_SEND_BATCH_MAX) {
        errno = EINVAL;
        return -1;
    }
    if (!p->write_mode && count == 1 && !requests[0].external_count && !requests[0].registered_buffer && !requests[0].registered_offset &&
        !requests[0].registered_length)
        return ub_provider_send(p, requests[0].slot, requests[0].length);
    int ready = ub_provider_ready(p);
    if (ready < 0) return -1;
    if (ready != 1 || p->retire_started) {
        errno = EINVAL;
        return -1;
    }
    if (p->write_mode && (!p->write_remote_segment || p->write_tx_sequence > UINT64_MAX - count)) {
        errno = EOVERFLOW;
        return -1;
    }
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned i = requests[j].slot;
        if (i >= p->slots || p->tx_posted[i] || requests[j].length > p->stride || seen[i] ||
            (p->write_mode && requests[j].length > p->write_peer_stride)) {
            errno = EINVAL;
            return -1;
        }
        const ub_send_request *r = &requests[j];
        if (r->external_count) {
            if (!p->source_sge_capacity || r->external_count > 2 || r->registered_buffer ||
                r->registered_offset || r->registered_length) {
                errno = EINVAL;
                return -1;
            }
            size_t end = p->frame_header_size, sge_end = 0;
            unsigned source_sge_count = 0;
            for (unsigned k = 0; k < r->external_count; k++) {
                const ub_registered_span *source = r->external_source[k];
                if (!source || r->external_offset[k] < end || r->external_offset[k] > r->length ||
                    source->length > r->length - r->external_offset[k]) {
                    errno = EINVAL;
                    return -1;
                }
                if (ub_registered_validate(source, p->context)) return -1;
                source_sge_count += (r->external_offset[k] != sge_end) + 1;
                end = sge_end = r->external_offset[k] + source->length;
            }
            source_sge_count += sge_end != r->length;
            if (source_sge_count > p->source_sge_capacity) {
                errno = EINVAL;
                return -1;
            }
        } else if (r->registered_buffer) {
            size_t header = r->registered_length <= r->length
                                ? r->length - r->registered_length
                                : 0;
            if (r->registered_buffer > p->tx_pool_count ||
                !r->registered_length || (p->read_enabled ? (header != 48 && header != 64) : (header != 40 && header != 56)) ||
                r->registered_offset > p->tx_pool_capacity ||
                r->registered_length >
                    p->tx_pool_capacity - r->registered_offset) {
                errno = EINVAL;
                return -1;
            }
        } else if (r->registered_offset || r->registered_length) {
            errno = EINVAL;
            return -1;
        }
        if (p->tx_generation[i] == (UB_RX_ID >> 8) - 1) {
            errno = EOVERFLOW;
            return -1;
        }
        seen[i] = 1;
    }
    /* Cold-built per-slot templates need only dynamic lengths, addresses,
     * generation and linkage. An unposted slot owns its descriptors; payload
     * and registered chunks remain pinned through completion or retirement. */
    urma_jfs_wr_t *first = &p->tx_wr[requests[0].slot], *bad = NULL;
    ub_prof_token samples[UB_SEND_BATCH_MAX];
    for (unsigned j = 0; j < count; j++) {
        unsigned i = requests[j].slot;
        urma_sge_t *sge = p->tx_sge[i];
        urma_jfs_wr_t *wr = &p->tx_wr[i];
        const ub_send_request *r = &requests[j];
        unsigned sge_count = 0;
        if (r->external_count) {
            size_t offset = 0;
            for (unsigned k = 0; k < r->external_count; k++) {
                if (r->external_offset[k] != offset)
                    sge[sge_count++] = (urma_sge_t){.addr = (uintptr_t)ub_provider_tx(p, i) + offset,
                                                    .len = (uint32_t)(r->external_offset[k] - offset),
                                                    .tseg = p->segment};
                const ub_registered_span *source = r->external_source[k];
                sge[sge_count++] = (urma_sge_t){.addr = (uintptr_t)source->data, .len = (uint32_t)source->length, .tseg = source->segment};
                offset = r->external_offset[k] + source->length;
            }
            if (offset != r->length)
                sge[sge_count++] = (urma_sge_t){.addr = (uintptr_t)ub_provider_tx(p, i) + offset,
                                                .len = (uint32_t)(r->length - offset),
                                                .tseg = p->segment};
        } else {
            sge[sge_count++] = (urma_sge_t){.addr = (uintptr_t)ub_provider_tx(p, i),
                                            .len = (uint32_t)(r->length - r->registered_length),
                                            .tseg = p->segment};
            if (r->registered_buffer)
                sge[sge_count++] = (urma_sge_t){.addr = (uintptr_t)ub_provider_tx_pool_data(p, r->registered_buffer - 1) +
                                                        r->registered_offset,
                                                .len = (uint32_t)r->registered_length,
                                                .tseg = p->segment};
        }
        wr->flag.bs.inline_flag =
            p->inline_bytes && requests[j].length <= p->inline_bytes;
        wr->tjetty = p->target;
        wr->user_ctx = ((p->tx_generation[i] + 1) << 8) | i;
        wr->send.src.num_sge = sge_count;
        if (p->write_mode) {
            uint64_t sequence = p->write_tx_sequence + j;
            p->write_dst[i] = (urma_sge_t){.addr = p->write_peer_segment.ubva.va +
                                                   (sequence % p->write_peer_slots) * p->write_peer_stride,
                                           .len = (uint32_t)requests[j].length,
                                           .tseg = p->write_remote_segment};
            wr->opcode = URMA_OPC_WRITE_IMM;
            wr->flag.bs.inline_flag = 0;
            wr->flag.bs.place_order = URMA_STRONG_ORDER;
            wr->rw.src = (urma_sg_t){.sge = sge, .num_sge = sge_count};
            wr->rw.dst = (urma_sg_t){.sge = &p->write_dst[i], .num_sge = 1};
            wr->rw.notify_data = sequence & ((UINT64_C(1) << 20) - 1);
        }
        wr->next = j + 1 < count ? &p->tx_wr[requests[j + 1].slot] : NULL;
    }
    /* Profiling is process-once. Leave token scratch untouched when disabled;
     * the successful slot loop writes zero without an extra scratch clear. */
    uint32_t prof_every = atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
    if (prof_every) ub_prof_begin_batch_sampled(UB_PROF_NATIVE_POST_TO_CQ, prof_every, samples, count);
    STAT_INC(native_tx_post_attempts);
    int cycle_active = p->rx_exec && prof_every;
    int cycle_selected = cycle_active ? rx_cycle_post_begin(p, prof_every) : 0;
    ub_prof_token post_sample = ub_prof_begin(UB_PROF_NATIVE_POST);
    int ret = api.post_jetty_send_wr(p->jetty, first, &bad);
    uint64_t cycle_time = cycle_selected && !ret ? ub_prof_clock_sampled() : 0;
    if (cycle_selected && !ret)
        ub_prof_end_at_sampled(UB_PROF_NATIVE_POST, post_sample, cycle_time);
    else
        ub_prof_end(UB_PROF_NATIVE_POST, post_sample);
    if (cycle_active) rx_cycle_post_end(p, cycle_selected, !ret, cycle_time);
    if (ret) {
        if (count == 1 && bad == first) {
            if (prof_every)
                ub_prof_cancel(UB_PROF_NATIVE_POST_TO_CQ, samples[0]);
            STAT_INC(native_tx_post_errors);
            errno = ret > 0 && ret < URMA_FAIL ? ret : EIO;
            return -1;
        }
        /* Bond providers may return a translated or prevalidated bad_wr.
         * Neither its address nor its user_ctx proves an accepted prefix. */
        for (unsigned j = 0; j < count; j++) {
            p->tx_posted[requests[j].slot] = 1;
            if (prof_every) ub_prof_cancel(UB_PROF_NATIVE_POST_TO_CQ, samples[j]);
        }
        p->tx_outstanding += count;
        STAT_INC(native_tx_post_errors);
        STAT_INC(native_tx_post_uncertain);
        UB_LOG(UB_LOG_ERROR, p->log_id, "tx_batch_post_error", "count=%u status=%d acceptance_known=0", count, ret);
        errno = ret > 0 && ret < URMA_FAIL ? ret : EIO;
        return -2;
    }
    size_t bytes = 0, inline_bytes = 0, registered_bytes = 0;
    unsigned inline_count = 0, registered_count = 0;
    for (unsigned j = 0; j < count; j++) {
        unsigned i = requests[j].slot;
        p->tx_generation[i]++;
        p->tx_posted[i] = 1;
        p->tx_posted_length[i] = requests[j].length;
        p->tx_prof[i] = prof_every ? samples[j] : 0;
        bytes += requests[j].length;
        if (requests[j].registered_buffer) {
            registered_count++;
            registered_bytes += requests[j].registered_length;
        }
        if (p->tx_wr[i].flag.bs.inline_flag) {
            inline_count++;
            inline_bytes += requests[j].length;
        }
    }
    p->tx_outstanding += count;
    if (p->write_mode) {
        p->write_tx_sequence += count;
        STAT_ADD(native_write_posted_wr, count);
    }
    STAT_ADD(native_tx_posted_wr, count);
    STAT_ADD(native_tx_posted_bytes, bytes);
    if (registered_count) {
        STAT_ADD(native_tx_registered_posted_wr, registered_count);
        STAT_ADD(native_tx_registered_posted_bytes, registered_bytes);
    }
    if (inline_count) {
        STAT_ADD(native_tx_inline_posted_wr, inline_count);
        STAT_ADD(native_tx_inline_posted_bytes, inline_bytes);
    }
    UB_LOG(UB_LOG_DEBUG, p->log_id, "tx_batch_post", "count=%u bytes=%zu", count, bytes);
    return 0;
}
/* Every READ is complete-enabled. The same slot cannot be reused until its
 * ordinary TX CQ has passed the existing identity and generation checks. */
static int post_read(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, void *destination, void *segment, size_t length) {
    int ready = ub_provider_ready(p);
    if (ready < 0)
        return -1;
    if (!ub_provider_read_supported(p) || ready != 1 || !p->read_remote_segment ||
        !p->tx_jfc || !p->read_jfce || slot >= p->slots || p->tx_posted[slot] ||
        chunk >= p->read_peer_count || offset > p->read_peer_capacity ||
        !length || length > p->read_peer_capacity - offset || length > p->max_read_size ||
        length > UINT32_MAX || !destination || !segment) {
        errno = EINVAL;
        return -1;
    }
    if (p->tx_generation[slot] == (UB_RX_ID >> 8) - 1) {
        errno = EOVERFLOW;
        return -1;
    }
    /* Arm before posting, then ordinary progress polls CQ before sleeping.
     * A pure READ never depends on remote RX traffic to wake its owner. */
    STAT_INC(native_rearm_calls);
    ub_prof_token rearm = ub_prof_begin(UB_PROF_NATIVE_REARM);
    int armed = api.rearm_jfc(p->tx_jfc, false);
    ub_prof_end(UB_PROF_NATIVE_REARM, rearm);
    if (armed)
        return set_error(p, "READ TX rearm", armed);
    urma_jfs_wr_t *wr = &p->tx_wr[slot], *bad = NULL;
    memset(wr, 0, sizeof(*wr));
    wr->opcode = URMA_OPC_READ;
    wr->flag.bs.complete_enable = 1;
    wr->flag.bs.comp_order = 1;
    wr->flag.bs.place_order = URMA_STRONG_ORDER;
    wr->tjetty = p->target;
    wr->user_ctx = ((p->tx_generation[slot] + 1) << 8) | slot;
    p->tx_sge[slot][0] = (urma_sge_t){.addr = p->read_peer_segment.ubva.va +
                                              (uint64_t)chunk * p->read_peer_stride + offset,
                                      .len = (uint32_t)length,
                                      .tseg = p->read_remote_segment};
    p->write_dst[slot] = (urma_sge_t){.addr = (uintptr_t)destination, .len = (uint32_t)length, .tseg = segment};
    wr->rw.src = (urma_sg_t){.sge = &p->tx_sge[slot][0], .num_sge = 1};
    wr->rw.dst = (urma_sg_t){.sge = &p->write_dst[slot], .num_sge = 1};
    ub_prof_token sample = ub_prof_begin(UB_PROF_NATIVE_POST_TO_CQ);
    ub_prof_token post = ub_prof_begin(UB_PROF_NATIVE_POST);
    STAT_INC(native_tx_post_attempts);
    int ret = api.post_jetty_send_wr(p->jetty, wr, &bad);
    ub_prof_end(UB_PROF_NATIVE_POST, post);
    if (ret) {
        ub_prof_cancel(UB_PROF_NATIVE_POST_TO_CQ, sample);
        STAT_INC(native_tx_post_errors);
        errno = ret > 0 && ret < URMA_FAIL ? ret : EIO;
        if (bad == wr)
            return -1;
        p->tx_posted[slot] = 1;
        p->tx_is_read[slot] = 1;
        p->tx_outstanding++;
        STAT_INC(native_tx_post_uncertain);
        return -2;
    }
    p->tx_generation[slot]++;
    p->tx_posted[slot] = 1;
    p->tx_is_read[slot] = 1;
    p->tx_posted_length[slot] = length;
    p->tx_prof[slot] = sample;
    p->tx_outstanding++;
    STAT_INC(native_tx_posted_wr);
    STAT_ADD(native_tx_posted_bytes, length);
    return 0;
}
int ub_provider_read(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, const ub_registered_span *target, size_t length) {
    if (!target || !length || length > target->length) {
        errno = EINVAL;
        return -1;
    }
    if (ub_registered_validate(target, p->context))
        return -1;
    return post_read(p, slot, chunk, offset, (void *)target->data, target->segment, length);
}
int ub_provider_read_scratch(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, unsigned rx_slot, size_t length) {
    if (!p || rx_slot >= p->slots || !p->write_mode || !p->write_active[rx_slot] ||
        length > p->stride - p->frame_header_size) {
        errno = EINVAL;
        return -1;
    }
    return post_read(p, slot, chunk, offset, (char *)ub_provider_rx(p, rx_slot) + p->frame_header_size,
                     p->write_segment, length);
}
int ub_provider_mock_read_complete(ub_provider *p, unsigned slot, const void *data, size_t n) {
    (void)p;
    (void)slot;
    (void)data;
    (void)n;
    errno = ENOTSUP;
    return -1;
}
enum ub_cq_error { UB_CQ_STATUS,
                   UB_CQ_IDENTITY,
                   UB_CQ_GENERATION,
                   UB_CQ_PEER,
                   UB_CQ_LENGTH,
                   UB_CQ_DUPLICATE };
static int completion_error(ub_provider *p, const urma_cr_t *cr, enum ub_cq_error kind) {
    STAT_INC(native_completion_errors);
    const char *reason;
    switch (kind) {
    case UB_CQ_STATUS:
        STAT_INC(native_completion_status_errors);
        reason = "status";
        break;
    case UB_CQ_IDENTITY:
        STAT_INC(native_completion_identity_errors);
        reason = "identity";
        break;
    case UB_CQ_GENERATION:
        STAT_INC(native_completion_generation_errors);
        reason = "generation";
        break;
    case UB_CQ_PEER:
        STAT_INC(native_completion_peer_errors);
        reason = "peer";
        break;
    case UB_CQ_LENGTH:
        STAT_INC(native_completion_length_errors);
        reason = "length";
        break;
    default:
        STAT_INC(native_completion_duplicate_errors);
        reason = "duplicate";
        break;
    }
    unsigned slot = (unsigned)(cr->user_ctx & 255), receive = cr->flag.bs.s_r;
    int inspect =
        rx_worker_call ? receive : (!rx_executor_attached(p) || !receive);
    uint64_t generation =
        inspect && slot < p->slots
            ? (receive ? p->rx_generation[slot] : p->tx_generation[slot])
            : 0;
    unsigned posted = inspect && slot < p->slots
                          ? (receive ? p->rx_posted[slot] : p->tx_posted[slot])
                          : 0;
    /* Preserve numeric CQ evidence without logging tokens, user_data pointers
     * or registered payload. Fields other than status may be unspecified on
     * a failed CR; record them as observed, never use them to accept that CR.
     * CR status is a separate error domain, not a system errno value. */
    char detail[256];
    snprintf(
        detail, sizeof(detail),
        "CQ reason=%s status=%u flags=%u op=%u ctx=%llx want_gen=%llu len=%u "
        "cap=%zu "
        "local=%u want_local=%u peer=%u want_peer=%u eid_match=%u posted=%u",
        reason, (unsigned)cr->status, (unsigned)cr->flag.value,
        (unsigned)cr->opcode, (unsigned long long)cr->user_ctx,
        (unsigned long long)generation, cr->completion_len, p->stride,
        cr->local_id, p->jetty ? p->jetty->jetty_id.id : 0, cr->remote_id.id,
        get32(p->endpoint + 20),
        (unsigned)!memcmp(cr->remote_id.eid.raw, p->endpoint, 16), posted);
    if (ub_log_enabled(UB_LOG_ERROR)) {
        char actual[33], expected[33];
        format_eid(actual, cr->remote_id.eid.raw);
        format_eid(expected, p->endpoint);
        ub_log_event(UB_LOG_ERROR, p->log_id, "completion_error",
                     "%s actual_eid=%s expected_eid=%s", detail, actual,
                     expected);
    }
    int code = kind == UB_CQ_STATUS ? EIO : EPROTO;
    if (rx_worker_call)
        return rx_executor_fail(p, detail, code);
    snprintf(p->error, sizeof(p->error), "%s", detail);
    errno = code;
    return -1;
}
/* Publish completed counters once per poll, including the already validated
 * prefix before an invalid CQE. Slot ownership and profiling remain per CQE.
 * Snapshots were always independent atomics; no cross-field transaction is
 * promised. Empty totals issue no atomic update. */
struct ub_completed_totals {
    uint64_t rx_wr, rx_bytes, tx_wr, tx_bytes;
};
static void publish_completed(const struct ub_completed_totals *totals) {
    if (totals->rx_wr) {
        STAT_ADD(native_rx_completed_wr, totals->rx_wr);
        STAT_ADD(native_rx_completed_bytes, totals->rx_bytes);
    }
    if (totals->tx_wr) {
        STAT_ADD(native_tx_completed_wr, totals->tx_wr);
        STAT_ADD(native_tx_completed_bytes, totals->tx_bytes);
    }
}
static int completion_error_publish(ub_provider *p, const urma_cr_t *cr, enum ub_cq_error kind, const struct ub_completed_totals *totals) {
    publish_completed(totals);
    return completion_error(p, cr, kind);
}
struct ub_rx_poll_observation {
    unsigned calls, completions, short_polls, short_followup_nonempty;
    unsigned tx_fetched, tx_drained_skips;
    unsigned poll_calls, rx_poll_calls, tx_poll_calls;
    unsigned poll_empty, rx_poll_empty, tx_poll_empty;
};
/* A bounded owner turn may make several physical CQ calls. Publish their
 * observation totals once, including attempts before a later CQ/API failure.
 * These independent counters never promised a cross-field snapshot. */
static void publish_poll_observation(const struct ub_rx_poll_observation *rx) {
    if (rx->poll_calls)
        STAT_ADD(native_poll_calls, rx->poll_calls);
    if (rx->rx_poll_calls)
        STAT_ADD(native_rx_poll_calls, rx->rx_poll_calls);
    if (rx->tx_poll_calls)
        STAT_ADD(native_tx_poll_calls, rx->tx_poll_calls);
    if (rx->poll_empty)
        STAT_ADD(native_poll_empty, rx->poll_empty);
    if (rx->rx_poll_empty)
        STAT_ADD(native_rx_poll_empty, rx->rx_poll_empty);
    if (rx->tx_poll_empty)
        STAT_ADD(native_tx_poll_empty, rx->tx_poll_empty);
    if (rx->short_polls)
        STAT_ADD(native_cq_short_polls, rx->short_polls);
    if (rx->short_followup_nonempty)
        STAT_ADD(native_cq_short_followup_nonempty, rx->short_followup_nonempty);
    if (rx->tx_drained_skips)
        STAT_ADD(native_tx_poll_drained_skips, rx->tx_drained_skips);
}
static int poll_completions(ub_provider *p, urma_jfc_t *queue, urma_cr_t *out, unsigned char *directions, unsigned n, struct ub_rx_poll_observation *rx) {
    rx->poll_calls++;
    int separate_rx = p->tx_jfc && queue == p->jfc;
    int separate_tx = p->tx_jfc && queue == p->tx_jfc;
    rx->rx_poll_calls += separate_rx;
    rx->tx_poll_calls += separate_tx;
    ub_prof_stage stage = separate_rx ? UB_PROF_NATIVE_RX_CQ_POLL : separate_tx ? UB_PROF_NATIVE_TX_CQ_POLL
                                                                                : UB_PROF_NATIVE_SHARED_CQ_POLL;
    ub_prof_token sample = ub_prof_begin(stage);
    int count = api.poll_jfc(queue, (int)n, out);
    /* The three result stages immediately follow each directional base. */
    ub_prof_end_classified(stage, (ub_prof_stage)(stage + (count < 0 || (unsigned)count > n ? 3 : count ? 2
                                                                                                        : 1)),
                           sample);
    if (!count) {
        rx->poll_empty++;
        rx->rx_poll_empty += separate_rx;
        rx->tx_poll_empty += separate_tx;
    }
    if (count < 0 || (unsigned)count > n) {
        STAT_INC(native_poll_errors);
        return count < 0 ? set_error(p, "urma_poll_jfc", EIO)
                         : set_error(p, "invalid completion count", EPROTO);
    }
    if (count > 0 && (unsigned)count < n) rx->short_polls++;
    if (separate_rx) {
        rx->calls++;
        rx->completions += (unsigned)count;
    }
    /* Zero means the original shared CQ; 1 means RX-only, 2 TX-only. */
    memset(directions, p->tx_jfc ? (queue == p->tx_jfc ? 2 : 1) : 0, (size_t)count);
    return count;
}
/* A positive short batch is not an empty-CQ indication. In particular, the
 * bonding provider caps each physical CQ poll below our requested quota.
 * Drain only already available work: zero stops immediately, every positive
 * result spends at least one of the caller's bounded completion slots. */
static int drain_completions(ub_provider *p, urma_jfc_t *queue, urma_cr_t *out, unsigned char *directions, unsigned *count, unsigned quota, struct ub_rx_poll_observation *rx) {
    unsigned end = *count + quota;
    int previous_short = 0;
    while (*count < end) {
        /* A positive TX batch that accounts for every pinned SEND needs no
         * terminal empty probe. Preserve the first probe even with zero
         * outstanding, so stray/late CQEs and CQ API faults remain observable
         * on subsequent owner turns. RX and the shared CQ still drain until
         * zero or quota: posted receive slots do not imply available CQEs.
         * Fetched CQEs remain untrusted until the original validation below;
         * an invalid batch is fatal, never permission to reuse a slot. */
        if (p->tx_jfc && queue == p->tx_jfc && rx->tx_fetched &&
            rx->tx_fetched >= p->tx_outstanding) {
            rx->tx_drained_skips++;
            break;
        }
        unsigned requested = end - *count;
        int more = poll_completions(p, queue, out + *count, directions + *count, requested, rx);
        if (more < 0) return -1;
        if (!more) break;
        if (previous_short) rx->short_followup_nonempty++;
        previous_short = (unsigned)more < requested;
        *count += (unsigned)more;
        if (p->tx_jfc && queue == p->tx_jfc) rx->tx_fetched += (unsigned)more;
    }
    return 0;
}
static int validate_completions(ub_provider *p, const urma_cr_t *c, const unsigned char *directions, unsigned count, ub_completion *out) {
    struct ub_completed_totals completed = {0};
    /* The log policy is process-once. A filtered completion batch needs one
     * policy check, not one per frame; enabled logs retain every CQ record. */
    int completion_debug = count && ub_log_enabled(UB_LOG_DEBUG);
    for (unsigned k = 0; k < count; k++) {
        if (completion_debug)
            ub_log_event(UB_LOG_DEBUG, p->log_id, "completion",
                         "status=%u flags=%u opcode=%u slot=%u generation=%llu "
                         "length=%u local=%u peer=%u",
                         (unsigned)c[k].status, (unsigned)c[k].flag.value,
                         (unsigned)c[k].opcode, (unsigned)(c[k].user_ctx & 255),
                         (unsigned long long)((c[k].user_ctx & ~UB_RX_ID) >> 8),
                         c[k].completion_len, c[k].local_id, c[k].remote_id.id);
        if (c[k].status != URMA_CR_SUCCESS)
            return completion_error_publish(p, &c[k], UB_CQ_STATUS, &completed);
        int receive = c[k].flag.bs.s_r;
        uint64_t id = c[k].user_ctx;
        /* Both directions use this connection's Jetty. A matching WR context
         * alone cannot establish ownership of a completion from another queue.
         * Only successful CRs have identity fields suitable for validation. */
        if (!p->jetty || !c[k].flag.bs.jetty || c[k].local_id != p->jetty->jetty_id.id ||
            !!(id & UB_RX_ID) != receive || (directions[k] && receive != (directions[k] == 1)) ||
            (id & 255) >= p->slots ||
            (receive && c[k].opcode != (p->write_mode ? URMA_CR_OPC_WRITE_WITH_IMM : URMA_CR_OPC_SEND)))
            return completion_error_publish(p, &c[k], UB_CQ_IDENTITY, &completed);
        unsigned i = (unsigned)(id & 255);
        unsigned result_slot = i, result_length = c[k].completion_len;
        uint64_t generation = (id & ~UB_RX_ID) >> 8;
        if (generation != (receive ? p->rx_generation[i] : p->tx_generation[i]))
            return completion_error_publish(p, &c[k], UB_CQ_GENERATION, &completed);
        if (receive) {
            /* UDMA reports remote EID and Jetty ID, but does not populate CQE
             * UASID. The full endpoint (including UASID and token) is used for
             * import/bind; do not read an unreported CQ field as peer identity. */
            if (memcmp(c[k].remote_id.eid.raw, p->endpoint, 16) ||
                c[k].remote_id.id != get32(p->endpoint + 20))
                return completion_error_publish(p, &c[k], UB_CQ_PEER, &completed);
            if (c[k].completion_len > p->stride)
                return completion_error_publish(p, &c[k], UB_CQ_LENGTH, &completed);
            if (!p->rx_posted[i])
                return completion_error_publish(p, &c[k], UB_CQ_DUPLICATE, &completed);
            if (p->write_mode) {
                if (p->write_rx_sequence == UINT64_MAX ||
                    c[k].imm_data != (p->write_rx_sequence & ((UINT64_C(1) << 20) - 1)))
                    return completion_error_publish(p, &c[k], UB_CQ_GENERATION, &completed);
                result_slot = (unsigned)(p->write_rx_sequence % p->slots);
                if (p->write_notify_prepost ? rx_write_target_claim(p, result_slot) : p->write_active[result_slot])
                    return completion_error_publish(p, &c[k], UB_CQ_DUPLICATE, &completed);
                const unsigned char *record = ub_provider_rx(p, result_slot);
                unsigned header = ((unsigned)record[36] << 8) | record[37];
                unsigned bytes = get32(record + 32);
                if (header != p->frame_header_size || !bytes || bytes > p->stride - header)
                    return completion_error_publish(p, &c[k], UB_CQ_LENGTH, &completed);
                if (record[5] == 2) {
                    /* An offer carries only its descriptor and RESP prefix.
                     * The logical length also counts the separately READ body. */
                    if (!p->read_enabled || p->stride - header < 20u)
                        return completion_error_publish(p, &c[k], UB_CQ_LENGTH, &completed);
                    unsigned prefix = get32(record + header + 16);
                    if (prefix > 1024u || prefix >= bytes || prefix > p->stride - header - 20u)
                        return completion_error_publish(p, &c[k], UB_CQ_LENGTH, &completed);
                    result_length = header + 20u + prefix;
                } else {
                    result_length = header + bytes;
                }
                p->write_rq[result_slot] = i;
                p->write_active[result_slot] = 1;
                p->write_rx_sequence++;
                STAT_INC(native_write_completed_rx);
            }
            p->rx_posted[i] = 0;
            completed.rx_wr++;
            completed.rx_bytes += result_length;
        } else {
            if (!p->tx_posted[i] || !p->tx_outstanding)
                return completion_error_publish(p, &c[k], UB_CQ_DUPLICATE, &completed);
            ub_prof_end(UB_PROF_NATIVE_POST_TO_CQ, p->tx_prof[i]);
            p->tx_prof[i] = 0;
            p->tx_posted[i] = 0;
            p->tx_outstanding--;
            completed.tx_wr++;
            /* TX CQ length is not a portable byte count. Retain the successful
             * post length until its matching completion passes validation. */
            completed.tx_bytes += p->tx_posted_length[i];
            if (p->tx_is_read[i])
                result_length = (unsigned)p->tx_posted_length[i];
            p->tx_posted_length[i] = 0;
            if (p->write_mode && !p->tx_is_read[i])
                STAT_INC(native_write_completed_tx);
            p->tx_is_read[i] = 0;
        }
        out[k] = (ub_completion){result_slot, result_length, receive, 0};
    }
    publish_completed(&completed);
    return 0;
}
int ub_provider_poll(ub_provider *p, ub_completion *out, unsigned n, unsigned events) {
    if (events & UB_PROVIDER_EVENT_READ_COMPLETION)
        p->read_events_pending = 1;
    if (read_notifications(p, 0))
        return -1;
    if (p->rx_exec)
        return rx_executor_poll(p, out, n, events);
    p->pending_events |=
        events & (UB_PROVIDER_EVENT_COMPLETION | UB_PROVIDER_EVENT_CONTROL);
    if (p->notifyfd >= 0 && (p->pending_events & UB_PROVIDER_EVENT_CONTROL)) {
        uint64_t value;
        STAT_INC(native_notify_reads);
        ssize_t count = read(p->notifyfd, &value, sizeof(value));
        if (count == (ssize_t)sizeof(value) ||
            (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)))
            p->pending_events &= ~UB_PROVIDER_EVENT_CONTROL;
        else if (count < 0 && errno != EINTR)
            return set_error(p, "provider notification read", errno);
        else if (count >= 0)
            return set_error(p, "short provider notification read", EIO);
    }
    if (p->retire_started)
        return 0;
    /* The connect worker owns initial RX posting. Acquire its completed state
     * before polling completions or reading its slot generations. */
    if (p->worker_started &&
        atomic_load_explicit(&p->connect_state, memory_order_acquire) == 0)
        return 0;
    if (provider_async_error(p))
        return -1;
    unsigned notifications_consumed = 0;
    if (notifications(p, 1, 0, &notifications_consumed))
        return -1;
    if (!p->jfc)
        return 0;
    if (n > UB_COMPLETION_BUDGET)
        n = UB_COMPLETION_BUDGET;
    if (!n) return 0;
    urma_cr_t c[UB_COMPLETION_BUDGET] = {0};
    unsigned char directions[UB_COMPLETION_BUDGET];
    urma_jfc_t *first = p->jfc, *second = NULL;
    unsigned first_budget = n;
    if (p->tx_jfc) {
        first = p->poll_tx_first ? p->tx_jfc : p->jfc;
        second = p->poll_tx_first ? p->jfc : p->tx_jfc;
        p->poll_tx_first ^= 1;
        first_budget = (n + 1) / 2;
    }
    struct ub_rx_poll_observation rx = {0};
    unsigned count = 0;
    int poll_error = drain_completions(p, first, c, directions, &count, first_budget, &rx);
    int first_full = count == first_budget;
    if (!poll_error && second && count < n) {
        poll_error = drain_completions(p, second, c, directions, &count, n - count, &rx);
        /* Give both directions their turn before spending unused capacity on
         * the first CQ. An empty direction is never retried in this turn. */
        if (!poll_error && first_full && count < n)
            poll_error = drain_completions(p, first, c, directions, &count, n - count, &rx);
    }
    int poll_errno = poll_error ? errno : 0;
    /* These are CQ API observations, including successful calls before a
     * later failure. Publish each nonzero counter once per bounded owner turn. */
    publish_poll_observation(&rx);
    /* An API failure after a successful poll does not erase the consumed
     * prefix. Validate/account it below, then fail the whole stream turn.
     * The caller receives no usable batch on error and must retire; it cannot
     * release RX credit or reuse buffers through this fatal return. */
    if (validate_completions(p, c, directions, count, out))
        return -1;
    if (poll_error) {
        errno = poll_errno;
        return -1;
    }
    /* Correlate this successful turn only, after all CQ APIs and validation.
     * Pending readiness alone is not evidence that a notification was consumed. */
    if (notifications_consumed && rx.calls) {
        STAT_INC(native_notified_rx_polls);
        if (!rx.completions) STAT_INC(native_notified_rx_empty);
    }
    return count;
}
int ub_provider_mock_receive(ub_provider *p, const void *data, size_t n) {
    (void)p;
    (void)data;
    (void)n;
    errno = ENOTSUP;
    return -1;
}
int ub_provider_mock_sent(ub_provider *p, unsigned i) {
    (void)p;
    (void)i;
    errno = ENOTSUP;
    return -1;
}
const char *ub_provider_error(ub_provider *p) {
    return p->error;
}
size_t ub_provider_memory(ub_provider *p) {
    return sizeof(*p) + p->arena_size + p->write_target_size + UB_CONTROL_STACK_SIZE + rx_executor_memory(p);
}
#include "ub_provider_rx_worker.inc"
#endif
