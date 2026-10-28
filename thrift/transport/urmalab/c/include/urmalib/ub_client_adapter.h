/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_CLIENT_ADAPTER_H
#define UB_CLIENT_ADAPTER_H
#include "ub_client.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Advanced adapter transaction helpers, not an ownership bypass.
 * Obtain a fresh PID at every public entry and immediately after EVERY user
 * callback. A checked PID may be passed only through synchronous internal code
 * that cannot call application code; never retain it between API invocations.
 * Fresh checks must precede borrowed/DONTFORK mapping access in a fork child.
 * Ordinary public peek/consume retain independent fresh ownership checks. */
pid_t ub_client_check_owner(const ub_client *);
ssize_t ub_client_read_some_deferred_checked_pid(ub_client *, pid_t, void *,
                                                 size_t);
int ub_client_rx_peek_checked_pid(ub_client *, pid_t, ub_rx_span *);
ssize_t ub_client_rx_consume_checked_pid(ub_client *, pid_t, const ub_rx_span *,
                                         size_t);
ssize_t ub_client_rx_read_prefix_checked_pid(ub_client *, pid_t,
                                             const ub_rx_span *, size_t prefix,
                                             void *data, size_t body);
#ifdef __cplusplus
}
#endif
#endif
