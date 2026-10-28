/* SPDX-License-Identifier: BSD-3-Clause
 * Copyright (c) 2026 Contributors. */
#include "urmalib/identity.h"
#include "ub_provider.h"
#include "ub_prof.h"
#include "urmalib_build.h"
#include <errno.h>

#ifdef UB_TRANSPORT_MOCK
#define UL_KIND URMALIB_PROVIDER_MOCK
#define UL_PROVIDER "mock"
#else
#define UL_KIND URMALIB_PROVIDER_NATIVE
#define UL_PROVIDER "native"
#endif
static const urmalib_identity identity = {
    sizeof(urmalib_identity), URMALIB_ABI_VERSION, UL_KIND, 0,
    URMALIB_CAP_COMPAT_WIRE | URMALIB_CAP_REGISTERED_SOURCE |
    URMALIB_CAP_REGISTERED_TARGET | URMALIB_CAP_EVENT_SOURCES |
    URMALIB_CAP_BACKGROUND_POOL | URMALIB_CAP_ASYNC_INIT_RETIRE,
    URMALIB_VERSION, UL_PROVIDER, "redis-stream-v1-v6", URMALIB_SOURCE_SHA256
};
const urmalib_identity *urmalib_get_identity(void) { return &identity; }
int urmalib_check_abi(uint32_t abi, size_t config_size, size_t stats_size) {
    if (abi != URMALIB_ABI_VERSION || config_size != sizeof(ub_config) ||
        stats_size != sizeof(ub_stats)) { errno = EPROTO; return -1; }
    return 0;
}
int urmalib_require_provider(enum urmalib_provider_kind provider) {
    if (provider != URMALIB_PROVIDER_NATIVE && provider != URMALIB_PROVIDER_MOCK) {
        errno = EINVAL; return -1;
    }
    if (provider != UL_KIND) { errno = EPROTONOSUPPORT; return -1; }
    return 0;
}
const char *ub_stream_rx_cq_mode(void) { return ub_provider_rx_cq_mode(); }
const char *ub_stream_wr_place_order(void) { return ub_provider_wr_place_order(); }
unsigned ub_stream_rx_replace(void) { return ub_provider_rx_replace(); }
unsigned ub_stream_rx_worker_adaptive(void) { return ub_provider_rx_worker_adaptive(); }
unsigned ub_stream_rx_worker_spin_us(void) { return ub_provider_rx_worker_spin_us(); }
unsigned ub_stream_write_notify_prepost(void) { return ub_provider_write_notify_prepost(); }
uint32_t ub_prof_sample_period(void) {
    return atomic_load_explicit(&ub_prof_sample_every, memory_order_relaxed);
}
