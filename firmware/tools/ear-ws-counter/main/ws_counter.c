#include <inttypes.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

#include "driver/gpio.h"
#ifndef EAR_WS_SCREENING
#include "driver/gptimer.h"
#endif
#include "driver/pulse_cnt.h"
#include "esp_app_desc.h"
#include "esp_check.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "ws_counter.h"

enum {
    WRAP_GUARD = 1024,
    TIMER_HZ = 1000000,
    REPORTS = 3661,
    MAX_BRACKET_TICKS = 1000,
};

static _Atomic uint32_t high_events;
static _Atomic bool unexpected_event;

uint32_t ws_counter_wraps(void)
{
    return atomic_load(&high_events);
}

bool ws_counter_unexpected_event(void)
{
    return atomic_load(&unexpected_event);
}

static bool on_watch(pcnt_unit_handle_t unit, const pcnt_watch_event_data_t *event,
                     void *context)
{
    (void)unit;
    (void)context;
    if (event->watch_point_value == WS_HIGH_LIMIT) {
        atomic_fetch_add(&high_events, 1);
    } else {
        atomic_store(&unexpected_event, true);
    }
    return false;
}

void app_main(void)
{
    const int pin = CONFIG_EAR_WS_INPUT_GPIO;
    const esp_app_desc_t *app = esp_app_get_description();
    char elf_sha[65];
    esp_app_get_elf_sha256(elf_sha, sizeof(elf_sha));
#ifdef EAR_WS_SCREENING
    const int tx_pin = CONFIG_EAR_WS_SCREEN_TX_GPIO;
    printf("SCREEN_META,1,%08" PRIx32 ",%s,%s,%s,%d,%d\n",
           esp_random(), app->version, app->idf_ver, elf_sha, pin, tx_pin);
    if (!GPIO_IS_VALID_GPIO(pin) || !GPIO_IS_VALID_OUTPUT_GPIO(tx_pin) || pin == tx_pin) {
        puts("SCREEN_RESULT,FAIL,invalid_or_missing_gpio");
        return;
    }
#else
    printf("WS_META,1,%08" PRIx32 ",%s,%s,%s,%d,XTAL,%d,%d,%d\n",
           esp_random(), app->version, app->idf_ver, elf_sha, pin,
           TIMER_HZ, WS_HIGH_LIMIT, WRAP_GUARD);
    if (!GPIO_IS_VALID_GPIO(pin)) {
        puts("WS_ERROR,configure_verified_input_gpio");
        return;
    }
#endif

    pcnt_unit_handle_t counter;
    const pcnt_unit_config_t counter_config = {
        .low_limit = WS_LOW_LIMIT, .high_limit = WS_HIGH_LIMIT, .flags.accum_count = 1,
    };
    ESP_ERROR_CHECK(pcnt_new_unit(&counter_config, &counter));
    pcnt_channel_handle_t channel;
    const pcnt_chan_config_t channel_config = {
        .edge_gpio_num = pin, .level_gpio_num = -1,
    };
    ESP_ERROR_CHECK(pcnt_new_channel(counter, &channel_config, &channel));
    ESP_ERROR_CHECK(gpio_set_pull_mode(pin, GPIO_FLOATING));
    ESP_ERROR_CHECK(pcnt_channel_set_edge_action(channel, PCNT_CHANNEL_EDGE_ACTION_INCREASE,
                                                 PCNT_CHANNEL_EDGE_ACTION_HOLD));
    ESP_ERROR_CHECK(pcnt_unit_add_watch_point(counter, WS_LOW_LIMIT));
    ESP_ERROR_CHECK(pcnt_unit_add_watch_point(counter, WS_HIGH_LIMIT));
    const pcnt_event_callbacks_t callbacks = {.on_reach = on_watch};
    ESP_ERROR_CHECK(pcnt_unit_register_event_callbacks(counter, &callbacks, NULL));
    ESP_ERROR_CHECK(pcnt_unit_enable(counter));
    ESP_ERROR_CHECK(pcnt_unit_clear_count(counter));

#ifdef EAR_WS_SCREENING
    ws_screen_run(counter);
#else
    gptimer_handle_t timer;
    const gptimer_config_t timer_config = {
        .clk_src = GPTIMER_CLK_SRC_XTAL,
        .direction = GPTIMER_COUNT_UP,
        .resolution_hz = TIMER_HZ,
    };
    ESP_ERROR_CHECK(gptimer_new_timer(&timer_config, &timer));
    uint32_t resolution;
    ESP_ERROR_CHECK(gptimer_get_resolution(timer, &resolution));
    ESP_ERROR_CHECK(resolution == TIMER_HZ ? ESP_OK : ESP_ERR_INVALID_STATE);
    ESP_ERROR_CHECK(gptimer_enable(timer));
    ESP_ERROR_CHECK(gptimer_start(timer));
    ESP_ERROR_CHECK(pcnt_unit_start(counter));

    TickType_t schedule = xTaskGetTickCount();
    for (unsigned seq = 0; seq < REPORTS; ++seq) {
        uint64_t before, after;
        uint32_t wraps_before, wraps_after;
        int count, remainder;
        bool valid;
        /* Retry away from the boundary. The hardware can reset before its ISR
         * runs, and the driver's accumulator updates before our callback. */
        for (unsigned retry = 0; ; ++retry) {
            wraps_before = ws_counter_wraps();
            ESP_ERROR_CHECK(gptimer_get_raw_count(timer, &before));
            ESP_ERROR_CHECK(pcnt_unit_get_count(counter, &count));
            ESP_ERROR_CHECK(gptimer_get_raw_count(timer, &after));
            wraps_after = ws_counter_wraps();
            remainder = count % WS_HIGH_LIMIT;
            valid = count >= 0 && wraps_before == wraps_after &&
                    (uint32_t)(count / WS_HIGH_LIMIT) == wraps_after &&
                    remainder >= WRAP_GUARD && remainder < WS_HIGH_LIMIT - WRAP_GUARD &&
                    after >= before && after - before <= MAX_BRACKET_TICKS &&
                    !ws_counter_unexpected_event();
            if (valid || retry == 20) {
                break;
            }
            vTaskDelay(1);
        }
        printf("WS,%u,%" PRIu64 ",%" PRIu64 ",%d,%" PRIu32 ",%s\n",
               seq, before, after, count, wraps_after, valid ? "ok" : "invalid");
        vTaskDelayUntil(&schedule, pdMS_TO_TICKS(1000));
    }
    ESP_ERROR_CHECK(pcnt_unit_stop(counter));
    puts("WS_END");
#endif
}
