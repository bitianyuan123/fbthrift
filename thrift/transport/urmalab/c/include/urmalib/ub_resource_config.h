/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_RESOURCE_CONFIG_H
#define UB_RESOURCE_CONFIG_H
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif
#define UB_TX_POOL_MAX 16u
#define UB_TX_POOL_MAX_CHUNK_BYTES (2u * 1024u * 1024u)
/* Software admission/fairness budget, not the device WRITE capability.
 * Every configured frame still has to fit max_write_size including headers. */
#define UB_WRITE_MAX_PAYLOAD (2u * 1024u * 1024u)
#define UB_RX_THREAD_RESERVATION_BYTES (640u * 1024u)
typedef struct ub_resource_config {
    unsigned rx_cq_thread, rx_worker_spin_us, rx_worker_adaptive, rx_replace, tx_pool_chunks, tx_pool_chunk_bytes;
    unsigned write_post_bytes; /* Local WRITE frame ceiling; 0 retains negotiated capacity. */
    unsigned data_mode, write_payload_bytes, write_notify_prepost; /* 1 SEND, 2 WRITE; process cold policy. */
} ub_resource_config;
static inline int ub_resource_uint(const char *name, unsigned fallback,
                                   unsigned minimum, unsigned maximum,
                                   unsigned *out, char *error, size_t n) {
    const char *text = getenv(name);
    unsigned value = fallback;
    if (text) {
        value = 0;
        if (!*text)
            goto invalid;
        for (const char *p = text; *p; p++) {
            if (*p < '0' || *p > '9' || value > maximum / 10)
                goto invalid;
            value = value * 10 + (unsigned)(*p - '0');
            if (value > maximum)
                goto invalid;
        }
    }
    if (value < minimum)
        goto invalid;
    *out = value;
    return 0;
invalid:
    if (n)
        snprintf(error, n, "%s must be an integer from %u to %u", name, minimum,
                 maximum);
    errno = EINVAL;
    return -1;
}
/* Pure cold-path parsing shared by admission and native initialization. */
static inline int ub_resource_config_read(ub_resource_config *out, char *error,
                                          size_t n) {
#ifdef __cplusplus
    ub_resource_config c = {};
#else
    ub_resource_config c = {0};
#endif
    const char *data_mode = getenv("KV_URMA_DATA_MODE");
    c.data_mode = 1;
    if (data_mode && strcmp(data_mode, "send")) {
        if (strcmp(data_mode, "write")) {
            if (n)
                snprintf(error, n, "KV_URMA_DATA_MODE must be send or write");
            errno = EINVAL;
            return -1;
        }
        c.data_mode = 2;
    }
    if (ub_resource_uint("KV_URMA_WRITE_PAYLOAD_BYTES", 65536, 4096, UB_WRITE_MAX_PAYLOAD, &c.write_payload_bytes,
                         error, n))
        return -1;
    if (ub_resource_uint("KV_URMA_WRITE_POST_BYTES", 0, 0, UB_WRITE_MAX_PAYLOAD,
                         &c.write_post_bytes, error, n))
        return -1;
    if (c.write_post_bytes && (c.write_post_bytes < 4096 || c.data_mode != 2)) {
        if (n) snprintf(error, n, "KV_URMA_WRITE_POST_BYTES requires WRITE and 0 or 4096..2097152");
        errno = EINVAL;
        return -1;
    }
    const char *mode = getenv("KV_URMA_RX_CQ_MODE");
    if (mode && strcmp(mode, "owner")) {
        if (strcmp(mode, "thread")) {
            if (n)
                snprintf(error, n, "KV_URMA_RX_CQ_MODE must be owner or thread");
            errno = EINVAL;
            return -1;
        }
        const char *tx = getenv("KV_URMA_TX_CQ_MODE");
        if (!tx || strcmp(tx, "separate")) {
            if (n)
                snprintf(error, n, "RX CQ thread requires KV_URMA_TX_CQ_MODE=separate");
            errno = EINVAL;
            return -1;
        }
        c.rx_cq_thread = 1;
    }
    if (ub_resource_uint("KV_URMA_TX_POOL_CHUNKS", 0, 0, UB_TX_POOL_MAX,
                         &c.tx_pool_chunks, error, n) ||
        ub_resource_uint("KV_URMA_TX_POOL_CHUNK_BYTES", 1048576, 4096, UB_TX_POOL_MAX_CHUNK_BYTES,
                         &c.tx_pool_chunk_bytes, error, n))
        return -1;
    if (ub_resource_uint("KV_URMA_RX_WORKER_SPIN_US", 0, 0, 100, &c.rx_worker_spin_us, error, n)) return -1;
    if (c.rx_worker_spin_us && !c.rx_cq_thread) {
        if (n) snprintf(error, n, "RX worker spin requires KV_URMA_RX_CQ_MODE=thread and KV_URMA_TX_CQ_MODE=separate");
        errno = EINVAL;
        return -1;
    }
    if (ub_resource_uint("KV_URMA_RX_WORKER_ADAPTIVE", 0, 0, 1, &c.rx_worker_adaptive, error, n)) return -1;
    if (c.rx_worker_adaptive && !c.rx_worker_spin_us) {
        if (n) snprintf(error, n, "RX worker adaptive policy requires RX_WORKER_SPIN_US greater than zero");
        errno = EINVAL;
        return -1;
    }
    if (ub_resource_uint("KV_URMA_RX_REPLACE", 0, 0, 1, &c.rx_replace, error, n))
        return -1;
    if (c.rx_replace && !c.rx_cq_thread) {
        if (n)
            snprintf(error, n, "RX replacement requires KV_URMA_RX_CQ_MODE=thread and KV_URMA_TX_CQ_MODE=separate");
        errno = EINVAL;
        return -1;
    }
    if (c.data_mode == 2 && c.rx_replace) {
        if (n)
            snprintf(error, n, "WRITE data mode requires RX_REPLACE=0");
        errno = EINVAL;
        return -1;
    }
    if (ub_resource_uint("KV_URMA_WRITE_NOTIFY_PREPOST", 0, 0, 1, &c.write_notify_prepost, error, n))
        return -1;
    if (c.write_notify_prepost && (c.data_mode != 2 || !c.rx_cq_thread)) {
        if (n)
            snprintf(error, n, "WRITE notification prepost requires DATA_MODE=write and RX_CQ_MODE=thread");
        errno = EINVAL;
        return -1;
    }
    *out = c;
    return 0;
}
/* Conservatively charge the shared worker stack/registry per admitted stream;
 * they are created once per process, not on steady-state receive turns. */
static inline size_t ub_resource_extra_reservation(const ub_resource_config *c,
                                                   size_t page) {
    if (!page)
        page = 4096;
    size_t stride = ((size_t)c->tx_pool_chunk_bytes + page - 1) / page * page;
    return stride * c->tx_pool_chunks +
           (c->rx_cq_thread ? UB_RX_THREAD_RESERVATION_BYTES : 0);
}
/* One additional RX pool; hardware RQ depth and protocol credits stay slots.
 * The separate page rounding is a conservative admission upper bound. */
static inline size_t ub_resource_rx_reservation(const ub_resource_config *c, size_t slots, size_t stride, size_t page) {
    if (!c->rx_replace)
        return 0;
    if (!page)
        page = 4096;
    if (!slots || slots > 256 || !stride || stride > SIZE_MAX / slots)
        return SIZE_MAX;
    size_t bytes = slots * stride;
    if (bytes > SIZE_MAX - (page - 1))
        return SIZE_MAX;
    return (bytes + page - 1) / page * page;
}
/* Additional WRITE source/target bytes over the original two SEND arenas,
 * plus independent notification storage and conservative mapping alignment.
 * Target memory is separately registered; it cannot expose local TX sources.
 * Retiring/quarantined connections retain this complete reservation. */
static inline size_t ub_resource_write_reservation(const ub_resource_config *c, size_t slots, size_t send_stride,
                                                   size_t page) {
    if (c->data_mode != 2)
        return 0;
    if (!page)
        page = 4096;
    if (!slots || slots > 256 || !send_stride || c->write_payload_bytes < 4096 ||
        c->write_payload_bytes > UB_WRITE_MAX_PAYLOAD)
        return SIZE_MAX;
    size_t stride = (size_t)c->write_payload_bytes + 40u;
    if (stride > SIZE_MAX / slots / 2 || page > SIZE_MAX / 2)
        return SIZE_MAX;
    size_t delta = stride > send_stride ? stride - send_stride : 0;
    if (delta > (SIZE_MAX - 2 * page) / slots / 2)
        return SIZE_MAX;
    size_t bytes = 2 * slots * delta + 2 * page;
    if (slots > (SIZE_MAX - bytes) / 64u)
        return SIZE_MAX;
    bytes += slots * 64u;
    /* Base admission already reserves the legacy 64 KiB input record. Larger
     * WRITE records also need bounded mock/control staging, allocated once. */
    size_t input_extra = c->write_payload_bytes > 65536u ? c->write_payload_bytes - 65536u : 0;
    if (input_extra > SIZE_MAX - bytes)
        return SIZE_MAX;
    return bytes + input_extra;
}
#ifdef __cplusplus
}
#endif
#endif
