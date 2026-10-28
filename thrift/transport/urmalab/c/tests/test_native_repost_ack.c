/* SPDX-License-Identifier: BSD-3-Clause
 * The production ACK reader must validate a whole batch before opening any
 * next-generation receive gate. No URMA device is modeled by this test. */
#define main native_context_fixture_main
#include "test_native_context.c"
#undef main

struct notify_race {
    ub_provider *p;
    pthread_barrier_t barrier;
};
static void notify_barrier(pthread_barrier_t *barrier) {
    int rc = pthread_barrier_wait(barrier);
    assert(!rc || rc == PTHREAD_BARRIER_SERIAL_THREAD);
}
static void *notify_producer(void *arg) {
    struct notify_race *race = arg;
    for (unsigned turn = 0; turn < 1000; turn++) {
        notify_barrier(&race->barrier);
        atomic_store_explicit(&race->p->rx_exec->repost[0], RX_SLOT_ACK,
                              memory_order_release);
        rx_repost_complete_notify(race->p, 0);
        notify_barrier(&race->barrier);
    }
    return NULL;
}
static void test_notify_interest(void) {
    ub_provider *p = calloc(1, sizeof(*p));
    assert(p);
    p->slots = UB_MAX_SLOTS;
    assert(!rx_executor_prepare(p));
    struct ub_rx_executor *r = p->rx_exec;
    assert(atomic_load(&r->repost_notify));

    /* High window: a successful ACK alone stays quiet. Arming after the
     * publication must recover it without consuming the ACK or a slot grant. */
    ub_provider_repost_notify(p, 0);
    atomic_store_explicit(&r->repost[255], RX_SLOT_ACK, memory_order_release);
    rx_repost_complete_notify(p, 0);
    assert(!atomic_load(&r->owner_pending));
    ub_provider_repost_notify(p, 1);
    assert(atomic_load(&r->owner_pending));
    assert(atomic_load(&r->repost[255]) == RX_SLOT_ACK);
    assert(!rx_event_read(r->owner_fd, &r->owner_pending));
    atomic_store(&r->repost[255], RX_SLOT_POSTED);

    /* Arm first; interest stays live across multiple ACK batches and owner
     * drains. RETRY independently notifies even while success is disabled. */
    for (unsigned i = 0; i < 3; i++) {
        atomic_store_explicit(&r->repost[i], RX_SLOT_ACK, memory_order_release);
        rx_repost_complete_notify(p, 0);
        assert(atomic_load(&r->owner_pending));
        assert(atomic_load(&r->repost_notify));
        assert(!rx_event_read(r->owner_fd, &r->owner_pending));
        atomic_store(&r->repost[i], RX_SLOT_POSTED);
    }
    ub_provider_repost_notify(p, 0);
    atomic_store_explicit(&r->repost[0], RX_SLOT_RETRY, memory_order_release);
    rx_repost_complete_notify(p, 1);
    assert(atomic_load(&r->owner_pending));
    assert(!rx_event_read(r->owner_fd, &r->owner_pending));

    /* The same atomic RMW orders either side of concurrent publication/arm.
     * After both finish, there must be an owner token in every interleaving. */
    struct notify_race race = {.p = p};
    assert(!pthread_barrier_init(&race.barrier, NULL, 2));
    pthread_t producer;
    assert(!pthread_create(&producer, NULL, notify_producer, &race));
    for (unsigned turn = 0; turn < 1000; turn++) {
        ub_provider_repost_notify(p, 0);
        atomic_store(&r->repost[0], RX_SLOT_QUEUED);
        notify_barrier(&race.barrier);
        ub_provider_repost_notify(p, 1);
        notify_barrier(&race.barrier);
        assert(atomic_load(&r->owner_pending));
        assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
        assert(!rx_event_read(r->owner_fd, &r->owner_pending));
    }
    assert(!pthread_join(producer, NULL));
    assert(!pthread_barrier_destroy(&race.barrier));
    ub_provider_repost_notify(p, 0);
    assert(rx_executor_fail(p, "test fault with success notifications off", EIO) == -1);
    assert(atomic_load(&r->owner_pending));
    rx_executor_free(p);
    free(p);
}

static void test_ack_batch(void) {
    ub_provider *p = calloc(1, sizeof(*p));
    assert(p);
    p->slots = UB_MAX_SLOTS;
    assert(!rx_executor_prepare(p));
    struct ub_rx_executor *r = p->rx_exec;
    unsigned slots[UB_MAX_SLOTS];
    unsigned char states[UB_MAX_SLOTS];
    for (unsigned i = 0; i < UB_MAX_SLOTS; i++) {
        slots[i] = i;
        atomic_store(&r->repost[i], RX_SLOT_ACK);
    }
    /* A malformed final entry cannot consume an earlier successful ACK. */
    slots[UB_MAX_SLOTS - 1] = 0;
    assert(ub_provider_repost_check(p, slots, states, UB_MAX_SLOTS) == -1 &&
           errno == EINVAL);
    assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
    slots[UB_MAX_SLOTS - 1] = UB_MAX_SLOTS;
    assert(ub_provider_repost_check(p, slots, states, UB_MAX_SLOTS) == -1 &&
           errno == EINVAL);
    assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
    slots[UB_MAX_SLOTS - 1] = UB_MAX_SLOTS - 1;
    atomic_store(&r->repost[UB_MAX_SLOTS - 1], RX_SLOT_POSTED);
    assert(ub_provider_repost_check(p, slots, states, UB_MAX_SLOTS) == -1 &&
           errno == EPROTO);
    assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
    atomic_store(&r->repost[UB_MAX_SLOTS - 1], RX_SLOT_ACK);

    /* Mixed results never turn WAIT into success or consume known-unposted
     * retry state. A second check cannot grant the same ACK twice. */
    atomic_store(&r->repost[1], RX_SLOT_QUEUED);
    atomic_store(&r->repost[2], RX_SLOT_RETRY);
    assert(!ub_provider_repost_check(p, slots, states, UB_MAX_SLOTS));
    for (unsigned i = 0; i < UB_MAX_SLOTS; i++) {
        assert(states[i] == (i == 1   ? UB_REPOST_WAIT
                             : i == 2 ? UB_REPOST_RETRY
                                      : UB_REPOST_DONE));
        assert(atomic_load(&r->repost[i]) == (i == 1   ? RX_SLOT_QUEUED
                                              : i == 2 ? RX_SLOT_RETRY
                                                       : RX_SLOT_POSTED));
    }
    assert(ub_provider_repost_check(p, slots, states, 1) == -1 &&
           errno == EPROTO);

    /* A completion from the next receive generation remains gated until its
     * prior repost ACK is consumed, then is delivered exactly once. */
    ub_provider_repost_notify(p, 0);
    atomic_store(&r->repost[1], RX_SLOT_ACK);
    r->cq[0] = (ub_completion){.slot = 1, .length = 128};
    atomic_store(&r->cq_tail, 1);
    ub_completion out;
    assert(!rx_owner_pop(p, &out, 1));
    assert(!ub_provider_repost_check(p, slots + 1, states, 1));
    assert(states[0] == UB_REPOST_DONE);
    assert(rx_owner_pop(p, &out, 1) == 1 && out.slot == 1 && out.length == 128);
    assert(!rx_owner_pop(p, &out, 1));

    atomic_store(&r->repost[0], RX_SLOT_ACK);
    atomic_store(&r->fault, EIO);
    assert(ub_provider_repost_check(p, slots, states, 1) == -1 && errno == EIO);
    assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
    atomic_store(&r->fault, 0);
    p->retire_started = 1;
    assert(ub_provider_repost_check(p, slots, states, 1) == -1 &&
           errno == EINVAL);
    assert(atomic_load(&r->repost[0]) == RX_SLOT_ACK);
    p->retire_started = 0;
    assert(ub_provider_repost_check(p, slots, states, 0) == -1 &&
           errno == EINVAL);
    assert(ub_provider_repost_check(p, NULL, states, 1) == -1 && errno == EINVAL);
    rx_executor_free(p);
    free(p);
}

int main(void) {
    test_notify_interest();
    test_ack_batch();
    puts("native batch ACK validation, level notification races and receive gate: OK");
    return 0;
}
