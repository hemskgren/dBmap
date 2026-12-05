#include <inttypes.h>
#include <stdio.h>

#include "driver/gpio.h"
#include "driver/rmt_tx.h"
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "ws_counter.h"

enum {
    SYMBOLS = 40,
    LOOPS = 1000,
    BURSTS = 25,
    EDGES_PER_BURST = SYMBOLS * LOOPS,
    RMT_HZ = 2000000,
    TX_TIMEOUT_MS = 4000,
    IDLE_SAMPLE_MS = 200,
};

static esp_err_t transmit(rmt_channel_handle_t tx, rmt_encoder_handle_t encoder,
                          const rmt_symbol_word_t *symbols, size_t count, int loops)
{
    const rmt_transmit_config_t config = {.loop_count = loops, .flags.eot_level = 0};
    esp_err_t err = rmt_transmit(tx, encoder, symbols, count * sizeof(*symbols), &config);
    if (err == ESP_OK) {
        err = rmt_tx_wait_all_done(tx, TX_TIMEOUT_MS);
    }
    return err;
}

static bool check_count(pcnt_unit_handle_t counter, const char *phase, unsigned burst,
                        int expected, esp_err_t tx_error, bool tx_attempted)
{
    uint32_t wraps_before = ws_counter_wraps();
    int observed = -1;
    esp_err_t err = pcnt_unit_get_count(counter, &observed);
    uint32_t wraps = ws_counter_wraps();
    int expected_wraps = expected / WS_HIGH_LIMIT;
    int expected_remainder = expected % WS_HIGH_LIMIT;
    int remainder = observed % WS_HIGH_LIMIT;
    bool unexpected_event = ws_counter_unexpected_event();
    bool stable = wraps_before == wraps;
    int input_level = gpio_get_level(CONFIG_EAR_WS_INPUT_GPIO);
    bool pass = tx_error == ESP_OK && err == ESP_OK && stable && !unexpected_event &&
                observed == expected && wraps == (uint32_t)expected_wraps && input_level == 0;
    printf("SCREEN,%s,%u,%s,%d,%d,%d,%" PRIu32 ",%d,%d,%s,%u,%u,%d,%s\n",
           phase, burst, tx_attempted ? esp_err_to_name(tx_error) : "IDLE",
           expected, observed, expected_wraps, wraps,
           expected_remainder, remainder, esp_err_to_name(err), stable,
           unexpected_event, input_level, pass ? "PASS" : "FAIL");
    return pass;
}

static esp_err_t prepare_tx(rmt_channel_handle_t *tx, rmt_encoder_handle_t *encoder)
{
    const rmt_tx_channel_config_t config = {
        .gpio_num = CONFIG_EAR_WS_SCREEN_TX_GPIO,
        .clk_src = RMT_CLK_SRC_XTAL,
        .resolution_hz = RMT_HZ,
        .mem_block_symbols = 48,
        .trans_queue_depth = 1,
    };
    esp_err_t err = rmt_new_tx_channel(&config, tx);
    if (err == ESP_OK) {
        const rmt_copy_encoder_config_t copy_config = {};
        err = rmt_new_copy_encoder(&copy_config, encoder);
    }
    if (err == ESP_OK) {
        err = rmt_enable(*tx);
    }
    return err;
}

void ws_screen_run(pcnt_unit_handle_t counter)
{
    rmt_channel_handle_t tx = NULL;
    rmt_encoder_handle_t encoder = NULL;
    puts("SCREEN_COLUMNS,phase,burst,tx_status,expected_edges,observed_edges,"
         "expected_wraps,observed_wraps,expected_remainder,observed_remainder,"
         "read_status,stable_wrap,unexpected_event,input_level,result");

    esp_err_t err = prepare_tx(&tx, &encoder);
    if (err != ESP_OK) {
        printf("SCREEN_RESULT,FAIL,tx_setup,%s\n", esp_err_to_name(err));
        return;
    }
    const rmt_symbol_word_t low = {.duration0 = 62, .duration1 = 63};
    err = transmit(tx, encoder, &low, 1, 0);
    if (err == ESP_OK) {
        err = pcnt_unit_start(counter);
    }
    if (err != ESP_OK) {
        printf("SCREEN_RESULT,FAIL,prime_or_start,%s\n", esp_err_to_name(err));
        return;
    }

    bool pass = true;
    for (unsigned sample = 0; sample < 2; ++sample) {
        vTaskDelay(pdMS_TO_TICKS(IDLE_SAMPLE_MS));
        pass &= check_count(counter, "held_low", 0, 0, ESP_OK, false);
    }

    rmt_symbol_word_t symbols[SYMBOLS];
    for (unsigned i = 0; i < SYMBOLS; ++i) {
        symbols[i] = (rmt_symbol_word_t){.level0 = 1, .duration0 = 62, .duration1 = 63};
    }
    unsigned completed = 0;
    for (unsigned burst = 1; pass && burst <= BURSTS; ++burst) {
        err = transmit(tx, encoder, symbols, SYMBOLS, LOOPS);
        vTaskDelay(pdMS_TO_TICKS(IDLE_SAMPLE_MS));
        pass = check_count(counter, "burst", burst, (int)burst * EDGES_PER_BURST,
                           err, true);
        if (err == ESP_OK) {
            ++completed;
        }
    }

    if (completed == BURSTS) {
        for (unsigned sample = 0; sample < 2; ++sample) {
            vTaskDelay(pdMS_TO_TICKS(IDLE_SAMPLE_MS));
            pass &= check_count(counter, "final_idle", BURSTS, BURSTS * EDGES_PER_BURST,
                                ESP_OK, false);
        }
    }
    err = pcnt_unit_stop(counter);
    pass &= err == ESP_OK && completed == BURSTS;
    printf("SCREEN_RESULT,%s,completed_bursts=%u,stop_status=%s\n",
           pass ? "PASS" : "FAIL", completed, esp_err_to_name(err));
}
