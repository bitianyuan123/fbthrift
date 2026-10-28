/* SPDX-License-Identifier: BSD-3-Clause
 * Real stream state machine over the explicit TCP developer mock. Native
 * WRITE/DMA is separately covered by test_product_write API doubles. */
#include "ub_stream.c"
#include <assert.h>
#include <sys/wait.h>

static unsigned fixture_credit_mode = UB_CREDIT_PIGGYBACK;
static void turn(ub_stream *a, ub_stream *b) {
  assert(!ub_stream_progress(a));
  assert(!ub_stream_progress(b));
}
static void pair_create_slots(ub_stream **a, ub_stream **b, unsigned mode_a,
                              unsigned mode_b, unsigned slots) {
  int fd[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0, fd));
  ub_config c;
  ub_config_default(&c);
  c.data_mode = mode_a;
  c.tp_type = UB_TP_CTP;
  c.slots = slots;
  c.credit_mode = fixture_credit_mode;
  c.tx_post_batch = slots < 16 ? slots : 16;
  c.rx_post_batch = slots < 16 ? slots : 16;
  char error[256];
  *a = ub_stream_create(fd[0], 0, &c, error, sizeof(error));
  assert(*a);
  c.data_mode = mode_b;
  *b = ub_stream_create(fd[1], 1, &c, error, sizeof(error));
  assert(*b);
}
static void pair_create(ub_stream **a, ub_stream **b, unsigned mode_a,
                        unsigned mode_b) {
  pair_create_slots(a, b, mode_a, mode_b, 2);
}
static void connected(ub_stream *a, ub_stream *b) {
  for (unsigned i = 0; i < 10000 && (!a->established || !b->established); i++)
    turn(a, b);
  assert(a->established && b->established);
  ub_protocol_info info;
  assert(!ub_stream_get_protocol(a, &info) && info.data_mode == UB_DATA_WRITE &&
         info.wire_version == 4 && info.payload_size == 65520 &&
         info.header_size == 56);
}
static void transfer(ub_stream *a, ub_stream *b, size_t size) {
  unsigned char *source = malloc(size), *target = malloc(size);
  assert(source && target);
  for (size_t i = 0; i < size; i++)
    source[i] = (unsigned char)(i * 17 + i / 256);
  size_t sent = 0, received = 0;
  for (unsigned turns = 0; turns < 100000 && received < size; turns++) {
    turn(a, b);
    if (sent < size) {
      ssize_t n = ub_stream_write(a, source + sent, size - sent);
      if (n > 0)
        sent += (size_t)n;
      else
        assert(errno == EAGAIN);
    }
    ssize_t n = ub_stream_read(b, target + received,
                               size - received > 8192 ? 8192 : size - received);
    if (n > 0)
      received += (size_t)n;
    else
      assert(n == -1 && errno == EAGAIN);
  }
  assert(sent == size && received == size && !memcmp(source, target, size));
  assert(a->sent_frames == (size + 65519) / 65520);
  assert(b->received_frames == a->sent_frames && b->consumed_bytes == size);
  free(source);
  free(target);
}
static void graceful(ub_stream *a, ub_stream *b) {
  ub_stream_begin_close(a, 1);
  ub_stream_begin_close(b, 1);
  for (unsigned i = 0; i < 100000 && (!ub_stream_close_complete(a) ||
                                      !ub_stream_close_complete(b));
       i++)
    turn(a, b);
  assert(ub_stream_close_complete(a) && ub_stream_close_complete(b));
  assert(a->fin_sent && a->fin_acked && b->fin_sent && b->fin_acked);
  assert(!ub_stream_destroy(a) && !ub_stream_destroy(b));
}
/* Same 16 ordinary 64 KiB RESP replies, identical total bytes and two
 * application writev calls. Count real stream frames, not a copied ceil model.
 * This mock checks framing/credit/contents, not native DMA performance. */
static void pipeline_batch(unsigned slots, int align, unsigned expected_frames) {
  ub_stream *a, *b;
  pair_create_slots(&a, &b, UB_DATA_WRITE, UB_DATA_WRITE, slots);
  connected(a, b);
  const size_t value = 65536, reply = value + 10, size = 16 * reply;
  unsigned char *source = malloc(size), *target = malloc(size);
  assert(source && target);
  for (unsigned i = 0; i < 16; i++) {
    unsigned char *p = source + i * reply;
    memcpy(p, "$65536\r\n", 8);
    for (size_t j = 0; j < value; j++)
      p[8 + j] = (unsigned char)(i + j * 17);
    memcpy(p + 8 + value, "\r\n", 2);
  }
  size_t sent = 0, received = 0, writes = 0;
  for (unsigned turn_count = 0; turn_count < 100000 && received < size;
       turn_count++) {
    turn(a, b);
    if (sent < size) {
      size_t available = ub_stream_write_budget_hint(a);
      size_t cap = align ? ub_stream_write_batch_hint(a, 1048576)
                         : (available < 1048576 ? available : 1048576);
      if (cap) {
        size_t n = size - sent < cap ? size - sent : cap;
        struct iovec v[3] = {{source + sent, 1},
                            {source + sent + 1, n - 2},
                            {source + sent + n - 1, 1}};
        assert(n >= 2);
        ssize_t accepted = ub_stream_writev(a, v, 3);
        assert(accepted == (ssize_t)n);
        sent += n;
        writes++;
      }
    }
    ssize_t n = ub_stream_read(b, target + received, size - received);
    if (n > 0)
      received += (size_t)n;
    else
      assert(n == -1 && errno == EAGAIN);
  }
  assert(sent == size && received == size && !memcmp(source, target, size));
  assert(writes == 2 && a->sent_frames == expected_frames &&
         b->received_frames == expected_frames && b->consumed_bytes == size);
  printf("WRITE pipeline: slots=%u aligned=%d bytes=%zu calls=%zu frames=%u\n",
         slots, align, size, writes, expected_frames);
  free(source);
  free(target);
  graceful(a, b);
}
static void mismatched_mode(void) {
  ub_stream *a, *b;
  pair_create(&a, &b, UB_DATA_WRITE, UB_DATA_SEND);
  for (unsigned i = 0; i < 1000 && !a->saved_errno && !b->saved_errno; i++) {
    (void)ub_stream_progress(a);
    (void)ub_stream_progress(b);
  }
  assert(a->saved_errno || b->saved_errno);
  assert(!a->established && !b->established && !a->sent_bytes &&
         !b->sent_bytes);
  ub_stream_begin_close(a, 0);
  ub_stream_begin_close(b, 0);
  (void)ub_stream_progress(a);
  (void)ub_stream_progress(b);
  assert(!ub_stream_destroy(a) && !ub_stream_destroy(b));
}
/* The local cap must consume slot credits independently of the large target
 * byte window. Holding two short frames must block a third target overwrite. */
static void local_post_cap(unsigned cap, int registered_source, unsigned credit_mode) {
  const unsigned frame = 2097152, slots = 2;
    unsigned extension = credit_mode == UB_CREDIT_PIGGYBACK ? 16 : 0;
    fixture_credit_mode = credit_mode;
  const size_t size = 1048624;
  char value[32]; snprintf(value, sizeof(value), "%u", cap);
  setenv("KV_URMA_DATA_MODE", "write", 1);
  setenv("KV_URMA_WRITE_PAYLOAD_BYTES", "2097152", 1);
  setenv("KV_URMA_WRITE_POST_BYTES", value, 1);
  setenv("KV_URMA_TX_POOL_CHUNKS", "2", 1);
  setenv("KV_URMA_TX_POOL_CHUNK_BYTES", "2097152", 1);
  ub_stream *a, *b;
  pair_create_slots(&a, &b, UB_DATA_WRITE, UB_DATA_WRITE, slots);
  for (unsigned i = 0; i < 10000 && (!a->established || !b->established); i++) turn(a,b);
  assert(a->established && b->established);
  ub_protocol_info protocol; ub_write_post_info policy;
  assert(!ub_stream_get_protocol(a, &protocol));
  assert(!ub_stream_get_write_post(a, &policy));
  unsigned payload = cap ? cap - extension : frame - extension;
  assert(protocol.payload_size == frame - extension && a->in_capacity == frame + 40);
  assert(policy.data_mode == UB_DATA_WRITE && policy.requested_bytes == cap &&
         policy.effective_payload_bytes == payload && policy.negotiated_payload_bytes == frame - extension);
  assert(a->peer_slot_grant == slots && a->peer_byte_grant == (uint64_t)slots * (frame - extension));
  assert(ub_stream_write_budget_hint(a) == (size_t)slots * payload);
  assert(ub_stream_write_batch_hint(a, payload + 17) == payload);
  unsigned buffer = 0; size_t capacity = 0; void *memory = NULL;
  unsigned char *source, *target = malloc(size);
  if (registered_source) {
    assert(!ub_stream_tx_buffer_acquire(a, size, &buffer, &memory, &capacity));
    assert(capacity == frame);
    source = memory;
  } else source = malloc(size);
  assert(source && target);
  for (size_t i = 0; i < size; i++) source[i] = (unsigned char)(i * 37 + i / 113);
  size_t sent = 0, received = 0;
  ssize_t first = registered_source ? ub_stream_write_registered_ready(a, buffer, 0, size, NULL)
                                   : ub_stream_write(a, source, size);
  assert(first == (ssize_t)(size < (size_t)slots * payload ? size : (size_t)slots * payload));
  sent = (size_t)first;
  if (registered_source) assert(ub_stream_tx_buffer_busy(a, buffer) == 1);
  if (sent < size) {
    for (unsigned i = 0; i < 10000 && b->rx_count < slots; i++) turn(a,b);
    assert(b->rx_count == slots && a->sent_frames == slots);
    assert(a->peer_byte_grant > sent && a->peer_slot_grant == slots);
    assert(!ub_stream_write_budget_hint(a));
    assert(ub_stream_write(a, source + sent, 1) == -1 && errno == EAGAIN);
    assert(ub_stream_read(b, target, payload - 1) == (ssize_t)payload - 1);
    received = payload - 1;
    for (unsigned i=0;i<8;i++) turn(a,b);
    assert(a->peer_slot_grant == slots); /* Partial consume grants no slot. */
    assert(ub_stream_read(b, target + received, 1) == 1); received++;
    for (unsigned i = 0; i < 10000 && a->peer_slot_grant == slots; i++) turn(a,b);
    assert(a->peer_slot_grant == slots + 1);
    assert(a->peer_byte_grant == (uint64_t)slots * (frame - extension) + payload);
    assert(ub_stream_write_budget_hint(a) == payload);
  }
  for (unsigned i = 0; i < 100000 && received < size; i++) {
    turn(a,b);
    if (sent < size) {
      ssize_t n = registered_source ? ub_stream_write_registered_ready(a, buffer, sent, size - sent, NULL)
                                   : ub_stream_write(a, source + sent, size - sent);
      if (n > 0) sent += (size_t)n; else assert(errno == EAGAIN);
    }
    ssize_t n = ub_stream_read(b, target + received, size - received);
    if (n > 0) received += (size_t)n; else assert(n == -1 && errno == EAGAIN);
  }
  assert(sent == size && received == size && !memcmp(source,target,size));
  assert(a->sent_frames == (size + payload - 1) / payload && b->received_frames == a->sent_frames);
  assert(b->consumed_bytes == size);
  for (unsigned i = 0; i < 10000 && a->tx_busy_count; i++) turn(a,b);
  assert(!a->tx_busy_count);
  if (registered_source) {
    assert(!ub_stream_tx_buffer_busy(a, buffer));
    assert(!ub_stream_tx_buffer_release(a, buffer));
  } else free(source);
  free(target);
  printf("WRITE local cap: window=%u cap=%u registered=%d frames=%llu bytes=%zu, short-slot credits passed\n",
         frame, cap, registered_source, (unsigned long long)a->sent_frames, size);
  graceful(a,b);
  unsetenv("KV_URMA_WRITE_PAYLOAD_BYTES"); unsetenv("KV_URMA_WRITE_POST_BYTES");
  unsetenv("KV_URMA_TX_POOL_CHUNKS"); unsetenv("KV_URMA_TX_POOL_CHUNK_BYTES");
  setenv("KV_URMA_DATA_MODE", "send", 1);
  fixture_credit_mode = UB_CREDIT_PIGGYBACK;
}
static void local_post_asymmetric(void) {
  int fd[2]; char error[256]; ub_config c;
  assert(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0, fd));
  ub_config_default(&c); c.data_mode = UB_DATA_WRITE; c.tp_type = UB_TP_CTP;
  c.credit_mode = UB_CREDIT_PIGGYBACK; c.slots = 2;
  c.write_payload_bytes = 2097152;
  setenv("KV_URMA_DATA_MODE", "write", 1);
  setenv("KV_URMA_WRITE_POST_BYTES", "2097152", 1);
  ub_stream *a = ub_stream_create(fd[0],0,&c,error,sizeof(error)); assert(a);
  c.write_payload_bytes = 65536;
  setenv("KV_URMA_WRITE_POST_BYTES", "4096", 1);
  ub_stream *b = ub_stream_create(fd[1],1,&c,error,sizeof(error)); assert(b);
  for (unsigned i=0;i<10000 && (!a->established || !b->established);i++) turn(a,b);
  assert(a->established && b->established);
  ub_write_post_info x,y;
  assert(!ub_stream_get_write_post(a,&x) && !ub_stream_get_write_post(b,&y));
  assert(x.requested_bytes == 2097152 && x.effective_payload_bytes == 65520);
  assert(y.requested_bytes == 4096 && y.effective_payload_bytes == 4080);
  assert(x.negotiated_payload_bytes == y.negotiated_payload_bytes && x.negotiated_payload_bytes == 65520);
  /* Admission grants are negotiated capacity, never either local split cap. */
  assert(a->byte_grant == 131040 && b->byte_grant == 131040);
  transfer(a,b,65537);
  unsigned char tx[9001],rx[9001]; size_t sent=0,got=0;
  for (size_t i=0;i<sizeof(tx);i++)tx[i]=(unsigned char)(i*23);
  for (unsigned i=0;i<10000 && got<sizeof(tx);i++) {
    turn(a,b);
    if(sent<sizeof(tx)) {ssize_t n=ub_stream_write(b,tx+sent,sizeof(tx)-sent);if(n>0)sent+=(size_t)n;else assert(errno==EAGAIN);}
    ssize_t n=ub_stream_read(a,rx+got,sizeof(rx)-got);if(n>0)got+=(size_t)n;else assert(errno==EAGAIN);
  }
  assert(sent==sizeof(tx) && got==sizeof(rx) && !memcmp(tx,rx,sizeof(tx)) && b->sent_frames==3);
  pid_t pid=fork();assert(pid>=0);
  if(!pid) {ub_write_post_info saved={99,98,97,96};assert(ub_stream_get_write_post(a,&saved)==-1 && errno==ECHILD && saved.data_mode==99 && saved.effective_payload_bytes==97);_exit(0);}
  int status;assert(waitpid(pid,&status,0)==pid && WIFEXITED(status) && !WEXITSTATUS(status));
  graceful(a,b);
  unsetenv("KV_URMA_WRITE_POST_BYTES");setenv("KV_URMA_DATA_MODE","send",1);
  puts("WRITE local cap: asymmetric split, smaller peer clamp, fork-safe snapshot passed");
}

static void local_post_invalid(void) {
  ub_resource_config r; char error[160];
  const char *bad[] = {"", "1", "4095", "2097153", "-1", "64k"};
  setenv("KV_URMA_DATA_MODE", "write", 1);
  for (unsigned i=0;i<sizeof(bad)/sizeof(*bad);i++) {
    setenv("KV_URMA_WRITE_POST_BYTES", bad[i], 1);
    assert(ub_resource_config_read(&r,error,sizeof(error)) == -1 && errno == EINVAL);
  }
  setenv("KV_URMA_WRITE_POST_BYTES", "4096", 1);
  assert(!ub_resource_config_read(&r,error,sizeof(error)) && r.write_post_bytes == 4096);
  setenv("KV_URMA_DATA_MODE", "send", 1);
  assert(ub_resource_config_read(&r,error,sizeof(error)) == -1 && errno == EINVAL);
  setenv("KV_URMA_WRITE_POST_BYTES", "0", 1);
  assert(!ub_resource_config_read(&r,error,sizeof(error)) && !r.write_post_bytes);
  unsetenv("KV_URMA_WRITE_POST_BYTES");
}

int main(void) {
  alarm(10);
  setenv("KV_URMA_RX_CQ_MODE", "owner", 1);
  setenv("KV_URMA_RX_REPLACE", "0", 1);
  setenv("KV_URMA_RX_WORKER_SPIN_US", "0", 1);
  setenv("KV_URMA_DATA_MODE", "send", 1);
  ub_stream *a, *b;
  pair_create(&a, &b, UB_DATA_WRITE, UB_DATA_WRITE);
  connected(a, b);
  transfer(a, b, 2 * 65536 + 777);
  transfer(b, a, 3 * 65536 + 23);
  graceful(a, b);
  mismatched_mode();
  pipeline_batch(32, 0, 18);
  pipeline_batch(32, 1, 17);
  pipeline_batch(16, 1, 17);
  local_post_invalid();
  local_post_asymmetric();
  local_post_cap(0, 1, UB_CREDIT_PIGGYBACK);
  local_post_cap(65536, 0, UB_CREDIT_PIGGYBACK);
  local_post_cap(65536, 1, UB_CREDIT_PIGGYBACK);
  local_post_cap(262144, 1, UB_CREDIT_PIGGYBACK);
  local_post_cap(2097152, 1, UB_CREDIT_PIGGYBACK);
  local_post_cap(65536, 1, UB_CREDIT_TCP);
  puts("product WRITE stream: negotiation, large frames, partial reads, "
       "bounded credit, mode mismatch and graceful FIN passed");
  return 0;
}
