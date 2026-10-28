/* Copyright (c) 2026 Contributors. All rights reserved.
 * SPDX-License-Identifier: BSD-3-Clause */
#define _POSIX_C_SOURCE 200809L
#include "ub_client_internal.h"
#include "ub_stream_internal.h"

#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define CLIENT_LIMIT 4096
struct ub_client {
  ub_stream *stream;
  ub_stream_init *init;
  ub_config config;
  char *device;
  int epfd, tcpfd, watched, tcp_ready, error_code;
  int sources_dirty;
  unsigned ready;
  int64_t deadline, retire_deadline;
  pid_t pid;
  char error[256];
  struct ub_client *next;
};
static pthread_mutex_t retired_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int owner_pid;
static ub_client *retired_head, *retired_tail;
static size_t client_count, retired_count, retired_processing;

static int client_process(void) {
  int pid = (int)getpid();
  int owner = atomic_load(&owner_pid);
  if (!owner) {
    int expected = 0;
    (void)atomic_compare_exchange_strong(&owner_pid, &expected, pid);
    owner = atomic_load(&owner_pid);
  }
  if (owner != pid) {
    errno = ECHILD;
    return -1;
  }
  /* Reuse this call's PID for the wrapper check; never cache it across fork. */
  return pid;
}

int64_t ub_client_now_ms(void) {
  struct timespec now;
  if (clock_gettime(CLOCK_MONOTONIC, &now))
    return -1;
  return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void client_snapshot(ub_client *c, unsigned ready) {
  c->ready = ready;
  if (ready & UB_READY_EVENT_SOURCES_CHANGED)
    c->sources_dirty = 1;
}

static int client_fail(ub_client *c, int code, const char *message) {
  c->ready = UB_READY_ERROR;
  c->sources_dirty = 1;
  if (!c->error_code) {
    c->error_code = code ? code : EIO;
    snprintf(c->error, sizeof(c->error), "%s",
             message && *message ? message : strerror(c->error_code));
  }
  errno = c->error_code;
  return -1;
}

static int client_watch(ub_client *c, int fd, uint32_t events) {
  if (c->watched >= 0)
    (void)epoll_ctl(c->epfd, EPOLL_CTL_DEL, c->watched, NULL);
  c->watched = -1;
  if (fd < 0)
    return 0;
  struct epoll_event event = {.events = events, .data.fd = fd};
  if (epoll_ctl(c->epfd, EPOLL_CTL_ADD, fd, &event) < 0)
    return client_fail(c, errno, NULL);
  c->watched = fd;
  return 0;
}

static void client_free(ub_client *c) {
  if (c->epfd >= 0)
    close(c->epfd);
  free(c->device);
  free(c);
  pthread_mutex_lock(&retired_lock);
  client_count--;
  pthread_mutex_unlock(&retired_lock);
}

static void client_cancel_connect(ub_client *c) {
  (void)client_watch(c, -1, 0);
  if (c->init) {
    ub_stream_create_cancel(c->init);
    c->init = NULL;
  }
  if (c->tcpfd >= 0) {
    close(c->tcpfd);
    c->tcpfd = -1;
  }
}

size_t ub_client_maintenance(void) {
  if (client_process() < 0)
    return 0;
  pthread_mutex_lock(&retired_lock);
  size_t budget = retired_count < 64 ? retired_count : 64;
  pthread_mutex_unlock(&retired_lock);
  while (budget--) {
    pthread_mutex_lock(&retired_lock);
    ub_client *c = retired_head;
    if (c) {
      retired_head = c->next;
      if (!retired_head)
        retired_tail = NULL;
      retired_count--;
      retired_processing++;
    }
    pthread_mutex_unlock(&retired_lock);
    if (!c)
      break;
    int complete = 0;
    if (c->init) {
      ub_stream *unused = NULL;
      char detail[256];
      complete =
          ub_stream_create_poll(c->init, &unused, detail, sizeof(detail)) != 0;
      if (complete) {
        ub_stream_create_cancel(c->init);
        c->init = NULL;
      }
    } else {
      (void)ub_stream_progress(c->stream);
      complete = ub_stream_close_complete(c->stream) ||
                 ub_client_now_ms() >= c->retire_deadline;
      if (complete)
        (void)ub_stream_destroy(c->stream);
    }
    if (complete) {
      client_free(c);
      pthread_mutex_lock(&retired_lock);
      retired_processing--;
      pthread_mutex_unlock(&retired_lock);
    } else {
      pthread_mutex_lock(&retired_lock);
      c->next = NULL;
      if (retired_tail)
        retired_tail->next = c;
      else
        retired_head = c;
      retired_tail = c;
      retired_count++;
      retired_processing--;
      pthread_mutex_unlock(&retired_lock);
    }
  }
  (void)ub_stream_reap_quarantine(8);
  pthread_mutex_lock(&retired_lock);
  size_t count = retired_count + retired_processing;
  pthread_mutex_unlock(&retired_lock);
  return count + (ub_stream_quarantine_bytes() != 0);
}

ub_client *ub_client_connect_start(const char *host, unsigned port,
                                   const char *source, const ub_config *config,
                                   int64_t deadline, char *error,
                                   size_t error_size) {
  ub_client *c = NULL;
  struct sockaddr_storage addr = {0}, bind_addr = {0};
  socklen_t addr_size;
  if (error && error_size)
    error[0] = '\0';
  if (client_process() < 0)
    goto fail;
  (void)ub_client_maintenance();
  if (!host || !port || port > 65535) {
    errno = EINVAL;
    goto fail;
  }
  if (!strcmp(host, "localhost"))
    host = "127.0.0.1";
  struct sockaddr_in *v4 = (struct sockaddr_in *)&addr;
  struct sockaddr_in6 *v6 = (struct sockaddr_in6 *)&addr;
  if (inet_pton(AF_INET, host, &v4->sin_addr) == 1) {
    v4->sin_family = AF_INET;
    v4->sin_port = htons((uint16_t)port);
    addr_size = sizeof(*v4);
  } else if (inet_pton(AF_INET6, host, &v6->sin6_addr) == 1) {
    v6->sin6_family = AF_INET6;
    v6->sin6_port = htons((uint16_t)port);
    addr_size = sizeof(*v6);
  } else {
    errno = EINVAL;
    goto fail;
  }
  if (source) {
    bind_addr.ss_family = addr.ss_family;
    void *dst = addr.ss_family == AF_INET
                    ? (void *)&((struct sockaddr_in *)&bind_addr)->sin_addr
                    : (void *)&((struct sockaddr_in6 *)&bind_addr)->sin6_addr;
    if (inet_pton(addr.ss_family, source, dst) != 1) {
      errno = EINVAL;
      goto fail;
    }
  }
  if (deadline <= ub_client_now_ms()) {
    errno = ETIMEDOUT;
    goto fail;
  }
  ub_stats resources;
  ub_stream_get_stats(&resources);
  pthread_mutex_lock(&retired_lock);
  int quarantined = ub_stream_quarantine_bytes() != 0 ||
                    resources.native_arena_cache_unusable_bytes != 0;
  int full = client_count >= CLIENT_LIMIT || quarantined;
  if (!full)
    client_count++;
  pthread_mutex_unlock(&retired_lock);
  if (full) {
    errno = quarantined ? ENOBUFS : EAGAIN;
    goto fail;
  }
  c = calloc(1, sizeof(*c));
  if (!c) {
    pthread_mutex_lock(&retired_lock);
    client_count--;
    pthread_mutex_unlock(&retired_lock);
    goto fail;
  }
  c->epfd = c->tcpfd = c->watched = -1;
  c->pid = getpid();
  c->sources_dirty = 1;
  c->deadline = deadline;
  if (config)
    c->config = *config;
  else
    ub_config_default(&c->config);
  if (!c->config.slots)
    c->config.slots = 8;
  if (!c->config.handshake_ms)
    c->config.handshake_ms = 5000;
  if (!c->config.drain_ms)
    c->config.drain_ms = 1000;
  if (!c->config.retire_ms)
    c->config.retire_ms = 1000;
  if (c->config.device) {
    c->device = strdup(c->config.device);
    if (!c->device)
      goto fail;
    c->config.device = c->device;
  }
  c->epfd = epoll_create1(EPOLL_CLOEXEC);
  if (c->epfd < 0)
    goto fail;
  c->tcpfd =
      socket(addr.ss_family, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
  if (c->tcpfd < 0)
    goto fail;
  int yes = 1;
  if (setsockopt(c->tcpfd, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes)) < 0 ||
      ub_client_keepalive(c, 15) < 0)
    goto fail;
  if (source && bind(c->tcpfd, (struct sockaddr *)&bind_addr, addr_size) < 0)
    goto fail;
  int rc = connect(c->tcpfd, (struct sockaddr *)&addr, addr_size);
  if (rc < 0 && errno != EINPROGRESS)
    goto fail;
  c->tcp_ready = rc == 0;
  if (client_watch(c, c->tcpfd, EPOLLOUT) < 0)
    goto fail;
  return c;
fail: {
  int saved = errno ? errno : EIO;
  if (error && error_size)
    snprintf(error, error_size, "%s", strerror(saved));
  if (c) {
    client_cancel_connect(c);
    client_free(c);
  }
  errno = saved;
  return NULL;
}
}

static int client_progress_owned(ub_client *c, pid_t current_pid,
                                 unsigned *ready, int external,
                                 unsigned source_events) {
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  /* The stream owns the watches in our stable epoll after initialization.
   * Progress polls that same instance through its separately owned reference.
   */
  if (c->stream) {
    int rc = external ? ub_stream_progress_ready_events_checked_pid(
                            c->stream, current_pid, source_events, ready)
                      : ub_stream_progress_ready_checked_pid(
                            c->stream, current_pid, ready);
    if (*ready & UB_READY_EVENT_SOURCES_CHANGED)
      c->sources_dirty = 1;
    if (rc < 0)
      return client_fail(c, ub_stream_errno(c->stream),
                         ub_stream_error(c->stream));
    if (!(*ready & UB_READY_CONNECTED) && ub_client_now_ms() >= c->deadline)
      return client_fail(c, ETIMEDOUT, "URMA connection deadline expired");
    return rc;
  }
  struct epoll_event events[4];
  int n = epoll_wait(c->epfd, events, 4, 0);
  if (n < 0 && errno != EINTR)
    return client_fail(c, errno, NULL);
  if (ub_client_now_ms() >= c->deadline) {
    return client_fail(c, ETIMEDOUT, "URMA connection deadline expired");
  }
  if (c->tcpfd >= 0 && !c->tcp_ready && n > 0) {
    int code = 0;
    socklen_t length = sizeof(code);
    if (getsockopt(c->tcpfd, SOL_SOCKET, SO_ERROR, &code, &length) < 0)
      code = errno;
    if (code)
      return client_fail(c, code, NULL);
    c->tcp_ready = 1;
  }
  if (c->tcp_ready && !c->init) {
    char detail[256] = {0};
    c->init =
        ub_stream_create_start(c->tcpfd, 0, &c->config, detail, sizeof(detail));
    if (!c->init) {
      if (errno == EAGAIN) {
        (void)client_watch(c, -1, 0);
        return 0;
      }
      return client_fail(c, errno, detail);
    }
    c->tcpfd = -1;
    if (client_watch(c, ub_stream_create_fd(c->init), EPOLLIN) < 0)
      return -1;
  }
  if (c->init) {
    char detail[256] = {0};
    int rc = ub_stream_create_poll(c->init, &c->stream, detail, sizeof(detail));
    if (rc < 0)
      return client_fail(c, errno, detail);
    if (rc > 0) {
      c->sources_dirty = 1;
      /* Empty the stable epoll before handing its watches to the stream. Its
       * open file description may already be watched by the application. */
      int detach_error = 0;
      if (c->watched >= 0 &&
          epoll_ctl(c->epfd, EPOLL_CTL_DEL, c->watched, NULL) < 0)
        detach_error = errno;
      c->watched = -1;
      ub_stream_create_cancel(c->init);
      c->init = NULL;
      if (detach_error)
        return client_fail(c, detach_error,
                           "URMA initialization event detach failed");
      if (ub_stream_adopt_event_fd(c->stream, c->epfd) < 0)
        return client_fail(c, errno, "URMA stream event handoff failed");
      if (ub_stream_progress_ready_checked_pid(c->stream, current_pid, ready) <
          0)
        return client_fail(c, ub_stream_errno(c->stream),
                           ub_stream_error(c->stream));
    }
  }
  return 0;
}

int ub_client_progress_ready(ub_client *c, unsigned *ready) {
  pid_t current_pid = client_process();
  if (current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  unsigned snapshot = 0;
  int result = client_progress_owned(c, current_pid, &snapshot, 0, 0);
  client_snapshot(c, result < 0 ? UB_READY_ERROR : snapshot);
  if (ready)
    *ready = c->ready;
  return result;
}
/* The connecting SDK keeps its existing stable aggregate descriptor. Once a
 * stream exists, callers can replace that watch with its direct sources. */
#define UB_CLIENT_EVENT_CONNECT (1u << 31)
int ub_client_get_protocol(const ub_client *c, ub_protocol_info *info) {
  if (!c || client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!info) {
    errno = EINVAL;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream || !(c->ready & UB_READY_CONNECTED)) {
    errno = EAGAIN;
    return -1;
  }
  return ub_stream_get_protocol(c->stream, info);
}
int ub_client_get_write_post(const ub_client *c, ub_write_post_info *info) {
  if (!c || client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!info) {
    errno = EINVAL;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream || !(c->ready & UB_READY_CONNECTED)) {
    errno = EAGAIN;
    return -1;
  }
  return ub_stream_get_write_post(c->stream, info);
}
int ub_client_event_sources(ub_client *c, ub_event_source *sources,
                            unsigned capacity) {
  if (!c || client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (c->stream) {
    int count = ub_stream_event_sources(c->stream, sources, capacity);
    if (count >= 0) {
      c->sources_dirty = 0;
      c->ready &= ~UB_READY_EVENT_SOURCES_CHANGED;
    }
    return count;
  }
  if (!sources || capacity < 1) {
    errno = EINVAL;
    return -1;
  }
  sources[0] = (ub_event_source){.fd = c->epfd,
                                 .interests = UB_EVENT_SOURCE_READ,
                                 .read_events = UB_CLIENT_EVENT_CONNECT};
  c->sources_dirty = 0;
  return 1;
}
int ub_client_event_sources_changed(const ub_client *c) {
  return !c || c->sources_dirty;
}
int ub_client_progress_ready_events(ub_client *c, unsigned events,
                                    unsigned *ready) {
  pid_t current_pid = client_process();
  if (!c || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  unsigned snapshot = 0;
  /* A stale connecting notification remains safe after stream handoff. */
  int result = client_progress_owned(c, current_pid, &snapshot,
                                     !(events & UB_CLIENT_EVENT_CONNECT),
                                     events & ~UB_CLIENT_EVENT_CONNECT);
  client_snapshot(c, result < 0 ? UB_READY_ERROR : snapshot);
  if (ready)
    *ready = c->ready;
  return result;
}
/* No application callbacks, waits or allocations occur in this bounded
 * established-client probe. The live PID belongs to this entry only. */
int ub_client_progress_ready_batch(ub_client *c, unsigned wanted,
                                   unsigned max_polls, unsigned budget_us,
                                   unsigned *ready, unsigned *polls) {
  pid_t current_pid = client_process();
  if (!c || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!max_polls || max_polls > 16 || budget_us > 100 ||
      (wanted & ~(UB_READY_READ | UB_READY_WRITE))) {
    errno = EINVAL;
    return -1;
  }
  unsigned count = 0;
  int result = 0;
  struct timespec started = {0};
  uint64_t deadline = 0;
  if (budget_us && max_polls > 1) {
    if (clock_gettime(CLOCK_MONOTONIC, &started))
      return -1;
    deadline = (uint64_t)started.tv_sec * 1000000000 + started.tv_nsec +
               (uint64_t)budget_us * 1000;
  }
  while (budget_us && count < max_polls) {
    if (count && deadline) {
      struct timespec now;
      if (clock_gettime(CLOCK_MONOTONIC, &now)) {
        result = -1;
        break;
      }
      if ((uint64_t)now.tv_sec * 1000000000 + now.tv_nsec >= deadline)
        break;
    }
    unsigned snapshot = 0;
    result = client_progress_owned(c, current_pid, &snapshot, 1, 0);
    count++;
    client_snapshot(c, result < 0 ? UB_READY_ERROR : snapshot);
    if (result < 0 || !(c->ready & UB_READY_CONNECTED) || c->sources_dirty ||
        (c->ready & (wanted | UB_READY_EOF | UB_READY_ERROR |
                     UB_READY_EVENT_SOURCES_CHANGED)))
      break;
  }
  if (ready)
    *ready = c->ready;
  if (polls)
    *polls = count;
  return result;
}
int ub_client_progress(ub_client *c) {
  return ub_client_progress_ready(c, NULL);
}

static int client_control_fd(const ub_client *c) {
  if (c->pid != getpid()) {
    errno = ECHILD;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (c->stream)
    return ub_stream_control_fd(c->stream);
  if (c->tcpfd >= 0)
    return c->tcpfd;
  /* Worker owns the descriptor while initializing and may close it. */
  errno = EAGAIN;
  return -1;
}
int ub_client_keepalive(ub_client *c, int interval) {
  if (interval <= 0) {
    errno = EINVAL;
    return -1;
  }
  int fd = client_control_fd(c), yes = 1, count = 3;
  int spacing = interval / 3 ? interval / 3 : 1;
  if (fd < 0)
    return -1;
  if (setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &yes, sizeof(yes)) < 0 ||
      setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &interval, sizeof(interval)) <
          0 ||
      setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &spacing, sizeof(spacing)) <
          0 ||
      setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &count, sizeof(count)) < 0)
    return -1;
  return 0;
}
int ub_client_tcp_user_timeout(ub_client *c, unsigned timeout) {
  int fd = client_control_fd(c);
  if (fd < 0)
    return -1;
  return setsockopt(fd, IPPROTO_TCP, TCP_USER_TIMEOUT, &timeout,
                    sizeof(timeout));
}

int ub_client_get_event_fd(const ub_client *c) {
  return c->pid == getpid() ? c->epfd : -1;
}
unsigned ub_client_readiness_hint(const ub_client *c) {
  return c ? c->error_code ? UB_READY_ERROR : c->ready : 0;
}
size_t ub_client_write_budget_hint(const ub_client *c) {
  return c && !c->error_code && c->stream
             ? ub_stream_write_budget_hint(c->stream)
             : 0;
}
unsigned ub_client_readiness(const ub_client *c) {
  if (c->pid != getpid())
    return UB_READY_ERROR;
  return ub_client_readiness_hint(c);
}
const char *ub_client_error(const ub_client *c) {
  if (c->pid != getpid())
    return "URMA client cannot be used after fork";
  return c->error_code ? c->error : c->stream ? ub_stream_error(c->stream) : "";
}
int ub_client_errno(const ub_client *c) {
  pid_t current_pid = getpid();
  if (c->pid != current_pid)
    return ECHILD;
  return c->error_code ? c->error_code
         : c->stream   ? ub_stream_errno_checked_pid(c->stream, current_pid)
                       : 0;
}
size_t ub_client_pending_output(const ub_client *c) {
  return c->pid == getpid() && c->stream ? ub_stream_pending_output(c->stream)
                                         : 0;
}
static ssize_t client_read_some_checked_pid(ub_client *c, pid_t current_pid,
                                            void *data, size_t size,
                                            int deferred) {
  if (!c || current_pid <= 0 || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream) {
    errno = EAGAIN;
    return -1;
  }
  unsigned ready = 0;
  ssize_t result = deferred ? ub_stream_read_ready_deferred_checked_pid(
                                  c->stream, current_pid, data, size, &ready)
                            : ub_stream_read_ready_checked_pid(
                                  c->stream, current_pid, data, size, &ready);
  client_snapshot(c, ready);
  return result;
}
ssize_t ub_client_read_some(ub_client *c, void *data, size_t size) {
  return client_read_some_checked_pid(c, client_process(), data, size, 0);
}
ssize_t ub_client_read_some_deferred(ub_client *c, void *data, size_t size) {
  return client_read_some_checked_pid(c, client_process(), data, size, 1);
}
ssize_t ub_client_read_some_deferred_checked_pid(ub_client *c,
                                                 pid_t current_pid, void *data,
                                                 size_t size) {
  return client_read_some_checked_pid(c, current_pid, data, size, 1);
}
ssize_t ub_client_writev_some(ub_client *c, const struct iovec *iov,
                              int count) {
  pid_t current_pid = client_process();
  if (current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream) {
    errno = EAGAIN;
    return -1;
  }
  unsigned ready = 0;
  ssize_t result = ub_stream_writev_ready_checked_pid(c->stream, current_pid,
                                                      iov, count, &ready);
  client_snapshot(c, ready);
  return result;
}

pid_t ub_client_check_owner(const ub_client *c) {
  pid_t current_pid = c ? client_process() : -1;
  if (!c || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  return current_pid;
}
static pid_t client_stream_access_checked_pid(const ub_client *c,
                                              pid_t current_pid, int cleanup) {
  if (!c || current_pid <= 0 || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!cleanup && c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream) {
    errno = EAGAIN;
    return -1;
  }
  return current_pid;
}
static pid_t client_stream_access(const ub_client *c, int cleanup) {
  return client_stream_access_checked_pid(c, ub_client_check_owner(c), cleanup);
}
int ub_client_tx_buffer_acquire(ub_client *c, size_t minimum, unsigned *buffer,
                                void **data, size_t *capacity) {
  if (client_stream_access(c, 0) < 0)
    return -1;
  return ub_stream_tx_buffer_acquire(c->stream, minimum, buffer, data,
                                     capacity);
}
int ub_client_tx_buffer_release(ub_client *c, unsigned buffer) {
  if (client_stream_access(c, 1) < 0)
    return -1;
  return ub_stream_tx_buffer_release(c->stream, buffer);
}
int ub_client_tx_buffer_busy(const ub_client *c, unsigned buffer) {
  if (client_stream_access(c, 0) < 0)
    return -1;
  return ub_stream_tx_buffer_busy(c->stream, buffer);
}
ssize_t ub_client_write_registered_some(ub_client *c, unsigned buffer,
                                        size_t offset, size_t length) {
  pid_t current_pid = client_process();
  if (!c || current_pid != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (c->error_code) {
    errno = c->error_code;
    return -1;
  }
  if (!c->stream) {
    errno = EAGAIN;
    return -1;
  }
  unsigned ready = 0;
  ssize_t result = ub_stream_write_registered_ready_checked_pid(
      c->stream, current_pid, buffer, offset, length, &ready);
  client_snapshot(c, ready);
  return result;
}

int ub_client_read_offer_supported(const ub_client *c) {
  if (client_stream_access(c, 0) < 0)
    return -1;
  return ub_stream_read_offer_supported(c->stream);
}
ssize_t ub_client_write_read_offer_some(ub_client *c, unsigned buffer,
                                        size_t offset, size_t length) {
  if (client_stream_access(c, 0) < 0)
    return -1;
  unsigned ready = 0;
  ssize_t result =
      ub_stream_write_read_offer(c->stream, buffer, offset, length, &ready);
  client_snapshot(c, ready);
  return result;
}

ssize_t ub_client_write_read_offer_prefixed_some(ub_client *c, unsigned buffer,
                                                 size_t offset,
                                                 size_t prefix_length,
                                                 size_t body_length) {
  if (client_stream_access(c, 0) < 0)
    return -1;
  unsigned ready = 0;
  ssize_t result = ub_stream_write_read_offer_prefixed(
      c->stream, buffer, offset, prefix_length, body_length, &ready);
  client_snapshot(c, ready);
  return result;
}

int ub_client_rx_peek_checked_pid(ub_client *c, pid_t current_pid,
                                  ub_rx_span *span) {
  if (client_stream_access_checked_pid(c, current_pid, 0) < 0)
    return -1;
  return ub_stream_rx_peek_checked_pid(c->stream, current_pid, span);
}
int ub_client_rx_peek(ub_client *c, ub_rx_span *span) {
  return ub_client_rx_peek_checked_pid(c, ub_client_check_owner(c), span);
}
ssize_t ub_client_rx_consume_checked_pid(ub_client *c, pid_t current_pid,
                                         const ub_rx_span *span,
                                         size_t length) {
  if (client_stream_access_checked_pid(c, current_pid, 0) < 0)
    return -1;
  unsigned ready = 0;
  ssize_t result = ub_stream_rx_consume_checked_pid(c->stream, current_pid,
                                                    span, length, 1, &ready);
  if (result >= 0 || (ready & UB_READY_ERROR))
    client_snapshot(c, ready);
  return result;
}
ssize_t ub_client_rx_consume(ub_client *c, const ub_rx_span *span,
                             size_t length) {
  /* Public calls cannot reuse a peek PID: callers may fork between calls. */
  return ub_client_rx_consume_checked_pid(c, ub_client_check_owner(c), span,
                                          length);
}
ssize_t ub_client_rx_read_prefix_checked_pid(ub_client *c, pid_t current_pid,
                                             const ub_rx_span *span,
                                             size_t prefix, void *data,
                                             size_t body) {
  if (client_stream_access_checked_pid(c, current_pid, 0) < 0)
    return -1;
  unsigned ready = 0;
  ssize_t result = ub_stream_rx_read_prefix_checked_pid(
      c->stream, current_pid, span, prefix, data, body, &ready);
  if (result >= 0 || (ready & UB_READY_ERROR))
    client_snapshot(c, ready);
  return result;
}
static int client_wait_fd(int fd, short events, int64_t deadline) {
  int64_t left = deadline - ub_client_now_ms();
  if (left <= 0) {
    errno = ETIMEDOUT;
    return -1;
  }
  struct pollfd pfd = {.fd = fd, .events = events};
  int rc = poll(&pfd, 1, left > 10 ? 10 : (int)left);
  if (rc < 0 && errno == EINTR)
    return 0;
  if (rc > 0 && (pfd.revents & POLLNVAL)) {
    errno = EBADF;
    return -1;
  }
  return rc;
}
static int client_wait_ready(ub_client *c, unsigned mask, int64_t deadline) {
  for (;;) {
    if (deadline <= ub_client_now_ms()) {
      errno = ETIMEDOUT;
      return -1;
    }
    unsigned ready;
    if (ub_client_progress_ready(c, &ready) < 0)
      return -1;
    if (ready & UB_READY_ERROR) {
      errno = ub_client_errno(c);
      return -1;
    }
    if (ready & mask)
      return 0;
    if (ready & UB_READY_EOF) {
      errno = ECONNRESET;
      return -1;
    }
    if (client_wait_fd(c->epfd, POLLIN, deadline) < 0)
      return -1;
  }
}
ub_client *ub_client_connect(const char *host, unsigned port,
                             const ub_config *config, int64_t deadline,
                             char *error, size_t error_size) {
  ub_client *c = ub_client_connect_start(host, port, NULL, config, deadline,
                                         error, error_size);
  if (!c)
    return NULL;
  if (client_wait_ready(c, UB_READY_CONNECTED, deadline) == 0)
    return c;
  int saved = errno;
  if (error && error_size)
    snprintf(error, error_size, "%s",
             *ub_client_error(c) ? ub_client_error(c) : strerror(saved));
  (void)ub_client_close(c, 0, ub_client_now_ms() + 1000);
  errno = saved;
  return NULL;
}
ssize_t ub_client_read(ub_client *c, void *data, size_t size,
                       int64_t deadline) {
  if (client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!size)
    return 0;
  for (;;) {
    if (client_wait_ready(c, UB_READY_READ | UB_READY_EOF, deadline) < 0)
      return -1;
    ssize_t n = ub_client_read_some(c, data, size);
    if (n >= 0 || (errno != EAGAIN && errno != EWOULDBLOCK))
      return n;
  }
}
ssize_t ub_client_writev(ub_client *c, const struct iovec *iov, int count,
                         int64_t deadline) {
  if (client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (count < 0 || (count && !iov)) {
    errno = EINVAL;
    return -1;
  }
  int nonempty = 0;
  for (int i = 0; i < count; i++)
    nonempty |= iov[i].iov_len != 0;
  if (!nonempty)
    return 0;
  for (;;) {
    if (client_wait_ready(c, UB_READY_WRITE, deadline) < 0)
      return -1;
    ssize_t n = ub_client_writev_some(c, iov, count);
    if (n >= 0 || (errno != EAGAIN && errno != EWOULDBLOCK))
      return n;
  }
}
void ub_client_dispose(ub_client *c) {
  if (!c || client_process() != c->pid)
    return;
  (void)client_watch(c, -1, 0);
  if (c->tcpfd >= 0) {
    close(c->tcpfd);
    c->tcpfd = -1;
  }
  if (c->init)
    ub_stream_create_abort(c->init);
  if (!c->stream && !c->init) {
    client_free(c);
    return;
  }
  if (c->stream)
    ub_stream_begin_close(c->stream,
                          !c->error_code && (c->ready & UB_READY_CONNECTED));
  c->ready = 0;
  c->retire_deadline =
      ub_client_now_ms() + c->config.drain_ms + c->config.retire_ms + 100;
  if (c->epfd >= 0) {
    close(c->epfd);
    c->epfd = -1;
  }
  pthread_mutex_lock(&retired_lock);
  c->next = NULL;
  if (retired_tail)
    retired_tail->next = c;
  else
    retired_head = c;
  retired_tail = c;
  retired_count++;
  pthread_mutex_unlock(&retired_lock);
}
int ub_client_close(ub_client *c, int graceful, int64_t deadline) {
  if (!c)
    return 0;
  if (client_process() != c->pid) {
    errno = ECHILD;
    return -1;
  }
  if (!c->stream) {
    if (c->init) {
      ub_stream_create_abort(c->init);
      for (;;) {
        ub_stream *unused = NULL;
        char detail[256];
        if (ub_stream_create_poll(c->init, &unused, detail, sizeof(detail)) !=
            0)
          break;
        if (client_wait_fd(ub_stream_create_fd(c->init), POLLIN, deadline) <
            0) {
          int saved = errno;
          ub_client_dispose(c);
          errno = saved;
          return -1;
        }
      }
    }
    client_cancel_connect(c);
    client_free(c);
    return 0;
  }
  int code = 0;
  c->ready = 0;
  ub_stream_begin_close(c->stream, graceful);
  while (!ub_stream_close_complete(c->stream)) {
    (void)ub_stream_progress(c->stream);
    if (ub_stream_close_complete(c->stream))
      break;
    if (client_wait_fd(ub_stream_event_fd(c->stream), POLLIN, deadline) < 0) {
      code = errno ? errno : EIO;
      ub_stream_begin_close(c->stream, 0);
      break;
    }
  }
  if (!code && graceful)
    code = ub_stream_errno(c->stream);
  if (ub_stream_destroy(c->stream) < 0 && !code)
    code = EIO;
  client_free(c);
  if (code)
    errno = code;
  return code ? -1 : 0;
}
