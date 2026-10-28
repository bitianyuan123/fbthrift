/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_REGISTERED_POOL_H
#define UB_REGISTERED_POOL_H
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include "ub_memory_stats.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Process-owned registered application storage. Allocation is a bounded try:
 * it never registers memory synchronously; failure leaves fallback policy to
 * the application. Native registration stays private to the runtime. */
int ub_registered_pool_enabled(void);
void *ub_registered_alloc(size_t bytes, size_t *capacity);
void ub_registered_free(void *base);
size_t ub_registered_capacity(const void *base);
#define UB_REGISTERED_POOL_STATS_FIELDS(X) \
    X(enabled) \
    X(budget_bytes) \
    X(reserved_bytes) \
    X(ready_bytes) \
    X(live_allocations) \
    X(live_bytes) \
    X(dma_pins) \
    X(alloc_hits) \
    X(alloc_misses) \
    X(alloc_contended) \
    X(frees) \
    X(pin_hits) \
    X(pin_misses) \
    X(pin_contended) \
    X(context_misses) \
    X(context_faults) \
    X(epoch_misses) \
    X(invalid_ranges) \
    X(expansion_requests) \
    X(register_attempts) \
    X(register_successes) \
    X(register_errors) \
    X(register_total_ns) \
    X(register_max_ns) \
    X(prepare_total_ns) \
    X(prepare_max_ns) \
    X(unregister_errors) \
    X(quarantined_bytes) \
    X(fork_epochs) \
    X(stale_bytes) \
    X(epoch) \
    UB_MEMORY_STATS_FIELDS(X, memory_)
typedef struct ub_registered_pool_stats {
#define UB_REGISTERED_POOL_STAT(name) uint64_t name;
    UB_REGISTERED_POOL_STATS_FIELDS(UB_REGISTERED_POOL_STAT)
#undef UB_REGISTERED_POOL_STAT
} ub_registered_pool_stats;
void ub_registered_pool_get_stats(ub_registered_pool_stats *out);
#ifdef __cplusplus
}
#endif
#endif
