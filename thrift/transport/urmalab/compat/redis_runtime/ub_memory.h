/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_MEMORY_H
#define UB_MEMORY_H
#include "ub_memory_stats.h"
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

enum ub_memory_policy { UB_MEMORY_DEFAULT,
                        UB_MEMORY_HUGE,
                        UB_MEMORY_BASE };
#define UB_MEMORY_HUGE_ALIGNMENT ((size_t)2 * 1024 * 1024)
typedef struct ub_memory_observation {
#define UB_MEMORY_MEMBER(name) uint64_t name;
    UB_MEMORY_STATS_FIELDS(UB_MEMORY_MEMBER, )
#undef UB_MEMORY_MEMBER
} ub_memory_observation;

static inline int ub_memory_policy_parse(const char *text, enum ub_memory_policy *policy) {
    if (!text || !strcmp(text, "default"))
        *policy = UB_MEMORY_DEFAULT;
    else if (!strcmp(text, "huge"))
        *policy = UB_MEMORY_HUGE;
    else if (!strcmp(text, "base"))
        *policy = UB_MEMORY_BASE;
    else {
        errno = EINVAL;
        return -1;
    }
    return 0;
}
static inline size_t ub_memory_page_size(void) {
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0 || ((unsigned long)page & ((unsigned long)page - 1))) {
        errno = EINVAL;
        return 0;
    }
    return (size_t)page;
}
static inline void ub_memory_base_advice(void *base, size_t bytes, ub_memory_observation *o) {
    o->base_advice_calls++;
#ifdef MADV_NOHUGEPAGE
    if (!madvise(base, bytes, MADV_NOHUGEPAGE)) {
        o->base_advice_ok++;
        return;
    }
#else
    (void)base;
    (void)bytes;
#endif
    /* Unsupported advice must not make an otherwise usable mapping fatal.
     * The observation keeps this fallback distinct from confirmed base advice. */
    o->base_advice_errors++;
}
/* Initialization/refill workers only. Keep the final mapping's original
 * base-page-rounded size: alignment does not enlarge registration, admission,
 * cache or quarantine accounting. Overmapping reserves virtual address space
 * only; trim before faulting any pages. No fixed-address replacement is used.
 * DONTFORK is a separate mandatory safety property for connection DMA arenas;
 * object-source pools deliberately inherit COW mappings and invalidate epochs. */
static inline void *ub_memory_map(size_t bytes, int dontfork, enum ub_memory_policy policy, ub_memory_observation *o) {
    memset(o, 0, sizeof(*o));
    o->map_attempts = 1;
    if (policy < UB_MEMORY_DEFAULT || policy > UB_MEMORY_BASE) {
        errno = EINVAL;
        goto error;
    }
    o->policy = policy;
    size_t page = ub_memory_page_size();
    o->base_page_bytes = page;
    if (!page || !bytes || bytes > SIZE_MAX - (page - 1)) {
        errno = EINVAL;
        goto error;
    }
    size_t length = (bytes + page - 1) & ~(page - 1);
    size_t alignment = policy == UB_MEMORY_HUGE && page < UB_MEMORY_HUGE_ALIGNMENT
                           ? UB_MEMORY_HUGE_ALIGNMENT
                           : page;
    o->requested_alignment_bytes = alignment;
    void *base = MAP_FAILED;
    if (policy == UB_MEMORY_HUGE) {
        /* A failed overmap may still permit the smaller ordinary mapping. */
        if (length <= SIZE_MAX - alignment) {
            size_t reserved = length + alignment;
            void *raw = mmap(NULL, reserved, PROT_READ | PROT_WRITE,
                             MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (raw != MAP_FAILED) {
                uintptr_t start = (uintptr_t)raw;
                size_t prefix = (alignment - (start & (alignment - 1))) & (alignment - 1);
                size_t suffix = reserved - prefix - length;
                if (prefix && munmap(raw, prefix)) {
                    int code = errno;
                    (void)munmap(raw, reserved);
                    errno = code;
                    goto error;
                }
                base = (void *)(start + prefix);
                if (suffix && munmap((char *)base + length, suffix)) {
                    int code = errno;
                    (void)munmap(base, length + suffix);
                    errno = code;
                    goto error;
                }
                o->aligned_maps++;
            }
        }
        if (base == MAP_FAILED)
            o->alignment_fallbacks++;
    }
    if (base == MAP_FAILED)
        base = mmap(NULL, length, PROT_READ | PROT_WRITE,
                    MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base == MAP_FAILED)
        goto error;
    if (dontfork && madvise(base, length, MADV_DONTFORK)) {
        int code = errno;
        (void)munmap(base, length);
        errno = code;
        goto error;
    }
    if (policy == UB_MEMORY_HUGE && !o->alignment_fallbacks) {
        o->huge_advice_calls++;
#ifdef MADV_HUGEPAGE
        if (!madvise(base, length, MADV_HUGEPAGE))
            o->huge_advice_ok++;
        else
#endif
        {
            o->huge_advice_errors++;
            ub_memory_base_advice(base, length, o);
        }
    } else if (policy == UB_MEMORY_BASE || o->alignment_fallbacks) {
        ub_memory_base_advice(base, length, o);
    }
    o->mapped_bytes = length;
    return base;
error:
    o->map_errors++;
    return MAP_FAILED;
}
#endif
