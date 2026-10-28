/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_PROF_JSON_H
#define UB_PROF_JSON_H
#include "ub_prof.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Cold diagnostic serialization only. The callback owns its output; no
 * allocation, reset or mutation of the measured runtime occurs here. */
typedef void (*ub_prof_emit_fn)(void *, const char *, size_t);
static inline void ub_prof_emit_text(ub_prof_emit_fn emit, void *opaque, const char *text) {
    emit(opaque, text, strlen(text));
}
static inline void ub_prof_emit_u64(ub_prof_emit_fn emit, void *opaque, uint64_t value) {
    char text[32];
    int length = snprintf(text, sizeof(text), "%" PRIu64, value);
    emit(opaque, text, (size_t)length);
}
static inline void ub_prof_emit_delta(ub_prof_emit_fn emit, void *opaque, uint64_t before, uint64_t after) {
    if (after < before || (before && after == UINT64_MAX))
        ub_prof_emit_text(emit, opaque, "null");
    else
        ub_prof_emit_u64(emit, opaque, after - before);
}
/* before==NULL emits a lifetime snapshot. Maxima are always lifetime maxima;
 * neither a delta nor a subtraction of two maxima measures an interval max.
 * Individual atomic fields can be skewed; readers must check histogram counts. */
static inline void ub_prof_emit_json(ub_prof_emit_fn emit, void *opaque, const ub_prof_snapshot *before, const ub_prof_snapshot *after) {
    ub_prof_emit_text(emit, opaque, "{\"schema\":\"urma-app-prof-v1\",\"scope\":\"");
    ub_prof_emit_text(emit, opaque, before ? "window_delta" : "process_lifetime");
    ub_prof_emit_text(emit, opaque, "\",\"measurement\":\"monotonic_wall_ns_overlapping_stages\",\"initialized\":");
    ub_prof_emit_text(emit, opaque, after->initialized ? "true" : "false");
    ub_prof_emit_text(emit, opaque, ",\"sample_every\":");
    ub_prof_emit_u64(emit, opaque, after->sample_every);
    ub_prof_emit_text(emit, opaque, ",\"sample_mode\":\"");
    ub_prof_emit_text(emit, opaque, after->sample_mode == 1 ? "stratified" : "stride");
    ub_prof_emit_text(emit, opaque, "\"");
    ub_prof_emit_text(emit, opaque, ",\"boundary_version\":2,\"server_client_scope\":\"tcp_and_urma_process_clients_including_diagnostics\",\"stages\":{");
    if (after->initialized && after->sample_every) {
        for (unsigned i = 0; i < UB_PROF_STAGE_COUNT; i++) {
#ifdef __cplusplus
            const ub_prof_stage_stats zero = {};
#else
            const ub_prof_stage_stats zero = {0};
#endif
            const ub_prof_stage_stats *a = &after->stages[i];
            const ub_prof_stage_stats *b = before ? &before->stages[i] : &zero;
            if (i) ub_prof_emit_text(emit, opaque, ",");
            ub_prof_emit_text(emit, opaque, "\"");
            ub_prof_emit_text(emit, opaque, ub_prof_stage_name((ub_prof_stage)i));
            ub_prof_emit_text(emit, opaque, "\":{");
#define UB_PROF_JSON_DELTA(field)                         \
    ub_prof_emit_text(emit, opaque, "\"" #field "\":");   \
    ub_prof_emit_delta(emit, opaque, b->field, a->field); \
    ub_prof_emit_text(emit, opaque, ",");
            UB_PROF_JSON_DELTA(attempts)
            UB_PROF_JSON_DELTA(count)
            UB_PROF_JSON_DELTA(sum_ns)
            UB_PROF_JSON_DELTA(cancelled)
            UB_PROF_JSON_DELTA(dropped)
            if (i == UB_PROF_SERVER_QUERYBUF_MOVE || i == UB_PROF_SERVER_ARGV_COPY) {
                UB_PROF_JSON_DELTA(sampled_bytes)
            }
#undef UB_PROF_JSON_DELTA
            ub_prof_emit_text(emit, opaque, "\"lifetime_max_ns\":");
            ub_prof_emit_u64(emit, opaque, a->max_ns);
            ub_prof_emit_text(emit, opaque, ",\"hist\":[");
            for (unsigned j = 0; j < UB_PROF_BUCKETS; j++) {
                if (j) ub_prof_emit_text(emit, opaque, ",");
                ub_prof_emit_delta(emit, opaque, b->hist[j], a->hist[j]);
            }
            ub_prof_emit_text(emit, opaque, "]}");
        }
    }
    ub_prof_emit_text(emit, opaque, "}}");
}
#ifdef __cplusplus
}
#endif
#endif
