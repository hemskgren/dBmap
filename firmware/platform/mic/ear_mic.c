#include "sp_mic.h"

#include <math.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#include "cJSON.h"
#include "sp_audio_metrics.h"
#include "sp_background_rms.h"
#include "sp_mic_capture_diag.h"
#include "sp_mic_diagnostics.h"
#include "sp_mic_channel_api.h"
#include "sp_diag.h"
#include "sp_health.h"
#include "sp_i2s_stereo.h"
#include "sp_mic_count.h"
#include "sp_mic_error_report.h"
#include "sp_mic_pcm.h"
#include "sp_mic_window_job.h"
#include "sp_mic_window_job_slot.h"
#include "sp_mic_frame_cursor.h"
#include "sp_mic_test_sequence.h"
#include "esp_attr.h"
#include "driver/i2s_std.h"
#include "esp_check.h"
#include "esp_idf_version.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mic_model.h"
#include "sdkconfig.h"

#if CONFIG_DBMAP_EAR_AE_DIAG
#include "sp_mic_bank_diag.h"
#endif

static const char *TAG = "sp_mic";

#define EAR_MIC_READ_FRAMES 256
#define EAR_MIC_TASK_STACK 6144
/* Per-DIN scratch: stereo needs 2 words per sample period (max on one DIN). */
#define EAR_MIC_SLOT_WORDS_PER_DIN (EAR_MIC_READ_FRAMES * 2)
#define EAR_MIC_DIN_COUNT_MAX 2
#define EAR_MIC_PROGRESS_TIMEOUT_US 250000LL
#define EAR_MIC_READ_TIMEOUT_MS 50u

_Static_assert(EAR_MIC_SLOT_WORDS_PER_DIN * sizeof(uint32_t) <= UINT16_MAX,
               "I2S scratch must fit the frame cursor");
static sp_mic_frame_cursor_t s_frame_cursor[EAR_MIC_DIN_COUNT_MAX];
static uint32_t s_target_frames;
static uint64_t s_next_group_frame;

#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
static sp_mic_test_sequence_t s_driver_sequence[SP_MIC_COUNT_MAX];
static sp_mic_test_sequence_t s_pcm_sequence[SP_MIC_COUNT_MAX];
static int64_t s_test_log_us;

static uint32_t test_attempt(void);
#endif

#if CONFIG_SP_MIC_CAPTURE_DIAG
typedef struct {
    sp_mic_time_diag_t read_time;
    sp_mic_time_diag_t service_interval;
    int64_t previous_read_start;
    uint64_t read_us_total;
    uint64_t reported_bytes;
    uint64_t complete_frames;
    uint32_t evictions;
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
    uint32_t occupancy_peak_pct;
    uint32_t occupancy_last_pct;
    uint64_t occupancy_samples;
    uint64_t occupancy_unavailable;
#endif
} ear_i2s_read_diag_t;

static DRAM_ATTR ear_i2s_read_diag_t s_i2s_diag[EAR_MIC_DIN_COUNT_MAX];
static DRAM_ATTR portMUX_TYPE s_i2s_diag_lock = portMUX_INITIALIZER_UNLOCKED;
static sp_mic_time_diag_t s_attempt_interval;
static sp_mic_time_diag_t s_inter_attempt_delay;
static int64_t s_previous_attempt_start;
static int64_t s_previous_delay_start;

static bool IRAM_ATTR capture_queue_eviction(
    i2s_chan_handle_t channel, i2s_event_data_t *event, void *context
)
{
    (void)channel;
    (void)event;
    ear_i2s_read_diag_t *diag = context;
    portENTER_CRITICAL_ISR(&s_i2s_diag_lock);
    if (diag->evictions != UINT32_MAX) {
        ++diag->evictions;
    }
    portEXIT_CRITICAL_ISR(&s_i2s_diag_lock);
    return false;
}

#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
static void sample_rx_occupancy(uint8_t din);
#endif

static sp_mic_time_diag_t s_collection_time;
static sp_mic_time_diag_t s_window_cadence;
static int64_t s_previous_collection_end;
static sp_mic_din_diag_t s_din_totals[EAR_MIC_DIN_COUNT_MAX];
static uint64_t s_short_attempts;
static uint64_t s_empty_attempts;
static uint64_t s_stalled_attempts;
static uint64_t s_deadline_attempts;
static uint64_t s_software_missing_frames;
static uint64_t s_carried_frames;
static uint64_t s_discarded_frames[EAR_MIC_DIN_COUNT_MAX];
static uint64_t s_incomplete_frames[EAR_MIC_DIN_COUNT_MAX];
#endif

#if CONFIG_DBMAP_EAR_AE_DIAG
#if CONFIG_SP_MIC_PCM_RETAIN
static sp_mic_bank_generation_t s_bank_generations[2];
#endif

uint32_t sp_mic_pcm_job_bank_generation(const sp_mic_pcm_job_t *job)
{
#if CONFIG_SP_MIC_PCM_RETAIN
    return sp_mic_bank_generation(&s_bank_generations[job->bank_index]);
#else
    (void)job;
    return 0u;
#endif
}
#endif

typedef struct {
    float rms_dbfs;
    float peak_dbfs;
    uint32_t sample_count;
    uint32_t window_ms;
    /* Separate read-result counters — never merge these in telemetry. */
    uint32_t read_errors;   /* i2s_channel_read returned a hard error */
    uint32_t timeout_reads; /* ESP_ERR_TIMEOUT (queue wait expired) */
    uint32_t empty_reads;   /* ESP_OK with no whole slot frames */
    uint32_t missing_data;
    uint32_t clipped_samples;
    uint8_t counters_capped; /* 1 if any per-window counter hit the display cap */
    /* Temporary mic-presence investigation (no raw PCM published). */
    int32_t raw_min;
    int32_t raw_max;
    uint32_t zero_sample_count;
    uint32_t full_scale_sample_count;
    uint32_t unique_sample_count;
    uint32_t consecutive_identical_samples;
    uint8_t unique_capped;
    /* Per-window startup / capture diagnostics (no raw PCM). */
    uint32_t window_seq;           /* 1-based since ear_mic task start */
    uint32_t ms_since_i2s_enable;  /* wall time from i2s_channel_enable */
    uint32_t read_calls;
    uint32_t bytes_received;
    uint32_t complete_frames;      /* whole 32-bit slots included in RMS/peak */
    uint32_t partial_reads;        /* 0 < bytes_read < request size */
    /* Pre-extract 32-bit I2S slot extremes (not PCM). */
    uint32_t raw_slot_min;
    uint32_t raw_slot_max;
    uint32_t slot_zero_count;      /* slot word == 0 before >> 8 */
    uint32_t slot_msb_set_count;   /* bit31 set before >> 8 (→ negative after extract) */
    /* Presence ≠ health: samples alone do not imply a healthy mic. */
    char channel_presence[16]; /* no_samples|silent|clipping|active */
    uint8_t all_zero_window;       /* 1 if sample_count>0 and every sample == 0 */
    char transport_status[16]; /* I2S fill health: ok|degraded|error */
    char microphone_status[24]; /* unavailable|disconnected_suspected|noise_suspected|signal_present|unknown */
    char classification_reason[48];
    int64_t measured_at_us;
} ear_audio_snapshot_t;

/* Bounded unique-value table for window diagnostics (not a full histogram). */
#define EAR_UNIQUE_CAP 1024u
static int32_t s_unique_vals[SP_MIC_COUNT_MAX][EAR_UNIQUE_CAP];
static uint8_t s_unique_occ[SP_MIC_COUNT_MAX][EAR_UNIQUE_CAP];

static void unique_reset(uint8_t ch)
{
    if (ch >= SP_MIC_COUNT_MAX) {
        return;
    }
    memset(s_unique_occ[ch], 0, sizeof(s_unique_occ[ch]));
}

static void unique_add(
    uint8_t ch,
    int32_t sample,
    uint32_t *unique_count,
    uint8_t *unique_capped
)
{
    if (ch >= SP_MIC_COUNT_MAX || unique_count == NULL || unique_capped == NULL) {
        return;
    }
    if (*unique_count >= EAR_UNIQUE_CAP) {
        *unique_capped = 1;
        return;
    }
    uint32_t hash = (uint32_t)sample * 2654435761u;
    for (uint32_t probe = 0; probe < EAR_UNIQUE_CAP; ++probe) {
        uint32_t idx = (hash + probe) % EAR_UNIQUE_CAP;
        if (s_unique_occ[ch][idx] == 0) {
            s_unique_occ[ch][idx] = 1;
            s_unique_vals[ch][idx] = sample;
            (*unique_count)++;
            return;
        }
        if (s_unique_vals[ch][idx] == sample) {
            return;
        }
    }
    *unique_capped = 1;
}

/* Cap telemetry counters so a tight empty-read path cannot push JSON into huge ints.
 * Cap hit is signaled via counters_capped; status still uses sample_count / missing_data. */
#define EAR_MIC_COUNTER_CAP 10000u

static void bump_counter(uint32_t *counter, uint8_t *capped)
{
    if (*counter < EAR_MIC_COUNTER_CAP) {
        (*counter)++;
    } else if (capped != NULL) {
        *capped = 1;
    }
}

static const sp_effective_t *s_cfg;
static sp_mic_config_t s_mic_cfg;
static const sp_mic_model_desc_t *s_model;
/* I2S0 master (DIN0) + optional I2S1 slave (DIN1) sharing BCLK/WS. */
static i2s_chan_handle_t s_rx[EAR_MIC_DIN_COUNT_MAX];
static bool s_rx_ready[EAR_MIC_DIN_COUNT_MAX];
static uint8_t s_open_din_count;

static uint32_t i2s_read_timeout_ms(void)
{
    return s_open_din_count > 1u ? 20u : EAR_MIC_READ_TIMEOUT_MS;
}

/*
 * Index 0 is primary for Observation / analysis PCM / activity (product).
 * Platform measure/report paths use s_live_mic_count acquired channels.
 */
static ear_audio_snapshot_t s_latest[SP_MIC_COUNT_MAX];
static uint8_t s_configured_mic_count = SP_MIC_COUNT_DEFAULT;
static uint8_t s_live_mic_count = SP_MIC_COUNT_DEFAULT;
static char s_status_cache[16] = "unavailable";
static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;
/* Keep I2S read scratch off the task stack (was overflowing a 4 KiB stack → TG1WDT). */
static uint32_t s_slot_buf[EAR_MIC_DIN_COUNT_MAX][EAR_MIC_SLOT_WORDS_PER_DIN];
static int64_t s_i2s_enabled_us;
static uint32_t s_window_seq;
#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
static uint32_t test_attempt(void)
{
    return s_window_seq == UINT32_MAX ? UINT32_MAX : s_window_seq + 1u;
}
#endif
/* Values actually passed to i2s_new_channel (not guesses). */
static uint32_t s_dma_desc_num;
static uint32_t s_dma_frame_num;
static uint32_t s_slot_words_per_frame = 1; /* DIN0 words/frame (compat field) */
static uint32_t s_slot_words_per_din[EAR_MIC_DIN_COUNT_MAX];
static uint32_t s_request_bytes; /* DIN0 request bytes (compat field) */
static uint32_t s_request_bytes_din[EAR_MIC_DIN_COUNT_MAX];
static uint32_t s_incomplete_stereo_frames_window;
static uint32_t s_measure_window_us_last;
static char s_slot_mode_name[24] = "mono_left";
#if CONFIG_SP_MIC_CAPTURE_DIAG
static int64_t s_capture_diag_last_us;
#endif

#if CONFIG_SP_MIC_BACKGROUND
/* Capacity covers configured window at configured analysis period (+margin). */
#define EAR_BG_RMS_CAP                                                                 \
    (((uint32_t)CONFIG_SP_MIC_BACKGROUND_WINDOW_MS                               \
      / (uint32_t)CONFIG_SP_MIC_WINDOW_MS)                                       \
     + 8u)
/* Independent ring per possible mic index (no shared state across channels). */
static sp_bg_rms_sample_t s_bg_entries[SP_MIC_COUNT_MAX][EAR_BG_RMS_CAP];
static sp_bg_rms_hist_t s_bg_hist[SP_MIC_COUNT_MAX];
#endif

#if CONFIG_SP_MIC_PCM_RETAIN
/* Double-buffered SPIRAM PCM for every live mic (1..SP_MIC_COUNT_MAX). */
static int32_t *s_pcm[SP_MIC_COUNT_MAX][2];
static uint8_t s_pcm_retained_channels; /* equals live count at start */
static uint32_t s_pcm_cap;
static int s_pcm_fill_idx;
static bool s_pcm_ready;
static sp_mic_pcm_ready_hook_t s_pcm_ready_hook;
static uint32_t s_pcm_free_heap_after_init;
static uint32_t s_pcm_free_spiram_after_init;

static void pcm_store_sample(uint8_t mic_index, int32_t sample, uint32_t pcm_count)
{
    if (s_pcm_fill_idx < 0 || mic_index >= s_pcm_retained_channels) {
        return;
    }
    if (s_pcm[mic_index][s_pcm_fill_idx] == NULL) {
        return;
    }
    if (pcm_count == 0u || pcm_count > s_pcm_cap || (pcm_count - 1u) >= s_pcm_cap) {
        return;
    }
    s_pcm[mic_index][s_pcm_fill_idx][pcm_count - 1u] = sample;
#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
    sp_mic_test_check(&s_pcm_sequence[mic_index], mic_index,
                      (uint32_t)s_pcm[mic_index][s_pcm_fill_idx][pcm_count - 1u],
                      test_attempt());
    if (mic_index != 0u) {
        sp_mic_test_align(&s_pcm_sequence[mic_index],
                          (uint32_t)s_pcm[0][s_pcm_fill_idx][pcm_count - 1u],
                          (uint32_t)sample, test_attempt());
    }
#endif
}
#endif

static int gpio_or_unused(int gpio)
{
    return gpio < 0 ? I2S_GPIO_UNUSED : gpio;
}

const char *sp_mic_model_id(void)
{
    if (s_model != NULL) {
        return s_model->id;
    }
    const sp_mic_model_desc_t *selected = sp_mic_model_selected();
    return selected != NULL ? selected->id : "unknown";
}

const char *sp_mic_subsystem_status(void)
{
    portENTER_CRITICAL(&s_lock);
    strncpy(
        s_status_cache,
        s_latest[0].transport_status[0] ? s_latest[0].transport_status : "unavailable",
        sizeof(s_status_cache) - 1
    );
    s_status_cache[sizeof(s_status_cache) - 1] = '\0';
    portEXIT_CRITICAL(&s_lock);
    return s_status_cache;
}

static void snapshot_to_view(const ear_audio_snapshot_t *snap, sp_mic_window_view_t *view)
{
    memset(view, 0, sizeof(*view));
    if (snap == NULL) {
        return;
    }
    view->rms_dbfs = snap->rms_dbfs;
    view->peak_dbfs = snap->peak_dbfs;
    view->sample_count = snap->sample_count;
    view->window_ms = snap->window_ms;
    view->window_seq = snap->window_seq;
    view->ms_since_i2s_enable = snap->ms_since_i2s_enable;
    view->measured_at_us = snap->measured_at_us;
    view->zero_sample_count = snap->zero_sample_count;
    view->all_zero_window = snap->all_zero_window;
    view->clipped_samples = snap->clipped_samples;
    view->read_errors = snap->read_errors;
    view->timeout_reads = snap->timeout_reads;
    view->empty_reads = snap->empty_reads;
    view->missing_data = snap->missing_data;
    view->counters_capped = snap->counters_capped;
    view->raw_min = snap->raw_min;
    view->raw_max = snap->raw_max;
    view->full_scale_sample_count = snap->full_scale_sample_count;
    view->unique_sample_count = snap->unique_sample_count;
    view->consecutive_identical_samples = snap->consecutive_identical_samples;
    view->unique_capped = snap->unique_capped;
    view->read_calls = snap->read_calls;
    view->bytes_received = snap->bytes_received;
    view->complete_frames = snap->complete_frames;
    view->partial_reads = snap->partial_reads;
    view->raw_slot_min = snap->raw_slot_min;
    view->raw_slot_max = snap->raw_slot_max;
    view->slot_zero_count = snap->slot_zero_count;
    view->slot_msb_set_count = snap->slot_msb_set_count;
    strncpy(view->channel_presence, snap->channel_presence, sizeof(view->channel_presence) - 1);
    strncpy(view->transport_status, snap->transport_status, sizeof(view->transport_status) - 1);
    strncpy(view->microphone_status, snap->microphone_status, sizeof(view->microphone_status) - 1);
    strncpy(
        view->classification_reason,
        snap->classification_reason,
        sizeof(view->classification_reason) - 1
    );
}

esp_err_t sp_mic_get_levels(sp_mic_levels_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    sp_mic_window_view_t view;
    portENTER_CRITICAL(&s_lock);
    /* Primary path remains mic 0 (left) for Observation / activity compatibility. */
    snapshot_to_view(&s_latest[0], &view);
    portEXIT_CRITICAL(&s_lock);

    sp_mic_primary_levels_t primary;
    if (sp_mic_fill_primary_levels(&view, &primary) != SP_MIC_API_OK) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(out, 0, sizeof(*out));
    out->valid = primary.valid;
    out->rms_dbfs = primary.rms_dbfs;
    out->peak_dbfs = primary.peak_dbfs;
    out->window_ms = primary.window_ms;
    out->measured_at_us = primary.measured_at_us;
    out->window_seq = primary.window_seq;
    out->ms_since_i2s_enable = primary.ms_since_i2s_enable;
    strncpy(out->transport_status, primary.transport_status, sizeof(out->transport_status) - 1);
    strncpy(out->microphone_status, primary.microphone_status, sizeof(out->microphone_status) - 1);
    return ESP_OK;
}

esp_err_t sp_mic_get_channel(uint8_t index, sp_mic_channel_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }

    sp_mic_window_view_t view;
    uint8_t live;
    uint32_t rate_hz;
    portENTER_CRITICAL(&s_lock);
    live = s_live_mic_count;
    rate_hz = (uint32_t)s_mic_cfg.sample_rate_hz;
    if (live < 1u || live > SP_MIC_COUNT_MAX) {
        live = 1u;
    }
    if (index >= live) {
        portEXIT_CRITICAL(&s_lock);
        return ESP_ERR_INVALID_ARG;
    }
    snapshot_to_view(&s_latest[index], &view);
    portEXIT_CRITICAL(&s_lock);

    if (sp_mic_fill_channel(index, live, &view, rate_hz, out) != SP_MIC_API_OK) {
        return ESP_ERR_INVALID_ARG;
    }
    return ESP_OK;
}

esp_err_t sp_mic_get_stream(sp_mic_stream_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }

    sp_mic_window_view_t views[SP_MIC_COUNT_MAX];
    uint8_t live;
    uint8_t configured;
    uint32_t incomplete;
    char slot_mode[sizeof(s_slot_mode_name)];
    portENTER_CRITICAL(&s_lock);
    live = s_live_mic_count;
    if (live < 1u || live > SP_MIC_COUNT_MAX) {
        live = 1u;
    }
    configured = s_configured_mic_count;
    incomplete = s_incomplete_stereo_frames_window;
    strncpy(slot_mode, s_slot_mode_name, sizeof(slot_mode) - 1);
    slot_mode[sizeof(slot_mode) - 1] = '\0';
    for (uint8_t i = 0; i < live; ++i) {
        snapshot_to_view(&s_latest[i], &views[i]);
    }
    portEXIT_CRITICAL(&s_lock);

    if (!sp_mic_count_supported(configured)) {
        configured = SP_MIC_COUNT_DEFAULT;
    }
    if (sp_mic_fill_stream(
            live,
            configured,
            views,
            slot_mode,
            incomplete,
            out
        )
        != SP_MIC_API_OK) {
        return ESP_ERR_INVALID_ARG;
    }
    return ESP_OK;
}

void sp_mic_set_pcm_ready_hook(sp_mic_pcm_ready_hook_t hook)
{
#if CONFIG_SP_MIC_PCM_RETAIN
    s_pcm_ready_hook = hook;
#else
    (void)hook;
#endif
}

bool sp_mic_pcm_ready(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return false;
#else
    return s_pcm_ready;
#endif
}

bool sp_mic_take_pcm_job(sp_mic_pcm_job_t *out)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    (void)out;
    return false;
#else
    if (!s_pcm_ready) {
        return false;
    }

    sp_mic_window_slot_pending_t job;
    portENTER_CRITICAL(&s_lock);
    const bool had = sp_mic_window_slot_take(&job, out == NULL);
    portEXIT_CRITICAL(&s_lock);
    if (!had) {
        return false;
    }
    const bool projected = out == NULL || sp_mic_window_slot_project_pcm(&job, s_pcm, out);
    portENTER_CRITICAL(&s_lock);
    sp_mic_window_slot_note_projection(out == NULL ? 0u : job.lease_token, true, projected);
    portEXIT_CRITICAL(&s_lock);
    return projected;
#endif
}

#if CONFIG_DBMAP_EAR_AE_DIAG
void sp_mic_note_legacy_generation_mismatch(void)
{
#if CONFIG_SP_MIC_PCM_RETAIN
    portENTER_CRITICAL(&s_lock);
    sp_mic_window_slot_note_legacy_generation_mismatch();
    portEXIT_CRITICAL(&s_lock);
#endif
}
#endif

bool sp_mic_release_pcm_job(uint64_t token)
{
#if CONFIG_SP_MIC_PCM_RETAIN
    portENTER_CRITICAL(&s_lock);
    const bool released = sp_mic_window_slot_release(token);
    portEXIT_CRITICAL(&s_lock);
    return released;
#else
    (void)token;
    return false;
#endif
}

bool sp_mic_take_window_job(sp_mic_window_job_t *out)
{
    return sp_mic_take_window_job_result(out) == SP_MIC_WINDOW_PROJECTED;
}

void sp_mic_get_window_diag(sp_mic_window_diag_t *out)
{
#if CONFIG_SP_MIC_PCM_RETAIN
    portENTER_CRITICAL(&s_lock);
    sp_mic_window_slot_get_diag(out);
    portEXIT_CRITICAL(&s_lock);
#else
    *out = (sp_mic_window_diag_t){0};
#endif
}

sp_mic_window_take_result_t sp_mic_take_window_job_result(sp_mic_window_job_t *out)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    (void)out;
    return SP_MIC_WINDOW_EMPTY;
#else
    if (!s_pcm_ready) {
        return SP_MIC_WINDOW_EMPTY;
    }

    sp_mic_window_slot_pending_t job;
    uint32_t rate_hz;
    portENTER_CRITICAL(&s_lock);
    rate_hz = (uint32_t)s_mic_cfg.sample_rate_hz;
    const bool had = sp_mic_window_slot_take(&job, out == NULL);
    portEXIT_CRITICAL(&s_lock);
    if (!had) {
        return SP_MIC_WINDOW_EMPTY;
    }
    /* Project outside the lock. The lease keeps the whole group stable. */
    const bool projected = out == NULL || sp_mic_window_slot_project_window(&job, s_pcm, rate_hz, out);
    if (!projected) {
        portENTER_CRITICAL(&s_lock);
        sp_mic_window_slot_note_projection(job.lease_token, false, false);
        portEXIT_CRITICAL(&s_lock);
    }
    return projected ? SP_MIC_WINDOW_PROJECTED : SP_MIC_WINDOW_PROJECTION_FAILED;
#endif
}

uint32_t sp_mic_pcm_cap_samples(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    return s_pcm_cap;
#endif
}

uint32_t sp_mic_pcm_bytes_total(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    if (!s_pcm_ready || s_pcm_retained_channels == 0u) {
        return 0;
    }
    return s_pcm_cap * (uint32_t)sizeof(int32_t) * 2u
        * (uint32_t)s_pcm_retained_channels;
#endif
}

uint8_t sp_mic_pcm_retained_channels(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    return s_pcm_ready ? s_pcm_retained_channels : 0u;
#endif
}

uint32_t sp_mic_pcm_pending_overwrite(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    uint32_t v;
    portENTER_CRITICAL(&s_lock);
    v = sp_mic_window_slot_overwrite_count();
    portEXIT_CRITICAL(&s_lock);
    return v;
#endif
}

uint32_t sp_mic_pcm_free_heap_after_init(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    return s_pcm_free_heap_after_init;
#endif
}

uint32_t sp_mic_pcm_free_spiram_after_init(void)
{
#if !CONFIG_SP_MIC_PCM_RETAIN
    return 0;
#else
    return s_pcm_free_spiram_after_init;
#endif
}

static void set_status(ear_audio_snapshot_t *snap, uint32_t expected_samples)
{
    /* Transport uses a combined non-data hint; telemetry keeps counters separate. */
    const uint32_t non_data_reads = snap->timeout_reads + snap->empty_reads;
    const char *transport = sp_audio_window_status(
        snap->sample_count,
        expected_samples,
        snap->read_errors,
        non_data_reads,
        snap->missing_data
    );
    strncpy(snap->transport_status, transport, sizeof(snap->transport_status) - 1);
    snap->transport_status[sizeof(snap->transport_status) - 1] = '\0';

    sp_audio_mic_class_input_t mic_in = {
        .transport_status = snap->transport_status,
        .sample_count = snap->sample_count,
        .rms_dbfs = snap->rms_dbfs,
        .peak_dbfs = snap->peak_dbfs,
        .diag = {
            .raw_min = snap->raw_min,
            .raw_max = snap->raw_max,
            .zero_sample_count = snap->zero_sample_count,
            .full_scale_sample_count = snap->full_scale_sample_count,
            .unique_sample_count = snap->unique_sample_count,
            .consecutive_identical_samples = snap->consecutive_identical_samples,
            .unique_capped = snap->unique_capped,
        },
    };
    const char *mic = sp_audio_classify_microphone(
        &mic_in,
        snap->classification_reason,
        sizeof(snap->classification_reason)
    );
    strncpy(snap->microphone_status, mic, sizeof(snap->microphone_status) - 1);
    snap->microphone_status[sizeof(snap->microphone_status) - 1] = '\0';
}

/**
 * Per-mic error / transport counters — diagnostics only.
 * Collection/increment logic is unchanged; hello (include_diag=false) omits them.
 * Zero emit is gated by CONFIG_SP_MIC_SHOW_ZERO_ERROR_COUNTERS
 * (show_zero_error_counters; default false).
 */
static void enrich_mic_error_counters_diag(cJSON *mic, const ear_audio_snapshot_t *snap)
{
    if (mic == NULL || snap == NULL) {
        return;
    }
    if (sp_mic_error_counter_should_emit(snap->read_errors)) {
        cJSON_AddNumberToObject(mic, "read_errors", snap->read_errors);
    }
    if (sp_mic_error_counter_should_emit(snap->timeout_reads)) {
        cJSON_AddNumberToObject(mic, "timeout_reads", snap->timeout_reads);
    }
    if (sp_mic_error_counter_should_emit(snap->empty_reads)) {
        cJSON_AddNumberToObject(mic, "empty_reads", snap->empty_reads);
    }
    if (sp_mic_error_counter_should_emit(snap->missing_data)) {
        cJSON_AddNumberToObject(mic, "missing_data", snap->missing_data);
    }
    if (sp_mic_error_counter_should_emit(snap->clipped_samples)) {
        cJSON_AddNumberToObject(mic, "clipped_samples", snap->clipped_samples);
    }
    if (sp_mic_error_counter_should_emit(snap->partial_reads)) {
        cJSON_AddNumberToObject(mic, "partial_reads", snap->partial_reads);
    }
    /* Bool flag: emit only when capped, unless show-zeros forces presence. */
    if (snap->counters_capped != 0
        || sp_mic_show_zero_error_counters()) {
        cJSON_AddBoolToObject(mic, "counters_capped", snap->counters_capped != 0);
    }
}

/**
 * Attach Platform mic fields onto hello/health/keepalive (same path as wifi_rssi_dbm).
 * Reports every acquired live channel. Independent background per index when enabled.
 * Observation / activity still consume mic 0 via sp_mic_get_levels (product).
 *
 * Error counters are attached only when include_diag (health/keepalive).
 * Zero-valued counters follow show_zero_error_counters (firmware Kconfig).
 */
static void enrich_mic_object(
    cJSON *mic,
    const ear_audio_snapshot_t *snap,
    uint8_t index,
    bool include_diag
)
{
    if (mic == NULL || snap == NULL || s_model == NULL) {
        return;
    }
    const char *transport =
        snap->transport_status[0] ? snap->transport_status : "unavailable";
    const char *mic_status =
        snap->microphone_status[0] ? snap->microphone_status : "unavailable";
    const char *presence =
        snap->channel_presence[0] ? snap->channel_presence : "no_samples";

    cJSON_AddNumberToObject(mic, "index", (double)index);
    cJSON_AddStringToObject(mic, "model", s_model->id);
    cJSON_AddNumberToObject(mic, "channels", 1);
    cJSON_AddStringToObject(mic, "slot", (index & 1u) == 0u ? "left" : "right");
    cJSON_AddNumberToObject(mic, "din", (double)(index / 2u));
    cJSON_AddNumberToObject(mic, "rms_dbfs", snap->rms_dbfs);
    cJSON_AddNumberToObject(mic, "peak_dbfs", snap->peak_dbfs);
    cJSON_AddNumberToObject(mic, "sample_count", snap->sample_count);
    cJSON_AddNumberToObject(
        mic,
        "expected_sample_count",
        sp_audio_expected_samples((uint32_t)s_mic_cfg.sample_rate_hz, snap->window_ms)
    );
    cJSON_AddNumberToObject(mic, "window_ms", snap->window_ms);
    if (include_diag) {
        enrich_mic_error_counters_diag(mic, snap);
    }
    cJSON_AddBoolToObject(mic, "all_zero_window", snap->all_zero_window != 0);
    cJSON_AddStringToObject(mic, "channel_presence", presence);
    cJSON_AddNumberToObject(mic, "raw_min", snap->raw_min);
    cJSON_AddNumberToObject(mic, "raw_max", snap->raw_max);
    cJSON_AddNumberToObject(mic, "zero_sample_count", snap->zero_sample_count);
    cJSON_AddNumberToObject(mic, "full_scale_sample_count", snap->full_scale_sample_count);
    cJSON_AddNumberToObject(mic, "unique_sample_count", snap->unique_sample_count);
    cJSON_AddNumberToObject(mic, "consecutive_identical_samples", snap->consecutive_identical_samples);
    cJSON_AddBoolToObject(mic, "unique_capped", snap->unique_capped != 0);
    cJSON_AddNumberToObject(mic, "window_seq", snap->window_seq);
    cJSON_AddNumberToObject(mic, "ms_since_i2s_enable", snap->ms_since_i2s_enable);
    cJSON_AddNumberToObject(mic, "read_calls", snap->read_calls);
    cJSON_AddNumberToObject(mic, "bytes_received", snap->bytes_received);
    cJSON_AddNumberToObject(mic, "complete_frames", snap->complete_frames);
    cJSON_AddNumberToObject(mic, "raw_slot_min", (double)snap->raw_slot_min);
    cJSON_AddNumberToObject(mic, "raw_slot_max", (double)snap->raw_slot_max);
    {
        char hex[11];
        snprintf(hex, sizeof(hex), "0x%08lx", (unsigned long)snap->raw_slot_min);
        cJSON_AddStringToObject(mic, "raw_slot_min_hex", hex);
        snprintf(hex, sizeof(hex), "0x%08lx", (unsigned long)snap->raw_slot_max);
        cJSON_AddStringToObject(mic, "raw_slot_max_hex", hex);
    }
    cJSON_AddNumberToObject(mic, "slot_zero_count", snap->slot_zero_count);
    cJSON_AddNumberToObject(mic, "slot_msb_set_count", snap->slot_msb_set_count);
    cJSON_AddStringToObject(mic, "status", transport);
    cJSON_AddStringToObject(mic, "microphone_status", mic_status);
    if (snap->classification_reason[0] != '\0') {
        cJSON_AddStringToObject(mic, "classification_reason", snap->classification_reason);
    }
    if (snap->measured_at_us > 0) {
        cJSON_AddNumberToObject(
            mic,
            "measured_at_uptime_s",
            (double)(snap->measured_at_us / 1000000LL)
        );
    }
}

static void enrich_health(cJSON *state, const sp_effective_t *cfg, bool include_diag)
{
    if (state == NULL || cfg == NULL || s_model == NULL) {
        return;
    }

    ear_audio_snapshot_t snaps[SP_MIC_COUNT_MAX];
    uint8_t live_count;
    uint32_t incomplete_stereo;
    portENTER_CRITICAL(&s_lock);
    live_count = s_live_mic_count;
    incomplete_stereo = s_incomplete_stereo_frames_window;
    for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
        snaps[i] = s_latest[i];
    }
    portEXIT_CRITICAL(&s_lock);
    if (live_count < 1u || live_count > SP_MIC_COUNT_MAX) {
        live_count = 1u;
    }

    cJSON *capabilities = cJSON_CreateObject();
    cJSON_AddStringToObject(capabilities, "role", "ear");
    cJSON_AddStringToObject(capabilities, "hardware_profile", cfg->identity.hardware_revision);

    cJSON *cap_mics = cJSON_CreateArray();
    for (uint8_t i = 0; i < live_count; ++i) {
        cJSON *cap_mic = cJSON_CreateObject();
        cJSON_AddNumberToObject(cap_mic, "index", (double)i);
        cJSON_AddStringToObject(cap_mic, "model", s_model->id);
        cJSON_AddStringToObject(cap_mic, "slot", (i & 1u) == 0u ? "left" : "right");
        cJSON_AddNumberToObject(cap_mic, "din", (double)(i / 2u));
        cJSON_AddItemToArray(cap_mics, cap_mic);
    }
    cJSON_AddItemToObject(capabilities, "microphones", cap_mics);
    cJSON_AddItemToObject(state, "capabilities", capabilities);

    const char *transport =
        snaps[0].transport_status[0] ? snaps[0].transport_status : "unavailable";
    const char *mic_status =
        snaps[0].microphone_status[0] ? snaps[0].microphone_status : "unavailable";

    cJSON *audio = cJSON_CreateObject();
    cJSON_AddStringToObject(audio, "units", "dBFS");
    /* subsystem_status kept as transport alias for older Hub/UI consumers. */
    cJSON_AddStringToObject(audio, "subsystem_status", transport);
    cJSON_AddStringToObject(audio, "audio_transport_status", transport);
    cJSON_AddStringToObject(audio, "microphone_status", mic_status);
    cJSON_AddNumberToObject(audio, "sample_rate_hz", s_mic_cfg.sample_rate_hz);
    cJSON_AddStringToObject(audio, "sample_format", "int32_from_i2s32_left_justified_24");
    cJSON_AddStringToObject(audio, "slot_mode", s_slot_mode_name);
    cJSON_AddNumberToObject(audio, "slot_words_per_frame", (double)s_slot_words_per_frame);

    uint8_t configured = cfg->microphone_count;
    if (!sp_mic_count_supported(configured)) {
        configured = SP_MIC_COUNT_DEFAULT;
    }
    cJSON_AddNumberToObject(audio, "configured_microphone_count", (double)configured);
    cJSON_AddNumberToObject(audio, "live_microphone_count", (double)live_count);
    cJSON_AddNumberToObject(audio, "acquisition_max", (double)SP_MIC_ACQUIRE_MAX);
    cJSON_AddBoolToObject(audio, "acquisition_limited", configured > live_count);

    /* Available = delivered samples this window. Not the same as healthy. */
    uint8_t available = 0;
    for (uint8_t i = 0; i < live_count; ++i) {
        if (snaps[i].measured_at_us > 0
            && snaps[i].missing_data == 0
            && snaps[i].sample_count > 0) {
            available++;
        }
    }
    cJSON_AddNumberToObject(audio, "available_microphone_count", (double)available);
    cJSON_AddStringToObject(
        audio,
        "microphone_count_status",
        sp_mic_count_status_str(cfg->microphone_count_status)
    );
    cJSON_AddNumberToObject(audio, "incomplete_stereo_frames", (double)incomplete_stereo);
    /* DMA values actually configured at i2s_new_channel (measured config, not estimate). */
    cJSON_AddNumberToObject(audio, "dma_desc_num", (double)s_dma_desc_num);
    cJSON_AddNumberToObject(audio, "dma_frame_num", (double)s_dma_frame_num);
    cJSON_AddNumberToObject(audio, "slot_buf_bytes", (double)sizeof(s_slot_buf));
    cJSON_AddNumberToObject(audio, "i2s_request_bytes", (double)s_request_bytes);
    /* dma_buffer_bytes = dma_frame_num * slot_words * 4 — IDF formula from configured values. */
    const uint32_t dma_buf_bytes =
        s_dma_frame_num * s_slot_words_per_frame * (uint32_t)sizeof(uint32_t);
    cJSON_AddNumberToObject(audio, "dma_buffer_bytes_formula", (double)dma_buf_bytes);
    cJSON_AddNumberToObject(audio, "measure_window_us", (double)s_measure_window_us_last);

    cJSON *mics = cJSON_CreateArray();
    for (uint8_t i = 0; i < live_count; ++i) {
        cJSON *mic = cJSON_CreateObject();
        enrich_mic_object(mic, &snaps[i], i, include_diag);
#if CONFIG_SP_MIC_BACKGROUND
        /* Omit background unless this mic is currently signal_present (no stale
         * profile on disconnected / noise / unknown DIN). */
        if (sp_bg_rms_status_allows_profile(snaps[i].microphone_status)) {
            sp_bg_rms_profile_t bg;
            portENTER_CRITICAL(&s_lock);
            sp_bg_rms_profile(&s_bg_hist[i], esp_timer_get_time(), &bg);
            portEXIT_CRITICAL(&s_lock);
            if (bg.present) {
                cJSON *background = cJSON_CreateObject();
                if (background != NULL) {
                    cJSON_AddNumberToObject(background, "window_ms", (double)bg.window_ms);
                    cJSON_AddNumberToObject(background, "sample_count", (double)bg.sample_count);
                    cJSON_AddStringToObject(background, "status", bg.status);
                    cJSON_AddNumberToObject(background, "rms_min_dbfs", (double)bg.rms_min_dbfs);
                    cJSON_AddNumberToObject(background, "rms_max_dbfs", (double)bg.rms_max_dbfs);
                    cJSON_AddNumberToObject(background, "rms_mean_dbfs", (double)bg.rms_mean_dbfs);
                    cJSON_AddItemToObject(mic, "background", background);
                }
            }
        }
#endif
        cJSON_AddItemToArray(mics, mic);
    }
    cJSON_AddItemToObject(audio, "microphones", mics);
    cJSON_AddItemToObject(state, "audio", audio);
}

static const char *slot_mode_name_for_live(uint8_t live_count)
{
    if (live_count >= 4u) {
        return "dual_din_stereo_lr";
    }
    if (live_count == 3u) {
        return "dual_din_stereo_mono";
    }
    if (live_count >= 2u) {
        return "stereo_lr";
    }
    return "mono_left";
}

/**
 * Open one STD RX: I2S0 master drives BCLK/WS; I2S1 slave shares those clocks.
 * ESP32-S3 has SOC_I2S_NUM=2 and one DIN per STD channel → max 4 INMP441s.
 */
static esp_err_t init_one_i2s_rx(
    uint8_t din_index,
    int port,
    i2s_role_t role,
    int din_gpio,
    uint8_t channels_on_din
)
{
    if (din_index >= EAR_MIC_DIN_COUNT_MAX || din_gpio < 0 || channels_on_din < 1u) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_rx_ready[din_index]) {
        return ESP_OK;
    }

    const bool stereo = (channels_on_din >= 2u);
    const uint32_t words = sp_i2s_slot_words_per_frame(channels_on_din);
    const uint32_t req =
        (uint32_t)EAR_MIC_READ_FRAMES * words * (uint32_t)sizeof(uint32_t);
    if (req > sizeof(s_slot_buf[din_index])) {
        return ESP_ERR_INVALID_SIZE;
    }

    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(port, role);
    /* auto_clear_* applies only to TX channels in ESP-IDF 5.4.x (see i2s_new_channel). */
    chan_cfg.auto_clear = false;
    if (din_index == 0u) {
        s_dma_desc_num = chan_cfg.dma_desc_num;
        s_dma_frame_num = chan_cfg.dma_frame_num;
    }
    ESP_RETURN_ON_ERROR(
        i2s_new_channel(&chan_cfg, NULL, &s_rx[din_index]),
        TAG,
        "new rx din%u",
        (unsigned)din_index
    );

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(s_mic_cfg.sample_rate_hz),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_32BIT,
            stereo ? I2S_SLOT_MODE_STEREO : I2S_SLOT_MODE_MONO
        ),
        .gpio_cfg = {
            .mclk = gpio_or_unused(s_mic_cfg.mclk_gpio),
            .bclk = s_mic_cfg.bclk_gpio,
            .ws = s_mic_cfg.ws_gpio,
            .dout = I2S_GPIO_UNUSED,
            .din = din_gpio,
            .invert_flags = {
                .mclk_inv = false,
                .bclk_inv = false,
                .ws_inv = false,
            },
        },
    };
    /*
     * ESP32-S3 PHILIPS default sets slot_mask=BOTH even for mono; override mono to LEFT.
     * Stereo: BOTH — RX buffer order (IDF docs): WS-low then WS-high → left then right.
     * Software contract: even=left, odd=right on each DIN. Physical L/R straps unverified.
     */
    if (stereo) {
        std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_BOTH;
    } else {
        std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;
    }
    std_cfg.slot_cfg.slot_bit_width = I2S_SLOT_BIT_WIDTH_32BIT;

    ESP_RETURN_ON_ERROR(
        i2s_channel_init_std_mode(s_rx[din_index], &std_cfg),
        TAG,
        "std mode din%u",
        (unsigned)din_index
    );
#if CONFIG_SP_MIC_CAPTURE_DIAG
    const i2s_event_callbacks_t callbacks = { .on_recv_q_ovf = capture_queue_eviction };
    ESP_RETURN_ON_ERROR(
        i2s_channel_register_event_callback(s_rx[din_index], &callbacks, &s_i2s_diag[din_index]),
        TAG, "register RX eviction callback din%u", (unsigned)din_index
    );
#endif
    ESP_RETURN_ON_ERROR(
        i2s_channel_enable(s_rx[din_index]),
        TAG,
        "enable din%u",
        (unsigned)din_index
    );

    s_slot_words_per_din[din_index] = words;
    s_request_bytes_din[din_index] = req;
    s_rx_ready[din_index] = true;
    return ESP_OK;
}

#if CONFIG_SP_MIC_CAPTURE_DIAG && ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
static void sample_rx_occupancy(uint8_t din)
{
    ear_i2s_read_diag_t *diag = &s_i2s_diag[din];
    i2s_tuning_info_t info = {0};
    /* NULL requests information without modifying the clock. */
    if (i2s_channel_tune_rate(s_rx[din], NULL, &info) == ESP_OK) {
        ++diag->occupancy_samples;
        diag->occupancy_last_pct = info.water_mark;
        if (info.water_mark > diag->occupancy_peak_pct) {
            diag->occupancy_peak_pct = info.water_mark;
        }
    } else {
        ++diag->occupancy_unavailable;
    }
}
#endif

static esp_err_t init_i2s_rx(void)
{
    if (s_rx_ready[0]) {
        return ESP_OK;
    }
    if (s_mic_cfg.bclk_gpio < 0 || s_mic_cfg.ws_gpio < 0 || s_mic_cfg.din_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }

    const uint8_t ch_din0 = sp_i2s_channels_on_din(s_live_mic_count, 0);
    const uint8_t ch_din1 = sp_i2s_channels_on_din(s_live_mic_count, 1);
    if (ch_din0 < 1u) {
        return ESP_ERR_INVALID_STATE;
    }
    if (ch_din1 > 0u && s_mic_cfg.din1_gpio < 0) {
        ESP_LOGE(
            TAG,
            "live_mic_count=%u needs DIN1 but din1_gpio=%d (set Kconfig DIN1 or lower mic_count)",
            (unsigned)s_live_mic_count,
            s_mic_cfg.din1_gpio
        );
        return ESP_ERR_INVALID_ARG;
    }

    strncpy(
        s_slot_mode_name,
        slot_mode_name_for_live(s_live_mic_count),
        sizeof(s_slot_mode_name) - 1
    );
    s_slot_mode_name[sizeof(s_slot_mode_name) - 1] = '\0';

    /* Master first so slave can take BCLK/WS from the same GPIOs. */
    ESP_RETURN_ON_ERROR(
        init_one_i2s_rx(0, I2S_NUM_0, I2S_ROLE_MASTER, s_mic_cfg.din_gpio, ch_din0),
        TAG,
        "din0"
    );
    s_slot_words_per_frame = s_slot_words_per_din[0];
    s_request_bytes = s_request_bytes_din[0];
    s_open_din_count = 1;

    if (ch_din1 > 0u) {
        esp_err_t err = init_one_i2s_rx(
            1, I2S_NUM_1, I2S_ROLE_SLAVE, s_mic_cfg.din1_gpio, ch_din1
        );
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "DIN1/I2S1 init failed: %s", esp_err_to_name(err));
            return err;
        }
        s_open_din_count = 2;
    }

    /* DMA starts immediately; ear_mic_task begins measure_window with no warmup skip. */
    s_i2s_enabled_us = esp_timer_get_time();
    s_window_seq = 0;
    ESP_LOGW(
        TAG,
        "I2S RX ready model=%s mode=%s live=%u dins=%u bclk=%d ws=%d din0=%d din1=%d "
        "rate=%d dma_desc=%lu dma_frame=%lu req0=%lu req1=%lu (pins UNVERIFIED; "
        "L/R map is IDF-doc contract, not HW proof)",
        s_model->id,
        s_slot_mode_name,
        (unsigned)s_live_mic_count,
        (unsigned)s_open_din_count,
        s_mic_cfg.bclk_gpio,
        s_mic_cfg.ws_gpio,
        s_mic_cfg.din_gpio,
        s_mic_cfg.din1_gpio,
        s_mic_cfg.sample_rate_hz,
        (unsigned long)s_dma_desc_num,
        (unsigned long)s_dma_frame_num,
        (unsigned long)s_request_bytes_din[0],
        (unsigned long)s_request_bytes_din[1]
    );
    return ESP_OK;
}

typedef struct {
    double sum_sq;
    int32_t peak_abs;
    uint32_t pcm_count;
    uint32_t clipped;
    int32_t raw_min;
    int32_t raw_max;
    uint32_t zero_count;
    uint32_t full_scale_count;
    uint32_t unique_count;
    uint8_t unique_capped;
    uint32_t max_identical_run;
    uint32_t cur_identical_run;
    int32_t prev_sample;
    bool have_prev;
    uint32_t slot_min;
    uint32_t slot_max;
    uint32_t slot_zero;
    uint32_t slot_msb;
    bool have_slot;
} ear_ch_accum_t;

static void ch_accum_init(ear_ch_accum_t *a, uint8_t ch)
{
    memset(a, 0, sizeof(*a));
    a->raw_min = INT32_MAX;
    a->raw_max = INT32_MIN;
    a->slot_min = UINT32_MAX;
    unique_reset(ch);
}

static void ch_accum_slot(ear_ch_accum_t *a, uint32_t slot)
{
    if (!a->have_slot) {
        a->slot_min = slot;
        a->slot_max = slot;
        a->have_slot = true;
    } else {
        if (slot < a->slot_min) {
            a->slot_min = slot;
        }
        if (slot > a->slot_max) {
            a->slot_max = slot;
        }
    }
    if (slot == 0u) {
        a->slot_zero++;
    }
    if ((slot & 0x80000000u) != 0u) {
        a->slot_msb++;
    }
}

static void ch_accum_sample(
    ear_ch_accum_t *a,
    uint8_t ch,
    int32_t sample,
    int32_t clip_threshold,
    int32_t full_scale_mag
)
{
    double v = (double)sample;
    a->sum_sq += v * v;
    int32_t abs_v = sample < 0
        ? (sample == INT32_MIN ? INT32_MAX : -sample)
        : sample;
    if (abs_v > a->peak_abs) {
        a->peak_abs = abs_v;
    }
    if (clip_threshold > 0 && abs_v >= clip_threshold) {
        a->clipped++;
    }
    if (sample < a->raw_min) {
        a->raw_min = sample;
    }
    if (sample > a->raw_max) {
        a->raw_max = sample;
    }
    if (sample == 0) {
        a->zero_count++;
    }
    if (full_scale_mag > 0 && abs_v >= full_scale_mag) {
        a->full_scale_count++;
    }
    unique_add(ch, sample, &a->unique_count, &a->unique_capped);
    if (!a->have_prev || sample != a->prev_sample) {
        a->cur_identical_run = 1;
        a->prev_sample = sample;
        a->have_prev = true;
    } else {
        a->cur_identical_run++;
    }
    if (a->cur_identical_run > a->max_identical_run) {
        a->max_identical_run = a->cur_identical_run;
    }
    a->pcm_count++;
}

static void finalize_channel(
    ear_audio_snapshot_t *out,
    const ear_ch_accum_t *a,
    uint32_t expected,
    uint32_t window_ms,
    int useful_bits,
    uint32_t read_errors,
    uint32_t timeout_reads,
    uint32_t empty_reads,
    uint8_t counters_capped,
    uint32_t read_calls,
    uint32_t bytes_received,
    uint32_t partial_reads,
    uint32_t window_seq,
    uint32_t ms_since_i2s_enable,
    int64_t measured_at_us
)
{
    memset(out, 0, sizeof(*out));
    strncpy(out->transport_status, "unavailable", sizeof(out->transport_status) - 1);
    strncpy(out->microphone_status, "unavailable", sizeof(out->microphone_status) - 1);
    strncpy(out->channel_presence, "no_samples", sizeof(out->channel_presence) - 1);

    out->window_ms = window_ms;
    out->window_seq = window_seq;
    out->ms_since_i2s_enable = ms_since_i2s_enable;
    out->read_calls = read_calls;
    out->bytes_received = bytes_received;
    out->partial_reads = partial_reads;
    out->read_errors = read_errors;
    out->timeout_reads = timeout_reads;
    out->empty_reads = empty_reads;
    out->counters_capped = counters_capped;
    out->measured_at_us = measured_at_us;
    out->raw_slot_min = a->have_slot ? a->slot_min : 0;
    out->raw_slot_max = a->have_slot ? a->slot_max : 0;
    out->slot_zero_count = a->slot_zero;
    out->slot_msb_set_count = a->slot_msb;
    out->complete_frames = a->pcm_count;
    out->sample_count = a->pcm_count;
    out->clipped_samples = a->clipped;

    if (a->pcm_count == 0) {
        out->missing_data = 1;
        out->rms_dbfs = -120.0f;
        out->peak_dbfs = -120.0f;
        out->raw_min = 0;
        out->raw_max = 0;
        out->all_zero_window = 0;
        set_status(out, expected);
        const sp_mic_channel_presence_t p =
            sp_mic_channel_presence(0, 0, 0, DBMAP_AUDIO_SILENCE_DBFS);
        strncpy(
            out->channel_presence,
            sp_mic_channel_presence_str(p),
            sizeof(out->channel_presence) - 1
        );
        return;
    }

    out->raw_min = a->raw_min;
    out->raw_max = a->raw_max;
    out->zero_sample_count = a->zero_count;
    out->full_scale_sample_count = a->full_scale_count;
    out->unique_sample_count = a->unique_count;
    out->consecutive_identical_samples = a->max_identical_run;
    out->unique_capped = a->unique_capped;
    out->all_zero_window = (a->zero_count >= a->pcm_count) ? 1u : 0u;

    int32_t rms_proxy = (int32_t)(sqrt(a->sum_sq / (double)a->pcm_count) + 0.5);
    out->rms_dbfs = sp_audio_rms_dbfs(&rms_proxy, 1, useful_bits);
    out->peak_dbfs = sp_audio_peak_dbfs(&a->peak_abs, 1, useful_bits);
    set_status(out, expected);

    const sp_mic_channel_presence_t presence = sp_mic_channel_presence(
        out->sample_count,
        out->zero_sample_count,
        out->clipped_samples,
        out->peak_dbfs
    );
    strncpy(
        out->channel_presence,
        sp_mic_channel_presence_str(presence),
        sizeof(out->channel_presence) - 1
    );
}

typedef struct {
    uint32_t read_errors;
    uint32_t timeout_reads;
    uint32_t empty_reads;
    uint8_t counters_capped;
    uint32_t read_calls;
    uint32_t bytes_received;
    uint32_t partial_reads;
} ear_din_read_stats_t;

/**
 * Accumulate one DIN's slot buffer into the absolute mic indexes for that DIN.
 * Analysis PCM retains every live channel when SPIRAM buffers are allocated.
 */
static void accumulate_din_slots(
    uint8_t din_index,
    const uint8_t *buf,
    size_t slot_words,
    uint8_t channels_on_din,
    ear_ch_accum_t *acc,
    int32_t clip_threshold,
    int32_t full_scale_mag
)
{
    if (buf == NULL || channels_on_din < 1u || s_model == NULL) {
        return;
    }
    const uint8_t ch_left = sp_i2s_mic_index_for_din_slot(din_index, 0);
    if (channels_on_din >= 2u) {
        const uint8_t ch_right = sp_i2s_mic_index_for_din_slot(din_index, 1);
        const size_t pairs = sp_i2s_stereo_complete_pairs(slot_words);
        for (size_t p = 0; p < pairs; ++p) {
            const uint32_t left_slot = sp_mic_frame_slot(buf + (p * 2u) * sizeof(uint32_t));
            const uint32_t right_slot = sp_mic_frame_slot(buf + (p * 2u + 1u) * sizeof(uint32_t));
            ch_accum_slot(&acc[ch_left], left_slot);
            ch_accum_slot(&acc[ch_right], right_slot);
            const int32_t left = s_model->extract(left_slot);
            const int32_t right = s_model->extract(right_slot);
            ch_accum_sample(&acc[ch_left], ch_left, left, clip_threshold, full_scale_mag);
            ch_accum_sample(
                &acc[ch_right], ch_right, right, clip_threshold, full_scale_mag
            );
#if CONFIG_SP_MIC_PCM_RETAIN
            pcm_store_sample(ch_left, left, acc[ch_left].pcm_count);
            pcm_store_sample(ch_right, right, acc[ch_right].pcm_count);
#endif
        }
    } else {
        for (size_t i = 0; i < slot_words; ++i) {
            const uint32_t slot = sp_mic_frame_slot(buf + i * sizeof(uint32_t));
            ch_accum_slot(&acc[ch_left], slot);
            const int32_t sample = s_model->extract(slot);
            ch_accum_sample(
                &acc[ch_left], ch_left, sample, clip_threshold, full_scale_mag
            );
#if CONFIG_SP_MIC_PCM_RETAIN
            pcm_store_sample(ch_left, sample, acc[ch_left].pcm_count);
#endif
        }
    }
}

/**
 * Fill out[0..live_mic_count). Per-DIN transport counters apply to that DIN's
 * channels; per-channel RMS/peak/clip/presence differ. Analysis PCM retains
 * every live microphone when allocation succeeded.
 */
static void log_startup_window(
    const ear_audio_snapshot_t *out, uint8_t live_count, uint32_t incomplete, uint32_t measure_us
)
{
    ESP_LOGI(
        TAG,
        "win#%lu mode=%s t+%lums dins=%u "
        "ch0_n=%lu ch1_n=%lu ch2_n=%lu ch3_n=%lu "
        "incomplete=%lu rms0=%.1f rms1=%.1f rms2=%.1f rms3=%.1f "
        "pres0=%s pres1=%s pres2=%s pres3=%s measure_us=%lu",
        (unsigned long)out[0].window_seq,
        s_slot_mode_name,
        (unsigned long)out[0].ms_since_i2s_enable,
        (unsigned)s_open_din_count,
        (unsigned long)out[0].sample_count,
        (unsigned long)(live_count > 1 ? out[1].sample_count : 0),
        (unsigned long)(live_count > 2 ? out[2].sample_count : 0),
        (unsigned long)(live_count > 3 ? out[3].sample_count : 0),
        (unsigned long)incomplete,
        (double)out[0].rms_dbfs,
        (double)(live_count > 1 ? out[1].rms_dbfs : -120.0f),
        (double)(live_count > 2 ? out[2].rms_dbfs : -120.0f),
        (double)(live_count > 3 ? out[3].rms_dbfs : -120.0f),
        out[0].channel_presence,
        live_count > 1 ? out[1].channel_presence : "n/a",
        live_count > 2 ? out[2].channel_presence : "n/a",
        live_count > 3 ? out[3].channel_presence : "n/a",
        (unsigned long)measure_us
    );
}

static void measure_window(ear_audio_snapshot_t *out, uint8_t live_count)
{
    const uint32_t window_ms = (uint32_t)CONFIG_SP_MIC_WINDOW_MS;
    const uint32_t expected = s_target_frames;
    const int64_t t_measure0 = esp_timer_get_time();

    if (live_count < 1u || live_count > SP_MIC_COUNT_MAX) {
        live_count = 1u;
    }
    for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
        memset(&out[i], 0, sizeof(out[i]));
        strncpy(out[i].transport_status, "unavailable", sizeof(out[i].transport_status) - 1);
        strncpy(out[i].microphone_status, "unavailable", sizeof(out[i].microphone_status) - 1);
        strncpy(out[i].channel_presence, "no_samples", sizeof(out[i].channel_presence) - 1);
        out[i].window_ms = window_ms;
        out[i].rms_dbfs = -120.0f;
        out[i].peak_dbfs = -120.0f;
    }

    if (!s_rx_ready[0] || s_model == NULL) {
        for (uint8_t i = 0; i < live_count; ++i) {
            out[i].missing_data = 1;
            set_status(&out[i], expected);
        }
        s_measure_window_us_last = (uint32_t)(esp_timer_get_time() - t_measure0);
        return;
    }

#if CONFIG_SP_MIC_CAPTURE_DIAG && ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
    for (uint8_t din = 0; din < s_open_din_count; ++din) {
        sample_rx_occupancy(din);
    }
#endif

    const int useful_bits = s_model->useful_bits;
    const double full_scale = (double)(1LL << (useful_bits > 1 ? useful_bits - 1 : 1));
    const int32_t clip_threshold = (int32_t)(full_scale * 0.99);
    const int32_t full_scale_mag = (int32_t)full_scale;
    const int64_t deadline_us =
        t_measure0 + (int64_t)window_ms * 1000LL + EAR_MIC_PROGRESS_TIMEOUT_US;
    int64_t last_progress_us = t_measure0;
    uint32_t frames = 0u;
    uint16_t carried_frames = 0u;
    bool read_started = false;
    uint64_t missing_frames = 0u;
    sp_mic_span_end_t span_end = SP_MIC_SPAN_COMPLETE;

    ear_ch_accum_t acc[SP_MIC_COUNT_MAX];
    for (uint8_t i = 0; i < live_count; ++i) {
        ch_accum_init(&acc[i], i);
    }

    ear_din_read_stats_t din_stats[EAR_MIC_DIN_COUNT_MAX];
    memset(din_stats, 0, sizeof(din_stats));
    uint32_t incomplete_stereo = 0;
#if CONFIG_SP_MIC_CAPTURE_DIAG
    uint32_t incomplete_by_din[EAR_MIC_DIN_COUNT_MAX] = {0};
#endif
#if CONFIG_SP_MIC_PCM_RETAIN
    bool fill_attempted = false;
    s_pcm_fill_idx = -1;
#if CONFIG_DBMAP_EAR_AE_DIAG
    uint32_t fill_generation = 0;
#endif
#endif

    while (frames < expected) {
        span_end = sp_mic_frame_stop(
            esp_timer_get_time(), last_progress_us, deadline_us, EAR_MIC_PROGRESS_TIMEOUT_US
        );
        if (span_end != SP_MIC_SPAN_COMPLETE) {
            break;
        }

        if (s_open_din_count > 1u
            && sp_mic_frame_group(s_frame_cursor, s_open_din_count, 1u) != 0u) {
            uint64_t start = 0u;
            for (uint8_t din = 0; din < s_open_din_count; ++din) {
                if (s_frame_cursor[din].first_frame > start) {
                    start = s_frame_cursor[din].first_frame;
                }
            }
            for (uint8_t din = 0; din < s_open_din_count; ++din) {
                const uint16_t discarded = sp_mic_frame_align(
                    &s_frame_cursor[din], start, s_slot_words_per_din[din] * sizeof(uint32_t)
                );
#if CONFIG_SP_MIC_CAPTURE_DIAG
                s_discarded_frames[din] += discarded;
#endif
                (void)discarded;
            }
        }
        const uint16_t group = (uint16_t)sp_mic_frame_group(
            s_frame_cursor, s_open_din_count, expected - frames
        );
        if (group != 0u) {
            if (!read_started) {
                carried_frames += group;
            }
            const uint64_t first = s_frame_cursor[0].first_frame;
            missing_frames += first - s_next_group_frame;
            s_next_group_frame = first + group;
#if CONFIG_SP_MIC_PCM_RETAIN
            if (!fill_attempted && s_pcm_ready) {
                fill_attempted = true;
                portENTER_CRITICAL(&s_lock);
                s_pcm_fill_idx = sp_mic_window_slot_begin_fill();
                portEXIT_CRITICAL(&s_lock);
#if CONFIG_DBMAP_EAR_AE_DIAG
                if (s_pcm_fill_idx >= 0) {
                    fill_generation = sp_mic_bank_write_start(&s_bank_generations[s_pcm_fill_idx]);
                }
#endif
            }
#endif
            for (uint8_t din = 0; din < s_open_din_count; ++din) {
                const uint8_t words = (uint8_t)s_slot_words_per_din[din];
                const uint8_t *scratch = (const uint8_t *)s_slot_buf[din];
                accumulate_din_slots(
                    din, scratch + s_frame_cursor[din].offset, (size_t)group * words,
                    sp_i2s_channels_on_din(live_count, din), acc,
                    clip_threshold, full_scale_mag
                );
                sp_mic_frame_consume(&s_frame_cursor[din], group, words * sizeof(uint32_t));
            }
            frames += group;
            last_progress_us = esp_timer_get_time();
            continue;
        }

        for (uint8_t din = 0; din < s_open_din_count; ++din) {
            sp_mic_frame_cursor_t *cursor = &s_frame_cursor[din];
            if (cursor->frames != 0u) {
                continue;
            }
            if (din > 0u && sp_mic_frame_stop(
                    esp_timer_get_time(), last_progress_us, deadline_us, EAR_MIC_PROGRESS_TIMEOUT_US
                ) != SP_MIC_SPAN_COMPLETE) {
                break;
            }
            read_started = true;
            const size_t request_bytes = s_request_bytes_din[din];
            size_t bytes_read = 0;
#if CONFIG_SP_MIC_CAPTURE_DIAG
            ear_i2s_read_diag_t *diag = &s_i2s_diag[din];
            const int64_t read_start = esp_timer_get_time();
#endif
            const esp_err_t err = i2s_channel_read(
                s_rx[din], s_slot_buf[din], request_bytes, &bytes_read,
                i2s_read_timeout_ms()
            );
#if CONFIG_SP_MIC_CAPTURE_DIAG
            sp_mic_time_diag_record(&diag->read_time, read_start, esp_timer_get_time());
            diag->read_us_total += diag->read_time.last_us;
            if (diag->previous_read_start != 0) {
                sp_mic_time_diag_record(&diag->service_interval, diag->previous_read_start, read_start);
            }
            diag->previous_read_start = read_start;
            diag->reported_bytes += bytes_read;
#endif
            ear_din_read_stats_t *st = &din_stats[din];
            st->read_calls++;
            const bool bounded = bytes_read <= request_bytes;
            const size_t received = bounded ? bytes_read : request_bytes;
            st->bytes_received += (uint32_t)received;
            if (received > 0u && received < request_bytes) {
                st->partial_reads++;
            }
            const bool usable = bounded && (err == ESP_OK || err == ESP_ERR_TIMEOUT);
            const uint8_t words = (uint8_t)s_slot_words_per_din[din];
            const sp_mic_frame_read_t read = sp_mic_frame_read(
                cursor, (uint16_t)received, words * sizeof(uint32_t), usable
            );
#if CONFIG_SP_MIC_CAPTURE_DIAG || CONFIG_SP_MIC_I2S_TEST_SEQUENCE
            const uint8_t frame_bytes = words * sizeof(uint32_t);
            const size_t complete = (received - cursor->offset) / frame_bytes;
#endif
#if CONFIG_SP_MIC_CAPTURE_DIAG
            diag->complete_frames += complete;
#endif
#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
            /* Check full bounded driver returns even if capture discards them.
             * The existing byte cursor supplies the alignment after fragments. */
            if (bounded) {
                const uint8_t *raw = (const uint8_t *)s_slot_buf[din] + cursor->offset;
                for (size_t frame = 0; frame < complete; ++frame) {
                    uint32_t reference = UINT32_MAX;
                    for (uint8_t slot = 0; slot < words; ++slot) {
                        const uint32_t word = sp_mic_frame_slot(
                            raw + (frame * words + slot) * sizeof(uint32_t));
                        const uint8_t ch = sp_i2s_mic_index_for_din_slot(din, slot);
                        const uint32_t payload = (word & 0xffu) == 0u
                            ? word >> 8 : UINT32_C(0x80000000) | ((word & 0xffu) << 24) | (word >> 8);
                        sp_mic_test_check(&s_driver_sequence[ch], ch, payload, test_attempt());
                        if (slot == 0u) {
                            reference = payload;
                        } else {
                            sp_mic_test_align(&s_driver_sequence[ch], reference, payload, test_attempt());
                        }
                    }
                }
            }
#endif
#if CONFIG_SP_MIC_CAPTURE_DIAG
            s_discarded_frames[din] += read.discarded_frames;
            s_incomplete_frames[din] += read.incomplete_frame;
#endif
            if (words == 2u && read.incomplete_frame) {
                ++incomplete_stereo;
#if CONFIG_SP_MIC_CAPTURE_DIAG
                ++incomplete_by_din[din];
#endif
            }
            if (!usable) {
                bump_counter(&st->read_errors, &st->counters_capped);
            } else if (err == ESP_ERR_TIMEOUT) {
                bump_counter(&st->timeout_reads, &st->counters_capped);
            } else if (received < sizeof(uint32_t)) {
                bump_counter(&st->empty_reads, &st->counters_capped);
            }
            if (cursor->frames == 0u && err != ESP_ERR_TIMEOUT) {
                /* Immediate failures must also let lower-priority tasks run. */
                vTaskDelay(1);
            }
        }
    }

    (void)carried_frames;
    (void)missing_frames;
    if (s_window_seq < UINT32_MAX) {
        s_window_seq++;
    }
    uint32_t ms_since = 0;
    if (s_i2s_enabled_us > 0) {
        int64_t elapsed_ms = (esp_timer_get_time() - s_i2s_enabled_us) / 1000;
        ms_since = elapsed_ms > 0 ? (uint32_t)elapsed_ms : 0;
    }
    const int64_t measured_at = esp_timer_get_time();
    s_incomplete_stereo_frames_window = incomplete_stereo;
#if CONFIG_SP_MIC_CAPTURE_DIAG
    s_software_missing_frames += missing_frames;
    s_carried_frames += carried_frames;
    s_short_attempts += frames != 0u && span_end != SP_MIC_SPAN_COMPLETE;
    s_empty_attempts += frames == 0u;
    s_stalled_attempts += span_end == SP_MIC_SPAN_STALLED;
    s_deadline_attempts += span_end == SP_MIC_SPAN_DEADLINE;
    sp_mic_time_diag_record(&s_collection_time, t_measure0, measured_at);
    if (s_previous_collection_end > 0) {
        sp_mic_time_diag_record(&s_window_cadence, s_previous_collection_end, measured_at);
    }
    s_previous_collection_end = measured_at;
    for (uint8_t din = 0; din < s_open_din_count && din < EAR_MIC_DIN_COUNT_MAX; ++din) {
        const ear_din_read_stats_t *st = &din_stats[din];
        const sp_mic_din_diag_t window = {
            .read_errors = st->read_errors,
            .timeout_reads = st->timeout_reads,
            .empty_reads = st->empty_reads,
            .partial_reads = st->partial_reads,
            .incomplete_stereo = incomplete_by_din[din],
            .capped_windows = st->counters_capped != 0,
        };
        sp_mic_din_diag_add(&s_din_totals[din], &window);
    }
#endif

    for (uint8_t i = 0; i < live_count; ++i) {
        const uint8_t din = (uint8_t)(i / 2u);
        const ear_din_read_stats_t *st =
            (din < EAR_MIC_DIN_COUNT_MAX) ? &din_stats[din] : &din_stats[0];
        finalize_channel(
            &out[i],
            &acc[i],
            expected,
            window_ms,
            useful_bits,
            st->read_errors,
            st->timeout_reads,
            st->empty_reads,
            st->counters_capped,
            st->read_calls,
            st->bytes_received,
            st->partial_reads,
            s_window_seq,
            ms_since,
            measured_at
        );
    }

#if CONFIG_SP_MIC_PCM_RETAIN
    /*
     * Publish s_latest and the PCM+channel pending bundle under one lock so a
     * consumer that takes the job never races a stale s_latest for this seq.
     * Channel views travel with the job (sp_mic_take_window_job) — do not
     * assume a later get_channel() call still matches.
     */
    if (s_pcm_fill_idx >= 0 && acc[0].pcm_count > 0) {
        sp_mic_window_slot_pending_t pub;
        memset(&pub, 0, sizeof(pub));
        pub.buf_idx = s_pcm_fill_idx;
#if CONFIG_DBMAP_EAR_AE_DIAG
        pub.bank_generation = fill_generation;
#endif
        for (uint8_t ch = 0; ch < live_count; ++ch) {
            pub.sample_count_ch[ch] = frames;
        }
        pub.pcm_channel_mask = (uint8_t)((1u << live_count) - 1u);
        pub.window_ms = window_ms;
        pub.window_end_mono_us = measured_at;
        pub.collection_start_mono_us = t_measure0;
        pub.incomplete_stereo_frames = incomplete_stereo;
        pub.carried_frames = carried_frames;
        pub.software_missing_frames =
            missing_frames > UINT32_MAX ? UINT32_MAX : (uint32_t)missing_frames;
        pub.span_end = (uint8_t)span_end;
        pub.full_scale_bits = useful_bits;
        pub.window_seq = s_window_seq;
        pub.live_mic_count = live_count;
        for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
            snapshot_to_view(&out[i], &pub.views[i]);
        }
#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
        if (pub.window_seq % 5u == 0u) {
            for (uint8_t ch = 0; ch < live_count; ++ch) {
                const int32_t *pcm = s_pcm[ch][s_pcm_fill_idx];
                ESP_LOGI(TAG, "i2s_test pcm_span seq=%lu ch=%u count=%lu first=%08lx last=%08lx",
                         (unsigned long)pub.window_seq, (unsigned)ch, (unsigned long)frames,
                         (unsigned long)(uint32_t)pcm[0],
                         (unsigned long)(uint32_t)pcm[frames - 1u]);
            }
        }
#endif
        portENTER_CRITICAL(&s_lock);
        for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
            s_latest[i] = out[i];
        }
        if (!sp_mic_window_slot_publish(&pub)) {
            sp_mic_window_slot_cancel_fill(s_pcm_fill_idx);
        }
        portEXIT_CRITICAL(&s_lock);
    } else {
        /* No PCM job — still publish levels for Observation / health. */
        portENTER_CRITICAL(&s_lock);
        if (s_pcm_fill_idx >= 0) {
            sp_mic_window_slot_cancel_fill(s_pcm_fill_idx);
        }
        for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
            s_latest[i] = out[i];
        }
        portEXIT_CRITICAL(&s_lock);
    }
#else
    portENTER_CRITICAL(&s_lock);
    for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
        s_latest[i] = out[i];
    }
    portEXIT_CRITICAL(&s_lock);
#endif

    s_measure_window_us_last = (uint32_t)(esp_timer_get_time() - t_measure0);

#if !CONFIG_SP_MIC_CAPTURE_DIAG
    if (out[0].window_seq <= 30u) {
        log_startup_window(out, live_count, incomplete_stereo, s_measure_window_us_last);
    }
#endif
}

#if CONFIG_SP_MIC_CAPTURE_DIAG
#define CAPTURE_DIAG_TASK_STACK 4096
#define CAPTURE_DIAG_PERIOD_US 5000000LL

typedef struct {
    ear_audio_snapshot_t channels[SP_MIC_COUNT_MAX];
    sp_mic_window_diag_t slots;
    sp_mic_time_diag_t collection_time;
    sp_mic_time_diag_t window_cadence;
    sp_mic_time_diag_t attempt_interval;
    sp_mic_time_diag_t inter_attempt_delay;
    struct {
        ear_i2s_read_diag_t driver;
        sp_mic_din_diag_t totals;
        uint64_t incomplete_frames;
        uint64_t discarded_frames;
        uint16_t carry_out;
    } din[EAR_MIC_DIN_COUNT_MAX];
    uint64_t short_attempts;
    uint64_t empty_attempts;
    uint64_t stalled_attempts;
    uint64_t deadline_attempts;
    uint64_t carried_frames;
    uint64_t software_missing_frames;
    int64_t captured_at_us;
    uint32_t measure_us;
    uint32_t incomplete;
    uint32_t reports_skipped;
    bool periodic;
} capture_diag_report_t;

/* A single bounded slot stays reserved until the reporter finishes printing.
 * The capture task only takes the short ownership lock, never a console lock. */
static capture_diag_report_t s_capture_report;
static portMUX_TYPE s_capture_report_lock = portMUX_INITIALIZER_UNLOCKED;
static bool s_capture_report_busy;
static TaskHandle_t s_capture_report_task;
static uint32_t s_capture_reports_skipped;

#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
static i2s_chan_info_t s_capture_driver_info[EAR_MIC_DIN_COUNT_MAX];

static void capture_diag_log_driver_config(uint8_t din)
{
    const i2s_chan_info_t *info = &s_capture_driver_info[din];
    if (info->mode != I2S_COMM_MODE_STD || info->mode_cfg == NULL) {
        ESP_LOGI(TAG, "capture_diag driver_config din=%u unavailable", (unsigned)din);
        return;
    }
    const i2s_std_config_t *config = info->mode_cfg;
    const i2s_std_slot_config_t *slot = &config->slot_cfg;
    ESP_LOGI(TAG, "capture_diag driver_config din=%u controller=%d role=%s "
             "data_bits=%u slot_bits=%u slot_mode=%s slot_mask=0x%x bit_shift=%u "
             "nominal_bclk_hz=%lu dma_payload_bytes=%lu read_timeout_ms=%lu",
             (unsigned)din, info->id, info->role == I2S_ROLE_MASTER ? "master" : "slave",
             (unsigned)slot->data_bit_width, (unsigned)slot->slot_bit_width,
             slot->slot_mode == I2S_SLOT_MODE_MONO ? "mono" : "stereo",
             (unsigned)slot->slot_mask, (unsigned)slot->bit_shift,
             (unsigned long)info->bclk_hz, (unsigned long)info->total_dma_buf_size,
             (unsigned long)i2s_read_timeout_ms());
}
#endif

static void capture_diag_log(
    const capture_diag_report_t *report, uint8_t live_count, int64_t dequeued_at_us
)
{
    const ear_audio_snapshot_t *snaps = report->channels;
    ESP_LOGI(TAG, "capture_diag reporter seq=%lu captured_at_us=%llu queue_us=%llu skipped=%lu",
             (unsigned long)snaps[0].window_seq,
             (unsigned long long)report->captured_at_us,
             (unsigned long long)(dequeued_at_us - report->captured_at_us),
             (unsigned long)report->reports_skipped);
    const uint32_t dma_buf_bytes =
        s_dma_frame_num * s_slot_words_per_frame * (uint32_t)sizeof(uint32_t);
    /* Mono comparison: same DMA frame count with 1 slot word — configured formula, not a
     * second live measurement on this boot. */
    const uint32_t mono_dma_buf_bytes =
        s_dma_frame_num * 1u * (uint32_t)sizeof(uint32_t);
    const uint32_t mono_slot_buf_bytes =
        (uint32_t)EAR_MIC_READ_FRAMES * (uint32_t)sizeof(uint32_t);
    const uint32_t free_heap = (uint32_t)esp_get_free_heap_size();
    const uint32_t free_spiram = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);

    ESP_LOGI(
        TAG,
        SP_MIC_CAPTURE_DIAG_SUMMARY_FMT,
        s_mic_cfg.sample_rate_hz,
        s_slot_mode_name,
        (unsigned long)s_slot_words_per_frame,
        (unsigned)live_count,
        (unsigned long)s_dma_desc_num,
        (unsigned long)s_dma_frame_num,
        (unsigned long)dma_buf_bytes,
        (unsigned long)mono_dma_buf_bytes,
        (unsigned long)sizeof(s_slot_buf),
        (unsigned long)mono_slot_buf_bytes,
        (unsigned long)s_request_bytes,
        (unsigned long)report->measure_us,
        (unsigned long)report->incomplete,
        (unsigned long)free_heap,
        (unsigned long)free_spiram
    );
    const sp_mic_window_diag_t slots = report->slots;
    ESP_LOGI(
        TAG,
        "capture_diag totals windows=%llu collection_us_min=%llu collection_us_max=%llu "
        "cadence_n=%llu cadence_us_min=%llu cadence_us_max=%llu produced=%lu replacements=%lu "
        "slot_counters_saturated=%u",
        (unsigned long long)report->collection_time.count,
        (unsigned long long)report->collection_time.min_us,
        (unsigned long long)report->collection_time.max_us,
        (unsigned long long)report->window_cadence.count,
        (unsigned long long)report->window_cadence.min_us,
        (unsigned long long)report->window_cadence.max_us,
        (unsigned long)slots.published,
        (unsigned long)slots.overwrites,
        (unsigned)slots.saturated
    );
    ESP_LOGI(
        TAG,
        "capture_diag ownership pending_retired=%lu no_bank_drops=%lu unpublished_fills=%lu "
        "projection_failed=%lu invalid_releases=%lu violations=%lu legacy_generation_mismatches=%lu",
        (unsigned long)slots.pending_retired,
        (unsigned long)slots.no_bank_drops,
        (unsigned long)slots.unpublished_fills,
        (unsigned long)slots.projection_failed,
        (unsigned long)slots.invalid_releases,
        (unsigned long)slots.ownership_violations,
        (unsigned long)slots.legacy_generation_mismatches
    );
    ESP_LOGI(
        TAG,
        "capture_diag assembly seq=%lu target=%lu short=%llu empty=%llu stalled=%llu "
        "deadline=%llu carried=%llu software_missing=%llu",
        (unsigned long)snaps[0].window_seq, (unsigned long)s_target_frames,
        (unsigned long long)report->short_attempts, (unsigned long long)report->empty_attempts,
        (unsigned long long)report->stalled_attempts, (unsigned long long)report->deadline_attempts,
        (unsigned long long)report->carried_frames,
        (unsigned long long)report->software_missing_frames
    );
    ESP_LOGI(TAG, "capture_diag attempt_timing interval_n=%llu interval_max_us=%llu "
             "delay_n=%llu delay_min_us=%llu delay_max_us=%llu",
             (unsigned long long)report->attempt_interval.count,
             (unsigned long long)report->attempt_interval.max_us,
             (unsigned long long)report->inter_attempt_delay.count,
             (unsigned long long)report->inter_attempt_delay.min_us,
             (unsigned long long)report->inter_attempt_delay.max_us);
    for (uint8_t din = 0; din < s_open_din_count && din < EAR_MIC_DIN_COUNT_MAX; ++din) {
        const ear_i2s_read_diag_t *diag = &report->din[din].driver;
        ESP_LOGI(TAG, "capture_diag driver din=%u slot_words=%lu calls=%llu "
                 "reported_bytes=%llu complete_frames=%llu evictions=%lu "
                 "read_us_total=%llu read_us_max=%llu service_interval_us_max=%llu",
                 (unsigned)din, (unsigned long)s_slot_words_per_din[din],
                 (unsigned long long)diag->read_time.count,
                 (unsigned long long)diag->reported_bytes,
                 (unsigned long long)diag->complete_frames, (unsigned long)diag->evictions,
                 (unsigned long long)diag->read_us_total,
                 (unsigned long long)diag->read_time.max_us,
                 (unsigned long long)diag->service_interval.max_us);
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
        if (diag->occupancy_samples != 0u) {
            ESP_LOGI(TAG, "capture_diag occupancy din=%u samples=%llu unavailable=%llu "
                     "last_pct=%lu sampled_peak_pct=%lu",
                     (unsigned)din, (unsigned long long)diag->occupancy_samples,
                     (unsigned long long)diag->occupancy_unavailable,
                     (unsigned long)diag->occupancy_last_pct,
                     (unsigned long)diag->occupancy_peak_pct);
        } else {
            ESP_LOGI(TAG, "capture_diag occupancy din=%u unavailable=%llu",
                     (unsigned)din, (unsigned long long)diag->occupancy_unavailable);
        }
#else
        ESP_LOGI(TAG, "capture_diag occupancy din=%u unsupported", (unsigned)din);
#endif
        const sp_mic_din_diag_t *totals = &report->din[din].totals;
        ESP_LOGI(
            TAG,
            "capture_diag din=%u read_errors=%llu timeouts=%llu empty=%llu partial=%llu "
            "incomplete=%llu capped_windows=%llu frame_fragments=%llu discarded_frames=%llu carry_out=%u",
            (unsigned)din,
            (unsigned long long)totals->read_errors,
            (unsigned long long)totals->timeout_reads,
            (unsigned long long)totals->empty_reads,
            (unsigned long long)totals->partial_reads,
            (unsigned long long)totals->incomplete_stereo,
            (unsigned long long)totals->capped_windows,
            (unsigned long long)report->din[din].incomplete_frames,
            (unsigned long long)report->din[din].discarded_frames,
            (unsigned)report->din[din].carry_out
        );
    }
    for (uint8_t i = 0; i < live_count; ++i) {
        ESP_LOGI(
            TAG,
            SP_MIC_CAPTURE_DIAG_CH_FMT,
            (unsigned)i,
            (i & 1u) == 0u ? "left" : "right",
            (unsigned long)snaps[i].sample_count,
            (unsigned long)sp_audio_expected_samples(
                (uint32_t)s_mic_cfg.sample_rate_hz,
                snaps[i].window_ms
            ),
            (double)snaps[i].rms_dbfs,
            (double)snaps[i].peak_dbfs,
            (unsigned long)snaps[i].clipped_samples,
            (unsigned long)snaps[i].zero_sample_count,
            (unsigned)snaps[i].all_zero_window,
            snaps[i].channel_presence,
            snaps[i].microphone_status[0] ? snaps[i].microphone_status : "unavailable",
            snaps[i].transport_status[0] ? snaps[i].transport_status : "unavailable",
            (unsigned long)snaps[i].timeout_reads,
            (unsigned long)snaps[i].empty_reads,
            (unsigned long)snaps[i].read_errors,
            (unsigned long)snaps[i].window_seq
        );
    }
}
static void capture_diag_reporter(void *arg)
{
    (void)arg;
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        const int64_t dequeued_at_us = esp_timer_get_time();
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
        if (s_capture_report.channels[0].window_seq == 1u) {
            for (uint8_t din = 0; din < s_open_din_count; ++din) {
                capture_diag_log_driver_config(din);
            }
        }
#endif
        if (s_capture_report.channels[0].window_seq <= 30u) {
            log_startup_window(s_capture_report.channels, s_live_mic_count,
                               s_capture_report.incomplete, s_capture_report.measure_us);
        }
        if (s_capture_report.periodic) {
            capture_diag_log(&s_capture_report, s_live_mic_count, dequeued_at_us);
        }
        portENTER_CRITICAL(&s_capture_report_lock);
        s_capture_report_busy = false;
        portEXIT_CRITICAL(&s_capture_report_lock);
    }
}

static void capture_diag_maybe_submit(const ear_audio_snapshot_t *snaps)
{
    if (s_capture_report_task == NULL) {
        return;
    }
    const int64_t now = esp_timer_get_time();
    const bool periodic = s_capture_diag_last_us == 0
        || now - s_capture_diag_last_us >= CAPTURE_DIAG_PERIOD_US;
    if (!periodic && snaps[0].window_seq > 30u) {
        return;
    }
    portENTER_CRITICAL(&s_capture_report_lock);
    const bool busy = s_capture_report_busy;
    s_capture_report_busy = true;
    portEXIT_CRITICAL(&s_capture_report_lock);
    if (busy) {
        if (s_capture_reports_skipped != UINT32_MAX) {
            ++s_capture_reports_skipped;
        }
        /* Retry a due periodic snapshot on the next window. */
        return;
    }

    capture_diag_report_t *report = &s_capture_report;
    memcpy(report->channels, snaps, s_live_mic_count * sizeof(snaps[0]));
    report->measure_us = s_measure_window_us_last;
    report->incomplete = s_incomplete_stereo_frames_window;
    report->periodic = periodic;
    if (periodic) {
        s_capture_diag_last_us = now;
        report->captured_at_us = now;
        report->reports_skipped = s_capture_reports_skipped;
        sp_mic_get_window_diag(&report->slots);
        report->collection_time = s_collection_time;
        report->window_cadence = s_window_cadence;
        report->attempt_interval = s_attempt_interval;
        report->inter_attempt_delay = s_inter_attempt_delay;
        report->short_attempts = s_short_attempts;
        report->empty_attempts = s_empty_attempts;
        report->stalled_attempts = s_stalled_attempts;
        report->deadline_attempts = s_deadline_attempts;
        report->carried_frames = s_carried_frames;
        report->software_missing_frames = s_software_missing_frames;
        for (uint8_t din = 0; din < s_open_din_count; ++din) {
            /* The overflow callback can update evictions from interrupt context. */
            portENTER_CRITICAL(&s_i2s_diag_lock);
            report->din[din].driver = s_i2s_diag[din];
            portEXIT_CRITICAL(&s_i2s_diag_lock);
            report->din[din].totals = s_din_totals[din];
            report->din[din].incomplete_frames = s_incomplete_frames[din];
            report->din[din].discarded_frames = s_discarded_frames[din];
            report->din[din].carry_out = s_frame_cursor[din].frames;
        }
    }
    xTaskNotifyGive(s_capture_report_task);
}

#endif

#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
static void log_test_sequence(const char *stage, uint8_t ch, const sp_mic_test_sequence_t *st)
{
    ESP_LOGI(TAG, "i2s_test %s ch=%u checked=%llu last=%lu missing=%llu duplicate=%llu "
             "reordered=%llu channel=%llu format=%llu alignment=%llu first_error=%u attempt=%lu "
             "ordinal=%llu expected=%lu payload=%08lx",
             stage, (unsigned)ch, (unsigned long long)st->checked, (unsigned long)st->latest,
             (unsigned long long)st->missing, (unsigned long long)st->duplicates,
             (unsigned long long)st->reordered, (unsigned long long)st->channel_errors,
             (unsigned long long)st->format_errors, (unsigned long long)st->alignment_errors,
             (unsigned)st->first_error,
             (unsigned long)st->first_attempt, (unsigned long long)st->first_ordinal,
             (unsigned long)st->first_expected, (unsigned long)st->first_payload);
}
#endif

static void ear_mic_task(void *arg)
{
    (void)arg;
#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
    ESP_LOGW(TAG, "i2s_test enabled: deterministic DATA only");
#endif
    while (1) {
#if CONFIG_SP_MIC_CAPTURE_DIAG
        const int64_t attempt_start = esp_timer_get_time();
        if (s_previous_attempt_start != 0) {
            sp_mic_time_diag_record(&s_attempt_interval, s_previous_attempt_start, attempt_start);
            sp_mic_time_diag_record(&s_inter_attempt_delay, s_previous_delay_start, attempt_start);
        }
        s_previous_attempt_start = attempt_start;
#endif
        ear_audio_snapshot_t snaps[SP_MIC_COUNT_MAX];
        measure_window(snaps, s_live_mic_count);

        /* Refresh s_latest for early-return / no-PCM paths. When L0 PCM is
         * published, measure_window already wrote the same snaps under lock
         * before the pending job became takeable. */
        portENTER_CRITICAL(&s_lock);
        for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
            s_latest[i] = snaps[i];
        }
#if CONFIG_SP_MIC_BACKGROUND
        for (uint8_t i = 0; i < s_live_mic_count && i < SP_MIC_COUNT_MAX; ++i) {
            sp_bg_rms_candidate_t cand = {
                .levels_valid = (snaps[i].missing_data == 0 && snaps[i].sample_count > 0),
                .rms_dbfs = snaps[i].rms_dbfs,
                .peak_dbfs = snaps[i].peak_dbfs,
                .clipped_samples = snaps[i].clipped_samples,
                .window_seq = snaps[i].window_seq,
                .ms_since_i2s_enable = snaps[i].ms_since_i2s_enable,
                .transport_status = snaps[i].transport_status,
                .microphone_status = snaps[i].microphone_status,
            };
            if (sp_bg_rms_should_include(
                    &cand, (uint32_t)CONFIG_SP_MIC_BACKGROUND_BOOT_SETTLE_MS
                )) {
                sp_bg_rms_push(&s_bg_hist[i], snaps[i].rms_dbfs, snaps[i].measured_at_us);
            } else if (!sp_bg_rms_status_allows_profile(snaps[i].microphone_status)) {
                /* Disconnect / noise / unknown: drop history so reconnect starts clean
                 * and enrich never resurrects floating-DIN samples. */
                sp_bg_rms_hist_clear(&s_bg_hist[i]);
            }
        }
#endif
        portEXIT_CRITICAL(&s_lock);

#if CONFIG_SP_MIC_CAPTURE_DIAG
        capture_diag_maybe_submit(snaps);
#endif

#if CONFIG_SP_MIC_I2S_TEST_SEQUENCE
        const int64_t now = esp_timer_get_time();
        if (now - s_test_log_us >= 5000000LL) {
            s_test_log_us = now;
            for (uint8_t ch = 0; ch < s_live_mic_count; ++ch) {
                log_test_sequence("driver", ch, &s_driver_sequence[ch]);
                log_test_sequence("pcm", ch, &s_pcm_sequence[ch]);
            }
        }
#endif
#if CONFIG_SP_MIC_CAPTURE_DIAG
        s_previous_delay_start = esp_timer_get_time();
#endif

        /* Yield so MQTT / OTA / health stay responsive. Latest levels ride on hello/health. */
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

esp_err_t sp_mic_start(const sp_effective_t *cfg, const sp_mic_config_t *mic_cfg)
{
    if (cfg == NULL || mic_cfg == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_cfg != NULL) {
        return ESP_ERR_INVALID_STATE;
    }

    s_model = sp_mic_model_desc(mic_cfg->model);
    if (s_model == NULL) {
        s_model = sp_mic_model_selected();
    }
    if (s_model == NULL) {
        return ESP_ERR_NOT_SUPPORTED;
    }

    const int rate = mic_cfg->sample_rate_hz > 0
        ? mic_cfg->sample_rate_hz : CONFIG_SP_MIC_SAMPLE_RATE_HZ;
    if (rate < 8000 || rate > 48000
        || !sp_mic_frame_target((uint32_t)rate, CONFIG_SP_MIC_WINDOW_MS, &s_target_frames)) {
        ESP_LOGE(TAG, "invalid frame span rate=%d window_ms=%u",
                 rate, (unsigned)CONFIG_SP_MIC_WINDOW_MS);
        return ESP_ERR_INVALID_ARG;
    }
    s_cfg = cfg;
    s_mic_cfg = *mic_cfg;
    s_mic_cfg.sample_rate_hz = rate;
    memset(s_frame_cursor, 0, sizeof(s_frame_cursor));

    s_configured_mic_count = cfg->microphone_count;
    if (!sp_mic_count_supported(s_configured_mic_count)) {
        s_configured_mic_count = SP_MIC_COUNT_DEFAULT;
    }
    s_live_mic_count = sp_mic_acquire_count(s_configured_mic_count);
    ESP_LOGI(
        TAG,
        "live_mic_count=%u configured=%u acquire_max=%u status=%s → %s%s",
        (unsigned)s_live_mic_count,
        (unsigned)s_configured_mic_count,
        (unsigned)SP_MIC_ACQUIRE_MAX,
        sp_mic_count_status_str(cfg->microphone_count_status),
        slot_mode_name_for_live(s_live_mic_count),
        s_configured_mic_count > s_live_mic_count ? " (acquisition_limited)" : ""
    );
#if CONFIG_SP_MIC_CAPTURE_DIAG
    ESP_LOGI(TAG, "%s", SP_MIC_CAPTURE_DIAG_BOOT_MSG);
#endif

    memset(s_latest, 0, sizeof(s_latest));
    for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
        strncpy(
            s_latest[i].transport_status,
            "unavailable",
            sizeof(s_latest[i].transport_status) - 1
        );
        strncpy(
            s_latest[i].microphone_status,
            "unavailable",
            sizeof(s_latest[i].microphone_status) - 1
        );
        strncpy(
            s_latest[i].channel_presence,
            "no_samples",
            sizeof(s_latest[i].channel_presence) - 1
        );
    }

#if CONFIG_SP_MIC_BACKGROUND
    for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
        sp_bg_rms_hist_init(
            &s_bg_hist[i],
            s_bg_entries[i],
            EAR_BG_RMS_CAP,
            (uint32_t)CONFIG_SP_MIC_BACKGROUND_WINDOW_MS
        );
    }
    ESP_LOGI(
        TAG,
        "background RMS hist per-mic rings=%u window_ms=%lu cap=%lu boot_settle_ms=%lu",
        (unsigned)SP_MIC_COUNT_MAX,
        (unsigned long)CONFIG_SP_MIC_BACKGROUND_WINDOW_MS,
        (unsigned long)EAR_BG_RMS_CAP,
        (unsigned long)CONFIG_SP_MIC_BACKGROUND_BOOT_SETTLE_MS
    );
#endif

#if CONFIG_SP_MIC_PCM_RETAIN
    {
        s_pcm_cap = s_target_frames;
        s_pcm_retained_channels =
            (s_live_mic_count >= 1u && s_live_mic_count <= SP_MIC_COUNT_MAX)
                ? s_live_mic_count
                : 1u;
        memset(s_pcm, 0, sizeof(s_pcm));
        bool ok = true;
        for (uint8_t ch = 0; ch < s_pcm_retained_channels && ok; ++ch) {
            for (int b = 0; b < 2; ++b) {
                s_pcm[ch][b] = (int32_t *)heap_caps_malloc(
                    (size_t)s_pcm_cap * sizeof(int32_t),
                    MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
                );
                if (s_pcm[ch][b] == NULL) {
                    ok = false;
                    break;
                }
            }
        }
        if (!ok) {
            ESP_LOGE(
                TAG,
                "analysis PCM SPIRAM alloc failed cap=%lu ch=%u",
                (unsigned long)s_pcm_cap,
                (unsigned)s_pcm_retained_channels
            );
            for (uint8_t ch = 0; ch < SP_MIC_COUNT_MAX; ++ch) {
                for (int b = 0; b < 2; ++b) {
                    heap_caps_free(s_pcm[ch][b]);
                    s_pcm[ch][b] = NULL;
                }
            }
            s_pcm_ready = false;
            s_pcm_retained_channels = 0u;
        } else {
            s_pcm_ready = true;
            s_pcm_fill_idx = -1;
            sp_mic_window_slot_reset_pending();
            s_pcm_free_heap_after_init = (uint32_t)esp_get_free_heap_size();
            s_pcm_free_spiram_after_init =
                (uint32_t)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
            ESP_LOGI(
                TAG,
                "analysis PCM ready pcm_cap=%lu ch=%u bytes=%lu "
                "free_heap=%lu free_spiram=%lu",
                (unsigned long)s_pcm_cap,
                (unsigned)s_pcm_retained_channels,
                (unsigned long)sp_mic_pcm_bytes_total(),
                (unsigned long)s_pcm_free_heap_after_init,
                (unsigned long)s_pcm_free_spiram_after_init
            );
            if (s_pcm_ready_hook != NULL) {
                s_pcm_ready_hook((uint32_t)s_mic_cfg.sample_rate_hz);
            }
        }
    }
#endif

    esp_err_t err = init_i2s_rx();
    if (err != ESP_OK) {
        for (uint8_t i = 0; i < SP_MIC_COUNT_MAX; ++i) {
            strncpy(
                s_latest[i].transport_status,
                "error",
                sizeof(s_latest[i].transport_status) - 1
            );
            strncpy(
                s_latest[i].microphone_status,
                "unavailable",
                sizeof(s_latest[i].microphone_status) - 1
            );
        }
        sp_health_set_enricher(enrich_health);
        ESP_LOGE(TAG, "I2S init failed: %s", esp_err_to_name(err));
        return err;
    }

    sp_health_set_enricher(enrich_health);

#if CONFIG_SP_MIC_CAPTURE_DIAG
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(6, 1, 1)
    /* Cache driver metadata before capture starts. get_info takes the I2S read mutex. */
    for (uint8_t din = 0; din < s_open_din_count; ++din) {
        if (i2s_channel_get_info(s_rx[din], &s_capture_driver_info[din]) != ESP_OK) {
            s_capture_driver_info[din].mode_cfg = NULL;
        }
    }
#endif
    if (xTaskCreate(capture_diag_reporter, "sp_mic_diag", CAPTURE_DIAG_TASK_STACK,
                    NULL, tskIDLE_PRIORITY + 1, &s_capture_report_task) != pdPASS) {
        ESP_LOGW(TAG, "capture diagnostic reporter unavailable");
    }
#endif

    TaskHandle_t mic_task = NULL;
    BaseType_t ok =
        xTaskCreate(ear_mic_task, "sp_mic", EAR_MIC_TASK_STACK, NULL, 5, &mic_task);
    if (ok == pdPASS && mic_task != NULL) {
        sp_diag_register_task("sp_mic", mic_task);
    }
    if (ok != pdPASS) {
#if CONFIG_SP_MIC_CAPTURE_DIAG
        if (s_capture_report_task != NULL) {
            vTaskDelete(s_capture_report_task);
            s_capture_report_task = NULL;
        }
#endif
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}
