cmake_minimum_required(VERSION 3.15)
project(CalcVoice C)

find_package(Gint 2.10 REQUIRED)

add_executable(calcvoice
    calculator/main.c
    calculator/synth.c
    calculator/score.c
    calculator/song_io.c
    calculator/song_synth.c)
target_compile_features(calcvoice PRIVATE c_std_11)
# Use LTO for the application as well as gint. With the current fxSDK,
# mixing non-LTO application objects with gint put the initial jump target
# just past 0x00308000, where the calculator reported a startup TLB error.
target_compile_options(calcvoice PRIVATE -Os -flto -Wall -Wextra)
target_link_options(calcvoice PRIVATE -flto)
target_link_libraries(calcvoice Gint::Gint)

set(calcvoice_addin "${CMAKE_CURRENT_SOURCE_DIR}/CVOICE.g1a")
set(calcvoice_binary "${CMAKE_CURRENT_BINARY_DIR}/calcvoice.bin")
set(calcvoice_icon "${CMAKE_CURRENT_SOURCE_DIR}/calculator/icon.png")

add_custom_command(
    OUTPUT "${calcvoice_addin}"
    BYPRODUCTS "${calcvoice_binary}"
    COMMAND "${CMAKE_OBJCOPY}" -O binary -R .bss -R .gint_bss
        "$<TARGET_FILE:calcvoice>" "${calcvoice_binary}"
    COMMAND fxgxa --g1a -n CVoice -i "${calcvoice_icon}"
        -o "${calcvoice_addin}" "${calcvoice_binary}"
    DEPENDS calcvoice "${calcvoice_icon}"
    VERBATIM)
add_custom_target(calcvoice_addin ALL DEPENDS "${calcvoice_addin}")
