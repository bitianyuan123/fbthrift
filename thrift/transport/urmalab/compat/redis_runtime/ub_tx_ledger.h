/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_TX_LEDGER_H
#define UB_TX_LEDGER_H
#include <errno.h>
#include <stdint.h>
#include <string.h>

/* Developer-only ownership ledger, not enabled by any native transport path.
 * Using a later CQE to reclaim earlier SEND source storage requires a separate
 * proof of this provider's SEND completion ordering and coverage contract.
 * READ fencing or a successful benchmark is not that proof. One owner only;
 * all storage is fixed before I/O, and no function allocates, locks, or polls.
 */
#define UB_TX_LEDGER_CAPACITY 256u

typedef struct ub_tx_ledger_ticket {
  uint64_t sequence, generation;
  uintptr_t cookie; /* Opaque caller pin/slot identity, never dereferenced. */
  unsigned signaled;
} ub_tx_ledger_ticket;
typedef struct ub_tx_ledger {
  ub_tx_ledger_ticket records[UB_TX_LEDGER_CAPACITY];
  uint64_t generation, next_sequence, prepared_sequence;
  unsigned head, count, prepared_count, quarantined;
} ub_tx_ledger;

static inline int ub_tx_ledger_init(ub_tx_ledger *l, uint64_t generation) {
  if (!l || !generation) {
    errno = EINVAL;
    return -1;
  }
  memset(l, 0, sizeof(*l));
  l->generation = generation;
  l->next_sequence = 1;
  return 0;
}
static inline unsigned ub_tx_ledger_index(const ub_tx_ledger *l,
                                          unsigned offset) {
  return (l->head + offset) % UB_TX_LEDGER_CAPACITY;
}
/* Reserve before constructing/posting WRs. The final WR always requests a CQE,
 * including a short tail batch. Pins in cookies belong to this ledger until
 * commit rejects an unaccepted suffix, a validated CQ covers them, or the
 * caller establishes provider retirement and invokes retire(). */
static inline int ub_tx_ledger_prepare(ub_tx_ledger *l, unsigned count,
                                       unsigned signal_every,
                                       const uintptr_t *cookies,
                                       ub_tx_ledger_ticket *out) {
  if (!l || !l->generation || !count || count > UB_TX_LEDGER_CAPACITY ||
      !signal_every || !cookies || !out) {
    errno = EINVAL;
    return -1;
  }
  if (l->quarantined) {
    errno = EIO;
    return -1;
  }
  if (l->prepared_count) {
    errno = EBUSY;
    return -1;
  }
  if (count > UB_TX_LEDGER_CAPACITY - l->count) {
    errno = EAGAIN;
    return -1;
  }
  if (l->next_sequence > UINT64_MAX - count) {
    errno = EOVERFLOW;
    return -1;
  }
  l->prepared_sequence = l->next_sequence;
  for (unsigned i = 0; i < count; i++) {
    ub_tx_ledger_ticket t = {
        .sequence = l->next_sequence++,
        .generation = l->generation,
        .cookie = cookies[i],
        .signaled = (i + 1 == count || (i + 1) % signal_every == 0)};
    l->records[ub_tx_ledger_index(l, l->count + i)] = t;
    out[i] = t;
  }
  l->count += count;
  l->prepared_count = count;
  return 0;
}
/* Known partial acceptance pins exactly the accepted prefix; the caller may
 * release the unaccepted suffix pins after success. The accepted prefix can
 * end before its planned signaled WR: needs_signal() then requires another
 * real signaled SEND before that prefix is eligible for CQ reclamation.
 * Unknown acceptance quarantines every candidate; no speculative unpin. */
static inline int ub_tx_ledger_commit(ub_tx_ledger *l,
                                      ub_tx_ledger_ticket first,
                                      unsigned accepted, int acceptance_known) {
  if (!l || !l->prepared_count || first.generation != l->generation ||
      first.sequence != l->prepared_sequence || accepted > l->prepared_count) {
    errno = EINVAL;
    return -1;
  }
  if (l->quarantined) {
    errno = EIO;
    return -1;
  }
  if (!acceptance_known) {
    l->prepared_count = 0;
    l->prepared_sequence = 0;
    l->quarantined = 1;
    errno = EIO;
    return -1;
  }
  l->count -= l->prepared_count - accepted;
  l->prepared_count = 0;
  l->prepared_sequence = 0;
  return 0;
}
static inline int ub_tx_ledger_needs_signal(const ub_tx_ledger *l) {
  if (!l || !l->generation || l->quarantined || l->prepared_count) {
    errno = EINVAL;
    return -1;
  }
  return l->count && !l->records[ub_tx_ledger_index(l, l->count - 1)].signaled;
}
/* Only the oldest outstanding signaled CQ is accepted. A duplicate, wrong
 * generation, unsignaled or out-of-order CQ releases nothing and quarantines
 * remaining pins. Output buffers and *released remain unchanged on failure.
 * Capacity failure permits retry with a larger preallocated output array. */
static inline int ub_tx_ledger_complete(ub_tx_ledger *l, uint64_t generation,
                                        uint64_t sequence,
                                        ub_tx_ledger_ticket *out,
                                        unsigned capacity, unsigned *released) {
  if (!l || !l->generation || !out || !released) {
    errno = EINVAL;
    return -1;
  }
  if (l->quarantined) {
    errno = EIO;
    return -1;
  }
  if (l->prepared_count) {
    errno = EBUSY;
    return -1;
  }
  unsigned covered = 0;
  while (covered < l->count) {
    if (l->records[ub_tx_ledger_index(l, covered++)].signaled)
      break;
  }
  if (generation != l->generation || !covered ||
      !l->records[ub_tx_ledger_index(l, covered - 1)].signaled ||
      l->records[ub_tx_ledger_index(l, covered - 1)].sequence != sequence) {
    l->quarantined = 1;
    errno = EPROTO;
    return -1;
  }
  if (capacity < covered) {
    errno = ENOSPC;
    return -1;
  }
  for (unsigned i = 0; i < covered; i++)
    out[i] = l->records[ub_tx_ledger_index(l, i)];
  l->head = ub_tx_ledger_index(l, covered);
  l->count -= covered;
  *released = covered;
  return 0;
}
/* Call only AFTER the provider has proved DMA quiescent / destruction complete.
 * This is not a timeout recovery API. It returns all remaining pins, including
 * uncertain posts and prepared-but-uncommitted records, then starts a strictly
 * newer generation so stale CQEs cannot reclaim a reused source. */
static inline int ub_tx_ledger_retire(ub_tx_ledger *l, uint64_t next_generation,
                                      ub_tx_ledger_ticket *out,
                                      unsigned capacity, unsigned *released) {
  if (!l || !l->generation || !out || !released ||
      next_generation <= l->generation) {
    errno = EINVAL;
    return -1;
  }
  if (capacity < l->count) {
    errno = ENOSPC;
    return -1;
  }
  unsigned count = l->count;
  for (unsigned i = 0; i < count; i++)
    out[i] = l->records[ub_tx_ledger_index(l, i)];
  (void)ub_tx_ledger_init(l, next_generation);
  *released = count;
  return 0;
}
#endif
