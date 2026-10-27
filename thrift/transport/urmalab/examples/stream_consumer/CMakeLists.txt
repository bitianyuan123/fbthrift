# SPDX-License-Identifier: Apache-2.0
cmake_minimum_required(VERSION 3.24)
project(urma_stream_consumer LANGUAGES CXX)
# An embedding build may already supply UrmaLab::core via add_subdirectory.
if(NOT TARGET UrmaLab::core)
  find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED COMPONENTS core)
endif()
add_executable(urma_stream_consumer main.cpp)
target_link_libraries(urma_stream_consumer PRIVATE UrmaLab::core)
enable_testing()
add_test(NAME installed_stream_contract COMMAND urma_stream_consumer)
