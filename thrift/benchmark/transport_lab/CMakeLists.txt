# This directory is added after thrift/lib by the top-level build.
# Functions remain visible after add_subdirectory(thrift), but its variables
# do not. Initialize THRIFT_COMPILER in this directory so the generation rule
# names the existing compiler target and receives its build dependency.
include(ThriftLibrary)

thrift_generate(
  TransportLab.thrift LANGUAGE cpp2 SERVICES TransportLab
  OUT_SOURCES transport_lab_generated)

add_library(fbthrift_transport_lab_idl STATIC ${transport_lab_generated})
target_link_libraries(fbthrift_transport_lab_idl PUBLIC thriftcpp2 Folly::folly)
target_include_directories(fbthrift_transport_lab_idl PUBLIC
  "${PROJECT_SOURCE_DIR}" "${PROJECT_BINARY_DIR}")
if(TARGET fbthrift_urma_rocket_shutdown_test)
  target_compile_definitions(fbthrift_urma_rocket_shutdown_test PRIVATE
    TRANSPORT_LAB_RETENTION_TEST=1)
  target_link_libraries(fbthrift_urma_rocket_shutdown_test PRIVATE
    fbthrift_transport_lab_idl)
endif()

foreach(role server client)
  add_executable(fbthrift_transport_lab_${role} ${role}.cpp)
  target_link_libraries(fbthrift_transport_lab_${role}
    PRIVATE fbthrift_transport_lab_idl Folly::folly)
  if(THRIFT_URMA)
    target_compile_definitions(fbthrift_transport_lab_${role}
      PRIVATE TRANSPORT_LAB_HAS_URMA=1)
    target_link_libraries(fbthrift_transport_lab_${role} PRIVATE fbthrift_urma_rpc)
  endif()
endforeach()

# The histogram test has no Thrift/Folly dependency and can also be compiled
# directly with c++ -std=c++17 histogram_test.cpp.
add_executable(fbthrift_transport_lab_histogram_test histogram_test.cpp)
add_executable(fbthrift_transport_lab_retirement_wait_test retirement_wait_test.cpp)
add_executable(fbthrift_response_factory_test ResponseFactoryTest.cpp)
target_link_libraries(fbthrift_response_factory_test PRIVATE thriftcpp2 Folly::folly)
if(THRIFT_URMA)
  target_compile_definitions(fbthrift_response_factory_test PRIVATE TRANSPORT_LAB_HAS_URMA=1)
  target_sources(fbthrift_response_factory_test PRIVATE
    "${PROJECT_SOURCE_DIR}/thrift/transport/urmalab/tests/FakeProvider.cpp")
  target_link_libraries(fbthrift_response_factory_test PRIVATE fbthrift_urmalab_transport)
endif()
if(BUILD_TESTING)
  add_test(NAME fbthrift_transport_lab_histogram
    COMMAND fbthrift_transport_lab_histogram_test)
  add_test(NAME fbthrift_transport_lab_retirement_wait
    COMMAND fbthrift_transport_lab_retirement_wait_test)
  add_test(NAME fbthrift_response_factory
    COMMAND fbthrift_response_factory_test)
endif()
