/* SPDX-License-Identifier: BSD-3-Clause
 * Public pool contract with a gated registration backend; no hardware claims.
 */
#define _GNU_SOURCE
#include "ub_registered_pool_internal.h"
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

static int context, other_context;
static pthread_t application;
static atomic_uint register_calls, unregister_calls, worker_health_checks;
static atomic_int registration_gate, entered, register_failure,
    unregister_failure, context_ok = 1;
static void pause_ms(void) { usleep(1000); }
static void *register_memory(void *cookie, void *base, size_t bytes) {
  assert(cookie == &context && base && bytes);
  assert(!pthread_equal(application, pthread_self()));
  long page = sysconf(_SC_PAGESIZE);
  size_t pages = bytes / (size_t)page;
  unsigned char *resident = calloc(pages, 1);
  assert(resident && !mincore(base, bytes, resident));
  for (size_t i = 0; i < pages; i++)
    assert(resident[i] & 1);
  free(resident);
  atomic_fetch_add(&register_calls, 1);
  atomic_store(&entered, 1);
  while (atomic_load(&registration_gate))
    pause_ms();
  return atomic_load(&register_failure) ? NULL : base;
}
static int unregister_memory(void *cookie, void *segment) {
  assert(cookie == &context && segment &&
         !pthread_equal(application, pthread_self()));
  atomic_fetch_add(&unregister_calls, 1);
  return atomic_load(&unregister_failure) ? -1 : 0;
}
static int healthy(void *cookie) {
  assert(cookie == &context);
  int result = atomic_load(&context_ok);
  if (!pthread_equal(application, pthread_self()))
    atomic_fetch_add(&worker_health_checks, 1);
  return result;
}
static void bind_pool(void) {
  application = pthread_self();
  assert(!setenv("KV_URMA_OBJECT_POOL_MIB", "8", 1));
  ub_registered_backend backend = {&context, &context, register_memory,
                                   unregister_memory, healthy};
  assert(ub_registered_pool_enabled());
  assert(!ub_registered_pool_bind(&backend));
}
static void wait_entered(void) {
  for (unsigned i = 0; !atomic_load(&entered) && i < 2000; i++)
    pause_ms();
  assert(atomic_load(&entered));
}
static void *allocate(size_t bytes, size_t *capacity) {
  void *p = NULL;
  for (unsigned i = 0; !p && i < 3000; i++) {
    p = ub_registered_alloc(bytes, capacity);
    if (!p)
      pause_ms();
  }
  assert(p && *capacity >= bytes);
  return p;
}
static int pin(const void *p, size_t n, ub_registered_span *span) {
  int result = -1;
  for (unsigned i = 0; i < 3000; i++) {
    result = ub_registered_pin(p, n, &context, span);
    if (!result || errno != EAGAIN)
      break;
    pause_ms();
  }
  return result;
}
static void test_try_and_lifetime(void) {
  atomic_store(&registration_gate, 1);
  bind_pool();
  wait_entered();
  size_t capacity = 99;
  unsigned before = atomic_load(&register_calls);
  for (unsigned i = 0; i < 100; i++)
    assert(!ub_registered_alloc(50000, &capacity) && !capacity);
  assert(
      atomic_load(&register_calls) ==
      before); /* gated worker cannot finish; allocator never calls register */
  atomic_store(&registration_gate, 0);
  unsigned char *p = allocate(50000, &capacity);
  assert(capacity == 65536 && ub_registered_capacity(p) == capacity);
  memset(p, 0x5a,
         capacity); /* SDS may grow in-place through usable capacity. */
  ub_registered_span first, second, bad;
  assert(!pin(p + 49000, 16000, &first));
  assert(!pin(p + capacity - 32, 32, &second));
  assert(!ub_registered_validate(&first, &context));
  assert(ub_registered_pin(p, 1, &other_context, &bad) == -1 && errno == EXDEV);
  assert(pin(p + capacity - 1, 2, &bad) == -1 && errno == EINVAL);
  ub_registered_free(p);
  assert(!ub_registered_validate(
      &first, &context)); /* logical free cannot revoke active DMA source */
  unsigned char *q = allocate(50000, &capacity);
  assert(q != p && p[capacity - 1] == 0x5a);
  ub_registered_unpin(&first);
  assert(!ub_registered_validate(&second, &context));
  ub_registered_unpin(&second);
  ub_registered_free(q);
  ub_registered_pool_stats s;
  ub_registered_pool_get_stats(&s);
  assert(!s.live_allocations && !s.dma_pins && s.pin_hits == 2);
  assert(s.context_misses == 1 && s.invalid_ranges == 1);
  assert(s.register_successes && s.register_total_ns &&
         s.prepare_total_ns >= s.register_total_ns);
  assert(s.reserved_bytes <= s.budget_bytes);
}
static void test_fork_epoch(void) {
  bind_pool();
  size_t capacity;
  unsigned char *p = allocate(50000, &capacity);
  memset(p, 0x61, capacity);
  ub_registered_span span;
  assert(!pin(p, capacity, &span));
  unsigned char *snapshot = allocate(50000, &capacity);
  snapshot[0] = 0x31;
  int barrier[2];
  assert(!pipe(barrier));
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    alarm(3);
    close(barrier[1]);
    char signal;
    assert(read(barrier[0], &signal, 1) == 1);
    assert(snapshot[0] ==
           0x31); /* parent CPU mutation cannot alter RDB/AOF child snapshot */
    assert(ub_registered_capacity(p) == capacity && p[0] == 0x61 &&
           p[capacity - 1] == 0x61);
    ub_registered_free(p); /* must not acquire inherited pool lock */
    assert(p[0] == 0x61);
    size_t ignored;
    assert(!ub_registered_alloc(50000, &ignored) && errno == ECHILD);
    ub_registered_span rejected;
    assert(ub_registered_pin(p, 1, &context, &rejected) == -1 &&
           errno == ECHILD);
    assert(ub_registered_validate(&span, &context) == -1 && errno == ECHILD);
    _exit(0);
  }
  close(barrier[0]);
  snapshot[0] = 0x32;
  assert(write(barrier[1], "x", 1) == 1);
  close(barrier[1]);
  int status;
  assert(waitpid(child, &status, 0) == child && WIFEXITED(status) &&
         !WEXITSTATUS(status));
  ub_registered_free(snapshot);
  assert(ub_registered_capacity(p) == capacity);
  ub_registered_span rejected;
  assert(pin(p, 1, &rejected) == -1 && errno == ESTALE);
  assert(ub_registered_validate(&span, &context) == -1 && errno == ESTALE);
  unsigned char *q = allocate(50000, &capacity);
  assert(q != p);
  assert(!pin(q, capacity, &rejected));
  ub_registered_unpin(&rejected);
  ub_registered_free(p);
  ub_registered_unpin(&span);
  ub_registered_free(q);
  ub_registered_pool_stats s;
  ub_registered_pool_get_stats(&s);
  assert(s.fork_epochs == 1 && s.epoch == 2 && s.epoch_misses == 1 &&
         !s.dma_pins);
}
static void test_fork_during_registration(void) {
  atomic_store(&registration_gate, 1);
  bind_pool();
  wait_entered();
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    alarm(3);
    ub_registered_pool_stats s;
    ub_registered_pool_get_stats(&s);
    assert(!s.live_allocations);
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child && WIFEXITED(status) &&
         !WEXITSTATUS(status));
  atomic_store(&registration_gate, 0);
  size_t capacity;
  void *p = allocate(50000, &capacity);
  ub_registered_span span;
  assert(!pin(p, 1, &span) && span.epoch == 2);
  assert(atomic_load(&unregister_calls)); /* old-epoch in-progress registration
                                             was never published */
  ub_registered_unpin(&span);
  ub_registered_free(p);
}
static void test_budget_and_fault(void) {
  bind_pool();
  size_t capacity;
  void *allocations[160];
  unsigned count = 0;
  for (unsigned rounds = 0; rounds < 500; rounds++) {
    void *p = ub_registered_alloc(50000, &capacity);
    if (p) {
      assert(count < 160);
      allocations[count++] = p;
    } else
      pause_ms();
  }
  ub_registered_pool_stats before;
  ub_registered_pool_get_stats(&before);
  assert(count >= 32 && !ub_registered_alloc(50000, &capacity));
  assert(before.reserved_bytes <= before.budget_bytes && before.alloc_misses);
  ub_registered_span span;
  assert(!pin(allocations[0], 1, &span));
  atomic_store(&context_ok, 0);
  ub_registered_span bad;
  assert(pin(allocations[0], 1, &bad) == -1 && errno == ENODEV);
  assert(ub_registered_validate(&span, &context) == -1 && errno == ESTALE);
  assert(!ub_registered_alloc(50000, &capacity));
  ub_registered_unpin(&span);
  for (unsigned i = 0; i < count; i++)
    ub_registered_free(allocations[i]);
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (!s.reserved_bytes)
      break;
    pause_ms();
  }
  assert(!s.reserved_bytes && s.context_faults == 1 && !s.dma_pins);
}
/* Initial refill checks health three times per region, then once before
 * sleeping. Capture health before incrementing the fixture counter so this
 * handshake proves the worker observed a healthy idle pool, even if it is
 * descheduled immediately before entering the condition wait. */
static void wait_initial_refill_idle(void) {
  for (unsigned i = 0; atomic_load(&worker_health_checks) < 7 && i < 3000; i++)
    pause_ms();
  assert(atomic_load(&worker_health_checks) >= 7);
}
static void test_fault_release_without_allocation(void) {
  bind_pool();
  wait_initial_refill_idle();
  size_t capacity;
  unsigned char *p = allocate(50000, &capacity);
  memset(p, 0x57, capacity);
  ub_registered_span span;
  assert(!pin(p, capacity, &span));
  atomic_store(&context_ok, 0);
  ub_registered_free(p);
  /* Free must wake reclamation without a subsequent allocation or pin.
   * The unused class may retire; the DMA-held source must remain readable. */
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (s.stale_bytes && s.reserved_bytes == 2u * 1024u * 1024u)
      break;
    pause_ms();
  }
  assert(s.stale_bytes == 2u * 1024u * 1024u &&
         s.reserved_bytes == s.stale_bytes && s.dma_pins == 1);
  assert(p[0] == 0x57 && p[capacity - 1] == 0x57);
  ub_registered_unpin(&span);
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (!s.reserved_bytes)
      break;
    pause_ms();
  }
  assert(!s.reserved_bytes && !s.stale_bytes && !s.dma_pins &&
         !s.live_allocations && !s.quarantined_bytes);
}
static void test_fault_unpin_without_allocation(void) {
  bind_pool();
  wait_initial_refill_idle();
  size_t capacity;
  void *p = allocate(50000, &capacity);
  ub_registered_span span;
  assert(!pin(p, capacity, &span));
  ub_registered_free(p); /* healthy free still has an outstanding source */
  atomic_store(&context_ok, 0);
  ub_registered_unpin(&span);
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (!s.reserved_bytes)
      break;
    pause_ms();
  }
  assert(!s.reserved_bytes && !s.dma_pins && !s.live_allocations);
}
static void test_fault_pin_wakes_idle_reaper(void) {
  bind_pool();
  wait_initial_refill_idle();
  size_t capacity;
  void *p = allocate(50000, &capacity);
  atomic_store(&context_ok, 0);
  ub_registered_span span;
  assert(pin(p, 1, &span) == -1 && errno == ENODEV);
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (s.stale_bytes && s.reserved_bytes == 2u * 1024u * 1024u)
      break;
    pause_ms();
  }
  assert(s.stale_bytes == 2u * 1024u * 1024u && !s.dma_pins &&
         s.live_allocations == 1 && s.context_faults == 1);
  assert(ub_registered_capacity(p) == capacity);
  ub_registered_free(p);
}
static void test_failed_unregister(void) {
  bind_pool();
  wait_initial_refill_idle();
  size_t capacity;
  void *p = allocate(50000, &capacity);
  atomic_store(&unregister_failure, 1);
  atomic_store(&context_ok, 0);
  ub_registered_free(p);
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (s.quarantined_bytes)
      break;
    pause_ms();
  }
  assert(s.unregister_errors && s.quarantined_bytes &&
         s.reserved_bytes >= s.quarantined_bytes);
  assert(!s.live_allocations && !s.dma_pins);
}
static void test_failed_register(void) {
  atomic_store(&register_failure, 1);
  bind_pool();
  wait_entered();
  ub_registered_pool_stats s;
  for (unsigned i = 0; i < 3000; i++) {
    ub_registered_pool_get_stats(&s);
    if (s.register_errors >= 2 && !s.reserved_bytes)
      break;
    pause_ms();
  }
  assert(s.register_errors >= 2 && !s.live_allocations && !s.ready_bytes &&
         !s.reserved_bytes);
  atomic_store(&register_failure, 0);
  size_t capacity;
  void *p = allocate(50000, &capacity);
  ub_registered_free(p);
}

static void test_class_reuse(void) {
  bind_pool();
  size_t capacity;
  /* Warm both classes, then prevent the worker publishing a replacement for
   * the class we are about to exhaust. All repeated reuse must be foreground
   * free-list work, not a hidden synchronous registration/refill. */
  void *other = allocate(70000, &capacity);
  assert(capacity == 131072);
  atomic_store(&registration_gate, 1);
  void *blocks[32];
  for (unsigned i = 0; i < 32; ++i) {
    blocks[i] = allocate(50000, &capacity);
    assert(capacity == 65536 && blocks[i] != other);
    for (unsigned j = 0; j < i; ++j)
      assert(blocks[j] != blocks[i]);
  }
  assert(!ub_registered_alloc(50000, &capacity));
  for (unsigned i = 0; i < 1000; ++i) {
    unsigned slot = i % 32;
    void *previous = blocks[slot];
    ub_registered_free(previous);
    blocks[slot] = allocate(50000, &capacity);
    assert(blocks[slot] == previous && capacity == 65536);
    /* The other size class remains available throughout these empty/nonempty
     * transitions and cannot hand out this class's blocks. */
    void *p = allocate(70000, &capacity);
    assert(p != other && capacity == 131072);
    ub_registered_free(p);
  }
  ub_registered_span held;
  assert(!pin(blocks[0], 100, &held));
  ub_registered_free(blocks[0]);
  assert(
      !ub_registered_alloc(50000, &capacity)); /* pinned-free is not indexed */
  ub_registered_unpin(&held);
  void *reused = allocate(50000, &capacity);
  assert(reused == blocks[0]);
  ub_registered_free(reused);
  for (unsigned i = 1; i < 32; ++i)
    ub_registered_free(blocks[i]);
  ub_registered_free(other);
  atomic_store(&registration_gate, 0);
  ub_registered_pool_stats stats;
  ub_registered_pool_get_stats(&stats);
  assert(!stats.live_allocations && !stats.dma_pins);
}

static void run(void (*test)(void)) {
  pid_t p = fork();
  assert(p >= 0);
  if (!p) {
    alarm(15);
    test();
    _exit(0);
  }
  int status;
  assert(waitpid(p, &status, 0) == p && WIFEXITED(status) &&
         !WEXITSTATUS(status));
}
int main(void) {
  run(test_try_and_lifetime);
  run(test_class_reuse);
  run(test_fork_epoch);
  run(test_fork_during_registration);
  run(test_budget_and_fault);
  run(test_fault_release_without_allocation);
  run(test_fault_unpin_without_allocation);
  run(test_fault_pin_wakes_idle_reaper);
  run(test_failed_unregister);
  run(test_failed_register);
  puts("registered pool: asynchronous prefault/register, class growth, pins, "
       "fork epochs, budget and quarantine passed");
  return 0;
}
