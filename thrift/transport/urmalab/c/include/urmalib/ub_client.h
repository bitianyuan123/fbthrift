/* Copyright (c) 2026 Contributors. All rights reserved.
 * SPDX-License-Identifier: BSD-3-Clause */
#ifndef UB_CLIENT_H
#define UB_CLIENT_H

#include "ub_stream.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ub_client ub_client;

/* All deadlines are absolute CLOCK_MONOTONIC milliseconds. No DNS is performed:
 * host must be a numeric IPv4/IPv6 address or "localhost". Each client has one
 * owning thread. Neither the client nor its buffers may be used after fork.
 * Once native liburma has initialized, a fork child must exec before even
 * creating a new client; process-wide provider locks are inherited too. */
int64_t ub_client_now_ms(void);
/* Start never waits for TCP or provider initialization. The returned client
 * owns a stable notification fd through all connection phases. source is an
 * optional numeric bind address. Config strings are copied. Initialization
 * queue pressure is retried by progress until the connection deadline. */
ub_client *ub_client_connect_start(const char *host, unsigned port,
                                   const char *source, const ub_config *config,
                                   int64_t deadline_ms, char *error,
                                   size_t error_size);
/* Blocking convenience wrapper around start/progress. */
ub_client *ub_client_connect(const char *host, unsigned port,
                             const ub_config *config, int64_t deadline_ms,
                             char *error, size_t error_size);

/* Synchronous operations preserve short read/write semantics. A positive write
 * return transfers buffer ownership back to the caller, not execution
 * certainty. Do not replay a command after an ambiguous timeout or connection
 * failure. */
ssize_t ub_client_read(ub_client *client, void *data, size_t size,
                       int64_t deadline_ms);
ssize_t ub_client_writev(ub_client *client, const struct iovec *iov, int count,
                         int64_t deadline_ms);

/* Explicit asynchronous API. The fd is a notification source, not a data fd.
 * Poll it for POLLIN, then call progress and inspect readiness. Call progress
 * at least every 10 ms even without notifications. Operations return EAGAIN
 * when application-visible readiness is absent; a CQ event alone is not ready.
 * This also drives clients returned by connect_start. The descriptor is
 * borrowed: do not close it directly. Before close/dispose, remove its watches
 * from every application poller and stop callbacks using the client. Transport
 * retirement retains a duplicate of the same epoll open file, so closing the
 * SDK's numeric fd alone does not automatically remove an outer epoll watch.
 */
int ub_client_get_event_fd(const ub_client *client);
/* Cold-path negotiated protocol snapshot; EAGAIN before establishment.
 * Any failure leaves info untouched, including fork ownership rejection. */
int ub_client_get_protocol(const ub_client *client, ub_protocol_info *info);
int ub_client_get_write_post(const ub_client *, ub_write_post_info *);
/* Real control socket options; EAGAIN while the initialization worker owns it.
 */
int ub_client_keepalive(ub_client *client, int interval);
int ub_client_tcp_user_timeout(ub_client *client, unsigned timeout);
int ub_client_progress(ub_client *client);
/* Progress and return the resulting readiness without a second query. ready
 * may be NULL. The snapshot lasts until the next client mutation. An ownership
 * failure returns -1 with errno=ECHILD without touching ready; other failures
 * return -1 and publish UB_READY_ERROR when ready is non-NULL.
 */
int ub_client_progress_ready(ub_client *client, unsigned *ready);
/* Optional flat event-loop integration. Replace the aggregate-fd watch with
 * these borrowed sources, refresh interests after every I/O/progress mutation,
 * and pass the OR of read_events/write_events for each observed readiness.
 * Do not read the descriptors yourself. Keep periodic ordinary progress for
 * deadlines/retries. Remove ALL watches before dispose/close/reconnect and
 * stop callbacks first. Never drive a client concurrently from two loops.
 * Capacity must be at least UB_STREAM_MAX_EVENT_SOURCES. */
/* Cached refresh hint only, no syscall or process validation. It authorizes
 * no descriptor operation; event_sources/progress/I/O retain ownership checks.
 */
int ub_client_event_sources_changed(const ub_client *client);
int ub_client_event_sources(ub_client *client, ub_event_source *sources,
                            unsigned capacity);
int ub_client_progress_ready_events(ub_client *client, unsigned events,
                                    unsigned *ready);
/* Bounded direct probe for an already active owner: 1..16 polls, 0..100 us
 * relative budget measured here with CLOCK_MONOTONIC (zero does no polling).
 * wanted contains READ/WRITE only; EOF/error/source changes and connecting
 * clients return immediately. Persistent WRITE does not stop a READ probe.
 * No application callbacks run; one live PID is shared only within this call.
 * Caller must cap budget to its remaining activity lease and yield through
 * its ordinary event loop between batches. Empty polls never renew that lease.
 * ready/polls stay untouched on ownership or argument rejection. */
int ub_client_progress_ready_batch(ub_client *, unsigned wanted,
                                   unsigned max_polls, unsigned budget_us,
                                   unsigned *ready, unsigned *polls);
/* Last complete state observed by SDK progress/I/O; keeps process validation.
 * Incoming provider events become visible through the next progress call. */
unsigned ub_client_readiness(const ub_client *client);
/* Pure advisory copy of the same snapshot, without process validation or
 * syscalls. Only choose whether to call progress or attempt I/O with it; it
 * never authorizes touching descriptors or user buffers. All real operations
 * still validate ownership and reject fork children before accessing either. */
unsigned ub_client_readiness_hint(const ub_client *client);
/* Same pure owner-only advisory contract as readiness_hint. Returns the
 * currently bounded capacity of one nonblocking write without progressing or
 * reserving resources; zero covers pending/error and credit/slot starvation.
 * Call progress/real I/O to validate ownership and resolve errors. Even a
 * positive hint cannot promise acceptance by the provider. */
size_t ub_client_write_budget_hint(const ub_client *client);
ssize_t ub_client_read_some(ub_client *client, void *data, size_t size);
/* Explicit owner-driven continuation: after this call, inspect the readiness
 * snapshot and schedule another read while READ remains, without waiting for
 * a new descriptor event. In particular, preserve that work across fairness
 * budgets and temporarily disabled readers. This may avoid residual-RX
 * software wakes; retry/credit/FIN/error notifications remain. The ordinary
 * read_some/read APIs retain their descriptor-driven notification contract. */
ssize_t ub_client_read_some_deferred(ub_client *client, void *data,
                                     size_t size);
/* Same transient RX view contract as ub_stream_rx_peek/consume. No progress;
 * owner must drive events and preserve buffered-read continuation. */
int ub_client_rx_peek(ub_client *, ub_rx_span *);
ssize_t ub_client_rx_consume(ub_client *, const ub_rx_span *, size_t length);
ssize_t ub_client_writev_some(ub_client *client, const struct iovec *iov,
                              int count);
/* Explicit registered-buffer leases; identical ownership rules to stream.
 * These calls never drive progress or create/register a buffer. Acquire needs
 * CONNECTED; release remains available after failure for caller cleanup. */
int ub_client_tx_buffer_acquire(ub_client *, size_t minimum, unsigned *buffer,
                                void **data, size_t *capacity);
int ub_client_tx_buffer_release(ub_client *, unsigned buffer);
int ub_client_tx_buffer_busy(const ub_client *, unsigned buffer);
ssize_t ub_client_write_registered_some(ub_client *, unsigned buffer,
                                        size_t offset, size_t length);
/* Optional negotiated receiver-READ rendezvous. Offer accepts a whole logical
 * byte range or nothing, and pins its registered chunk until the remote READ
 * acknowledgement. Descriptor TX alone never permits overwriting the source.
 * tx_buffer_release may drop the caller's handle while the transport keeps its
 * pin; after releasing that handle, the caller must not access the pointer.
 * Unsupported peers retain ordinary registered writes. No progress/register. */
int ub_client_read_offer_supported(const ub_client *);
ssize_t ub_client_write_read_offer_some(ub_client *, unsigned buffer,
                                        size_t offset, size_t length);
/* Same acceptance/pin rules, with a <=1024-byte application prefix carried in the
 * descriptor instead of a separate data WR. Result is prefix+body bytes. */
ssize_t ub_client_write_read_offer_prefixed_some(ub_client *, unsigned buffer,
                                                 size_t offset,
                                                 size_t prefix_length,
                                                 size_t body_length);
size_t ub_client_pending_output(const ub_client *client);
const char *ub_client_error(const ub_client *client);
/* Returns the saved stream error, or zero if none; ECHILD after fork. */
int ub_client_errno(const ub_client *client);

/* Nonblocking disposal; unregister the notification fd before calling.
 * Caller must periodically maintain while detached
 * clients remain. Returns the number still retiring; each call does bounded
 * work. New connects also maintain. Process-wide live + detached clients are
 * bounded. New connects reject quarantined DMA or frozen failed-context arena
 * cache with ENOBUFS; healthy cache has its own explicit process budget. */
void ub_client_dispose(ub_client *client);
size_t ub_client_maintenance(void);

/* Unregister the notification fd before calling. An owner-process call always
 * consumes the wrapper, including timeout/quarantine errors; never retry close
 * or access it afterward. A fork-child call returns -1/ECHILD without consuming
 * the inherited wrapper; the original process retains cleanup responsibility.
 * Returns -1 if drain timed out or DMA resources
 * had to be quarantined. Pass a deadline covering both config.drain_ms and
 * config.retire_ms (defaults 1000 ms each), plus scheduling allowance; a
 * shorter caller deadline is respected and may force quarantine. Subsequent
 * connects perform bounded safe reaping; long-lived SDK loops can also call
 * ub_stream_reap_quarantine. Error text must be copied before closing. */
int ub_client_close(ub_client *client, int graceful, int64_t deadline_ms);

#ifdef __cplusplus
}
#endif
#endif
