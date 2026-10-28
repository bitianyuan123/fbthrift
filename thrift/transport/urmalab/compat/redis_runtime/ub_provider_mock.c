/* SPDX-License-Identifier: BSD-3-Clause */
#ifdef UB_TRANSPORT_MOCK
#define _GNU_SOURCE
#include "ub_provider.h"
#include "ub_resource_config.h"
#include <arpa/inet.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

struct ub_provider {
    void *arena;
    size_t size, stride;
    size_t pool_offset, pool_stride, pool_capacity;
    unsigned pool_count;
    unsigned slots, frame_header_size;
    unsigned char posted[UB_MAX_SLOTS];
    ub_completion completions[UB_MAX_SLOTS * 2];
    unsigned head, count;
    ub_mock_send_fn send;
    void *arg;
    int connected, retired, write_mode, window_received, object_sources;
    unsigned read_enabled, read_window_received, read_peer_count, read_peer_capacity;
    struct {
        void *target;
        size_t length, received;
    } reads[UB_MAX_SLOTS];
};
void ub_provider_get_stats(ub_stats *stats) {
    if (!stats) return;
#define ZERO_NATIVE(name) stats->name = 0;
    UB_NATIVE_STATS_FIELDS(ZERO_NATIVE);
#undef ZERO_NATIVE
}
uint32_t ub_provider_profile(const ub_config *config) {
    (void)config;
    return UB_PROFILE_MOCK;
}
const char *ub_provider_completion_mode(void) {
    return "mock";
}
const char *ub_provider_wr_place_order(void) {
    return "not-applicable";
}
unsigned ub_provider_rx_worker_spin_us(void) {
    return 0;
}
unsigned ub_provider_rx_worker_adaptive(void) {
    return 0;
}
unsigned ub_provider_rx_replace(void) {
    return 0;
}
unsigned ub_provider_write_notify_prepost(void) {
    return 0;
}
const char *ub_provider_rx_cq_mode(void) {
    return "not-applicable";
}
const char *ub_provider_name(void) {
    return "developer-only-tcp-mock";
}
static unsigned object_source_context;
static void *mock_object_register(void *cookie, void *base, size_t bytes) {
    (void)cookie;
    (void)bytes;
    return base;
}
static int mock_object_unregister(void *cookie, void *segment) {
    (void)cookie;
    (void)segment;
    return 0;
}
static int mock_object_healthy(void *cookie) {
    (void)cookie;
    return 1;
}
void *ub_provider_source_context(ub_provider *p) {
    return p ? &object_source_context : NULL;
}
int ub_provider_source_supported(ub_provider *p) {
    return ub_provider_source_sge_capacity(p) != 0;
}
unsigned ub_provider_source_sge_capacity(ub_provider *p) {
    return p && !p->retired && p->object_sources ? 5 : 0;
}
ub_provider *ub_provider_create(const ub_config *c, ub_mock_send_fn send, void *arg, char *err, size_t n, uint64_t log_id) {
    (void)log_id;
    const char *mock_objects = getenv("KV_URMA_OBJECT_POOL_MOCK");
    if (mock_objects && strcmp(mock_objects, "0") && strcmp(mock_objects, "1")) {
        errno = EINVAL;
        if (n) snprintf(err, n, "KV_URMA_OBJECT_POOL_MOCK must be 0 or 1 in developer mock builds");
        return NULL;
    }
    int enable_objects = mock_objects && !strcmp(mock_objects, "1");
    ub_registered_backend backend = {.context = &object_source_context, .cookie = NULL, .register_memory = mock_object_register, .unregister_memory = mock_object_unregister, .healthy = mock_object_healthy};
    if (enable_objects && ub_registered_pool_bind(&backend)) {
        if (n) snprintf(err, n, "mock object pool: %s", strerror(errno));
        return NULL;
    }
    ub_provider *p = calloc(1, sizeof(*p));
    if (!p) return NULL;
    p->slots = c->slots;
    p->object_sources = enable_objects && ub_registered_pool_enabled();
    p->write_mode = c->data_mode == UB_DATA_WRITE;
    const char *read_setting = getenv("KV_URMA_READ_RENDEZVOUS");
    if (read_setting && strcmp(read_setting, "0") && strcmp(read_setting, "1")) {
        errno = EINVAL;
        if (n)
            snprintf(err, n, "KV_URMA_READ_RENDEZVOUS must be 0 or 1");
        free(p);
        return NULL;
    }
    p->read_enabled = read_setting && !strcmp(read_setting, "1");
    p->frame_header_size = 40 + (c->credit_mode == UB_CREDIT_PIGGYBACK ? 16 : 0) + (p->read_enabled ? 8 : 0);
    p->stride = c->frame_size + UB_FRAME_HEADER;
    ub_resource_config resources;
    if (ub_resource_config_read(&resources, err, n)) {
        free(p);
        return NULL;
    }
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    p->pool_offset = (p->stride * p->slots * 2 + page - 1) / page * page;
    p->pool_count = resources.tx_pool_chunks;
    p->pool_capacity = resources.tx_pool_chunk_bytes;
    if (p->read_enabled && (!p->write_mode || !p->pool_count)) {
        errno = ENOTSUP;
        if (n)
            snprintf(err, n, "mock READ rendezvous requires WRITE and a TX pool");
        free(p);
        return NULL;
    }
    p->pool_stride = (p->pool_capacity + page - 1) / page * page;
    p->size = p->pool_offset + p->pool_count * p->pool_stride;
    p->arena = mmap(NULL, p->size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p->arena == MAP_FAILED || madvise(p->arena, p->size, MADV_DONTFORK)) {
        if (n) snprintf(err, n, "mock arena: %s", strerror(errno));
        if (p->arena != MAP_FAILED) munmap(p->arena, p->size);
        free(p);
        return NULL;
    }
    memset(p->posted, 1, p->slots);
    p->send = send;
    p->arg = arg;
    return p;
}
void ub_provider_endpoint(ub_provider *p, unsigned char e[UB_ENDPOINT_SIZE]) {
    (void)p;
    memset(e, 0, UB_ENDPOINT_SIZE);
}
int ub_provider_connect(ub_provider *p, const unsigned char e[UB_ENDPOINT_SIZE]) {
    for (unsigned i = 0; i < UB_ENDPOINT_SIZE; i++)
        if (e[i]) {
            errno = EPROTO;
            return -1;
        }
    p->connected = 1;
    return 0;
}
int ub_provider_ready(ub_provider *p) {
    return p->connected && (!p->write_mode || p->window_received) && (!p->read_enabled || p->read_window_received);
}
int ub_provider_window(ub_provider *p, unsigned char out[UB_WRITE_WINDOW_SIZE]) {
    if (!p->write_mode || p->retired) {
        errno = EINVAL;
        return -1;
    }
    memset(out, 0, UB_WRITE_WINDOW_SIZE);
    uint32_t header[] = {htonl(0x55425731u), htonl(1), htonl((uint32_t)p->stride), htonl(p->slots)};
    memcpy(out, header, sizeof(header));
    return 0;
}
int ub_provider_import_window(ub_provider *p, const unsigned char in[UB_WRITE_WINDOW_SIZE]) {
    uint32_t header[4];
    memcpy(header, in, sizeof(header));
    if (!p->write_mode || p->window_received || ntohl(header[0]) != 0x55425731u || ntohl(header[1]) != 1 ||
        ntohl(header[2]) < 4096u + UB_FRAME_HEADER || ntohl(header[2]) > UB_WRITE_MAX_PAYLOAD + UB_FRAME_HEADER ||
        !ntohl(header[3]) || ntohl(header[3]) > UB_MAX_SLOTS) {
        errno = EPROTO;
        return -1;
    }
    for (unsigned i = 16; i < UB_WRITE_WINDOW_SIZE; i++)
        if (in[i]) {
            errno = EPROTO;
            return -1;
        }
    p->window_received = 1;
    return 0;
}
int ub_provider_read_supported(ub_provider *p) {
    return p && p->read_enabled && !p->retired;
}
int ub_provider_read_window(ub_provider *p, unsigned char out[UB_READ_WINDOW_SIZE]) {
    if (!out || !ub_provider_read_supported(p)) {
        errno = EINVAL;
        return -1;
    }
    memset(out, 0, UB_READ_WINDOW_SIZE);
    uint32_t values[] = {htonl(0x55425231u), htonl(1), htonl((uint32_t)p->pool_capacity), htonl(p->pool_count)};
    memcpy(out, values, sizeof(values));
    return 0;
}
int ub_provider_import_read_window(ub_provider *p, const unsigned char in[UB_READ_WINDOW_SIZE]) {
    if (!in || !ub_provider_read_supported(p) || p->read_window_received) {
        errno = EPROTO;
        return -1;
    }
    uint32_t values[4];
    memcpy(values, in, sizeof(values));
    unsigned capacity = ntohl(values[2]), count = ntohl(values[3]);
    if (ntohl(values[0]) != 0x55425231u || ntohl(values[1]) != 1 || capacity < 4096 ||
        capacity > UB_TX_POOL_MAX_CHUNK_BYTES || !count || count > UB_TX_POOL_MAX) {
        errno = EPROTO;
        return -1;
    }
    /* No process address or remote pointer crosses the mock wire. */
    for (unsigned i = 16; i < UB_READ_WINDOW_SIZE; i++)
        if (in[i]) {
            errno = EPROTO;
            return -1;
        }
    p->read_peer_capacity = capacity;
    p->read_peer_count = count;
    p->read_window_received = 1;
    return 0;
}
static int mock_read_begin(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, void *target, size_t length) {
    if (!ub_provider_read_supported(p) || !ub_provider_ready(p) || slot >= p->slots || p->reads[slot].target ||
        chunk >= p->read_peer_count || offset > p->read_peer_capacity || !length ||
        length > p->read_peer_capacity - offset || !target) {
        errno = EINVAL;
        return -1;
    }
    p->reads[slot].target = target;
    p->reads[slot].length = length;
    p->reads[slot].received = 0;
    return 0;
}
int ub_provider_read(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, const ub_registered_span *target, size_t length) {
    if (!target || length > target->length) {
        errno = EINVAL;
        return -1;
    }
    if (ub_registered_validate(target, &object_source_context))
        return -1;
    return mock_read_begin(p, slot, chunk, offset, (void *)target->data, length);
}
int ub_provider_read_scratch(ub_provider *p, unsigned slot, unsigned chunk, size_t offset, unsigned rx_slot, size_t length) {
    if (!p || rx_slot >= p->slots || p->posted[rx_slot] || length > p->stride - p->frame_header_size) {
        errno = EINVAL;
        return -1;
    }
    return mock_read_begin(p, slot, chunk, offset, (char *)ub_provider_rx(p, rx_slot) + p->frame_header_size, length);
}
void ub_provider_peer_quiesced(ub_provider *p) {
    (void)p;
}
int ub_provider_fds(ub_provider *p, int *fds, unsigned n) {
    (void)p;
    (void)fds;
    (void)n;
    return 0;
}
void *ub_provider_tx(ub_provider *p, unsigned i) {
    return (char *)p->arena + i * p->stride;
}
void *ub_provider_rx(ub_provider *p, unsigned i) {
    return (char *)p->arena + (p->slots + i) * p->stride;
}
unsigned ub_provider_tx_pool_count(ub_provider *p) {
    return p->pool_count;
}
size_t ub_provider_tx_pool_capacity(ub_provider *p) {
    return p->pool_capacity;
}
void *ub_provider_tx_pool_data(ub_provider *p, unsigned i) {
    return i < p->pool_count && !p->retired ? (char *)p->arena + p->pool_offset + i * p->pool_stride : NULL;
}
int ub_provider_send(ub_provider *p, unsigned i, size_t n) {
    if (!p->connected || p->retired || i >= p->slots || n > p->stride) {
        errno = EINVAL;
        return -1;
    }
    return p->send(p->arg, i, ub_provider_tx(p, i), n);
}
int ub_provider_repost(ub_provider *p, unsigned i) {
    if (i >= p->slots || p->posted[i] || p->retired) {
        errno = EINVAL;
        return -1;
    }
    p->posted[i] = 1;
    return 0;
}
int ub_provider_repost_batch(ub_provider *p, const unsigned *slots, unsigned count) {
    if (!slots || !count || count > UB_RECV_BATCH_MAX || p->retired) {
        errno = EINVAL;
        return -1;
    }
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned i = slots[j];
        if (i >= p->slots || p->posted[i] || seen[i]) {
            errno = EINVAL;
            return -1;
        }
        seen[i] = 1;
    }
    for (unsigned j = 0; j < count; j++) p->posted[slots[j]] = 1;
    return 0;
}
int ub_provider_send_batch(ub_provider *p, const ub_send_request *requests, unsigned count) {
    if (!requests || !count || count > UB_SEND_BATCH_MAX) {
        errno = EINVAL;
        return -1;
    }
    unsigned char seen[UB_MAX_SLOTS] = {0};
    for (unsigned j = 0; j < count; j++) {
        unsigned i = requests[j].slot;
        if (!p->connected || p->retired || i >= p->slots || requests[j].length > p->stride || seen[i]) {
            errno = EINVAL;
            return -1;
        }
        const ub_send_request *r = &requests[j];
        if (r->external_count) {
            if (!ub_provider_source_supported(p) || r->external_count > 2 || r->registered_buffer ||
                r->registered_offset || r->registered_length) {
                errno = EINVAL;
                return -1;
            }
            size_t end = UB_FRAME_HEADER;
            for (unsigned k = 0; k < r->external_count; k++) {
                const ub_registered_span *source = r->external_source[k];
                if (!source || r->external_offset[k] < end || r->external_offset[k] > r->length ||
                    source->length > r->length - r->external_offset[k]) {
                    errno = EINVAL;
                    return -1;
                }
                if (ub_registered_validate(source, &object_source_context)) return -1;
                end = r->external_offset[k] + source->length;
            }
        }
        if (r->registered_buffer &&
            (r->registered_buffer > p->pool_count || !r->registered_length ||
             r->registered_length > r->length ||
             (p->read_enabled ? (r->length - r->registered_length != 48 && r->length - r->registered_length != 64) : (r->length - r->registered_length != 40 && r->length - r->registered_length != 56)) ||
             r->registered_offset > p->pool_capacity ||
             r->registered_length > p->pool_capacity - r->registered_offset)) {
            errno = EINVAL;
            return -1;
        }
        seen[i] = 1;
    }
    for (unsigned j = 0; j < count; j++) {
        const ub_send_request *r = &requests[j];
        /* Developer transport serializes through TCP. This assembly copy is
         * deliberately mock-only, and is not evidence of native zero copy. */
        for (unsigned k = 0; k < r->external_count; k++)
            memcpy((char *)ub_provider_tx(p, r->slot) + r->external_offset[k],
                   r->external_source[k]->data, r->external_source[k]->length);
        if (r->registered_buffer)
            memcpy((char *)ub_provider_tx(p, r->slot) + r->length - r->registered_length,
                   (char *)ub_provider_tx_pool_data(p, r->registered_buffer - 1) + r->registered_offset,
                   r->registered_length);
        int ret = ub_provider_send(p, requests[j].slot, requests[j].length);
        if (ret) return count == 1 ? ret : -2;
    }
    return 0;
}
static int completion(ub_provider *p, unsigned i, unsigned n, int recv) {
    if (p->count == p->slots * 2) {
        errno = ENOBUFS;
        return -1;
    }
    unsigned tail = (p->head + p->count++) % (p->slots * 2);
    p->completions[tail] = (ub_completion){i, n, recv, 0};
    return 0;
}
int ub_provider_mock_read_complete(ub_provider *p, unsigned slot, const void *data, size_t length) {
    if (!p || p->retired || slot >= p->slots || !p->reads[slot].target || !data || !length ||
        length > p->reads[slot].length - p->reads[slot].received) {
        errno = EPROTO;
        return -1;
    }
    int complete = length == p->reads[slot].length - p->reads[slot].received;
    if (complete && p->count == p->slots * 2) {
        errno = ENOBUFS;
        return -1;
    }
    memcpy((char *)p->reads[slot].target + p->reads[slot].received, data, length);
    p->reads[slot].received += length;
    if (!complete)
        return 0;
    int result = completion(p, slot, (unsigned)p->reads[slot].length, 0);
    if (!result)
        memset(&p->reads[slot], 0, sizeof(p->reads[slot]));
    return result;
}
int ub_provider_mock_receive(ub_provider *p, const void *buf, size_t n) {
    if (!p->connected || n > p->stride) {
        errno = EPROTO;
        return -1;
    }
    for (unsigned i = 0; i < p->slots; i++)
        if (p->posted[i]) {
            if (completion(p, i, (unsigned)n, 1)) return -1;
            memcpy(ub_provider_rx(p, i), buf, n);
            p->posted[i] = 0;
            return 0;
        }
    errno = ENOBUFS;
    return -1;
}
int ub_provider_mock_sent(ub_provider *p, unsigned i) {
    return completion(p, i, 0, 0);
}
int ub_provider_poll(ub_provider *p, ub_completion *c, unsigned n, unsigned events) {
    (void)events;
    unsigned k = 0;
    while (k < n && p->count) {
        c[k++] = p->completions[p->head];
        p->head = (p->head + 1) % (p->slots * 2);
        p->count--;
    }
    return (int)k;
}
const char *ub_provider_error(ub_provider *p) {
    (void)p;
    return "developer mock transport error";
}
int ub_provider_repost_check(ub_provider *p, const unsigned *slots, unsigned char *states, unsigned count) {
    (void)p;
    (void)slots;
    (void)states;
    (void)count;
    /* Mock repost is synchronous and must never leave accepted work pending. */
    errno = EINVAL;
    return -1;
}
void ub_provider_repost_notify(ub_provider *p, int enabled) {
    (void)p;
    (void)enabled;
}
size_t ub_provider_memory(ub_provider *p) {
    return sizeof(*p) + p->size;
}
int ub_provider_retire(ub_provider *p) {
    p->retired = 1;
    return 1;
}
void ub_provider_retirement_diagnostic(ub_provider *p, char *error, size_t size) {
    if (error && size) snprintf(error, size, "mock retirement: %s", p->retired ? "complete" : "pending");
}
int ub_provider_destroy(ub_provider *p) {
    munmap(p->arena, p->size);
    free(p);
    return 0;
}
#endif
