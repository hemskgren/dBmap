/**
 * Report-interval per-microphone levels (schema ear_mic_levels_v1).
 *
 * Version 1 measurement semantics, not repeated on the wire:
 * - RMS is the sample-count-weighted mean of linear power,
 *   10*log10(sum(power_i * n_i) / sum(n_i)), then clamped to [-120, 0].
 *   power_i is 10^(rms_dbfs/10) from the existing per-channel L0 window.
 *   dBFS values are not averaged.
 * - Peak is the maximum peak_dbfs among that channel's valid windows.
 * - Both levels are finite and in [-120, 0], or both null.
 * - Digital silence is the existing -120 dBFS floor.
 *
 * coverage describes the shared acquisition windows in (start, end]:
 * - complete: every acquired window ending in the interval is still retained,
 *   the retained sequence has no gap, and every retained slot is one
 *   software measure window. The context interval remains the requested span.
 * - partial: at least the history cannot prove that. A contiguous retained
 *   sequence can still be only the tail left after ring eviction.
 * - empty: the interval length is zero, or retained history proves no
 *   acquired window ended inside it. A ring that has never evicted and
 *   starts after the interval is empty.
 * - unavailable: the interval length is positive and retained history cannot
 *   prove what it contained. A full ring whose oldest window is already
 *   past the interval is unavailable.
 *
 * complete is refused when it cannot be established. Shared window_seq from
 * one analyze call is one software measure window. It is not sample-level
 * alignment or cross-channel phase coherence.
 *
 * Each channel aggregates its own valid windows. Equal valid_window_count
 * values do not mean the same windows and are not simultaneous ILD.
 *
 * Future embedded DoA integrates at the existing multi-channel analyze intake
 * (dbmap_ear_acoustic_analyze_pcm_job / one PCM window job). PCM is released
 * at the end of that pass. The complex spectrum workspace is reused and not
 * retained. This history keeps power, peak, validity, clip, and sample count
 * for the same horizon as the L0 ring. It does not keep PCM or spectra.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EAR_MIC_LEVELS_MAX 4u
#define EAR_MIC_LEVELS_SILENCE_DBFS (-120.0f)

typedef enum {
    EAR_MIC_COVERAGE_EMPTY = 0,
    EAR_MIC_COVERAGE_UNAVAILABLE = 1,
    EAR_MIC_COVERAGE_PARTIAL = 2,
    EAR_MIC_COVERAGE_COMPLETE = 3,
} ear_mic_coverage_t;

typedef struct {
    uint8_t index;
    uint32_t valid_window_count;
    uint32_t invalid_window_count;
    uint32_t valid_sample_count;
    uint32_t clipped_window_count;
    bool has_levels;
    float rms_dbfs;
    float peak_dbfs;
} ear_mic_level_channel_t;

typedef struct {
    ear_mic_coverage_t coverage;
    uint32_t window_count;
    /** True only for partial coverage that still has coherent windows. */
    bool has_span;
    int64_t first_window_end_mono_us;
    int64_t last_window_end_mono_us;
    uint8_t microphone_count;
    ear_mic_level_channel_t microphones[EAR_MIC_LEVELS_MAX];
} ear_mic_levels_interval_t;

typedef struct {
    uint8_t valid;
    uint8_t clipped;
    uint32_t sample_count;
    float rms_dbfs;
    float peak_dbfs;
} ear_mic_levels_input_ch_t;

typedef struct {
    uint32_t window_seq;
    int64_t window_end_mono_us;
    uint8_t live_count;
    /** 1 when every live channel comes from one software measure window. */
    uint8_t coherent;
    ear_mic_levels_input_ch_t ch[EAR_MIC_LEVELS_MAX];
} ear_mic_levels_input_t;

typedef struct {
    uint32_t window_seq;
    int64_t window_end_mono_us;
    uint8_t live_count;
    uint8_t coherent;
    uint8_t valid[EAR_MIC_LEVELS_MAX];
    uint8_t clipped[EAR_MIC_LEVELS_MAX];
    uint32_t sample_count[EAR_MIC_LEVELS_MAX];
    float power[EAR_MIC_LEVELS_MAX];
    float peak_dbfs[EAR_MIC_LEVELS_MAX];
} ear_mic_levels_slot_t;

typedef struct {
    ear_mic_levels_slot_t *slots;
    uint32_t cap;
    uint32_t head;
    uint32_t count;
} ear_mic_levels_history_t;

const char *ear_mic_levels_coverage_name(ear_mic_coverage_t coverage);

void ear_mic_levels_history_init(
    ear_mic_levels_history_t *hist,
    ear_mic_levels_slot_t *slots,
    uint32_t cap
);

void ear_mic_levels_history_push(
    ear_mic_levels_history_t *hist,
    const ear_mic_levels_input_t *in
);

/**
 * Read-only scan. live_now is the current acquisition count, used only when
 * the interval contains no window that already recorded a live count.
 * 0 means the count cannot be established: microphone_count is 0 and the
 * caller omits acoustic.channels. 1..EAR_MIC_LEVELS_MAX is a known count.
 * Does not modify hist.
 */
void ear_mic_levels_history_finalize(
    const ear_mic_levels_history_t *hist,
    int64_t interval_start_mono_us,
    int64_t interval_end_mono_us,
    uint8_t live_now,
    ear_mic_levels_interval_t *out
);

#ifdef __cplusplus
}
#endif
