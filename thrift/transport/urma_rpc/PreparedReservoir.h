/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <urmalab/PreparedReservoir.h>
namespace apache::thrift::urma_rpc {
template<class T> using PreparedReservoir = urmalab::PreparedReservoir<T>;
} // namespace apache::thrift::urma_rpc
