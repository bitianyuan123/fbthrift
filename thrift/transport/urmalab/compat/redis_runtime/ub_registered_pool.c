/* SPDX-License-Identifier: BSD-3-Clause */
#define _GNU_SOURCE
#include "ub_registered_pool_internal.h"
#include "ub_memory.h"
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define POOL_REGIONS 256u
#define POOL_CLASSES 6u
#define MIB (1024u * 1024u)
static const size_t class_bytes[POOL_CLASSES] = {65536, 131072, 262144, 524288, 1048576, 2097152};
enum region_state { REGION_EMPTY,
                    REGION_PREPARING,
                    REGION_READY,
                    REGION_STALE,
                    REGION_RETIRING,
                    REGION_QUARANTINED };
struct pool_region;
struct pool_block {
    struct pool_region *region;
    size_t requested;
    atomic_uint_fast64_t generation;
    atomic_uint pins;
    atomic_int owned;
};
struct pool_region {
    atomic_int state;
    void *base, *segment;
    size_t bytes;
    unsigned class_index, count, free_count, used_blocks, pins;
    uint64_t epoch;
    struct pool_block *blocks;
    unsigned *free_list;
    /* Under pool.lock: READY regions with free blocks, indexed by class. */
    struct pool_region *alloc_next, *alloc_prev;
    unsigned alloc_listed;
};
static struct {
    pthread_mutex_t lock;
    pthread_cond_t cond;
    pthread_once_t once;
    ub_registered_backend backend;
    struct pool_region regions[POOL_REGIONS];
    struct pool_region *allocatable[POOL_CLASSES];
    unsigned available[POOL_CLASSES];
    pthread_t worker;
    atomic_int enabled, owner_pid;
    atomic_uint_fast64_t epoch;
    int config_error, started;
    unsigned requests;
    uint64_t next_generation;
    size_t budget, reserved, page;
    enum ub_memory_policy memory_policy;
} pool = {.lock = PTHREAD_MUTEX_INITIALIZER, .cond = PTHREAD_COND_INITIALIZER, .once = PTHREAD_ONCE_INIT};
static struct {
#define POOL_STAT_ATOMIC(name) atomic_uint_fast64_t name;
    UB_REGISTERED_POOL_STATS_FIELDS(POOL_STAT_ATOMIC)
#undef POOL_STAT_ATOMIC
} stats;
#define ADD(name, value) atomic_fetch_add_explicit(&stats.name, (uint64_t)(value), memory_order_relaxed)
#define SET(name, value) atomic_store_explicit(&stats.name, (value), memory_order_relaxed)
static uint64_t monotonic_ns(void) {
    struct timespec t;
    return clock_gettime(CLOCK_MONOTONIC, &t) ? 0 : (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}
static void elapsed(atomic_uint_fast64_t *total, atomic_uint_fast64_t *maximum, uint64_t start) {
    uint64_t end = monotonic_ns();
    if (!start || end < start) return;
    uint64_t duration = end - start;
    atomic_fetch_add_explicit(total, duration, memory_order_relaxed);
    uint64_t old = atomic_load_explicit(maximum, memory_order_relaxed);
    while (old < duration && !atomic_compare_exchange_weak_explicit(maximum, &old, duration, memory_order_relaxed, memory_order_relaxed)) {
    }
}
static int current_process(void) {
    if (atomic_load_explicit(&pool.owner_pid, memory_order_acquire) != getpid()) {
        errno = ECHILD;
        return 0;
    }
    return 1;
}
static int healthy(void) {
    return pool.backend.context && pool.backend.healthy(pool.backend.cookie);
}
static void add_allocatable_locked(struct pool_region *r) {
    if (r->alloc_listed) return;
    unsigned c = r->class_index;
    r->alloc_prev = NULL;
    r->alloc_next = pool.allocatable[c];
    if (r->alloc_next) r->alloc_next->alloc_prev = r;
    pool.allocatable[c] = r;
    r->alloc_listed = 1;
}
static void remove_allocatable_locked(struct pool_region *r) {
    if (!r->alloc_listed) return;
    if (r->alloc_prev)
        r->alloc_prev->alloc_next = r->alloc_next;
    else
        pool.allocatable[r->class_index] = r->alloc_next;
    if (r->alloc_next) r->alloc_next->alloc_prev = r->alloc_prev;
    r->alloc_prev = r->alloc_next = NULL;
    r->alloc_listed = 0;
}
static void mark_stale_locked(void) {
    uint64_t epoch = atomic_load_explicit(&pool.epoch, memory_order_relaxed);
    int valid = healthy();
    for (unsigned i = 0; i < POOL_REGIONS; i++) {
        struct pool_region *r = &pool.regions[i];
        if (atomic_load_explicit(&r->state, memory_order_relaxed) == REGION_READY &&
            (!valid || r->epoch != epoch)) {
            remove_allocatable_locked(r);
            pool.available[r->class_index] -= r->free_count;
            atomic_store_explicit(&r->state, REGION_STALE, memory_order_release);
            ADD(ready_bytes, -(uint64_t)r->bytes);
            ADD(stale_bytes, r->bytes);
        }
    }
}
static void retire_faulted_regions_locked(void) {
    if (healthy()) return;
    /* A failed context may have no subsequent allocation attempts. Logical
     * frees and final DMA releases must still wake the sleeping worker, while
     * live allocations/pins keep their own regions retained. Provider cleanup
     * remains worker-only and failed unregisters keep the original budget. */
    mark_stale_locked();
    pthread_cond_signal(&pool.cond);
}
static void fork_prepare(void) {
    pthread_mutex_lock(&pool.lock);
}
static void fork_parent(void) {
    /* Do not assume the provider's pinned pages remain identical to all CPU
     * mappings across COW. Existing DMA pins retain their immutable source;
     * all subsequent allocations/pins use freshly registered epoch storage. */
    uint64_t epoch = atomic_fetch_add_explicit(&pool.epoch, 1, memory_order_acq_rel) + 1;
    SET(epoch, epoch);
    ADD(fork_epochs, 1);
    mark_stale_locked();
    pthread_cond_signal(&pool.cond);
    pthread_mutex_unlock(&pool.lock);
}
static void fork_child(void) {
    /* No URMA API, object mutation, or allocator lock in the child. Capacity
     * queries remain read-only; free is a no-op until process exit. The lock
     * remains inherited and deliberately inaccessible through PID guards. */
}
static void configure(void) {
    atomic_store_explicit(&pool.owner_pid, getpid(), memory_order_release);
    atomic_store_explicit(&pool.epoch, 1, memory_order_release);
    SET(epoch, 1);
    const char *value = getenv("KV_URMA_OBJECT_POOL_MIB");
    if (!value || !strcmp(value, "0")) return;
    uint64_t mib = 0;
    if (!*value) {
        pool.config_error = EINVAL;
        return;
    }
    for (const char *p = value; *p; p++) {
        if (*p < '0' || *p > '9' || mib > 4096) {
            pool.config_error = EINVAL;
            return;
        }
        mib = mib * 10 + (unsigned)(*p - '0');
    }
    if (mib < 8 || mib > 4096) {
        pool.config_error = EINVAL;
        return;
    }
    pool.budget = (size_t)mib * MIB;
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) {
        pool.config_error = EINVAL;
        return;
    }
    pool.page = (size_t)page;
    if (ub_memory_policy_parse(getenv("KV_URMA_MEMORY_POLICY"), &pool.memory_policy)) {
        pool.config_error = errno;
        return;
    }
    int code = pthread_atfork(fork_prepare, fork_parent, fork_child);
    if (code) {
        pool.config_error = code;
        return;
    }
    SET(budget_bytes, pool.budget);
    SET(enabled, 1);
    atomic_store_explicit(&pool.enabled, 1, memory_order_release);
}
int ub_registered_pool_enabled(void) {
    pthread_once(&pool.once, configure);
    return atomic_load_explicit(&pool.enabled, memory_order_acquire);
}
static void request_locked(unsigned c) {
    unsigned bit = 1u << c;
    if (!(pool.requests & bit)) {
        pool.requests |= bit;
        ADD(expansion_requests, 1);
        pthread_cond_signal(&pool.cond);
    }
}
static void release_region(struct pool_region *r, int was_stale) {
    /* Worker only, no live object or pin can reference this region. A failed
     * unregister retains both the mapping and segment forever; budget is not
     * returned and the address cannot be reused behind a stale registration. */
    int failed = r->segment && pool.backend.unregister_memory(pool.backend.cookie, r->segment);
    if (!failed && r->base) failed = munmap(r->base, r->bytes);
    pthread_mutex_lock(&pool.lock);
    if (failed) {
        ADD(unregister_errors, 1);
        ADD(quarantined_bytes, r->bytes);
        atomic_store_explicit(&r->state, REGION_QUARANTINED, memory_order_release);
    } else {
        pool.reserved -= r->bytes;
        ADD(reserved_bytes, -(uint64_t)r->bytes);
        free(r->blocks);
        free(r->free_list);
        r->base = r->segment = NULL;
        r->blocks = NULL;
        r->free_list = NULL;
        atomic_store_explicit(&r->state, REGION_EMPTY, memory_order_release);
    }
    if (was_stale) ADD(stale_bytes, -(uint64_t)r->bytes);
    pthread_mutex_unlock(&pool.lock);
}
static void prepare_region(struct pool_region *r) {
    /* No application callback runs here. Pages are faulted and registered
     * before the READY publication. Metadata is ordinary, unregistered heap. */
    uint64_t prepare_start = monotonic_ns();
    ub_memory_observation observation;
    void *memory = ub_memory_map(r->bytes, 0, pool.memory_policy, &observation);
#define POOL_MEMORY_POLICY(name) SET(memory_##name, observation.name);
    UB_MEMORY_POLICY_FIELDS(POOL_MEMORY_POLICY, )
#undef POOL_MEMORY_POLICY
#define POOL_MEMORY_COUNTER(name) ADD(memory_##name, observation.name);
    UB_MEMORY_COUNTER_FIELDS(POOL_MEMORY_COUNTER, )
#undef POOL_MEMORY_COUNTER
    struct pool_block *blocks = calloc(r->count, sizeof(*blocks));
    unsigned *free_list = calloc(r->count, sizeof(*free_list));
    void *segment = NULL;
    if (memory != MAP_FAILED && blocks && free_list) {
        volatile unsigned char *pages = memory;
        for (size_t i = 0; i < r->bytes; i += pool.page) pages[i] = 0;
        for (unsigned i = 0; i < r->count; i++) {
            blocks[i].region = r;
            free_list[i] = r->count - 1 - i;
        }
        if (healthy()) {
            ADD(register_attempts, 1);
            uint64_t register_start = monotonic_ns();
            segment = pool.backend.register_memory(pool.backend.cookie, memory, r->bytes);
            elapsed(&stats.register_total_ns, &stats.register_max_ns, register_start);
            if (segment)
                ADD(register_successes, 1);
            else
                ADD(register_errors, 1);
        }
    } else {
        ADD(register_errors, 1);
    }
    elapsed(&stats.prepare_total_ns, &stats.prepare_max_ns, prepare_start);
    pthread_mutex_lock(&pool.lock);
    r->base = memory == MAP_FAILED ? NULL : memory;
    r->segment = segment;
    r->blocks = blocks;
    r->free_list = free_list;
    int publish = segment && r->epoch == atomic_load_explicit(&pool.epoch, memory_order_relaxed) && healthy();
    if (publish) {
        r->free_count = r->count;
        pool.available[r->class_index] += r->free_count;
        add_allocatable_locked(r);
        ADD(ready_bytes, r->bytes);
        atomic_store_explicit(&r->state, REGION_READY, memory_order_release);
    } else {
        atomic_store_explicit(&r->state, REGION_RETIRING, memory_order_release);
    }
    pthread_mutex_unlock(&pool.lock);
    if (!publish) release_region(r, 0);
}
static void *refill_worker(void *unused) {
    (void)unused;
    pthread_setname_np(pthread_self(), "kv_urma_pool");
    for (;;) {
        pthread_mutex_lock(&pool.lock);
        struct pool_region *retire = NULL, *empty = NULL;
        mark_stale_locked();
        for (unsigned i = 0; i < POOL_REGIONS; i++) {
            struct pool_region *r = &pool.regions[i];
            int state = atomic_load_explicit(&r->state, memory_order_relaxed);
            if (state == REGION_STALE && !r->used_blocks && !r->pins) {
                retire = r;
                break;
            }
            if (state == REGION_EMPTY && !empty) empty = r;
        }
        if (retire) {
            atomic_store_explicit(&retire->state, REGION_RETIRING, memory_order_release);
            pthread_mutex_unlock(&pool.lock);
            release_region(retire, 1);
            continue;
        }
        unsigned c = 0;
        while (c < POOL_CLASSES && !(pool.requests & (1u << c))) c++;
        if (c == POOL_CLASSES) {
            pthread_cond_wait(&pool.cond, &pool.lock);
            pthread_mutex_unlock(&pool.lock);
            continue;
        }
        pool.requests &= ~(1u << c);
        size_t bytes = 2u * MIB;
        if (pool.budget / 64 > bytes) bytes = pool.budget / 64;
        bytes = (bytes + class_bytes[c] - 1) / class_bytes[c] * class_bytes[c];
        if (!empty || !healthy() || pool.available[c] > 2 || bytes > pool.budget - pool.reserved) {
            pthread_mutex_unlock(&pool.lock);
            continue;
        }
        empty->bytes = bytes;
        empty->class_index = c;
        empty->count = (unsigned)(bytes / class_bytes[c]);
        empty->free_count = empty->used_blocks = empty->pins = 0;
        empty->epoch = atomic_load_explicit(&pool.epoch, memory_order_relaxed);
        pool.reserved += bytes;
        ADD(reserved_bytes, bytes);
        atomic_store_explicit(&empty->state, REGION_PREPARING, memory_order_release);
        pthread_mutex_unlock(&pool.lock);
        prepare_region(empty);
    }
    return NULL;
}
int ub_registered_pool_bind(const ub_registered_backend *backend) {
    ub_registered_pool_enabled();
    if (pool.config_error) {
        errno = pool.config_error;
        return -1;
    }
    if (!atomic_load_explicit(&pool.enabled, memory_order_acquire)) return 0;
    if (!current_process()) return -1;
    if (!backend || !backend->context || !backend->register_memory || !backend->unregister_memory || !backend->healthy) {
        errno = EINVAL;
        return -1;
    }
    pthread_mutex_lock(&pool.lock);
    if (pool.backend.context) {
        pthread_mutex_unlock(&pool.lock);
        return 0;
    }
    pool.backend = *backend;
    pthread_attr_t attr;
    int code = pthread_attr_init(&attr);
    if (!code) {
        code = pthread_attr_setstacksize(&attr, 256u * 1024u);
        if (!code) code = pthread_create(&pool.worker, &attr, refill_worker, NULL);
        pthread_attr_destroy(&attr);
    }
    if (code) {
        memset(&pool.backend, 0, sizeof(pool.backend));
        pthread_mutex_unlock(&pool.lock);
        errno = code;
        return -1;
    }
    pool.started = 1;
    pthread_detach(pool.worker);
    request_locked(0);
    request_locked(1);
    pthread_mutex_unlock(&pool.lock);
    return 0;
}
static struct pool_block *lookup(const void *address, int exact, size_t *offset) {
    uintptr_t p = (uintptr_t)address;
    for (unsigned i = 0; i < POOL_REGIONS; i++) {
        struct pool_region *r = &pool.regions[i];
        int state = atomic_load_explicit(&r->state, memory_order_acquire);
        if (state != REGION_READY && state != REGION_STALE) continue;
        uintptr_t begin = (uintptr_t)r->base;
        if (p < begin || p - begin >= r->bytes) continue;
        size_t relative = p - begin;
        size_t within = relative % class_bytes[r->class_index];
        if (exact && within) return NULL;
        if (offset) *offset = within;
        return &r->blocks[relative / class_bytes[r->class_index]];
    }
    return NULL;
}
void *ub_registered_alloc(size_t bytes, size_t *capacity) {
    if (capacity) *capacity = 0;
    if (!atomic_load_explicit(&pool.enabled, memory_order_acquire)) return NULL;
    if (!current_process()) return NULL;
    unsigned c = 0;
    while (c < POOL_CLASSES && bytes > class_bytes[c]) c++;
    if (!bytes || c == POOL_CLASSES) {
        ADD(alloc_misses, 1);
        errno = ENOSPC;
        return NULL;
    }
    if (pthread_mutex_trylock(&pool.lock)) {
        ADD(alloc_contended, 1);
        ADD(alloc_misses, 1);
        errno = EAGAIN;
        return NULL;
    }
    /* Fork advances the epoch and removes old READY regions under this same
     * mutex before the parent resumes. Ordinary healthy allocation therefore
     * needs no full registry rescan. Context failure takes the invalidation
     * slow path; mapping/prefault/register remain worker-only. */
    int valid = pool.started && healthy();
    if (!valid) {
        mark_stale_locked();
        if (pool.started) pthread_cond_signal(&pool.cond);
    }
    void *result = NULL;
    if (valid && pool.next_generation != UINT64_MAX) {
        struct pool_region *r = pool.allocatable[c];
        if (r) {
            unsigned index = r->free_list[--r->free_count];
            pool.available[c]--;
            if (!r->free_count) remove_allocatable_locked(r);
            struct pool_block *b = &r->blocks[index];
            b->requested = bytes;
            atomic_store_explicit(&b->generation, ++pool.next_generation, memory_order_release);
            atomic_store_explicit(&b->owned, 1, memory_order_release);
            r->used_blocks++;
            result = (char *)r->base + index * class_bytes[c];
            if (capacity) *capacity = class_bytes[c];
            ADD(live_allocations, 1);
            ADD(live_bytes, bytes);
            ADD(alloc_hits, 1);
        }
        if (pool.available[c] <= 2) request_locked(c);
    }
    if (!result) {
        ADD(alloc_misses, 1);
        errno = EAGAIN;
    }
    pthread_mutex_unlock(&pool.lock);
    return result;
}
static void return_block(struct pool_block *b) {
    struct pool_region *r = b->region;
    r->free_list[r->free_count++] = (unsigned)(b - r->blocks);
    r->used_blocks--;
    int state = atomic_load_explicit(&r->state, memory_order_relaxed);
    if (state == REGION_READY) {
        pool.available[r->class_index]++;
        add_allocatable_locked(r);
    } else if (state == REGION_STALE) {
        pthread_cond_signal(&pool.cond);
    }
}
void ub_registered_free(void *base) {
    if (!base || !atomic_load_explicit(&pool.enabled, memory_order_acquire)) return;
    if (!current_process()) return;
    pthread_mutex_lock(&pool.lock);
    struct pool_block *b = lookup(base, 1, NULL);
    if (!b || !atomic_load_explicit(&b->owned, memory_order_relaxed)) {
        errno = EINVAL;
        pthread_mutex_unlock(&pool.lock);
        return;
    }
    retire_faulted_regions_locked();
    atomic_store_explicit(&b->owned, 0, memory_order_release);
    ADD(live_allocations, -(uint64_t)1);
    ADD(live_bytes, -(uint64_t)b->requested);
    ADD(frees, 1);
    if (!atomic_load_explicit(&b->pins, memory_order_relaxed)) return_block(b);
    pthread_mutex_unlock(&pool.lock);
}
size_t ub_registered_capacity(const void *base) {
    /* The caller owns a live allocation. Parent lookup still needs the lock:
     * unrelated regions may be retired/reused while scanning the registry.
     * The fork child has no pool worker; its prepare-locked private snapshot
     * is immutable and must never acquire the inherited mutex. */
    if (!base || !atomic_load_explicit(&pool.enabled, memory_order_acquire)) return 0;
    int parent = atomic_load_explicit(&pool.owner_pid, memory_order_acquire) == getpid();
    if (parent) pthread_mutex_lock(&pool.lock);
    struct pool_block *b = lookup(base, 1, NULL);
    size_t capacity = b && atomic_load_explicit(&b->owned, memory_order_relaxed) ? class_bytes[b->region->class_index] : 0;
    if (parent) pthread_mutex_unlock(&pool.lock);
    return capacity;
}
int ub_registered_pin(const void *data, size_t bytes, void *context, ub_registered_span *span) {
    if (span) memset(span, 0, sizeof(*span));
    if (!span || !bytes || !atomic_load_explicit(&pool.enabled, memory_order_acquire)) {
        errno = EINVAL;
        return -1;
    }
    if (!current_process()) return -1;
    if (pthread_mutex_trylock(&pool.lock)) {
        ADD(pin_contended, 1);
        ADD(pin_misses, 1);
        errno = EAGAIN;
        return -1;
    }
    int code = EINVAL;
    size_t offset = 0;
    struct pool_block *b = lookup(data, 0, &offset);
    if (context != pool.backend.context) {
        ADD(context_misses, 1);
        code = EXDEV;
    } else if (!healthy()) {
        ADD(context_faults, 1);
        retire_faulted_regions_locked();
        code = ENODEV;
    } else if (b && b->region->epoch != atomic_load_explicit(&pool.epoch, memory_order_relaxed)) {
        ADD(epoch_misses, 1);
        code = ESTALE;
    } else if (b && atomic_load_explicit(&b->owned, memory_order_relaxed) && offset <= class_bytes[b->region->class_index] &&
               bytes <= class_bytes[b->region->class_index] - offset && b->region->epoch == atomic_load_explicit(&pool.epoch, memory_order_relaxed) &&
               atomic_load_explicit(&b->region->state, memory_order_relaxed) == REGION_READY &&
               atomic_load_explicit(&b->pins, memory_order_relaxed) != UINT32_MAX && b->region->pins != UINT32_MAX) {
        atomic_fetch_add_explicit(&b->pins, 1, memory_order_release);
        b->region->pins++;
        *span = (ub_registered_span){.data = data, .length = bytes, .segment = b->region->segment, .context = context, .allocation = b, .epoch = b->region->epoch, .generation = atomic_load_explicit(&b->generation, memory_order_relaxed), .owner_pid = atomic_load_explicit(&pool.owner_pid, memory_order_relaxed)};
        ADD(dma_pins, 1);
        ADD(pin_hits, 1);
        pthread_mutex_unlock(&pool.lock);
        return 0;
    }
    if (code == EINVAL) ADD(invalid_ranges, 1);
    ADD(pin_misses, 1);
    pthread_mutex_unlock(&pool.lock);
    errno = code;
    return -1;
}
int ub_registered_validate(const ub_registered_span *span, void *context) {
    if (!current_process()) return -1;
    if (!span || span->owner_pid != atomic_load_explicit(&pool.owner_pid, memory_order_relaxed) ||
        !span->allocation || !span->data || !span->length) {
        errno = EINVAL;
        return -1;
    }
    if (context != pool.backend.context || span->context != context) {
        errno = EXDEV;
        return -1;
    }
    struct pool_block *b = span->allocation;
    if (!healthy() || span->epoch != atomic_load_explicit(&pool.epoch, memory_order_acquire) ||
        atomic_load_explicit(&b->region->state, memory_order_acquire) != REGION_READY ||
        b->region->segment != span->segment || b->region->epoch != span->epoch ||
        atomic_load_explicit(&b->generation, memory_order_acquire) != span->generation ||
        !atomic_load_explicit(&b->pins, memory_order_acquire)) {
        errno = ESTALE;
        return -1;
    }
    uintptr_t start = (uintptr_t)b->region->base + (size_t)(b - b->region->blocks) * class_bytes[b->region->class_index];
    uintptr_t address = (uintptr_t)span->data;
    if (address < start || address - start > class_bytes[b->region->class_index] ||
        span->length > class_bytes[b->region->class_index] - (address - start)) {
        errno = EINVAL;
        return -1;
    }
    return 0;
}
void ub_registered_unpin(ub_registered_span *span) {
    if (!span || !span->allocation || !current_process()) return;
    pthread_mutex_lock(&pool.lock);
    struct pool_block *b = span->allocation;
    if (span->owner_pid != atomic_load_explicit(&pool.owner_pid, memory_order_relaxed) ||
        atomic_load_explicit(&b->generation, memory_order_relaxed) != span->generation ||
        !atomic_load_explicit(&b->pins, memory_order_relaxed)) {
        errno = EINVAL;
        pthread_mutex_unlock(&pool.lock);
        return;
    }
    retire_faulted_regions_locked();
    atomic_fetch_sub_explicit(&b->pins, 1, memory_order_release);
    b->region->pins--;
    ADD(dma_pins, -(uint64_t)1);
    if (!atomic_load_explicit(&b->pins, memory_order_relaxed) && !atomic_load_explicit(&b->owned, memory_order_relaxed))
        return_block(b);
    memset(span, 0, sizeof(*span));
    pthread_mutex_unlock(&pool.lock);
}
void ub_registered_pool_get_stats(ub_registered_pool_stats *out) {
    if (!out) return;
#define POOL_GET(name) out->name = atomic_load_explicit(&stats.name, memory_order_relaxed);
    UB_REGISTERED_POOL_STATS_FIELDS(POOL_GET)
#undef POOL_GET
}
