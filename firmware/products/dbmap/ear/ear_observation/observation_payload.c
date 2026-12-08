#include "dbmap_observation_payload.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"

#if defined(ESP_PLATFORM)
#include "esp_heap_caps.h"
#include "esp_memory_utils.h"
#include "sdkconfig.h"
#endif

static dbmap_observation_json_alloc_t s_json_alloc;

void dbmap_observation_json_alloc_last(dbmap_observation_json_alloc_t *out)
{
    if (out != NULL) {
        *out = s_json_alloc;
    }
}

static void json_heap_sample(uint32_t *internal_free, uint32_t *spiram_free)
{
#if defined(ESP_PLATFORM)
    *internal_free = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
    *spiram_free = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
#else
    *internal_free = 0u;
    *spiram_free = 0u;
#endif
}

/**
 * Serialized body only. On device, print into a PSRAM buffer sized for the
 * body. If that allocation or the bounded print fails, use cJSON's printer
 * once. Host builds always use cJSON's printer so installed allocator hooks
 * still own the buffer. A successful print is not copied again.
 */
static int add_mic_levels(cJSON *acoustic, const ear_mic_levels_interval_t *levels)
{
    cJSON *object;
    cJSON *mics;
    uint8_t i;

    if (acoustic == NULL || levels == NULL || levels->microphone_count < 1u
        || levels->microphone_count > EAR_MIC_LEVELS_MAX) {
        return 0;
    }
    object = cJSON_AddObjectToObject(acoustic, "channels");
    if (object == NULL
        || cJSON_AddStringToObject(object, "schema", "ear_mic_levels_v1") == NULL
        || cJSON_AddNumberToObject(object, "version", 1) == NULL
        || cJSON_AddStringToObject(
               object, "coverage", ear_mic_levels_coverage_name(levels->coverage)
           ) == NULL
        || cJSON_AddNumberToObject(object, "window_count", (double)levels->window_count)
               == NULL) {
        return 0;
    }
    if (levels->has_span) {
        if (cJSON_AddNumberToObject(
                object, "first_window_end_mono_us", (double)levels->first_window_end_mono_us
            ) == NULL
            || cJSON_AddNumberToObject(
                   object,
                   "last_window_end_mono_us",
                   (double)levels->last_window_end_mono_us
               ) == NULL) {
            return 0;
        }
    } else if (cJSON_AddNullToObject(object, "first_window_end_mono_us") == NULL
               || cJSON_AddNullToObject(object, "last_window_end_mono_us") == NULL) {
        return 0;
    }
    mics = cJSON_AddArrayToObject(object, "microphones");
    if (mics == NULL) {
        return 0;
    }
    for (i = 0; i < levels->microphone_count; ++i) {
        const ear_mic_level_channel_t *ch = &levels->microphones[i];
        cJSON *item = cJSON_CreateObject();
        if (item == NULL) {
            return 0;
        }
        cJSON_AddNumberToObject(item, "index", (double)ch->index);
        cJSON_AddNumberToObject(item, "valid_window_count", (double)ch->valid_window_count);
        cJSON_AddNumberToObject(item, "invalid_window_count", (double)ch->invalid_window_count);
        cJSON_AddNumberToObject(item, "valid_sample_count", (double)ch->valid_sample_count);
        cJSON_AddNumberToObject(item, "clipped_window_count", (double)ch->clipped_window_count);
        if (ch->has_levels) {
            cJSON_AddNumberToObject(item, "rms_dbfs", (double)ch->rms_dbfs);
            cJSON_AddNumberToObject(item, "peak_dbfs", (double)ch->peak_dbfs);
        } else if (cJSON_AddNullToObject(item, "rms_dbfs") == NULL
                   || cJSON_AddNullToObject(item, "peak_dbfs") == NULL) {
            cJSON_Delete(item);
            return 0;
        }
        cJSON_AddItemToArray(mics, item);
    }
    return 1;
}

static char *print_observation_json(cJSON *root)
{
    json_heap_sample(
        &s_json_alloc.internal_free_before,
        &s_json_alloc.spiram_free_before
    );
    s_json_alloc.external = 0u;
    s_json_alloc.fallback = 0u;
    s_json_alloc.bytes = 0u;

#if defined(ESP_PLATFORM) && defined(CONFIG_SPIRAM)
    static const int k_sizes[] = {4096, 8192, 16384};
    for (size_t i = 0u; i < sizeof(k_sizes) / sizeof(k_sizes[0]); i++) {
        char *buf = heap_caps_malloc(
            (size_t)k_sizes[i],
            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
        );
        if (buf == NULL) {
            s_json_alloc.psram_alloc_fail++;
            break;
        }
        if (cJSON_PrintPreallocated(root, buf, k_sizes[i], false)) {
            s_json_alloc.bytes = (uint32_t)strlen(buf);
            s_json_alloc.external = esp_ptr_external_ram(buf) ? 1u : 0u;
            json_heap_sample(
                &s_json_alloc.internal_free_after,
                &s_json_alloc.spiram_free_after
            );
            return buf;
        }
        free(buf);
    }
    s_json_alloc.fallback = 1u;
#endif

    char *fallback = cJSON_PrintUnformatted(root);
    if (fallback != NULL) {
        s_json_alloc.bytes = (uint32_t)strlen(fallback);
    }
    json_heap_sample(
        &s_json_alloc.internal_free_after,
        &s_json_alloc.spiram_free_after
    );
    return fallback;
}

static bool timing_quality_ok(const char *q)
{
    return q != NULL
        && (strcmp(q, "synchronized") == 0 || strcmp(q, "estimated") == 0
            || strcmp(q, "unsynchronized") == 0);
}

static bool emission_kind_ok(const char *k)
{
    return k != NULL
        && (strcmp(k, "start") == 0 || strcmp(k, "periodic") == 0
            || strcmp(k, "end") == 0 || strcmp(k, "complete") == 0);
}

static bool termination_reason_ok(const char *r)
{
    return r != NULL
        && (strcmp(r, "natural") == 0 || strcmp(r, "invalid_hold") == 0
            || strcmp(r, "ota_reboot") == 0);
}

static bool kind_requires_termination(const char *k)
{
    return k != NULL && (strcmp(k, "end") == 0 || strcmp(k, "complete") == 0);
}

static cJSON *json_float_or_null(bool has, double value)
{
    return has ? cJSON_CreateNumber(value) : cJSON_CreateNull();
}

static cJSON *build_mean_stdev_object(bool has_mean, double mean, bool has_stdev, double stdev)
{
    cJSON *o = cJSON_CreateObject();
    if (o == NULL) {
        return NULL;
    }
    if (!cJSON_AddItemToObject(o, "mean", json_float_or_null(has_mean, mean))) {
        cJSON_Delete(o);
        return NULL;
    }
    if (!cJSON_AddItemToObject(o, "stdev", json_float_or_null(has_stdev, stdev))) {
        cJSON_Delete(o);
        return NULL;
    }
    return o;
}

static cJSON *build_signature_object(const dbmap_l1_interval_t *iv)
{
    if (iv == NULL) {
        return NULL;
    }
    cJSON *s = cJSON_CreateObject();
    if (s == NULL) {
        return NULL;
    }
    cJSON_AddStringToObject(s, "schema", "l1");
    cJSON_AddNumberToObject(s, "version", DBMAP_L1_MEASUREMENT_VERSION);
    cJSON_AddNumberToObject(s, "sample_rate_hz", (double)iv->sample_rate_hz);
    cJSON_AddNumberToObject(s, "analysis_window_ms", (double)iv->analysis_window_ms);
    cJSON_AddNumberToObject(s, "fft_size", (double)iv->fft_size);
    cJSON_AddNumberToObject(s, "freq_min_hz", (double)iv->freq_min_hz);
    cJSON_AddNumberToObject(s, "freq_max_hz", (double)iv->freq_max_hz);
    cJSON_AddNumberToObject(s, "window_count", (double)iv->window_count);
    cJSON_AddNumberToObject(s, "invalid_window_count", (double)iv->invalid_window_count);

    const bool has_stdev = iv->has_stdev;
    cJSON *centroid = build_mean_stdev_object(
        iv->has_centroid, iv->centroid_mean_hz, has_stdev && iv->has_centroid, iv->centroid_stdev_hz
    );
    cJSON *bandwidth = build_mean_stdev_object(
        iv->has_bandwidth, iv->bandwidth_mean_hz, has_stdev && iv->has_bandwidth, iv->bandwidth_stdev_hz
    );
    cJSON *dominant = build_mean_stdev_object(
        iv->has_dominant, iv->dominant_mean_hz, has_stdev && iv->has_dominant, iv->dominant_stdev_hz
    );
    cJSON *flatness = build_mean_stdev_object(
        iv->has_flatness, iv->flatness_mean, has_stdev && iv->has_flatness, iv->flatness_stdev
    );
    if (centroid == NULL || bandwidth == NULL || dominant == NULL || flatness == NULL) {
        cJSON_Delete(centroid);
        cJSON_Delete(bandwidth);
        cJSON_Delete(dominant);
        cJSON_Delete(flatness);
        cJSON_Delete(s);
        return NULL;
    }
    cJSON_AddItemToObject(s, "centroid_hz", centroid);
    cJSON_AddItemToObject(s, "bandwidth_hz", bandwidth);
    cJSON_AddItemToObject(s, "dominant_hz", dominant);
    cJSON_AddItemToObject(s, "flatness", flatness);
    return s;
}

static cJSON *build_l2_feature_object(
    uint32_t valid_count,
    bool has_mean,
    double mean,
    bool has_stdev,
    double stdev
)
{
    cJSON *o = cJSON_CreateObject();
    if (o == NULL) {
        return NULL;
    }
    cJSON_AddNumberToObject(o, "valid_count", (double)valid_count);
    if (!cJSON_AddItemToObject(o, "mean", json_float_or_null(has_mean, mean))) {
        cJSON_Delete(o);
        return NULL;
    }
    if (!cJSON_AddItemToObject(o, "stdev", json_float_or_null(has_stdev, stdev))) {
        cJSON_Delete(o);
        return NULL;
    }
    return o;
}

static cJSON *build_dynamics_object(const dbmap_l2_interval_t *iv)
{
    if (iv == NULL) {
        return NULL;
    }
    cJSON *d = cJSON_CreateObject();
    if (d == NULL) {
        return NULL;
    }
    cJSON_AddStringToObject(d, "schema", "l2");
    cJSON_AddNumberToObject(d, "version", DBMAP_L2_MEASUREMENT_VERSION);
    cJSON_AddNumberToObject(d, "sample_rate_hz", (double)iv->sample_rate_hz);
    cJSON_AddNumberToObject(d, "analysis_window_ms", (double)iv->analysis_window_ms);
    cJSON_AddNumberToObject(d, "fft_size", (double)iv->fft_size);
    cJSON_AddNumberToObject(d, "freq_min_hz", (double)iv->freq_min_hz);
    cJSON_AddNumberToObject(d, "freq_max_hz", (double)iv->freq_max_hz);
    cJSON_AddNumberToObject(d, "frame_hop_samples", (double)iv->frame_hop_samples);
    cJSON_AddNumberToObject(d, "window_count", (double)iv->window_count);
    cJSON_AddNumberToObject(d, "invalid_window_count", (double)iv->invalid_window_count);
    cJSON_AddBoolToObject(d, "history_overflow", iv->history_overflow);

    cJSON *flux = build_l2_feature_object(
        iv->spectral_flux_valid_count,
        iv->has_spectral_flux_mean,
        (double)iv->spectral_flux_mean,
        iv->has_spectral_flux_stdev,
        (double)iv->spectral_flux_stdev
    );
    cJSON *env = build_l2_feature_object(
        iv->envelope_cv_valid_count,
        iv->has_envelope_cv_mean,
        (double)iv->envelope_cv_mean,
        iv->has_envelope_cv_stdev,
        (double)iv->envelope_cv_stdev
    );
    cJSON *delta = build_l2_feature_object(
        iv->dominant_delta_valid_count,
        iv->has_dominant_delta_mean,
        (double)iv->dominant_delta_mean_hz,
        iv->has_dominant_delta_stdev,
        (double)iv->dominant_delta_stdev_hz
    );
    if (flux == NULL || env == NULL || delta == NULL) {
        cJSON_Delete(flux);
        cJSON_Delete(env);
        cJSON_Delete(delta);
        cJSON_Delete(d);
        return NULL;
    }
    cJSON_AddItemToObject(d, "spectral_flux", flux);
    cJSON_AddItemToObject(d, "envelope_cv", env);
    cJSON_AddItemToObject(d, "dominant_delta_hz", delta);
    return d;
}

static cJSON *build_measurements_object(const dbmap_l0_interval_t *iv)
{
    if (iv == NULL) {
        return NULL;
    }

    cJSON *m = cJSON_CreateObject();
    if (m == NULL) {
        return NULL;
    }

    cJSON_AddStringToObject(m, "schema", "l0");
    cJSON_AddNumberToObject(m, "version", DBMAP_L0_MEASUREMENT_VERSION);
    cJSON_AddNumberToObject(m, "band_plan_version", DBMAP_L0_BAND_PLAN_VERSION);
    cJSON_AddNumberToObject(m, "crest_threshold_version", DBMAP_L0_CREST_THRESHOLD_VERSION);
    cJSON_AddNumberToObject(m, "crest_threshold_db", (double)DBMAP_L0_CREST_THRESHOLD_DB);
    cJSON_AddNumberToObject(m, "mic_index", (double)iv->mic_index);
    cJSON_AddNumberToObject(m, "sample_rate_hz", (double)iv->sample_rate_hz);
    cJSON_AddNumberToObject(m, "analysis_window_ms", (double)iv->analysis_window_ms);
    cJSON_AddNumberToObject(m, "window_count", (double)iv->window_count);
    cJSON_AddNumberToObject(m, "clipped_window_count", (double)iv->clipped_window_count);
    cJSON_AddNumberToObject(m, "n_crest", (double)iv->n_crest);

    cJSON *rms = cJSON_CreateObject();
    if (rms == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    if (iv->has_rms_stats) {
        cJSON_AddNumberToObject(rms, "mean_dbfs", (double)iv->rms_mean_dbfs);
        cJSON_AddNumberToObject(rms, "min_dbfs", (double)iv->rms_min_dbfs);
        cJSON_AddNumberToObject(rms, "max_dbfs", (double)iv->rms_max_dbfs);
    } else {
        cJSON_AddNullToObject(rms, "mean_dbfs");
        cJSON_AddNullToObject(rms, "min_dbfs");
        cJSON_AddNullToObject(rms, "max_dbfs");
    }
    cJSON_AddItemToObject(m, "rms", rms);

    cJSON *bands = cJSON_CreateObject();
    cJSON *mean_arr = cJSON_CreateArray();
    cJSON *frac_arr = cJSON_CreateArray();
    if (bands == NULL || mean_arr == NULL || frac_arr == NULL) {
        cJSON_Delete(mean_arr);
        cJSON_Delete(frac_arr);
        cJSON_Delete(bands);
        cJSON_Delete(m);
        return NULL;
    }
    for (int b = 0; b < DBMAP_L0_BAND_COUNT; ++b) {
        if (iv->has_band_means) {
            cJSON_AddItemToArray(mean_arr, cJSON_CreateNumber((double)iv->band_mean_dbfs[b]));
        } else {
            cJSON_AddItemToArray(mean_arr, cJSON_CreateNull());
        }
        if (iv->has_band_fractions) {
            cJSON_AddItemToArray(frac_arr, cJSON_CreateNumber((double)iv->band_fraction[b]));
        } else {
            cJSON_AddItemToArray(frac_arr, cJSON_CreateNull());
        }
    }
    cJSON_AddItemToObject(bands, "mean_dbfs", mean_arr);
    cJSON_AddItemToObject(bands, "fraction", frac_arr);
    cJSON_AddItemToObject(m, "bands", bands);

    cJSON *hl = cJSON_CreateObject();
    if (hl == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    cJSON_AddItemToObject(hl, "mean_db", json_float_or_null(iv->has_hl_mean, (double)iv->hl_mean_db));
    cJSON_AddItemToObject(m, "hl", hl);

    cJSON *t1 = cJSON_CreateObject();
    if (t1 == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    if (iv->has_t1) {
        cJSON_AddNumberToObject(t1, "rms_stdev_db", (double)iv->rms_stdev_db);
        cJSON_AddNumberToObject(t1, "rms_range_db", (double)iv->rms_range_db);
    } else {
        cJSON_AddNullToObject(t1, "rms_stdev_db");
        cJSON_AddNullToObject(t1, "rms_range_db");
    }
    cJSON_AddItemToObject(m, "t1", t1);

    cJSON *t2 = cJSON_CreateObject();
    if (t2 == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    cJSON_AddItemToObject(
        t2, "rms_slope_db_per_s", json_float_or_null(iv->has_t2, (double)iv->rms_slope_db_per_s)
    );
    cJSON_AddItemToObject(m, "t2", t2);

    cJSON *t3 = cJSON_CreateObject();
    if (t3 == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    if (iv->has_t3) {
        cJSON_AddNumberToObject(t3, "crest_max_db", (double)iv->crest_max_db);
        cJSON_AddNumberToObject(t3, "high_crest_count", (double)iv->high_crest_count);
        cJSON_AddNumberToObject(t3, "high_crest_rate", (double)iv->high_crest_rate);
    } else {
        cJSON_AddNullToObject(t3, "crest_max_db");
        cJSON_AddNullToObject(t3, "high_crest_count");
        cJSON_AddNullToObject(t3, "high_crest_rate");
    }
    cJSON_AddItemToObject(m, "t3", t3);

    cJSON *t6 = cJSON_CreateObject();
    if (t6 == NULL) {
        cJSON_Delete(m);
        return NULL;
    }
    cJSON_AddItemToObject(
        t6, "hl_slope_db_per_s", json_float_or_null(iv->has_t6, (double)iv->hl_slope_db_per_s)
    );
    cJSON_AddItemToObject(m, "t6", t6);

    return m;
}

static const char *evidence_producer(uint16_t profile)
{
    return profile == AS_PROFILE_ID_AS001 ? "AS-001" : "AS-002";
}

static const char *window_quality(uint8_t quality)
{
    return quality == AE_QUALITY_DEGRADED ? "degraded" : "ok";
}

static double evidence_offset_ms(int64_t at_us, int64_t anchor_us)
{
    return (double)(at_us / 1000 - anchor_us / 1000);
}

static void add_window(cJSON *object, const ce_level_sample_t *sample, int64_t anchor_us)
{
    const int64_t start_us = sample->end_us - (int64_t)sample->duration_ms * 1000;
    cJSON_AddNumberToObject(object, "from_ms", evidence_offset_ms(start_us, anchor_us));
    cJSON_AddNumberToObject(object, "duration_ms", sample->duration_ms);
    cJSON_AddStringToObject(object, "quality", window_quality(sample->quality));
}

static bool add_admission(cJSON *evidence, const dbmap_observation_fields_t *fields)
{
    const ear_obs_promote_snapshot_t *snap = fields->admission;
    const int64_t anchor = fields->event_anchor_mono_us;
    const ce_level_history_t *history = &snap->history;
    cJSON *admission = cJSON_AddObjectToObject(evidence, "admission");
    if (admission == NULL) {
        return false;
    }
    char candidate_id[24];
    snprintf(candidate_id, sizeof(candidate_id), "%" PRIu64, snap->candidate_id);
    cJSON_AddStringToObject(admission, "candidate_id", candidate_id);
    cJSON_AddNumberToObject(admission, "created_ms", evidence_offset_ms(snap->created_mono_us, anchor));
    cJSON_AddNumberToObject(admission, "promoted_ms", evidence_offset_ms(snap->decision_mono_us, anchor));
    cJSON_AddNumberToObject(admission, "first_evidence_start_ms", evidence_offset_ms(history->first_start_us, anchor));
    cJSON_AddNumberToObject(admission, "last_evidence_end_ms", evidence_offset_ms(snap->qualifier.end_us, anchor));
    cJSON_AddNumberToObject(admission, "evidence_count", snap->evidence_count);
    cJSON_AddNumberToObject(admission, "gap_events", snap->gap_events);
    cJSON_AddNumberToObject(admission, "invalid_levels", history->invalid_levels);
    cJSON_AddNumberToObject(admission, "retention_omitted", history->omitted);
    const uint8_t omitted = fields->omit_tail_levels < history->count
                                ? fields->omit_tail_levels : history->count;
    cJSON_AddNumberToObject(admission, "payload_omitted", omitted);
    cJSON *qualifier = cJSON_AddObjectToObject(admission, "qualifier");
    cJSON *levels = cJSON_AddArrayToObject(admission, "levels");
    if (qualifier == NULL || levels == NULL) {
        return false;
    }
    cJSON_AddStringToObject(qualifier, "producer", evidence_producer(snap->relevance_profile_id));
    cJSON_AddNumberToObject(qualifier, "window_seq", snap->last_window_seq);
    add_window(qualifier, &snap->qualifier, anchor);
    if (snap->relevance_profile_id == AS_PROFILE_ID_AS001) {
        cJSON_AddNumberToObject(qualifier, "distance", snap->relevance_match_distance);
    } else if (snap->qualifier_streak > 0) {
        cJSON_AddNumberToObject(qualifier, "streak_windows", snap->qualifier_streak);
    }
    for (uint8_t i = 0u; i < history->count; i++) {
        /* Trim oldest tail detail first, preserving the first sample if possible. */
        if (omitted == history->count || (i > 0u && i <= omitted)) {
            continue;
        }
        cJSON *sample = cJSON_CreateObject();
        if (sample == NULL) {
            return false;
        }
        cJSON_AddItemToArray(levels, sample);
        add_window(sample, &history->levels[i], anchor);
        cJSON_AddNumberToObject(sample, "rms_dbfs", history->levels[i].rms_dbfs);
    }
    return true;
}

static bool add_coverage(cJSON *evidence, const dbmap_observation_fields_t *fields)
{
    const ear_obs_binding_view_t *binding = fields->evidence_binding;
    const ce_evidence_summary_t *summary = &binding->coverage;
    const bool final = strcmp(fields->emission_kind, "end") == 0;
    const ce_evidence_result_t *result = final ? &summary->representative : &summary->latest;
    const bool usable = result->outcome != CE_SUPPORT_UNAVAILABLE
                        && (final || binding->coverage_fresh);
    const uint32_t eligible = final ? summary->eligible : (usable ? 1u : 0u);
    const uint32_t supporting = final ? summary->supporting
        : (usable && result->outcome == CE_SUPPORT_POSITIVE ? 1u : 0u);
    const bool leaf = fields->assessment != NULL && fields->assessment->n_nodes > 1u;
    const char *status = eligible == 0u ? "unavailable"
                         : supporting == 0u ? "non_supporting"
                         : leaf ? "supported" : "insufficient";
    cJSON *coverage = cJSON_AddArrayToObject(evidence, "coverage");
    cJSON *entry = cJSON_CreateObject();
    if (coverage == NULL || entry == NULL) {
        cJSON_Delete(entry);
        return false;
    }
    cJSON_AddItemToArray(coverage, entry);
    cJSON_AddStringToObject(entry, "producer", evidence_producer(binding->evidence_profile));
    cJSON_AddStringToObject(entry, "scope", final ? "observation" : "current");
    cJSON_AddStringToObject(entry, "association", "candidate_owned");
    cJSON_AddStringToObject(entry, "status", status);
    cJSON_AddNumberToObject(entry, "eligible_windows", eligible);
    cJSON_AddNumberToObject(entry, "supporting_windows", supporting);
    if (eligible > 0u) {
        const int64_t start = final ? summary->first_eligible_start_us
                                    : result->end_us - (int64_t)result->duration_ms * 1000;
        const int64_t end = final ? summary->last_eligible_end_us : result->end_us;
        cJSON_AddNumberToObject(entry, "first_input_offset_ms", evidence_offset_ms(start, fields->event_anchor_mono_us));
        cJSON_AddNumberToObject(entry, "last_input_offset_ms", evidence_offset_ms(end, fields->event_anchor_mono_us));
    }
    if (eligible == 0u) {
        const char *reason = "missing";
        if (!final && result->outcome != CE_SUPPORT_UNAVAILABLE) {
            reason = "stale";
        } else if (!final && result->quality == AE_QUALITY_INVALID) {
            reason = "invalid";
        }
        cJSON_AddStringToObject(entry, "unavailable_reason", reason);
    }
    if (result->seq != 0u && result->outcome != CE_SUPPORT_UNAVAILABLE) {
        cJSON *ref = cJSON_AddObjectToObject(entry, "representative");
        if (ref == NULL) {
            return false;
        }
        char id[16];
        snprintf(id, sizeof(id), "%" PRIu32, result->seq);
        const int64_t start = result->end_us - (int64_t)result->duration_ms * 1000;
        cJSON_AddStringToObject(ref, "result_id", id);
        cJSON_AddNumberToObject(ref, "input_start_offset_ms", evidence_offset_ms(start, fields->event_anchor_mono_us));
        cJSON_AddNumberToObject(ref, "input_end_offset_ms", evidence_offset_ms(result->end_us, fields->event_anchor_mono_us));
        if (result->available_us >= result->end_us && result->available_us > 0) {
            cJSON_AddNumberToObject(ref, "available_offset_ms", evidence_offset_ms(result->available_us, fields->event_anchor_mono_us));
        }
        cJSON_AddStringToObject(ref, "validity",
            result->quality == AE_QUALITY_DEGRADED ? "degraded" : "usable");
    }
    return true;
}

char *dbmap_observation_build_json(const dbmap_observation_fields_t *fields)
{
    if (fields == NULL || fields->observation_id == NULL || fields->node_id == NULL ||
        fields->event_time_utc == NULL || fields->timing_quality == NULL ||
        fields->emission_kind == NULL) {
        return NULL;
    }
    if (fields->observation_id[0] == '\0' || fields->node_id[0] == '\0' ||
        fields->event_time_utc[0] == '\0' || !timing_quality_ok(fields->timing_quality) ||
        !emission_kind_ok(fields->emission_kind)) {
        return NULL;
    }
    if (fields->capture_timestamp_monotonic_us < 0 || fields->timestamp_uncertainty_ms < 0.0 ||
        fields->interval_duration_ms < 0.0 ||
        (!fields->episode_duration_unknown && fields->episode_duration_ms < 0.0)) {
        return NULL;
    }
    if (fields->emit_acoustic_start && fields->acoustic_start_known
        && (fields->acoustic_start_utc == NULL || fields->acoustic_start_utc[0] == '\0')) {
        return NULL;
    }
    if (fields->has_signal_level_dbfs && fields->signal_level_dbfs > 0.0) {
        return NULL;
    }
    if (fields->measurements == NULL) {
        return NULL;
    }

    if (kind_requires_termination(fields->emission_kind)) {
        if (!termination_reason_ok(fields->termination_reason)) {
            return NULL;
        }
    } else if (fields->termination_reason != NULL) {
        return NULL;
    }

    cJSON *root = cJSON_CreateObject();
    if (root == NULL) {
        return NULL;
    }

    cJSON_AddNumberToObject(root, "protocol_version", 1);
    cJSON_AddStringToObject(root, "message_type", "observation");

    cJSON *identity = cJSON_CreateObject();
    if (identity == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_AddStringToObject(identity, "observation_id", fields->observation_id);
    cJSON_AddStringToObject(identity, "node_id", fields->node_id);
    cJSON_AddStringToObject(
        identity, "hub_id", (fields->hub_id != NULL) ? fields->hub_id : ""
    );
    cJSON_AddNumberToObject(identity, "sequence_number", (double)fields->sequence_number);
    cJSON_AddItemToObject(root, "identity", identity);

    cJSON *context = cJSON_CreateObject();
    if (context == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_AddStringToObject(context, "event_time_utc", fields->event_time_utc);
    if (fields->report_generated_time_utc != NULL) {
        cJSON_AddStringToObject(context, "report_generated_time_utc", fields->report_generated_time_utc);
    }
    cJSON_AddNumberToObject(
        context,
        "capture_timestamp_monotonic_us",
        (double)fields->capture_timestamp_monotonic_us
    );
    cJSON_AddStringToObject(context, "timing_quality", fields->timing_quality);
    if (fields->has_clock_offset_ms) {
        cJSON_AddNumberToObject(context, "clock_offset_ms", fields->clock_offset_ms);
    } else {
        cJSON_AddNullToObject(context, "clock_offset_ms");
    }
    cJSON_AddNumberToObject(context, "timestamp_uncertainty_ms", fields->timestamp_uncertainty_ms);
    cJSON_AddNumberToObject(context, "interval_duration_ms", fields->interval_duration_ms);
    if (fields->episode_duration_unknown) {
        cJSON_AddNullToObject(context, "episode_duration_ms");
    } else {
        cJSON_AddNumberToObject(context, "episode_duration_ms", fields->episode_duration_ms);
    }
    if (fields->emit_acoustic_start) {
        if (fields->acoustic_start_known) {
            cJSON_AddStringToObject(context, "acoustic_start_utc", fields->acoustic_start_utc);
        } else {
            cJSON_AddNullToObject(context, "acoustic_start_utc");
        }
    }
    cJSON_AddStringToObject(context, "emission_kind", fields->emission_kind);
    if (fields->termination_reason != NULL) {
        cJSON_AddStringToObject(context, "termination_reason", fields->termination_reason);
    }
    if (fields->origin != NULL && fields->origin[0] != '\0') {
        cJSON_AddStringToObject(context, "origin", fields->origin);
    }
    cJSON_AddItemToObject(root, "context", context);

    cJSON *acoustic = cJSON_CreateObject();
    if (acoustic == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    if (fields->has_signal_level_dbfs) {
        cJSON_AddNumberToObject(acoustic, "signal_level_dbfs", fields->signal_level_dbfs);
    } else {
        cJSON_AddNullToObject(acoustic, "signal_level_dbfs");
    }
    cJSON *meas = build_measurements_object(fields->measurements);
    if (meas == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_AddItemToObject(acoustic, "measurements", meas);
    if (fields->signature == NULL) {
        cJSON_AddNullToObject(acoustic, "signature");
    } else {
        cJSON *sig = build_signature_object(fields->signature);
        if (sig == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        cJSON_AddItemToObject(acoustic, "signature", sig);
    }
    if (fields->dynamics == NULL) {
        cJSON_AddNullToObject(acoustic, "dynamics");
    } else {
        cJSON *dyn = build_dynamics_object(fields->dynamics);
        if (dyn == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        cJSON_AddItemToObject(acoustic, "dynamics", dyn);
    }
    cJSON_AddNullToObject(acoustic, "classification");
    if (fields->assessment != NULL && fields->assessment->present
        && fields->assessment->n_nodes > 0u
        && fields->assessment->n_nodes <= EAR_CLS_PATH_MAX_NODES) {
        cJSON *assessment = cJSON_CreateObject();
        if (assessment == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        cJSON_AddStringToObject(assessment, "schema", "ear_hyp_v2");
        cJSON_AddNumberToObject(assessment, "version", 1);
        cJSON *path = cJSON_CreateArray();
        if (path == NULL) {
            cJSON_Delete(assessment);
            cJSON_Delete(root);
            return NULL;
        }
        for (uint8_t i = 0u; i < fields->assessment->n_nodes; i++) {
            const ear_cls_path_node_wire_t *node = &fields->assessment->nodes[i];
            if (node->id[0] == '\0') {
                cJSON_Delete(path);
                cJSON_Delete(assessment);
                cJSON_Delete(root);
                return NULL;
            }
            cJSON *item = cJSON_CreateObject();
            if (item == NULL) {
                cJSON_Delete(path);
                cJSON_Delete(assessment);
                cJSON_Delete(root);
                return NULL;
            }
            cJSON_AddStringToObject(item, "id", node->id);
            cJSON_AddNumberToObject(item, "confidence", (double)node->confidence);
            cJSON_AddItemToArray(path, item);
        }
        cJSON_AddItemToObject(assessment, "path", path);
        cJSON_AddItemToObject(acoustic, "assessment", assessment);
    }
    cJSON_AddItemToObject(root, "acoustic", acoustic);
    const bool admission = fields->admission != NULL && fields->admission->qualifier.duration_ms > 0u;
    const bool coverage = fields->evidence_binding != NULL && fields->evidence_binding->evidence_profile != 0u;
    if (admission || coverage) {
        cJSON *evidence = cJSON_AddObjectToObject(acoustic, "evidence");
        if (evidence == NULL
            || cJSON_AddStringToObject(evidence, "schema", "ear_ev_v2") == NULL
            || cJSON_AddNumberToObject(evidence, "version", 2) == NULL
            || (admission && !add_admission(evidence, fields))
            || (coverage && !add_coverage(evidence, fields))) {
            cJSON_Delete(root);
            return NULL;
        }
    }
    if (fields->mic_levels != NULL && !add_mic_levels(acoustic, fields->mic_levels)) {
        cJSON_Delete(root);
        return NULL;
    }

    cJSON *spatial = cJSON_CreateObject();
    if (spatial == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_AddNullToObject(spatial, "bearing");
    cJSON_AddNullToObject(spatial, "position");
    cJSON_AddItemToObject(root, "spatial", spatial);

    char *out = print_observation_json(root);
    cJSON_Delete(root);
    return out;
}
