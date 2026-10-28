/* SPDX-License-Identifier: BSD-3-Clause
 * Experimental WRITE protocol accounting. No URMA calls or hot allocation.
 * This module is exercised by the developer probe; the RESP transport remains
 * SEND/RECV until remote visibility and descriptor import are hardware-proven.
 */
#ifndef UB_WRITE_RING_H
#define UB_WRITE_RING_H
#include <errno.h>
#include <stdint.h>
#include <string.h>

#define UB_WRITE_RING_MAX 256u
typedef struct ub_write_descriptor {
    uint64_t epoch, sequence, begin, length;
} ub_write_descriptor;
typedef struct ub_write_plan {
    ub_write_descriptor descriptor;
    uint64_t offset[2], length[2]; /* At most two remote spans at ring wrap. */
} ub_write_plan;
typedef struct ub_write_record {
    ub_write_descriptor descriptor;
    unsigned local_complete;
} ub_write_record;
typedef struct ub_write_ring {
    uint64_t epoch, capacity, produced, consumed;
    uint64_t head, next, acknowledged;
    unsigned limit, quarantined;
    ub_write_record record[UB_WRITE_RING_MAX];
} ub_write_ring;
typedef struct ub_write_receiver {
    uint64_t epoch, capacity, received, consumed, next, acknowledged;
    unsigned limit, quarantined;
    ub_write_descriptor pending[UB_WRITE_RING_MAX];
} ub_write_receiver;

static inline int ub_write_fail(int error) {
    errno = error;
    return -1;
}
static inline int ub_write_descriptor_equal(const ub_write_descriptor *a, const ub_write_descriptor *b) {
    return a->epoch == b->epoch && a->sequence == b->sequence && a->begin == b->begin && a->length == b->length;
}
static inline int ub_write_ring_init(ub_write_ring *r, uint64_t epoch, uint64_t capacity, unsigned notifications) {
    if (!r || !epoch || !capacity || capacity > UINT64_MAX / 2 || !notifications || notifications > UB_WRITE_RING_MAX)
        return ub_write_fail(EINVAL);
    memset(r, 0, sizeof(*r));
    r->epoch = epoch;
    r->capacity = capacity;
    r->limit = notifications;
    return 0;
}
/* Preparing changes no state: an unposted request has no peer-visible lease.
 * One owner serializes prepare/post/commit, just as the current stream does. */
static inline int ub_write_ring_prepare(const ub_write_ring *r, uint64_t length, ub_write_plan *plan) {
    if (!r || !plan || !r->epoch || !length || length > r->capacity) return ub_write_fail(EINVAL);
    if (r->quarantined) return ub_write_fail(EIO);
    if (r->next == UINT64_MAX || r->produced > UINT64_MAX - length) return ub_write_fail(EOVERFLOW);
    if (r->next - r->head == r->limit || length > r->capacity - (r->produced - r->consumed))
        return ub_write_fail(EAGAIN);
    ub_write_plan value = {.descriptor = {r->epoch, r->next, r->produced, length}};
    value.offset[0] = r->produced % r->capacity;
    value.length[0] = r->capacity - value.offset[0];
    if (value.length[0] > length) value.length[0] = length;
    value.length[1] = length - value.length[0];
    *plan = value;
    return 0;
}
/* accepted=1: all data spans AND their ordered notification were accepted.
 * accepted=0: provably none accepted; accepted=-1: uncertain or data-only
 * partial post. Never replay partially visible remote writes on a new lease. */
static inline int ub_write_ring_commit(ub_write_ring *r, const ub_write_plan *plan, int accepted) {
    ub_write_plan expected;
    if (!r || !plan || accepted < -1 || accepted > 1) return ub_write_fail(EINVAL);
    if (ub_write_ring_prepare(r, plan->descriptor.length, &expected)) {
        if (accepted) r->quarantined = 1;
        return -1;
    }
    if (!ub_write_descriptor_equal(&expected.descriptor, &plan->descriptor) ||
        expected.offset[0] != plan->offset[0] || expected.offset[1] != plan->offset[1] ||
        expected.length[0] != plan->length[0] || expected.length[1] != plan->length[1]) {
        if (accepted) r->quarantined = 1;
        return ub_write_fail(EPROTO);
    }
    if (!accepted) return 0;
    r->record[r->next % r->limit] = (ub_write_record){.descriptor = plan->descriptor};
    r->next++;
    r->produced += plan->descriptor.length;
    if (accepted < 0) {
        r->quarantined = 1;
        return ub_write_fail(EIO);
    }
    return 0;
}
static inline void ub_write_ring_reap(ub_write_ring *r) {
    while (r->head < r->acknowledged && r->record[r->head % r->limit].local_complete) r->head++;
}
/* Return one source lease to the caller only on a matching local completion.
 * Local completion never grants remote ring bytes or notification credits. */
static inline int ub_write_ring_complete(ub_write_ring *r, const ub_write_descriptor *d) {
    if (!r || !d || r->quarantined) return ub_write_fail(EIO);
    if (d->epoch != r->epoch || d->sequence < r->head || d->sequence >= r->next) goto corrupt;
    ub_write_record *record = &r->record[d->sequence % r->limit];
    if (!ub_write_descriptor_equal(&record->descriptor, d) || record->local_complete) goto corrupt;
    record->local_complete = 1;
    ub_write_ring_reap(r);
    return 0;
corrupt:
    r->quarantined = 1;
    return ub_write_fail(EPROTO);
}
/* Cumulative ACK is piggybackable. Duplicated current ACK is harmless; stale,
 * future or incorrectly sized acknowledgements must not grant fresh credit. */
static inline int ub_write_ring_ack(ub_write_ring *r, uint64_t epoch, uint64_t sequence, uint64_t consumed) {
    if (!r || r->quarantined) return ub_write_fail(EIO);
    if (epoch != r->epoch || sequence < r->acknowledged || sequence > r->next) goto corrupt;
    if (sequence == r->acknowledged) {
        if (consumed == r->consumed) return 0;
        goto corrupt;
    }
    const ub_write_descriptor *last = &r->record[(sequence - 1) % r->limit].descriptor;
    if (consumed != last->begin + last->length || consumed < r->consumed) goto corrupt;
    r->consumed = consumed;
    r->acknowledged = sequence;
    ub_write_ring_reap(r);
    return 0;
corrupt:
    r->quarantined = 1;
    return ub_write_fail(EPROTO);
}
static inline int ub_write_receiver_init(ub_write_receiver *r, uint64_t epoch, uint64_t capacity, unsigned notifications) {
    if (!r || !epoch || !capacity || capacity > UINT64_MAX / 2 || !notifications || notifications > UB_WRITE_RING_MAX)
        return ub_write_fail(EINVAL);
    memset(r, 0, sizeof(*r));
    r->epoch = epoch;
    r->capacity = capacity;
    r->limit = notifications;
    return 0;
}
/* visibility_confirmed must come from a validated provider contract/probe;
 * receipt of an arbitrary SEND after WRITE is not assumed to be a DMA fence. */
static inline int ub_write_receiver_accept(ub_write_receiver *r, const ub_write_descriptor *d, int visibility_confirmed) {
    if (!r || !d || r->quarantined) return ub_write_fail(EIO);
    if (!visibility_confirmed) return ub_write_fail(ENOTSUP);
    if (d->epoch != r->epoch || d->sequence != r->next || d->begin != r->received ||
        !d->length || d->length > r->capacity || r->next == UINT64_MAX ||
        r->received > UINT64_MAX - d->length || r->next - r->acknowledged >= r->limit ||
        d->length > r->capacity - (r->received - r->consumed)) {
        r->quarantined = 1;
        return ub_write_fail(EPROTO);
    }
    r->pending[r->next % r->limit] = *d;
    r->received += d->length;
    r->next++;
    return 0;
}
/* Application ownership ends here, not at notification arrival. */
static inline int ub_write_receiver_consume(ub_write_receiver *r, const ub_write_descriptor *d) {
    if (!r || !d || r->quarantined) return ub_write_fail(EIO);
    if (r->acknowledged == r->next || d->sequence != r->acknowledged ||
        !ub_write_descriptor_equal(d, &r->pending[r->acknowledged % r->limit])) {
        r->quarantined = 1;
        return ub_write_fail(EPROTO);
    }
    r->consumed += d->length;
    r->acknowledged++;
    return 0;
}
/* Neither epoch changes nor a TCP disconnect stop old DMA. Only confirmed
 * access revocation / provider retirement authorizes releasing the arena. */
static inline int ub_write_ring_release(ub_write_ring *r, int access_revoked) {
    if (!r || !access_revoked) return ub_write_fail(EBUSY);
    memset(r, 0, sizeof(*r));
    return 0;
}
#endif
