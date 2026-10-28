/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_POLL_POLICY_H
#define UB_POLL_POLICY_H
#include <stdint.h>

/* Worker-owned observation of validated RX publication intervals, not DMA
 * latency. Start with the configured cap: starting below a serialized round
 * trip can otherwise repeatedly sleep before the next completion and never
 * learn a useful active interval. There is no allocation, clock or syscall in
 * this policy; callers use the timestamp already needed to renew a lease. */
typedef struct ub_poll_policy {
    uint64_t last_rx_ns, gap_ns;
    unsigned samples;
} ub_poll_policy;

static inline unsigned ub_poll_policy_budget(ub_poll_policy *p, unsigned cap_us,
                                             uint64_t now, unsigned received) {
    if (!cap_us) return 0;
    uint64_t cap = (uint64_t)cap_us * 1000;
    if (received) {
        if (!p->last_rx_ns || now <= p->last_rx_ns || now - p->last_rx_ns > cap * 4) {
            p->gap_ns = 0;
            p->samples = 0;
        } else {
            uint64_t gap = now - p->last_rx_ns;
            p->gap_ns = p->samples ? (p->gap_ns * 3 + gap) / 4 : gap;
            if (p->samples < 4) p->samples++;
        }
        p->last_rx_ns = now;
    }
    if (p->samples < 4) return cap_us;
    uint64_t desired = p->gap_ns + p->gap_ns / 2 + 4000;
    if (desired < 8000) desired = 8000;
    if (desired > cap) desired = cap;
    return (unsigned)((desired + 999) / 1000);
}
#endif
