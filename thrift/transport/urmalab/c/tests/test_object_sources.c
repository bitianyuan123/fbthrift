/* SPDX-License-Identifier: BSD-3-Clause
 * Real stream framing and source lifetime, with DMA/CQ API doubles. */
#define main existing_hotpath_tests
#include "test_stream_hotpaths.c"
#undef main

static int context_cookie;
static unsigned source_sge_cap = 5;
static unsigned source_context_queries, reject_context_on_query;
static int postpone_retire;
static ub_provider *guarded_provider;
static unsigned guarded_retire_calls;
int __real_ub_provider_retire(ub_provider *);
int __wrap_ub_provider_retire(ub_provider *provider) {
  if (provider == guarded_provider)
    guarded_retire_calls++;
  return postpone_retire ? 0 : __real_ub_provider_retire(provider);
}
static unsigned source_frames, source_fragments, reject_source,
    uncertain_source;
static void *register_source(void *cookie, void *base, size_t bytes) {
  assert(cookie == &context_cookie && base && bytes);
  return base;
}
static int unregister_source(void *cookie, void *segment) {
  assert(cookie == &context_cookie && segment);
  return 0;
}
static int source_healthy(void *cookie) { return cookie == &context_cookie; }
int __wrap_ub_provider_source_supported(ub_provider *p) {
  (void)p;
  return source_sge_cap >= 2;
}
unsigned __wrap_ub_provider_source_sge_capacity(ub_provider *p) {
  (void)p;
  return source_sge_cap >= 2 ? source_sge_cap : 0;
}
void *__wrap_ub_provider_source_context(ub_provider *p) {
  (void)p;
  if (++source_context_queries == reject_context_on_query)
    return NULL;
  return &context_cookie;
}
int __wrap_ub_provider_send_batch(ub_provider *p, const ub_send_request *r,
                                  unsigned count) {
  if (reject_source) {
    reject_source = 0;
    errno = EAGAIN;
    return -1;
  }
  for (unsigned i = 0; i < count; ++i) {
    unsigned segments = 0;
    size_t end = 0;
    if (r[i].external_count)
      source_frames++;
    for (unsigned j = 0; j < r[i].external_count; ++j) {
      const ub_registered_span *span = r[i].external_source[j];
      assert(!ub_registered_validate(span, &context_cookie));
      assert(r[i].external_offset[j] >= 40);
      assert(r[i].external_offset[j] + span->length <= r[i].length);
      segments += (r[i].external_offset[j] != end) + 1;
      end = r[i].external_offset[j] + span->length;
      memcpy((char *)ub_provider_tx(p, r[i].slot) + r[i].external_offset[j],
             span->data, span->length);
      source_fragments++;
    }
    if (r[i].external_count)
      assert(segments + (end != r[i].length) <= source_sge_cap);
    assert(!__wrap_ub_provider_send(p, r[i].slot, r[i].length));
    if (uncertain_source) {
      uncertain_source = 0;
      errno = EIO;
      return -2;
    }
  }
  return 0;
}
typedef struct object_source {
  void *data;
  size_t capacity;
  unsigned refs, retained, released;
  pthread_t callback_owner;
} object_source;
static void retain_object(void *v) {
  object_source *o = v;
  assert(o->refs && pthread_equal(o->callback_owner, pthread_self()));
  o->refs++;
  o->retained++;
}
static void release_object(void *v) {
  object_source *o = v;
  assert(o->refs && pthread_equal(o->callback_owner, pthread_self()));
  o->refs--;
  o->released++;
  if (!o->refs)
    ub_registered_free(o->data);
}
static object_source new_object(size_t bytes) {
  object_source o = {.refs = 1, .callback_owner = pthread_self()};
  for (unsigned i = 0; i < 2000; ++i) {
    o.data = ub_registered_alloc(bytes, &o.capacity);
    if (o.data)
      break;
    usleep(1000);
  }
  assert(o.data && o.capacity >= bytes);
  for (size_t i = 0; i < bytes; ++i)
    ((unsigned char *)o.data)[i] = (unsigned char)(i * 71 + i / 251);
  return o;
}
static void source_pair(ub_stream **a, ub_stream **b) {
  native_shape = expose_fds = direct_events = 1;
  peer_count = 0;
  memset(peers, 0, sizeof(peers));
  send_failure = 0;
  defer_tx = 1;
  int fd[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
  ub_config c;
  ub_config_default(&c);
  c.frame_size = 65536;
  c.slots = 16;
  c.tx_post_batch = 16;
  c.credit_mode = UB_CREDIT_PIGGYBACK;
  *a = ub_stream_create(fd[0], 0, &c, NULL, 0);
  *b = ub_stream_create(fd[1], 1, &c, NULL, 0);
  assert(*a && *b);
  drive(*a, *b);
  assert((*a)->established && (*b)->established);
}
static void close_sources(ub_stream *a, ub_stream *b) {
  for (unsigned i = 0; i < peer_count; ++i) {
    if (peers[i].fd >= 0)
      close(peers[i].fd);
  }
  ub_stream_destroy(a);
  ub_stream_destroy(b);
  peer_count = 0;
}
static void mixed_body_lifetime(size_t body) {
  ub_stream *a, *b;
  source_pair(&a, &b);
  object_source objects[] = {new_object(body), new_object(body)};
  char prefix[16];
  snprintf(prefix, sizeof(prefix), "$%zu\r\n", body);
  const char trailer[] = "\r\n";
  struct iovec iov[] = {{(void *)prefix, 8},     {objects[0].data, body},
                        {(void *)trailer, 2},    {(void *)prefix, 8},
                        {objects[1].data, body}, {(void *)trailer, 2}};
  ub_source_ref refs[6] = {0};
  refs[1] = (ub_source_ref){&objects[0], retain_object, release_object};
  refs[4] = (ub_source_ref){&objects[1], retain_object, release_object};
  size_t total = 2 * (body + 10);
  unsigned char expected[2 * 65546], received[2 * 65546];
  size_t offset = 0;
  for (unsigned i = 0; i < 6; ++i) {
    memcpy(expected + offset, iov[i].iov_base, iov[i].iov_len);
    offset += iov[i].iov_len;
  }
  assert(offset == total);
  source_frames = source_fragments = 0;
  assert(ub_stream_writev_sources_ready(a, iov, refs, 6, NULL) ==
         (ssize_t)total);
  assert(a->sent_frames == (total + a->payload_size - 1) /
                               a->payload_size); /* Same ceil(bytes/payload), no
                                                    header/body WR inflation. */
  assert(source_frames == 2 && source_fragments == (body == 40000 ? 3 : 2));
  assert(objects[0].retained == 1 &&
         objects[1].retained == (body == 40000 ? 2 : 1));
  release_object(&objects[0]);
  release_object(&objects[1]); /* output/key refs may disappear */
  assert(objects[0].refs && objects[1].refs); /* DMA still owns both */
  drive(a, b);
  size_t got = 0;
  while (got < total) {
    ssize_t n = ub_stream_read(b, received + got, total - got);
    assert(n > 0);
    got += (size_t)n;
  }
  assert(!memcmp(expected, received, total));
  finish_tx(0);
  drive(a, b);
  assert(!objects[0].refs && !objects[1].refs);
  ub_registered_pool_stats st;
  ub_registered_pool_get_stats(&st);
  assert(!st.dma_pins);
  close_sources(a, b);
}
static void rejected_and_uncertain(void) {
  for (unsigned uncertain = 0; uncertain < 2; ++uncertain) {
    ub_stream *a, *b;
    source_pair(&a, &b);
    object_source object = new_object(65536);
    struct iovec iov = {object.data, 65536};
    ub_source_ref ref = {&object, retain_object, release_object};
    if (uncertain)
      uncertain_source = 1;
    else
      reject_source = 1;
    assert(ub_stream_writev_sources_ready(a, &iov, &ref, 1, NULL) == -1);
    if (uncertain) {
      assert(a->saved_errno && object.refs > 1);
      release_object(&object);
      assert(object.refs); /* uncertain provider result retains whole batch */
    } else {
      assert(!a->saved_errno && object.refs == 1 &&
             object.retained == object.released);
      release_object(&object);
    }
    close_sources(a, b); /* mocked retire proves no future DMA */
    assert(object.refs == 0);
    ub_registered_pool_stats st;
    ub_registered_pool_get_stats(&st);
    assert(!st.dma_pins);
  }
}
static void ordinary_writev_copies(void) {
  ub_stream *a, *b;
  source_pair(&a, &b);
  object_source object = new_object(8192);
  struct iovec iov = {object.data, 8192};
  unsigned char expected[8192];
  memcpy(expected, object.data, sizeof(expected));
  source_frames = source_fragments = 0;
  assert(ub_stream_writev(a, &iov, 1) == 8192);
  memset(object.data, 0, 8192);
  release_object(&object);
  assert(!source_frames && !source_fragments);
  drive(a, b);
  unsigned char received[8192];
  assert(ub_stream_read(b, received, sizeof(received)) == sizeof(received));
  assert(!memcmp(received, expected, sizeof(received)));
  finish_tx(0);
  drive(a, b);
  close_sources(a, b);
}

typedef struct source_thread_case {
  ub_stream *a, *b;
  object_source *object;
  unsigned active;
  size_t reclaimed;
} source_thread_case;
static void *create_source_pair(void *opaque) {
  source_thread_case *c = opaque;
  source_pair(&c->a, &c->b);
  return NULL;
}
static void *probe_other_thread(void *opaque) {
  source_thread_case *c = opaque;
  struct iovec iov = {c->object->data, 8192};
  ub_source_ref ref = {c->object, retain_object, release_object};
  if (c->active) {
    unsigned ready = 0x1357;
    assert(ub_stream_progress_ready_events(c->a, 0, &ready) == -1);
    assert(errno == EPERM && ready == 0x1357);
    assert(ub_stream_errno(c->a) == EPERM);
    char error[128];
    assert(ub_stream_destroy_ex(c->a, error, sizeof(error)) == -1);
    assert(errno == EPERM && strstr(error, "another thread"));
  } else {
    /* No live source leases: ordinary serialized progress can hand off. */
    assert(!ub_stream_progress_ready_events(c->a, 0, NULL));
  }
  /* The callback binding persists even once all earlier CQEs completed. */
  assert(ub_stream_writev_sources_ready(c->a, &iov, &ref, 1, NULL) == -1);
  assert(errno == EPERM);
  if (!c->active)
    assert(ub_stream_write(c->a, "ok", 2) == 2);
  return NULL;
}
static void source_thread_binding(void) {
  source_thread_case c = {0};
  pthread_t thread;
  /* A real initialization worker must not become the callback owner. */
  assert(!pthread_create(&thread, NULL, create_source_pair, &c));
  assert(!pthread_join(thread, NULL));
  assert(!c.a->source_owner_set);
  object_source object = new_object(8192);
  c.object = &object;
  struct iovec iov = {object.data, 8192};
  ub_source_ref ref = {&object, retain_object, release_object};
  assert(ub_stream_writev_sources_ready(c.a, &iov, &ref, 1, NULL) == 8192);
  assert(c.a->source_owner_set && c.a->source_pins == 1);
  assert(pthread_equal(c.a->source_owner, pthread_self()));
  finish_tx(
      0); /* A completion is ready; the wrong thread must not release it. */
  c.active = 1;
  assert(!pthread_create(&thread, NULL, probe_other_thread, &c));
  assert(!pthread_join(thread, NULL));
  assert(object.refs == 2 && object.released == 0);
  drive(c.a, c.b);
  assert(object.refs == 1 && object.released == 1 && !c.a->source_pins);
  c.active = 0;
  assert(!pthread_create(&thread, NULL, probe_other_thread, &c));
  assert(!pthread_join(thread, NULL));
  assert(object.refs == 1 && object.retained == 1);
  finish_tx(0); /* Ordinary copied write was legal on the other thread. */
  drive(c.a, c.b);
  release_object(&object);
  close_sources(c.a, c.b);
}
static void *reap_other_thread(void *opaque) {
  source_thread_case *c = opaque;
  unsigned before = guarded_retire_calls;
  c->reclaimed = ub_stream_reap_quarantine(8);
  /* Not even provider retirement is attempted for a foreign source owner. */
  assert(guarded_retire_calls == before);
  return NULL;
}
static void source_thread_quarantine(void) {
  assert(!ub_stream_quarantine_bytes());
  source_thread_case c = {0};
  source_pair(&c.a, &c.b);
  object_source object = new_object(8192);
  struct iovec iov = {object.data, 8192};
  ub_source_ref ref = {&object, retain_object, release_object};
  assert(ub_stream_writev_sources_ready(c.a, &iov, &ref, 1, NULL) == 8192);
  release_object(&object); /* Only the DMA source lease now keeps it alive. */
  assert(object.refs == 1);
  guarded_provider = c.a->provider;
  guarded_retire_calls = 0;
  postpone_retire = 1;
  /* LIFO quarantine puts the source first, ordinary peer behind it. */
  assert(ub_stream_destroy(c.b) == -1 && errno == EBUSY);
  assert(ub_stream_destroy(c.a) == -1 && errno == EBUSY);
  assert(guarded_retire_calls == 1);
  postpone_retire = 0;
  for (unsigned i = 0; i < peer_count; ++i) {
    if (peers[i].fd >= 0)
      close(peers[i].fd);
    peers[i].fd = -1;
  }
  pthread_t thread;
  assert(!pthread_create(&thread, NULL, reap_other_thread, &c));
  assert(!pthread_join(thread, NULL));
  assert(c.reclaimed ==
         1); /* Source did not block ordinary stream retirement. */
  assert(object.refs == 1 && object.released == 1);
  ub_registered_pool_stats st;
  ub_registered_pool_get_stats(&st);
  assert(st.dma_pins == 1 && ub_stream_quarantine_bytes());
  /* Repeated foreign passes keep the lease and original callback thread. */
  assert(!pthread_create(&thread, NULL, reap_other_thread, &c));
  assert(!pthread_join(thread, NULL));
  assert(!c.reclaimed && object.refs == 1);
  assert(ub_stream_reap_quarantine(8) == 1);
  assert(guarded_retire_calls == 2 && !object.refs && object.released == 2);
  ub_registered_pool_get_stats(&st);
  assert(!st.dma_pins && !ub_stream_quarantine_bytes());
  guarded_provider = NULL;
  peer_count = 0;
}

/* Every layout fits in one frame except the real 64 KiB bulk shape. The
 * receiver checks bytes, while the send double checks the actual SGE count. */
static void mixed_sge_capacity(unsigned cap, unsigned layout,
                               int reject_second_pin) {
  source_sge_cap = cap;
  source_context_queries = 0;
  reject_context_on_query = reject_second_pin ? 2 : 0;
  ub_stream *a, *b;
  source_pair(&a, &b);
  size_t body = layout == 6 ? 65536 : 8192;
  object_source objects[] = {new_object(body), new_object(8192)};
  const char prefix[] = "HEADER!!", gap[] = "gap", tail[] = "\r\n";
  unsigned char copied[1024];
  memset(copied, 0x3d, sizeof(copied));
  struct iovec iov[6];
  ub_source_ref refs[6] = {0};
  unsigned count = 0;
  if (layout != 0)
    iov[count++] = (struct iovec){(void *)prefix, 8};
  refs[count] = (ub_source_ref){&objects[0], retain_object, release_object};
  iov[count++] = (struct iovec){objects[0].data, body};
  if (layout == 2 || layout == 4)
    iov[count++] = (struct iovec){(void *)gap, 3};
  if (layout >= 2 && layout <= 4) {
    refs[count] = (ub_source_ref){&objects[1], retain_object, release_object};
    iov[count++] = (struct iovec){objects[1].data, 8192};
  }
  if (layout == 5)
    iov[count++] = (struct iovec){copied, sizeof(copied)};
  if (layout == 1 || layout == 2 || layout == 5 || layout == 6)
    iov[count++] = (struct iovec){(void *)tail, 2};
  unsigned char expected[131072], received[131072];
  size_t total = 0;
  for (unsigned i = 0; i < count; i++) {
    memcpy(expected + total, iov[i].iov_base, iov[i].iov_len);
    total += iov[i].iov_len;
  }
  source_frames = source_fragments = 0;
  assert(ub_stream_writev_sources_ready(a, iov, refs, (int)count, NULL) ==
         (ssize_t)total);
  unsigned want = 0;
  if (cap >= 2) {
    if (layout == 0 || layout == 6)
      want = 1;
    else if (layout == 1 || layout == 5)
      want = cap >= 3;
    else if (layout == 2)
      want = cap >= 5 ? 2 : cap >= 3;
    else if (layout == 3)
      want = cap >= 3 ? 2 : 1;
    else if (layout == 4)
      want = cap >= 4 ? 2 : 1;
  }
  if (reject_second_pin) {
    assert(want == 2 && source_context_queries == 2);
    want--;
  }
  assert(source_fragments == want && source_frames == (want != 0));
  assert(objects[0].retained + objects[1].retained == want);
  assert(a->sent_frames == (total + a->payload_size - 1) / a->payload_size);
  release_object(&objects[0]);
  release_object(&objects[1]);
  drive(a, b);
  size_t got = 0;
  while (got < total) {
    ssize_t bytes = ub_stream_read(b, received + got, total - got);
    assert(bytes > 0);
    got += (size_t)bytes;
  }
  assert(!memcmp(expected, received, total));
  finish_tx(0);
  drive(a, b);
  assert(!objects[0].refs && !objects[1].refs && !a->source_pins);
  close_sources(a, b);
  reject_context_on_query = 0;
}

int main(void) {
  setenv("KV_URMA_OBJECT_POOL_MIB", "16", 1);
  ub_registered_backend backend = {&context_cookie, &context_cookie,
                                   register_source, unregister_source,
                                   source_healthy};
  assert(!ub_registered_pool_bind(&backend));
  mixed_body_lifetime(40000);
  mixed_body_lifetime(65536);
  rejected_and_uncertain();
  ordinary_writev_copies();
  source_thread_binding();
  source_thread_quarantine();
  const unsigned caps[] = {1, 2, 3, 4, 5};
  for (unsigned i = 0; i < sizeof(caps) / sizeof(caps[0]); ++i) {
    for (unsigned layout = 0; layout < 7; ++layout)
      mixed_sge_capacity(caps[i], layout, 0);
    if (caps[i] >= 2)
      rejected_and_uncertain();
  }
  mixed_sge_capacity(3, 3,
                     1); /* accepted source, then pin failure -> scratch */
  mixed_sge_capacity(5, 2,
                     1); /* prefix/source/gap/copy/tail preserves one WR */
  source_sge_cap = 5;
  puts("object sources: framing, two-body SGE, CQ lifetime, rejection, "
       "uncertainty, copy contract, thread-owned quarantine and bounded "
       "2..5-SGE layouts passed");
  return 0;
}
