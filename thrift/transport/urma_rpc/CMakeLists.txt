add_library(fbthrift_urma_rpc TransportFactory.cpp)
thrift_configure_target(fbthrift_urma_rpc PUBLIC)
target_link_libraries(fbthrift_urma_rpc PUBLIC
  thriftcpp2 fbthrift_urmalab_transport fbthrift_urmalab_native)

add_executable(fbthrift_urma_prepared_pool_test PreparedReservoirTest.cpp)
thrift_configure_target(fbthrift_urma_prepared_pool_test PRIVATE)
target_link_libraries(fbthrift_urma_prepared_pool_test PRIVATE UrmaLab::folly)
if(BUILD_TESTING)
  add_test(NAME fbthrift_urma_prepared_pool_test
    COMMAND fbthrift_urma_prepared_pool_test)
endif()

add_executable(fbthrift_urma_rocket_shutdown_test
  RocketShutdownTest.cpp ../urmalab/tests/FakeProvider.cpp)
thrift_configure_target(fbthrift_urma_rocket_shutdown_test PRIVATE)
target_include_directories(fbthrift_urma_rocket_shutdown_test PRIVATE
  ../urmalab ../urmalab/tests)
target_link_libraries(fbthrift_urma_rocket_shutdown_test PRIVATE
  thriftcpp2 fbthrift_urmalab_transport)
if(BUILD_TESTING)
  add_test(NAME fbthrift_urma_rocket_shutdown_test
    COMMAND fbthrift_urma_rocket_shutdown_test)
endif()
