/* SPDX-License-Identifier: BSD-3-Clause
 * Copyright (c) 2026 Contributors. */
#ifndef URMALIB_IDENTITY_H
#define URMALIB_IDENTITY_H
#include <stddef.h>
#include <stdint.h>
#define URMALIB_VERSION "0.1.0"
#define URMALIB_ABI_VERSION 1u
#ifdef __cplusplus
extern "C" {
#endif

enum urmalib_provider_kind {
    URMALIB_PROVIDER_NATIVE = 1,
    URMALIB_PROVIDER_MOCK = 2
};
/* Build capabilities, not proof of deployed device support or hardware tests. */
enum urmalib_capability {
    URMALIB_CAP_COMPAT_WIRE = UINT64_C(1) << 0,
    URMALIB_CAP_REGISTERED_SOURCE = UINT64_C(1) << 1,
    URMALIB_CAP_REGISTERED_TARGET = UINT64_C(1) << 2,
    URMALIB_CAP_EVENT_SOURCES = UINT64_C(1) << 3,
    URMALIB_CAP_BACKGROUND_POOL = UINT64_C(1) << 4,
    URMALIB_CAP_ASYNC_INIT_RETIRE = UINT64_C(1) << 5
};
typedef struct urmalib_identity {
    uint32_t struct_size;
    uint32_t abi_version;
    uint32_t provider_kind;
    uint32_t reserved;
    uint64_t capabilities;
    const char *version;
    const char *provider; /* "native" or "mock"; immutable build selection. */
    const char *wire_profile; /* "redis-stream-v1-v6", not UrmaLab UBL1 v3. */
    const char *source_sha256;
} urmalib_identity;
/* Borrowed immutable process-lifetime storage; no initialization or I/O. */
const urmalib_identity *urmalib_get_identity(void);
/* Fail closed if headers/struct ABI or selected provider do not match. */
int urmalib_check_abi(uint32_t abi, size_t config_size, size_t stats_size);
int urmalib_require_provider(enum urmalib_provider_kind provider);
#ifdef __cplusplus
}
#endif
#endif
