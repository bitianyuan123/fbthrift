/* SPDX-License-Identifier: BSD-3-Clause
 * These API doubles exercise the production context owner and event router.
 * They model provider object lifetime through ACK, not hardware/DMA behavior.
 */
#include "ub_provider_native.c"
#include <assert.h>
#include <signal.h>
#include <sys/wait.h>

typedef struct mock_event {
    urma_async_event_t event;
    union {
        urma_jfc_t jfc;
        urma_jfr_t jfr;
        urma_jetty_t jetty;
    } object;
    struct mock_event *next;
    unsigned acknowledged;
} mock_event;
typedef struct mock_context {
    urma_context_t context;
    int write_fd;
    pthread_mutex_t lock;
    mock_event *head, *tail;
} mock_context;

static urma_device_t device = {.type = URMA_TRANSPORT_UB};
static atomic_uint contexts_created, contexts_deleted, contexts_configured;
#ifdef UB_HAVE_BOND_PORT
static atomic_uint controls_configured;
#endif
static atomic_uint events_enqueued, events_gotten, events_acked, object_ids;
static atomic_uint jfr_deletes, jfc_deletes, jfce_deletes, blocked_delete_entered, blocked_delete_finished;
static atomic_int block_delete, fail_delete, inject_creation_error;
static atomic_int fail_final_delete, fail_final_notifications, fail_register, fail_unregister;
static atomic_int fail_tx_cq_create, fail_tx_cq_delete;
static atomic_int fail_context_create, fail_context_option,
    block_context_create;
static pthread_mutex_t ack_lock = PTHREAD_MUTEX_INITIALIZER;
static atomic_int get_error_sequence;
static _Atomic(urma_context_t *) reported_event_context;
static pthread_cond_t ack_cond = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t creation_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t creation_cond = PTHREAD_COND_INITIALIZER;
static int creation_entered, creation_release;

static struct timespec deadline(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_REALTIME, &t));
    t.tv_sec += 3;
    return t;
}
static void wait_acks(unsigned count) {
    struct timespec until = deadline();
    assert(!pthread_mutex_lock(&ack_lock));
    while (atomic_load(&events_acked) < count)
        assert(!pthread_cond_timedwait(&ack_cond, &ack_lock, &until));
    assert(!pthread_mutex_unlock(&ack_lock));
}
static void queue_event(urma_context_t *context, urma_async_event_type_t type, uint64_t route) {
    mock_context *c = (mock_context *)context;
    mock_event *event = calloc(1, sizeof(*event));
    assert(event);
    event->event.urma_ctx = context;
    event->event.event_type = type;
    event->event.priv = event;
    if (type == URMA_EVENT_JFC_ERR) {
        event->object.jfc.jfc_cfg.user_ctx = route;
        event->event.element.jfc = &event->object.jfc;
    } else if (type == URMA_EVENT_JFR_ERR || type == URMA_EVENT_JFR_LIMIT) {
        event->object.jfr.jfr_cfg.user_ctx = route;
        event->event.element.jfr = &event->object.jfr;
    } else if (type == URMA_EVENT_JETTY_ERR || type == URMA_EVENT_JETTY_LIMIT) {
        event->object.jetty.jetty_cfg.user_ctx = route;
        event->event.element.jetty = &event->object.jetty;
    }
    assert(!pthread_mutex_lock(&c->lock));
    if (c->tail)
        c->tail->next = event;
    else
        c->head = event;
    c->tail = event;
    atomic_fetch_add(&events_enqueued, 1);
    unsigned char byte = 1;
    assert(write(c->write_fd, &byte, 1) == 1);
    assert(!pthread_mutex_unlock(&c->lock));
}
static urma_status_t mock_init(urma_init_attr_t *attr) {
    assert(attr);
    return URMA_SUCCESS;
}
static urma_status_t mock_uninit(void) {
    assert(!"a cached context must retain process library initialization");
    return URMA_FAIL;
}
static urma_device_t *mock_device(char *name) {
    assert(name && *name);
    return &device;
}
static urma_status_t mock_query(urma_device_t *dev, urma_device_attr_t *attr) {
    assert(dev == &device);
    memset(attr, 0, sizeof(*attr));
    urma_device_cap_t *cap = &attr->dev_cap;
    cap->trans_mode = URMA_TM_RC;
    cap->rc_order_cap.bs.ol = 1;
    cap->rc_tp_cap.bs.rtp = cap->rc_tp_cap.bs.ctp = 1;
    cap->max_msg_size = UB_MAX_PAYLOAD + UB_FRAME_HEADER;
    cap->max_jfs_depth = cap->max_jfr_depth = UB_MAX_SLOTS;
    cap->max_jfc_depth = 1024;
    cap->max_jfs_sge = cap->max_jfr_sge = 1;
    cap->priority_info[0].tp_type.bs.rtp = 1;
    cap->priority_info[1].tp_type.bs.ctp = 1;
    return URMA_SUCCESS;
}
static urma_context_t *mock_create_context(urma_device_t *dev, uint32_t eid) {
    assert(dev == &device);
    atomic_fetch_add(&contexts_created, 1);
    if (atomic_exchange(&fail_context_create, 0)) {
        errno = ENODEV;
        return NULL;
    }
    if (atomic_exchange(&block_context_create, 0)) {
        struct timespec until = deadline();
        assert(!pthread_mutex_lock(&creation_lock));
        creation_entered = 1;
        assert(!pthread_cond_broadcast(&creation_cond));
        while (!creation_release)
            assert(!pthread_cond_timedwait(&creation_cond, &creation_lock, &until));
        assert(!pthread_mutex_unlock(&creation_lock));
    }
    mock_context *c = calloc(1, sizeof(*c));
    assert(c);
    int fd[2];
    assert(!pipe2(fd, O_NONBLOCK | O_CLOEXEC));
    c->context.async_fd = fd[0];
    c->context.eid_index = eid;
    c->context.aggr_mode = URMA_AGGR_MODE_STANDALONE;
    c->write_fd = fd[1];
    assert(!pthread_mutex_init(&c->lock, NULL));
    return &c->context;
}
static urma_status_t mock_delete_context(urma_context_t *context) {
    mock_context *c = (mock_context *)context;
    assert(!c->head);
    assert(!pthread_mutex_destroy(&c->lock));
    close(c->context.async_fd);
    if (c->write_fd >= 0)
        close(c->write_fd);
    free(c);
    atomic_fetch_add(&contexts_deleted, 1);
    return URMA_SUCCESS;
}
static urma_status_t mock_option(urma_context_t *context, urma_opt_name_t name, const void *value, size_t len) {
    assert(context && name == URMA_OPT_AGGR_MODE &&
           len == sizeof(urma_context_aggr_mode_t));
    assert(*(const urma_context_aggr_mode_t *)value == URMA_AGGR_MODE_STANDALONE);
    atomic_fetch_add(&contexts_configured, 1);
    if (atomic_exchange(&fail_context_option, 0))
        return URMA_EINVAL;
    return URMA_SUCCESS;
}
#ifdef UB_HAVE_BOND_PORT
static urma_status_t mock_control(urma_context_t *context,
                                  urma_user_ctl_in_t *in,
                                  urma_user_ctl_out_t *out) {
    assert(context && in && out && in->opcode == BONDP_USER_CTL_SET_BONDING_MODE);
    assert(in->len == sizeof(bondp_set_bonding_mode_in_t));
    const bondp_set_bonding_mode_in_t *mode = (const void *)(uintptr_t)in->addr;
    assert(mode->bonding_mode == BONDP_BONDING_MODE_STANDALONE &&
           mode->bonding_level == BONDP_BONDING_LEVEL_PORT);
    atomic_fetch_add(&controls_configured, 1);
    return URMA_SUCCESS;
}
#endif
static urma_status_t mock_get_event(urma_context_t *context,
                                    urma_async_event_t *out) {
    int sequence = atomic_load(&get_error_sequence);
    if (sequence) {
        if (sequence == 2) {
            atomic_store(&get_error_sequence, 3);
            errno = EAGAIN;
            return URMA_EAGAIN;
        }
        atomic_store(&get_error_sequence, 0);
        /* Intentionally leave errno unchanged, including after a prior EAGAIN. */
        return sequence == 1 ? URMA_EAGAIN : URMA_FAIL;
    }
    mock_context *c = (mock_context *)context;
    assert(!pthread_mutex_lock(&c->lock));
    unsigned char byte;
    if (read(context->async_fd, &byte, 1) != 1) {
        assert(!pthread_mutex_unlock(&c->lock));
        errno = EAGAIN;
        return URMA_EAGAIN;
    }
    mock_event *event = c->head;
    assert(event);
    c->head = event->next;
    if (!c->head)
        c->tail = NULL;
    urma_context_t *reported = atomic_exchange(&reported_event_context, NULL);
    if (reported) event->event.urma_ctx = reported;
    *out = event->event;
    atomic_fetch_add(&events_gotten, 1);
    assert(!pthread_mutex_unlock(&c->lock));
    return URMA_SUCCESS;
}
static void mock_ack_event(urma_async_event_t *event) {
    mock_event *record = event->priv;
    assert(record && !record->acknowledged++);
    assert(event->urma_ctx == record->event.urma_ctx);
    assert(!pthread_mutex_lock(&ack_lock));
    atomic_fetch_add(&events_acked, 1);
    assert(!pthread_cond_broadcast(&ack_cond));
    assert(!pthread_mutex_unlock(&ack_lock));
    free(record);
}
static urma_jfce_t *mock_create_jfce(urma_context_t *context) {
    urma_jfce_t *p = calloc(1, sizeof(*p));
    assert(p);
    p->urma_ctx = context;
    p->fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    assert(p->fd >= 0);
    return p;
}
static urma_status_t mock_delete_jfce(urma_jfce_t *p) {
    atomic_fetch_add(&jfce_deletes, 1);
    if (atomic_load(&fail_final_delete) == 2) return URMA_EAGAIN;
    close(p->fd);
    free(p);
    return URMA_SUCCESS;
}
static urma_jfc_t *mock_create_jfc(urma_context_t *context,
                                   urma_jfc_cfg_t *cfg) {
    if (!cfg->jfce && atomic_exchange(&fail_tx_cq_create, 0)) {
        errno = ENOMEM;
        return NULL;
    }
    urma_jfc_t *p = calloc(1, sizeof(*p));
    assert(p && cfg->user_ctx);
    p->urma_ctx = context;
    p->jfc_cfg = *cfg;
    p->jfc_id.id = atomic_fetch_add(&object_ids, 1) + 1;
    return p;
}
static urma_status_t mock_delete_jfc(urma_jfc_t *p) {
    atomic_fetch_add(&jfc_deletes, 1);
    if (atomic_load(&fail_final_delete) == 1 ||
        (!p->jfc_cfg.jfce && atomic_load(&fail_tx_cq_delete))) return URMA_EAGAIN;
    free(p);
    return URMA_SUCCESS;
}
static urma_jfr_t *mock_create_jfr(urma_context_t *context,
                                   urma_jfr_cfg_t *cfg) {
    urma_jfr_t *p = calloc(1, sizeof(*p));
    assert(p && cfg->user_ctx);
    p->urma_ctx = context;
    p->jfr_cfg = *cfg;
    p->jfr_id.id = atomic_fetch_add(&object_ids, 1) + 1;
    return p;
}
static urma_status_t mock_delete_jfr(urma_jfr_t *p) {
    atomic_fetch_add(&jfr_deletes, 1);
    if (atomic_load(&fail_delete))
        return URMA_EAGAIN;
    if (atomic_exchange(&block_delete, 0)) {
        atomic_store(&blocked_delete_entered, 1);
        unsigned count =
            atomic_load(&events_enqueued) + 2 * UB_COMPLETION_BUDGET + 5;
        for (unsigned i = 0; i < 2 * UB_COMPLETION_BUDGET + 5; i++)
            queue_event(p->urma_ctx, URMA_EVENT_JFR_ERR, p->jfr_cfg.user_ctx);
        wait_acks(count);
        atomic_store(&blocked_delete_finished, 1);
    }
    free(p);
    return URMA_SUCCESS;
}
static urma_jetty_t *mock_create_jetty(urma_context_t *context,
                                       urma_jetty_cfg_t *cfg) {
    urma_jetty_t *p = calloc(1, sizeof(*p));
    assert(p && cfg->user_ctx);
    p->urma_ctx = context;
    p->jetty_cfg = *cfg;
    p->jetty_id.id = 1; /* Deliberately reuse the provider-visible numeric ID. */
    if (atomic_exchange(&inject_creation_error, 0)) {
        unsigned count = atomic_load(&events_enqueued) + 1;
        queue_event(context, URMA_EVENT_JETTY_ERR, cfg->user_ctx);
        wait_acks(
            count); /* Event arrives before create_jetty publishes its result. */
    }
    return p;
}
static urma_status_t mock_delete_jetty(urma_jetty_t *p) {
    free(p);
    return URMA_SUCCESS;
}
static urma_status_t mock_modify(urma_jetty_t *p, urma_jetty_attr_t *attr) {
    assert(p && attr->state == URMA_JETTY_STATE_ERROR);
    return URMA_SUCCESS;
}
static int mock_flush(urma_jetty_t *p, int count, urma_cr_t *cr) {
    assert(p && count > 0 && (unsigned)count <= p->jetty_cfg.jfs_cfg.depth && cr);
    return 0;
}
static urma_target_seg_t *mock_register(urma_context_t *context,
                                        urma_seg_cfg_t *cfg) {
    assert(context && cfg->va && cfg->len);
    assert(cfg->flag.bs.access == URMA_ACCESS_LOCAL_ONLY);
    if (atomic_exchange(&fail_register, 0)) {
        errno = ENOMEM;
        return NULL;
    }
    urma_target_seg_t *p = calloc(1, sizeof(*p));
    assert(p);
    return p;
}
static urma_status_t mock_unregister(urma_target_seg_t *p) {
    if (atomic_load(&fail_unregister)) return URMA_EAGAIN;
    free(p);
    return URMA_SUCCESS;
}
static int mock_wait(urma_jfce_t *p, uint32_t count, int timeout, urma_jfc_t **out) {
    assert(p && count && !timeout && out);
    if (atomic_load(&fail_final_notifications) && atomic_load(&jfr_deletes)) {
        errno = EIO;
        return -1;
    }
    return 0;
}
static int mock_poll(urma_jfc_t *p, int count, urma_cr_t *out) {
    assert(p && count && out);
    return 0;
}
static urma_status_t mock_rearm(urma_jfc_t *p, bool solicited) {
    assert(p && !solicited);
    return URMA_SUCCESS;
}
static void setup(void) {
    library = &api;
    library_complete = 1;
    api.init = mock_init;
    api.uninit = mock_uninit;
    api.get_device_by_name = mock_device;
    api.query_device = mock_query;
    api.create_context = mock_create_context;
    api.delete_context = mock_delete_context;
    api.set_context_opt = mock_option;
#ifdef UB_HAVE_BOND_PORT
    api.user_ctl = mock_control;
#endif
    api.get_async_event = mock_get_event;
    api.ack_async_event = mock_ack_event;
    api.create_jfce = mock_create_jfce;
    api.delete_jfce = mock_delete_jfce;
    api.create_jfc = mock_create_jfc;
    api.delete_jfc = mock_delete_jfc;
    api.create_jfr = mock_create_jfr;
    api.delete_jfr = mock_delete_jfr;
    api.create_jetty = mock_create_jetty;
    api.delete_jetty = mock_delete_jetty;
    api.modify_jetty = mock_modify;
    api.flush_jetty = mock_flush;
    api.register_seg = mock_register;
    api.unregister_seg = mock_unregister;
    api.wait_jfc = mock_wait;
    api.poll_jfc = mock_poll;
    api.rearm_jfc = mock_rearm;
    char error[128];
    assert(!strcmp(ub_provider_completion_mode(), "uninitialized"));
    assert(!strcmp(ub_provider_wr_place_order(), "uninitialized"));
    assert(!library_acquire(error, sizeof(error)));
    assert(!strcmp(ub_provider_completion_mode(), separate_tx_cq ? "separate" : "shared"));
    const char *order = getenv("KV_URMA_WR_PLACE_ORDER");
    assert(!strcmp(ub_provider_wr_place_order(), order ? order : "strong"));
    library_release();
}
static ub_config config(void) {
    return (ub_config){
        .device = "mock-ub", .eid_index = 7, .slots = 8, .frame_size = 1024};
}
static ub_provider *create(const ub_config *c) {
    char error[256] = {0};
    ub_provider *p = ub_provider_create(c, NULL, NULL, error, sizeof(error), 1);
    assert(p && !error[0] && atomic_load(&p->connect_state) == 0);
    return p;
}
static int retire(ub_provider *p) {
    for (unsigned i = 0; i < 3000; i++) {
        int ret = ub_provider_retire(p);
        if (ret)
            return ret;
        struct timespec pause = {.tv_nsec = 1000000};
        nanosleep(&pause, NULL);
    }
    assert(!"retirement stalled");
    return 0;
}
static void destroy(ub_provider *p) {
    assert(retire(p) == 1);
    assert(!ub_provider_destroy(p));
}
static int faulted(ub_provider *p) {
    ub_completion completion;
    return ub_provider_poll(p, &completion, 1, 0) < 0;
}
static void assert_fault_gates(ub_provider *p) {
    assert(faulted(p) && errno == EIO);
    assert(ub_provider_ready(p) == -1 && errno == EIO);
    assert(ub_provider_send(p, 0, 1) == -1 && errno == EIO);
    assert(ub_provider_repost(p, 0) == -1 && errno == EIO);
}
static void reject(const ub_config *c) {
    char error[256] = {0};
    ub_provider *p = ub_provider_create(c, NULL, NULL, error, sizeof(error), 1);
    assert(error[0] && (!p || atomic_load(&p->connect_state) < 0));
    if (p)
        destroy(p);
}
static void test_reuse_and_ownership(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    urma_context_t *context = a->context;
    assert(a->context == b->context && atomic_load(&contexts_created) == 1);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_context_refs == 2 && stats.native_context_active == 1);
    assert(stats.native_context_create_successes == 1 &&
           stats.native_context_reuses == 1);
    assert(a->jfce != b->jfce && a->jfc != b->jfc && a->jfr != b->jfr &&
           a->jetty != b->jetty);
    assert(a->segment != b->segment && a->arena != b->arena &&
           a->notifyfd != b->notifyfd);
    assert(a->jfc->jfc_cfg.user_ctx == a->jfr->jfr_cfg.user_ctx);
    assert(a->jfc->jfc_cfg.user_ctx == a->jetty->jetty_cfg.user_ctx);
    assert(a->jfc->jfc_cfg.user_ctx != b->jfc->jfc_cfg.user_ctx);
    int fds[3];
    assert(ub_provider_fds(a, fds, 3) == 2);
    assert(fds[0] != context->async_fd && fds[1] != context->async_fd);
    destroy(a);
    assert(!faulted(b));
    destroy(b);
    assert(!atomic_load(&contexts_deleted));
    ub_provider_get_stats(&stats);
    assert(!stats.native_context_refs && stats.native_context_active == 1);
    a = create(&c);
    assert(a->context == context && atomic_load(&contexts_created) == 1);
    destroy(a);
}
static void test_initialization_failures(void) {
    ub_config c = config();
    atomic_store(&fail_context_create, 1);
    reject(&c);
    reject(&c);
    assert(atomic_load(&contexts_created) == 1 &&
           !atomic_load(&contexts_deleted));
    c.device = "mock-aggregate";
    c.tp_type = UB_TP_CTP;
    c.bonding = UB_BOND_STANDALONE_IODIE;
    atomic_store(&fail_context_option, 1);
    reject(&c);
    reject(&c);
    assert(atomic_load(&contexts_created) == 2 &&
           atomic_load(&contexts_configured) == 1);
    c.eid_index++;
    destroy(create(&c));
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_context_create_errors == 2 &&
           stats.native_context_failed == 2);
    assert(!stats.native_context_refs && stats.native_context_active == 1);
}
static void test_key_and_configuration(void) {
    ub_config c = config();
    c.device = "bonding-mock";
    c.tp_type = UB_TP_CTP;
    c.bonding = UB_BOND_STANDALONE_IODIE;
    ub_provider *a = create(&c), *b = create(&c);
    assert(a->context == b->context && atomic_load(&contexts_configured) == 1);
    destroy(b);
    c.slots = 4;
    c.frame_size = 512;
    b = create(&c);
    assert(a->context == b->context && atomic_load(&contexts_configured) == 1);
    destroy(b);
    c.eid_index++;
    b = create(&c);
    assert(a->context != b->context && atomic_load(&contexts_configured) == 2);
    destroy(b);
    c.eid_index--;
    c.device = "another-aggregate";
    b = create(&c);
    assert(a->context != b->context && atomic_load(&contexts_configured) == 3);
    destroy(b);
#ifdef UB_HAVE_BOND_PORT
    c.device = "bonding-mock";
    c.bonding = UB_BOND_STANDALONE_PORT;
    b = create(&c);
    ub_provider *other = create(&c);
    assert(a->context != b->context && b->context == other->context);
    assert(atomic_load(&contexts_configured) == 4 &&
           atomic_load(&controls_configured) == 1);
    destroy(other);
    destroy(b);
#endif
    destroy(a);
    c = config();
    a = create(&c);
    c.tp_type = UB_TP_CTP;
    b = create(&c);
    assert(a->context != b->context);
    destroy(a);
    destroy(b);
}
static void test_pool_bound(void) {
    ub_config c = config();
    for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
        c.eid_index = i;
        destroy(create(&c));
    }
    assert(atomic_load(&contexts_created) == UB_MAX_SHARED_CONTEXTS);
    c.eid_index = UB_MAX_SHARED_CONTEXTS;
    reject(&c);
    assert(atomic_load(&contexts_created) == UB_MAX_SHARED_CONTEXTS &&
           !atomic_load(&contexts_deleted));
    c.eid_index = 0;
    destroy(create(&c)); /* Full cache still admits an existing healthy key. */
}
static void test_queue_routing_and_stale_events(void) {
    const urma_async_event_type_t types[] = {
        URMA_EVENT_JFC_ERR, URMA_EVENT_JFR_ERR, URMA_EVENT_JETTY_ERR};
    ub_config c = config();
    ub_provider *survivor = create(&c);
    for (unsigned i = 0; i < sizeof(types) / sizeof(types[0]); i++) {
        ub_provider *p = create(&c);
        uint64_t route = p->jetty->jetty_cfg.user_ctx;
        unsigned count = atomic_load(&events_enqueued) + 1;
        queue_event(p->context, types[i], route);
        wait_acks(count);
        assert_fault_gates(p);
        assert(!faulted(survivor));
        destroy(p);
        p = create(&c);
        assert(p->jetty->jetty_cfg.user_ctx != route);
        assert(!faulted(p) && !faulted(survivor));
        destroy(p);
    }
    const urma_async_event_type_t notices[] = {
        URMA_EVENT_PORT_ACTIVE, URMA_EVENT_JFR_LIMIT, URMA_EVENT_JETTY_LIMIT};
    unsigned count = atomic_load(&events_enqueued);
    for (unsigned i = 0; i < sizeof(notices) / sizeof(notices[0]); i++)
        queue_event(survivor->context, notices[i],
                    survivor->jetty->jetty_cfg.user_ctx);
    wait_acks(count + 3);
    assert(!faulted(survivor) && atomic_load(&contexts_created) == 1);
    assert(atomic_load(&events_gotten) == atomic_load(&events_acked));
    destroy(survivor);
}
static void test_unknown_stale_route(void) {
    ub_config c = config();
    ub_provider *old = create(&c);
    uint64_t old_route = old->jetty->jetty_cfg.user_ctx;
    destroy(old);
    ub_provider *a = create(&c), *b = create(&c);
    assert(a->jetty->jetty_cfg.user_ctx != old_route &&
           b->jetty->jetty_cfg.user_ctx != old_route);
    /* Successful provider deletion promises prior events have been ACKed. An
     * inconsistent later event must fail closed, never bind to a recycled ID. */
    queue_event(a->context, URMA_EVENT_JETTY_ERR, old_route);
    wait_acks(1);
    assert(faulted(a) && faulted(b));
    reject(&c);
    destroy(a);
    destroy(b);
}
static void test_foreign_event_context(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    c.device = "other-device";
    ub_provider *foreign = create(&c);
    atomic_store(&reported_event_context, foreign->context);
    queue_event(a->context, URMA_EVENT_PORT_ACTIVE, 0);
    wait_acks(1);
    assert_fault_gates(a);
    assert_fault_gates(b);
    assert(!faulted(foreign));
    assert(atomic_load(&events_gotten) == 1 && atomic_load(&events_acked) == 1);
    destroy(a);
    destroy(b);
    destroy(foreign);
}
static void test_get_event_errors(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    atomic_store(&get_error_sequence, 1);
    queue_event(a->context, URMA_EVENT_PORT_ACTIVE, 0);
    wait_acks(1);
    assert(!faulted(a) && !faulted(b));
    atomic_store(&get_error_sequence, 2);
    queue_event(a->context, URMA_EVENT_PORT_ACTIVE, 0);
    for (unsigned i = 0; i < 3000 && !faulted(a); i++) {
        struct timespec pause = {.tv_nsec = 1000000};
        nanosleep(&pause, NULL);
    }
    assert_fault_gates(a);
    assert_fault_gates(b);
    assert(atomic_load(&events_gotten) == 1 && atomic_load(&events_acked) == 1);
    reject(&c);
    destroy(a);
    destroy(b);
}
static void test_fault_during_creation(void) {
    ub_config c = config();
    ub_provider *survivor = create(&c);
    atomic_store(&inject_creation_error, 1);
    char error[256] = {0};
    ub_provider *p = ub_provider_create(&c, NULL, NULL, error, sizeof(error), 2);
    assert(p && faulted(p));
    assert(!faulted(survivor));
    destroy(p);
    destroy(create(&c));
    destroy(survivor);
}
static void test_context_fault(urma_async_event_type_t type, int fd_failure) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    if (fd_failure) {
        mock_context *context = (mock_context *)a->context;
        close(context->write_fd);
        context->write_fd = -1;
        for (unsigned i = 0; i < 3000 && !faulted(a); i++) {
            struct timespec pause = {.tv_nsec = 1000000};
            nanosleep(&pause, NULL);
        }
    } else {
        queue_event(a->context, type, 0);
        wait_acks(1);
    }
    assert(faulted(a) && faulted(b));
    reject(&c);
    c.eid_index++;
    ub_provider *healthy = create(&c);
    assert(healthy->context != a->context && !faulted(healthy));
    destroy(healthy);
    destroy(a);
    destroy(b);
    assert(!atomic_load(&contexts_deleted));
}
static void test_device_fault(void) {
    ub_config c = config();
    ub_provider *a = create(&c);
    c.eid_index++;
    ub_provider *b = create(&c);
    c.tp_type = UB_TP_CTP;
    ub_provider *profile = create(&c);
    c.device = "other-device";
    ub_provider *healthy = create(&c);
    queue_event(a->context, URMA_EVENT_DEV_FATAL, 0);
    wait_acks(1);
    assert_fault_gates(a);
    assert_fault_gates(b);
    assert_fault_gates(profile);
    assert(!faulted(healthy));
    c.device = "mock-ub";
    c.eid_index = 99;
    reject(&c);
    assert(atomic_load(&contexts_created) == 4);
    c.device = "other-device";
    destroy(create(&c));
    destroy(a);
    destroy(b);
    destroy(profile);
    destroy(healthy);
}
struct pending_creation {
    ub_config config;
    ub_provider *provider;
};
static void *create_while_device_fails(void *arg) {
    struct pending_creation *pending = arg;
    char error[256];
    pending->provider =
        ub_provider_create(&pending->config, NULL, NULL, error, sizeof(error), 2);
    return NULL;
}
static void test_device_fault_during_initialization(void) {
    ub_config c = config();
    ub_provider *a = create(&c);
    c.eid_index++;
    struct pending_creation pending = {.config = c};
    atomic_store(&block_context_create, 1);
    pthread_t creator;
    assert(!pthread_create(&creator, NULL, create_while_device_fails, &pending));
    struct timespec until = deadline();
    assert(!pthread_mutex_lock(&creation_lock));
    while (!creation_entered)
        assert(!pthread_cond_timedwait(&creation_cond, &creation_lock, &until));
    assert(!pthread_mutex_unlock(&creation_lock));
    queue_event(a->context, URMA_EVENT_DEV_FATAL, 0);
    wait_acks(1);
    assert(!pthread_mutex_lock(&creation_lock));
    creation_release = 1;
    assert(!pthread_cond_broadcast(&creation_cond));
    assert(!pthread_mutex_unlock(&creation_lock));
    assert(!pthread_join(creator, NULL));
    assert(pending.provider &&
           atomic_load(&pending.provider->connect_state) == -1);
    assert_fault_gates(a);
    reject(&c);
    destroy(pending.provider);
    destroy(a);
}
static void test_port_fault(void) {
    test_context_fault(URMA_EVENT_PORT_DOWN, 0);
}
static void test_eid_fault(void) {
    test_context_fault(URMA_EVENT_EID_CHANGE, 0);
}
static void test_fd_fault(void) {
    test_context_fault(URMA_EVENT_DEV_FATAL, 1);
}
static void test_ack_during_delete(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    atomic_store(&block_delete, 1);
    destroy(a);
    assert(atomic_load(&blocked_delete_entered) &&
           atomic_load(&blocked_delete_finished));
    assert(atomic_load(&events_acked) == 2 * UB_COMPLETION_BUDGET + 5);
    assert(atomic_load(&events_gotten) == atomic_load(&events_acked));
    assert(!faulted(b));
    destroy(b);
    assert(!atomic_load(&contexts_deleted));
}
static void test_quarantine(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    urma_context_t *context = a->context;
    atomic_store(&fail_delete, 1);
    assert(retire(a) == -1);
    assert(ub_provider_destroy(a) == -1 && atomic_load(&jfr_deletes) == 1);
    assert(a->worker_joined);
    assert(a->context == context && a->jfr && a->segment && a->arena);
    atomic_store(&fail_delete, 0);
    destroy(b);
    b = create(&c);
    assert(b->context == context && !faulted(b));
    destroy(b);
    queue_event(context, URMA_EVENT_JFR_ERR, a->jfr->jfr_cfg.user_ctx);
    wait_acks(1);
    assert(!atomic_load(&contexts_deleted));
    /* The failed provider remains registered and reachable in the real pool. */
}
static pthread_barrier_t create_barrier;
static ub_provider *create_concurrently(const ub_config *c) {
    for (unsigned i = 0; i < 3000; i++) {
        char error[256] = {0};
        ub_provider *p = ub_provider_create(c, NULL, NULL, error, sizeof(error), 1);
        if (p && atomic_load(&p->connect_state) == 0)
            return p;
        assert(errno == EAGAIN);
        if (p)
            destroy(p);
        struct timespec pause = {.tv_nsec = 1000000};
        nanosleep(&pause, NULL);
    }
    assert(!"concurrent context initialization stalled");
    return NULL;
}
static void *concurrent_connections(void *arg) {
    unsigned cycles = *(unsigned *)arg;
    int ret = pthread_barrier_wait(&create_barrier);
    assert(!ret || ret == PTHREAD_BARRIER_SERIAL_THREAD);
    ub_config c = config();
    for (unsigned i = 0; i < cycles; i++) {
        ub_provider *p = create_concurrently(&c);
        queue_event(p->context, URMA_EVENT_JFR_LIMIT, p->jfr->jfr_cfg.user_ctx);
        destroy(p);
    }
    return NULL;
}
static void test_concurrent_create_retire(void) {
    enum { THREADS = 4 };
    unsigned cycles = 32;
    pthread_t threads[THREADS];
    assert(!pthread_barrier_init(&create_barrier, NULL, THREADS));
    for (unsigned i = 0; i < THREADS; i++)
        assert(!pthread_create(&threads[i], NULL, concurrent_connections, &cycles));
    for (unsigned i = 0; i < THREADS; i++)
        assert(!pthread_join(threads[i], NULL));
    assert(!pthread_barrier_destroy(&create_barrier));
    wait_acks(THREADS * cycles);
    assert(atomic_load(&contexts_created) == 1 &&
           !atomic_load(&contexts_deleted));
    assert(atomic_load(&events_acked) == atomic_load(&events_gotten));
    assert(!atomic_load(&control_workers));
}
static void test_fork_gate(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    pid_t child = fork();
    assert(child >= 0);
    if (!child) {
        char error[256];
        assert(!ub_provider_create(&c, NULL, NULL, error, sizeof(error), 1));
        assert(errno == ECHILD && atomic_load(&contexts_created) == 1);
        _exit(0);
    }
    int status;
    assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
    destroy(p);
}
static void test_arena_reuse(void) {
    ub_config c = config();
    ub_provider *a = create(&c);
    void *address = a->arena;
    urma_target_seg_t *segment = a->segment;
    uint64_t route = a->route_id;
    size_t bytes = a->arena_size, reservation = ub_provider_memory(a);
    memset(address, 0x7b, bytes);
    assert(retire(a) == 1);
    assert(!a->arena && !a->segment && ub_provider_memory(a) == reservation);
    assert(arena_cache_bytes == bytes);
    assert(!ub_provider_destroy(a));
    a = create(&c);
    assert(a->arena == address && a->segment == segment && a->route_id != route);
    for (size_t i = 0; i < bytes; i++)
        assert(!((unsigned char *)a->arena)[i]);
    assert(!arena_cache_bytes);
    ub_provider *b = create(&c);
    assert(a->arena != b->arena && a->segment != b->segment);
    destroy(a);
    destroy(b);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_arena_register_attempts == 2 && stats.native_arena_register_successes == 2);
    assert(stats.native_arena_cache_hits == 1 && stats.native_arena_cache_misses == 2);
    assert(stats.native_arena_cache_puts == 3 && stats.native_arena_cache_entries == 2);
    assert(stats.native_arena_cache_bytes == 2 * bytes && !stats.native_arena_unregister_attempts);
    assert(stats.native_arena_cache_limit_bytes == 1024 * 1024);
}
static void test_arena_keys(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    urma_target_seg_t *original = p->segment;
    destroy(p);
    c.slots++;
    p = create(&c);
    assert(p->segment != original);
    destroy(p);
    c = config();
    c.frame_size++;
    p = create(&c);
    assert(p->segment != original);
    destroy(p);
    c = config();
    c.eid_index++;
    p = create(&c);
    assert(p->segment != original);
    destroy(p);
    c = config();
    c.tp_type = UB_TP_CTP;
    p = create(&c);
    assert(p->segment != original);
    destroy(p);
    c = config();
    p = create(&c);
    assert(p->segment == original);
    destroy(p);
}
static void test_arena_bounds(void) {
    ub_config c = config();
    ub_provider *providers[UB_ARENA_CACHE_SLOTS + 1];
    for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS + 1; i++)
        providers[i] = create(&c);
    size_t size = providers[0]->arena_size;
    for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS + 1; i++)
        destroy(providers[i]);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_arena_cache_entries == UB_ARENA_CACHE_SLOTS);
    assert(stats.native_arena_cache_bytes == size * UB_ARENA_CACHE_SLOTS);
    assert(stats.native_arena_cache_full == 1 && stats.native_arena_unregister_attempts == 1);
    c.frame_size = 32768;
    c.eid_index++;
    ub_provider *a = create(&c);
    c.eid_index++;
    ub_provider *b = create(&c);
    destroy(a);
    destroy(b);
    ub_provider_get_stats(&stats);
    assert(stats.native_arena_cache_bytes <= 1024 * 1024);
    assert(stats.native_arena_cache_entries == UB_ARENA_CACHE_SLOTS + 1);
    assert(stats.native_arena_cache_full == 2 && stats.native_arena_unregister_attempts == 2);
}
static void test_arena_failed_retirement_case(unsigned failure) {
    ub_config c = config();
    ub_provider *p = create(&c);
    void *address = p->arena;
    urma_target_seg_t *segment = p->segment;
    size_t reservation = ub_provider_memory(p);
    atomic_store(&fail_final_delete, failure == 3 ? 0 : failure);
    atomic_store(&fail_final_notifications, failure == 3);
    assert(retire(p) < 0 && p->worker_joined);
    assert(!p->jetty && !p->jfr && p->jfce);
    assert(failure == 2 ? !p->jfc : p->jfc != NULL);
    assert(p->arena == address && p->segment == segment && ub_provider_memory(p) == reservation);
    assert(!arena_cache_bytes && !atomic_load(&native_stats.native_arena_cache_puts));
    atomic_store(&fail_final_delete, 0);
    atomic_store(&fail_final_notifications, 0);
    ub_provider *other = create(&c);
    assert(other->arena != address && other->segment != segment);
    destroy(other);
    /* Failed deletion is terminal: the original closure remains quarantined. */
    unsigned deletes = atomic_load(&jfr_deletes);
    unsigned cq_deletes = atomic_load(&jfc_deletes), ce_deletes = atomic_load(&jfce_deletes);
    uint64_t waits = atomic_load(&native_stats.native_wait_calls);
    assert(ub_provider_retire(p) < 0 && p->worker_joined);
    assert(ub_provider_destroy(p) < 0 && p->arena == address && p->segment == segment);
    assert(atomic_load(&jfr_deletes) == deletes);
    assert(atomic_load(&jfc_deletes) == cq_deletes && atomic_load(&jfce_deletes) == ce_deletes);
    assert(atomic_load(&native_stats.native_wait_calls) == waits);
}
static void test_arena_failed_retirement(void) {
    test_arena_failed_retirement_case(1);
}
static void test_arena_failed_jfce_retirement(void) {
    test_arena_failed_retirement_case(2);
}
static void test_arena_failed_final_notifications(void) {
    test_arena_failed_retirement_case(3);
}
static void test_arena_failed_unregister(void) {
    ub_config c = config();
    ub_provider *providers[UB_ARENA_CACHE_SLOTS + 1];
    for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS + 1; i++)
        providers[i] = create(&c);
    for (unsigned i = 0; i < UB_ARENA_CACHE_SLOTS; i++)
        destroy(providers[i]);
    ub_provider *failed = providers[UB_ARENA_CACHE_SLOTS];
    void *memory = failed->arena;
    urma_target_seg_t *segment = failed->segment;
    size_t reservation = ub_provider_memory(failed);
    uint64_t cached = arena_cache_bytes;
    atomic_store(&fail_unregister, 1);
    assert(retire(failed) < 0 && failed->worker_joined);
    assert(!failed->jetty && !failed->jfr && !failed->jfc && !failed->jfce);
    assert(failed->arena == memory && failed->segment == segment && failed->context);
    assert(ub_provider_memory(failed) == reservation && arena_cache_bytes == cached);
    assert(atomic_load(&native_stats.native_arena_unregister_errors) == 1);
    atomic_store(&fail_unregister, 0);
    ub_provider *other = create(&c);
    assert(other->arena != memory && other->segment != segment);
    destroy(other);
    assert(ub_provider_destroy(failed) < 0);
    assert(atomic_load(&native_stats.native_arena_unregister_errors) == 1);
}
static void test_arena_fault_freeze(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    struct ub_shared_context *shared = a->shared;
    size_t size = a->arena_size;
    destroy(a);
    assert(arena_cache_bytes == size);
    context_mark_failed(shared, CONTEXT_FAULT_FD);
    context_mark_failed(shared, CONTEXT_FAULT_FD);
    destroy(b);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_arena_cache_bytes == size && stats.native_arena_cache_unusable_bytes == size);
    assert(stats.native_arena_cache_entries == 1 && stats.native_arena_unregister_attempts == 1);
    reject(&c);
    assert(arena_cache_bytes == size);
}
static void test_arena_fault_after_take(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    urma_target_seg_t *segment = p->segment;
    destroy(p);
    p = create(&c);
    assert(p->segment == segment && !arena_cache_bytes);
    context_mark_failed(p->shared, CONTEXT_FAULT_FD);
    assert_fault_gates(p);
    destroy(p);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(stats.native_arena_cache_hits == 1 && stats.native_arena_cache_puts == 1);
    assert(!stats.native_arena_cache_entries && !stats.native_arena_cache_unusable_bytes);
    assert(stats.native_arena_unregister_attempts == 1);
    reject(&c);
}
static void test_arena_failed_registration(void) {
    ub_config c = config();
    atomic_store(&fail_register, 1);
    reject(&c);
    assert(!arena_cache_bytes && !atomic_load(&native_stats.native_arena_cache_entries));
    assert(atomic_load(&native_stats.native_arena_register_errors) == 1);
    ub_provider *p = create(&c);
    destroy(p);
    assert(atomic_load(&native_stats.native_arena_register_successes) == 1);
}
static void test_arena_fork_gate(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    void *address = p->arena;
    destroy(p);
    assert(arena_cache_bytes);
    assert(!pthread_mutex_lock(&context_lock));
    pid_t child = fork();
    assert(child >= 0);
    if (!child) {
        alarm(2);
        char error[256];
        ub_provider *forked = ub_provider_create(&c, NULL, NULL, error, sizeof(error), 1);
        assert(!forked && errno == ECHILD);
        unsigned char resident;
        assert(mincore(address, (size_t)sysconf(_SC_PAGESIZE), &resident) == -1 && errno == ENOMEM);
        _exit(0);
    }
    int status;
    assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
    assert(!pthread_mutex_unlock(&context_lock));
}
static void test_arena_configuration(void) {
    char error[128];
    const char *invalid[] = {"", "-1", "65", "1x", " 1", "+1", "999999999999999999999"};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        assert(!setenv("KV_URMA_ARENA_CACHE_MIB", invalid[i], 1));
        assert(configure_arena_cache(error, sizeof(error)) < 0 && errno == EINVAL);
        assert(strstr(error, "KV_URMA_ARENA_CACHE_MIB"));
    }
    assert(!setenv("KV_URMA_ARENA_CACHE_MIB", "64", 1));
    assert(!configure_arena_cache(error, sizeof(error)) && arena_cache_limit == 64 * 1024 * 1024);
    assert(!setenv("KV_URMA_ARENA_CACHE_MIB", "0", 1));
    assert(!configure_arena_cache(error, sizeof(error)) && !arena_cache_limit);
    ub_config c = config();
    ub_provider *p = create(&c);
    destroy(p);
    assert(!arena_cache_bytes && atomic_load(&native_stats.native_arena_unregister_attempts) == 1);
    /* A successful process initialization pins the setting; later environment
     * edits are not a live reconfiguration interface. */
    assert(!setenv("KV_URMA_ARENA_CACHE_MIB", "1", 1));
    p = create(&c);
    assert(!arena_cache_limit);
    destroy(p);
}

static void test_separate_configuration(void) {
    const char *invalid[] = {"", "SHARED", "poll", " separate", "separate ", "0"};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(*invalid); i++) {
        assert(!setenv("KV_URMA_TX_CQ_MODE", invalid[i], 1));
        char error[128] = {0};
        assert(configure_tx_cq(error, sizeof(error)) == -1 && errno == EINVAL);
        assert(strstr(error, "shared or separate"));
    }
    assert(!unsetenv("KV_URMA_TX_CQ_MODE"));
    char error[128];
    assert(!configure_tx_cq(error, sizeof(error)) && !separate_tx_cq);
    assert(!setenv("KV_URMA_TX_CQ_MODE", "shared", 1));
    assert(!configure_tx_cq(error, sizeof(error)) && !separate_tx_cq);
    assert(!setenv("KV_URMA_TX_CQ_MODE", "separate", 1));
    assert(!configure_tx_cq(error, sizeof(error)) && separate_tx_cq);
}
static void test_separate_topology(void) {
    ub_config c = config();
    ub_stats before = {0}, after = {0};
    ub_provider_get_stats(&before);
    ub_provider *p = create(&c);
    assert(p->tx_jfc && p->tx_jfc != p->jfc);
    assert(p->jfc->jfc_cfg.jfce == p->jfce && !p->tx_jfc->jfc_cfg.jfce);
    assert(p->jfc->jfc_cfg.user_ctx == p->route_id && p->tx_jfc->jfc_cfg.user_ctx == p->route_id);
    assert(p->jfc->jfc_cfg.depth == p->tx_jfc->jfc_cfg.depth);
    assert(p->jfr->jfr_cfg.jfc == p->jfc && p->jetty->jetty_cfg.shared.jfc == p->jfc);
    assert(p->jetty->jetty_cfg.jfs_cfg.jfc == p->tx_jfc);
    ub_provider_get_stats(&after);
    assert(after.native_rearm_calls == before.native_rearm_calls + 1);
    void *arena = p->arena;
    destroy(p);
    assert(atomic_load(&jfc_deletes) == 2 && atomic_load(&jfce_deletes) == 1);
    /* The process policy is immutable after library initialization. */
    assert(!setenv("KV_URMA_TX_CQ_MODE", "shared", 1));
    assert(!strcmp(ub_provider_completion_mode(), "separate"));
    p = create(&c);
    assert(p->tx_jfc);
    if (arena_cache_limit) assert(p->arena == arena);
    destroy(p);
    assert(atomic_load(&jfc_deletes) == 4);
}
static void test_separate_create_failure(void) {
    ub_config c = config();
    atomic_store(&fail_tx_cq_create, 1);
    char error[256] = {0};
    ub_provider *p = ub_provider_create(&c, NULL, NULL, error, sizeof(error), 1);
    assert(p && p->jfc && !p->tx_jfc && !p->jetty && !p->segment);
    assert(strstr(error, "urma_create_jfc(TX)"));
    destroy(p);
    assert(atomic_load(&jfc_deletes) == 1 && atomic_load(&jfce_deletes) == 1);
}
static void test_separate_delete_failure(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    atomic_store(&fail_tx_cq_delete, 1);
    assert(retire(p) == -1);
    assert(!p->jfc && p->tx_jfc && p->jfce && p->segment && p->arena);
    ub_stats stats = {0};
    ub_provider_get_stats(&stats);
    assert(!stats.native_arena_cache_puts && !stats.native_arena_cache_bytes);
    unsigned calls = atomic_load(&jfc_deletes);
    for (unsigned i = 0; i < 10; i++) assert(retire(p) == -1);
    assert(atomic_load(&jfc_deletes) == calls && ub_provider_destroy(p) == -1);
}
static void test_separate_fault_route(void) {
    ub_config c = config();
    ub_provider *a = create(&c), *b = create(&c);
    queue_event(a->context, URMA_EVENT_JFC_ERR, a->tx_jfc->jfc_cfg.user_ctx);
    wait_acks(1);
    assert_fault_gates(a);
    assert(!faulted(b) && !atomic_load(&b->async_fault));
    destroy(a);
    destroy(b);
}
static struct {
    ub_provider *provider;
    urma_cr_t queue[2][UB_MAX_SLOTS];
    unsigned begin[2], end[2], calls[2];
    int enabled, fail_direction, overflow_direction;
} separate_poll;
static int poll_separate(urma_jfc_t *jfc, int count, urma_cr_t *out) {
    ub_provider *p = separate_poll.provider;
    assert(count > 0 && count <= (int)UB_COMPLETION_BUDGET);
    unsigned tx = jfc == p->tx_jfc;
    assert(tx || jfc == p->jfc);
    separate_poll.calls[tx]++;
    if (separate_poll.fail_direction == (int)tx + 1) return -EIO;
    if (separate_poll.overflow_direction == (int)tx + 1) return count + 1;
    if (!separate_poll.enabled) return 0;
    unsigned available = separate_poll.end[tx] - separate_poll.begin[tx];
    unsigned take = available < (unsigned)count ? available : (unsigned)count;
    memcpy(out, separate_poll.queue[tx] + separate_poll.begin[tx], take * sizeof(*out));
    separate_poll.begin[tx] += take;
    return (int)take;
}
static void enqueue_separate(ub_provider *p, unsigned tx, unsigned slot) {
    urma_cr_t *cr = &separate_poll.queue[tx][separate_poll.end[tx]++];
    assert(separate_poll.end[tx] <= UB_MAX_SLOTS);
    memset(cr, 0, sizeof(*cr));
    cr->status = URMA_CR_SUCCESS;
    cr->flag.bs.jetty = 1;
    cr->flag.bs.s_r = !tx;
    cr->opcode = URMA_CR_OPC_SEND;
    cr->local_id = p->jetty->jetty_id.id;
    cr->user_ctx = (tx ? 0 : UB_RX_ID) | ((tx ? p->tx_generation[slot] : p->rx_generation[slot]) << 8) | slot;
    cr->completion_len = 1;
    cr->remote_id.id = get32(p->endpoint + 20);
    memcpy(cr->remote_id.eid.raw, p->endpoint, 16);
}
static void initialize_separate_poll(ub_provider *p, urma_jfc_t *rx, urma_jfc_t *tx, urma_jetty_t *jetty, unsigned slots) {
    memset(&separate_poll, 0, sizeof(separate_poll));
    *p = (ub_provider){.slots = slots, .stride = 104, .jfc = rx, .tx_jfc = tx, .jetty = jetty, .notifyfd = -1};
    jetty->jetty_id.id = 42;
    /* Numeric CQ IDs are not unique ownership evidence: pointers and CR
     * direction must still discriminate these two independently owned CQs. */
    rx->jfc_id.id = tx->jfc_id.id = 7;
    atomic_store(&p->connect_state, 1);
    separate_poll.provider = p;
    separate_poll.enabled = 1;
    api.poll_jfc = poll_separate;
}
/* Correlate API results without treating readiness hints as consumed events. */
static struct {
    unsigned queued, acknowledged, waits, rearms;
    int wait_errno, rearm_error;
} cq_observation_notifications;
static int cq_observation_wait(urma_jfce_t *jfce, uint32_t capacity, int timeout, urma_jfc_t **out) {
    assert(jfce == separate_poll.provider->jfce && !timeout && capacity);
    cq_observation_notifications.waits++;
    if (cq_observation_notifications.wait_errno) {
        errno = cq_observation_notifications.wait_errno;
        return -1;
    }
    unsigned count = cq_observation_notifications.queued;
    if (count > capacity) count = capacity;
    cq_observation_notifications.queued -= count;
    for (unsigned i = 0; i < count; i++) out[i] = separate_poll.provider->jfc;
    return (int)count;
}
static void cq_observation_ack(urma_jfc_t **jfcs, uint32_t *events, uint32_t count) {
    for (unsigned i = 0; i < count; i++) {
        assert(jfcs[i] == separate_poll.provider->jfc && events[i] == 1);
        cq_observation_notifications.acknowledged++;
    }
}
static urma_status_t cq_observation_rearm(urma_jfc_t *jfc, bool solicited) {
    assert(jfc == separate_poll.provider->jfc && !solicited);
    cq_observation_notifications.rearms++;
    return cq_observation_notifications.rearm_error ? URMA_FAIL : URMA_SUCCESS;
}
static void prepare_cq_observation(ub_provider *p, urma_jfc_t *rx, urma_jfc_t *tx, urma_jfce_t *jfce, urma_jetty_t *jetty) {
    initialize_separate_poll(p, rx, tx, jetty, 8);
    memset(&cq_observation_notifications, 0, sizeof(cq_observation_notifications));
    p->jfce = jfce;
    api.wait_jfc = cq_observation_wait;
    api.ack_jfc = cq_observation_ack;
    api.rearm_jfc = cq_observation_rearm;
}
static void assert_cq_observation_delta(const ub_stats *before, unsigned rx_calls, unsigned rx_empty, unsigned tx_calls, unsigned tx_empty, unsigned notified, unsigned notified_empty) {
    ub_stats after = {0};
    ub_provider_get_stats(&after);
    assert(after.native_rx_poll_calls - before->native_rx_poll_calls == rx_calls);
    assert(after.native_rx_poll_empty - before->native_rx_poll_empty == rx_empty);
    assert(after.native_tx_poll_calls - before->native_tx_poll_calls == tx_calls);
    assert(after.native_tx_poll_empty - before->native_tx_poll_empty == tx_empty);
    assert(after.native_notified_rx_polls - before->native_notified_rx_polls == notified);
    assert(after.native_notified_rx_empty - before->native_notified_rx_empty == notified_empty);
}
static void test_cq_observation_direction_and_notification(void) {
    for (unsigned notified = 0; notified < 2; notified++) {
        /* RX only, TX only, then both queues empty. */
        for (unsigned direction = 0; direction < 3; direction++) {
            ub_provider p;
            urma_jfc_t rx = {0}, tx = {0};
            urma_jfce_t jfce = {0};
            urma_jetty_t jetty = {0};
            prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
            p.rx_posted[0] = p.tx_posted[0] = 1;
            p.tx_outstanding++;
            if (direction < 2) enqueue_separate(&p, direction, 0);
            /* Several consumed events still form only one observation. */
            cq_observation_notifications.queued = notified ? 3 : 0;
            ub_stats before = {0};
            ub_provider_get_stats(&before);
            ub_completion out[8];
            assert(ub_provider_poll(&p, out, 8, notified ? UB_PROVIDER_EVENT_COMPLETION : 0) == (direction < 2));
            /* RX needs a terminal empty probe; TX has completed all known SENDs. */
            assert_cq_observation_delta(&before, 1 + (direction == 0), 1,
                                        1, direction != 1, notified, notified && direction != 0);
            assert(cq_observation_notifications.acknowledged == notified * 3);
            assert(cq_observation_notifications.rearms == notified);
            ub_provider_get_stats(&before);
            /* No notification association leaks into a later empty poll. */
            assert(!ub_provider_poll(&p, out, 8, 0));
            assert_cq_observation_delta(&before, 1, 1, 1, 1, 0, 0);
        }
    }
}
static void test_cq_observation_budget_and_shared(void) {
    ub_provider p;
    urma_jfc_t rx = {0}, tx = {0};
    urma_jfce_t jfce = {0};
    urma_jetty_t jetty = {0};
    ub_completion out[8];
    ub_stats before = {0};
    prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
    for (unsigned i = 0; i < 8; i++) {
        p.rx_posted[i] = 1;
        enqueue_separate(&p, 0, i);
    }
    cq_observation_notifications.queued = 1;
    ub_provider_get_stats(&before);
    assert(ub_provider_poll(&p, out, 8, UB_PROVIDER_EVENT_COMPLETION) == 8);
    /* RX is polled twice but notification correlation is once per progress. */
    assert_cq_observation_delta(&before, 2, 0, 1, 1, 1, 0);

    prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
    cq_observation_notifications.queued = 1;
    ub_provider_get_stats(&before);
    assert(!ub_provider_poll(&p, out, 0, UB_PROVIDER_EVENT_COMPLETION));
    assert_cq_observation_delta(&before, 0, 0, 0, 0, 0, 0);
    assert(cq_observation_notifications.acknowledged == 1);

    prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
    p.poll_tx_first = 1;
    p.tx_posted[0] = 1;
    p.tx_outstanding++;
    enqueue_separate(&p, 1, 0);
    cq_observation_notifications.queued = 1;
    ub_provider_get_stats(&before);
    assert(ub_provider_poll(&p, out, 1, UB_PROVIDER_EVENT_COMPLETION) == 1);
    /* Exhausting the budget on TX means there was no RX poll to observe. */
    assert_cq_observation_delta(&before, 0, 0, 1, 0, 0, 0);

    for (unsigned completion = 0; completion < 2; completion++) {
        prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
        p.tx_jfc = NULL;
        if (completion) {
            p.rx_posted[0] = 1;
            enqueue_separate(&p, 0, 0);
        }
        cq_observation_notifications.queued = 1;
        ub_provider_get_stats(&before);
        assert(ub_provider_poll(&p, out, 8, UB_PROVIDER_EVENT_COMPLETION) == (int)completion);
        assert_cq_observation_delta(&before, 0, 0, 0, 0, 0, 0);
        assert(cq_observation_notifications.acknowledged == 1);
    }
}
static void test_cq_observation_errors_and_hints(void) {
    for (unsigned error = 0; error < 3; error++) {
        ub_provider p;
        urma_jfc_t rx = {0}, tx = {0};
        urma_jfce_t jfce = {0};
        urma_jetty_t jetty = {0};
        prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
        cq_observation_notifications.wait_errno = error == 1 ? EINTR : error == 2 ? EAGAIN
                                                                                  : 0;
        ub_stats before = {0};
        ub_provider_get_stats(&before);
        ub_completion out[8];
        assert(!ub_provider_poll(&p, out, 8, UB_PROVIDER_EVENT_COMPLETION));
        assert_cq_observation_delta(&before, 1, 1, 1, 1, 0, 0);
        assert(!cq_observation_notifications.acknowledged && !cq_observation_notifications.rearms);
    }
    for (unsigned mode = 0; mode < 5; mode++) {
        ub_provider p;
        urma_jfc_t rx = {0}, tx = {0};
        urma_jfce_t jfce = {0};
        urma_jetty_t jetty = {0};
        prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
        cq_observation_notifications.queued = 1;
        if (mode < 2)
            separate_poll.fail_direction = (int)mode + 1;
        else if (mode < 4)
            separate_poll.overflow_direction = (int)mode - 1;
        else
            cq_observation_notifications.rearm_error = 1;
        ub_stats before = {0};
        ub_provider_get_stats(&before);
        ub_completion out[8];
        assert(ub_provider_poll(&p, out, 8, UB_PROVIDER_EVENT_COMPLETION) == -1);
        unsigned rx_calls = mode != 4, tx_calls = mode == 1 || mode == 3;
        assert_cq_observation_delta(&before, rx_calls, tx_calls, tx_calls, 0, 0, 0);
        assert(cq_observation_notifications.acknowledged == 1);
    }
    for (unsigned invalid_status = 0; invalid_status < 2; invalid_status++) {
        ub_provider p;
        urma_jfc_t rx = {0}, tx = {0};
        urma_jfce_t jfce = {0};
        urma_jetty_t jetty = {0};
        prepare_cq_observation(&p, &rx, &tx, &jfce, &jetty);
        p.rx_posted[0] = 1;
        enqueue_separate(&p, 0, 0);
        if (invalid_status)
            separate_poll.queue[0][0].status = URMA_CR_LOC_LEN_ERR;
        else
            separate_poll.queue[0][0].local_id++;
        cq_observation_notifications.queued = 1;
        ub_stats before = {0};
        ub_provider_get_stats(&before);
        ub_completion out[8];
        assert(ub_provider_poll(&p, out, 8, UB_PROVIDER_EVENT_COMPLETION) == -1);
        assert_cq_observation_delta(&before, 2, 1, 1, 1, 0, 0);
    }
}
static void test_separate_fair_poll(void) {
    const unsigned slots[] = {1, 3, 8, 128}, budgets[] = {1, 3, UB_COMPLETION_BUDGET};
    for (unsigned a = 0; a < sizeof(slots) / sizeof(*slots); a++) {
        for (unsigned b = 0; b < sizeof(budgets) / sizeof(*budgets); b++) {
            ub_provider p;
            urma_jfc_t rx = {0}, tx = {0};
            urma_jetty_t jetty = {0};
            initialize_separate_poll(&p, &rx, &tx, &jetty, slots[a]);
            for (unsigned i = 0; i < p.slots; i++) {
                p.rx_posted[i] = p.tx_posted[i] = 1;
                p.tx_outstanding++;
                p.rx_generation[i] = p.tx_generation[i] = 7;
                enqueue_separate(&p, 0, i);
                enqueue_separate(&p, 1, i);
            }
            unsigned received = 0, sent = 0, steps = 0;
            while (received + sent < 2 * p.slots) {
                ub_completion out[UB_COMPLETION_BUDGET];
                unsigned before = separate_poll.calls[0] + separate_poll.calls[1];
                int n = ub_provider_poll(&p, out, budgets[b], 0);
                assert(n > 0 && (unsigned)n <= budgets[b]);
                /* Every positive call spends completion budget; at most one
                 * empty poll terminates each direction. */
                assert(separate_poll.calls[0] + separate_poll.calls[1] <= before + (unsigned)n + 2);
                for (int i = 0; i < n; i++) {
                    received += !!out[i].receive;
                    sent += !out[i].receive;
                }
                if (budgets[b] == 1) assert(received == sent || received == sent + 1);
                assert(++steps <= 2 * p.slots);
            }
            assert(received == p.slots && sent == p.slots);
            ub_completion out[UB_COMPLETION_BUDGET];
            assert(!ub_provider_poll(&p, out, budgets[b], 0));
            unsigned before = separate_poll.calls[0] + separate_poll.calls[1];
            assert(!ub_provider_poll(&p, out, 0, 0));
            assert(before == separate_poll.calls[0] + separate_poll.calls[1]);
        }
    }
}
static void test_separate_full_first_queue(void) {
    for (unsigned tx_first = 0; tx_first < 2; tx_first++) {
        ub_provider p;
        urma_jfc_t rx = {0}, tx = {0};
        urma_jetty_t jetty = {0};
        initialize_separate_poll(&p, &rx, &tx, &jetty, 8);
        p.poll_tx_first = tx_first;
        for (unsigned i = 0; i < 8; i++) {
            p.rx_posted[i] = p.tx_posted[i] = 1;
            p.tx_outstanding++;
            enqueue_separate(&p, tx_first, i);
        }
        ub_completion out[8];
        assert(ub_provider_poll(&p, out, 8, 0) == 8);
        assert(separate_poll.calls[tx_first] == 2 && separate_poll.calls[!tx_first] == 1);
    }
}
static urma_status_t post_separate(urma_jetty_t *jetty, urma_jfs_wr_t *wr, urma_jfs_wr_t **bad) {
    (void)bad;
    ub_provider *p = separate_poll.provider;
    assert(jetty == p->jetty && wr->flag.bs.complete_enable && wr->flag.bs.comp_order);
    unsigned i = wr->user_ctx & 255;
    /* Build the future CQE with the generation assigned by a successful post. */
    p->tx_generation[i]++;
    enqueue_separate(p, 1, i);
    p->tx_generation[i]--;
    return URMA_SUCCESS;
}
static void test_separate_quiet_tx(void) {
    ub_provider p;
    urma_jfc_t rx = {0}, tx = {0};
    urma_jetty_t jetty = {0};
    unsigned char arena[8 * 104 * 2];
    initialize_separate_poll(&p, &rx, &tx, &jetty, 8);
    p.arena = arena;
    initialize_wr_templates(&p);
    api.post_jetty_send_wr = post_separate;
    separate_poll.enabled = 0;
    ub_stats before = {0}, after = {0};
    ub_provider_get_stats(&before);
    for (unsigned i = 0; i < p.slots; i++) assert(!ub_provider_send(&p, i, 81));
    assert(ub_provider_send(&p, 0, 81) == -1 && p.tx_posted[0]);
    ub_completion out[UB_COMPLETION_BUDGET];
    assert(!ub_provider_poll(&p, out, UB_COMPLETION_BUDGET, 0));
    for (unsigned i = 0; i < p.slots; i++) assert(p.tx_posted[i]);
    separate_poll.enabled = 1;
    /* A later owner maintenance turn, without any RX or FD event, reclaims
     * every local completion. It does not invent a completion notification. */
    assert(ub_provider_poll(&p, out, UB_COMPLETION_BUDGET, 0) == 8);
    for (unsigned i = 0; i < p.slots; i++) assert(!p.tx_posted[i]);
    assert(!ub_provider_send(&p, 0, 81));
    ub_provider_get_stats(&after);
    assert(after.native_tx_completed_wr == before.native_tx_completed_wr + 8);
    assert(after.native_tx_completed_bytes == before.native_tx_completed_bytes + 8 * 81);
    assert(after.native_wait_calls == before.native_wait_calls && after.native_rearm_calls == before.native_rearm_calls);
}
static struct {
    urma_place_order_t expected;
    uint64_t context[4];
    unsigned calls;
} captured_order;
static urma_status_t post_capture_order(urma_jetty_t *jetty, urma_jfs_wr_t *wr, urma_jfs_wr_t **bad) {
    (void)bad;
    ub_provider *p = separate_poll.provider;
    unsigned slot = wr->user_ctx & 255;
    assert(jetty == p->jetty && wr->opcode == URMA_OPC_SEND);
    assert(wr->flag.bs.place_order == captured_order.expected);
    assert(wr->flag.bs.comp_order == 1 && wr->flag.bs.complete_enable == 1);
    assert(wr->send.src.num_sge == 1 && wr->send.src.sge->addr == (uintptr_t)ub_provider_tx(p, slot));
    assert(wr->send.src.sge->len == 81 && !p->tx_posted[slot]);
    assert(captured_order.calls < sizeof(captured_order.context) / sizeof(*captured_order.context));
    captured_order.context[captured_order.calls++] = wr->user_ctx;
    return URMA_SUCCESS;
}
static void queue_captured_order(unsigned post) {
    ub_provider *p = separate_poll.provider;
    unsigned queue = p->tx_jfc != NULL;
    urma_cr_t *cr = &separate_poll.queue[queue][separate_poll.end[queue]++];
    memset(cr, 0, sizeof(*cr));
    cr->status = URMA_CR_SUCCESS;
    cr->flag.bs.jetty = 1;
    cr->opcode = URMA_CR_OPC_SEND;
    cr->local_id = p->jetty->jetty_id.id;
    cr->user_ctx = captured_order.context[post];
}
static void test_wr_place_order_send_ownership(void) {
    const char *order = getenv("KV_URMA_WR_PLACE_ORDER");
    urma_place_order_t expected = order && !strcmp(order, "none") ? URMA_NO_ORDER : URMA_STRONG_ORDER;
    assert(wr_place_order == expected);
    /* Changing the environment after successful initialization cannot change
     * the effective policy or add configuration parsing to SEND. */
    assert(!setenv("KV_URMA_WR_PLACE_ORDER", "invalid-after-initialization", 1));
    char error[128] = {0};
    assert(!library_acquire(error, sizeof(error)));
    assert(!strcmp(ub_provider_wr_place_order(), expected == URMA_NO_ORDER ? "none" : "strong"));
    library_release();
    ub_config c = config();
    ub_provider *created = create(&c);
    assert(created->jfr->jfr_cfg.trans_mode == URMA_TM_RC);
    assert(created->jetty->jetty_cfg.jfs_cfg.trans_mode == URMA_TM_RC);
    assert(created->jfr->jfr_cfg.flag.bs.order_type == URMA_OL);
    assert(created->jetty->jetty_cfg.jfs_cfg.flag.bs.order_type == URMA_OL);
    destroy(created);

    ub_provider p;
    urma_jfc_t rx = {0}, tx = {0};
    urma_jetty_t jetty = {0};
    unsigned char arena[2 * 104 * 2];
    initialize_separate_poll(&p, &rx, &tx, &jetty, 2);
    if (!separate_tx_cq) p.tx_jfc = NULL;
    p.arena = arena;
    initialize_wr_templates(&p);
    memset(&captured_order, 0, sizeof(captured_order));
    captured_order.expected = expected;
    api.post_jetty_send_wr = post_capture_order;
    assert(!ub_provider_send(&p, 0, 81) && !ub_provider_send(&p, 1, 81));
    assert(ub_provider_send(&p, 0, 81) == -1 && errno == EINVAL && captured_order.calls == 2);
    ub_completion out[4];
    assert(!ub_provider_poll(&p, out, 4, 0) && p.tx_posted[0] && p.tx_posted[1]);
    /* A different slot's CQE, even when received first, cannot release slot 0. */
    queue_captured_order(1);
    assert(ub_provider_poll(&p, out, 4, 0) == 1 && out[0].slot == 1 && !out[0].receive);
    assert(p.tx_posted[0] && !p.tx_posted[1]);
    assert(ub_provider_send(&p, 0, 81) == -1 && captured_order.calls == 2);
    assert(!ub_provider_send(&p, 1, 81));
    queue_captured_order(0);
    assert(ub_provider_poll(&p, out, 4, 0) == 1 && out[0].slot == 0 && !p.tx_posted[0]);
    assert(!ub_provider_send(&p, 0, 81) && captured_order.calls == 4);
    /* A stale CQE from the same slot is not a matching completion either. */
    queue_captured_order(0);
    assert(ub_provider_poll(&p, out, 4, 0) == -1 && errno == EPROTO);
    assert(p.tx_posted[0] && p.tx_posted[1]);
}
static void test_separate_poll_errors(void) {
    for (unsigned mode = 0; mode < 8; mode++) {
        ub_provider p;
        urma_jfc_t rx = {0}, tx = {0};
        urma_jetty_t jetty = {0};
        initialize_separate_poll(&p, &rx, &tx, &jetty, 1);
        p.rx_posted[0] = p.tx_posted[0] = 1;
        p.tx_outstanding++;
        enqueue_separate(&p, mode % 2, 0);
        if (mode < 2)
            separate_poll.fail_direction = (int)mode + 1;
        else if (mode < 4)
            separate_poll.overflow_direction = (int)(mode % 2) + 1;
        else if (mode < 6) {
            /* Self-consistent WR direction on the wrong physical CQ is invalid. */
            urma_cr_t *cr = &separate_poll.queue[mode % 2][0];
            cr->flag.bs.s_r ^= 1;
            cr->user_ctx ^= UB_RX_ID;
        } else if (mode == 6)
            separate_poll.queue[0][0].local_id++;
        else {
            p.tx_posted[0] = 0;
            p.tx_outstanding--;
        }
        ub_completion out[4] = {{0}};
        assert(ub_provider_poll(&p, out, 4, 0) == -1);
        assert(errno == (mode < 2 ? EIO : EPROTO));
    }
}
static urma_jfc_t *retiring_rx, *retiring_tx;
static unsigned retiring_rx_polls, retiring_tx_polls;
static int poll_separate_retirement(urma_jfc_t *jfc, int count, urma_cr_t *cr) {
    assert(cr && count == (int)UB_COMPLETION_BUDGET);
    if (jfc == retiring_rx) return ++retiring_rx_polls == 1 ? count : 0;
    assert(jfc == retiring_tx);
    return ++retiring_tx_polls == 1 ? count : 0;
}
static void test_separate_retirement_drain(void) {
    ub_config c = config();
    ub_provider *p = create(&c);
    retiring_rx = p->jfc;
    retiring_tx = p->tx_jfc;
    retiring_rx_polls = retiring_tx_polls = 0;
    api.poll_jfc = poll_separate_retirement;
    ub_stats before = {0}, after = {0};
    ub_provider_get_stats(&before);
    destroy(p);
    ub_provider_get_stats(&after);
    assert(retiring_rx_polls == 2 && retiring_tx_polls == 2);
    assert(after.native_retire_polled_cqe == before.native_retire_polled_cqe + 2 * UB_COMPLETION_BUDGET);
    assert(atomic_load(&jfc_deletes) == 2);
    assert_cq_observation_delta(&before, 0, 0, 0, 0, 0, 0);
}
static void run_with_wr_order(void (*test)(void), int cache, int separate, const char *order) {
    pid_t child = fork();
    assert(child >= 0);
    if (!child) {
        alarm(8);
        if (cache)
            assert(!setenv("KV_URMA_ARENA_CACHE_MIB", "1", 1));
        else
            assert(!unsetenv("KV_URMA_ARENA_CACHE_MIB"));
        assert(!setenv("KV_URMA_TX_CQ_MODE", separate ? "separate" : "shared", 1));
        if (order)
            assert(!setenv("KV_URMA_WR_PLACE_ORDER", order, 1));
        else
            assert(!unsetenv("KV_URMA_WR_PLACE_ORDER"));
        setup();
        test();
        /* End the test's process-resident workers before sanitizer finalization;
         * cached contexts and quarantined closures remain owned by the pool. */
        for (unsigned i = 0; i < UB_MAX_SHARED_CONTEXTS; i++) {
            struct ub_shared_context *shared = &shared_contexts[i];
            atomic_store_explicit(&shared->stop, 1, memory_order_release);
            if (shared->async_started)
                assert(!pthread_join(shared->thread, NULL));
        }
        exit(0);
    }
    int status;
    assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
}
static void run_with_policy(void (*test)(void), int cache, int separate) {
    run_with_wr_order(test, cache, separate, NULL);
}
static void test_invalid_wr_place_order_startup(void) {
    pid_t child = fork();
    assert(child >= 0);
    if (!child) {
        alarm(8);
        assert(!unsetenv("KV_URMA_ARENA_CACHE_MIB"));
        assert(!unsetenv("KV_URMA_TX_CQ_MODE"));
        const char *invalid[] = {"", "STRONG", "relax", " none", "none ", "0", "1"};
        for (unsigned i = 0; i < sizeof(invalid) / sizeof(*invalid); i++) {
            assert(!setenv("KV_URMA_WR_PLACE_ORDER", invalid[i], 1));
            char error[128] = {0};
            assert(library_acquire(error, sizeof(error)) == -1 && errno == EINVAL);
            assert(strstr(error, "KV_URMA_WR_PLACE_ORDER must be strong or none"));
            assert(!library && !atomic_load(&library_initialized) && !atomic_load(&library_refs));
            assert(!strcmp(ub_provider_wr_place_order(), "uninitialized"));
        }
        /* Invalid startup values fail before loading/init; correcting them
         * permits the existing retry path to perform normal initialization. */
        assert(!setenv("KV_URMA_WR_PLACE_ORDER", "none", 1));
        setup();
        assert(!strcmp(ub_provider_wr_place_order(), "none"));
        exit(0);
    }
    int status;
    assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
}
static void run_with_cache(void (*test)(void), int cache) {
    run_with_policy(test, cache, 0);
}
static void run(void (*test)(void)) {
    run_with_cache(test, 0);
}
int main(void) {
    test_invalid_wr_place_order_startup();
    for (unsigned separate = 0; separate < 2; separate++) {
        run_with_wr_order(test_wr_place_order_send_ownership, 0, separate, NULL);
        run_with_wr_order(test_wr_place_order_send_ownership, 0, separate, "strong");
        run_with_wr_order(test_wr_place_order_send_ownership, 0, separate, "none");
    }
    run_with_wr_order(test_separate_retirement_drain, 0, 1, "none");
    run(test_reuse_and_ownership);
    run(test_initialization_failures);
    run(test_key_and_configuration);
    run(test_pool_bound);
    run(test_queue_routing_and_stale_events);
    run(test_unknown_stale_route);
    run(test_foreign_event_context);
    run(test_get_event_errors);
    run(test_fault_during_creation);
    run(test_device_fault);
    run(test_device_fault_during_initialization);
    run(test_port_fault);
    run(test_eid_fault);
    run(test_fd_fault);
    run(test_ack_during_delete);
    run(test_quarantine);
    run(test_concurrent_create_retire);
    run(test_fork_gate);
    run(test_arena_configuration);
    run_with_cache(test_arena_reuse, 1);
    run_with_cache(test_arena_keys, 1);
    run_with_cache(test_arena_bounds, 1);
    run_with_cache(test_arena_failed_retirement, 1);
    run_with_cache(test_arena_failed_jfce_retirement, 1);
    run_with_cache(test_arena_failed_final_notifications, 1);
    run_with_cache(test_arena_failed_unregister, 1);
    run_with_cache(test_arena_fault_freeze, 1);
    run_with_cache(test_arena_fault_after_take, 1);
    run_with_cache(test_arena_failed_registration, 1);
    run_with_cache(test_arena_fork_gate, 1);
    run_with_cache(test_concurrent_create_retire, 1);
    run_with_cache(test_queue_routing_and_stale_events, 1);
    run_with_policy(test_separate_configuration, 0, 1);
    run_with_policy(test_separate_topology, 0, 1);
    run_with_policy(test_separate_topology, 1, 1);
    run_with_policy(test_separate_create_failure, 0, 1);
    run_with_policy(test_separate_delete_failure, 1, 1);
    run_with_policy(test_separate_fault_route, 0, 1);
    run_with_policy(test_cq_observation_direction_and_notification, 0, 1);
    run_with_policy(test_cq_observation_budget_and_shared, 0, 1);
    run_with_policy(test_cq_observation_errors_and_hints, 0, 1);
    run_with_policy(test_separate_fair_poll, 0, 1);
    run_with_policy(test_separate_full_first_queue, 0, 1);
    run_with_policy(test_separate_quiet_tx, 0, 1);
    run_with_policy(test_separate_poll_errors, 0, 1);
    run_with_policy(test_separate_retirement_drain, 0, 1);
    run_with_policy(test_fault_during_creation, 0, 1);
    run_with_policy(test_ack_during_delete, 0, 1);
    run_with_policy(test_quarantine, 0, 1);
    run_with_policy(test_arena_failed_jfce_retirement, 1, 1);
    run_with_policy(test_arena_failed_final_notifications, 1, 1);
    run_with_policy(test_arena_fork_gate, 1, 1);
    run_with_policy(test_concurrent_create_retire, 1, 1);
    puts("URMA shared contexts: reuse, bounded keys, routing, fatal isolation, "
         "ACK progress, quarantine, concurrency, fork, bounded registered arena reuse, separate TX/RX CQ "
         "and startup SEND place-order contracts passed");
    return 0;
}
