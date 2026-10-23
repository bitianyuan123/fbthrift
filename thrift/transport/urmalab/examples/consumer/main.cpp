/* SPDX-License-Identifier: Apache-2.0 */
#include <urmalab/Core.h>
#include <urmalab/ProcessMemoryPool.h>
#include <urmalab/PollingPolicy.h>
#ifdef TEST_NATIVE
#include <urmalab/NativeProvider.h>
#endif
#include <iostream>
#include <stdexcept>
#include <string>

// Integration test of installed headers, link closure and bounded arena reuse.
// This program does not load an SDK, open a device or measure transport speed.
int main() {
  namespace u = apache::thrift::urmalab;
  u::PoolConfig config;
  config.connection = u::Config{2, 2, 8192, 2};
  config.txSlots = 4;
  config.receiveWindows = 2;
  auto pool = std::make_shared<u::ProcessMemoryPool>(config);
  auto tx = pool->acquireTx();
  auto window = pool->acquireWindow();
  if (tx == u::ProcessMemoryPool::invalid || window == u::ProcessMemoryPool::invalid)
    return 1;
  pool->txSlot(tx)[0] = std::byte{0x71};
  if (pool->region(window).receiveWindowBytes == 0) return 2;
  pool->releaseTx(tx);
  pool->releaseWindow(window);
  const auto snapshot = pool->snapshotStats();
  if (snapshot.txInUse != 0 || snapshot.receiveWindowsInUse != 0) return 3;
#ifdef TEST_NATIVE
  // Link the native implementation without relying on a deployed liburma.
  // A deliberately absent library must produce a controlled load error.
  u::NativeConfig native;
  native.library = "/__urmalab_missing_library__/liburma.so";
  bool rejected = false;
  try { (void)u::makeNativeProvider(native); }
  catch (const std::exception&) { rejected = true; }
  if (!rejected) return 4;
#endif
  std::cout << "installed UrmaLab core/native link and pool lifetime passed; no hardware validation\n";
}
