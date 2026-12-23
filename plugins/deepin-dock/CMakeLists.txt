cmake_minimum_required(VERSION 3.16)
set(HEZARFEN_VERSION "1.1.0")
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/../../VERSION")
    file(READ "${CMAKE_CURRENT_SOURCE_DIR}/../../VERSION" _raw_ver)
    string(STRIP "${_raw_ver}" _raw_ver)
    if(_raw_ver)
        set(HEZARFEN_VERSION "${_raw_ver}")
    endif()
endif()
project(hezarfen-dock-plugin VERSION ${HEZARFEN_VERSION} LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)
set(CMAKE_AUTOUIC ON)

find_package(Qt6 REQUIRED COMPONENTS Core Gui Widgets DBus Svg)
find_package(Dtk6 REQUIRED COMPONENTS Core Gui Widget)
find_package(PkgConfig REQUIRED)
pkg_check_modules(DdeDock REQUIRED IMPORTED_TARGET dde-dock)

add_library(hezarfen-dock-plugin SHARED
    src/hezarfenplugin.h
    src/hezarfenplugin.cpp
    src/quicktilewidget.h
    src/quicktilewidget.cpp
    src/trayiconwidget.h
    src/trayiconwidget.cpp
    src/castpopupapplet.h
    src/castpopupapplet.cpp
)

target_include_directories(hezarfen-dock-plugin PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
    /usr/include/dde-dock
)

target_link_libraries(hezarfen-dock-plugin PRIVATE
    Qt6::Core
    Qt6::Gui
    Qt6::Widgets
    Qt6::DBus
    Qt6::Svg
    Dtk6::Core
    Dtk6::Gui
    Dtk6::Widget
    PkgConfig::DdeDock
)

install(TARGETS hezarfen-dock-plugin LIBRARY DESTINATION lib/dde-dock/plugins)
