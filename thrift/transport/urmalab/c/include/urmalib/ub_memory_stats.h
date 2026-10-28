/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_MEMORY_STATS_H
#define UB_MEMORY_STATS_H


#ifdef __cplusplus
extern "C" {
#endif
/* Cold mapping observations, not physical page-size or residency claims.
 * policy: 0=default, 1=huge, 2=base, set during cold configuration/mapping.
 * Base-page/alignment fields describe the last mapping attempt; the remaining
 * fields are process-lifetime totals. Zero map_attempts means no mapping evidence.
 * mapped_bytes includes successful mappings before registration, including
 * ones later retired or quarantined. No field is a live-memory gauge.
 * MADV_HUGEPAGE success is only advice; /proc/<pid>/smaps supplies actual THP
 * evidence. A 2MiB-aligned address does not imply a 2MiB physical page. */
#define UB_MEMORY_POLICY_FIELDS(X, prefix) \
    X(prefix##policy)                      \
    X(prefix##base_page_bytes)             \
    X(prefix##requested_alignment_bytes)
#define UB_MEMORY_COUNTER_FIELDS(X, prefix) \
    X(prefix##map_attempts)                 \
    X(prefix##map_errors)                   \
    X(prefix##mapped_bytes)                 \
    X(prefix##aligned_maps)                 \
    X(prefix##alignment_fallbacks)          \
    X(prefix##huge_advice_calls)            \
    X(prefix##huge_advice_ok)               \
    X(prefix##huge_advice_errors)           \
    X(prefix##base_advice_calls)            \
    X(prefix##base_advice_ok)               \
    X(prefix##base_advice_errors)
#define UB_MEMORY_STATS_FIELDS(X, prefix) \
    UB_MEMORY_POLICY_FIELDS(X, prefix)    \
    UB_MEMORY_COUNTER_FIELDS(X, prefix)

#ifdef __cplusplus
}
#endif
#endif
