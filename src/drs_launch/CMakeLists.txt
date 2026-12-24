cmake_minimum_required(VERSION 3.8)
project(drs_launch)

find_package(ament_cmake_auto)
ament_auto_find_build_dependencies()

if(BUILD_TESTING)
  find_package(ament_lint_auto REQUIRED)
  ament_lint_auto_find_test_dependencies()
endif()

ament_auto_package(INSTALL_TO_SHARE
  launch
  scripts
)
