/* SPDX-License-Identifier: BSD-3-Clause
 * Standalone C consumer: only installed headers/library, no application source.
 * Native build checks identity only; mock build exercises a complete stream.
 * Mock traffic uses the control socket and is never hardware performance evidence. */
#define _POSIX_C_SOURCE 200809L
#include <urmalib/identity.h>
#include <urmalib/ub_stream.h>
#include <urmalib/ub_registered_pool.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifdef UB_TRANSPORT_MOCK
static int echo_stream(void) {
    int fds[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, fds)) return 1;
    ub_config cfg;
    ub_config_default(&cfg);
    cfg.frame_size = 64;
    cfg.slots = 4;
    char error[256] = {0};
    ub_stream *a = ub_stream_create(fds[0], 0, &cfg, error, sizeof(error));
    if (!a) { close(fds[0]); close(fds[1]); return 2; }
    ub_stream *b = ub_stream_create(fds[1], 1, &cfg, error, sizeof(error));
    if (!b) { close(fds[1]); ub_stream_destroy(a); return 3; }
    unsigned char input[257], output[257] = {0};
    for (size_t i = 0; i < sizeof(input); i++) input[i] = (unsigned char)(i * 13u + i / 17u);
    size_t sent = 0, received = 0;
    int result = 4;
    for (unsigned i = 0; i < 100000; ++i) {
        if (ub_stream_progress(a) < 0 || ub_stream_progress(b) < 0) break;
        if ((ub_stream_ready(a) & UB_READY_CONNECTED) && sent < sizeof(input)) {
            ssize_t n = ub_stream_write(a, input + sent, sizeof(input) - sent);
            if (n > 0) sent += (size_t)n;
            else if (n < 0 && errno != EAGAIN) break;
        }
        ssize_t n = ub_stream_read(b, output + received, sizeof(output) - received);
        if (n > 0) received += (size_t)n;
        else if (n < 0 && errno != EAGAIN) break;
        if (received == sizeof(input)) {
            result = memcmp(input, output, sizeof(input)) ? 5 : 0;
            break;
        }
    }
    int destroy_a = ub_stream_destroy(a);
    int destroy_b = ub_stream_destroy(b);
    if (destroy_a || destroy_b) result = 6;
    return result;
}
#endif
int main(void) {
    const urmalib_identity *id = urmalib_get_identity();
    if (urmalib_check_abi(URMALIB_ABI_VERSION, sizeof(ub_config), sizeof(ub_stats))) return 10;
#ifdef UB_TRANSPORT_MOCK
    if (urmalib_require_provider(URMALIB_PROVIDER_MOCK)) return 11;
    int result = echo_stream();
#else
    if (urmalib_require_provider(URMALIB_PROVIDER_NATIVE)) return 12;
    int result = 0; /* Native build identity, not a device test. */
#endif
    printf("URMALIB_CONSUMER version=%s abi=%u provider=%s wire=%s result=%d\n",
        id->version, id->abi_version, id->provider, id->wire_profile, result);
    return result;
}
