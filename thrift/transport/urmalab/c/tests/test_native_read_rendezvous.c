/* SPDX-License-Identifier: BSD-3-Clause
 * Native READ ownership/WR doubles. No hardware performance claim. */
#define main existing_context_tests
#include "test_native_context.c"
#undef main
static ub_provider *read_provider;
static unsigned read_posts, read_arms, read_acks, read_event;
static int read_error, read_unknown, read_small_limit;
static urma_status_t read_query(urma_device_t *dev, urma_device_attr_t *attr) {
  urma_status_t r = mock_query(dev, attr);
  attr->dev_cap.max_jfs_sge = 5;
  attr->dev_cap.max_write_size = attr->dev_cap.max_read_size =
      UB_WRITE_MAX_PAYLOAD + UB_FRAME_HEADER;
  if (read_small_limit)
    attr->dev_cap.max_read_size = 4096;
  return r;
}
static urma_target_seg_t *read_register(urma_context_t *ctx,
                                        urma_seg_cfg_t *cfg) {
  assert(ctx && cfg->va && cfg->len);
  assert(cfg->flag.bs.access == URMA_ACCESS_LOCAL_ONLY ||
         cfg->flag.bs.access == URMA_ACCESS_READ ||
         cfg->flag.bs.access == (URMA_ACCESS_READ | URMA_ACCESS_WRITE));
  urma_target_seg_t *seg = calloc(1, sizeof(*seg));
  assert(seg);
  seg->urma_ctx = ctx;
  seg->seg.ubva.va = cfg->va;
  seg->seg.len = cfg->len;
  seg->seg.attr.bs.access = cfg->flag.bs.access;
  seg->seg.attr.bs.token_policy = cfg->flag.bs.token_policy;
  seg->seg.token_id = 41;
  return seg;
}
static urma_target_seg_t *read_import(urma_context_t *ctx, urma_seg_t *seg,
                                      urma_token_t *token, uint64_t address,
                                      urma_import_seg_flag_t flags) {
  assert(ctx && seg && token && !address);
  assert(flags.bs.access == URMA_ACCESS_READ ||
         flags.bs.access == (URMA_ACCESS_READ | URMA_ACCESS_WRITE));
  urma_target_seg_t *out = calloc(1, sizeof(*out));
  assert(out);
  out->seg = *seg;
  out->urma_ctx = ctx;
  return out;
}
static urma_status_t read_unimport(urma_target_seg_t *seg) {
  free(seg);
  return URMA_SUCCESS;
}
static urma_status_t read_arm(urma_jfc_t *queue, bool solicited) {
  assert(queue && !solicited);
  if (read_provider && queue == read_provider->tx_jfc)
    read_arms++;
  return URMA_SUCCESS;
}
static int read_wait(urma_jfce_t *jfce, uint32_t count, int timeout,
                     urma_jfc_t **out) {
  assert(jfce && count && !timeout && out);
  if (read_provider && jfce == read_provider->read_jfce && read_event) {
    out[0] = read_provider->tx_jfc;
    read_event = 0;
    return 1;
  }
  return 0;
}
static void read_ack(urma_jfc_t **queues, uint32_t *counts, uint32_t n) {
  assert(read_provider && n == 1 && *queues == read_provider->tx_jfc &&
         *counts == 1);
  read_acks++;
}
static urma_status_t read_post(urma_jetty_t *jetty, urma_jfs_wr_t *wr,
                               urma_jfs_wr_t **bad) {
  ub_provider *p = read_provider;
  assert(p && jetty == p->jetty && wr && !wr->next && bad);
  assert(wr->opcode == URMA_OPC_READ && wr->flag.bs.complete_enable &&
         wr->flag.bs.comp_order && !wr->flag.bs.inline_flag);
  assert(wr->rw.src.num_sge == 1 && wr->rw.dst.num_sge == 1);
  assert(wr->rw.src.sge->tseg == p->read_remote_segment);
  assert(wr->rw.src.sge->tseg->seg.attr.bs.access == URMA_ACCESS_READ);
  assert(wr->rw.src.sge->len == wr->rw.dst.sge->len);
  assert(wr->rw.dst.sge->tseg == p->write_segment ||
         wr->rw.dst.sge->tseg != p->segment);
  assert(read_arms > read_posts++);
  if (read_error) {
    *bad = read_unknown ? NULL : wr;
    return URMA_EAGAIN;
  }
  memcpy((void *)(uintptr_t)wr->rw.dst.sge->addr,
         (const void *)(uintptr_t)wr->rw.src.sge->addr, wr->rw.src.sge->len);
  return URMA_SUCCESS;
}
static void read_setup(void) {
  api.query_device = read_query;
  api.register_seg = read_register;
  api.import_seg = read_import;
  api.unimport_seg = read_unimport;
  api.post_jetty_send_wr = read_post;
  api.rearm_jfc = read_arm;
  api.wait_jfc = read_wait;
  api.ack_jfc = read_ack;
}
static ub_provider *read_create(void) {
  ub_config c = config();
  c.data_mode = UB_DATA_WRITE;
  c.frame_size = 8192;
  c.credit_mode = UB_CREDIT_PIGGYBACK;
  ub_provider *p = create(&c);
  read_provider = p;
  assert(p->read_jfce && p->tx_jfc->jfc_cfg.jfce == p->read_jfce);
  assert(p->frame_header_size == 64 && p->tx_pool_capacity == 4097 &&
         p->tx_pool_stride == 8192);
  assert(p->read_segment->seg.ubva.va ==
         (uintptr_t)ub_provider_tx_pool_data(p, 0));
  assert(p->read_segment->seg.len == 16384 &&
         p->read_segment->seg.attr.bs.access == URMA_ACCESS_READ);
  unsigned char wire[64], invalid[64];
  assert(!ub_provider_read_window(p, wire));
  assert(get32(wire + 8) == 4097 && get32(wire + 12) == 2);
  memcpy(invalid, wire, sizeof(wire));
  put32(invalid + 12, 0);
  assert(ub_provider_import_read_window(p, invalid) == -1 &&
         !p->read_import_ready);
  assert(!ub_provider_import_read_window(p, wire));
  assert(p->read_peer_stride == 8192 && p->read_peer_capacity == 4097);
  assert(ub_provider_import_read_window(p, wire) == -1);
  urma_import_seg_flag_t flags = {0};
  flags.bs.access = URMA_ACCESS_READ;
  p->read_remote_segment = read_import(p->context, &p->read_peer_segment,
                                       &p->read_peer_token, 0, flags);
  atomic_store(&p->connect_state, 1);
  memset(&separate_poll, 0, sizeof(separate_poll));
  separate_poll.provider = p;
  separate_poll.enabled = 1;
  api.poll_jfc = poll_separate;
  int fds[4];
  assert(ub_provider_fds(p, fds, 2) == -1);
  assert(ub_provider_fds(p, fds, 4) == 3 && fds[2] == p->read_jfce->fd);
  memset(ub_provider_tx_pool_data(p, 1), 0x79, p->tx_pool_capacity);
  return p;
}
static void read_complete(ub_provider *p, unsigned slot, size_t length) {
  enqueue_separate(p, 1, slot);
  read_event = 1;
  ub_completion completions[8];
  assert(ub_provider_poll(p, completions, 8,
                          UB_PROVIDER_EVENT_READ_COMPLETION) == 1);
  assert(completions[0].slot == slot && !completions[0].receive &&
         completions[0].length == length);
  assert(!p->tx_posted[slot] && !p->tx_is_read[slot] && !p->tx_outstanding &&
         read_acks);
}
static void read_offer_completion(ub_provider *p, unsigned prefix, int valid) {
  unsigned char *record = ub_provider_rx(p, 0);
  memset(record, 0, p->frame_header_size + 20u + 1024u);
  record[5] = 2;
  record[36] = (unsigned char)(p->frame_header_size >> 8);
  record[37] = (unsigned char)p->frame_header_size;
  put32(record + 32, 4096);
  put32(record + p->frame_header_size + 16, prefix);
  p->write_notify_prepost = 0;
  p->write_active[0] = 0;
  p->rx_posted[0] = 1;
  enqueue_separate(p, 0, 0);
  separate_poll.queue[0][separate_poll.end[0] - 1].opcode =
      URMA_CR_OPC_WRITE_WITH_IMM;
  ub_completion out[8];
  int count = ub_provider_poll(p, out, 8, 0);
  if (valid) {
    assert(count == 1 && out[0].receive && out[0].slot == 0);
    assert(out[0].length == p->frame_header_size + 20u + prefix);
    assert(out[0].length != p->frame_header_size + 4096);
  } else {
    assert(count == -1);
  }
}
static void read_limit_rejected(void) {
  read_setup();
  read_small_limit = 1;
  ub_config c = config();
  c.data_mode = UB_DATA_WRITE;
  c.frame_size = 8192;
  c.credit_mode = UB_CREDIT_PIGGYBACK;
  char error[256];
  ub_provider *p = ub_provider_create(&c, NULL, NULL, error, sizeof(error), 1);
  assert(!p || atomic_load(&p->connect_state) < 0);
  assert(strstr(error, "max_read_size"));
  read_small_limit = 0;
  if (p)
    destroy(p);
}
static void read_offer_invalid(void) {
  read_setup();
  ub_provider *p = read_create();
  read_offer_completion(p, 1025, 0);
  ub_provider_peer_quiesced(p);
  destroy(p);
}
static void read_contract(void) {
  read_setup();
  ub_provider *p = read_create();
  read_offer_completion(p, 47, 1);
  size_t capacity;
  void *base = NULL;
  for (unsigned i = 0; !base && i < 1000; i++) {
    base = ub_registered_alloc(4096, &capacity);
    if (!base)
      usleep(1000);
  }
  assert(base && capacity >= 4096);
  ub_registered_span span;
  while (ub_registered_pin(base, 4096, p->context, &span)) {
    assert(errno == EAGAIN);
    usleep(1000);
  }
  unsigned before = read_posts;
  assert(ub_provider_read(p, 0, 2, 0, &span, 100) == -1);
  assert(ub_provider_read(p, 0, 1, 4090, &span, 8) == -1);
  assert(ub_provider_read(p, 0, 1, 0, &span, 4097) == -1);
  assert(read_posts == before);
  assert(!ub_provider_read(p, 0, 1, 97, &span, 4000));
  assert(((unsigned char *)base)[3999] == 0x79);
  assert(ub_provider_read(p, 0, 1, 0, &span, 100) == -1);
  /* A previous WRITE can use the arm before the pending READ completes. */
  ub_completion stale[8];
  unsigned old_arms = read_arms;
  read_event = 1;
  assert(ub_provider_poll(p, stale, 8, UB_PROVIDER_EVENT_READ_COMPLETION) == 0);
  assert(read_arms == old_arms + 1 && p->tx_is_read[0]);
  read_complete(p, 0, 4000);
  p->write_active[3] = 1;
  assert(!ub_provider_read_scratch(p, 1, 1, 0, 3, 4097));
  assert(((unsigned char *)ub_provider_rx(p, 3))[p->frame_header_size + 4096] ==
         0x79);
  read_complete(p, 1, 4097);
  assert(ub_provider_read_scratch(p, 1, 1, 0, 4, 100) == -1);
  read_error = 1;
  assert(ub_provider_read(p, 2, 1, 0, &span, 100) == -1 && !p->tx_posted[2]);
  read_unknown = 1;
  assert(ub_provider_read(p, 2, 1, 0, &span, 100) == -2 && p->tx_posted[2]);
  read_error = read_unknown = 0;
  assert(cleanup_once(p) == -1 && errno == EBUSY && p->read_segment &&
         p->arena);
  ub_registered_free(
      base); /* Logical free must not invalidate in-flight destination. */
  ub_registered_pool_stats stats;
  ub_registered_pool_get_stats(&stats);
  assert(stats.dma_pins == 1);
  ub_provider_peer_quiesced(p);
  assert(!cleanup_once(p));
  ub_registered_unpin(&span);
  atomic_store(&p->retire_state, 1);
  assert(!ub_provider_destroy(p));
}
int main(void) {
  assert(!setenv("KV_URMA_READ_RENDEZVOUS", "1", 1));
  assert(!setenv("KV_URMA_TX_POOL_CHUNKS", "2", 1));
  assert(!setenv("KV_URMA_TX_POOL_CHUNK_BYTES", "4097", 1));
  assert(!setenv("KV_URMA_OBJECT_POOL_MIB", "8", 1));
  run_with_policy(read_limit_rejected, 0, 1);
  run_with_policy(read_contract, 0, 1);
  run_with_policy(read_offer_invalid, 0, 1);
  puts("native READ: read-only source, padded chunk bounds, pinned target, "
       "scratch fallback, independent CQ wake, uncertain retirement passed");
  return 0;
}
