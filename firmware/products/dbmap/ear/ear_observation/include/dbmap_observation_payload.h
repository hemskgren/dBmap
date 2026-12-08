#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "dbmap_acoustic_l0.h"
#include "dbmap_acoustic_l1.h"
#include "dbmap_acoustic_l2.h"
#include "ear_mic_levels.h"
#include "ear_obs_manager.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Hierarchical Observation JSON (protocol_version 1).
 *
 * Sections: identity, context, acoustic, spatial.
 * emission_kind: "start" | "periodic" | "end" | "complete"
 * termination_reason required on end/complete; omit on start/periodic.
 */
typedef struct {
    /* identity */
    const char *observation_id;
    const char *node_id;
    const char *hub_id; /* may be empty → still emit string (possibly "") */
    uint32_t sequence_number;

    /* context */
    const char *event_time_utc;
    const char *report_generated_time_utc;
    int64_t event_anchor_mono_us;
    int64_t capture_timestamp_monotonic_us;
    const char *timing_quality;
    bool has_clock_offset_ms;
    double clock_offset_ms;
    double timestamp_uncertainty_ms;
    double interval_duration_ms;
    double episode_duration_ms;
    /**
     * When true, episode_duration_ms is omitted as a number and JSON null is
     * emitted. Used when the acoustic start is unknown, or a known start has
     * no non-negative elapsed time to this interval end.
     */
    bool episode_duration_unknown;
    /**
     * Normal Observation Manager reports set this. Critical Path and the
     * legacy RMS publisher leave it false so the field is omitted.
     * known false emits JSON null. known true requires acoustic_start_utc.
     */
    bool emit_acoustic_start;
    bool acoustic_start_known;
    const char *acoustic_start_utc;
    const char *emission_kind; /* required */
    /** Required for end/complete; NULL omits (invalid for those kinds). */
    const char *termination_reason;
    /**
     * Optional technical path mark. NULL omits the field (normal Observations).
     * Critical Path reports set "critical_path".
     */
    const char *origin;

    /* acoustic */
    bool has_signal_level_dbfs;
    double signal_level_dbfs; /* <= 0 when has_signal_level_dbfs */
    const dbmap_l0_interval_t *measurements; /* required when publishing L0 */
    /**
     * L1 signature: NULL → JSON null (L1 disabled).
     * Non-NULL → schema=l1 object (may be empty: window_count=0, null features).
     */
    const dbmap_l1_interval_t *signature;
    /**
     * L2 dynamics: NULL → JSON null (L2 publish disabled / not provided).
     * Non-NULL → schema=l2 object (may be empty or Option A overflow).
     */
    const dbmap_l2_interval_t *dynamics;
    /* classification always null on physical Ear path */
    /**
     * Optional EAR assessment (schema ear_hyp_v2). NULL omits the key.
     * Emits ordered path[] of {id, confidence}. Hub also accepts legacy
     * ear_hyp_v1; this builder emits v2 only.
     */
    const ear_cls_assessment_wire_t *assessment;
    const ear_obs_promote_snapshot_t *admission;
    const ear_obs_binding_view_t *evidence_binding;
    /**
     * Optional per-microphone interval levels. NULL omits acoustic.channels.
     * Legacy reports stay valid.
     */
    const ear_mic_levels_interval_t *mic_levels;
    uint8_t omit_tail_levels;

    /* spatial: bearing/position always null on physical Ear Stage 1 */
} dbmap_observation_fields_t;

/**
 * Build hierarchical Observation JSON (protocol_version 1).
 * Returns heap JSON (caller frees) or NULL on validation error.
 * On device the serialized body is allocated from PSRAM when that allocation
 * succeeds. The cJSON tree stays on the default allocator.
 */
char *dbmap_observation_build_json(const dbmap_observation_fields_t *fields);

/**
 * Last serialized body. Counters persist; heap fields are the last attempt.
 * external=1 means the returned buffer was in external RAM.
 * fallback=1 means PSRAM placement failed and the default printer was used.
 */
typedef struct {
    uint32_t bytes;
    uint32_t psram_alloc_fail;
    uint32_t internal_free_before;
    uint32_t internal_free_after;
    uint32_t spiram_free_before;
    uint32_t spiram_free_after;
    uint8_t external;
    uint8_t fallback;
} dbmap_observation_json_alloc_t;

void dbmap_observation_json_alloc_last(dbmap_observation_json_alloc_t *out);

#ifdef __cplusplus
}
#endif
