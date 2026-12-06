cmake_minimum_required(VERSION 3.16)
# Platform capture/observation stack + dBmap Ear product modules.
# List platform components explicitly (same tree as Output uses for node_common
# alone). Do not include output_components (Helix/LittleFS) — builder has no net.
set(EXTRA_COMPONENT_DIRS
    "${CMAKE_CURRENT_LIST_DIR}/../platform/node_common"
    "${CMAKE_CURRENT_LIST_DIR}/../platform/mic"
    "${CMAKE_CURRENT_LIST_DIR}/../platform/audio"
    "${CMAKE_CURRENT_LIST_DIR}/../platform/observation"
    "${CMAKE_CURRENT_LIST_DIR}/../products/dbmap/ear"
)
include("$ENV{IDF_PATH}/tools/cmake/version.cmake")
set(ear_mdns_default ON)
if(IDF_VERSION_MAJOR GREATER_EQUAL 6)
    set(ear_mdns_default OFF)
endif()
option(DBMAP_MDNS "Include the platform mDNS client" ${ear_mdns_default})
if(NOT DEFINED SDKCONFIG_DEFAULTS)
    if(DEFINED ENV{SDKCONFIG_DEFAULTS})
        set(SDKCONFIG_DEFAULTS "$ENV{SDKCONFIG_DEFAULTS}")
    else()
        set(SDKCONFIG_DEFAULTS sdkconfig.defaults)
    endif()
endif()
if(IDF_VERSION_MAJOR GREATER_EQUAL 6)
    list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults.idf6")
endif()
if(NOT DBMAP_MDNS)
    list(APPEND EXCLUDE_COMPONENTS mdns)
    set(ENV{DBMAP_MDNS} OFF)
    list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults.unicast")
else()
    set(ENV{DBMAP_MDNS} ON)
endif()
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(esp-ear)
if(NOT DBMAP_MDNS AND CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES)
    message(FATAL_ERROR "Unicast-only EAR requires a fresh sdkconfig or disabled lwIP mDNS queries.")
endif()
