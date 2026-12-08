cmake_minimum_required(VERSION 3.24)
project(prosopography_core LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(PROSOPO_BUILD_TESTS "Build C++ GoogleTest suite" ON)
option(PROSOPO_BUILD_PYTHON "Build Python nanobind extension" OFF)

add_library(prosopography_core STATIC
        src/text_norm.cpp
)

target_include_directories(prosopography_core
        PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
)

set_target_properties(prosopography_core PROPERTIES POSITION_INDEPENDENT_CODE ON)

if(MSVC)
    target_compile_options(prosopography_core PRIVATE /W4 /permissive-)
else()
    target_compile_options(prosopography_core PRIVATE
            -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion
    )
endif()

if(PROSOPO_BUILD_TESTS)
    include(FetchContent)
    FetchContent_Declare(
            googletest
            URL https://github.com/google/googletest/archive/refs/tags/v1.15.2.zip
    )
    set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
    FetchContent_MakeAvailable(googletest)

    enable_testing()

    add_executable(prosopography_tests
            tests/test_text_norm.cpp
    )
    target_link_libraries(prosopography_tests PRIVATE
            prosopography_core
            GTest::gtest_main
    )

    include(GoogleTest)
    gtest_discover_tests(prosopography_tests)
endif()