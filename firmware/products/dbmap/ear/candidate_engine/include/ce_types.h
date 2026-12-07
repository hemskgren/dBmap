/**
 * Candidate Engine v1 — acoustic-signature tracking (not Observations).
 * Audio-signature-specific in this design (§0 principle 5).
 */
#pragma once

#include "ae_types.h"
#include "as_profile.h"

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    AE_CAND_NASCENT = 0,
    AE_CAND_ACTIVE = 1,
    AE_CAND_COASTING = 2,
    AE_CAND_PROMOTED = 3,
    AE_CAND_REJECTED = 4,
    AE_CAND_EXPIRED = 5,
} ae_cand_state_t;

#define CE_LEVEL_HISTORY_CAP 9u

typedef struct {
    int64_t end_us;
    float rms_dbfs;
    uint16_t duration_ms;
    uint8_t quality;
} ce_level_sample_t;

typedef struct {
    /**
     * Start of the first evidence window associated with this candidate
     * (window_end - duration), in monotonic microseconds. Set once.
     *
     * An invalid level sample (non-finite RMS, RMS above 0 dBFS, or a
     * zero-duration window) does not clear this instant. Later gap_events
     * do not move it. It is not candidate creation (that window's end) and
     * not promotion. A zero-duration first window collapses this value onto
     * creation time; that is not a measured window start. Zero means unset.
     * The span to the latest evidence end includes gaps and is not
     * continuous coverage.
     */
    int64_t first_start_us;
    ce_level_sample_t levels[CE_LEVEL_HISTORY_CAP];
    uint32_t invalid_levels;
    uint32_t omitted;
    uint8_t count;
} ce_level_history_t;

typedef enum {
    CE_SUPPORT_UNAVAILABLE = 0,
    CE_SUPPORT_NEGATIVE,
    CE_SUPPORT_POSITIVE,
} ce_support_t;

typedef struct {
    int64_t end_us;
    int64_t available_us;
    uint32_t seq;
    uint32_t duration_ms;
    float score;
    float leaf_score;
    uint8_t quality;
    ce_support_t outcome;
} ce_evidence_result_t;

typedef struct {
    ce_evidence_result_t latest;
    ce_evidence_result_t representative;
    int64_t first_eligible_start_us;
    int64_t last_eligible_end_us;
    uint32_t eligible;
    uint32_t supporting;
    uint32_t run;
    uint32_t longest_run;
} ce_evidence_summary_t;

typedef struct {
    uint64_t candidate_id;
    ae_cand_state_t state;
    int64_t created_mono_us;
    int64_t last_evidence_mono_us;
    int64_t last_update_mono_us;
    uint32_t evidence_count;
    uint32_t coast_windows;      /* Transport/quality gap steps only. */
    uint32_t valid_miss_windows; /* Usable windows since the last hard match. */
    float confidence;
    uint8_t quality_summary;
    uint32_t last_window_seq;
    float ema_rms_dbfs;
    /** Absolute band EMA (dBFS); identity distance uses shape relative to RMS. */
    float band_ema[AE_BAND_COUNT];
    /**
     * Spectral EMA — only valid when spectral_ema_valid. Missing/invalid
     * spectral input must not be treated as zero evidence.
     */
    float ema_dominant_hz;
    float ema_flatness;
    float ema_centroid_hz;
    bool spectral_ema_valid;
    /**
     * Pair ΔRMS EMA (mic0−mic1 dB) — stereo asymmetry cue only, not DoA/TDOA.
     * Valid only when pair_ema_valid.
     */
    float ema_delta_rms_db;
    bool pair_ema_valid;
    uint8_t mic_mask_seen;
    bool in_use;
    /**
     * Set when CE_PROMOTION_ENTER is issued; cleared when CE_PROMOTION_EXIT is
     * issued. Survives PROMOTED → COASTING so expiry still notifies the bridge.
     */
    bool promotion_entered;
    /**
     * Promotion association generation assigned at CE_PROMOTION_ENTER from
     * ce_engine_t.next_promotion_gen (engine-monotonic, never zero after the
     * first ENTER). Preserved on the EXIT callback payload — emit_exit invokes
     * the callback before clearing promotion_entered and does not clear this
     * field until slot_clear. Rematch without a new ENTER does not bump it.
     * Consumers must match this on EXIT so a delayed EXIT cannot affect a
     * newer association that reused the same candidate_id after slot clear.
     * Zero means "unset" (never ENTER'd, or synthetic payload without gen).
     */
    uint32_t promotion_gen;
    /**
     * Times a sequence discontinuity or GAP-quality signature was applied to
     * this slot. Not a fabricated timestamp; the signature's own
     * window_end_mono_us remains the evidence clock.
     */
    uint16_t gap_events;
    ce_level_history_t level_history;
    ce_level_sample_t last_window;
    ce_evidence_summary_t aircraft_evidence;
    ce_evidence_summary_t siren_evidence;
    uint32_t siren_producer_streak;
} ae_candidate_t;

/**
 * Classification annotation associated with a Candidate (workflow/classifier).
 * Not part of Stage 1 identity. Does not imply promotion or Observation.
 */
typedef struct {
    uint64_t candidate_id;
    bool valid;
    bool matched;
    uint16_t profile_id;
    as_acoustic_class_t acoustic_class;
    float distance;
    /**
     * Candidate gap_events at the time this annotation was written.
     * After a later GAP, gap_events advances and this annotation is stale
     * for product-relevance gating until a fresh workflow classification.
     */
    uint16_t gap_events_at_match;
} ce_classification_t;

typedef enum {
    CE_PROMOTION_ENTER = 0,
    CE_PROMOTION_EXIT = 1,
} ce_promotion_event_t;

typedef void (*ce_promotion_cb_t)(
    const ae_candidate_t *c,
    ce_promotion_event_t ev,
    void *ctx
);

#ifdef __cplusplus
}
#endif
