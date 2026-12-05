#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "driver/pulse_cnt.h"

enum { WS_HIGH_LIMIT = 32767, WS_LOW_LIMIT = -32768 };

uint32_t ws_counter_wraps(void);
bool ws_counter_unexpected_event(void);
void ws_screen_run(pcnt_unit_handle_t counter);
