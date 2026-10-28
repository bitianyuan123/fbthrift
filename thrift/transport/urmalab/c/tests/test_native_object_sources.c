/* SPDX-License-Identifier: BSD-3-Clause
 * Production provider with API doubles: mixed LOCAL_ONLY source SGEs preserve
 * one SEND/WRITE WR per stream frame. This does not model hardware DMA. */
#define main existing_context_tests
#include "test_native_context.c"
#undef main
static unsigned source_cap = 5, source_returned = 5, reject_above, jetty_calls,
                posts;
static ub_provider *source_provider;
static ub_send_request expected_request;
static unsigned expected_sge;
static int reject_post, unknown_post;
static urma_status_t source_query(urma_device_t *dev,
                                  urma_device_attr_t *attr) {
  urma_status_t r = mock_query(dev, attr);
  attr->dev_cap.max_jfs_sge = source_cap;
  return r;
}
static urma_jetty_t *source_jetty(urma_context_t *ctx, urma_jetty_cfg_t *cfg) {
  jetty_calls++;
  if (reject_above && cfg->jfs_cfg.max_sge > reject_above) {
    errno = ENOTSUP;
    return NULL;
  }
  urma_jetty_t *jetty = mock_create_jetty(ctx, cfg);
  /* Providers may report more than the requested capacity; caller must clamp.
   */
  jetty->jetty_cfg.jfs_cfg.max_sge = source_returned;
  return jetty;
}
static urma_status_t source_post(urma_jetty_t *jetty, urma_jfs_wr_t *wr,
                                 urma_jfs_wr_t **bad) {
  ub_provider *p = source_provider;
  assert(jetty == p->jetty && !wr->next);
  assert(wr->flag.bs.complete_enable && wr->flag.bs.comp_order);
  assert(wr->opcode == (p->write_mode ? URMA_OPC_WRITE_IMM : URMA_OPC_SEND));
  urma_sg_t sg = p->write_mode ? wr->rw.src : wr->send.src;
  assert(sg.num_sge == expected_sge);
  unsigned source_index = 0;
  size_t length = 0;
  for (unsigned i = 0; i < sg.num_sge; i++) {
    urma_sge_t *s = &sg.sge[i];
    assert(s->len);
    if (source_index < expected_request.external_count &&
        expected_request.external_offset[source_index] == length) {
      const ub_registered_span *span =
          expected_request.external_source[source_index++];
      assert(s->addr == (uintptr_t)span->data && s->len == span->length &&
             s->tseg == span->segment);
      assert(s->tseg != p->segment &&
             !ub_registered_validate(span, p->context));
    } else {
      assert(s->addr ==
                 (uintptr_t)ub_provider_tx(p, expected_request.slot) + length &&
             s->tseg == p->segment);
    }
    length += s->len;
  }
  assert(source_index == expected_request.external_count &&
         length == expected_request.length);
  if (p->write_mode) {
    assert(wr->rw.dst.num_sge == 1 &&
           wr->rw.dst.sge->tseg == p->write_remote_segment);
    assert(wr->rw.dst.sge->len == length &&
           wr->rw.notify_data == p->write_tx_sequence);
  }
  posts++;
  if (reject_post) {
    *bad = unknown_post ? NULL : wr;
    return URMA_EAGAIN;
  }
  return URMA_SUCCESS;
}
static void source_setup(void) {
  assert(!setenv("KV_URMA_OBJECT_POOL_MIB", "8", 1));
  api.query_device = source_query;
  api.create_jetty = source_jetty;
  api.post_jetty_send_wr = source_post;
}
static ub_provider *source_create(void) {
  ub_config c = config();
  c.credit_mode = UB_CREDIT_PIGGYBACK;
  ub_provider *p = create(&c);
  atomic_store(&p->connect_state, 1);
  source_provider = p;
  memset(&separate_poll, 0, sizeof(separate_poll));
  separate_poll.provider = p;
  separate_poll.enabled = 1;
  api.poll_jfc = poll_separate;
  return p;
}
static void *source_allocate(size_t bytes) {
  void *base = NULL;
  size_t capacity;
  for (unsigned i = 0; !base && i < 2000; i++) {
    base = ub_registered_alloc(bytes, &capacity);
    if (!base)
      usleep(1000);
  }
  assert(base && capacity >= bytes);
  memset(base, 0x7b, capacity);
  return base;
}
static void source_pin(void *base, size_t bytes, ub_registered_span *span) {
  for (unsigned i = 0; i < 2000; i++) {
    if (!ub_registered_pin(base, bytes, source_provider->context, span))
      return;
    assert(errno == EAGAIN);
    usleep(1000);
  }
  assert(!"pin stalled");
}
static void complete(ub_provider *p) {
  enqueue_separate(p, 1, expected_request.slot);
  ub_completion out[4];
  assert(ub_provider_poll(p, out, 4, 0) == 1 && !out[0].receive &&
         !p->tx_outstanding);
}
static void test_sources(void) {
  source_setup();
  ub_provider *p = source_create();
  assert(ub_provider_source_supported(p));
  assert(ub_provider_source_context(p) == p->context);
  void *a = source_allocate(100), *b = source_allocate(200);
  ub_registered_span sa, sb;
  source_pin(a, 100, &sa);
  source_pin(b, 200, &sb);
  expected_request = (ub_send_request){.slot = 0,
                                       .length = 369,
                                       .external_count = 2,
                                       .external_source = {&sa, &sb},
                                       .external_offset = {64, 167}};
  if (source_cap == 2)
    expected_request = (ub_send_request){.slot = 0,
                                         .length = 164,
                                         .external_count = 1,
                                         .external_source = {&sa},
                                         .external_offset = {64}};
  else if (source_cap == 3) {
    expected_request.length = 364;
    expected_request.external_offset[1] = 164;
  }
  unsigned count = posts;
  for (unsigned test = 0; test < 7; test++) {
    ub_send_request bad = expected_request;
    ub_registered_span invalid = sa;
    switch (test) {
    case 0:
      bad.external_count = 3;
      break;
    case 1:
      bad.external_offset[0] = 55;
      break; /* piggyback header must remain in scratch */
    case 2:
      if (bad.external_count == 1)
        bad.external_offset[0] = bad.length;
      else
        bad.external_offset[1] = 100;
      break;
    case 3:
      bad.length = 300;
      break;
    case 4:
      bad.registered_buffer = 1;
      break;
    case 5:
      invalid.context = &device;
      bad.external_source[0] = &invalid;
      break;
    default:
      invalid.generation++;
      bad.external_source[0] = &invalid;
      break;
    }
    assert(ub_provider_send_batch(p, &bad, 1) == -1 && !p->tx_posted[0] &&
           posts == count);
  }
  memset(ub_provider_tx(p, 0), 0x19, p->stride);
  expected_sge = source_cap;
  assert(!ub_provider_send_batch(p, &expected_request, 1));
  assert(((unsigned char *)ub_provider_tx(p, 0))[64] ==
         0x19); /* no source copy into scratch */
  complete(p);
  p->write_mode = 1;
  p->write_peer_stride = p->stride;
  p->write_peer_slots = p->slots;
  urma_target_seg_t remote = {0};
  p->write_remote_segment = &remote;
  p->write_peer_segment.ubva.va = 0x1000000;
  assert(!ub_provider_send_batch(p, &expected_request, 1));
  complete(p);
  assert(p->write_tx_sequence == 1);
  p->write_mode = 0;
  p->write_remote_segment = NULL;
  /* Reset opcode as WRITE is negotiated once in production; this fixture
   * switches only to cover the exact SGE path without another pool context. */
  p->tx_wr[0].opcode = URMA_OPC_SEND;
  expected_request = (ub_send_request){.slot = 0,
                                       .length = 164,
                                       .external_count = 1,
                                       .external_source = {&sa},
                                       .external_offset = {64}};
  expected_sge = 2;
  reject_post = 1;
  assert(ub_provider_send_batch(p, &expected_request, 1) == -1 &&
         !p->tx_posted[0]);
  assert(!ub_registered_validate(
      &sa, p->context)); /* caller owns lease even on rejection */
  reject_post = 0;
  assert(!ub_provider_send_batch(p, &expected_request, 1));
  complete(p);
  /* No external fields: original copied source resets SGE segment/address. */
  expected_request = (ub_send_request){.slot = 0, .length = 128};
  expected_sge = 1;
  assert(!ub_provider_send_batch(p, &expected_request, 1));
  complete(p);
  expected_request = (ub_send_request){.slot = 0,
                                       .length = 164,
                                       .external_count = 1,
                                       .external_source = {&sa},
                                       .external_offset = {64}};
  expected_sge = 2;
  reject_post = unknown_post = 1;
  assert(ub_provider_send_batch(p, &expected_request, 1) == -2 &&
         p->tx_posted[0]);
  assert(!ub_registered_validate(
      &sa, p->context)); /* uncertain acceptance cannot release caller pins */
  reject_post = unknown_post = 0;
  destroy(p);
  assert(!ub_registered_validate(
      &sa, sa.context)); /* source registration outlives connection */
  ub_registered_free(a);
  ub_registered_free(b);
  ub_registered_unpin(&sa);
  ub_registered_unpin(&sb);
}
static uint64_t capability_count(const ub_stats *st, unsigned cap) {
  switch (cap) {
  case 2:
    return st->native_object_source_sge_2_connections;
  case 3:
    return st->native_object_source_sge_3_connections;
  case 4:
    return st->native_object_source_sge_4_connections;
  case 5:
    return st->native_object_source_sge_5_connections;
  default:
    return st->native_object_source_unsupported_connections;
  }
}
static void test_caps(void) {
  source_setup();
  struct {
    unsigned advertised, returned, reject_above, effective, creates;
  } cases[] = {{1, 5, 0, 0, 1}, {2, 5, 0, 2, 1}, {3, 5, 0, 3, 1},
               {5, 4, 0, 4, 1}, {5, 2, 0, 2, 1}, {5, 1, 0, 0, 1},
               {5, 5, 2, 2, 2}, {5, 5, 1, 0, 3}, {3, 3, 2, 2, 2},
               {8, 8, 0, 5, 1}};
  for (unsigned mode = 0; mode < sizeof(cases) / sizeof(cases[0]); mode++) {
    source_cap = cases[mode].advertised;
    source_returned = cases[mode].returned;
    reject_above = cases[mode].reject_above;
    unsigned before = jetty_calls;
    ub_stats old, now;
    ub_provider_get_stats(&old);
    ub_provider *p = source_create();
    unsigned cap = cases[mode].effective;
    assert(ub_provider_source_sge_capacity(p) == cap);
    assert(ub_provider_source_supported(p) == (cap != 0));
    assert(jetty_calls == before + cases[mode].creates);
    ub_provider_get_stats(&now);
    assert(capability_count(&now, cap) == capability_count(&old, cap) + 1);
    void *a = source_allocate(100), *b = source_allocate(200);
    ub_registered_span sa, sb;
    source_pin(a, 100, &sa);
    source_pin(b, 200, &sb);
    ub_send_request over = {.slot = 0,
                            .length = 369,
                            .external_count = 2,
                            .external_source = {&sa, &sb},
                            .external_offset = {64, 167}};
    if (cap < 5) {
      unsigned count = posts;
      assert(ub_provider_send_batch(p, &over, 1) == -1 && errno == EINVAL);
      assert(posts == count && !p->tx_posted[0]);
    }
    expected_request = (ub_send_request){.slot = 0,
                                         .length = 164,
                                         .external_count = 1,
                                         .external_source = {&sa},
                                         .external_offset = {64}};
    if (!cap) {
      assert(ub_provider_send_batch(p, &expected_request, 1) == -1);
    } else {
      expected_sge = 2;
      assert(!ub_provider_send_batch(p, &expected_request, 1));
      complete(p);
    }
    expected_request = (ub_send_request){.slot = 0, .length = 128};
    expected_sge = 1;
    assert(!ub_provider_send_batch(p, &expected_request, 1));
    complete(p);
    destroy(p);
    ub_provider_get_stats(&old);
    assert(capability_count(&old, cap) == capability_count(&now, cap));
    ub_registered_free(a);
    ub_registered_free(b);
    ub_registered_unpin(&sa);
    ub_registered_unpin(&sb);
  }
}
static void test_pool_disabled(void) {
  assert(!setenv("KV_URMA_OBJECT_POOL_MIB", "0", 1));
  api.query_device = source_query;
  api.create_jetty = source_jetty;
  api.post_jetty_send_wr = source_post;
  ub_provider *p = source_create();
  assert(!ub_provider_source_sge_capacity(p));
  ub_stats st;
  ub_provider_get_stats(&st);
  for (unsigned cap = 0; cap <= 5; ++cap)
    assert(!capability_count(&st, cap));
  destroy(p);
}
static void test_sources_two(void) {
  source_cap = 2;
  test_sources();
}
static void test_sources_three(void) {
  source_cap = 3;
  test_sources();
}

int main(void) {
  run_with_policy(test_sources, 0, 1);
  run_with_policy(test_sources_two, 0, 1);
  run_with_policy(test_sources_three, 0, 1);
  run_with_policy(test_caps, 0, 1);
  run_with_policy(test_pool_disabled, 0, 1);
  puts("native object sources: bounded 2/3/5-SGE SEND/WRITE, exact framing, "
       "validation, lifetime and capability fallback passed");
  return 0;
}
