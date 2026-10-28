# SPDX-License-Identifier: Apache-2.0
cmake_minimum_required(VERSION 3.24)
project(fbthrift_urmalab VERSION 0.3.0 LANGUAGES C CXX)
set(URMALAB_ABI_GENERATION 3)
option(URMALAB_NATIVE "Build the real liburma provider (dlopen runtime)" OFF)
option(URMALAB_FOLLY "Build the Folly AsyncTransport adapter" OFF)
option(URMALAB_TESTS "Build deterministic state-machine tests" ON)
option(URMALAB_INSTALL "Install standalone core/native SDK (no Thrift adapter)" ${PROJECT_IS_TOP_LEVEL})
set(URMALAB_EXTERNAL_CORE_PREFIX "" CACHE PATH
  "Use an installed UrmaLab core/native SDK for the application adapter")
include(GNUInstallDirs)
find_package(Threads REQUIRED)
if(URMALAB_EXTERNAL_CORE_PREFIX)
  set(urmalab_components core)
  if(URMALAB_NATIVE)
    list(APPEND urmalab_components native)
  endif()
  # The explicit prefix takes precedence over a prior build's package cache.
  unset(UrmaLab_DIR CACHE)
  find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED
    COMPONENTS ${urmalab_components}
    PATHS "${URMALAB_EXTERNAL_CORE_PREFIX}" NO_DEFAULT_PATH)
  # TransportFactory is a sibling directory. Imported targets/aliases must be
  # visible there, otherwise CMake mistakes the name for a -l linker argument.
  set_property(TARGET UrmaLab::core PROPERTY IMPORTED_GLOBAL TRUE)
  add_library(fbthrift_urmalab_core ALIAS UrmaLab::core)
  if(URMALAB_NATIVE)
    set_property(TARGET UrmaLab::native PROPERTY IMPORTED_GLOBAL TRUE)
    add_library(fbthrift_urmalab_native ALIAS UrmaLab::native)
  endif()
  # Only the application adapter is built here. Do not re-export imported
  # libraries or silently compile another copy of their implementation.
  set(URMALAB_INSTALL OFF)
else()
add_library(fbthrift_urmalab_core ArenaMemory.cpp Core.cpp ProcessMemoryPool.cpp)
add_library(UrmaLab::core ALIAS fbthrift_urmalab_core)
target_compile_features(fbthrift_urmalab_core PUBLIC cxx_std_20)
# Match the installed <urmalab/...> spelling for add_subdirectory consumers,
# including exported source directories whose basename is not "urmalab".
set(urmalab_public_headers Core.h ArenaMemory.h ProcessMemoryPool.h PollingPolicy.h
  MemoryLayout.h FreeSlotBitmap.h)
if(URMALAB_NATIVE)
  list(APPEND urmalab_public_headers NativeProvider.h)
endif()
foreach(header IN LISTS urmalab_public_headers)
  configure_file(${header} ${CMAKE_CURRENT_BINARY_DIR}/include/urmalab/${header} COPYONLY)
endforeach()
target_include_directories(fbthrift_urmalab_core PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}>
  $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
target_link_libraries(fbthrift_urmalab_core PUBLIC Threads::Threads)
target_compile_options(fbthrift_urmalab_core PRIVATE -Wall -Wextra -Wpedantic)
if(URMALAB_NATIVE)
  find_path(URMA_INCLUDE_DIR urma_api.h REQUIRED)
  add_library(fbthrift_urmalab_native NativeProvider.cpp)
  add_library(UrmaLab::native ALIAS fbthrift_urmalab_native)
  target_compile_features(fbthrift_urmalab_native PUBLIC cxx_std_20)
  target_include_directories(fbthrift_urmalab_native PRIVATE ${URMA_INCLUDE_DIR})
  target_link_libraries(fbthrift_urmalab_native PUBLIC fbthrift_urmalab_core PRIVATE ${CMAKE_DL_LIBS})
endif()
endif()
if(URMALAB_FOLLY)
  if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/UrmaAsyncTransport.cpp")
    message(FATAL_ERROR "The standalone SDK includes core/native only. Build the Thrift/Folly adapter in the fbthrift checkout.")
  endif()
  if(NOT TARGET Folly::folly)
    find_package(folly CONFIG REQUIRED)
  endif()
  add_library(fbthrift_urmalab_transport UrmaAsyncTransport.cpp)
  target_compile_features(fbthrift_urmalab_transport PUBLIC cxx_std_20)
  target_include_directories(fbthrift_urmalab_transport PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/../../..)
  target_link_libraries(fbthrift_urmalab_transport PUBLIC fbthrift_urmalab_core Folly::folly)
endif()
if(URMALAB_INSTALL)
  include(CMakePackageConfigHelpers)
  set(urmalab_install_targets fbthrift_urmalab_core)
  set_target_properties(fbthrift_urmalab_core PROPERTIES
    EXPORT_NAME core OUTPUT_NAME urmalab_core_v${URMALAB_ABI_GENERATION}
    VERSION ${PROJECT_VERSION} SOVERSION ${URMALAB_ABI_GENERATION}
    POSITION_INDEPENDENT_CODE ON)
  if(URMALAB_NATIVE)
    list(APPEND urmalab_install_targets fbthrift_urmalab_native)
    set_target_properties(fbthrift_urmalab_native PROPERTIES
      EXPORT_NAME native OUTPUT_NAME urmalab_native_v${URMALAB_ABI_GENERATION}
      VERSION ${PROJECT_VERSION} SOVERSION ${URMALAB_ABI_GENERATION}
      POSITION_INDEPENDENT_CODE ON)
    install(FILES NativeProvider.h DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/urmalab)
  endif()
  install(TARGETS ${urmalab_install_targets} EXPORT UrmaLabTargets
    ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
  install(FILES Core.h ArenaMemory.h ProcessMemoryPool.h PollingPolicy.h
    MemoryLayout.h FreeSlotBitmap.h DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/urmalab)
  set(urmalab_cmake_dir ${CMAKE_INSTALL_LIBDIR}/cmake/UrmaLab)
  configure_package_config_file(cmake/UrmaLabConfig.cmake.in
    ${CMAKE_CURRENT_BINARY_DIR}/UrmaLabConfig.cmake
    INSTALL_DESTINATION ${urmalab_cmake_dir})
  # This prototype exposes C++ types; do not imply cross-version ABI stability.
  write_basic_package_version_file(${CMAKE_CURRENT_BINARY_DIR}/UrmaLabConfigVersion.cmake
    VERSION ${PROJECT_VERSION} COMPATIBILITY ExactVersion)
  install(EXPORT UrmaLabTargets NAMESPACE UrmaLab:: DESTINATION ${urmalab_cmake_dir})
  install(FILES ${CMAKE_CURRENT_BINARY_DIR}/UrmaLabConfig.cmake
    ${CMAKE_CURRENT_BINARY_DIR}/UrmaLabConfigVersion.cmake DESTINATION ${urmalab_cmake_dir})
  install(FILES SDK.md LICENSE DESTINATION ${CMAKE_INSTALL_DATADIR}/urmalab)
  install(DIRECTORY examples/consumer examples/stream_consumer DESTINATION ${CMAKE_INSTALL_DATADIR}/urmalab/examples)
endif()
if(URMALAB_TESTS)
  enable_testing()
  add_executable(urmalab_free_slots_test tests/FreeSlotBitmapTest.cpp)
  target_link_libraries(urmalab_free_slots_test PRIVATE fbthrift_urmalab_core)
  add_test(NAME urmalab_free_slots_test COMMAND urmalab_free_slots_test)
  if(NOT URMALAB_EXTERNAL_CORE_PREFIX)
  # Compile the allocator consumers here so syscall wrapping also works when
  # the production core target is configured as a shared library.
  add_executable(urmalab_arena_test tests/ArenaMemoryTest.cpp tests/FakeProvider.cpp
    ArenaMemory.cpp Core.cpp ProcessMemoryPool.cpp)
  target_compile_features(urmalab_arena_test PRIVATE cxx_std_20)
  target_include_directories(urmalab_arena_test PRIVATE
    ${CMAKE_CURRENT_BINARY_DIR}/include ${CMAKE_CURRENT_SOURCE_DIR})
  target_link_libraries(urmalab_arena_test PRIVATE Threads::Threads)
  target_link_options(urmalab_arena_test PRIVATE
    -Wl,--wrap=mmap -Wl,--wrap=munmap -Wl,--wrap=madvise
    -Wl,--wrap=posix_memalign -Wl,--wrap=open)
  add_test(NAME urmalab_arena_test COMMAND urmalab_arena_test)
  endif()
  add_executable(urmalab_core_test tests/CoreTest.cpp tests/FakeProvider.cpp)
  target_link_libraries(urmalab_core_test PRIVATE fbthrift_urmalab_core)
  add_test(NAME urmalab_core_test COMMAND urmalab_core_test)
  add_executable(urmalab_process_pool_test tests/ProcessPoolTest.cpp tests/FakeProvider.cpp)
  target_link_libraries(urmalab_process_pool_test PRIVATE fbthrift_urmalab_core)
  add_test(NAME urmalab_process_pool_test COMMAND urmalab_process_pool_test)
  add_executable(urmalab_polling_test tests/PollingPolicyTest.cpp)
  target_link_libraries(urmalab_polling_test PRIVATE fbthrift_urmalab_core)
  add_test(NAME urmalab_polling_test COMMAND urmalab_polling_test)
endif()
if(URMALAB_TESTS AND URMALAB_FOLLY)
  add_executable(urmalab_transport_test tests/AsyncTransportTest.cpp tests/FakeProvider.cpp)
  target_link_libraries(urmalab_transport_test PRIVATE fbthrift_urmalab_transport)
  add_test(NAME urmalab_transport_test COMMAND urmalab_transport_test)
endif()
if(URMALAB_TESTS AND URMALAB_NATIVE)
  find_path(URMA_INCLUDE_DIR urma_api.h REQUIRED)
  add_library(urmalab_native_shim SHARED tests/NativeShim.cpp)
  target_compile_features(urmalab_native_shim PRIVATE cxx_std_20)
  target_include_directories(urmalab_native_shim PRIVATE ${URMA_INCLUDE_DIR})
  add_executable(urmalab_native_load_test tests/NativeLoadTest.cpp)
  target_include_directories(urmalab_native_load_test PRIVATE ${URMA_INCLUDE_DIR})
  target_link_libraries(urmalab_native_load_test PRIVATE fbthrift_urmalab_native)
  add_dependencies(urmalab_native_load_test urmalab_native_shim)
  add_test(NAME urmalab_native_load_test COMMAND urmalab_native_load_test)
  add_test(NAME urmalab_native_api_test
    COMMAND urmalab_native_load_test $<TARGET_FILE:urmalab_native_shim>)
endif()

# Independent C runtime; disabled by default to preserve existing RPC targets.
add_subdirectory(c)
