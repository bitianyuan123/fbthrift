/* SPDX-License-Identifier: BSD-3-Clause */
#define _POSIX_C_SOURCE 200809L
#include "ub_stream.h"
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
static ub_stats stats_since(const ub_stats *before) {
    ub_stats delta;
    ub_stream_get_stats(&delta);
#define UB_STATS_DELTA(name) delta.name -= before->name;
    UB_STATS_FIELDS(UB_STATS_DELTA)
#undef UB_STATS_DELTA
    return delta;
}
static void no_native_stats(const ub_stats *stats) {
#define UB_STATS_ZERO(name) assert(stats->name == 0);
    UB_NATIVE_STATS_FIELDS(UB_STATS_ZERO)
#undef UB_STATS_ZERO
}
static void tick(ub_stream *a, ub_stream *b) {
    ub_stream_progress(a);
    ub_stream_progress(b);
}
static void connected(ub_stream *a, ub_stream *b) {
    for (unsigned i = 0; i < 10000; i++) {
        tick(a, b);
        if ((ub_stream_ready(a) & UB_READY_CONNECTED) && (ub_stream_ready(b) & UB_READY_CONNECTED)) return;
        assert(!(ub_stream_ready(a) & UB_READY_ERROR));
        assert(!(ub_stream_ready(b) & UB_READY_ERROR));
    }
    assert(!"handshake did not complete");
}
static void pair(ub_stream **a, ub_stream **b, unsigned slots, unsigned size) {
    int fd[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
    ub_config c;
    ub_config_default(&c);
    c.slots = slots;
    c.frame_size = size;
    char error[256];
    *a = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
    assert(*a);
    *b = ub_stream_create(fd[1], 1, &c, error, sizeof(error));
    assert(*b);
    connected(*a, *b);
}
static void destroy_pair(ub_stream *a, ub_stream *b) {
    assert(!ub_stream_destroy(a));
    assert(!ub_stream_destroy(b));
}
static void test_credit_partial_read(void) {
    ub_stats before;
    ub_stream_get_stats(&before);
    ub_stream *a, *b;
    pair(&a, &b, 2, 64);
    char data[192], out[192];
    memset(data, 'x', sizeof(data));
    assert(ub_stream_write(a, data, sizeof(data)) == 128);
    assert(ub_stream_write(a, data, 1) == -1 && errno == EAGAIN);
    ub_stats delta = stats_since(&before);
    assert(delta.tx_accepted_bytes == 128 && delta.rx_delivered_bytes == 0);
    assert(delta.connections_started == 2 && delta.connections_created == 2 && delta.connections_established == 2);
    for (int i = 0; i < 10; i++) tick(a, b);
    assert(ub_stream_read(b, out, 1) == 1);
    delta = stats_since(&before);
    assert(delta.rx_delivered_bytes == 1 && delta.mock_tx_records == 2 && delta.mock_rx_records == 2);
    for (int i = 0; i < 10; i++) tick(a, b);
    assert(ub_stream_write(a, data, 1) == -1 && errno == EAGAIN);
    assert(ub_stream_read(b, out + 1, 63) == 63);
    for (int i = 0; i < 10; i++) tick(a, b);
    assert(ub_stream_write(a, data + 128, 64) == 64);
    for (int i = 0; i < 10; i++) tick(a, b);
    assert(ub_stream_read(b, out + 64, 128) == 128);
    assert(!memcmp(data, out, sizeof(data)));
    for (int i = 0; i < 10; i++) tick(a, b);
    delta = stats_since(&before);
    assert(delta.tx_accepted_bytes == sizeof(data) && delta.rx_delivered_bytes == sizeof(data));
    assert(delta.mock_tx_records == 3 && delta.mock_rx_records == 3);
    assert(delta.control_tx_records == 8 && delta.control_rx_records == 8);
    assert(delta.tcp_tx_bytes == 672 && delta.tcp_rx_bytes == 672);
    assert(delta.stream_errors == 0 && delta.handshake_errors == 0 && delta.connections_closed == 0);
    no_native_stats(&delta);
    ub_stats idle;
    ub_stream_get_stats(&idle);
    for (int i = 0; i < 10; i++) tick(a, b);
    ub_stats after;
    ub_stream_get_stats(&after);
    assert(after.progress_calls - idle.progress_calls == 20);
    assert(after.progress_aggregate_calls - idle.progress_aggregate_calls == 20);
    assert(after.progress_direct_calls == idle.progress_direct_calls);
    after.progress_calls = idle.progress_calls;
    after.progress_aggregate_calls = idle.progress_aggregate_calls;
    assert(!memcmp(&idle, &after, sizeof(idle)));
    destroy_pair(a, b);
    delta = stats_since(&before);
    assert(delta.connections_closed == 2 && delta.connections_quarantined == 0);
}
static void test_stream_and_writev(void) {
    ub_stream *a, *b;
    pair(&a, &b, 4, 127);
    ub_stats before;
    ub_stream_get_stats(&before);
    const size_t size = 256 * 1024;
    unsigned char *in = malloc(size), *out = malloc(size);
    assert(in && out);
    for (size_t i = 0; i < size; i++) in[i] = (unsigned char)(i * 13 + i / 17);
    size_t sent = 0, received = 0;
    for (unsigned loops = 0; received < size && loops < 100000; loops++) {
        if (sent < size) {
            size_t chunk = size - sent;
            if (chunk > 913) chunk = 913;
            size_t half = chunk / 2;
            struct iovec vec[3] = {{in + sent, half}, {NULL, 0}, {in + sent + half, chunk - half}};
            ssize_t n = ub_stream_writev(a, vec, 3);
            if (n >= 0)
                sent += (size_t)n;
            else
                assert(errno == EAGAIN);
        }
        tick(a, b);
        size_t chunk = size - received;
        if (chunk > 83) chunk = 83;
        ssize_t n = ub_stream_read(b, out + received, chunk);
        if (n >= 0)
            received += (size_t)n;
        else
            assert(errno == EAGAIN);
    }
    assert(sent == size && received == size && !memcmp(in, out, size));
    for (int i = 0; i < 10; i++) tick(a, b);
    ub_stats delta = stats_since(&before);
    assert(delta.tx_accepted_bytes == size && delta.rx_delivered_bytes == size);
    assert(delta.mock_tx_records >= (size + 126) / 127 && delta.mock_tx_records == delta.mock_rx_records);
    assert(delta.control_tx_records == delta.control_rx_records);
    assert(delta.tcp_tx_bytes == size + delta.mock_tx_records * 48 + delta.control_tx_records * 40);
    assert(delta.tcp_tx_bytes == delta.tcp_rx_bytes);
    no_native_stats(&delta);
    free(in);
    free(out);
    destroy_pair(a, b);
}
static void test_short_send_stats(void) {
    ub_stream *a, *b;
    pair(&a, &b, 2, 65536);
    int small_buffer = 1024;
    assert(!setsockopt(ub_stream_control_fd(a), SOL_SOCKET, SO_SNDBUF, &small_buffer, sizeof(small_buffer)));
    const size_t size = 128 * 1024;
    unsigned char *in = malloc(size), *out = malloc(size);
    assert(in && out);
    memset(in, 0x5a, size);
    ub_stats before;
    ub_stream_get_stats(&before);
    assert(ub_stream_write(a, in, size) == (ssize_t)size);
    assert(!ub_stream_progress(a));
    ub_stats delta = stats_since(&before);
    assert(delta.tx_accepted_bytes == size && delta.tcp_tx_bytes > 0 && delta.tcp_tx_bytes < 65536);
    assert(delta.mock_tx_records == 0 && delta.mock_rx_records == 0);
    uint64_t partial_bytes = delta.tcp_tx_bytes;
    for (int i = 0; i < 10; i++) assert(!ub_stream_progress(a));
    delta = stats_since(&before);
    assert(delta.tcp_tx_bytes == partial_bytes && delta.mock_tx_records == 0);
    size_t received = 0;
    for (unsigned i = 0; received < size && i < 10000; i++) {
        tick(a, b);
        ssize_t n = ub_stream_read(b, out + received, size - received);
        if (n > 0)
            received += (size_t)n;
        else
            assert(n == -1 && errno == EAGAIN);
    }
    assert(received == size && !memcmp(in, out, size));
    for (int i = 0; i < 10; i++) tick(a, b);
    delta = stats_since(&before);
    assert(delta.tx_accepted_bytes == size && delta.rx_delivered_bytes == size);
    assert(delta.mock_tx_records == 2 && delta.mock_rx_records == 2);
    assert(delta.tcp_tx_bytes == size + 2 * 48 + delta.control_tx_records * 40);
    assert(delta.tcp_tx_bytes == delta.tcp_rx_bytes);
    free(in);
    free(out);
    destroy_pair(a, b);
}
static void test_fin(void) {
    ub_stream *a, *b;
    pair(&a, &b, 2, 64);
    assert(ub_stream_write(a, "abc", 3) == 3);
    ub_stream_begin_close(a, 1);
    for (unsigned i = 0; i < 10; i++) tick(a, b);
    assert(!ub_stream_close_complete(a));
    assert(!(ub_stream_ready(b) & UB_READY_EOF));
    char buf[4];
    assert(ub_stream_read(b, buf, 3) == 3);
    assert(!memcmp(buf, "abc", 3));
    for (unsigned i = 0; i < 1000 && !ub_stream_close_complete(a); i++) tick(a, b);
    assert(ub_stream_close_complete(a));
    assert(ub_stream_ready(b) & UB_READY_EOF);
    assert(!ub_stream_read(b, buf, 1));
    destroy_pair(a, b);
}
static void test_fin_ack_then_responder_close(void) {
    ub_stream *a, *b;
    pair(&a, &b, 2, 64);
    ub_stream_begin_close(a, 1);
    assert(ub_stream_progress(a) == 0);
    assert(ub_stream_progress(b) == 0);
    assert(ub_stream_ready(b) & UB_READY_EOF);
    /* This matches the server adapter: application EOF detaches the responder,
     * which closes after its FIN_ACK, without sending a symmetric FIN. */
    assert(ub_stream_destroy(b) == 0);
    assert(ub_stream_progress(a) == 0);
    assert(ub_stream_errno(a) == 0 && ub_stream_close_complete(a));
    assert(ub_stream_destroy(a) == 0);
}
static void test_bad_handshake(void) {
    ub_stats before;
    ub_stream_get_stats(&before);
    int fd[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
    char error[128];
    ub_stream *s = ub_stream_create(fd[0], 1, NULL, error, sizeof(error));
    assert(s);
    unsigned char bad[40] = {0};
    uint32_t n = htonl(32), native = htonl(1);
    memcpy(bad, &n, 4);
    bad[5] = 1;
    bad[7] = 1;
    memcpy(bad + 8, &native, 4);
    assert(write(fd[1], bad, sizeof(bad)) == sizeof(bad));
    assert(ub_stream_progress(s) == -1 && (ub_stream_ready(s) & UB_READY_ERROR));
    assert(ub_stream_errno(s) == EPROTO);
    for (int i = 0; i < 10; i++) assert(ub_stream_progress(s) == -1);
    ub_stats delta = stats_since(&before);
    assert(delta.connections_started == 1 && delta.connections_created == 1 && delta.connections_established == 0);
    assert(delta.handshake_errors == 1 && delta.stream_errors == 1 && delta.connection_init_errors == 0);
    assert(delta.control_rx_records == 0 && delta.tcp_rx_bytes == sizeof(bad));
    assert(!ub_stream_destroy(s));
    delta = stats_since(&before);
    assert(delta.connections_closed == 1);
    close(fd[1]);
}
static void test_initialization_stats(void) {
    ub_stats before;
    ub_stream_get_stats(&before);
    char error[128];
    assert(!ub_stream_create(-1, 0, NULL, error, sizeof(error)) && errno == EINVAL);
    ub_config c;
    ub_config_default(&c);
    c.slots = UINT_MAX;
    assert(!ub_stream_create(0, 0, &c, error, sizeof(error)) && errno == EINVAL);
    /* This reaches the allocated-stream failure path without owning a real fd. */
    assert(!ub_stream_create(INT_MAX, 0, NULL, error, sizeof(error)));
    assert(!ub_stream_destroy(NULL));
    ub_stats delta = stats_since(&before);
    assert(delta.connections_started == 3 && delta.connection_init_errors == 3);
    assert(delta.connections_created == 0 && delta.connections_established == 0 && delta.connections_closed == 0);
    assert(delta.stream_errors == 0 && delta.handshake_errors == 0 && delta.connections_quarantined == 0);
}
static void test_transport_configuration(void) {
    char error[128];
    ub_config c;
    ub_config_default(&c);
    assert(c.frame_size == 0 && c.tp_type == UB_TP_RTP && c.bonding == UB_BOND_NONE);
    assert(c.retire_ms == 1000);
    c.tp_type = 2;
    assert(!ub_stream_create(0, 0, &c, error, sizeof(error)) && errno == EINVAL);
    c.tp_type = UB_TP_RTP;
    c.bonding = 3;
    assert(!ub_stream_create(0, 0, &c, error, sizeof(error)) && errno == EINVAL);
    c.bonding = UB_BOND_STANDALONE_IODIE;
    assert(!ub_stream_create(0, 0, &c, error, sizeof(error)) && errno == EINVAL);
    c.tp_type = UB_TP_CTP;
    c.frame_size = 4057;
    assert(!ub_stream_create(0, 0, &c, error, sizeof(error)) && errno == EINVAL);
    /* Auto CTP uses a 4096-byte complete frame (4056 application bytes). The
     * mock remains explicit mock on both peers even with a CTP config. */
    c.frame_size = 0;
    c.slots = 2;
    int fd[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
    ub_stream *a = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
    ub_stream *b = ub_stream_create(fd[1], 1, &c, error, sizeof(error));
    assert(a && b);
    connected(a, b);
    char data[9000];
    memset(data, 'c', sizeof(data));
    assert(ub_stream_write(a, data, sizeof(data)) == 8112);
    destroy_pair(a, b);
}
static void test_fork_guard(void) {
    ub_stream *a, *b;
    pair(&a, &b, 2, 64);
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) {
        assert(ub_stream_progress(a) == -1 && errno == ECHILD);
        assert(ub_stream_write(a, "x", 1) == -1 && errno == ECHILD);
        assert(ub_stream_destroy(a) == -1 && errno == ECHILD);
        _exit(0);
    }
    int status;
    assert(waitpid(pid, &status, 0) == pid);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    assert(ub_stream_write(a, "x", 1) == 1);
    destroy_pair(a, b);
}
static void test_timeout_and_fd(void) {
    int fd[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
    ub_config c;
    ub_config_default(&c);
    c.handshake_ms = 1;
    char error[128];
    ub_stream *s = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
    assert(s);
    struct pollfd p = {ub_stream_event_fd(s), POLLIN, 0};
    assert(poll(&p, 1, 20) == 1);
    struct timespec sleep_time = {0, 3000000};
    nanosleep(&sleep_time, NULL);
    assert(ub_stream_progress(s) == -1);
    assert(ub_stream_errno(s) == ETIMEDOUT);
    assert(!ub_stream_destroy(s));
    close(fd[1]);
}

static void wire32(unsigned char *p, uint32_t x) {
    x = htonl(x);
    memcpy(p, &x, 4);
}
static void wire64(unsigned char *p, uint64_t x) {
    wire32(p, (uint32_t)(x >> 32));
    wire32(p + 4, (uint32_t)x);
}
static void exact(int fd, void *v, size_t n) {
    unsigned char *p = v;
    while (n) {
        struct pollfd poller = {fd, POLLIN, 0};
        assert(poll(&poller, 1, 100) == 1);
        ssize_t r = read(fd, p, n);
        assert(r > 0);
        p += r;
        n -= (size_t)r;
    }
}
static unsigned record_read(int fd, unsigned char *b, size_t cap) {
    unsigned char h[8];
    exact(fd, h, sizeof(h));
    uint32_t n;
    memcpy(&n, h, 4);
    n = ntohl(n);
    assert(n <= cap);
    exact(fd, b, n);
    return h[5];
}
static void record_send(int fd, unsigned type, const unsigned char *b, size_t n) {
    unsigned char h[8] = {0};
    wire32(h, (uint32_t)n);
    h[5] = (unsigned char)type;
    h[7] = 1;
    assert(write(fd, h, sizeof(h)) == sizeof(h));
    assert(write(fd, b, n) == (ssize_t)n);
}
static ub_stream *raw_peer(int *fd, unsigned char session[16]) {
    int sockets[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, sockets));
    *fd = sockets[1];
    ub_config c;
    ub_config_default(&c);
    c.slots = 2;
    c.frame_size = 64;
    char error[128];
    ub_stream *s = ub_stream_create(sockets[0], 1, &c, error, sizeof(error));
    assert(s);
    assert(!ub_stream_progress(s));
    unsigned char b[64];
    assert(record_read(*fd, b, sizeof(b)) == 1);
    memcpy(session, b + 16, 16);
    memset(b, 0, sizeof(b));
    wire32(b, 0x4d4f434b);
    wire32(b + 4, 64);
    wire32(b + 8, 2);
    record_send(*fd, 1, b, 32);
    memset(b, 0, sizeof(b));
    record_send(*fd, 2, b, 40);
    assert(!ub_stream_progress(s));
    assert(record_read(*fd, b, sizeof(b)) == 2);
    assert(record_read(*fd, b, sizeof(b)) == 3);
    memcpy(b, session, 16);
    wire64(b + 16, 2);
    wire64(b + 24, 128);
    record_send(*fd, 3, b, 32);
    assert(!ub_stream_progress(s));
    assert(ub_stream_ready(s) & UB_READY_CONNECTED);
    return s;
}
static void data_frame(unsigned char *b, const unsigned char session[16], uint64_t offset, unsigned payload) {
    memset(b, 0, 64);
    wire32(b, 0x55425331);
    b[4] = 1;
    b[5] = 1;
    memcpy(b + 8, session, 16);
    wire64(b + 24, offset);
    wire32(b + 32, payload);
    b[37] = 40;
    memcpy(b + 40, "abc", 3);
}
static void test_fin_ack_eof_validation(void) {
    enum { ACK_ONLY,
           NO_ACK,
           TRUNCATED_HEADER,
           TRUNCATED_BODY,
           UNREAD_RX,
           UNREAD_PARTIAL_RX,
           UNDRAINED_PEER_FIN };
    for (unsigned mode = ACK_ONLY; mode <= UNDRAINED_PEER_FIN; mode++) {
        int fd;
        unsigned char session[16], b[64];
        ub_stream *s = raw_peer(&fd, session);
        if (mode == UNREAD_PARTIAL_RX) {
            data_frame(b, session, 0, 3);
            record_send(fd, 100, b, 43);
            assert(ub_stream_progress(s) == 0);
            char first;
            assert(ub_stream_read(s, &first, 1) == 1 && first == 'a');
        }
        ub_stream_begin_close(s, 1);
        assert(ub_stream_progress(s) == 0);
        assert(record_read(fd, b, sizeof(b)) == 5);
        if (mode == UNREAD_RX) {
            /* RX completion and EOF become visible in the same progress call. */
            data_frame(b, session, 0, 3);
            record_send(fd, 100, b, 43);
        }
        if (mode == UNDRAINED_PEER_FIN) {
            memcpy(b, session, 16);
            wire64(b + 16, 3);
            record_send(fd, 5, b, 24);
        }
        if (mode != NO_ACK) {
            memcpy(b, session, 16);
            wire64(b + 16, 0);
            record_send(fd, 6, b, 24);
        }
        if (mode == TRUNCATED_HEADER || mode == TRUNCATED_BODY) {
            unsigned char partial[12] = {0};
            wire32(partial, 32);
            partial[5] = 4;
            partial[7] = 1;
            size_t length = mode == TRUNCATED_HEADER ? 4 : sizeof(partial);
            assert(write(fd, partial, length) == (ssize_t)length);
        }
        close(fd);
        int result = ub_stream_progress(s);
        if (mode == ACK_ONLY) {
            assert(result == 0 && ub_stream_errno(s) == 0 && ub_stream_close_complete(s));
        } else {
            assert(result == -1 && ub_stream_errno(s) == ECONNRESET);
        }
        assert(ub_stream_destroy(s) == 0);
    }
}
static void test_short_receive_stats(void) {
    int fd;
    unsigned char session[16], wire[51];
    ub_stream *s = raw_peer(&fd, session);
    unsigned char frame[64];
    data_frame(frame, session, 0, 3);
    memset(wire, 0, 8);
    wire32(wire, 43);
    wire[5] = 100;
    wire[7] = 1;
    memcpy(wire + 8, frame, 43);
    ub_stats before;
    ub_stream_get_stats(&before);
    assert(write(fd, wire, 4) == 4);
    assert(!ub_stream_progress(s));
    ub_stats delta = stats_since(&before);
    assert(delta.tcp_rx_bytes == 4 && delta.mock_rx_records == 0);
    assert(write(fd, wire + 4, 25) == 25);
    assert(!ub_stream_progress(s));
    delta = stats_since(&before);
    assert(delta.tcp_rx_bytes == 29 && delta.mock_rx_records == 0);
    for (int i = 0; i < 10; i++) assert(!ub_stream_progress(s));
    delta = stats_since(&before);
    assert(delta.tcp_rx_bytes == 29 && delta.mock_rx_records == 0);
    assert(write(fd, wire + 29, sizeof(wire) - 29) == (ssize_t)sizeof(wire) - 29);
    assert(!ub_stream_progress(s));
    delta = stats_since(&before);
    assert(delta.tcp_rx_bytes == sizeof(wire) && delta.mock_rx_records == 1);
    assert(delta.rx_delivered_bytes == 0 && delta.control_rx_records == 0);
    char out[3];
    assert(ub_stream_read(s, out, 1) == 1);
    delta = stats_since(&before);
    assert(delta.rx_delivered_bytes == 1);
    assert(ub_stream_read(s, out + 1, 2) == 2);
    assert(!memcmp(out, "abc", 3));
    delta = stats_since(&before);
    assert(delta.rx_delivered_bytes == 3);
    assert(!ub_stream_destroy(s));
    close(fd);
}
static void test_malformed_data(void) {
    for (unsigned mode = 0; mode < 3; mode++) {
        int fd;
        unsigned char session[16], b[64];
        ub_stream *s = raw_peer(&fd, session);
        data_frame(b, session, mode == 1 ? 1 : 0, mode == 0 ? 2 : 3);
        if (mode == 2) b[8] ^= 1;
        record_send(fd, 100, b, 43);
        assert(ub_stream_progress(s) == -1);
        assert(ub_stream_errno(s) == EPROTO);
        assert(!ub_stream_destroy(s));
        close(fd);
    }
}
static void test_fin_before_data(void) {
    int fd;
    unsigned char session[16], b[64];
    ub_stream *s = raw_peer(&fd, session);
    memcpy(b, session, 16);
    wire64(b + 16, 3);
    record_send(fd, 5, b, 24);
    assert(!ub_stream_progress(s));
    assert(!(ub_stream_ready(s) & UB_READY_EOF));
    data_frame(b, session, 0, 3);
    record_send(fd, 100, b, 43);
    assert(!ub_stream_progress(s));
    char out[3];
    assert(ub_stream_read(s, out, 3) == 3 && !memcmp(out, "abc", 3));
    assert(!ub_stream_progress(s));
    assert(ub_stream_ready(s) & UB_READY_EOF);
    assert(!ub_stream_destroy(s));
    close(fd);
}
static void test_forged_credit_and_disconnect(void) {
    int fd;
    unsigned char session[16], b[64];
    ub_stream *s = raw_peer(&fd, session);
    memcpy(b, session, 16);
    wire64(b + 16, 3);
    wire64(b + 24, 129);
    record_send(fd, 4, b, 32);
    assert(ub_stream_progress(s) == -1);
    assert(ub_stream_errno(s) == EPROTO);
    assert(!ub_stream_destroy(s));
    close(fd);
    s = raw_peer(&fd, session);
    close(fd);
    assert(ub_stream_progress(s) == -1);
    assert(ub_stream_errno(s) == ECONNRESET);
    assert(!ub_stream_destroy(s));
}
int main(void) {
    assert(!strcmp(ub_stream_provider_name(), "developer-only-tcp-mock"));
    test_credit_partial_read();
    test_stream_and_writev();
    test_short_send_stats();
    test_fin();
    test_fin_ack_then_responder_close();
    test_bad_handshake();
    test_initialization_stats();
    test_transport_configuration();
    test_fork_guard();
    test_timeout_and_fd();
    test_malformed_data();
    test_short_receive_stats();
    test_fin_ack_eof_validation();
    test_fin_before_data();
    test_forged_credit_and_disconnect();
    assert(!ub_stream_quarantine_bytes());
    ub_stats stats;
    ub_stream_get_stats(&stats);
    no_native_stats(&stats);
    puts("URMA developer mock engine: 15 contract test groups passed");
    return 0;
}
