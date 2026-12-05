if("$ENV{EAR_WS_SCREENING}" STREQUAL "1")
    idf_component_register(SRCS "ws_counter.c" "ws_screen.c"
        PRIV_REQUIRES esp_driver_pcnt esp_driver_rmt esp_driver_gpio
                      esp_app_format esp_hw_support freertos)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE EAR_WS_SCREENING=1)
else()
    idf_component_register(SRCS "ws_counter.c"
        PRIV_REQUIRES esp_driver_pcnt esp_driver_gptimer esp_driver_gpio
                      esp_app_format esp_hw_support freertos)
endif()
