/* SPDX-License-Identifier: BSD-3-Clause
 * Application-neutral registered source and final-target consumer.
 * Uses only installed public C contracts. No RESP, Redis object or Folly type.
 * Developer mock validates state and ownership; it does not model DMA timing. */
#define _POSIX_C_SOURCE 200809L
#include <urmalib/identity.h>
#include <urmalib/ub_stream.h>
#include <urmalib/ub_registered_pool.h>
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifdef UB_TRANSPORT_MOCK
static void drive(ub_stream *a, ub_stream *b) {
    assert(ub_stream_progress(a) >= 0);
    assert(ub_stream_progress(b) >= 0);
}
static void make_pair(ub_stream **a, ub_stream **b) {
    int fd[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
    ub_config c;
    ub_config_default(&c);
    c.slots = 8;
    c.credit_mode = UB_CREDIT_PIGGYBACK;
    c.data_mode = UB_DATA_WRITE;
    c.write_payload_bytes = 131072;
    char error[256] = {0};
    *a = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
    *b = ub_stream_create(fd[1], 1, &c, error, sizeof(error));
    assert(*a && *b);
    for (unsigned i = 0; i < 100000; i++) {
        drive(*a, *b);
        if ((ub_stream_ready(*a) & ub_stream_ready(*b) & UB_READY_CONNECTED)) return;
    }
    assert(!"bounded handshake expired");
}
static void *allocate_ready(size_t bytes) {
    for (unsigned i = 0; i < 2000; i++) {
        size_t capacity = 0;
        void *p = ub_registered_alloc(bytes, &capacity);
        if (p) { assert(capacity >= bytes); return p; }
        struct timespec delay = {0, 1000000};
        nanosleep(&delay, NULL); /* Test setup only; never a hot-path recipe. */
    }
    assert(!"background pool preparation did not finish");
    return NULL;
}
struct object { void *data; unsigned references, retains, releases; };
static void retain_object(void *ptr) {
    struct object *o = ptr;
    assert(o->references && o->data);
    o->references++;
    o->retains++;
}
static void release_object(void *ptr) {
    struct object *o = ptr;
    assert(o->references);
    o->releases++;
    if (!--o->references) { ub_registered_free(o->data); o->data = NULL; }
}
static void source_across_connections(void) {
    ub_stream *send[2], *recv[2];
    make_pair(&send[0], &recv[0]);
    make_pair(&send[1], &recv[1]);
    struct object o = {allocate_ready(65536), 1, 0, 0};
    memset(o.data, 0xa6, 65536);
    struct iovec iov = {o.data, 65536};
    ub_source_ref source = {&o, retain_object, release_object};
    for (unsigned n = 0; n < 2; n++)
        assert(ub_stream_writev_sources_ready(send[n], &iov, &source, 1, NULL) == 65536);
    assert(o.retains >= 2 && o.references >= 3);
    release_object(&o); /* Drop business ownership before transport completion. */
    size_t got[2] = {0};
    unsigned char buffer[65536];
    for (unsigned turn = 0; turn < 100000 && (got[0] != 65536 || got[1] != 65536 || o.references); turn++) {
        for (unsigned n = 0; n < 2; n++) {
            drive(send[n], recv[n]);
            if (got[n] == 65536) continue;
            ssize_t r = ub_stream_read(recv[n], buffer, sizeof(buffer));
            if (r < 0) { assert(errno == EAGAIN); continue; }
            assert(r > 0 && got[n] + (size_t)r <= 65536);
            for (ssize_t i = 0; i < r; i++) assert(buffer[i] == 0xa6);
            got[n] += (size_t)r;
        }
    }
    assert(got[0] == 65536 && got[1] == 65536);
    assert(!o.references && !o.data && o.releases == o.retains + 1);
    ub_stats stats;
    ub_stream_get_stats(&stats);
    assert(stats.tx_object_source_bytes == 131072);
    for (unsigned n = 0; n < 2; n++) {
        assert(!ub_stream_destroy(send[n]));
        assert(!ub_stream_destroy(recv[n]));
    }
}
static void final_target(void) {
    ub_stream *a, *b;
    make_pair(&a, &b);
    unsigned source;
    void *bytes;
    size_t capacity;
    assert(ub_stream_read_offer_supported(a));
    assert(!ub_stream_tx_buffer_acquire(a, 65536, &source, &bytes, &capacity));
    assert(capacity >= 65536);
    memset(bytes, 0x39, 65536);
    void *target = allocate_ready(65536);
    memset(target, 0, 65536);
    assert(ub_stream_write_read_offer(a, source, 0, 65536, NULL) == 65536);
    /* Releasing allocator ownership of the source does not unpin in-flight DMA. */
    assert(!ub_stream_tx_buffer_release(a, source));
    ssize_t received = -1;
    for (unsigned turn = 0; turn < 100000; turn++) {
        drive(a, b);
        received = ub_stream_read_registered(b, target, 65536, NULL);
        if (received >= 0) break;
        assert(errno == EAGAIN);
        void *pending = NULL;
        size_t length = 0;
        if (ub_stream_read_registered_pending(b, &pending, &length))
            assert(pending == target && length == 65536);
        /* The same address remains reserved: do not inspect or move it here. */
    }
    assert(received == 65536 && !ub_stream_read_registered_pending(b, NULL, NULL));
    for (size_t i = 0; i < 65536; i++) assert(((unsigned char *)target)[i] == 0x39);
    ub_registered_free(target); /* Application commit is independent of source ACK. */
    for (unsigned i = 0; i < 1000; i++) drive(a, b);
    ub_stats stats;
    ub_stream_get_stats(&stats);
    assert(stats.read_direct_bytes == 65536 && stats.read_source_acks > 0);
    assert(!ub_stream_destroy(a));
    assert(!ub_stream_destroy(b));
}
#endif
int main(void) {
#ifdef UB_TRANSPORT_MOCK
    assert(!setenv("KV_URMA_OBJECT_POOL_MOCK", "1", 1));
    assert(!setenv("KV_URMA_OBJECT_POOL_MIB", "32", 1));
    assert(!setenv("KV_URMA_TX_POOL_CHUNKS", "2", 1));
    assert(!setenv("KV_URMA_TX_POOL_CHUNK_BYTES", "131072", 1));
    assert(!setenv("KV_URMA_READ_RENDEZVOUS", "1", 1));
    assert(!urmalib_require_provider(URMALIB_PROVIDER_MOCK));
    source_across_connections();
    final_target();
    puts("URMALIB_OBJECT_CONSUMER provider=mock shared_source=passed final_target=passed hardware_test=false");
#else
    assert(!urmalib_require_provider(URMALIB_PROVIDER_NATIVE));
    puts("URMALIB_OBJECT_CONSUMER provider=native status=not_run_without_device");
#endif
    return 0;
}
