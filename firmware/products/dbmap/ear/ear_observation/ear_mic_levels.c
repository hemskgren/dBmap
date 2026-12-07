#include "ear_mic_levels.h"

#include <math.h>
#include <string.h>

const char *ear_mic_levels_coverage_name(ear_mic_coverage_t coverage)
{
    switch (coverage) {
    case EAR_MIC_COVERAGE_COMPLETE:
        return "complete";
    case EAR_MIC_COVERAGE_PARTIAL:
        return "partial";
    case EAR_MIC_COVERAGE_EMPTY:
        return "empty";
    case EAR_MIC_COVERAGE_UNAVAILABLE:
    default:
        return "unavailable";
    }
}

void ear_mic_levels_history_init(
    ear_mic_levels_history_t *hist,
    ear_mic_levels_slot_t *slots,
    uint32_t cap
)
{
    if (hist == NULL) {
        return;
    }
    hist->slots = slots;
    hist->cap = (slots != NULL) ? cap : 0u;
    hist->head = 0u;
    hist->count = 0u;
}

static uint8_t clamp_live(uint8_t live)
{
    /* Zero stays zero. It is an unknown acquisition count, not one silent mic. */
    if (live > EAR_MIC_LEVELS_MAX) {
        return EAR_MIC_LEVELS_MAX;
    }
    return live;
}

static int level_usable(float rms, float peak, uint32_t sample_count)
{
    if (sample_count == 0u || !isfinite(rms) || !isfinite(peak)) {
        return 0;
    }
    if (rms > 0.0f || peak > 0.0f) {
        return 0;
    }
    if (peak + 1.0e-3f < rms) {
        return 0;
    }
    return 1;
}

static float power_from_dbfs(float dbfs)
{
    if (dbfs < EAR_MIC_LEVELS_SILENCE_DBFS) {
        dbfs = EAR_MIC_LEVELS_SILENCE_DBFS;
    }
    if (dbfs > 0.0f) {
        dbfs = 0.0f;
    }
    return powf(10.0f, dbfs / 10.0f);
}

static float dbfs_from_power(double power)
{
    float dbfs;
    if (!(power > 0.0) || !isfinite(power)) {
        return EAR_MIC_LEVELS_SILENCE_DBFS;
    }
    dbfs = (float)(10.0 * log10(power));
    if (!isfinite(dbfs) || dbfs < EAR_MIC_LEVELS_SILENCE_DBFS) {
        return EAR_MIC_LEVELS_SILENCE_DBFS;
    }
    if (dbfs > 0.0f) {
        return 0.0f;
    }
    return dbfs;
}

void ear_mic_levels_history_push(
    ear_mic_levels_history_t *hist,
    const ear_mic_levels_input_t *in
)
{
    ear_mic_levels_slot_t *slot;
    uint8_t live;
    uint8_t ch;

    if (hist == NULL || hist->slots == NULL || hist->cap == 0u || in == NULL) {
        return;
    }
    if (in->window_seq == 0u) {
        return;
    }
    live = in->live_count;
    if (live < 1u || live > EAR_MIC_LEVELS_MAX) {
        return;
    }
    slot = &hist->slots[hist->head];
    memset(slot, 0, sizeof(*slot));
    slot->window_seq = in->window_seq;
    slot->window_end_mono_us = in->window_end_mono_us;
    slot->live_count = live;
    slot->coherent = in->coherent ? 1u : 0u;
    for (ch = 0; ch < live; ++ch) {
        const ear_mic_levels_input_ch_t *src = &in->ch[ch];
        if (src->valid && level_usable(src->rms_dbfs, src->peak_dbfs, src->sample_count)) {
            slot->valid[ch] = 1u;
            slot->clipped[ch] = src->clipped ? 1u : 0u;
            slot->sample_count[ch] = src->sample_count;
            slot->power[ch] = power_from_dbfs(src->rms_dbfs);
            slot->peak_dbfs[ch] = src->peak_dbfs;
            if (slot->peak_dbfs[ch] < EAR_MIC_LEVELS_SILENCE_DBFS) {
                slot->peak_dbfs[ch] = EAR_MIC_LEVELS_SILENCE_DBFS;
            }
        }
    }
    hist->head = (hist->head + 1u) % hist->cap;
    if (hist->count < hist->cap) {
        hist->count++;
    }
}

static const ear_mic_levels_slot_t *slot_at(
    const ear_mic_levels_history_t *hist,
    uint32_t logical
)
{
    const uint32_t start = (hist->head + hist->cap - hist->count) % hist->cap;
    return &hist->slots[(start + logical) % hist->cap];
}

static void list_silent(ear_mic_levels_interval_t *out, uint8_t live)
{
    uint8_t i;
    out->microphone_count = live;
    for (i = 0; i < live; ++i) {
        memset(&out->microphones[i], 0, sizeof(out->microphones[i]));
        out->microphones[i].index = i;
    }
}

void ear_mic_levels_history_finalize(
    const ear_mic_levels_history_t *hist,
    int64_t interval_start_mono_us,
    int64_t interval_end_mono_us,
    uint8_t live_now,
    ear_mic_levels_interval_t *out
)
{
    uint8_t live = clamp_live(live_now);
    uint32_t i;
    int have_pred = 0;
    uint32_t pred_seq = 0u;
    int have_first = 0;
    uint32_t prev_seq = 0u;
    int seq_gap = 0;
    uint32_t in_count = 0u;
    uint32_t coherent_count = 0u;
    uint32_t incoherent_count = 0u;
    int64_t oldest_end = 0;
    int64_t first_end = 0;
    int64_t last_end = 0;
    uint8_t max_live = 0u;
    uint32_t valid_n[EAR_MIC_LEVELS_MAX];
    uint32_t invalid_n[EAR_MIC_LEVELS_MAX];
    uint32_t samples[EAR_MIC_LEVELS_MAX];
    uint32_t clipped_n[EAR_MIC_LEVELS_MAX];
    double sum_ps[EAR_MIC_LEVELS_MAX];
    float peak[EAR_MIC_LEVELS_MAX];
    uint8_t ch;

    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    memset(valid_n, 0, sizeof(valid_n));
    memset(invalid_n, 0, sizeof(invalid_n));
    memset(samples, 0, sizeof(samples));
    memset(clipped_n, 0, sizeof(clipped_n));
    memset(sum_ps, 0, sizeof(sum_ps));
    for (ch = 0; ch < EAR_MIC_LEVELS_MAX; ++ch) {
        peak[ch] = EAR_MIC_LEVELS_SILENCE_DBFS;
    }

    if (interval_end_mono_us <= interval_start_mono_us) {
        out->coverage = EAR_MIC_COVERAGE_EMPTY;
        list_silent(out, live);
        return;
    }
    if (hist == NULL || hist->slots == NULL || hist->count == 0u || hist->cap == 0u) {
        out->coverage = EAR_MIC_COVERAGE_UNAVAILABLE;
        list_silent(out, live);
        return;
    }

    oldest_end = slot_at(hist, 0u)->window_end_mono_us;
    for (i = 0; i < hist->count; ++i) {
        const ear_mic_levels_slot_t *slot = slot_at(hist, i);
        if (slot->window_end_mono_us <= interval_start_mono_us) {
            have_pred = 1;
            pred_seq = slot->window_seq;
            continue;
        }
        if (slot->window_end_mono_us > interval_end_mono_us) {
            continue;
        }
        if (!have_first) {
            have_first = 1;
            if (have_pred && slot->window_seq != pred_seq + 1u) {
                seq_gap = 1;
            }
        } else if (slot->window_seq != prev_seq + 1u) {
            seq_gap = 1;
        }
        prev_seq = slot->window_seq;
        in_count++;
        if (slot->live_count > max_live) {
            max_live = slot->live_count;
        }
        if (!slot->coherent) {
            incoherent_count++;
            continue;
        }
        if (coherent_count == 0u) {
            first_end = slot->window_end_mono_us;
            last_end = slot->window_end_mono_us;
        } else {
            if (slot->window_end_mono_us < first_end) {
                first_end = slot->window_end_mono_us;
            }
            if (slot->window_end_mono_us > last_end) {
                last_end = slot->window_end_mono_us;
            }
        }
        coherent_count++;
        for (ch = 0; ch < EAR_MIC_LEVELS_MAX; ++ch) {
            if (ch >= slot->live_count) {
                continue;
            }
            if (!slot->valid[ch]) {
                invalid_n[ch]++;
                continue;
            }
            valid_n[ch]++;
            samples[ch] += slot->sample_count[ch];
            sum_ps[ch] += (double)slot->power[ch] * (double)slot->sample_count[ch];
            if (slot->clipped[ch]) {
                clipped_n[ch]++;
            }
            if (valid_n[ch] == 1u || slot->peak_dbfs[ch] > peak[ch]) {
                peak[ch] = slot->peak_dbfs[ch];
            }
        }
    }

    if (in_count == 0u) {
        /*
         * Nothing retained ends inside the interval. That proves empty when
         * the ring still holds a window at or before the start, or when the
         * ring has never evicted (history itself starts after the interval).
         * A full ring whose oldest window is already past the interval may
         * have evicted the windows that belonged there.
         */
        const int eviction_possible = hist->count == hist->cap;
        out->coverage = (!eviction_possible || oldest_end <= interval_start_mono_us)
            ? EAR_MIC_COVERAGE_EMPTY
            : EAR_MIC_COVERAGE_UNAVAILABLE;
        list_silent(out, live);
        return;
    }

    /*
     * A short ring has not evicted. A full ring can prove the interval head
     * only when a retained predecessor ends at or before the start.
     */
    {
        const int eviction_possible = hist->count == hist->cap;
        const int head_proven = !eviction_possible
            || (have_pred && oldest_end <= interval_start_mono_us);
        if (coherent_count > 0u && incoherent_count == 0u && !seq_gap && head_proven) {
            out->coverage = EAR_MIC_COVERAGE_COMPLETE;
        } else {
            out->coverage = EAR_MIC_COVERAGE_PARTIAL;
        }
    }
    out->window_count = coherent_count;
    if (out->coverage == EAR_MIC_COVERAGE_PARTIAL && coherent_count > 0u) {
        out->has_span = true;
        out->first_window_end_mono_us = first_end;
        out->last_window_end_mono_us = last_end;
    }

    if (max_live < 1u) {
        max_live = live;
    }
    if (max_live > EAR_MIC_LEVELS_MAX) {
        max_live = EAR_MIC_LEVELS_MAX;
    }
    out->microphone_count = max_live;
    for (ch = 0; ch < max_live; ++ch) {
        ear_mic_level_channel_t *dst = &out->microphones[ch];
        dst->index = ch;
        dst->valid_window_count = valid_n[ch];
        dst->invalid_window_count = invalid_n[ch];
        dst->valid_sample_count = samples[ch];
        dst->clipped_window_count = clipped_n[ch];
        if (valid_n[ch] > 0u && samples[ch] > 0u) {
            dst->has_levels = true;
            dst->rms_dbfs = dbfs_from_power(sum_ps[ch] / (double)samples[ch]);
            dst->peak_dbfs = peak[ch];
            if (dst->peak_dbfs < dst->rms_dbfs) {
                dst->peak_dbfs = dst->rms_dbfs;
            }
        }
    }
}
