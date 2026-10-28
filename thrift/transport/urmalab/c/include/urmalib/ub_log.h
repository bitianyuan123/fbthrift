/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_LOG_H
#define UB_LOG_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { UB_LOG_OFF = 0,
       UB_LOG_ERROR = 1,
       UB_LOG_WARNING = 2,
       UB_LOG_INFO = 3,
       UB_LOG_DEBUG = 4 };

/* Optional process-owned JSONL sink, configured once from KV_URMA_LOG_*. A fork
 * child cannot use inherited locks or files. No logging failure changes errno. */
int ub_log_enabled(int level);
int ub_log_file_ready(void);
uint64_t ub_log_next_id(void);
void ub_log_event(int level, uint64_t cid, const char *event, const char *format, ...)
    __attribute__((format(printf, 4, 5)));
/* Raw provider diagnostics are private-file only. The caller must explicitly
 * opt into capture; unlike application events they may contain internal data. */
void ub_log_external(int level, const char *source, const char *message);
/* One process-local warning for a fixed capture-configuration reason. */
void ub_log_capture_warning(const char *reason);
void ub_log_get_stats(uint64_t *dropped, uint64_t *errors);

/* Avoid formatting, clocks and argument evaluation when the level is off. */
#define UB_LOG(level, cid, event, ...)                    \
    do {                                                  \
        if (ub_log_enabled(level))                        \
            ub_log_event(level, cid, event, __VA_ARGS__); \
    } while (0)

#ifdef __cplusplus
}
#endif
#endif
