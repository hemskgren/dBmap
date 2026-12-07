/**
 * Host tests for ear_mic_levels_v1 aggregation.
 *
 *   cc -std=c11 -Wall -Wextra -Werror -O2 \
 *     -I firmware/products/dbmap/ear/ear_observation/include \
 *     firmware/products/dbmap/ear/ear_observation/ear_mic_levels.c \
 *     firmware/products/dbmap/ear/ear_observation/test_host/test_ear_mic_levels.c \
 *     -lm -o /tmp/test_ear_mic_levels && /tmp/test_ear_mic_levels
 */
#include "ear_mic_levels.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int g_failures = 0;

#define EXPECT(cond)                                                           \
    do {                                                                       \
        if (!(cond)) {                                                         \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);    \
            g_failures++;                                                      \
        }                                                                      \
    } while (0)

static ear_mic_levels_input_t window_at(
    uint32_t seq,
    int64_t end_us,
    uint8_t live,
    uint8_t coherent
)
{
    ear_mic_levels_input_t in;
    memset(&in, 0, sizeof(in));
    in.window_seq = seq;
    in.window_end_mono_us = end_us;
    in.live_count = live;
    in.coherent = coherent;
    return in;
}

static void set_ch(
    ear_mic_levels_input_t *in,
    uint8_t ch,
    float rms,
    float peak,
    uint32_t samples,
    int clipped
)
{
    in->ch[ch].valid = 1u;
    in->ch[ch].clipped = clipped ? 1u : 0u;
    in->ch[ch].sample_count = samples;
    in->ch[ch].rms_dbfs = rms;
    in->ch[ch].peak_dbfs = peak;
}

static void test_empty_and_unavailable(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 4);
    ear_mic_levels_history_finalize(&hist, 1000, 1000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_EMPTY);
    EXPECT(out.window_count == 0u);
    EXPECT(!out.has_span);
    EXPECT(out.microphone_count == 1u);
    EXPECT(!out.microphones[0].has_levels);

    ear_mic_levels_history_finalize(&hist, 0, 5000, 2, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_UNAVAILABLE);
    EXPECT(out.microphone_count == 2u);

    in = window_at(1, 1000, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 16000, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 5000, 8000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_EMPTY);
    /* Short ring starts after the interval: emptiness is proved. */
    ear_mic_levels_history_finalize(&hist, 0, 500, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_EMPTY);
    EXPECT(out.window_count == 0u);
}

static void test_complete_not_claimed_after_eviction(void)
{
    ear_mic_levels_slot_t slots[2];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 2);
    in = window_at(1, 500, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    in = window_at(2, 1500, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 1000, 2000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_COMPLETE);
    EXPECT(!out.has_span);
    EXPECT(out.window_count == 1u);

    in = window_at(3, 2500, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 1000, 2500, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_PARTIAL);
    EXPECT(out.has_span);
    EXPECT(out.window_count == 2u);
    EXPECT(out.first_window_end_mono_us == 1500);
    EXPECT(out.last_window_end_mono_us == 2500);
    EXPECT(hist.count == 2u);
    ear_mic_levels_history_finalize(&hist, 1000, 2500, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_PARTIAL);
}

static void test_weighted_rms_and_peak(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t a;
    ear_mic_levels_input_t b;
    const double mean_power = ((0.1 * 100.0) + (1.0e-4 * 300.0)) / 400.0;
    const float expect = (float)(10.0 * log10(mean_power));

    ear_mic_levels_history_init(&hist, slots, 4);
    a = window_at(1, 1000, 1, 1);
    set_ch(&a, 0, -10.0f, -3.0f, 100, 0);
    b = window_at(2, 2000, 1, 1);
    set_ch(&b, 0, -40.0f, -30.0f, 300, 1);
    ear_mic_levels_history_push(&hist, &a);
    ear_mic_levels_history_push(&hist, &b);
    ear_mic_levels_history_finalize(&hist, 0, 2000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_COMPLETE);
    EXPECT(out.microphones[0].has_levels);
    EXPECT(fabsf(out.microphones[0].rms_dbfs - expect) < 0.02f);
    EXPECT(out.microphones[0].rms_dbfs > -25.0f);
    EXPECT(out.microphones[0].peak_dbfs == -3.0f);
    EXPECT(out.microphones[0].clipped_window_count == 1u);
    EXPECT(out.microphones[0].valid_sample_count == 400u);
}

static void test_channels_are_independent(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t a;
    ear_mic_levels_input_t b;

    ear_mic_levels_history_init(&hist, slots, 4);
    a = window_at(1, 1000, 2, 1);
    set_ch(&a, 0, -12.0f, -6.0f, 16000, 0);
    b = window_at(2, 2000, 2, 1);
    set_ch(&b, 1, -18.0f, -9.0f, 8000, 0);
    ear_mic_levels_history_push(&hist, &a);
    ear_mic_levels_history_push(&hist, &b);
    ear_mic_levels_history_finalize(&hist, 0, 2000, 2, &out);
    EXPECT(out.microphone_count == 2u);
    EXPECT(out.microphones[0].valid_window_count == 1u);
    EXPECT(out.microphones[1].valid_window_count == 1u);
    EXPECT(out.microphones[0].invalid_window_count == 1u);
    EXPECT(out.microphones[1].invalid_window_count == 1u);
    EXPECT(fabsf(out.microphones[0].rms_dbfs - (-12.0f)) < 0.02f);
    EXPECT(fabsf(out.microphones[1].rms_dbfs - (-18.0f)) < 0.02f);
    EXPECT(out.microphones[0].valid_sample_count == 16000u);
    EXPECT(out.microphones[1].valid_sample_count == 8000u);
}

static void test_silence_and_four_mics(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;
    uint8_t ch;

    ear_mic_levels_history_init(&hist, slots, 4);
    in = window_at(1, 1000, 4, 1);
    for (ch = 0; ch < 4; ++ch) {
        set_ch(&in, ch, -120.0f, -120.0f, 16000, 0);
    }
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 1000, 4, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_COMPLETE);
    EXPECT(out.microphone_count == 4u);
    for (ch = 0; ch < 4; ++ch) {
        EXPECT(out.microphones[ch].index == ch);
        EXPECT(out.microphones[ch].has_levels);
        EXPECT(out.microphones[ch].rms_dbfs == -120.0f);
        EXPECT(out.microphones[ch].peak_dbfs == -120.0f);
        EXPECT(isfinite(out.microphones[ch].rms_dbfs));
    }
}

static void test_incoherent_is_partial(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 4);
    in = window_at(1, 1000, 2, 0);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    set_ch(&in, 1, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 1000, 2, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_PARTIAL);
    EXPECT(out.window_count == 0u);
    EXPECT(!out.has_span);
    EXPECT(!out.microphones[0].has_levels);
}

static void test_seq_gap_is_partial(void)
{
    ear_mic_levels_slot_t slots[4];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 4);
    in = window_at(1, 1000, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    in = window_at(3, 3000, 1, 1);
    set_ch(&in, 0, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 1000, 3000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_PARTIAL);
    EXPECT(out.window_count == 1u);
}

static void test_non_finite_is_invalid(void)
{
    ear_mic_levels_slot_t slots[2];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 2);
    in = window_at(1, 1000, 1, 1);
    set_ch(&in, 0, nanf(""), -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 1000, 1, &out);
    EXPECT(out.microphones[0].valid_window_count == 0u);
    EXPECT(out.microphones[0].invalid_window_count == 1u);
    EXPECT(!out.microphones[0].has_levels);
}

static void test_boundaries_wrap_and_live_count(void)
{
    ear_mic_levels_slot_t slots[2];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_interval_t again;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 2);
    in = window_at(1, 1000, 1, 1);
    set_ch(&in, 0, -12.0f, -6.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    in = window_at(2, 2000, 2, 1);
    set_ch(&in, 0, 0, 0, 0, 0);
    in.ch[0].valid = 0u;
    set_ch(&in, 1, -18.0f, -9.0f, 50, 0);
    ear_mic_levels_history_push(&hist, &in);

    ear_mic_levels_history_finalize(&hist, 1000, 2000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_COMPLETE);
    EXPECT(out.window_count == 1u);
    EXPECT(out.microphone_count == 2u);
    EXPECT(out.microphones[0].valid_window_count == 0u);
    EXPECT(out.microphones[0].invalid_window_count == 1u);
    EXPECT(out.microphones[1].valid_window_count == 1u);
    EXPECT(out.microphones[1].valid_sample_count == 50u);

    ear_mic_levels_history_finalize(&hist, 2000, 2000, 2, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_EMPTY);

    in = window_at(0u, 3000, 1, 1);
    set_ch(&in, 0, -12.0f, -6.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    EXPECT(hist.count == 2u);

    ear_mic_levels_history_init(&hist, slots, 1);
    in = window_at(UINT32_MAX, 1000, 1, 1);
    set_ch(&in, 0, -12.0f, -6.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    in = window_at(1u, 2000, 1, 1);
    set_ch(&in, 0, -12.0f, -6.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 2000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_PARTIAL);
    EXPECT(out.window_count == 1u);

    ear_mic_levels_history_init(&hist, slots, 1);
    in = window_at(4, 5000, 1, 1);
    set_ch(&in, 0, -12.0f, -6.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 1000, 1, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_UNAVAILABLE);

    ear_mic_levels_history_finalize(&hist, 0, 1000, 1, &again);
    EXPECT(again.coverage == out.coverage);
    EXPECT(again.window_count == out.window_count);
    EXPECT(hist.count == 1u);
}

static void test_unknown_live_count_is_not_one_mic(void)
{
    ear_mic_levels_slot_t slots[2];
    ear_mic_levels_history_t hist;
    ear_mic_levels_interval_t out;
    ear_mic_levels_input_t in;

    ear_mic_levels_history_init(&hist, slots, 2);
    ear_mic_levels_history_finalize(&hist, 0, 5000, 0, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_UNAVAILABLE);
    EXPECT(out.microphone_count == 0u);
    EXPECT(!out.microphones[0].has_levels);

    ear_mic_levels_history_finalize(&hist, 1000, 1000, 0, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_EMPTY);
    EXPECT(out.microphone_count == 0u);

    in = window_at(0u, 1000, 0, 1);
    ear_mic_levels_history_push(&hist, &in);
    EXPECT(hist.count == 0u);

    in = window_at(1, 1000, 2, 1);
    set_ch(&in, 0, EAR_MIC_LEVELS_SILENCE_DBFS, EAR_MIC_LEVELS_SILENCE_DBFS, 100, 0);
    set_ch(&in, 1, -20.0f, -10.0f, 100, 0);
    ear_mic_levels_history_push(&hist, &in);
    ear_mic_levels_history_finalize(&hist, 0, 1000, 0, &out);
    EXPECT(out.coverage == EAR_MIC_COVERAGE_COMPLETE);
    EXPECT(out.microphone_count == 2u);
    EXPECT(out.microphones[0].has_levels);
    EXPECT(fabsf(out.microphones[0].rms_dbfs - EAR_MIC_LEVELS_SILENCE_DBFS) < 0.05f);
    EXPECT(out.microphones[1].valid_window_count == 1u);
}

static void test_sizes(void)
{
    printf(
        "ear_mic_levels slot=%zu interval=%zu history64=%zu\n",
        sizeof(ear_mic_levels_slot_t),
        sizeof(ear_mic_levels_interval_t),
        sizeof(ear_mic_levels_slot_t) * 64u
    );
    EXPECT(sizeof(ear_mic_levels_slot_t) < 128u);
    EXPECT(EAR_MIC_LEVELS_MAX == 4u);
}

int main(void)
{
    test_empty_and_unavailable();
    test_complete_not_claimed_after_eviction();
    test_weighted_rms_and_peak();
    test_channels_are_independent();
    test_silence_and_four_mics();
    test_incoherent_is_partial();
    test_seq_gap_is_partial();
    test_non_finite_is_invalid();
    test_boundaries_wrap_and_live_count();
    test_unknown_live_count_is_not_one_mic();
    test_sizes();
    if (g_failures != 0) {
        fprintf(stderr, "%d failure(s)\n", g_failures);
        return 1;
    }
    printf("test_ear_mic_levels ok\n");
    return 0;
}
