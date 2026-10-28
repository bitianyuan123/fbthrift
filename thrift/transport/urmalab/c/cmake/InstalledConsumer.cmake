# SPDX-License-Identifier: BSD-3-Clause
if(NOT URMALIB_BUILD OR NOT URMALIB_TEST_ROOT OR NOT URMALIB_CONSUMER)
  message(FATAL_ERROR "Missing installed-consumer test paths")
endif()
function(checked)
  execute_process(COMMAND ${ARGV} RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err)
  if(NOT rc EQUAL 0)
    message(FATAL_ERROR "Command failed (${rc}): ${ARGV}\n${out}\n${err}")
  endif()
endfunction()
file(MAKE_DIRECTORY ${URMALIB_TEST_ROOT})
checked(${CMAKE_COMMAND} --install ${URMALIB_BUILD} --prefix ${URMALIB_TEST_ROOT}/prefix)
checked(${CMAKE_COMMAND} -S ${URMALIB_CONSUMER} -B ${URMALIB_TEST_ROOT}/consumer
  -DCMAKE_PREFIX_PATH=${URMALIB_TEST_ROOT}/prefix -DEXPECT_URMALIB_PROVIDER=${URMALIB_PROVIDER})
checked(${CMAKE_COMMAND} --build ${URMALIB_TEST_ROOT}/consumer --parallel 2)
checked(${CMAKE_CTEST_COMMAND} --test-dir ${URMALIB_TEST_ROOT}/consumer --output-on-failure)
# Wrong-provider configuration must fail even though both expose identical APIs.
if(URMALIB_PROVIDER STREQUAL "mock")
  set(other native)
else()
  set(other mock)
endif()
execute_process(COMMAND ${CMAKE_COMMAND} -S ${URMALIB_CONSUMER}
  -B ${URMALIB_TEST_ROOT}/wrong-provider -DCMAKE_PREFIX_PATH=${URMALIB_TEST_ROOT}/prefix
  -DEXPECT_URMALIB_PROVIDER=${other} RESULT_VARIABLE wrong_rc OUTPUT_QUIET ERROR_QUIET)
if(wrong_rc EQUAL 0)
  message(FATAL_ERROR "Wrong-provider installed consumer unexpectedly configured")
endif()
