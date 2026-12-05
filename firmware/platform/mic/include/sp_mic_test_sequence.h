/** Deterministic I2S bench protocol. Never auto-detect this format on microphones. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define SP_MIC_TEST_FRAME_MASK UINT32_C(0xfffff)
#define SP_MIC_TEST_MARKER UINT32_C(0x400000)

/* Positive signed-24 PCM: marker 01, two channel bits, then 20 frame bits.
 * On the wire this payload occupies bits 31..8 of a 32-bit Philips slot. */
static inline uint32_t sp_mic_test_payload(uint8_t channel, uint32_t frame)
{
    return SP_MIC_TEST_MARKER | ((uint32_t)channel << 20) | (frame & SP_MIC_TEST_FRAME_MASK);
}

typedef enum {
    SP_MIC_TEST_NO_ERROR,
    SP_MIC_TEST_FORMAT,
    SP_MIC_TEST_CHANNEL,
    SP_MIC_TEST_GAP,
    SP_MIC_TEST_DUPLICATE,
    SP_MIC_TEST_REORDER,
    SP_MIC_TEST_ALIGNMENT,
} sp_mic_test_error_t;

typedef struct {
    uint64_t checked;
    uint64_t missing;
    uint64_t duplicates;
    uint64_t reordered;
    uint64_t format_errors;
    uint64_t channel_errors;
    uint64_t alignment_errors;
    uint64_t recent;
    uint64_t first_ordinal;
    uint32_t latest;
    uint32_t first_payload;
    uint32_t first_expected;
    uint32_t first_attempt;
    sp_mic_test_error_t first_error;
    bool started;
} sp_mic_test_sequence_t;

/* A forward gap counts skipped IDs at the time of detection. A late arrival
 * does not erase it. Compare modular distances below half the sequence range.
 * The 64-ID history distinguishes recent repeats from late first arrivals. */
static inline void sp_mic_test_check(
    sp_mic_test_sequence_t *state, uint8_t channel, uint32_t payload, uint32_t attempt
)
{
    const uint64_t ordinal = state->checked++;
    const uint32_t frame = payload & SP_MIC_TEST_FRAME_MASK;
    const uint32_t expected = (state->latest + 1u) & SP_MIC_TEST_FRAME_MASK;
    sp_mic_test_error_t error = SP_MIC_TEST_NO_ERROR;
    if ((payload & ~UINT32_C(0x3fffff)) != SP_MIC_TEST_MARKER) {
        ++state->format_errors;
        error = SP_MIC_TEST_FORMAT;
    } else if (payload != sp_mic_test_payload(channel, frame)) {
        ++state->channel_errors;
        error = SP_MIC_TEST_CHANNEL;
    } else if (!state->started) {
        state->started = true;
        state->latest = frame;
        state->recent = 1u;
    } else {
        const uint32_t forward = (frame - state->latest) & SP_MIC_TEST_FRAME_MASK;
        if (forward != 0u && forward <= SP_MIC_TEST_FRAME_MASK / 2u) {
            if (forward > 1u) {
                state->missing += forward - 1u;
                error = SP_MIC_TEST_GAP;
            }
            state->latest = frame;
            state->recent = (forward < 64u ? state->recent << forward : 0u) | 1u;
        } else {
            const uint32_t back = (state->latest - frame) & SP_MIC_TEST_FRAME_MASK;
            const uint64_t bit = back < 64u ? UINT64_C(1) << back : 0u;
            if ((state->recent & bit) != 0u) {
                ++state->duplicates;
                error = SP_MIC_TEST_DUPLICATE;
            } else {
                ++state->reordered;
                state->recent |= bit;
                error = SP_MIC_TEST_REORDER;
            }
        }
    }
    if (error != SP_MIC_TEST_NO_ERROR && state->first_error == SP_MIC_TEST_NO_ERROR) {
        state->first_error = error;
        state->first_ordinal = ordinal;
        state->first_expected = state->started ? expected : UINT32_MAX;
        state->first_payload = payload;
        state->first_attempt = attempt;
    }
}

/* Compare same-position slots only when both carry a recognizable payload. */
static inline void sp_mic_test_align(
    sp_mic_test_sequence_t *state, uint32_t reference, uint32_t payload, uint32_t attempt
)
{
    if (((reference & ~UINT32_C(0x3fffff)) == SP_MIC_TEST_MARKER)
        && ((payload & ~UINT32_C(0x3fffff)) == SP_MIC_TEST_MARKER)
        && ((reference ^ payload) & SP_MIC_TEST_FRAME_MASK) != 0u) {
        ++state->alignment_errors;
        if (state->first_error == SP_MIC_TEST_NO_ERROR) {
            state->first_error = SP_MIC_TEST_ALIGNMENT;
            state->first_ordinal = state->checked - 1u;
            state->first_expected = reference & SP_MIC_TEST_FRAME_MASK;
            state->first_payload = payload;
            state->first_attempt = attempt;
        }
    }
}
