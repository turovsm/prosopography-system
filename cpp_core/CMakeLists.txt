cmake_minimum_required(VERSION 3.24)
project(prosopography_core LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(PROSOPO_BUILD_TESTS "Build C++ GoogleTest suite" ON)
option(PROSOPO_BUILD_PYTHON "Build nanobind Python extension module" OFF)
option(PROSOPO_WARNINGS_AS_ERRORS "Treat compiler warnings as errors" OFF)
option(PROSOPO_ENABLE_SANITIZERS "Enable ASan and UBSan (GCC/Clang)" OFF)

add_library(prosopography_core STATIC
        src/text_norm.cpp
        src/entity_resolution.cpp
        src/graph_analytics.cpp
)

target_include_directories(prosopography_core
        PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
)

set_target_properties(prosopography_core PROPERTIES POSITION_INDEPENDENT_CODE ON)

if(MSVC)
    set(PROSOPO_WARN_FLAGS /W4 /permissive-)
    if(PROSOPO_WARNINGS_AS_ERRORS)
        list(APPEND PROSOPO_WARN_FLAGS /WX)
    endif()
else()
    set(PROSOPO_WARN_FLAGS
            -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wno-missing-field-initializers
    )
    if(PROSOPO_WARNINGS_AS_ERRORS)
        list(APPEND PROSOPO_WARN_FLAGS -Werror)
    endif()
endif()

target_compile_options(prosopography_core PRIVATE ${PROSOPO_WARN_FLAGS})

if(PROSOPO_ENABLE_SANITIZERS AND NOT MSVC)
    target_compile_options(prosopography_core PUBLIC
            -fsanitize=address,undefined
            -fno-omit-frame-pointer
    )
    target_link_options(prosopography_core PUBLIC
            -fsanitize=address,undefined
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
            tests/test_entity_resolution.cpp
            tests/test_graph_analytics.cpp
    )
    target_compile_options(prosopography_tests PRIVATE ${PROSOPO_WARN_FLAGS})
    target_link_libraries(prosopography_tests PRIVATE
            prosopography_core
            GTest::gtest_main
    )

    include(GoogleTest)
    gtest_discover_tests(prosopography_tests)
endif()

if(PROSOPO_BUILD_PYTHON)
    find_package(Python 3.11 REQUIRED COMPONENTS Interpreter Development.Module)
    execute_process(
        COMMAND "${Python_EXECUTABLE}" -m nanobind --cmake_dir
        OUTPUT_STRIP_TRAILING_WHITESPACE
        OUTPUT_VARIABLE nanobind_ROOT
        RESULT_VARIABLE nanobind_RC
    )
    if(NOT nanobind_RC EQUAL 0)
        message(FATAL_ERROR "Failed to locate nanobind CMake directory via Python")
    endif()
    find_package(nanobind CONFIG REQUIRED)

    nanobind_add_module(prosopo_core NB_STATIC python/bindings.cpp)
    target_link_libraries(prosopo_core PRIVATE prosopography_core)
    target_compile_options(prosopo_core PRIVATE ${PROSOPO_WARN_FLAGS})

    install(TARGETS prosopo_core LIBRARY DESTINATION .)
endif()
