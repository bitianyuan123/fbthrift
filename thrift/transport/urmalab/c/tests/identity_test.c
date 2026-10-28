/* SPDX-License-Identifier: BSD-3-Clause */
#include <urmalib/identity.h>
#include <urmalib/ub_stream.h>
#include <assert.h>
#include <errno.h>
#include <string.h>
int main(void) {
    const urmalib_identity *id = urmalib_get_identity();
    assert(id && id->struct_size >= sizeof(*id));
    assert(!strcmp(id->version, URMALIB_VERSION));
    assert(id->abi_version == URMALIB_ABI_VERSION);
    assert(strlen(id->source_sha256) == 64);
    assert(!strcmp(id->wire_profile, "redis-stream-v1-v6"));
    assert(!urmalib_check_abi(URMALIB_ABI_VERSION, sizeof(ub_config), sizeof(ub_stats)));
    assert(urmalib_check_abi(2, sizeof(ub_config), sizeof(ub_stats)) == -1 && errno == EPROTO);
    assert(urmalib_check_abi(1, sizeof(ub_config)-1, sizeof(ub_stats)) == -1 && errno == EPROTO);
    assert(urmalib_require_provider(0) == -1 && errno == EINVAL);
#ifdef UB_TRANSPORT_MOCK
    assert(!strcmp(id->provider, "mock"));
    assert(!urmalib_require_provider(URMALIB_PROVIDER_MOCK));
    assert(urmalib_require_provider(URMALIB_PROVIDER_NATIVE) == -1 && errno == EPROTONOSUPPORT);
#else
    assert(!strcmp(id->provider, "native"));
    assert(!urmalib_require_provider(URMALIB_PROVIDER_NATIVE));
    assert(urmalib_require_provider(URMALIB_PROVIDER_MOCK) == -1 && errno == EPROTONOSUPPORT);
#endif
    return 0;
}
