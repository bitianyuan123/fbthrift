/* SPDX-License-Identifier: BSD-3-Clause */
#define _GNU_SOURCE
#include <sys/epoll.h>
#include <unistd.h>
#include "ub_provider.h"
#include "ub_log.h"
static unsigned stream_rx_pointer_queries, stream_debug_policy_queries;
static void *counted_provider_rx(ub_provider *provider, unsigned slot) {
    stream_rx_pointer_queries++;
    return ub_provider_rx(provider, slot);
}
static int counted_log_enabled(int level) {
    if (level == UB_LOG_DEBUG) stream_debug_policy_queries++;
    return ub_log_enabled(level);
}
static unsigned stream_epoll_calls;
static int counted_epoll_wait(int fd, struct epoll_event *events, int count,
                              int timeout) {
  stream_epoll_calls++;
  return epoll_wait(fd, events, count, timeout);
}
static unsigned owner_pid_calls;
static pid_t counted_getpid(void) {
  owner_pid_calls++;
  return getpid();
}
/* Count only stream ownership checks, excluding logging/provider internals. */
#define ub_provider_rx counted_provider_rx
#define ub_log_enabled counted_log_enabled
#define getpid counted_getpid
#define epoll_wait counted_epoll_wait
#include "ub_stream.c"
#undef getpid
#undef ub_provider_rx
#undef ub_log_enabled
#undef epoll_wait
#include <assert.h>
#include <poll.h>
#include <sys/mman.h>
#include <sys/wait.h>

/* A real inaccessible mapping proves owner rejection precedes user-buffer
 * access, without embedding a known out-of-bounds integer pointer in a TU
 * that deliberately inlines the stream implementation at -O3. */
static void *owner_guard_page(size_t *bytes) {
  long page = sysconf(_SC_PAGESIZE);
  assert(page > 0);
  *bytes = (size_t)page;
  void *guard = mmap(NULL, *bytes, PROT_NONE,
                     MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  assert(guard != MAP_FAILED);
  return guard;
}

/* Actual stream framing, control sockets and epoll/eventfds; only DMA and CQ
 * notifications are doubled. Native arming is separately tested in the native
 * provider fixture. This test does not demonstrate hardware notification
 * timing or native throughput. */
static struct {
  ub_provider *provider;
  int fd;
  unsigned deferred[UB_MAX_SLOTS], deferred_count, events, polls;
} peers[2];
static unsigned peer_count;
static int native_shape, expose_fds, defer_tx, repost_failures;
static int send_failure, successful_before_failure;
static unsigned send_calls;
static int direct_events;
static int migrate_events, outer_epfd = -1, stable_fds[2] = {-1, -1};

uint32_t __real_ub_provider_profile(const ub_config *);
int __real_ub_provider_fds(ub_provider *, int *, unsigned);
int __real_ub_provider_send(ub_provider *, unsigned, size_t);
int __real_ub_provider_poll(ub_provider *, ub_completion *, unsigned, unsigned);
int __real_ub_provider_repost(ub_provider *, unsigned);

static unsigned peer_index(ub_provider *provider) {
  for (unsigned i = 0; i < peer_count; i++)
    if (peers[i].provider == provider)
      return i;
  assert(!"unknown provider");
  return 0;
}
static void notify_peer(unsigned index) {
  if (peers[index].fd < 0)
    return;
  uint64_t one = 1;
  assert(write(peers[index].fd, &one, sizeof(one)) == sizeof(one));
}
uint32_t __wrap_ub_provider_profile(const ub_config *config) {
  return native_shape ? UB_PROFILE_NATIVE : __real_ub_provider_profile(config);
}
int __wrap_ub_provider_fds(ub_provider *provider, int *fds, unsigned count) {
  assert(peer_count < 2);
  unsigned i = peer_count++;
  peers[i].provider = provider;
  peers[i].fd = -1;
  if (!native_shape || !expose_fds)
    return __real_ub_provider_fds(provider, fds, count);
  assert(count);
  fds[0] = peers[i].fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
  assert(fds[0] >= 0);
  return 1;
}
int __wrap_ub_provider_send(ub_provider *provider, unsigned slot,
                            size_t length) {
  send_calls++;
  if (send_failure && !successful_before_failure) {
    errno = send_failure;
    return -1;
  }
  if (send_failure)
    successful_before_failure--;
  if (!native_shape)
    return __real_ub_provider_send(provider, slot, length);
  unsigned i = peer_index(provider), other = i ^ 1;
  assert(peer_count == 2);
  assert(!ub_provider_mock_receive(peers[other].provider,
                                   ub_provider_tx(provider, slot), length));
  notify_peer(other);
  if (defer_tx) {
    assert(peers[i].deferred_count < UB_MAX_SLOTS);
    peers[i].deferred[peers[i].deferred_count++] = slot;
  } else {
    assert(!ub_provider_mock_sent(provider, slot));
    notify_peer(i);
  }
  return 0;
}
int __wrap_ub_provider_poll(ub_provider *provider, ub_completion *out,
                            unsigned count, unsigned events) {
  unsigned i = peer_index(provider);
  peers[i].polls++;
  peers[i].events |= events;
  if (events & UB_PROVIDER_EVENT_COMPLETION) {
    uint64_t value;
    assert(read(peers[i].fd, &value, sizeof(value)) == sizeof(value));
  }
  return __real_ub_provider_poll(provider, out, count, events);
}
int __wrap_ub_provider_repost(ub_provider *provider, unsigned slot) {
  if (repost_failures) {
    repost_failures--;
    errno = EAGAIN;
    return -1;
  }
  return __real_ub_provider_repost(provider, slot);
}
static void finish_tx(unsigned i) {
  assert(peers[i].deferred_count);
  for (unsigned j = 0; j < peers[i].deferred_count; j++)
    assert(!ub_provider_mock_sent(peers[i].provider, peers[i].deferred[j]));
  peers[i].deferred_count = 0;
  notify_peer(i);
}
static int readable(int fd) {
  struct pollfd p = {fd, POLLIN, 0};
  int result = poll(&p, 1, 0);
  assert(result >= 0);
  return result != 0;
}
static void drive(ub_stream *a, ub_stream *b) {
  ub_stream *streams[] = {a, b};
  for (unsigned budget = 0; budget < 10000; budget++) {
    int active = 0;
    if (direct_events) {
      for (unsigned i = 0; i < 2; i++) {
        ub_event_source sources[UB_STREAM_MAX_EVENT_SOURCES];
        struct pollfd fds[UB_STREAM_MAX_EVENT_SOURCES];
        if (streams[i]->closing) {
          /* Source watches are detached before close; the timer-compatible
           * aggregate path retains graceful FIN/retirement semantics. */
          if (readable(streams[i]->epfd)) {
            assert(!ub_stream_progress(streams[i]));
            active = 1;
          }
          continue;
        }
        int count = ub_stream_event_sources(streams[i], sources,
                                            UB_STREAM_MAX_EVENT_SOURCES);
        assert(count > 0);
        for (int j = 0; j < count; j++)
          fds[j] = (struct pollfd){
              sources[j].fd,
              ((sources[j].interests & UB_EVENT_SOURCE_READ) ? POLLIN : 0) |
                  ((sources[j].interests & UB_EVENT_SOURCE_WRITE) ? POLLOUT
                                                                  : 0),
              0};
        int observed = poll(fds, count, 0);
        assert(observed >= 0);
        if (!observed)
          continue;
        unsigned events = 0;
        for (int j = 0; j < count; j++) {
          if (fds[j].revents & (POLLIN | POLLERR | POLLHUP))
            events |= sources[j].read_events;
          if (fds[j].revents & POLLOUT)
            events |= sources[j].write_events;
        }
        unsigned before = stream_epoll_calls;
        assert(!ub_stream_progress_ready_events(streams[i], events, NULL));
        assert(stream_epoll_calls == before);
        active = 1;
      }
      if (!active)
        return;
      continue;
    }
    if (migrate_events) {
      struct epoll_event events[2];
      int n = epoll_wait(outer_epfd, events, 2, 0);
      assert(n >= 0);
      for (int i = 0; i < n; i++) {
        assert(events[i].data.u32 < 2);
        assert(!ub_stream_progress(streams[events[i].data.u32]));
      }
      if (!n)
        return;
      continue;
    }
    for (unsigned i = 0; i < 2; i++) {
      if (readable(streams[i]->epfd)) {
        assert(!ub_stream_progress(streams[i]));
        active = 1;
      }
    }
    if (!active)
      return;
  }
  assert(!"event-only progress did not become idle");
}
static void pair(ub_stream **a, ub_stream **b, unsigned tx_slots,
                 unsigned rx_slots) {
  int fd[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
  ub_config config;
  ub_config_default(&config);
  config.frame_size = 64;
  config.slots = tx_slots;
  *a = ub_stream_create(fd[0], 0, &config, NULL, 0);
  config.slots = rx_slots;
  *b = ub_stream_create(fd[1], 1, &config, NULL, 0);
  assert(*a && *b);
  if (migrate_events) {
    outer_epfd = epoll_create1(EPOLL_CLOEXEC);
    assert(outer_epfd >= 0);
    ub_stream *streams[] = {*a, *b};
    for (unsigned i = 0; i < 2; i++) {
      stable_fds[i] = epoll_create1(EPOLL_CLOEXEC);
      assert(stable_fds[i] >= 0);
      struct epoll_event event = {.events = EPOLLIN, .data.u32 = i};
      assert(!epoll_ctl(outer_epfd, EPOLL_CTL_ADD, stable_fds[i], &event));
      assert(!ub_stream_adopt_event_fd(streams[i], stable_fds[i]));
      assert(streams[i]->epfd != stable_fds[i]);
      assert(fcntl(streams[i]->epfd, F_GETFD) & FD_CLOEXEC);
    }
  }
  drive(*a, *b);
  assert(ub_stream_ready(*a) & UB_READY_CONNECTED);
  assert(ub_stream_ready(*b) & UB_READY_CONNECTED);
  assert(!(*a)->wake_pending && !(*b)->wake_pending);
}
static void destroy_pair(ub_stream *a, ub_stream *b) {
  assert(!ub_stream_destroy(a));
  assert(!ub_stream_destroy(b));
  if (migrate_events) {
    assert(!close(outer_epfd));
    for (unsigned i = 0; i < 2; i++)
      assert(!close(stable_fds[i]));
    outer_epfd = stable_fds[0] = stable_fds[1] = -1;
  }
  for (unsigned i = 0; i < peer_count; i++)
    if (peers[i].fd >= 0)
      assert(!close(peers[i].fd));
  memset(peers, 0, sizeof(peers));
  peer_count = 0;
  native_shape = expose_fds = defer_tx = repost_failures = 0;
  send_failure = successful_before_failure = 0;
}
static uint64_t wakes(void) {
  ub_stats stats;
  ub_stream_get_stats(&stats);
  return stats.wake_write_calls;
}

static void test_writev_owner(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 8, 8);
  struct iovec vectors[] = {{"a", 1},   {NULL, 0},   {"bc", 2},
                            {"def", 3}, {"ghij", 4}, {NULL, 0}};
  owner_pid_calls = 0;
  uint64_t before = wakes();
  assert(ub_stream_writev(a, vectors, 6) == 10);
  assert(owner_pid_calls == 1);
  assert(wakes() == before && !a->wake_pending);
  drive(a, b);
  char out[16];
  assert(ub_stream_read(b, out, sizeof(out)) == 10);
  assert(!memcmp(out, "abcdefghij", 10));
  drive(a, b);
  owner_pid_calls = 0;
  assert(!ub_stream_write(a, NULL, 0));
  assert(owner_pid_calls == 1);
  owner_pid_calls = 0;
  assert(ub_stream_writev(a, NULL, -1) == -1 && errno == EINVAL);
  assert(owner_pid_calls == 1);
  owner_pid_calls = 0;
  assert(!ub_stream_writev(a, NULL, 0));
  assert(owner_pid_calls == 1);
  struct iovec partial[] = {{"k", 1}, {NULL, 1}};
  owner_pid_calls = 0;
  assert(ub_stream_writev(a, partial, 2) == 1 && errno == EINVAL);
  assert(owner_pid_calls == 1);
  drive(a, b);
  assert(ub_stream_read(b, out, sizeof(out)) == 1 && out[0] == 'k');
  drive(a, b);

  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    alarm(5);
    size_t guard_bytes;
    void *guard = owner_guard_page(&guard_bytes);
    owner_pid_calls = 0;
    /* Invalid user pointers would fault if validation were moved below the
     * ownership check; the inherited provider arena is also DONTFORK. */
    assert(ub_stream_writev(a, guard, 1) == -1 &&
           errno == ECHILD);
    assert(owner_pid_calls == 1);
    owner_pid_calls = 0;
    assert(ub_stream_write(a, guard, 1) == -1 && errno == ECHILD);
    assert(owner_pid_calls == 1);
    assert(!munmap(guard, guard_bytes));
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child);
  assert(WIFEXITED(status) && !WEXITSTATUS(status));
  destroy_pair(a, b);
  puts("PASS writev checks real process ownership once, partial/invalid/zero "
       "vectors and fork rejection preserve semantics");
}

static void test_native_completion(unsigned tx_slots, unsigned rx_slots) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, tx_slots, rx_slots);
  defer_tx = 1;
  uint64_t before = wakes();
  assert(ub_stream_write(a, "abc", 3) == 3);
  assert(wakes() == before && !readable(a->epfd));
  drive(a, b);
  assert(a->pending_bytes == 3);
  finish_tx(0);
  assert(readable(a->epfd));
  drive(a, b);
  assert(!a->pending_bytes);
  assert(peers[0].events & UB_PROVIDER_EVENT_COMPLETION);
  char out[64];
  assert(ub_stream_read(b, out, sizeof(out)) == 3);
  assert(!memcmp(out, "abc", 3));
  drive(a, b);
  defer_tx = 0;
  for (unsigned i = 0; i < 64; i++) {
    char in[64];
    size_t length = i + 1;
    memset(in, (int)i, length);
    before = wakes();
    assert(ub_stream_write(a, in, length) == (ssize_t)length);
    assert(wakes() == before && !a->wake_pending);
    assert(readable(a->epfd)); /* CQ already arrived before SEND returned. */
    drive(a, b);
    assert(ub_stream_read(b, out, sizeof(out)) == (ssize_t)length);
    assert(!memcmp(out, in, length));
    drive(a, b);
    assert(ub_stream_ready(a) & UB_READY_WRITE);
    assert(!a->pending_bytes && !a->saved_errno && !b->saved_errno);
  }
  ub_stream_begin_close(a, 1);
  assert(a->wake_pending);
  ub_stream_begin_close(b, 1);
  assert(b->wake_pending);
  drive(a, b);
  assert(ub_stream_close_complete(a) && ub_stream_close_complete(b));
  destroy_pair(a, b);
  printf("PASS native-shaped immediate/delayed CQ, event-only intermittent "
         "traffic/credit/FIN with slots %u/%u\n",
         tx_slots, rx_slots);
}

static void test_expanded_window(unsigned tx_slots, unsigned rx_slots) {
    native_shape = expose_fds = 1;
    ub_stream *a, *b;
    pair(&a, &b, tx_slots, rx_slots);
    unsigned char data[257 * 64], received[257 * 64];
    for (size_t i = 0; i < sizeof(data); i++)
        data[i] = (unsigned char)i;
    unsigned window = tx_slots < rx_slots ? tx_slots : rx_slots;
    ssize_t first = ub_stream_write(a, data, sizeof(data));
    assert(first == (ssize_t)(window * 64));
    size_t sent = (size_t)first, consumed = 0;
    /* Withhold the application reads. Local completions alone cannot authorize
     * another RX frame; the smaller peer ring must govern backpressure. */
    drive(a, b);
    while (sent < rx_slots * 64u) {
        ssize_t count = ub_stream_write(a, data + sent, sizeof(data) - sent);
        assert(count > 0);
        sent += (size_t)count;
        drive(a, b);
    }
    assert(ub_stream_write(a, data + sent, sizeof(data) - sent) == -1 && errno == EAGAIN);
    for (unsigned turns = 0; consumed < sizeof(data); turns++) {
        assert(turns < 10000);
        ssize_t count = ub_stream_read(b, received + consumed, sizeof(received) - consumed);
        if (count > 0)
            consumed += (size_t)count;
        else
            assert(count == -1 && errno == EAGAIN);
        drive(a, b);
        if (sent < sizeof(data)) {
            count = ub_stream_write(a, data + sent, sizeof(data) - sent);
            if (count > 0)
                sent += (size_t)count;
            else
                assert(count == -1 && errno == EAGAIN);
        }
        drive(a, b);
        assert(b->rx_count <= rx_slots);
    }
    assert(sent == sizeof(data) && !memcmp(data, received, sizeof(data)));
    destroy_pair(a, b);
    printf("PASS expanded asymmetric slots %u/%u keep peer credit, exact bytes and resource return\n", tx_slots,
           rx_slots);
}

static void test_budget_and_partial(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 128, 128);
  char data[65 * 64], out[64 * 64];
  memset(data, 'x', sizeof(data));
  assert(ub_stream_write(a, data, sizeof(data)) == 64 * 64);
  assert(a->wake_pending); /* SEND budget left user bytes unaccepted. */
  assert(ub_stream_write(b, data, sizeof(out)) == sizeof(out));
  assert(!b->wake_pending); /* Exactly full input, despite 64 posted WRs. */
  assert(!ub_stream_progress(b));
  assert(b->wake_pending); /* 128 CQEs: first 64 must schedule continuation. */
  assert(!readable(peers[1].fd));
  assert(readable(b->epfd));
  drive(a, b);
  assert(!a->pending_bytes && !b->pending_bytes);
  assert(a->rx_count == 64 && b->rx_count == 64);
  assert(ub_stream_read(a, out, sizeof(out)) == sizeof(out));
  assert(!memcmp(out, data, sizeof(out)));
  assert(ub_stream_read(b, out, sizeof(out)) == sizeof(out));
  assert(!memcmp(out, data, sizeof(out)));
  drive(a, b);
  assert(ub_stream_ready(a) & UB_READY_WRITE);
  assert(ub_stream_ready(b) & UB_READY_WRITE);
  destroy_pair(a, b);

  native_shape = expose_fds = 1;
  pair(&a, &b, 8, 8);
  send_failure = EAGAIN;
  successful_before_failure = 1;
  assert(ub_stream_write(a, data, 128) == 64);
  assert(a->wake_pending);
  send_failure = 0;
  drive(a, b);
  assert(ub_stream_read(b, out, sizeof(out)) == 64);
  drive(a, b);
  send_failure = EIO;
  unsigned calls = send_calls;
  assert(ub_stream_write(a, data, 1) == -1 && errno == EIO);
  assert(a->wake_pending && a->saved_errno == EIO);
  assert(send_calls == calls + 1);
  struct iovec one = {data, 1};
  owner_pid_calls = 0;
  assert(ub_stream_writev(a, &one, 1) == -1 && errno == EIO);
  assert(owner_pid_calls == 1 && send_calls == calls + 1);
  destroy_pair(a, b);
  puts("PASS native-shaped SEND/CQ budget, temporary partial acceptance, "
       "sticky error and fatal wake");
}

static void test_repost_and_partial_reads(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 3, 3);
  char in[192], out[64];
  memset(in, 'q', sizeof(in));
  assert(ub_stream_write(a, in, sizeof(in)) == sizeof(in));
  drive(a, b);
  assert(!(ub_stream_ready(a) & UB_READY_WRITE));
  assert(ub_stream_read(b, out, 1) == 1);
  assert(b->wake_pending); /* Buffered input must remain discoverable. */
  drive(a, b);
  assert(!(ub_stream_ready(a) & UB_READY_WRITE));
  repost_failures = 1;
  assert(ub_stream_read(b, out + 1, 63) == 63);
  assert(b->wake_pending);
  drive(a, b);
  assert(!repost_failures && (ub_stream_ready(a) & UB_READY_WRITE));
  assert(ub_stream_write(a, in, 64) == 64);
  assert(!a->wake_pending);
  drive(a, b);
  assert(!(ub_stream_ready(a) & UB_READY_WRITE));
  for (unsigned i = 0; i < 3; i++) {
    assert(ub_stream_read(b, out, sizeof(out)) == sizeof(out));
    assert(!memcmp(out, in, sizeof(out)));
    drive(a, b);
  }
  assert(ub_stream_ready(a) & UB_READY_WRITE);
  destroy_pair(a, b);
  puts("PASS native-shaped partial-read wake, one-slot credit after an "
       "exhausted odd window and transient repost recovery");
}

static void test_fallback_wake(void) {
  ub_stream *a, *b;
  pair(&a, &b, 2, 2);
  assert(ub_stream_write(a, "x", 1) == 1);
  assert(a->wake_pending);
  drive(a, b);
  char out;
  assert(ub_stream_read(b, &out, 1) == 1 && out == 'x');
  drive(a, b);
  destroy_pair(a, b);
  native_shape = 1;
  pair(&a, &b, 2, 2);
  assert(!a->provider_fd_count);
  assert(ub_stream_write(a, "x", 1) == 1);
  assert(a->wake_pending);
  destroy_pair(a, b);
  puts("PASS mock and no-provider-FD full writes retain software wake");
}
static void test_control_backpressure(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 8, 8);
  int size = 1024;
  assert(!setsockopt(a->fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size)));
  /* Duplicate cumulative grants are legal. Fill the real control socket while
   * its peer is not serviced, until at least one control record remains queued.
   */
  for (unsigned i = 0; i < 10000 && !a->out_count; i++) {
    assert(!control32(a, UB_MSG_CREDIT, a->slot_grant, a->byte_grant));
    output(a);
    assert(!a->saved_errno);
  }
  assert(a->out_count && (a->control_events & EPOLLOUT));
  assert(!a->wake_pending && !readable(a->epfd));
  uint64_t before = wakes();
  assert(ub_stream_write(a, "x", 1) == 1);
  assert(wakes() == before && !a->wake_pending);
  drive(a, b);
  assert(!a->out_count && !(a->control_events & EPOLLOUT));
  char out;
  assert(ub_stream_read(b, &out, 1) == 1 && out == 'x');
  drive(a, b);
  /* FIN gets its own wake even after the preceding full SEND did not. */
  ub_stream_begin_close(a, 1);
  ub_stream_begin_close(b, 1);
  drive(a, b);
  assert(ub_stream_close_complete(a) && ub_stream_close_complete(b));
  destroy_pair(a, b);
  puts("PASS native-shaped full SEND keeps queued TCP controls discoverable "
       "through real backpressure and graceful FIN");
}
static void test_immediate_credit(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 8, 8);
  ub_stats before, after;
  ub_stream_get_stats(&before);
  unsigned polls_before = stream_epoll_calls;
  for (unsigned i = 0; i < 128; i++) {
    assert(ub_stream_write(a, "c", 1) == 1);
    drive(a, b);
    char value;
    assert(ub_stream_read(b, &value, 1) == 1 && value == 'c');
    drive(a, b);
    assert(ub_stream_ready(a) & UB_READY_WRITE);
  }
  ub_stream_get_stats(&after);
  if (direct_events) {
    assert(stream_epoll_calls == polls_before);
    assert(after.progress_direct_calls > before.progress_direct_calls);
    assert(after.progress_aggregate_calls == before.progress_aggregate_calls);
  } else {
    assert(stream_epoll_calls > polls_before);
  }
  assert(after.control_tx_records - before.control_tx_records == 32);
  assert(after.control_send_calls - before.control_send_calls == 32);
  assert(after.control_read_calls - before.control_read_calls == 32);
  assert(after.control_mod_calls == before.control_mod_calls);
  assert(after.wake_write_calls == before.wake_write_calls);
  assert(after.wake_read_calls == before.wake_read_calls);
  destroy_pair(a, b);
  puts("PASS 128 native-shaped exchanges: 32 CREDIT sends, 32 control recv "
       "calls, 0 control MOD and no CREDIT-only software wake");
}
static void test_source_contract(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 8, 8);
  ub_event_source sources[UB_STREAM_MAX_EVENT_SOURCES];
  int count = ub_stream_event_sources(a, sources, UB_STREAM_MAX_EVENT_SOURCES);
  assert(count == 3 && !(ub_stream_ready(a) & UB_READY_EVENT_SOURCES_CHANGED));
  ub_event_source sentinel = {.fd = 998};
  assert(ub_stream_event_sources(a, &sentinel, 1) == -1 && errno == EINVAL);
  assert(sentinel.fd == 998);
  /* Cumulative CREDIT records remain valid under real socket backpressure.
   * The advisory persists until a successful view query, including invalid
   * query attempts. Direct POLLOUT must not fabricate a control read. */
  int size = 1024;
  assert(!setsockopt(a->fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size)));
  for (unsigned i = 0; i < 10000 && !a->out_count; i++) {
    assert(!control32(a, UB_MSG_CREDIT, a->slot_grant, a->byte_grant));
    output(a);
  }
  assert(a->out_count && (ub_stream_ready(a) & UB_READY_EVENT_SOURCES_CHANGED));
  assert(ub_stream_event_sources(a, &sentinel, 1) == -1);
  assert(ub_stream_ready(a) & UB_READY_EVENT_SOURCES_CHANGED);
  assert(ub_stream_event_sources(a, sources, UB_STREAM_MAX_EVENT_SOURCES) ==
         count);
  assert(!(ub_stream_ready(a) & UB_READY_EVENT_SOURCES_CHANGED));
  assert(sources[0].interests & UB_EVENT_SOURCE_WRITE);
  ub_stats before, after;
  ub_stream_get_stats(&before);
  assert(!ub_stream_progress_ready_events(a, sources[0].write_events, NULL));
  ub_stream_get_stats(&after);
  assert(after.control_read_calls == before.control_read_calls);
  drive(a, b);
  unsigned ready = 0;
  struct iovec v = {"r", 1};
  owner_pid_calls = 0;
  assert(ub_stream_writev_ready(a, &v, 1, &ready) == 1 && owner_pid_calls == 1);
  assert(ready == ub_stream_ready(a));
  drive(a, b);
  char byte = 0;
  owner_pid_calls = 0;
  assert(ub_stream_read_ready(b, &byte, 1, &ready) == 1 &&
         owner_pid_calls == 1);
  assert(byte == 'r' && ready == ub_stream_ready(b));
  ready = 0;
  assert(ub_stream_writev_ready(a, NULL, 1, &ready) == -1 && errno == EINVAL);
  assert(ready == ub_stream_ready(a));
  assert(ub_stream_read_ready(b, NULL, 1, &ready) == -1 && errno == EINVAL);
  assert(ready == ub_stream_ready(b));
  pid_t child = fork();
  assert(child >= 0);
  if (!child) {
    alarm(5);
    size_t guard_bytes;
    void *guard = owner_guard_page(&guard_bytes);
    unsigned untouched = 123;
    assert(ub_stream_progress_ready_events(a, ~0u, &untouched) == -1 &&
           errno == ECHILD);
    assert(untouched == 123);
    assert(ub_stream_event_sources(a, guard, 6) == -1 && errno == ECHILD);
    assert(ub_stream_read_ready(a, guard, 1, guard) == -1 &&
           errno == ECHILD);
    assert(ub_stream_writev_ready(a, guard, 1, guard) == -1 &&
           errno == ECHILD);
    assert(!munmap(guard, guard_bytes));
    _exit(0);
  }
  int status;
  assert(waitpid(child, &status, 0) == child && WIFEXITED(status) &&
         !WEXITSTATUS(status));
  assert(ub_stream_event_sources(a, sources, UB_STREAM_MAX_EVENT_SOURCES) ==
         count);
  fail(a, EIO, "injected direct-source failure");
  assert(ub_stream_progress_ready_events(a, 0, &ready) == -1 &&
         ready == UB_READY_ERROR);
  assert(
      !a->retire_requested); /* Raw watches can still refer to provider fds. */
  assert(fcntl(peers[0].fd, F_GETFD) >= 0);
  /* External owner removes its watches before this explicit acknowledgement. */
  ub_stream_begin_close(a, 0);
  assert(!ub_stream_event_sources(a, NULL, 0));
  assert(ub_stream_progress_ready_events(a, 0, &ready) == -1);
  assert(a->retire_requested);
  destroy_pair(a, b);
  puts("PASS source advisory/atomic capacity/EPOLLOUT-only hints, one-check IO "
       "snapshots, fork poison pointers and detach-before-retire error "
       "ordering");
}
/* Baseline replay compiles this same fixture against the prior stream source.
 * It expects exactly one now-redundant software wake and provider poll. */
#ifndef EXPECT_CREDIT_WAKE
#define EXPECT_CREDIT_WAKE 0
#endif
static void finish_tx_quiet(unsigned i) {
  assert(peers[i].deferred_count);
  for (unsigned j = 0; j < peers[i].deferred_count; j++)
    assert(!ub_provider_mock_sent(peers[i].provider, peers[i].deferred[j]));
  peers[i].deferred_count = 0;
}
static void test_partial_credit_wake(void) {
  native_shape = expose_fds = 1;
  ub_stream *a, *b;
  pair(&a, &b, 2, 2);
  defer_tx = 1;
  char data[129], out[129];
  for (unsigned i = 0; i < sizeof(data); i++)
    data[i] = (char)i;
  uint64_t before = wakes();
  unsigned polls_before = peers[0].polls;
  assert(ub_stream_write(a, data, sizeof(data)) == 128);
  assert(wakes() == before + EXPECT_CREDIT_WAKE);
  assert(a->wake_pending == EXPECT_CREDIT_WAKE);
  drive(a, b);
  assert(peers[0].polls == polls_before + EXPECT_CREDIT_WAKE);
  assert(a->pending_bytes == 128 && b->rx_count == 2);
  assert(!(ub_stream_ready(a) & UB_READY_WRITE));
  assert(!readable(a->epfd));
  /* Delay the credit until the consumer really reads and reposts one slot.
   * Local TX CQEs are still withheld, so CREDIT cannot prematurely reuse it. */
  assert(ub_stream_read(b, out, 64) == 64);
  drive(a, b);
  assert(a->peer_slot_grant == 3 && a->pending_bytes == 128);
  assert(!(ub_stream_ready(a) & UB_READY_WRITE));
  assert(ub_stream_write(a, data + 128, 1) == -1 && errno == EAGAIN);
  /* Separate TX CQ may complete after that CREDIT with no new event. The
   * existing <=10ms maintenance contract must reclaim the silent completions.
   */
  finish_tx_quiet(0);
  assert(!readable(a->epfd));
  unsigned ready = 0;
  assert(!ub_stream_progress_ready_events(a, 0, &ready));
  assert(!a->pending_bytes && (ready & UB_READY_WRITE));
  before = wakes();
  assert(ub_stream_write(a, data + 128, 1) == 1);
  assert(wakes() == before && !a->wake_pending);
  drive(a, b);
  assert(ub_stream_read(b, out + 64, 65) == 65);
  assert(!memcmp(data, out, sizeof(data)));
  drive(a, b);
  /* Final one-way SEND has no reply or future data event: maintenance must
   * still reclaim it before graceful retirement, never replay user bytes. */
  assert(a->pending_bytes == 1);
  finish_tx_quiet(0);
  assert(!readable(a->epfd));
  assert(!ub_stream_progress_ready_events(a, 0, &ready));
  assert(!a->pending_bytes);
  ub_stream_begin_close(a, 1);
  ub_stream_begin_close(b, 1);
  drive(a, b);
  assert(ub_stream_close_complete(a) && ub_stream_close_complete(b));
  destroy_pair(a, b);
  printf("PASS remote-credit partial write: wake=%u extra_poll=%u; delayed "
         "CREDIT, late quiet TX CQ, one-way tail and graceful close progress\n",
         EXPECT_CREDIT_WAKE, EXPECT_CREDIT_WAKE);
}
static void test_partial_credit_counterexamples(void) {
  ub_stream *a, *b;
  char data[192] = {0}, out[192];
  native_shape = expose_fds = 1;
  pair(&a, &b, 1, 4);
  defer_tx = 1;
  uint64_t before = wakes();
  assert(ub_stream_write(a, data, 128) == 64);
  assert(a->sent_frames < a->peer_slot_grant);
  assert(wakes() == before + 1 && a->wake_pending);
  drive(a, b);
  finish_tx(0);
  drive(a, b);
  assert(ub_stream_read(b, out, sizeof(out)) == 64);
  drive(a, b);
  destroy_pair(a, b);
  /* Mock needs its software wake to submit queued DATA over its control fd. */
  pair(&a, &b, 2, 2);
  before = wakes();
  assert(ub_stream_write(a, data, sizeof(data)) == 128);
  assert(wakes() == before + 1 && a->wake_pending);
  drive(a, b);
  assert(ub_stream_read(b, out, sizeof(out)) == 128);
  drive(a, b);
  destroy_pair(a, b);
  /* The provider without completion descriptors retains its fallback wake. */
  native_shape = 1;
  pair(&a, &b, 2, 2);
  before = wakes();
  assert(ub_stream_write(a, data, sizeof(data)) == 128);
  assert(!a->provider_fd_count && wakes() == before + 1 && a->wake_pending);
  assert(!ub_stream_progress(a));
  assert(!ub_stream_progress(b));
  assert(ub_stream_read(b, out, sizeof(out)) == 128);
  drive(a, b);
  destroy_pair(a, b);
  puts("PASS partial writes still wake for local TX-slot exhaustion, mock "
       "DATA submission and a provider without completion descriptors");
}

/* Repeated bidirectional receive-slot reuse must replace the cached pointer's
 * logical contents, preserve partial consumption and avoid address re-queries. */
static void test_rx_cached_payload(void) {
    native_shape = expose_fds = 1;
    ub_stream *a, *b;
    pair(&a, &b, 3, 3);
    for (unsigned round = 0; round < 8; round++) {
        unsigned char input[192], response[192], out[192];
        size_t size = round & 1 ? 192 : 128;
        for (size_t i = 0; i < size; i++) {
            input[i] = (unsigned char)(i * 71 + round);
            response[i] = (unsigned char)(i * 53 - round);
        }
        assert(ub_stream_write(a, input, size) == (ssize_t)size);
        assert(ub_stream_write(b, response, size) == (ssize_t)size);
        unsigned queries = stream_rx_pointer_queries;
        unsigned debug_queries = stream_debug_policy_queries;
        assert(!ub_stream_progress_ready_events(
            b, UB_PROVIDER_EVENT_COMPLETION << UB_EVENT_PROVIDER_SHIFT, NULL));
        assert(stream_debug_policy_queries == debug_queries + 1);
        assert(stream_rx_pointer_queries == queries + size / 64);
        drive(a, b);
        queries = stream_rx_pointer_queries;
        ub_stream *streams[] = {b, a};
        const unsigned char *expected[] = {input, response};
        for (unsigned i = 0; i < 2; i++) {
            ub_stream *s = streams[i];
            const ub_rx *head = &s->rx[s->rx_head];
            const unsigned char *payload = head->payload;
            assert(payload == (unsigned char *)ub_provider_rx(s->provider, head->slot) + s->header_size);
            uint64_t grant = s->slot_grant;
            assert(ub_stream_read(s, out, 1) == 1);
            assert(s->rx[s->rx_head].payload == payload && s->slot_grant == grant);
            assert(ub_stream_read(s, out + 1, 65) == 65);
            assert(ub_stream_read(s, out + 66, size - 66) == (ssize_t)(size - 66));
            assert(!memcmp(out, expected[i], size));
            assert(!s->rx_count && !s->repost_pending_count);
            assert(s->slot_grant == grant + size / 64);
        }
        assert(stream_rx_pointer_queries == queries);
        drive(a, b);
    }
    destroy_pair(a, b);
    puts("PASS validated RX payload cache, split reads, ring reuse and bidirectional ownership");
}

int main(void) {
  for (unsigned topology = 0; topology < 3; topology++) {
    migrate_events = topology == 1;
    direct_events = topology == 2;
    printf("Event topology: %s\n", direct_events ? "direct raw event sources"
                                   : migrate_events
                                       ? "pre-registered stable epoll handoff"
                                       : "original stream epoll");
    test_source_contract();
    test_immediate_credit();
    test_writev_owner();
    test_native_completion(1, 1);
    test_native_completion(3, 3);
    test_native_completion(1, 8);
    test_native_completion(8, 1);
    test_expanded_window(8, 32);
    test_expanded_window(32, 8);
    test_expanded_window(32, 256);
    test_expanded_window(256, 32);
    test_budget_and_partial();
    test_partial_credit_wake();
    test_partial_credit_counterexamples();
    test_repost_and_partial_reads();
    test_rx_cached_payload();
    test_fallback_wake();
    test_control_backpressure();
    assert(!ub_stream_quarantine_bytes());
  }
  return 0;
}
