// The pinned Folly detects liburing by header presence, independently of CMake's
// library discovery. Keep its compiled feature set consistent with an explicit
// CMAKE_DISABLE_FIND_PACKAGE_LibUring=ON in this source build.
#pragma once

// Consume the original header first. Its #pragma once prevents later includes
// from restoring FOLLY_HAS_LIBURING based on a system header's presence.
#include <folly/io/async/Liburing.h>
#undef FOLLY_HAS_LIBURING
#define FOLLY_HAS_LIBURING 0
