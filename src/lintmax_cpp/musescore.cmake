function(lintmax_diagnostic_source name source owner)
    if(NOT TARGET "${owner}")
        message(FATAL_ERROR "lintmax-cpp: missing compilation context ${owner}")
    endif()
    if(NOT EXISTS "${CMAKE_SOURCE_DIR}/${source}")
        message(FATAL_ERROR "lintmax-cpp: missing diagnostic source ${source}")
    endif()
    add_library("lintmax_cpp_${name}" OBJECT "${CMAKE_SOURCE_DIR}/${source}")
    if(source MATCHES "\\.(h|hh|hpp|hxx)$")
        set_source_files_properties("${CMAKE_SOURCE_DIR}/${source}" PROPERTIES LANGUAGE CXX)
    endif()
    set_target_properties("lintmax_cpp_${name}" PROPERTIES
        EXCLUDE_FROM_ALL TRUE
        AUTOMOC OFF
        AUTOUIC OFF
        AUTORCC OFF
        UNITY_BUILD OFF
    )
    target_link_libraries("lintmax_cpp_${name}" PRIVATE "${owner}")
    target_include_directories("lintmax_cpp_${name}" PRIVATE "$<TARGET_PROPERTY:${owner},INCLUDE_DIRECTORIES>")
    target_compile_definitions("lintmax_cpp_${name}" PRIVATE "$<TARGET_PROPERTY:${owner},COMPILE_DEFINITIONS>")
    target_compile_options("lintmax_cpp_${name}" PRIVATE "$<TARGET_PROPERTY:${owner},COMPILE_OPTIONS>")
    get_target_property(lintmax_pch_owner "${owner}" PRECOMPILE_HEADERS_REUSE_FROM)
    if(lintmax_pch_owner)
        target_precompile_headers("lintmax_cpp_${name}" REUSE_FROM "${lintmax_pch_owner}")
    else()
        get_target_property(lintmax_pch_headers "${owner}" PRECOMPILE_HEADERS)
        if(lintmax_pch_headers)
            target_precompile_headers("lintmax_cpp_${name}" PRIVATE ${lintmax_pch_headers})
        endif()
    endif()
endfunction()

function(lintmax_musescore_diagnostics)
    lintmax_diagnostic_source(project_stub src/stubs/project/projectconfigurationstub.cpp project)
    lintmax_diagnostic_source(web_title src/web/appshell/view/mainwindowtitleprovider.cpp appshell)
    if(TARGET muse_audio_engine)
        lintmax_diagnostic_source(abstract_sequence src/framework/audio/engine/internal/abstracteventsequencer.h muse_audio_engine)
    endif()
endfunction()

cmake_language(DEFER CALL lintmax_musescore_diagnostics)
