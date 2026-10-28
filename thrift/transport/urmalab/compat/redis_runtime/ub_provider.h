/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_PROVIDER_H
#define UB_PROVIDER_H
#include "ub_stream.h"
#include "ub_registered_pool_internal.h"
#include "ub_resource_config.h"
#include "ub_limits.h"
#include <stdint.h>
#define UB_ENDPOINT_SIZE 40u
#define UB_WRITE_WINDOW_SIZE 64u
#define UB_READ_WINDOW_SIZE 64u
#define UB_PROFILE_NATIVE 1u
#define UB_PROFILE_NATIVE_CTP 2u
#define UB_PROFILE_BOND_IODIE_CTP 3u
#define UB_PROFILE_BOND_PORT_RTP 4u
#define UB_PROFILE_BOND_PORT_CTP 5u
#define UB_PROFILE_MOCK 0x4d4f434bu
#define UB_COMPLETION_BUDGET 64u
#define UB_REPOST_PENDING 1
#define UB_REPOST_WAIT 0u
#define UB_REPOST_DONE 1u
#define UB_REPOST_RETRY 2u
#define UB_PROVIDER_EVENT_COMPLETION (1u << 0) /* fds[0]: JFCE */
#define UB_PROVIDER_EVENT_READ_COMPLETION (1u << 2) /* fds[2]: READ TX JFCE */
#define UB_PROVIDER_EVENT_CONTROL (1u << 1)    /* fds[1]: worker/async notification */

typedef struct ub_provider ub_provider;
typedef struct ub_completion {
    unsigned slot; /* RX: software buffer lease; TX: send slot. Both < configured slots. */
    unsigned length;
    int receive;
    int error;
} ub_completion;
typedef int (*ub_mock_send_fn)(void *, unsigned, const void *, size_t);
/* log_id correlates the stream and asynchronous provider workers. */
ub_provider *ub_provider_create(const ub_config *, ub_mock_send_fn, void *, char *, size_t, uint64_t log_id);
uint32_t ub_provider_profile(const ub_config *);
const char *ub_provider_name(void);
/* Effective process policy, not the possibly changed environment. */
const char *ub_provider_completion_mode(void);
/* Effective native SEND execution-order policy; mock returns not-applicable.
 * Receiver CQ ordering and one local completion per SEND are unchanged. */
const char *ub_provider_wr_place_order(void);
const char *ub_provider_rx_cq_mode(void);
unsigned ub_provider_rx_worker_spin_us(void);
unsigned ub_provider_rx_worker_adaptive(void);
unsigned ub_provider_rx_replace(void);
unsigned ub_provider_write_notify_prepost(void);
void ub_provider_endpoint(ub_provider *, unsigned char[UB_ENDPOINT_SIZE]);
/* Connect may complete asynchronously; ready is 1, pending is 0, error is -1. */
int ub_provider_connect(ub_provider *, const unsigned char[UB_ENDPOINT_SIZE]);
/* WRITE only: fixed, endian-defined base segment descriptor exchanged once
 * during the cold handshake. Import is performed on the connect worker. */
int ub_provider_window(ub_provider *, unsigned char[UB_WRITE_WINDOW_SIZE]);
int ub_provider_import_window(ub_provider *, const unsigned char[UB_WRITE_WINDOW_SIZE]);
/* WRITE wire FIN/FIN_ACK is sent only after all source DMA completed and
 * prohibits future writes. Only that protocol proof permits target release;
 * a timeout or TCP EOF alone never calls this function. */
void ub_provider_peer_quiesced(ub_provider *);
/* Opt-in READ source windows are independent, READ-only registrations of the
 * connection TX pool. Descriptor: magic/version/capacity/count, followed by
 * the same segment/token fields as WRITE; stride = segment length / count.
 * Export exposes the source until peer_quiesced proves no future remote READ.
 * Both descriptors must arrive before the connect worker can run. */
int ub_provider_read_supported(ub_provider *);
int ub_provider_read_window(ub_provider *, unsigned char[UB_READ_WINDOW_SIZE]);
int ub_provider_import_read_window(ub_provider *, const unsigned char[UB_READ_WINDOW_SIZE]);
/* READ uses a free ordinary TX slot and returns a TX completion with its byte
 * length. Caller owns and pins target until CQ or successful retirement.
 * 0 accepted, -1 proven unposted, -2 uncertain (retain complete closure).
 * source_chunk is zero-based; every access is bounded by peer capacity. */
int ub_provider_read(ub_provider *, unsigned tx_slot, unsigned source_chunk, size_t source_offset, const ub_registered_span *target, size_t length);
/* Compatibility target: current RX slot payload storage, held by the stream
 * until READ completion and normal consume/repost. Never allocates/registers. */
int ub_provider_read_scratch(ub_provider *, unsigned tx_slot, unsigned source_chunk, size_t source_offset, unsigned rx_slot, size_t length);
/* Developer mock control DATA only: append to one pending READ target;
 * generates its completion exactly once when the requested length is filled.
 * Native rejects this entry. The stream validates peer/session/op identity. */
int ub_provider_mock_read_complete(ub_provider *, unsigned tx_slot, const void *, size_t);
int ub_provider_ready(ub_provider *);
int ub_provider_fds(ub_provider *, int *, unsigned);
void *ub_provider_tx(ub_provider *, unsigned);
/* RX completion leases retain stable bytes until successful repost (0) or a
 * DONE acknowledgment. Replacement mode decouples this ID from hardware RQ
 * identifiers; callers must neither infer the physical slot nor retain the
 * pointer after returning a consumed lease. */
void *ub_provider_rx(ub_provider *, unsigned);
unsigned ub_provider_tx_pool_count(ub_provider *);
size_t ub_provider_tx_pool_capacity(ub_provider *);
void *ub_provider_tx_pool_data(ub_provider *, unsigned);
/* One WR per call. -1 is known unposted, -2 has uncertain acceptance. */
int ub_provider_send(ub_provider *, unsigned, size_t);
typedef struct ub_send_request {
    unsigned slot;
    size_t length;
    unsigned registered_buffer; /* 0: original TX slot; index+1: registered chunk. */
    size_t registered_offset, registered_length;
    /* At most two already pinned pool spans mixed with scratch bytes at
     * their original frame offsets. No extra WR or control exchange. */
    unsigned external_count;
    const ub_registered_span *external_source[2];
    size_t external_offset[2];
} ub_send_request;
void *ub_provider_source_context(ub_provider *);
int ub_provider_source_supported(ub_provider *);
/* Actual usable SGEs per mixed frame, including scratch header/gaps/tail.
 * Zero disables external sources; nonzero is 2..5, never a promise that two
 * external spans plus all gaps fit. The frame must remain one WR. */
unsigned ub_provider_source_sge_capacity(ub_provider *);
/* One bounded WR chain, with one completion per WR. Success accepts all.
 * Prevalidation failure is known unposted (-1). Any API error for a chain
 * with more than one WR is uncertain (-2): pin the entire batch and retire
 * the connection, without replay. bad_wr is not a portable prefix receipt
 * through providers which validate or translate the complete input list. */
int ub_provider_send_batch(ub_provider *, const ub_send_request *, unsigned);
/* Fully consumed RX lease only. Zero alone permits receive credit: both
 * consumption and successful hardware post are then proven. Replacement
 * mode may have posted a spare buffer before delivery, so zero can simply
 * return ownership without a new post or worker ACK round trip.
 * UB_REPOST_PENDING queues asynchronous
 * work without credit; collect its ACK with ub_provider_repost_check.
 * Until ACK/retirement the slot must not be reused or submitted again.
 * -1 is known unposted;
 * -2 is ambiguous acceptance and requires retirement without retry/grant. */
int ub_provider_repost(ub_provider *, unsigned);
/* Bounded chain of fully consumed receive slots. Prevalidates the entire list;
 * no allocation. Any multi-WR API error pins all slots and returns -2, even if
 * bad_wr points into the original list. count=1 delegates the single API. */
int ub_provider_repost_batch(ub_provider *, const unsigned *slots, unsigned count);
/* Owner-only, bounded check of already accepted asynchronous slots. No post,
 * allocation or waiting. Validates the entire list before consuming any ACK.
 * DONE consumes exactly one successful post ACK; WAIT remains worker-owned;
 * RETRY proves unposted and permits resubmission. Error grants nothing.
 * Slots remain pinned across all three outcomes until safe consumption/retire.
 */
int ub_provider_repost_check(ub_provider *, const unsigned *slots, unsigned char *states, unsigned count);
/* Owner-only level interest in successful asynchronous repost notifications.
 * Enabled by default. Disabling only suppresses successful ACK-only wakes:
 * DATA, proven-unposted RETRY and faults still notify. Enabling publishes the
 * interest and rechecks already completed ACKs, so a concurrent publication
 * cannot be lost. It never consumes an ACK or grants credit. Synchronous
 * providers ignore this hint; any notification error remains a provider fault.
 */
void ub_provider_repost_notify(ub_provider *, int enabled);
/* events reports readable/error/hangup descriptors from ub_provider_fds.
 * CQ polling remains opportunistic even when no notification is pending. */
int ub_provider_poll(ub_provider *, ub_completion *, unsigned, unsigned events);
/* Developer mock injection paths; native rejects them. */
int ub_provider_mock_receive(ub_provider *, const void *, size_t);
int ub_provider_mock_sent(ub_provider *, unsigned);
const char *ub_provider_error(ub_provider *);
size_t ub_provider_memory(ub_provider *);
/* Fills only UB_NATIVE_STATS_FIELDS; mock supplies zeros. */
void ub_provider_get_stats(ub_stats *);
/* Retire proves no future DMA for this connection's resources. A shared
 * context may remain active for other connections or idle process reuse.
 * Returns 1 done, 0 pending, -1 uncertain. */
int ub_provider_retire(ub_provider *);
/* Copies a retirement snapshot without reading mutable worker-owned strings. */
void ub_provider_retirement_diagnostic(ub_provider *, char *, size_t);
/* Frees only after successful retire; failure retains the complete closure. */
int ub_provider_destroy(ub_provider *);
#endif
