/* SPDX-License-Identifier: BSD-3-Clause */
#define _POSIX_C_SOURCE 200809L
#include "ub_prof.h"
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

_Atomic uint32_t ub_prof_sample_every;
static _Atomic uint32_t prof_sample_mode;
static _Atomic pid_t prof_owner;
/* 0 untouched/in progress, 2 ready, -1 invalid configuration. */
static atomic_int prof_initialized;
static struct {
    _Atomic uint64_t attempts, count, sum_ns, max_ns, cancelled, dropped, sampled_bytes;
    _Atomic uint64_t hist[UB_PROF_BUCKETS];
} prof_stats[UB_PROF_STAGE_COUNT];

static pthread_once_t prof_once = PTHREAD_ONCE_INIT;
static void prof_configure(void) {
    const char *text = getenv("KV_URMA_PROF_SAMPLE_EVERY");
    uint32_t every = 0;
    if (text) {
        if (!*text) goto invalid;
        for (const char *c = text; *c; c++) {
            if (*c < '0' || *c > '9' || every > (UINT32_MAX - (unsigned)(*c - '0')) / 10) goto invalid;
            every = every * 10 + (unsigned)(*c - '0');
        }
    }
    const char *mode = getenv("KV_URMA_PROF_SAMPLE_MODE");
    uint32_t stratified = mode && !strcmp(mode, "stratified");
    if (mode && !stratified && strcmp(mode, "stride")) goto invalid;
    atomic_store_explicit(&prof_sample_mode, stratified, memory_order_relaxed);
    atomic_store_explicit(&ub_prof_sample_every, every, memory_order_relaxed);
    atomic_store_explicit(&prof_initialized, 2, memory_order_release);
    return;
invalid:
    atomic_store_explicit(&prof_initialized, -1, memory_order_release);
}
int ub_prof_init(char *error, size_t n) {
    int saved = errno;
    pid_t pid = getpid(), expected_owner = 0;
    atomic_compare_exchange_strong_explicit(&prof_owner, &expected_owner, pid, memory_order_relaxed, memory_order_relaxed);
    if (atomic_load_explicit(&prof_owner, memory_order_relaxed) != pid) {
        if (n) snprintf(error, n, "URMA profiling cannot initialize after fork; exec a new process");
        errno = ECHILD;
        return -1;
    }
    /* Only environment parsing runs inside once: no device work, I/O or
     * callbacks. Concurrent first connections wait for that bounded setup
     * instead of failing transiently. Fork children reject before the once. */
    int code = pthread_once(&prof_once, prof_configure);
    if (code || atomic_load_explicit(&prof_initialized, memory_order_acquire) != 2) {
        if (n) snprintf(error, n, "KV_URMA_PROF_SAMPLE_EVERY must be 0..4294967295; KV_URMA_PROF_SAMPLE_MODE must be stride or stratified");
        errno = code ? code : EINVAL;
        return -1;
    }
    errno = saved;
    return 0;
}
int ub_prof_get_snapshot(ub_prof_snapshot *out) {
    int saved = errno;
    pid_t owner = atomic_load_explicit(&prof_owner, memory_order_relaxed);
    if (owner && owner != getpid()) {
        errno = ECHILD;
        return -1;
    }
    if (!out) {
        errno = EINVAL;
        return -1;
    }
    out->initialized = atomic_load_explicit(&prof_initialized, memory_order_acquire) == 2;
    out->sample_every = atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
    out->sample_mode = atomic_load_explicit(&prof_sample_mode, memory_order_relaxed);
    for (unsigned i = 0; i < UB_PROF_STAGE_COUNT; i++) {
#define UB_PROF_LOAD(field) out->stages[i].field = atomic_load_explicit(&prof_stats[i].field, memory_order_relaxed)
        UB_PROF_LOAD(attempts);
        UB_PROF_LOAD(count);
        UB_PROF_LOAD(sum_ns);
        UB_PROF_LOAD(max_ns);
        UB_PROF_LOAD(cancelled);
        UB_PROF_LOAD(dropped);
        UB_PROF_LOAD(sampled_bytes);
#undef UB_PROF_LOAD
        for (unsigned b = 0; b < UB_PROF_BUCKETS; b++)
            out->stages[i].hist[b] = atomic_load_explicit(&prof_stats[i].hist[b], memory_order_relaxed);
    }
    errno = saved;
    return 0;
}
const char *ub_prof_stage_name(ub_prof_stage stage) {
    static const char *const names[] = {
#define UB_PROF_NAME(symbol, name) #name,
        UB_PROF_STAGE_LIST(UB_PROF_NAME)
#undef UB_PROF_NAME
    };
    return (unsigned)stage < UB_PROF_STAGE_COUNT ? names[stage] : "invalid";
}
uint64_t ub_prof_bucket_upper_ns(unsigned bucket) {
    return bucket < UB_PROF_BUCKETS - 1 ? UINT64_C(1) << bucket : UINT64_MAX;
}
static uint64_t prof_clock(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) || now.tv_sec < 0 || now.tv_nsec < 0 || now.tv_nsec >= 1000000000 ||
        (uint64_t)now.tv_sec > (UINT64_MAX - (uint64_t)now.tv_nsec) / 1000000000) return 0;
    return (uint64_t)now.tv_sec * 1000000000 + (uint64_t)now.tv_nsec;
}
/* Stateless selection preserves scalar/batch and cross-thread reservation order.
 * One sample per complete block, no RNG lock/allocation or extra clock reads.
 * This hash is diagnostic phase mixing, not a source of security randomness. */
static int prof_selected(ub_prof_stage stage, uint64_t attempt, uint32_t every) {
    if (every == 1) return 1;
    int power_two = !(every & (every - 1u));
    uint64_t offset = power_two ? attempt & (every - 1u) : attempt % every;
    if (!atomic_load_explicit(&prof_sample_mode, memory_order_relaxed)) return !offset;
    uint64_t block = power_two ? attempt >> __builtin_ctz(every) : attempt / every;
    uint64_t mixed = block + UINT64_C(0x9e3779b97f4a7c15) * ((uint64_t)stage + 1);
    mixed = (mixed ^ (mixed >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    mixed = (mixed ^ (mixed >> 27)) * UINT64_C(0x94d049bb133111eb);
    mixed ^= mixed >> 31;
    uint64_t selected = power_two ? mixed & (every - 1u) : mixed % every;
    return offset == selected;
}

static ub_prof_token prof_start(ub_prof_stage stage) {
    int saved = errno;
    uint64_t token = prof_clock();
    if (!token) atomic_fetch_add_explicit(&prof_stats[stage].dropped, 1, memory_order_relaxed);
    errno = saved;
    return token;
}
ub_prof_token ub_prof_begin_sampled(ub_prof_stage stage, uint32_t every) {
    if ((unsigned)stage >= UB_PROF_STAGE_COUNT || !every) return 0;
    uint64_t attempt = atomic_fetch_add_explicit(&prof_stats[stage].attempts, 1, memory_order_relaxed);
    return prof_selected(stage, attempt, every) ? prof_start(stage) : 0;
}
void ub_prof_begin_batch_sampled(ub_prof_stage stage, uint32_t every, ub_prof_token *tokens, unsigned count) {
    if (!tokens || !count) return;
    if ((unsigned)stage >= UB_PROF_STAGE_COUNT || !every) {
        for (unsigned i = 0; i < count; i++) tokens[i] = 0;
        return;
    }
    uint64_t first = atomic_fetch_add_explicit(&prof_stats[stage].attempts, count, memory_order_relaxed);
    for (unsigned i = 0; i < count; i++) {
        /* Unsigned wrap preserves the scalar counter's selection semantics. */
        tokens[i] = prof_selected(stage, first + i, every) ? prof_start(stage) : 0;
    }
}
static void prof_record(ub_prof_stage stage, uint64_t duration) {
    unsigned bucket = duration <= 1 ? 0 : 64u - (unsigned)__builtin_clzll(duration - 1);
    if (bucket >= UB_PROF_BUCKETS) bucket = UB_PROF_BUCKETS - 1;
    atomic_fetch_add_explicit(&prof_stats[stage].hist[bucket], 1, memory_order_relaxed);
    uint64_t old = atomic_load_explicit(&prof_stats[stage].sum_ns, memory_order_relaxed);
    while (!atomic_compare_exchange_weak_explicit(&prof_stats[stage].sum_ns, &old,
                                                  duration > UINT64_MAX - old ? UINT64_MAX : old + duration, memory_order_relaxed, memory_order_relaxed)) {
    }
    old = atomic_load_explicit(&prof_stats[stage].max_ns, memory_order_relaxed);
    while (old < duration && !atomic_compare_exchange_weak_explicit(&prof_stats[stage].max_ns, &old, duration,
                                                                    memory_order_relaxed, memory_order_relaxed)) {
    }
    atomic_fetch_add_explicit(&prof_stats[stage].count, 1, memory_order_relaxed);
}
void ub_prof_end_classified_sampled(ub_prof_stage stage, ub_prof_stage outcome, ub_prof_token token) {
    if ((unsigned)stage >= UB_PROF_STAGE_COUNT) return;
    int classified = (unsigned)outcome < UB_PROF_STAGE_COUNT && outcome != stage;
    if (!token) {
        if (classified) atomic_fetch_add_explicit(&prof_stats[outcome].attempts, 1, memory_order_relaxed);
        return;
    }
    int saved = errno;
    uint64_t end = prof_clock();
    /* Finish the timed interval before outcome accounting/aggregation. */
    if (classified) atomic_fetch_add_explicit(&prof_stats[outcome].attempts, 1, memory_order_relaxed);
    if (!end || end < token) {
        atomic_fetch_add_explicit(&prof_stats[stage].dropped, 1, memory_order_relaxed);
        if (classified) atomic_fetch_add_explicit(&prof_stats[outcome].dropped, 1, memory_order_relaxed);
    } else {
        prof_record(stage, end - token);
        if (classified) prof_record(outcome, end - token);
    }
    errno = saved;
}
void ub_prof_end_sampled(ub_prof_stage stage, ub_prof_token token) {
    ub_prof_end_classified_sampled(stage, UB_PROF_STAGE_COUNT, token);
}
void ub_prof_end_bytes_sampled(ub_prof_stage stage, ub_prof_token token, uint64_t bytes) {
    if (!token || (unsigned)stage >= UB_PROF_STAGE_COUNT) return;
    int saved = errno;
    uint64_t end = prof_clock();
    if (!end || end < token) {
        atomic_fetch_add_explicit(&prof_stats[stage].dropped, 1, memory_order_relaxed);
    } else {
        uint64_t old = atomic_load_explicit(&prof_stats[stage].sampled_bytes, memory_order_relaxed);
        while (!atomic_compare_exchange_weak_explicit(&prof_stats[stage].sampled_bytes, &old,
                  bytes > UINT64_MAX - old ? UINT64_MAX : old + bytes, memory_order_relaxed, memory_order_relaxed)) {
        }
        prof_record(stage, end - token);
    }
    errno = saved;
}
void ub_prof_end_at_sampled(ub_prof_stage stage, ub_prof_token token, ub_prof_token end) {
    if (!token || (unsigned)stage >= UB_PROF_STAGE_COUNT) return;
    if (!end || end < token)
        atomic_fetch_add_explicit(&prof_stats[stage].dropped, 1, memory_order_relaxed);
    else
        prof_record(stage, end - token);
}
void ub_prof_cancel_sampled(ub_prof_stage stage) {
    if ((unsigned)stage < UB_PROF_STAGE_COUNT)
        atomic_fetch_add_explicit(&prof_stats[stage].cancelled, 1, memory_order_relaxed);
}

int ub_prof_rx_cycle_select(uint32_t every) {
    if (!every) return 0;
    uint64_t attempt = atomic_fetch_add_explicit(&prof_stats[UB_PROF_NATIVE_RX_CYCLE_POST_TO_PUBLISH].attempts, 1,
                                                 memory_order_relaxed);
    atomic_fetch_add_explicit(&prof_stats[UB_PROF_NATIVE_RX_CYCLE_PUBLISH_TO_OWNER].attempts, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&prof_stats[UB_PROF_NATIVE_RX_CYCLE_POST_TO_OWNER].attempts, 1, memory_order_relaxed);
    return prof_selected(UB_PROF_NATIVE_RX_CYCLE_POST_TO_PUBLISH, attempt, every);
}
ub_prof_token ub_prof_clock_sampled(void) {
    int saved = errno;
    ub_prof_token value = prof_clock();
    errno = saved;
    return value;
}
void ub_prof_rx_cycle_cancel(void) {
    for (unsigned stage = UB_PROF_NATIVE_RX_CYCLE_POST_TO_PUBLISH; stage <= UB_PROF_NATIVE_RX_CYCLE_POST_TO_OWNER;
         stage++)
        ub_prof_cancel_sampled((ub_prof_stage)stage);
}
void ub_prof_rx_cycle_drop(void) {
    for (unsigned stage = UB_PROF_NATIVE_RX_CYCLE_POST_TO_PUBLISH; stage <= UB_PROF_NATIVE_RX_CYCLE_POST_TO_OWNER;
         stage++)
        atomic_fetch_add_explicit(&prof_stats[stage].dropped, 1, memory_order_relaxed);
}
void ub_prof_rx_cycle_end(ub_prof_token post, ub_prof_token publish) {
    /* One endpoint and one outcome for all three views of this cohort. */
    ub_prof_rx_cycle_end_at(post, publish, ub_prof_clock_sampled());
}
void ub_prof_rx_cycle_end_at(ub_prof_token post, ub_prof_token publish, ub_prof_token owner) {
    if (!post || !publish || !owner || publish < post || owner < publish) {
        ub_prof_rx_cycle_drop();
        return;
    }
    prof_record(UB_PROF_NATIVE_RX_CYCLE_POST_TO_PUBLISH, publish - post);
    prof_record(UB_PROF_NATIVE_RX_CYCLE_PUBLISH_TO_OWNER, owner - publish);
    prof_record(UB_PROF_NATIVE_RX_CYCLE_POST_TO_OWNER, owner - post);
}
