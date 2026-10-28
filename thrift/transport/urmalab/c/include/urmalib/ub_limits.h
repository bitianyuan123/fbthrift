/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef URMALIB_UB_LIMITS_H
#define URMALIB_UB_LIMITS_H
/* Software/wire admission bounds; not a device maximum transfer size. */

#ifdef __cplusplus
extern "C" {
#endif
#define UB_FRAME_HEADER 40u
#define UB_MAX_SLOTS 256u
#define UB_MAX_PAYLOAD 65536u
#define UB_CTP_MAX_PAYLOAD (4096u - UB_FRAME_HEADER)
#define UB_SEND_BATCH_MAX 32u
#define UB_RECV_BATCH_MAX 32u
#ifdef __cplusplus
}
#endif
#endif
