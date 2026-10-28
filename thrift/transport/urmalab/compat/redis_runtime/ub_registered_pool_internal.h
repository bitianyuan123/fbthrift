/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_REGISTERED_POOL_INTERNAL_H
#define UB_REGISTERED_POOL_INTERNAL_H
#include "ub_registered_pool.h"
/* Process-owned database source storage. Only allocations from this API may
 * be passed to free/capacity. DMA spans are opaque leases; callers must retain
 * immutable application ownership until unpin. No remote access is granted. */
typedef struct ub_registered_span {
    const void *data;
    size_t length;
    void *segment, *context, *allocation;
    uint64_t epoch, generation;
    pid_t owner_pid;
} ub_registered_span;

/* Cold backend attachment. The first context is the process source context;
 * other connection contexts remain supported through their copy path.
 * register/unregister run only on the pool worker. healthy must be atomic,
 * nonblocking and remain callable for the lifetime of the process. */
typedef struct ub_registered_backend {
    void *context, *cookie;
    void *(*register_memory)(void *cookie, void *base, size_t bytes);
    int (*unregister_memory)(void *cookie, void *segment);
    int (*healthy)(void *cookie);
} ub_registered_backend;
int ub_registered_pool_bind(const ub_registered_backend *backend);
/* Pin is a try operation. EXDEV/context failure/pressure are copy fallbacks;
 * it never registers memory or waits for refill. A freed allocation remains
 * retained until all pins are released. Public entries reject inherited DMA
 * state after fork, while child free is intentionally a lock-free no-op. */
int ub_registered_pin(const void *data, size_t bytes, void *context, ub_registered_span *span);
int ub_registered_validate(const ub_registered_span *span, void *context);
void ub_registered_unpin(ub_registered_span *span);


#endif
