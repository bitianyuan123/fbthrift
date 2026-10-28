/* SPDX-License-Identifier: BSD-3-Clause */
#define _GNU_SOURCE
#include "ub_stream.c"
#include <assert.h>
#include <stdio.h>
#include <sys/wait.h>

static void tick(ub_stream *a, ub_stream *b) {
  ub_stream_progress(a);
  ub_stream_progress(b);
  if (a->saved_errno || b->saved_errno)
    fprintf(stderr, "a=%s b=%s\n", a->error, b->error);
  if (a->saved_errno || b->saved_errno)
    fprintf(stderr,
            "a_type=%u n=%zu local=%d peer=%d version=%u readwin=%d btype=%u "
            "bversion=%u\n",
            a->in_type, a->in_length, a->local_ready, a->peer_ready,
            a->wire_version, a->read_window_received, b->in_type,
            b->wire_version);
  if (a->saved_errno)
    fprintf(stderr,
            "req chunk=%u off=%u len=%u id=%llu sent=%llu offers=%llu,%llu "
            "refs=%u,%u errno=%d\n",
            get32(a->in_body), get32(a->in_body + 4), get32(a->in_body + 8),
            (unsigned long long)get64(a->in_body + 16),
            (unsigned long long)a->read_sent,
            (unsigned long long)a->offer_id[0],
            (unsigned long long)a->offer_id[1], a->tx_buffer[0],
            a->tx_buffer[1], errno);
  assert(!a->saved_errno && !b->saved_errno);
}
static void pair(ub_stream **a, ub_stream **b) {
  int fd[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
  ub_config c;
  ub_config_default(&c);
  c.slots = 8;
  c.data_mode = UB_DATA_WRITE;
  c.write_payload_bytes = 131072;
  c.credit_mode = UB_CREDIT_PIGGYBACK;
  char error[256] = {0};
  *a = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
  if (!*a)
    fprintf(stderr, "create %s\n", error);
  assert(*a);
  *b = ub_stream_create(fd[1], 1, &c, error, sizeof(error));
  assert(*b);
  for (unsigned i = 0; i < 10000 && (!(*a)->established || !(*b)->established);
       i++)
    tick(*a, *b);
  assert((*a)->established && (*b)->established);
  assert(ub_stream_read_offer_supported(*a));
}
static void *ready_block(size_t n) {
  size_t cap;
  void *p = NULL;
  for (unsigned i = 0; i < 2000 && !p; i++) {
    p = ub_registered_alloc(n, &cap);
    if (!p)
      usleep(1000);
  }
  assert(p && cap >= n);
  return p;
}
static void test_transfer(int direct, int free_pending, int inline_prefix) {
  ub_stream *a, *b;
  pair(&a, &b);
  unsigned handle;
  void *source;
  size_t capacity;
  assert(!ub_stream_tx_buffer_acquire(a, 65536, &handle, &source, &capacity));
  size_t source_offset = inline_prefix ? 6 : 0;
  memset(source, 'v', 65536 + source_offset);
  ((char *)source)[source_offset + 65534] = '\r';
  ((char *)source)[source_offset + 65535] = '\n';
  if (inline_prefix) {
    memcpy(source, "prefix", 6);
    assert(ub_stream_write_read_offer_prefixed(a, handle, 0, 6, 65536, NULL) ==
           65542);
    assert(a->sent_frames == 1);
  } else {
    struct iovec prefix = {(void *)"prefix", 6};
    assert(ub_stream_writev(a, &prefix, 1) == 6);
    assert(ub_stream_write_read_offer(a, handle, 0, 65536, NULL) == 65536);
    assert(a->sent_frames == 2);
  }
  for (unsigned i = 0; i < 30; i++)
    tick(a, b);
  assert(ub_stream_tx_buffer_busy(a, handle) ==
         1); /* local CQ is insufficient */
  char small[16];
  assert(ub_stream_read(b, small, sizeof(small)) == 6);
  assert(!memcmp(small, "prefix", 6));
  assert(!b->read_active); /* prefix must reach RESP parser before READ */
  void *dest = direct ? ready_block(65536) : malloc(65536);
  memset(dest, 0, 65536);
  ssize_t result = direct ? ub_stream_read_registered(b, dest, 65536, NULL)
                          : ub_stream_read(b, dest, 65536);
  assert(result == -1 && errno == EAGAIN && b->read_active);
  assert(!(ub_stream_ready(b) & UB_READY_READ));
  if (direct) {
    void *pending;
    size_t n;
    assert(ub_stream_read_registered_pending(b, &pending, &n) &&
           pending == dest && n == 65536);
    assert(ub_stream_read_registered(b, (char *)dest + 1, 65536, NULL) < 0 &&
           errno == EINVAL);
  } else
    assert(!ub_stream_read_registered_pending(b, NULL, NULL));
  if (free_pending) {
    ub_registered_free(dest); /* pin keeps DMA storage alive */
    ub_registered_pool_stats st;
    ub_registered_pool_get_stats(&st);
    assert(st.dma_pins == 1);
    ub_stream_begin_close(b, 0);
    for (unsigned i = 0; i < 100; i++) {
      ub_stream_progress(b);
      if (b->retired)
        break;
    }
    ub_stream_destroy(b);
    ub_stream_destroy(a);
    ub_registered_pool_get_stats(&st);
    assert(st.dma_pins == 0);
    return;
  }
  for (unsigned i = 0; i < 10000 && !b->read_done; i++)
    tick(a, b);
  assert(b->read_done);
  assert(ub_stream_tx_buffer_busy(a, handle) == 1); /* not yet acknowledged */
  result = direct ? ub_stream_read_registered(b, dest, 65536, NULL)
                  : ub_stream_read(b, dest, 65536);
  assert(result == 65536 &&
         !memcmp((char *)source + source_offset, dest, 65536));
  assert(!b->read_active && !b->rx_count);
  assert(ub_stream_write(b, "+OK\r\n", 5) == 5);
  for (unsigned i = 0; i < 100; i++)
    tick(a, b);
  assert(!ub_stream_tx_buffer_busy(a, handle));
  assert(ub_stream_read(a, small, sizeof(small)) == 5);
  assert(!read_acknowledge(a, 1));      /* duplicate cumulative ACK harmless */
  assert(read_acknowledge(a, 2) == -1); /* future ACK rejected */
  assert(!ub_stream_tx_buffer_release(a, handle));
  if (direct)
    ub_registered_free(dest);
  else
    free(dest);
  ub_stream_begin_close(a, 1);
  for (unsigned i = 0; i < 1000 && !a->fin_acked; i++)
    tick(a, b);
  assert(a->fin_acked);
  assert(!ub_stream_destroy(a));
  assert(!ub_stream_destroy(b));
}
static void test_bidirectional_reservation(void) {
  ub_stream *a, *b;
  pair(&a, &b);
  unsigned ah, bh;
  void *ap, *bp;
  size_t cap;
  assert(!ub_stream_tx_buffer_acquire(a, 65536, &ah, &ap, &cap));
  assert(!ub_stream_tx_buffer_acquire(b, 65536, &bh, &bp, &cap));
  memset(ap, 'a', 65536);
  memset(bp, 'b', 65536);
  for (unsigned i = 0; i < a->slots - 1; i++) {
    assert(ub_stream_write_read_offer(a, ah, 0, 65536, NULL) == 65536);
    assert(ub_stream_write_read_offer(b, bh, 0, 65536, NULL) == 65536);
  }
  assert(ub_stream_write_read_offer(a, ah, 0, 65536, NULL) == -1 &&
         errno == EAGAIN);
  assert(ub_stream_write_read_offer(b, bh, 0, 65536, NULL) == -1 &&
         errno == EAGAIN);
  char *out = malloc(65536);
  for (unsigned round = 0; round < a->slots - 1; round++) {
    for (unsigned i = 0; i < 100; i++)
      tick(a, b);
    assert(ub_stream_read(a, out, 65536) == -1 && errno == EAGAIN);
    assert(ub_stream_read(b, out, 65536) == -1 && errno == EAGAIN);
    for (unsigned i = 0; i < 10000 && (!a->read_done || !b->read_done); i++)
      tick(a, b);
    assert(ub_stream_read(a, out, 65536) == 65536 && out[0] == 'b');
    assert(ub_stream_read(b, out, 65536) == 65536 && out[0] == 'a');
  }
  for (unsigned i = 0; i < 100; i++)
    tick(a, b);
  assert(!ub_stream_tx_buffer_busy(a, ah) && !ub_stream_tx_buffer_busy(b, bh));
  free(out);
  assert(!ub_stream_destroy(a));
  assert(!ub_stream_destroy(b));
}
static void test_fin_disallows_new_read(void) {
  ub_stream *a, *b;
  pair(&a, &b);
  unsigned h;
  void *p;
  size_t cap;
  assert(!ub_stream_tx_buffer_acquire(a, 65536, &h, &p, &cap));
  memset(p, 0, 65536);
  assert(ub_stream_write_read_offer(a, h, 0, 65536, NULL) == 65536);
  for (unsigned i = 0; i < 30; i++)
    tick(a, b);
  b->fin_sent = 1; /* Simulate FIN crossing an already-in-flight peer offer. */
  char out[8];
  assert(ub_stream_read(b, out, sizeof(out)) == -1);
  assert(b->saved_errno == EPIPE && !b->read_active);
  ub_stream_destroy(a);
  ub_stream_destroy(b);
}
static void test_fork_cancels_mutable_target(void) {
  ub_stream *a, *b;
  pair(&a, &b);
  unsigned h;
  void *p;
  size_t cap;
  assert(!ub_stream_tx_buffer_acquire(a, 65536, &h, &p, &cap));
  memset(p, 0, 65536);
  assert(ub_stream_write_read_offer(a, h, 0, 65536, NULL) == 65536);
  for (unsigned i = 0; i < 30; i++)
    tick(a, b);
  void *dst = ready_block(65536);
  assert(ub_stream_read_registered(b, dst, 65536, NULL) < 0 && errno == EAGAIN);
  pid_t child = fork();
  assert(child >= 0);
  if (!child)
    _exit(0);
  int status;
  assert(waitpid(child, &status, 0) == child && WIFEXITED(status));
  for (unsigned i = 0; i < 10000 && !b->saved_errno; i++) {
    ub_stream_progress(a);
    ub_stream_progress(b);
  }
  assert(b->saved_errno == ESTALE && b->read_ack == 0);
  assert(ub_stream_read_registered(b, dst, 65536, NULL) < 0);
  ub_registered_free(dst);
  ub_stream_destroy(a);
  ub_stream_destroy(b);
}
int main(void) {
  setenv("KV_URMA_READ_RENDEZVOUS", "1", 1);
  setenv("KV_URMA_TX_POOL_CHUNKS", "2", 1);
  setenv("KV_URMA_TX_POOL_CHUNK_BYTES", "131072", 1);
  setenv("KV_URMA_OBJECT_POOL_MOCK", "1", 1);
  setenv("KV_URMA_OBJECT_POOL_MIB", "16", 1);
  test_transfer(0, 0, 0);
  test_transfer(1, 0, 0);
  test_transfer(1, 1, 0);
  test_transfer(0, 0, 1);
  test_transfer(1, 0, 1);
  test_transfer(1, 1, 1);
  ub_stats stats;
  ub_stream_get_stats(&stats);
  assert(stats.read_offers_tx == 6 && stats.read_direct_bytes == 131072 &&
         stats.read_fallback_bytes == 131072);
  test_bidirectional_reservation();
  test_fin_disallows_new_read();
  test_fork_cancels_mutable_target();
  puts("stream READ offer: prefix ordering, CQ/ACK ownership, direct/fallback, "
       "pending free, FIN passed");
}
