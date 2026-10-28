/* SPDX-License-Identifier: BSD-3-Clause
 * API doubles exercise native contracts; they do not emulate UB hardware. */
#define _GNU_SOURCE
#include <sys/types.h>
#include <unistd.h>
static int observed_native_read_fd = -1;
static unsigned observed_native_read_calls;
static int observed_native_read_errno;
static ssize_t observed_native_read(int fd, void *buffer, size_t size);
#define read observed_native_read
#include "ub_provider_native.c"
#undef read
static ssize_t observed_native_read(int fd, void *buffer, size_t size) {
  if (fd == observed_native_read_fd) {
    observed_native_read_calls++;
    if (observed_native_read_errno) {
      errno = observed_native_read_errno;
      observed_native_read_errno = 0;
      return -1;
    }
  }
  return read(fd, buffer, size);
}
#include <assert.h>
#include <signal.h>
#include <sys/epoll.h>
#include <sys/wait.h>

static ub_stats native_snapshot(void) {
  ub_stats stats = {.connections_started = 12345};
  ub_provider_get_stats(&stats);
  assert(stats.connections_started ==
         12345); /* Provider leaves stream counters alone. */
  return stats;
}

static pthread_mutex_t test_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t test_cond = PTHREAD_COND_INITIALIZER;
static atomic_uint events_acked, delete_calls, event_read_calls;
static _Atomic urma_async_event_type_t test_event_type = URMA_EVENT_JFR_LIMIT;
static int event_write_fd, fail_delete;
static urma_jfr_t *event_jfr;
static urma_jfc_t *event_jfc;
static ub_provider *connect_provider;
static urma_status_t test_get_event(urma_context_t *context,
                                    urma_async_event_t *event) {
  unsigned char byte;
  event_read_calls++;
  if (read(context->async_fd, &byte, 1) != 1)
    return URMA_FAIL;
  pthread_mutex_lock(&test_lock);
  memset(event, 0, sizeof(*event));
  event->urma_ctx = context;
  event->event_type = test_event_type;
  if (event->event_type == URMA_EVENT_JFC_ERR)
    event->element.jfc = event_jfc;
  else
    event->element.jfr = event_jfr;
  pthread_mutex_unlock(&test_lock);
  return 0;
}
static void test_ack_event(urma_async_event_t *event) {
  if (event->event_type == URMA_EVENT_JFC_ERR)
    assert(event->element.jfc == event_jfc);
  else
    assert(event->element.jfr == event_jfr);
  pthread_mutex_lock(&test_lock);
  events_acked++;
  pthread_cond_broadcast(&test_cond);
  pthread_mutex_unlock(&test_lock);
}
static urma_status_t test_delete_jfr(urma_jfr_t *jfr) {
  delete_calls++;
  if (fail_delete)
    return URMA_EAGAIN;
  unsigned char bytes[65] = {0};
  pthread_mutex_lock(&test_lock);
  assert(write(event_write_fd, bytes, sizeof(bytes)) == sizeof(bytes));
  while (events_acked < sizeof(bytes))
    pthread_cond_wait(&test_cond, &test_lock);
  pthread_mutex_unlock(&test_lock);
  free(jfr);
  return 0;
}
static urma_status_t test_delete_context(urma_context_t *context) {
  close(context->async_fd);
  free(context);
  return 0;
}
static ub_provider *fake_provider(void);
static void reset_shared_contexts(void) {
  for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
    struct ub_shared_context *shared = &shared_contexts[i];
    assert(!shared->refs && !shared->providers);
    atomic_store_explicit(&shared->stop, 1, memory_order_release);
    if (shared->async_started)
      assert(!pthread_join(shared->thread, NULL));
    if (shared->context)
      test_delete_context(shared->context);
    memset(shared, 0, sizeof(*shared));
  }
}
static void wait_event_acks(unsigned count) {
  struct timespec until;
  assert(!clock_gettime(CLOCK_REALTIME, &until));
  until.tv_sec += 2;
  pthread_mutex_lock(&test_lock);
  while (events_acked < count)
    assert(!pthread_cond_timedwait(&test_cond, &test_lock, &until));
  pthread_mutex_unlock(&test_lock);
}
static void emit_test_event(void) {
  unsigned char byte = 0;
  pthread_mutex_lock(&test_lock);
  assert(write(event_write_fd, &byte, 1) == 1);
  pthread_mutex_unlock(&test_lock);
}
static void wait_async_statistics(uint64_t expected) {
  for (unsigned i = 0; i < 1000; i++) {
    if (native_snapshot().native_async_events >= expected)
      return;
    struct timespec pause = {.tv_nsec = 1000000};
    nanosleep(&pause, NULL);
  }
  assert(!"async statistics did not publish");
}
static int await_retire(ub_provider *p) {
  int ret;
  for (unsigned i = 0; i < 1000; i++) {
    ret = ub_provider_retire(p);
    if (ret)
      return ret;
    struct timespec pause = {0, 1000000};
    nanosleep(&pause, NULL);
  }
  assert(!"retirement stuck");
  return 0;
}
static urma_device_t priority_device = {.type = URMA_TRANSPORT_UB};
static urma_device_attr_t priority_attr;
static unsigned context_calls, jetty_calls;
static int observed_priority, successful_creation, physical_device;
static urma_status_t test_init(urma_init_attr_t *config) {
  (void)config;
  return URMA_SUCCESS;
}
static urma_status_t test_uninit(void) { return URMA_SUCCESS; }
static urma_device_t *test_get_device(char *name) {
  assert(!strcmp(name, "test-udma") || !strcmp(name, "bonding_test") ||
         !strcmp(name, "custom_agg"));
  physical_device = !strcmp(name, "test-udma");
  return &priority_device;
}
static urma_status_t test_query_device(urma_device_t *device,
                                       urma_device_attr_t *attr) {
  assert(device == &priority_device);
  *attr = priority_attr;
  return URMA_SUCCESS;
}
static urma_context_t *test_create_context(urma_device_t *device,
                                           uint32_t eid_index) {
  assert(device == &priority_device && eid_index == 7);
  context_calls++;
  urma_context_t *context = calloc(1, sizeof(*context));
  assert(context);
  int fd[2];
  assert(!pipe2(fd, O_NONBLOCK | O_CLOEXEC));
  context->async_fd = fd[0];
  context->aggr_mode = URMA_AGGR_MODE_STANDALONE;
  event_write_fd = fd[1];
  return context;
}
static urma_jfce_t *test_create_jfce(urma_context_t *context) {
  (void)context;
  urma_jfce_t *jfce = calloc(1, sizeof(*jfce));
  assert(jfce);
  jfce->fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
  assert(jfce->fd >= 0);
  return jfce;
}
static urma_status_t test_delete_jfce(urma_jfce_t *jfce) {
  close(jfce->fd);
  free(jfce);
  return URMA_SUCCESS;
}
static urma_jfc_t *test_create_jfc(urma_context_t *context,
                                   urma_jfc_cfg_t *cfg) {
  (void)context;
  urma_jfc_t *jfc = calloc(1, sizeof(*jfc));
  assert(jfc);
  jfc->jfc_cfg = *cfg;
  event_jfc = jfc;
  return jfc;
}
static urma_status_t test_delete_jfc(urma_jfc_t *jfc) {
  free(jfc);
  return URMA_SUCCESS;
}
static int test_wait_jfc(urma_jfce_t *jfce, uint32_t count, int timeout,
                         urma_jfc_t **jfc) {
  (void)jfce;
  (void)count;
  (void)timeout;
  (void)jfc;
  return 0;
}
static int test_poll_jfc(urma_jfc_t *jfc, int count, urma_cr_t *cr) {
  (void)jfc;
  (void)count;
  (void)cr;
  return 0;
}
static urma_jfr_t *test_create_jfr(urma_context_t *context,
                                   urma_jfr_cfg_t *cfg) {
  (void)context;
  event_jfr = calloc(1, sizeof(*event_jfr));
  assert(event_jfr);
  event_jfr->jfr_cfg = *cfg;
  return event_jfr;
}
static urma_jetty_t *test_create_jetty(urma_context_t *context,
                                       urma_jetty_cfg_t *cfg) {
  (void)context;
  jetty_calls++;
  observed_priority = cfg->jfs_cfg.priority;
  assert(cfg->jfs_cfg.trans_mode == URMA_TM_RC);
  assert(cfg->jfs_cfg.flag.bs.order_type == URMA_OL);
  assert(!cfg->jfs_cfg.flag.bs.multi_path);
  if (successful_creation) {
    urma_jetty_t *jetty = calloc(1, sizeof(*jetty));
    assert(jetty);
    jetty->jetty_cfg = *cfg;
    return jetty;
  }
  /* Capture the actual creation request, then fail before any DMA resources
   * exist. */
  errno = ENOSPC;
  return NULL;
}
static urma_target_seg_t *test_register_seg(urma_context_t *context,
                                            urma_seg_cfg_t *cfg) {
  assert(context && cfg->len && cfg->va);
  urma_target_seg_t *segment = calloc(1, sizeof(*segment));
  assert(segment);
  return segment;
}
static urma_status_t test_unregister_seg(urma_target_seg_t *segment) {
  free(segment);
  return URMA_SUCCESS;
}
static urma_status_t test_initial_recv(urma_jetty_t *jetty, urma_jfr_wr_t *wr,
                                       urma_jfr_wr_t **bad) {
  assert(jetty && wr->src.num_sge == 1 && wr->src.sge->len);
  (void)bad;
  return URMA_SUCCESS;
}
static urma_status_t test_initial_rearm(urma_jfc_t *jfc, bool solicited_only) {
  assert(jfc && !solicited_only);
  return URMA_SUCCESS;
}
static void retire_created_provider(ub_provider *p);
static void reset_capabilities(void);
static urma_status_t test_modify_jetty(urma_jetty_t *jetty,
                                       urma_jetty_attr_t *attr);
static int test_flush_jetty(urma_jetty_t *jetty, int count, urma_cr_t *cr);
static urma_status_t test_delete_jetty(urma_jetty_t *jetty);
static void setup_creation_api(void) {
  reset_shared_contexts();
  library = &api;
  library_complete = 1;
  assert(!library_refs);
  api.init = test_init;
  api.uninit = test_uninit;
  api.get_device_by_name = test_get_device;
  api.query_device = test_query_device;
  api.create_context = test_create_context;
  api.delete_context = test_delete_context;
  api.get_async_event = test_get_event;
  api.ack_async_event = test_ack_event;
  api.create_jfce = test_create_jfce;
  api.delete_jfce = test_delete_jfce;
  api.create_jfc = test_create_jfc;
  api.delete_jfc = test_delete_jfc;
  api.wait_jfc = test_wait_jfc;
  api.poll_jfc = test_poll_jfc;
  api.create_jfr = test_create_jfr;
  api.delete_jfr = test_delete_jfr;
  api.create_jetty = test_create_jetty;
  api.modify_jetty = test_modify_jetty;
  api.flush_jetty = test_flush_jetty;
  api.delete_jetty = test_delete_jetty;
  api.register_seg = test_register_seg;
  api.unregister_seg = test_unregister_seg;
  api.post_jetty_recv_wr = test_initial_recv;
  api.rearm_jfc = test_initial_rearm;
  context_calls = jetty_calls = events_acked = delete_calls = 0;
  observed_priority = -1;
  fail_delete = 0;
}
static ub_provider *fake_provider(void) {
  setup_creation_api();
  reset_capabilities();
  int previous_success = successful_creation;
  successful_creation = 1;
  ub_config config = {
      .device = "test-udma", .eid_index = 7, .slots = 2, .frame_size = 64};
  char message[256] = {0};
  ub_provider *p =
      ub_provider_create(&config, NULL, NULL, message, sizeof(message), 0);
  successful_creation = previous_success;
  assert(p && !message[0] && !atomic_load(&p->connect_state));
  connect_provider = p;
  return p;
}
static void reclaim_quarantined_provider(ub_provider *p) {
  /* API doubles own no DMA; explicitly reclaim their intentionally retained
   * closure after checking that production refused unsafe destruction. */
  if (p->worker_started && !p->worker_joined)
    assert(!pthread_join(p->worker, NULL));
  context_release(p);
  free(p->jetty);
  free(p->target);
  free(p->jfr);
  free(p->jfc);
  free(p->tx_jfc);
  if (p->jfce)
    test_delete_jfce(p->jfce);
  free(p->segment);
  if (p->arena)
    munmap(p->arena, p->arena_size);
  if (p->acquired)
    library_release();
  if (p->notifyfd >= 0)
    close(p->notifyfd);
  free(p);
}
static void test_creation(int expected, const char *capability) {
  ub_stats before = native_snapshot();
  setup_creation_api();
  ub_config config = {
      .device = "test-udma", .eid_index = 7, .slots = 8, .frame_size = 16384};
  char message[256];
  ub_provider *p =
      ub_provider_create(&config, NULL, NULL, message, sizeof(message), 0);
  assert(p && atomic_load(&p->connect_state) == (successful_creation ? 0 : -1));
  if (expected < 0) {
    assert(!context_calls && !jetty_calls);
    assert(errno == ENOTSUP);
    if (capability) {
      assert(strstr(message, capability));
      assert(strstr(message, "reported="));
      assert(strstr(message, "required>=") ||
             strstr(message, "required_mask="));
    } else {
      assert(strstr(message, "no device priority mapped exclusively to RTP"));
    }
  } else {
    assert(context_calls == 1 && jetty_calls == 1 &&
           observed_priority == expected);
    if (!successful_creation)
      assert(strstr(message, "urma_create_jetty"));
  }
  ub_stats after = native_snapshot();
  assert(after.native_create_attempts == before.native_create_attempts + 1);
  assert(after.native_create_successes ==
         before.native_create_successes + successful_creation);
  assert(after.native_create_errors ==
         before.native_create_errors + !successful_creation);
  /* Receive paths are not selected until import/bind has succeeded. */
  assert(after.native_rx_posted_wr == before.native_rx_posted_wr);
  if (successful_creation)
    retire_created_provider(p);
  else {
    assert(await_retire(p) == 1);
    assert(!ub_provider_destroy(p));
  }
  if (expected >= 0)
    close(event_write_fd);
  assert(!library_refs);
}
static void reset_capabilities(void) {
  memset(&priority_attr, 0, sizeof(priority_attr));
  urma_device_cap_t *cap = &priority_attr.dev_cap;
  cap->trans_mode = URMA_TM_RC;
  cap->rc_order_cap.bs.ol = cap->rc_tp_cap.bs.rtp = 1;
  cap->max_msg_size = 16384 + UB_FRAME_HEADER;
  cap->max_jfs_depth = cap->max_jfr_depth = 8;
  cap->max_jfc_depth = 32; /* Next power of two above slots * 2 + 4. */
  cap->max_jfs_sge = cap->max_jfr_sge = 1;
  cap->priority_info[0].tp_type.bs.rtp = 1;
}
static void test_capability_gates(void) {
  static const char *fields[] = {
      "trans_mode",    "rc_order_cap",  "rc_tp_cap",
      "max_msg_size",  "max_jfs_depth", "max_jfr_depth",
      "max_jfc_depth", "max_jfs_sge",   "max_jfr_sge"};
  for (unsigned i = 0; i < sizeof(fields) / sizeof(fields[0]); i++) {
    reset_capabilities();
    urma_device_cap_t *cap = &priority_attr.dev_cap;
    switch (i) {
    case 0:
      cap->trans_mode = URMA_TM_RM;
      break;
    case 1:
      cap->rc_order_cap.value = 0;
      cap->rc_order_cap.bs.ot =
          1; /* An explicit mask without OL is incompatible. */
      break;
    case 2:
      cap->rc_tp_cap.bs.rtp = 0;
      cap->rc_tp_cap.bs.ctp = 1;
      break;
    case 3:
      cap->max_msg_size--;
      break;
    case 4:
      cap->max_jfs_depth--;
      break;
    case 5:
      cap->max_jfr_depth--;
      break;
    case 6:
      cap->max_jfc_depth--;
      break;
    case 7:
      cap->max_jfs_sge = 0;
      break;
    case 8:
      cap->max_jfr_sge = 0;
      break;
    }
    test_creation(-1, fields[i]);
  }
  /* Either mask may be unreported, but actual creation must still request OL.
   */
  for (unsigned unreported = 0; unreported < 4; unreported++) {
    reset_capabilities();
    if (unreported & 1)
      priority_attr.dev_cap.rc_order_cap.value = 0;
    if (unreported & 2)
      priority_attr.dev_cap.rc_tp_cap.value = 0;
    test_creation(0,
                  NULL); /* Numeric capabilities exactly meet every boundary. */
  }
  for (unsigned missing = 0; missing < 3; missing++) {
    reset_capabilities();
    urma_device_cap_t *cap = &priority_attr.dev_cap;
    cap->rc_order_cap.value = cap->rc_tp_cap.value = 0;
    if (missing == 0) {
      cap->trans_mode = URMA_TM_RM;
      test_creation(-1, "trans_mode");
    } else if (missing == 1) {
      cap->priority_info[0].tp_type.value = 0;
      cap->priority_info[0].tp_type.bs.ctp = 1;
      test_creation(-1, NULL);
    } else {
      cap->max_jfc_depth--;
      test_creation(-1, "max_jfc_depth");
    }
  }
  reset_capabilities();
  priority_attr.dev_cap.rc_order_cap.value = 0;
  priority_attr.dev_cap.rc_tp_cap.value = 0;
  priority_attr.dev_cap.rc_tp_cap.bs.ctp = 1;
  test_creation(
      -1, "rc_tp_cap"); /* An explicit CTP-only report still excludes RTP. */
}
static void test_rtp_priorities(void) {
  reset_capabilities();
  urma_device_cap_t *cap = &priority_attr.dev_cap;
  for (unsigned i = 0; i < URMA_MAX_PRIORITY_CNT; i++)
    cap->priority_info[i].tp_type.bs.ctp = 1;
  cap->priority_info[0].tp_type.value = 0;
  cap->priority_info[0].tp_type.bs.rtp = 1;
  test_creation(0, NULL);
  cap->priority_info[0].tp_type.bs.ctp =
      1; /* Mixed RTP/CTP is not an exclusive RTP mapping. */
  cap->priority_info[5].tp_type.value = 0;
  cap->priority_info[5].tp_type.bs.rtp = 1;
  cap->priority_info[9].tp_type = cap->priority_info[5].tp_type;
  test_creation(5,
                NULL); /* Select the first eligible priority, not the last. */
  cap->priority_info[5].tp_type.value = cap->priority_info[9].tp_type.value = 0;
  test_creation(-1, NULL);
}
enum connect_case {
  CONNECT_VALID,
  CONNECT_IMPORT_FAILURE,
  CONNECT_BIND_FAILURE,
  CONNECT_RX_FAILURE,
  CONNECT_CASE_COUNT
};
static enum connect_case current_connect;
static unsigned import_calls, bind_calls, unbind_calls, unimport_calls,
    jetty_delete_calls, connect_rx_calls;
static urma_status_t test_bound_recv(urma_jetty_t *jetty, urma_jfr_wr_t *wr,
                                     urma_jfr_wr_t **bad) {
  assert(connect_provider && connect_provider->bound &&
         jetty == connect_provider->jetty);
  assert(wr->src.num_sge == 1 && wr->src.sge->len == connect_provider->stride);
  connect_rx_calls++;
  if (current_connect == CONNECT_RX_FAILURE && connect_rx_calls == 2) {
    *bad = wr;
    return URMA_ENOMEM;
  }
  return URMA_SUCCESS;
}
static urma_target_jetty_t *test_import_jetty(urma_context_t *context,
                                              urma_rjetty_t *remote,
                                              urma_token_t *token) {
  ub_provider *p = connect_provider;
  import_calls++;
  assert(context == p->context);
  assert(remote->trans_mode == URMA_TM_RC && remote->tp_type == p->tp_type &&
         remote->type == URMA_JETTY);
  assert(remote->flag.bs.order_type == URMA_OL &&
         remote->flag.bs.token_policy == URMA_TOKEN_PLAIN_TEXT);
  assert(!memcmp(remote->jetty_id.eid.raw, p->endpoint, 16));
  assert(remote->jetty_id.uasid == get32(p->endpoint + 16));
  assert(remote->jetty_id.id == get32(p->endpoint + 20));
  assert(token && token->token == get32(p->endpoint + 24));
  if (current_connect == CONNECT_IMPORT_FAILURE) {
    errno = ENOTSUP;
    return NULL;
  }
  urma_target_jetty_t *target = calloc(1, sizeof(*target));
  assert(target);
  return target;
}
static urma_status_t test_bind_jetty(urma_jetty_t *jetty,
                                     urma_target_jetty_t *target) {
  bind_calls++;
  assert(jetty == connect_provider->jetty &&
         target == connect_provider->target && target);
  return current_connect == CONNECT_BIND_FAILURE ? URMA_EINVAL : URMA_SUCCESS;
}
static urma_status_t test_modify_jetty(urma_jetty_t *jetty,
                                       urma_jetty_attr_t *attr) {
  assert(jetty == connect_provider->jetty && attr->mask == JETTY_STATE &&
         attr->state == URMA_JETTY_STATE_ERROR);
  return URMA_SUCCESS;
}
static int test_flush_jetty(urma_jetty_t *jetty, int count, urma_cr_t *cr) {
  assert(jetty == connect_provider->jetty && count > 0 && cr);
  /* Match liburma's public check, rather than accepting any buffer size. */
  if ((unsigned)count > jetty->jetty_cfg.jfs_cfg.depth)
    return -URMA_EINVAL;
  return 0;
}
static urma_status_t test_unbind_jetty(urma_jetty_t *jetty) {
  unbind_calls++;
  assert(jetty == connect_provider->jetty &&
         (current_connect == CONNECT_VALID ||
          current_connect == CONNECT_RX_FAILURE));
  return URMA_SUCCESS;
}
static urma_status_t test_delete_jetty(urma_jetty_t *jetty) {
  jetty_delete_calls++;
  assert(jetty == connect_provider->jetty && !connect_provider->bound);
  free(jetty);
  return URMA_SUCCESS;
}
static urma_status_t test_unimport_jetty(urma_target_jetty_t *target) {
  unimport_calls++;
  assert(target == connect_provider->target && !connect_provider->jetty);
  free(target);
  return URMA_SUCCESS;
}
static void retire_created_provider(ub_provider *p) {
  connect_provider = p;
  api.modify_jetty = test_modify_jetty;
  api.flush_jetty = test_flush_jetty;
  api.delete_jetty = test_delete_jetty;
  assert(await_retire(p) == 1);
  assert(!ub_provider_destroy(p));
  connect_provider = NULL;
}
static void test_creation_statistics(void) {
  ub_stats before = native_snapshot();
  ub_config invalid = {.device = "bonding0"};
  char message[256];
  assert(
      !ub_provider_create(&invalid, NULL, NULL, message, sizeof(message), 0));
  ub_stats after = native_snapshot();
  assert(after.native_create_attempts == before.native_create_attempts + 1);
  assert(after.native_create_errors == before.native_create_errors + 1);
  assert(after.native_create_successes == before.native_create_successes);
  reset_capabilities();
  successful_creation = 1;
  test_creation(0, NULL);
  successful_creation = 0;
}
static void test_connect_contract(void) {
  for (unsigned selection = 0; selection < 2 * CONNECT_CASE_COUNT;
       selection++) {
    unsigned mode = selection % CONNECT_CASE_COUNT;
    ub_stats before = native_snapshot();
    events_acked = delete_calls = 0;
    import_calls = bind_calls = unbind_calls = unimport_calls =
        jetty_delete_calls = connect_rx_calls = 0;
    fail_delete = 0;
    current_connect = (enum connect_case)mode;
    ub_provider *p = fake_provider();
    p->jetty->jetty_cfg.jfs_cfg.depth = 8;
    p->tp_type = selection < CONNECT_CASE_COUNT ? URMA_RTP : URMA_CTP;
    connect_provider = p;
    api.post_jetty_recv_wr = test_bound_recv;
    api.import_jetty = test_import_jetty;
    api.bind_jetty = test_bind_jetty;
    api.modify_jetty = test_modify_jetty;
    api.flush_jetty = test_flush_jetty;
    api.unbind_jetty = test_unbind_jetty;
    api.delete_jetty = test_delete_jetty;
    api.unimport_jetty = test_unimport_jetty;
    unsigned char endpoint[UB_ENDPOINT_SIZE] = {0};
    for (unsigned i = 0; i < 16; i++)
      endpoint[i] = (unsigned char)(0x80 + i);
    put32(endpoint + 16, 0x12345678);
    put32(endpoint + 20, 98765);
    put32(endpoint + 24, 0x87654321);
    put32(endpoint + 28, URMA_TM_RC);
    put32(endpoint + 32, URMA_OL);
    assert(!ub_provider_connect(p, endpoint));
    int ready = 0;
    for (unsigned attempt = 0; attempt < 1000 && !ready; attempt++) {
      ready = ub_provider_ready(p);
      if (!ready) {
        struct timespec pause = {0, 1000000};
        nanosleep(&pause, NULL);
      }
    }
    assert(ready == (mode == CONNECT_VALID ? 1 : -1));
    assert(p->bound == (mode == CONNECT_VALID || mode == CONNECT_RX_FAILURE));
    assert(connect_rx_calls == (p->bound ? p->slots : 0));
    assert(import_calls == 1 && bind_calls == (mode != CONNECT_IMPORT_FAILURE));
    if (mode != CONNECT_VALID) {
      assert(strstr(ub_provider_error(p), mode == CONNECT_IMPORT_FAILURE
                                              ? "urma_import_jetty"
                                          : mode == CONNECT_BIND_FAILURE
                                              ? "urma_bind_jetty"
                                              : "initial RX post after bind"));
      assert(ub_provider_ready(p) ==
             -1); /* Failed connection cannot later report ready. */
    }
    for (unsigned sample = 0; sample < 10; sample++)
      assert(ub_provider_ready(p) == ready);
    ub_stats after = native_snapshot();
    assert(after.native_import_attempts == before.native_import_attempts + 1);
    assert(after.native_import_successes ==
           before.native_import_successes + (mode != CONNECT_IMPORT_FAILURE));
    assert(after.native_import_errors ==
           before.native_import_errors + (mode == CONNECT_IMPORT_FAILURE));
    assert(after.native_bind_attempts ==
           before.native_bind_attempts + (mode != CONNECT_IMPORT_FAILURE));
    assert(after.native_bind_successes ==
           before.native_bind_successes +
               (mode == CONNECT_VALID || mode == CONNECT_RX_FAILURE));
    assert(after.native_rx_posted_wr ==
           before.native_rx_posted_wr + (mode == CONNECT_VALID        ? 2
                                         : mode == CONNECT_RX_FAILURE ? 1
                                                                      : 0));
    assert(after.native_bind_errors ==
           before.native_bind_errors + (mode == CONNECT_BIND_FAILURE));
    assert(await_retire(p) == 1);
    assert(unbind_calls ==
           (mode == CONNECT_VALID || mode == CONNECT_RX_FAILURE));
    assert(unimport_calls == (mode != CONNECT_IMPORT_FAILURE) &&
           jetty_delete_calls == 1);
    assert(events_acked == 65 && delete_calls == 1);
    assert(!ub_provider_destroy(p));
    close(event_write_fd);
    connect_provider = NULL;
    assert(!atomic_load(&control_workers));
  }
}
static unsigned option_calls, user_ctl_calls;
static int option_status, control_status;
static urma_status_t test_context_option(urma_context_t *context,
                                         urma_opt_name_t option,
                                         const void *value, size_t length) {
  assert(context && !jetty_calls);
  assert(option == URMA_OPT_AGGR_MODE &&
         length == sizeof(urma_context_aggr_mode_t));
  assert(*(const urma_context_aggr_mode_t *)value == URMA_AGGR_MODE_STANDALONE);
  option_calls++;
  return physical_device ? URMA_EINVAL : option_status;
}
#ifdef UB_HAVE_BOND_PORT
static urma_status_t test_context_control(urma_context_t *context,
                                          urma_user_ctl_in_t *in,
                                          urma_user_ctl_out_t *out) {
  assert(context && !jetty_calls && in && out);
  assert(option_calls == 1 && !option_status && !physical_device);
  assert(in->opcode == BONDP_USER_CTL_SET_BONDING_MODE &&
         in->len == sizeof(bondp_set_bonding_mode_in_t));
  const bondp_set_bonding_mode_in_t *mode = (const void *)(uintptr_t)in->addr;
  assert(mode->bonding_mode == BONDP_BONDING_MODE_STANDALONE &&
         mode->bonding_level == BONDP_BONDING_LEVEL_PORT);
  user_ctl_calls++;
  return control_status;
}
#endif
static void test_transport_modes(void) {
  enum {
    MODE_PHYSICAL_CTP,
    MODE_CTP_EXCESS_PAYLOAD,
    MODE_SEND_EXCESS_PAYLOAD,
    MODE_CTP_WRONG_CAP,
    MODE_CTP_WRONG_PRIORITY,
    MODE_IODIE_CTP,
    MODE_IODIE_RTP,
    MODE_IODIE_MISSING_API,
    MODE_IODIE_API_FAILURE,
    MODE_PORT_CTP,
    MODE_PORT_RTP,
    MODE_PORT_MISSING_API,
    MODE_PORT_API_FAILURE,
    MODE_IMPLICIT_BONDING,
    MODE_BONDING_ON_PHYSICAL,
    MODE_UNKNOWN_BONDING,
    MODE_UNKNOWN_TP,
    MODE_CUSTOM_IODIE,
    MODE_CUSTOM_PORT,
    MODE_PORT_ON_PHYSICAL,
    MODE_PORT_MISSING_PROVIDER_API,
    MODE_COUNT
  };
  for (unsigned mode = 0; mode < MODE_COUNT; mode++) {
    setup_creation_api();
    successful_creation = 1;
    reset_capabilities();
    option_calls = user_ctl_calls = 0;
    option_status = control_status = 0;
    api.set_context_opt = test_context_option;
    api.user_ctl = NULL;
#ifdef UB_HAVE_BOND_PORT
    api.user_ctl = test_context_control;
#endif
    ub_config config = {.device = "test-udma",
                        .eid_index = 7,
                        .slots = 8,
                        .frame_size = UB_CTP_MAX_PAYLOAD,
                        .tp_type = UB_TP_CTP};
    int expected = mode == MODE_PHYSICAL_CTP || mode == MODE_IODIE_CTP ||
                   mode == MODE_CUSTOM_IODIE;
#ifdef UB_HAVE_BOND_PORT
    expected |= mode == MODE_PORT_CTP || mode == MODE_PORT_RTP ||
                mode == MODE_CUSTOM_PORT;
#endif
    if (mode >= MODE_IODIE_CTP && mode <= MODE_PORT_API_FAILURE) {
      config.device = "bonding_test";
      config.bonding = mode <= MODE_IODIE_API_FAILURE ? UB_BOND_STANDALONE_IODIE
                                                      : UB_BOND_STANDALONE_PORT;
    }
    if (mode == MODE_PORT_RTP || mode == MODE_IODIE_RTP)
      config.tp_type = UB_TP_RTP;
    if (mode == MODE_CTP_EXCESS_PAYLOAD)
      config.frame_size++;
    if (mode == MODE_SEND_EXCESS_PAYLOAD) {
      config.tp_type = UB_TP_RTP;
      config.data_mode = UB_DATA_SEND;
      config.frame_size = UB_MAX_PAYLOAD + 1;
    }
    if (mode == MODE_IODIE_MISSING_API)
      api.set_context_opt = NULL;
    if (mode == MODE_PORT_MISSING_API)
      api.user_ctl = NULL;
    if (mode == MODE_IODIE_API_FAILURE)
      option_status = URMA_EINVAL;
    if (mode == MODE_PORT_API_FAILURE)
      control_status = URMA_EINVAL;
    if (mode == MODE_IMPLICIT_BONDING)
      config.device = "bonding_test";
    if (mode == MODE_BONDING_ON_PHYSICAL)
      config.bonding = UB_BOND_STANDALONE_IODIE;
    if (mode == MODE_UNKNOWN_BONDING)
      config.bonding = 999;
    if (mode == MODE_UNKNOWN_TP)
      config.tp_type = 999;
    if (mode == MODE_CUSTOM_IODIE || mode == MODE_CUSTOM_PORT) {
      config.device = "custom_agg";
      config.bonding = mode == MODE_CUSTOM_IODIE ? UB_BOND_STANDALONE_IODIE
                                                 : UB_BOND_STANDALONE_PORT;
    }
    if (mode == MODE_PORT_ON_PHYSICAL)
      config.bonding = UB_BOND_STANDALONE_PORT;
    if (mode == MODE_PORT_MISSING_PROVIDER_API) {
      config.device = "custom_agg";
      config.bonding = UB_BOND_STANDALONE_PORT;
      api.set_context_opt = NULL;
    }
    urma_device_cap_t *cap = &priority_attr.dev_cap;
    cap->rc_tp_cap.value = 0;
    if (config.tp_type == UB_TP_CTP && mode != MODE_CTP_WRONG_CAP)
      cap->rc_tp_cap.bs.ctp = 1;
    else
      cap->rc_tp_cap.bs.rtp = 1;
    /* The table deliberately begins with the wrong TP; neither 6 nor 7 is
     * assumed to be CTP. Priority 3 is the first exclusive requested map. */
    cap->priority_info[0].tp_type.value = 0;
    cap->priority_info[0].tp_type.bs.rtp =
        cap->priority_info[0].tp_type.bs.ctp = 1;
    if (mode != MODE_CTP_WRONG_PRIORITY) {
      if (config.tp_type == UB_TP_CTP)
        cap->priority_info[3].tp_type.bs.ctp = 1;
      else
        cap->priority_info[3].tp_type.bs.rtp = 1;
    }
    ub_stats before = native_snapshot();
    char message[256] = {0};
    ub_provider *p =
        ub_provider_create(&config, NULL, NULL, message, sizeof(message), 0);
    if (expected) {
      assert(p && atomic_load(&p->connect_state) == 0 && !message[0]);
      assert(context_calls == 1 && jetty_calls == 1 && observed_priority == 3);
      assert(p->tp_type == (config.tp_type == UB_TP_CTP ? URMA_CTP : URMA_RTP));
      assert(option_calls == (config.bonding != UB_BOND_NONE));
      assert(user_ctl_calls == (config.bonding == UB_BOND_STANDALONE_PORT));
      for (unsigned i = 0; i < p->slots; i++)
        assert(!p->rx_posted[i]);
    } else {
      assert(!p || atomic_load(&p->connect_state) == -1);
      assert(!jetty_calls && message[0]);
      if (mode == MODE_CTP_EXCESS_PAYLOAD)
        assert(strstr(message, "4056"));
      if (mode == MODE_CTP_WRONG_CAP)
        assert(strstr(message, "rc_tp_cap"));
      if (mode == MODE_CTP_WRONG_PRIORITY)
        assert(strstr(message, "exclusively to CTP"));
      if (mode == MODE_IODIE_MISSING_API ||
          mode == MODE_PORT_MISSING_PROVIDER_API)
        assert(strstr(message, "requires urma_set_context_opt"));
      if (mode == MODE_BONDING_ON_PHYSICAL || mode == MODE_PORT_ON_PHYSICAL) {
        assert(option_calls == 1 && !user_ctl_calls);
        assert(strstr(message, "context option") &&
               strstr(message, "status=22"));
      }
#ifndef UB_HAVE_BOND_PORT
      if ((mode >= MODE_PORT_CTP && mode <= MODE_PORT_API_FAILURE) ||
          mode == MODE_CUSTOM_PORT)
        assert(strstr(message, "matching urma_ubagg.h"));
#endif
    }
    ub_stats after = native_snapshot();
    assert(after.native_create_attempts == before.native_create_attempts + 1);
    assert(after.native_create_successes ==
           before.native_create_successes + expected);
    assert(after.native_create_errors ==
           before.native_create_errors + !expected);
    assert(after.native_rx_posted_wr == before.native_rx_posted_wr);
    if (p)
      retire_created_provider(p);
    if (context_calls)
      close(event_write_fd);
    assert(!library_refs);
  }
  successful_creation = 0;
  ub_config profile = {0};
  assert(ub_provider_profile(&profile) == UB_PROFILE_NATIVE);
  profile.tp_type = UB_TP_CTP;
  assert(ub_provider_profile(&profile) == UB_PROFILE_NATIVE_CTP);
  profile.bonding = UB_BOND_STANDALONE_IODIE;
  assert(ub_provider_profile(&profile) == UB_PROFILE_BOND_IODIE_CTP);
  profile.bonding = UB_BOND_STANDALONE_PORT;
  assert(ub_provider_profile(&profile) == UB_PROFILE_BOND_PORT_CTP);
  profile.tp_type = UB_TP_RTP;
  assert(ub_provider_profile(&profile) == UB_PROFILE_BOND_PORT_RTP);
  profile.bonding = UB_BOND_STANDALONE_IODIE;
  assert(!ub_provider_profile(&profile));
}
static void test_async_readiness(void) {
  events_acked = delete_calls = event_read_calls = 0;
  fail_delete = 0;
  ub_provider *p = fake_provider();
  ub_stats before = native_snapshot();
  for (unsigned i = 0; i < 100; i++)
    assert(!notifications(p, 0, 0, NULL));
  assert(
      !event_read_calls); /* A readable aggregate fd is required before get. */
  emit_test_event();
  wait_event_acks(1);
  assert(event_read_calls == 1 && events_acked == 1);
  test_event_type = URMA_EVENT_JFC_ERR;
  emit_test_event();
  wait_event_acks(2);
  ub_completion completion;
  assert(ub_provider_poll(p, &completion, 1, 0) == -1 &&
         strstr(p->error, "event_type="));
  assert(event_read_calls == 2 && events_acked == 2);
  atomic_store_explicit(&p->async_retiring, 1, memory_order_release);
  emit_test_event();
  wait_event_acks(3);
  wait_async_statistics(before.native_async_events + 3);
  ub_stats after = native_snapshot();
  assert(after.native_async_events == before.native_async_events + 3);
  assert(after.native_async_errors == before.native_async_errors + 1);
  test_event_type = URMA_EVENT_JFR_LIMIT;
  events_acked = 0;
  assert(await_retire(p) == 1);
  assert(!ub_provider_destroy(p));
  close(event_write_fd);
  wait_async_statistics(before.native_async_events + 68);
  after = native_snapshot();
  assert(after.native_async_events == before.native_async_events + 68);
  assert(after.native_async_errors == before.native_async_errors + 1);
}
enum retirement_case {
  RETIRE_TEST_EMPTY,
  RETIRE_TEST_FULL_THEN_EMPTY,
  RETIRE_TEST_DEPTH_ABOVE_BUDGET,
  RETIRE_TEST_ZERO_DEPTH,
  RETIRE_TEST_NEGATIVE_FLUSH,
  RETIRE_TEST_EXCESS_FLUSH,
  RETIRE_TEST_ENDLESS_FLUSH,
  RETIRE_TEST_NEGATIVE_POLL,
  RETIRE_TEST_EXCESS_POLL,
  RETIRE_TEST_ENDLESS_POLL,
  RETIRE_TEST_DELETE_FAILURE,
  RETIRE_TEST_PENDING_DIAGNOSTIC,
  RETIRE_TEST_COUNT
};
static enum retirement_case current_retirement;
static unsigned retirement_flush_calls, retirement_poll_calls,
    retirement_delete_calls;
static unsigned retirement_remaining;
static atomic_int diagnostic_entered, diagnostic_release;
static int test_retirement_poll(urma_jfc_t *jfc, int count, urma_cr_t *cr) {
  assert(jfc == connect_provider->jfc && count == (int)UB_COMPLETION_BUDGET &&
         cr);
  retirement_poll_calls++;
  if (current_retirement == RETIRE_TEST_NEGATIVE_POLL)
    return -URMA_EINVAL;
  if (current_retirement == RETIRE_TEST_EXCESS_POLL)
    return count + 1;
  if (current_retirement == RETIRE_TEST_ENDLESS_POLL)
    return count;
  return 0;
}
static int test_retirement_flush(urma_jetty_t *jetty, int count,
                                 urma_cr_t *cr) {
  assert(jetty == connect_provider->jetty && cr && count > 0);
  retirement_flush_calls++;
  if ((unsigned)count > jetty->jetty_cfg.jfs_cfg.depth)
    return -URMA_EINVAL;
  unsigned expected = jetty->jetty_cfg.jfs_cfg.depth;
  if (expected > UB_COMPLETION_BUDGET)
    expected = UB_COMPLETION_BUDGET;
  assert((unsigned)count == expected);
  if (current_retirement == RETIRE_TEST_NEGATIVE_FLUSH)
    return -URMA_EINVAL;
  if (current_retirement == RETIRE_TEST_EXCESS_FLUSH)
    return count + 1;
  if (current_retirement == RETIRE_TEST_ENDLESS_FLUSH)
    return count;
  if (current_retirement == RETIRE_TEST_PENDING_DIAGNOSTIC) {
    atomic_store_explicit(&diagnostic_entered, 1, memory_order_release);
    while (!atomic_load_explicit(&diagnostic_release, memory_order_acquire)) {
      /* A concurrent diagnostic must not read this unpublished text. */
      snprintf(connect_provider->error, sizeof(connect_provider->error),
               "unpublished worker error");
    }
  }
  unsigned produced = retirement_remaining < (unsigned)count
                          ? retirement_remaining
                          : (unsigned)count;
  retirement_remaining -= produced;
  for (unsigned i = 0; i < produced; i++)
    cr[i].status = URMA_CR_WR_UNHANDLED;
  return (int)produced;
}
static urma_status_t test_retirement_delete_jetty(urma_jetty_t *jetty) {
  assert(jetty == connect_provider->jetty && !connect_provider->bound);
  retirement_delete_calls++;
  if (current_retirement == RETIRE_TEST_DELETE_FAILURE)
    return URMA_EAGAIN;
  free(jetty);
  return URMA_SUCCESS;
}
static void test_retirement_contract(void) {
  for (unsigned mode = 0; mode < RETIRE_TEST_COUNT; mode++) {
    ub_stats before = native_snapshot();
    events_acked = delete_calls = 0;
    fail_delete = 0;
    retirement_flush_calls = retirement_poll_calls = retirement_delete_calls =
        0;
    retirement_remaining = mode == RETIRE_TEST_FULL_THEN_EMPTY      ? 8
                           : mode == RETIRE_TEST_DEPTH_ABOVE_BUDGET ? 128
                                                                    : 0;
    current_retirement = (enum retirement_case)mode;
    atomic_store(&diagnostic_entered, 0);
    atomic_store(&diagnostic_release, 0);
    ub_provider *p = fake_provider();
    p->jetty->jetty_cfg.jfs_cfg.depth = mode == RETIRE_TEST_ZERO_DEPTH ? 0
                                        : mode == RETIRE_TEST_DEPTH_ABOVE_BUDGET
                                            ? 128
                                            : 8;
    *(unsigned char *)p->arena = 42;
    connect_provider = p;
    api.modify_jetty = test_modify_jetty;
    api.poll_jfc = test_retirement_poll;
    api.flush_jetty = test_retirement_flush;
    api.delete_jetty = test_retirement_delete_jetty;
    api.delete_jfc = test_delete_jfc;
    char diagnostic[512];
    if (mode == RETIRE_TEST_PENDING_DIAGNOSTIC) {
      assert(!ub_provider_retire(p));
      unsigned attempts;
      for (attempts = 0;
           attempts < 1000 &&
           !atomic_load_explicit(&diagnostic_entered, memory_order_acquire);
           attempts++) {
        struct timespec pause = {0, 1000000};
        nanosleep(&pause, NULL);
      }
      assert(attempts < 1000);
      for (unsigned sample = 0; sample < 1000; sample++) {
        ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
        assert(strstr(diagnostic, "retirement pending: stage=flush_jetty"));
        assert(strstr(diagnostic, "attempts=1") &&
               strstr(diagnostic, "batch=8"));
        assert(!strstr(diagnostic, "stage_age_ms=unknown") &&
               !strstr(diagnostic, "worker_tid=unknown"));
        assert(!strstr(diagnostic, "unpublished"));
      }
      atomic_store_explicit(&diagnostic_release, 1, memory_order_release);
    }
    int expected = mode <= RETIRE_TEST_DEPTH_ABOVE_BUDGET ||
                           mode == RETIRE_TEST_PENDING_DIAGNOSTIC
                       ? 1
                       : -1;
    assert(await_retire(p) == expected);
    for (unsigned repeat = 0; repeat < 10; repeat++)
      assert(ub_provider_retire(p) == expected);
    ub_stats after = native_snapshot();
    assert(after.native_retire_attempts == before.native_retire_attempts + 1);
    assert(after.native_retire_successes ==
           before.native_retire_successes + (expected == 1));
    assert(after.native_retire_errors ==
           before.native_retire_errors + (expected == -1));
    assert(after.native_flush_attempts ==
           before.native_flush_attempts + retirement_flush_calls);
    uint64_t flushed = mode == RETIRE_TEST_FULL_THEN_EMPTY      ? 8
                       : mode == RETIRE_TEST_DEPTH_ABOVE_BUDGET ? 128
                       : mode == RETIRE_TEST_ENDLESS_FLUSH
                           ? 8 * UB_RETIRE_ATTEMPTS
                           : 0;
    assert(after.native_flush_cqe == before.native_flush_cqe + flushed);
    assert(after.native_flush_errors ==
           before.native_flush_errors + (mode == RETIRE_TEST_NEGATIVE_FLUSH ||
                                         mode == RETIRE_TEST_EXCESS_FLUSH));
    assert(after.native_poll_errors ==
           before.native_poll_errors + (mode == RETIRE_TEST_NEGATIVE_POLL ||
                                        mode == RETIRE_TEST_EXCESS_POLL));
    assert(after.native_retire_polled_cqe ==
           before.native_retire_polled_cqe +
               (mode == RETIRE_TEST_ENDLESS_POLL
                    ? UB_COMPLETION_BUDGET * UB_RETIRE_ATTEMPTS
                    : 0));
    assert(after.native_tx_completed_wr == before.native_tx_completed_wr &&
           after.native_rx_completed_wr == before.native_rx_completed_wr);
    ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
    assert(*(unsigned char *)p->arena ==
           42); /* Only destroy may release the arena. */
    if (expected == 1) {
      assert(strstr(diagnostic, "retirement complete"));
      assert(retirement_delete_calls == 1 && delete_calls == 1 &&
             events_acked == 65);
      assert(retirement_flush_calls == (mode == RETIRE_TEST_FULL_THEN_EMPTY ? 2u
                                        : mode == RETIRE_TEST_DEPTH_ABOVE_BUDGET
                                            ? 3u
                                            : 1u));
      assert(!ub_provider_destroy(p));
    } else {
      assert(strstr(diagnostic, "retirement failed"));
      assert(!delete_calls && p->jetty && p->jfr && p->jfc && p->context);
      assert(retirement_delete_calls == (mode == RETIRE_TEST_DELETE_FAILURE));
      if (mode == RETIRE_TEST_ZERO_DEPTH) {
        assert(!retirement_flush_calls && strstr(diagnostic, "zero JFS depth"));
      } else if (mode == RETIRE_TEST_NEGATIVE_FLUSH ||
                 mode == RETIRE_TEST_NEGATIVE_POLL) {
        assert(strstr(diagnostic, "status=-22"));
      } else if (mode == RETIRE_TEST_EXCESS_FLUSH ||
                 mode == RETIRE_TEST_EXCESS_POLL) {
        assert(strstr(diagnostic, "count exceeds batch"));
      } else if (mode == RETIRE_TEST_ENDLESS_FLUSH ||
                 mode == RETIRE_TEST_ENDLESS_POLL) {
        assert(strstr(diagnostic, "attempts=128") &&
               strstr(diagnostic, "attempts exhausted"));
        assert(mode == RETIRE_TEST_ENDLESS_FLUSH
                   ? retirement_flush_calls == UB_RETIRE_ATTEMPTS
                   : retirement_poll_calls == UB_RETIRE_ATTEMPTS);
        assert(strstr(diagnostic, mode == RETIRE_TEST_ENDLESS_FLUSH
                                      ? "stage=flush_jetty"
                                      : "stage=poll_jfc"));
      } else {
        assert(strstr(diagnostic, "urma_delete_jetty") &&
               strstr(diagnostic, "status=11"));
      }
      assert(ub_provider_destroy(p) == -1);
      assert(retirement_delete_calls == (mode == RETIRE_TEST_DELETE_FAILURE));
      assert(*(unsigned char *)p->arena == 42);
      reclaim_quarantined_provider(p);
    }
    close(event_write_fd);
    connect_provider = NULL;
    assert(!atomic_load(&control_workers));
  }
  api.poll_jfc = test_poll_jfc;
}
static atomic_int metadata_entered, metadata_release;
static int metadata_fail_rx_delete;
static void metadata_pause(int point) {
    atomic_store_explicit(&metadata_entered, point, memory_order_release);
    while (atomic_load_explicit(&metadata_release, memory_order_acquire) < point) {
        struct timespec pause = {.tv_nsec = 1000000};
        nanosleep(&pause, NULL);
    }
}
static void metadata_wait(int point) {
    for (unsigned retry = 0; retry < 1000; retry++) {
        if (atomic_load_explicit(&metadata_entered, memory_order_acquire) == point)
            return;
        struct timespec pause = {.tv_nsec = 1000000};
        nanosleep(&pause, NULL);
    }
    assert(!"retirement metadata stage did not arrive");
}
static urma_status_t metadata_delete_jfc(urma_jfc_t *jfc) {
    assert(jfc == connect_provider->jfc || jfc == connect_provider->tx_jfc);
    int receive = jfc == connect_provider->jfc;
    metadata_pause(receive ? 1 : 2);
    if (receive && metadata_fail_rx_delete) return URMA_EAGAIN;
    return test_delete_jfc(jfc);
}
static urma_status_t metadata_delete_jfce(urma_jfce_t *jfce) {
    assert(jfce == connect_provider->jfce);
    metadata_pause(3);
    return test_delete_jfce(jfce);
}
static void test_retirement_metadata(void) {
    char diagnostic[512];
    ub_provider not_started = {0};
    ub_provider_retirement_diagnostic(&not_started, diagnostic, sizeof(diagnostic));
    assert(strstr(diagnostic, "stage=not_started") &&
           strstr(diagnostic, "stage_age_ms=unknown") &&
           strstr(diagnostic, "worker_tid=unknown"));
    retirement_stage(&not_started, RETIRE_WAIT_WORKER);
    uint64_t start = atomic_load(&not_started.retire_stage_started_ns);
    assert(start);
    retirement_stage(&not_started, RETIRE_WAIT_WORKER);
    assert(atomic_load(&not_started.retire_stage_started_ns) == start);
    /* Simulate a writer descheduled between stage and time publication. A
     * diagnostic must return unknown promptly, never pair RX with WAIT's age. */
    atomic_fetch_add(&not_started.retire_metadata_seq, 1);
    atomic_store(&not_started.retire_stage, RETIRE_DELETE_RX_JFC);
    ub_provider_retirement_diagnostic(&not_started, diagnostic, sizeof(diagnostic));
    assert(strstr(diagnostic, "stage=unknown") &&
           strstr(diagnostic, "stage_age_ms=unknown") &&
           strstr(diagnostic, "worker_tid=unknown"));
    atomic_fetch_add(&not_started.retire_metadata_seq, 1);

    for (int failure = 0; failure <= 1; failure++) {
        ub_provider *p = fake_provider();
        p->tx_jfc = calloc(1, sizeof(*p->tx_jfc));
        assert(p->tx_jfc);
        *(unsigned char *)p->arena = 42;
        api.delete_jfc = metadata_delete_jfc;
        api.delete_jfce = metadata_delete_jfce;
        metadata_fail_rx_delete = failure;
        atomic_store(&metadata_entered, 0);
        atomic_store(&metadata_release, 0);
        assert(!ub_provider_retire(p));
        metadata_wait(1);
        struct retirement_metadata previous, current;
        assert(retirement_metadata_snapshot(p, &previous));
        assert(previous.stage == RETIRE_DELETE_RX_JFC && previous.started_ns &&
               previous.worker_tid > 0 && previous.worker_tid != syscall(SYS_gettid));
        /* A real blocked deletion keeps its own age, independent of the parent's
         * close/retire deadline. No DMA double may be freed while it is blocked. */
        struct timespec pause = {.tv_nsec = 5000000};
        nanosleep(&pause, NULL);
        ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
        unsigned long long age;
        assert(strstr(diagnostic, "retirement pending: stage=delete_rx_jfc"));
        assert(sscanf(strstr(diagnostic, "stage_age_ms="), "stage_age_ms=%llu", &age) == 1 && age >= 5);
        char expected_tid[40];
        snprintf(expected_tid, sizeof(expected_tid), "worker_tid=%d", previous.worker_tid);
        assert(strstr(diagnostic, expected_tid));
        assert(*(unsigned char *)p->arena == 42 && !atomic_load(&p->retire_state));
        atomic_store_explicit(&metadata_release, 1, memory_order_release);
        if (failure) {
            assert(await_retire(p) == -1);
            ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
            assert(strstr(diagnostic, "retirement failed: stage=delete_rx_jfc") &&
                   strstr(diagnostic, "urma_delete_jfc") && strstr(diagnostic, "status=11") &&
                   strstr(diagnostic, expected_tid));
            assert(ub_provider_destroy(p) == -1 && *(unsigned char *)p->arena == 42);
            reclaim_quarantined_provider(p);
        } else {
            for (int point = 2; point <= 3; point++) {
                metadata_wait(point);
                assert(retirement_metadata_snapshot(p, &current));
                assert(current.stage == (point == 2 ? RETIRE_DELETE_TX_JFC : RETIRE_DELETE_JFCE));
                assert(current.started_ns > previous.started_ns && current.worker_tid == previous.worker_tid);
                ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
                assert(strstr(diagnostic, point == 2 ? "stage=delete_tx_jfc" : "stage=delete_jfce"));
                assert(strstr(diagnostic, expected_tid) && !strstr(diagnostic, "stage_age_ms=unknown"));
                previous = current;
                atomic_store_explicit(&metadata_release, point, memory_order_release);
            }
            assert(await_retire(p) == 1);
            ub_provider_retirement_diagnostic(p, diagnostic, sizeof(diagnostic));
            assert(strstr(diagnostic, "retirement complete: stage=complete") && strstr(diagnostic, expected_tid));
            assert(!ub_provider_destroy(p));
        }
        close(event_write_fd);
        connect_provider = NULL;
        assert(!atomic_load(&control_workers));
    }
}
enum completion_case {
  COMPLETION_VALID,
  COMPLETION_WRONG_EID,
  COMPLETION_WRONG_JETTY,
  COMPLETION_TRUNCATED_JETTY,
  COMPLETION_STALE_GENERATION,
  COMPLETION_WRONG_DIRECTION,
  COMPLETION_WRONG_SLOT,
  COMPLETION_WRONG_OPCODE,
  COMPLETION_WRONG_LOCAL_JETTY,
  COMPLETION_WRONG_QUEUE_TYPE,
  COMPLETION_MISSING_LOCAL_JETTY,
  COMPLETION_TOO_MANY,
  COMPLETION_NEGATIVE_POLL,
  COMPLETION_FAILED_STATUS,
  COMPLETION_TOO_LONG,
  COMPLETION_DUPLICATE,
  COMPLETION_CASE_COUNT
};
static ub_provider *completion_provider;
static enum completion_case current_completion;
static urma_status_t test_rearm_jfc(urma_jfc_t *jfc, bool solicited_only) {
  assert(jfc == completion_provider->jfc && !solicited_only);
  return URMA_SUCCESS;
}
static int test_receive_completion(urma_jfc_t *jfc, int count, urma_cr_t *cr) {
  ub_provider *p = completion_provider;
  assert(jfc == p->jfc && count == 1);
  /* The adapter initializes storage; this UDMA does not report CQ UASID.
   * Run with -ftrivial-auto-var-init=pattern to expose a missing
   * initialization. */
  assert(cr[0].remote_id.uasid == 0);
  if (current_completion == COMPLETION_TOO_MANY)
    return count + 1;
  if (current_completion == COMPLETION_NEGATIVE_POLL)
    return -URMA_EINVAL;
  cr[0].status = URMA_CR_SUCCESS;
  if (current_completion == COMPLETION_FAILED_STATUS)
    cr[0].status = URMA_CR_LOC_LEN_ERR;
  cr[0].flag.value = 0;
  cr[0].flag.bs.s_r = 1;
  cr[0].flag.bs.jetty = 1;
  cr[0].local_id = 12345;
  cr[0].opcode = URMA_CR_OPC_SEND;
  cr[0].completion_len = 43;
  uint64_t generation = p->rx_generation[1];
  if (current_completion == COMPLETION_STALE_GENERATION)
    generation--;
  cr[0].user_ctx = UB_RX_ID | (generation << 8) | 1;
  memcpy(cr[0].remote_id.eid.raw, p->endpoint, 16);
  cr[0].remote_id.id = get32(p->endpoint + 20);
  /* Deliberately neither clear the CR nor assign remote_id as a whole. */
  switch (current_completion) {
  case COMPLETION_WRONG_EID:
    cr[0].remote_id.eid.raw[0] ^= 1;
    break;
  case COMPLETION_WRONG_JETTY:
    cr[0].remote_id.id++;
    break;
  case COMPLETION_TRUNCATED_JETTY:
    cr[0].remote_id.id &= 65535;
    break;
  case COMPLETION_WRONG_DIRECTION:
    cr[0].user_ctx &= ~UB_RX_ID;
    break;
  case COMPLETION_WRONG_SLOT:
    cr[0].user_ctx = (cr[0].user_ctx & ~UINT64_C(255)) | p->slots;
    break;
  case COMPLETION_WRONG_OPCODE:
    cr[0].opcode = URMA_CR_OPC_SEND_WITH_IMM;
    break;
  case COMPLETION_WRONG_LOCAL_JETTY:
    cr[0].local_id++;
    break;
  case COMPLETION_WRONG_QUEUE_TYPE:
    cr[0].flag.bs.jetty = 0;
    break;
  case COMPLETION_FAILED_STATUS:
    /* A failed CR's remaining fields may be unspecified. Status must win
     * over object, local queue, direction, generation and peer validation. */
    cr[0].flag.value = 0;
    cr[0].local_id = UINT32_MAX;
    cr[0].user_ctx = UINT64_MAX;
    cr[0].opcode = (urma_cr_opcode_t)UINT32_MAX;
    cr[0].remote_id.id = UINT32_MAX;
    memset(cr[0].remote_id.eid.raw, 0xff, sizeof(cr[0].remote_id.eid.raw));
    break;
  case COMPLETION_TOO_LONG:
    cr[0].completion_len = (uint32_t)p->stride + 1;
    break;
  default:
    break;
  }
  return 1;
}
static void test_completion_contract(void) {
  api.poll_jfc = test_receive_completion;
  api.rearm_jfc = test_rearm_jfc;
  for (unsigned i = 0; i < COMPLETION_CASE_COUNT; i++) {
    ub_stats before = native_snapshot();
    urma_jfc_t jfc = {0};
    urma_jetty_t jetty = {0};
    jetty.jetty_id.id = 12345;
    ub_provider p = {0};
    p.notifyfd = -1;
    p.jfc = &jfc;
    p.jetty = i == COMPLETION_MISSING_LOCAL_JETTY ? NULL : &jetty;
    p.slots = 2;
    p.stride = 64 + UB_FRAME_HEADER;
    p.rx_posted[1] = i != COMPLETION_DUPLICATE;
    p.rx_generation[1] = UINT64_C(0x123456789ab);
    for (unsigned byte = 0; byte < 16; byte++)
      p.endpoint[byte] = (unsigned char)(byte + 1);
    put32(p.endpoint + 16,
          0x12345678); /* Nonzero endpoint UASID must not require a CQ UASID. */
    put32(p.endpoint + 20, i == COMPLETION_TRUNCATED_JETTY ? 65537 : 98765);
    completion_provider = &p;
    current_completion = (enum completion_case)i;
    ub_completion out[2] = {{0}, {.slot = 99}};
    int ret = ub_provider_poll(&p, out, 1, 0);
    if (i == COMPLETION_VALID) {
      assert(ret == 1 && out[0].slot == 1 && out[0].length == 43 &&
             out[0].receive && !out[0].error);
      assert(!p.rx_posted[1]);
    } else {
      assert(ret == -1);
      if (i != COMPLETION_NEGATIVE_POLL && i != COMPLETION_FAILED_STATUS)
        assert(errno == EPROTO);
      if (i == COMPLETION_FAILED_STATUS)
        assert(errno == EIO); /* CR status is not errno. */
      assert(p.rx_posted[1] == (i != COMPLETION_DUPLICATE));
    }
    assert(out[1].slot ==
           99); /* A count violation cannot overflow the requested output. */
    ub_stats after = native_snapshot();
    int poll_error = i == COMPLETION_TOO_MANY || i == COMPLETION_NEGATIVE_POLL;
    assert(after.native_poll_errors == before.native_poll_errors + poll_error);
    assert(after.native_completion_errors ==
           before.native_completion_errors +
               (i != COMPLETION_VALID && !poll_error));
#define CHECK_CQ_CATEGORY(name, condition)                                     \
  assert(after.native_completion_##name##_errors ==                            \
         before.native_completion_##name##_errors + (condition))
    CHECK_CQ_CATEGORY(status, i == COMPLETION_FAILED_STATUS);
    CHECK_CQ_CATEGORY(identity, i == COMPLETION_WRONG_DIRECTION ||
                                    i == COMPLETION_WRONG_OPCODE ||
                                    i == COMPLETION_WRONG_SLOT ||
                                    i == COMPLETION_WRONG_LOCAL_JETTY ||
                                    i == COMPLETION_WRONG_QUEUE_TYPE ||
                                    i == COMPLETION_MISSING_LOCAL_JETTY);
    CHECK_CQ_CATEGORY(generation, i == COMPLETION_STALE_GENERATION);
    CHECK_CQ_CATEGORY(peer, i == COMPLETION_WRONG_EID ||
                                i == COMPLETION_WRONG_JETTY ||
                                i == COMPLETION_TRUNCATED_JETTY);
    CHECK_CQ_CATEGORY(length, i == COMPLETION_TOO_LONG);
    CHECK_CQ_CATEGORY(duplicate, i == COMPLETION_DUPLICATE);
#undef CHECK_CQ_CATEGORY
    if (i != COMPLETION_VALID && !poll_error) {
      const char *reason = i == COMPLETION_FAILED_STATUS      ? "status"
                           : i == COMPLETION_STALE_GENERATION ? "generation"
                           : i == COMPLETION_WRONG_EID ||
                                   i == COMPLETION_WRONG_JETTY ||
                                   i == COMPLETION_TRUNCATED_JETTY
                               ? "peer"
                           : i == COMPLETION_TOO_LONG  ? "length"
                           : i == COMPLETION_DUPLICATE ? "duplicate"
                                                       : "identity";
      char prefix[64];
      snprintf(prefix, sizeof(prefix), "CQ reason=%s status=", reason);
      assert(!strncmp(p.error, prefix, strlen(prefix)));
      assert(strstr(p.error, " flags=") && strstr(p.error, " op=") &&
             strstr(p.error, " ctx="));
      assert(strstr(p.error, " want_gen=") && strstr(p.error, " len=") &&
             strstr(p.error, " cap="));
      assert(strstr(p.error, " local=") && strstr(p.error, " want_local=") &&
             strstr(p.error, " posted="));
      assert(!strchr(p.error, '\n') && !strstr(p.error, "token=") &&
             !strstr(p.error, "user_data="));
      if (i == COMPLETION_WRONG_EID)
        assert(strstr(p.error, " eid_match=0"));
      if (i == COMPLETION_TRUNCATED_JETTY)
        assert(strstr(p.error, " peer=1 want_peer=65537 eid_match=1"));
      if (i == COMPLETION_WRONG_SLOT)
        assert(strstr(p.error, " want_gen=0") && strstr(p.error, " posted=0"));
    }
    assert(after.native_rx_completed_wr ==
           before.native_rx_completed_wr + (i == COMPLETION_VALID));
    assert(after.native_rx_completed_bytes ==
           before.native_rx_completed_bytes + (i == COMPLETION_VALID ? 43 : 0));
    if (i == COMPLETION_VALID) {
      assert(ub_provider_poll(&p, out, 1, 0) ==
             -1); /* Repeated CQ cannot count delivered data twice. */
      ub_stats repeated = native_snapshot();
      assert(repeated.native_rx_completed_wr == after.native_rx_completed_wr);
      assert(repeated.native_rx_completed_bytes ==
             after.native_rx_completed_bytes);
      assert(repeated.native_completion_errors ==
             after.native_completion_errors + 1);
      assert(repeated.native_completion_duplicate_errors ==
             after.native_completion_duplicate_errors + 1);
    }
  }
  completion_provider = NULL;
}
static void test_completion_diagnostic_bounds(void) {
  ub_provider p = {0};
  urma_jetty_t jetty = {0};
  jetty.jetty_id.id = UINT32_MAX;
  p.jetty = &jetty;
  p.slots = UB_MAX_SLOTS;
  p.stride = UB_MAX_PAYLOAD + UB_FRAME_HEADER;
  p.rx_generation[255] = (UB_RX_ID >> 8) - 1;
  p.rx_posted[255] = 1;
  put32(p.endpoint + 20, UINT32_MAX);
  urma_cr_t cr = {0};
  cr.status = (urma_cr_status_t)UINT32_MAX;
  cr.flag.value = UINT8_MAX;
  cr.opcode = (urma_cr_opcode_t)UINT32_MAX;
  cr.user_ctx = UINT64_MAX;
  cr.completion_len = cr.local_id = cr.remote_id.id = UINT32_MAX;
  assert(completion_error(&p, &cr, UB_CQ_GENERATION) == -1);
  assert(strlen(p.error) < sizeof(p.error) - 1);
  assert(strstr(p.error, " status=4294967295") && strstr(p.error, " posted=1"));
}
enum post_case { POST_VALID, POST_REJECTED, POST_UNCERTAIN };
static enum post_case current_post;
static enum completion_case current_send_completion = COMPLETION_VALID;
static uint64_t posted_send_context;
static urma_status_t test_post_send(urma_jetty_t *jetty, urma_jfs_wr_t *wr,
                                    urma_jfs_wr_t **bad) {
  assert(jetty && wr->send.src.num_sge == 1 && wr->send.src.sge->len == 81);
  posted_send_context = wr->user_ctx;
  if (current_post == POST_REJECTED)
    *bad = wr;
  return current_post == POST_VALID ? URMA_SUCCESS : URMA_EAGAIN;
}
static urma_status_t test_post_recv(urma_jetty_t *jetty, urma_jfr_wr_t *wr,
                                    urma_jfr_wr_t **bad) {
  assert(jetty && wr->src.num_sge == 1 && wr->src.sge->len == 104);
  if (current_post == POST_REJECTED)
    *bad = wr;
  return current_post == POST_VALID ? URMA_SUCCESS : URMA_EAGAIN;
}
static int test_send_completion(urma_jfc_t *jfc, int count, urma_cr_t *cr) {
  assert(jfc == completion_provider->jfc && count == 1);
  cr[0].status = URMA_CR_SUCCESS;
  cr[0].flag.bs.s_r = 0;
  cr[0].flag.bs.jetty = 1;
  cr[0].local_id = 12345;
  cr[0].user_ctx = posted_send_context;
  cr[0].completion_len = UINT32_MAX; /* TX bytes must come from the local WR. */
  /* Opcode and remote identity are not valid TX identity evidence. */
  cr[0].opcode = (urma_cr_opcode_t)UINT32_MAX;
  cr[0].remote_id.id = UINT32_MAX;
  memset(cr[0].remote_id.eid.raw, 0xff, sizeof(cr[0].remote_id.eid.raw));
  if (current_send_completion == COMPLETION_WRONG_LOCAL_JETTY)
    cr[0].local_id++;
  if (current_send_completion == COMPLETION_WRONG_QUEUE_TYPE)
    cr[0].flag.bs.jetty = 0;
  if (current_send_completion == COMPLETION_FAILED_STATUS) {
    cr[0].status = URMA_CR_LOC_LEN_ERR;
    cr[0].flag.value = 0;
    cr[0].local_id = UINT32_MAX;
    cr[0].user_ctx = UINT64_MAX;
  }
  return 1;
}
static void test_send_completion_identity(void) {
  const enum completion_case cases[] = {
      COMPLETION_VALID, COMPLETION_WRONG_LOCAL_JETTY,
      COMPLETION_WRONG_QUEUE_TYPE, COMPLETION_MISSING_LOCAL_JETTY,
      COMPLETION_FAILED_STATUS};
  api.poll_jfc = test_send_completion;
  api.rearm_jfc = test_rearm_jfc;
  for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
    current_send_completion = cases[i];
    urma_jetty_t jetty = {0};
    jetty.jetty_id.id = 12345;
    urma_jfc_t jfc = {0};
    ub_provider p = {.slots = 1, .stride = 104, .jfc = &jfc, .notifyfd = -1};
    p.jetty = cases[i] == COMPLETION_MISSING_LOCAL_JETTY ? NULL : &jetty;
    p.tx_generation[0] = 42;
    p.tx_posted[0] = 1;
    p.tx_outstanding++;
    p.tx_posted_length[0] = 81;
    posted_send_context = p.tx_generation[0] << 8;
    completion_provider = &p;
    ub_stats before = native_snapshot();
    ub_completion out = {.slot = 99};
    int valid = cases[i] == COMPLETION_VALID;
    int failed_status = cases[i] == COMPLETION_FAILED_STATUS;
    assert(ub_provider_poll(&p, &out, 1, 0) == (valid ? 1 : -1));
    if (valid) {
      assert(!out.receive && out.slot == 0);
      assert(!p.tx_posted[0] && !p.tx_posted_length[0]);
    } else {
      assert(errno == (failed_status ? EIO : EPROTO));
      assert(out.slot == 99 && p.tx_posted[0] && p.tx_posted_length[0] == 81);
    }
    ub_stats after = native_snapshot();
    assert(after.native_completion_errors ==
           before.native_completion_errors + !valid);
    assert(after.native_completion_status_errors ==
           before.native_completion_status_errors + failed_status);
    assert(after.native_completion_identity_errors ==
           before.native_completion_identity_errors +
               (!valid && !failed_status));
    assert(after.native_completion_peer_errors ==
           before.native_completion_peer_errors);
    assert(after.native_tx_completed_wr ==
           before.native_tx_completed_wr + valid);
    assert(after.native_tx_completed_bytes ==
           before.native_tx_completed_bytes + (valid ? 81 : 0));
  }
  current_send_completion = COMPLETION_VALID;
  completion_provider = NULL;
}
static void test_post_statistics(void) {
  api.post_jetty_send_wr = test_post_send;
  api.post_jetty_recv_wr = test_post_recv;
  api.poll_jfc = test_send_completion;
  api.rearm_jfc = test_rearm_jfc;
  for (unsigned mode = POST_VALID; mode <= POST_UNCERTAIN; mode++) {
    ub_stats before = native_snapshot();
    unsigned char arena[208] = {0};
    urma_jetty_t jetty = {0};
    jetty.jetty_id.id = 12345;
    urma_jfc_t jfc = {0};
    ub_provider p = {.slots = 1,
                     .stride = 104,
                     .arena = arena,
                     .jetty = &jetty,
                     .jfc = &jfc,
                     .notifyfd = -1};
    initialize_wr_templates(&p);
    atomic_store(&p.connect_state, 1);
    completion_provider = &p;
    current_post = (enum post_case)mode;
    assert(ub_provider_send(&p, 0, 81) == (mode == POST_VALID       ? 0
                                           : mode == POST_UNCERTAIN ? -2
                                                                    : -1));
    assert(ub_provider_repost(&p, 0) == (mode == POST_VALID ? 0 : mode == POST_UNCERTAIN ? -2
                                                                                         : -1));
    assert(p.rx_posted[0] == (mode != POST_REJECTED));
    if (mode == POST_UNCERTAIN) assert(errno == EIO && !p.rx_generation[0]);
    ub_stats after = native_snapshot();
    assert(after.native_tx_post_attempts == before.native_tx_post_attempts + 1);
    assert(after.native_tx_posted_wr ==
           before.native_tx_posted_wr + (mode == POST_VALID));
    assert(after.native_tx_posted_bytes ==
           before.native_tx_posted_bytes + (mode == POST_VALID ? 81 : 0));
    assert(after.native_tx_post_errors ==
           before.native_tx_post_errors + (mode != POST_VALID));
    assert(after.native_tx_post_uncertain ==
           before.native_tx_post_uncertain + (mode == POST_UNCERTAIN));
    assert(after.native_rx_post_attempts == before.native_rx_post_attempts + 1);
    assert(after.native_rx_posted_wr ==
           before.native_rx_posted_wr + (mode == POST_VALID));
    assert(after.native_rx_post_errors ==
           before.native_rx_post_errors + (mode != POST_VALID));
    assert(after.native_rx_post_uncertain ==
           before.native_rx_post_uncertain + (mode == POST_UNCERTAIN));
    assert(ub_provider_send(&p, 1, 81) == -1 &&
           ub_provider_repost(&p, 1) == -1);
    ub_stats rejected = native_snapshot();
    assert(rejected.native_tx_post_attempts == after.native_tx_post_attempts);
    assert(rejected.native_rx_post_attempts == after.native_rx_post_attempts);
    if (mode == POST_VALID) {
      ub_completion out;
      assert(ub_provider_poll(&p, &out, 1, 0) == 1);
      ub_stats completed = native_snapshot();
      assert(completed.native_tx_completed_wr ==
             before.native_tx_completed_wr + 1);
      assert(completed.native_tx_completed_bytes ==
             before.native_tx_completed_bytes + 81);
      assert(ub_provider_poll(&p, &out, 1, 0) == -1);
      completed = native_snapshot();
      assert(completed.native_tx_completed_wr ==
             before.native_tx_completed_wr + 1);
      assert(completed.native_tx_completed_bytes ==
             before.native_tx_completed_bytes + 81);
    }
  }
  completion_provider = NULL;
}
#define SNAPSHOT_REPOSTS 20000u
static atomic_int snapshot_done;
static void *snapshot_poster(void *ignored) {
  (void)ignored;
  unsigned char arena[208] = {0};
  urma_jetty_t jetty = {0};
  ub_provider p = {.slots = 1, .stride = 104, .arena = arena, .jetty = &jetty};
  initialize_wr_templates(&p);
  for (unsigned i = 0; i < SNAPSHOT_REPOSTS; i++) {
    p.rx_posted[0] = 0; /* The API double owns no outstanding receive. */
    assert(!ub_provider_repost(&p, 0));
  }
  atomic_store_explicit(&snapshot_done, 1, memory_order_release);
  return NULL;
}
static void test_concurrent_snapshots(void) {
  api.post_jetty_recv_wr = test_initial_recv;
  ub_stats before = native_snapshot(), previous = before;
  atomic_store(&snapshot_done, 0);
  pthread_t poster;
  assert(!pthread_create(&poster, NULL, snapshot_poster, NULL));
  do {
    ub_stats sample = native_snapshot();
    assert(sample.native_rx_post_attempts >= previous.native_rx_post_attempts);
    assert(sample.native_rx_posted_wr >= previous.native_rx_posted_wr);
    previous = sample;
  } while (!atomic_load_explicit(&snapshot_done, memory_order_acquire));
  assert(!pthread_join(poster, NULL));
  ub_stats after = native_snapshot();
  assert(after.native_rx_post_attempts ==
         before.native_rx_post_attempts + SNAPSHOT_REPOSTS);
  assert(after.native_rx_posted_wr ==
         before.native_rx_posted_wr + SNAPSHOT_REPOSTS);
}
static void test_retirement_wait_statistics(void) {
  events_acked = delete_calls = 0;
  fail_delete = 0;
  ub_provider *p = fake_provider();
  ub_stats before = native_snapshot();
  assert(!atomic_load(&control_workers));
  atomic_store(&control_workers, UB_MAX_CONTROL_WORKERS);
  for (unsigned repeat = 0; repeat < 10; repeat++)
    assert(!ub_provider_retire(p));
  ub_stats pending = native_snapshot();
  assert(pending.native_retire_attempts == before.native_retire_attempts + 1);
  assert(pending.native_retire_successes == before.native_retire_successes);
  assert(pending.native_retire_errors == before.native_retire_errors);
  atomic_store(&control_workers, 0);
  assert(await_retire(p) == 1);
  assert(!ub_provider_destroy(p));
  close(event_write_fd);
  ub_stats after = native_snapshot();
  assert(after.native_retire_attempts == pending.native_retire_attempts);
  assert(after.native_retire_successes == before.native_retire_successes + 1);
  assert(after.native_retire_errors == before.native_retire_errors);
}
static void test_delete_wait_ack(void) {
  events_acked = delete_calls = 0;
  fail_delete = 0;
  ub_provider *p = fake_provider();
  assert(await_retire(p) == 1);
  assert(events_acked == 65 && delete_calls == 1);
  assert(!ub_provider_destroy(p));
  close(event_write_fd);
}
static void test_delete_failure_not_retried(void) {
  events_acked = delete_calls = 0;
  ub_provider *p = fake_provider();
  fail_delete = 1;
  assert(await_retire(p) == -1);
  assert(delete_calls == 1);
  assert(ub_provider_destroy(p) == -1);
  reclaim_quarantined_provider(p);
  close(event_write_fd);
}
static unsigned forbidden_uninit_calls;
static urma_status_t test_forbidden_uninit(void) {
  forbidden_uninit_calls++;
  assert(!"a connection must not uninitialize the process library");
  return URMA_FAIL;
}
#define LIBRARY_REFERENCE_CYCLES 4000u
static void *library_reference_worker(void *ignored) {
  (void)ignored;
  for (unsigned i = 0; i < LIBRARY_REFERENCE_CYCLES; i++) {
    char message[256] = {0};
    assert(!library_acquire(message, sizeof(message)));
    library_release();
  }
  return NULL;
}
static void test_library_lifetime(void) {
  assert(!atomic_load(&library_initialized) && !atomic_load(&library_refs));
  setup_creation_api();
  api.uninit = test_forbidden_uninit;
  forbidden_uninit_calls = 0;
  char message[256] = {0};
  ub_stats before = native_snapshot();
  /* Only a first initialization may be busy; no API call or reference was
   * accepted yet, and no initialized provider state exists. */
  assert(!pthread_mutex_lock(&library_lock));
  assert(library_acquire(message, sizeof(message)) == -1 && errno == EAGAIN);
  assert(strstr(message, "initialization busy"));
  assert(!pthread_mutex_unlock(&library_lock));
  assert(!atomic_load(&library_refs));
  assert(native_snapshot().native_library_init_attempts ==
         before.native_library_init_attempts);
  for (unsigned cycle = 0; cycle < 16; cycle++) {
    assert(!library_acquire(message, sizeof(message)));
    assert(atomic_load(&library_refs) == 1);
    events_acked = delete_calls = 0;
    fail_delete = 0;
    ub_provider *p = calloc(1, sizeof(*p));
    assert(p);
    p->notifyfd = -1;
    p->acquired = 1;
    assert(await_retire(p) == 1);
    assert(!p->acquired && !atomic_load(&library_refs));
    assert(!ub_provider_destroy(p));
    assert(atomic_load(&library_initialized) == 1);
    assert(!forbidden_uninit_calls);
  }
  /* Even if the initial-load mutex is held, established process state must
   * admit a new connection without EAGAIN or waiting for another closer. */
  assert(!pthread_mutex_lock(&library_lock));
  assert(!library_acquire(message, sizeof(message)));
  library_release();
  assert(!pthread_mutex_unlock(&library_lock));
  pthread_t refs[3];
  for (unsigned i = 0; i < 3; i++)
    assert(!pthread_create(&refs[i], NULL, library_reference_worker, NULL));
  library_reference_worker(NULL);
  for (unsigned i = 0; i < 3; i++)
    assert(!pthread_join(refs[i], NULL));
  ub_stats after = native_snapshot();
  assert(after.native_library_init_attempts ==
         before.native_library_init_attempts + 1);
  assert(after.native_library_init_successes ==
         before.native_library_init_successes + 1);
  assert(after.native_library_init_errors == before.native_library_init_errors);
  assert(after.native_library_acquires ==
         before.native_library_acquires + 17 + 4 * LIBRARY_REFERENCE_CYCLES);
  assert(after.native_library_releases ==
         before.native_library_releases + 17 + 4 * LIBRARY_REFERENCE_CYCLES);
  assert(!atomic_load(&library_refs) && !forbidden_uninit_calls);
  api.uninit = test_uninit;
}
static urma_status_t test_failed_init(urma_init_attr_t *config) {
  (void)config;
  return URMA_EINVAL;
}
static void test_library_init_failure(void) {
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    /* Isolate a fresh-process API-double scenario; normal fork inheritance
     * is separately tested and must fail before touching provider state. */
    atomic_store(&library_owner, getpid());
    atomic_store(&library_initialized, 0);
    assert(!atomic_load(&library_refs));
    setup_creation_api();
    api.init = test_failed_init;
    api.uninit = test_forbidden_uninit;
    ub_stats before = native_snapshot();
    char message[256] = {0};
    for (unsigned attempt = 0; attempt < 10; attempt++) {
      assert(library_acquire(message, sizeof(message)) == -1 &&
             errno == ENODEV);
      assert(strstr(message, "urma_init failed (status=22)") &&
             strstr(message, "restart required"));
      assert(!atomic_load(&library_refs));
    }
    ub_stats after = native_snapshot();
    assert(after.native_library_init_attempts ==
           before.native_library_init_attempts + 1);
    assert(after.native_library_init_errors ==
           before.native_library_init_errors + 1);
    assert(after.native_library_init_successes ==
           before.native_library_init_successes);
    assert(after.native_library_acquires == before.native_library_acquires);
    assert(after.native_library_releases == before.native_library_releases);
    assert(!forbidden_uninit_calls);
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child);
  assert(WIFEXITED(status) && !WEXITSTATUS(status));
}
static void test_library_fork_gate(void) {
  atomic_store(&library_owner, getpid());
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    char message[128];
    assert(library_acquire(message, sizeof(message)) == -1 && errno == ECHILD);
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child);
  assert(WIFEXITED(status) && !WEXITSTATUS(status));
}
static void (*captured_log_callback)(int, char *);
static urma_status_t capture_registration(void (*callback)(int, char *)) {
  assert(!captured_log_callback);
  captured_log_callback = callback;
  return URMA_SUCCESS;
}
static urma_status_t init_with_logging(urma_init_attr_t *attr) {
  assert(attr &&
         captured_log_callback); /* Capture is active before provider init. */
  errno = ENOSPC;
  captured_log_callback(7,
                        "initialization diagnostic with \"quotes\"\nnext line");
  assert(errno == ENOSPC);
  return URMA_SUCCESS;
}
static void test_native_logging(void) {
  /* Before any logger use in the parent, so this child initializes its own
   * sink. */
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    char directory[] = "/tmp/urma-native-log-XXXXXX", path[256];
    assert(mkdtemp(directory));
    assert(!setenv("KV_URMA_LOG_DIR", directory, 1));
    assert(!setenv("KV_URMA_LOG_LEVEL", "debug", 1));
    assert(!setenv("KV_URMA_CAPTURE_URMA_LOG", "1", 1));
    library = &api;
    library_complete = 1;
    api.register_log_func = capture_registration;
    api.init = init_with_logging;
    char error[256];
    assert(!library_acquire(error, sizeof(error)));
    ub_provider p = {.slots = 1, .stride = 4096, .log_id = 42};
    urma_cr_t cr = {0};
    cr.remote_id.eid.raw[0] = 0xab;
    p.endpoint[0] = 0xcd;
    assert(completion_error(&p, &cr, UB_CQ_PEER) == -1 && errno == EPROTO);
    snprintf(path, sizeof(path), "%s/urma-%ld.jsonl", directory,
             (long)getpid());
    FILE *file = fopen(path, "r");
    assert(file);
    char contents[8192];
    size_t n = fread(contents, 1, sizeof(contents) - 1, file);
    contents[n] = 0;
    fclose(file);
    assert(strstr(contents, "provider_log"));
    assert(strstr(contents, "initialization diagnostic"));
    assert(strstr(contents, "compiled_abi"));
    char compiled_abi[256];
    snprintf(compiled_abi, sizeof(compiled_abi),
             "cr_size=%zu cr_status_offset=%zu cr_user_ctx_offset=%zu "
             "cr_flag_offset=%zu "
             "cr_local_id_offset=%zu cr_remote_id_offset=%zu jetty_id_size=%zu "
             "eid_size=%zu",
             sizeof(urma_cr_t), offsetof(urma_cr_t, status),
             offsetof(urma_cr_t, user_ctx), offsetof(urma_cr_t, flag),
             offsetof(urma_cr_t, local_id), offsetof(urma_cr_t, remote_id),
             sizeof(urma_jetty_id_t), sizeof(urma_eid_t));
    assert(strstr(contents, compiled_abi));
    assert(strstr(contents, "\"cid\":42"));
    assert(strstr(contents, "actual_eid=ab000000000000000000000000000000"));
    assert(strstr(contents, "expected_eid=cd000000000000000000000000000000"));
    assert(strstr(contents, "completion_error"));
    library_release();
    unlink(path);
    rmdir(directory);
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child);
  assert(WIFEXITED(status) && !WEXITSTATUS(status));
}
static struct {
  ub_provider *provider;
  unsigned waits, acknowledgments, rearms, polls;
  unsigned returned_events, arm_serial;
  unsigned queued_events, queued_completions, next_slot;
  unsigned wait_limit;
  int interrupt_wait, interrupt_zero, fail_wait, invalid_count, foreign_event;
  int fail_rearm, complete_on_rearm, complete_after_poll;
  int epfd;
  urma_jfc_t foreign_jfc;
} notification_test;
static void notification_enqueue(unsigned count) {
  uint64_t value = count;
  notification_test.queued_events += count;
  assert(write(notification_test.provider->jfce->fd, &value, sizeof(value)) ==
         sizeof(value));
}
static int notification_readable(void) {
  struct epoll_event event;
  int result = epoll_wait(notification_test.epfd, &event, 1, 0);
  assert(result >= 0);
  return result > 0 && (event.events & EPOLLIN);
}
static int notification_wait(urma_jfce_t *jfce, uint32_t count, int timeout,
                             urma_jfc_t **jfc) {
  assert(jfce == notification_test.provider->jfce && count >= 1 &&
         count <= UB_NOTIFICATION_BATCH && !timeout);
  notification_test.waits++;
  if (notification_test.interrupt_wait || notification_test.interrupt_zero) {
    int result = notification_test.interrupt_zero ? 0 : -1;
    notification_test.interrupt_wait = 0;
    errno = notification_test.interrupt_zero ? 512 : EINTR;
    notification_test.interrupt_zero = 0;
    return result;
  }
  if (notification_test.fail_wait) {
    errno = notification_test.fail_wait;
    return -1;
  }
  if (notification_test.invalid_count)
    return (int)count + 1;
  if (!notification_test.queued_events)
    return 0;
  unsigned n = notification_test.queued_events;
  if (n > count)
    n = count;
  if (notification_test.wait_limit && n > notification_test.wait_limit)
    n = notification_test.wait_limit;
  for (unsigned i = 0; i < n; i++) {
    uint64_t value;
    assert(read(jfce->fd, &value, sizeof(value)) == sizeof(value) &&
           value == 1);
    jfc[i] = notification_test.foreign_event && i == n - 1
                 ? &notification_test.foreign_jfc
                 : notification_test.provider->jfc;
  }
  notification_test.queued_events -= n;
  notification_test.returned_events += n;
  return (int)n;
}
static void notification_ack(urma_jfc_t **jfc, uint32_t *events,
                             uint32_t count) {
  assert(count >= 1 && count <= UB_NOTIFICATION_BATCH);
  for (unsigned i = 0; i < count; i++) {
    assert(events[i] == 1 && (jfc[i] == notification_test.provider->jfc ||
                              jfc[i] == &notification_test.foreign_jfc));
    notification_test.acknowledgments += events[i];
    notification_test.arm_serial++; /* UDMA increments once per entry. */
  }
}
static urma_status_t notification_rearm(urma_jfc_t *jfc, bool solicited_only) {
  assert(jfc == notification_test.provider->jfc && !solicited_only);
  assert(notification_test.arm_serial == notification_test.returned_events);
  notification_test.rearms++;
  if (notification_test.fail_rearm)
    return URMA_FAIL;
  if (notification_test.complete_on_rearm) {
    notification_test.complete_on_rearm = 0;
    notification_test.queued_completions++;
  }
  return URMA_SUCCESS;
}
static int notification_poll(urma_jfc_t *jfc, int capacity, urma_cr_t *cr) {
  ub_provider *p = notification_test.provider;
  assert(jfc == p->jfc);
  notification_test.polls++;
  unsigned count = notification_test.queued_completions;
  if (count > (unsigned)capacity)
    count = (unsigned)capacity;
  for (unsigned i = 0; i < count; i++) {
    unsigned slot = notification_test.next_slot++;
    assert(slot < p->slots && p->tx_posted[slot]);
    cr[i].status = URMA_CR_SUCCESS;
    cr[i].flag.bs.jetty = 1;
    cr[i].local_id = p->jetty->jetty_id.id;
    cr[i].user_ctx = (p->tx_generation[slot] << 8) | slot;
  }
  notification_test.queued_completions -= count;
  if (notification_test.complete_after_poll) {
    notification_test.complete_after_poll = 0;
    notification_test.queued_completions++;
    notification_enqueue(1);
  }
  return (int)count;
}
static void test_notification_progress(void) {
  struct ub_api previous = api;
  urma_jfc_t jfc = {0};
  urma_jfce_t jfce = {0};
  urma_jetty_t jetty = {0};
  jetty.jetty_id.id = 77;
  ub_provider p = {
      .jfc = &jfc, .jfce = &jfce, .jetty = &jetty, .slots = UB_MAX_SLOTS};
  jfce.fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC | EFD_SEMAPHORE);
  assert(jfce.fd >= 0);
  p.notifyfd = eventfd(1, EFD_NONBLOCK | EFD_CLOEXEC);
  assert(p.notifyfd >= 0);
  for (unsigned i = 0; i < p.slots; i++) {
    p.tx_generation[i] = 1;
    p.tx_posted[i] = 1;
    p.tx_outstanding++;
    p.tx_posted_length[i] = 10;
  }
  memset(&notification_test, 0, sizeof(notification_test));
  notification_test.provider = &p;
  notification_test.epfd = epoll_create1(EPOLL_CLOEXEC);
  assert(notification_test.epfd >= 0);
  struct epoll_event event = {.events = EPOLLIN};
  assert(!epoll_ctl(notification_test.epfd, EPOLL_CTL_ADD, jfce.fd, &event));
  api.wait_jfc = notification_wait;
  api.ack_jfc = notification_ack;
  api.rearm_jfc = notification_rearm;
  api.poll_jfc = notification_poll;
  observed_native_read_fd = p.notifyfd;
  observed_native_read_calls = 0;
  ub_completion completions[UB_COMPLETION_BUDGET];
  ub_stats initial = native_snapshot();
  for (unsigned i = 0; i < 1000; i++)
    assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 0);
  assert(notification_test.polls == 1000);
  assert(!notification_test.waits && !notification_test.rearms &&
         !notification_test.acknowledgments);
  assert(!observed_native_read_calls); /* Even a signaled worker fd waits for
                                          its reported event. */
  ub_stats idle = native_snapshot();
  assert(idle.native_poll_calls == initial.native_poll_calls + 1000);
  assert(idle.native_poll_empty == initial.native_poll_empty + 1000);
  assert(idle.native_wait_calls == initial.native_wait_calls);
  assert(idle.native_rearm_calls == initial.native_rearm_calls);
  assert(idle.native_notify_reads == initial.native_notify_reads);

  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_CONTROL) == 0);
  assert(observed_native_read_calls == 1 && !p.pending_events);
  uint64_t value;
  assert(read(p.notifyfd, &value, sizeof(value)) == -1 && errno == EAGAIN);
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_CONTROL) == 0);
  assert(observed_native_read_calls == 2); /* Stale readiness is nonblocking. */

  value = 1;
  assert(write(p.notifyfd, &value, sizeof(value)) == sizeof(value));
  observed_native_read_errno = EINTR;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_CONTROL) == 0);
  assert(p.pending_events & UB_PROVIDER_EVENT_CONTROL);
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 0);
  assert(observed_native_read_calls == 4 && !p.pending_events);

  notification_enqueue(1);
  notification_test.complete_on_rearm = 1;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 1);
  assert(completions[0].slot == 0 && !p.tx_posted[0]);
  assert(notification_test.waits == 1 &&
         notification_test.acknowledgments == 1 &&
         notification_test.rearms == 1);
  assert(!p.pending_events); /* CQ appearing during rearm was drained in this
                                call. */
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(notification_test.waits == 2 &&
         notification_test.rearms == 1); /* Spurious event does not rearm. */

  notification_enqueue(1);
  notification_test.interrupt_wait = 1;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(p.pending_events & UB_PROVIDER_EVENT_COMPLETION);
  assert(notification_test.rearms == 1);
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 0);
  assert(notification_test.rearms == 2 && !p.pending_events);

  notification_enqueue(UB_NOTIFICATION_BATCH + 1);
  unsigned acknowledged = notification_test.acknowledgments;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(notification_test.acknowledgments ==
         acknowledged + UB_NOTIFICATION_BATCH);
  assert(p.pending_events & UB_PROVIDER_EVENT_COMPLETION);
  assert(notification_readable());
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 0);
  assert(notification_test.acknowledgments ==
             acknowledged + UB_NOTIFICATION_BATCH + 1 &&
         !p.pending_events);
  assert(!notification_readable());

  /* A bonding-style short batch may leave another physical notification.
   * Its real level-triggered FD, not a speculative empty read, drives the
   * next turn even though the short batch cleared the software hint. */
  notification_test.wait_limit = 1;
  notification_enqueue(2);
  unsigned short_waits = notification_test.waits;
  assert(notification_readable());
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(!p.pending_events && notification_readable());
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          notification_readable() ? UB_PROVIDER_EVENT_COMPLETION
                                                  : 0) == 0);
  assert(notification_test.waits == short_waits + 2 &&
         !notification_readable());
  notification_test.wait_limit = 0;

  notification_enqueue(1);
  notification_test.interrupt_zero = 1;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(p.pending_events & UB_PROVIDER_EVENT_COMPLETION);
  assert(notification_readable());
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 0);
  assert(!p.pending_events && !notification_readable());

  notification_test.fail_wait = EAGAIN;
  unsigned empty_rearms = notification_test.rearms;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(!p.pending_events && notification_test.rearms == empty_rearms);
  notification_test.fail_wait = 0;
  errno =
      EINTR; /* A previous call's errno must not make a zero result retry. */
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(!p.pending_events && notification_test.rearms == empty_rearms);

  /* A full CQ batch may require continuation without a second notification. */
  notification_test.queued_completions = UB_COMPLETION_BUDGET + 1;
  unsigned waits = notification_test.waits, rearms = notification_test.rearms;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) ==
         UB_COMPLETION_BUDGET);
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET, 0) == 1);
  assert(notification_test.waits == waits &&
         notification_test.rearms == rearms);

  /* Completion after the final CQ poll has an independently readable JFCE;
   * neither an application SEND wake nor the periodic timer is required. */
  notification_enqueue(1);
  notification_test.complete_after_poll = 1;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == 0);
  assert(notification_readable());
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          notification_readable() ? UB_PROVIDER_EVENT_COMPLETION
                                                  : 0) == 1);
  assert(!notification_readable());

  /* Exercise the real production path, counting API operations only. */
  waits = notification_test.waits;
  rearms = notification_test.rearms;
  acknowledged = notification_test.acknowledgments;
  ub_stats before_single = native_snapshot();
  for (unsigned i = 0; i < 1000; i++) {
    notification_enqueue(1);
    assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                            UB_PROVIDER_EVENT_COMPLETION) == 0);
  }
  assert(notification_test.waits == waits + 1000 &&
         notification_test.rearms == rearms + 1000 &&
         notification_test.acknowledgments == acknowledged + 1000);
  ub_stats after_single = native_snapshot();
  assert(after_single.native_wait_calls ==
         before_single.native_wait_calls + 1000);
  assert(after_single.native_wait_events ==
         before_single.native_wait_events + 1000);
  assert(after_single.native_rearm_calls ==
         before_single.native_rearm_calls + 1000);
  rearms = notification_test.rearms;

  /* Teardown still drains notifications without a steady-state ready hint. */
  notification_enqueue(1);
  assert(!notifications(&p, 0, 1, NULL));
  assert(!notification_test.queued_events &&
         notification_test.rearms == rearms);
  notification_enqueue(UB_COMPLETION_BUDGET + 1);
  acknowledged = notification_test.acknowledgments;
  assert(!notifications(&p, 0, 1, NULL));
  assert(notification_test.acknowledgments ==
         acknowledged + UB_COMPLETION_BUDGET);
  assert(notification_readable());
  assert(!notifications(&p, 0, 1, NULL));
  assert(notification_test.acknowledgments ==
         acknowledged + UB_COMPLETION_BUDGET + 1);
  assert(!notification_readable() && notification_test.rearms == rearms);

  notification_test.foreign_event = 1;
  notification_enqueue(2);
  acknowledged = notification_test.acknowledgments;
  unsigned polls = notification_test.polls;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == -1);
  assert(strstr(p.error, "foreign or null JFC") &&
         notification_test.acknowledgments == acknowledged + 2);
  assert(notification_test.polls == polls &&
         notification_test.rearms == rearms);
  notification_test.foreign_event = 0;
  notification_test.invalid_count = 1;
  acknowledged = notification_test.acknowledgments;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == -1);
  assert(strstr(p.error, "invalid JFC event count") &&
         notification_test.acknowledgments == acknowledged);
  assert(notification_test.polls == polls &&
         notification_test.rearms == rearms);
  notification_test.invalid_count = 0;
  notification_test.fail_wait = EIO;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == -1);
  assert(strstr(p.error, "urma_wait_jfc") && notification_test.polls == polls);
  notification_test.fail_wait = 0;
  notification_enqueue(1);
  notification_test.fail_rearm = 1;
  assert(ub_provider_poll(&p, completions, UB_COMPLETION_BUDGET,
                          UB_PROVIDER_EVENT_COMPLETION) == -1);
  assert(strstr(p.error, "urma_rearm_jfc") && notification_test.polls == polls);
  observed_native_read_fd = -1;
  close(notification_test.epfd);
  close(jfce.fd);
  close(p.notifyfd);
  api = previous;
}
int main(void) {
  alarm(10);
  test_native_logging();
  test_library_fork_gate();
  /* Exercise fresh initialization before the parent publishes process-once
   * library/profiling state; resetting one inherited guard is insufficient. */
  test_library_init_failure();
  test_library_lifetime();
  test_library_fork_gate(); /* Initialized fast path still rejects a fork child.
                             */
  test_delete_wait_ack();
  test_delete_failure_not_retried();
  test_rtp_priorities();
  test_capability_gates();
  test_creation_statistics();
  test_connect_contract();
  test_transport_modes();
  test_async_readiness();
  test_retirement_contract();
  test_retirement_metadata();
  test_completion_contract();
  test_completion_diagnostic_bounds();
  test_send_completion_identity();
  test_post_statistics();
  test_concurrent_snapshots();
  test_retirement_wait_statistics();
  test_notification_progress();
  reset_shared_contexts();
  assert(!atomic_load(&control_workers));
  ub_prof_snapshot prof;
  assert(!ub_prof_get_snapshot(&prof));
  if (prof.sample_every == 1) {
      /* With observation enabled, the same real API-double paths must expose
       * cold connect work, including failed import/bind attempts. */
      assert(prof.stages[UB_PROF_NATIVE_IMPORT].count);
      assert(prof.stages[UB_PROF_NATIVE_BIND].count);
      assert(prof.stages[UB_PROF_NATIVE_CREATE].count);
      assert(prof.stages[UB_PROF_NATIVE_REGISTER].count);
      assert(prof.stages[UB_PROF_NATIVE_RECV_POST].count);
      assert(prof.stages[UB_PROF_NATIVE_SHARED_CQ_POLL_ERROR].count);
  }
  puts("URMA native API doubles: retirement ACK race, failed-delete retention, "
       "fork gate, RTP/CTP priorities, bonding context contracts, late RX, "
       "async readiness, "
       "capability gates, connect contracts, completion contracts "
       "bounded retirement diagnostics, process library lifetime, failed "
       "initialization, and concurrent cumulative statistics "
       "passed");
  return 0;
}
