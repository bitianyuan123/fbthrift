/* SPDX-License-Identifier: BSD-3-Clause */
#include <urmalib/identity.h>
#include <urmalib/ub_client.h>
#include <urmalib/ub_client_adapter.h>
#include <urmalib/ub_stream_adapter.h>
#include <urmalib/ub_registered_pool.h>
#include <urmalib/ub_resource_config.h>
#include <urmalib/ub_prof_json.h>
#include <urmalib/ub_log.h>
int main() {
    ub_config config{};
    ub_config_default(&config);
    return urmalib_check_abi(URMALIB_ABI_VERSION, sizeof(config), sizeof(ub_stats)) ||
        ub_prof_sample_period() != 0;
}
