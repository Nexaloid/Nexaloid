# tinfl from https://github.com/richgel999/miniz/releases/tag/3.1.0
add_library(nx_inflate STATIC vendor/miniz/miniz_tinfl.c)
set_target_properties(nx_inflate PROPERTIES C_VISIBILITY_PRESET hidden)
target_compile_definitions(nx_inflate PUBLIC MINIZ_NO_DEFLATE_APIS MINIZ_NO_ARCHIVE_APIS
    MINIZ_NO_ZLIB_APIS MINIZ_NO_STDIO MINIZ_NO_TIME)
install(FILES vendor/miniz/LICENSE DESTINATION share/nexaloid RENAME MINIZ-LICENSE.txt)

function(nx_provider target source)
    add_library(${target} SHARED ${source} common.c)
    target_include_directories(${target} PRIVATE ../../include)
    target_link_libraries(${target} PRIVATE yyjson nx_inflate Threads::Threads)
    install(TARGETS ${target} RUNTIME DESTINATION bin LIBRARY DESTINATION lib)
    set_target_properties(${target} PROPERTIES PREFIX "" C_VISIBILITY_PRESET hidden)
    if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang" AND NOT MSVC)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Werror -ffp-contract=off)
    endif()
endfunction()

nx_provider(nexaloid_plugin_hmm_lattice hmm.c)
nx_provider(nexaloid_plugin_entity_bmes entity.c)
