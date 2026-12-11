from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    field_validator,
    model_serializer,
    model_validator,
)
from sensor_platform.device_management.installation import InstallationMetadataBody


def normalize_chip_mac(value: str | None) -> str | None:
    if value is None:
        return None
    hex_digits = "".join(character for character in value if character.isalnum())
    if len(hex_digits) != 12 or any(
        character not in "0123456789abcdefABCDEF" for character in hex_digits
    ):
        raise ValueError("chip_mac must be a 12-digit hexadecimal MAC address")
    pairs = [hex_digits[index : index + 2].upper() for index in range(0, 12, 2)]
    return ":".join(pairs)


class CreateNodeRequest(BaseModel):
    node_type: Literal["ear", "output"] = "output"
    hardware_revision: str = "unknown"
    chip_mac: str | None = Field(default=None, max_length=32)
    chip_variant: str | None = Field(default=None, max_length=128)
    firmware_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    desired_firmware_version: str = ""
    desired_config_version: int = 0
    simulated: bool = False
    owner_type: Literal["user", "group"] | None = None
    owner_id: str | None = None
    replace_existing_chip_mac: bool = False

    management_source: Literal["local", "regional"] = "local"
    replaces_node_id: str | None = Field(default=None, max_length=64)

    @field_validator("chip_mac")
    @classmethod
    def validate_chip_mac(cls, value: str | None) -> str | None:
        return normalize_chip_mac(value)

    @field_validator("chip_variant")
    @classmethod
    def normalize_chip_variant(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) > 128:
            raise ValueError("chip_variant must be at most 128 characters")
        return normalized

    @model_validator(mode="after")
    def validate_creation_options(self) -> "CreateNodeRequest":
        if self.simulated and self.node_type != "ear":
            raise ValueError("only Ear nodes can be simulated")
        if (self.owner_type is None) != (self.owner_id is None):
            raise ValueError("owner_type and owner_id must be provided together")
        return self


class HardwareRevisionBody(BaseModel):
    hardware_revision: str = Field(min_length=1, max_length=128)

    @field_validator("hardware_revision")
    @classmethod
    def normalize_hardware_revision(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("hardware_revision must not be blank")
        return normalized


class RegistrationChipView(BaseModel):
    node_id: str
    node_type: str
    lifecycle_state: str
    provisioning_state: str
    management_source: str
    regional_hub_id: str | None
    owner_type: str | None
    owner_id: str | None


class RegistrationIdentityView(BaseModel):
    by_mac: RegistrationChipView | None
    by_reported_id: RegistrationChipView | None


class CreateNodeResponse(BaseModel):
    node_id: str
    bootstrap_token: str
    provisioning_state: str


class BootstrapTokenResponse(BaseModel):
    node_id: str
    bootstrap_token: str
    provisioning_state: str


class FirmwareSelectionBody(BaseModel):
    firmware_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
    )
    acknowledge_unverified_platform: bool = False
    allow_candidate: bool = False


class DeploymentAttemptCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    firmware_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
    )
    acknowledge_unverified_platform: bool = False
    allow_candidate: bool = False
    flasher_version: str | None = Field(default=None, min_length=1, max_length=64)


class DeploymentAttemptUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["in_progress", "succeeded", "failed", "unknown"]
    stage: Literal[
        "connecting",
        "erasing",
        "writing",
        "verifying",
        "completed",
        "failed",
        "unknown",
    ]
    progress_percent: int | None = Field(default=None, ge=0, le=100)
    failure_code: (
        Literal[
            "device_not_connected",
            "serial_connection_lost",
            "flash_failed",
            "cancelled",
            "browser_interrupted",
            "integrity_failed",
            "other",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def validate_attempt_state(self) -> "DeploymentAttemptUpdateBody":
        terminal_stages = {"completed", "failed", "unknown"}
        if self.status == "in_progress":
            if (
                self.stage in terminal_stages
                or self.progress_percent is None
                or self.failure_code
            ):
                raise ValueError(
                    "in-progress updates require a non-terminal stage and progress percentage"
                )
            if self.progress_percent >= 100:
                raise ValueError(
                    "in-progress deployment attempts cannot be 100 percent complete"
                )
        elif self.status == "succeeded":
            if (
                self.stage != "completed"
                or self.progress_percent != 100
                or self.failure_code
            ):
                raise ValueError(
                    "successful attempts require completed stage and 100 percent progress"
                )
        elif self.status == "failed":
            if self.stage != "failed" or self.failure_code is None:
                raise ValueError(
                    "failed attempts require failed stage and a failure code"
                )
            if self.progress_percent == 100:
                raise ValueError("failed attempts cannot report 100 percent completion")
        elif self.status == "unknown":
            if self.stage != "unknown" or self.failure_code is None:
                raise ValueError(
                    "unknown attempts require unknown stage and a failure code"
                )
            if self.progress_percent == 100:
                raise ValueError(
                    "unknown attempts cannot report 100 percent completion"
                )
        return self


class ProvisionRequest(BaseModel):
    bootstrap_token: str
    hardware_revision: str = "unknown"
    firmware_version: str = "0.0.0"
    mqtt_profile: Literal["local", "external"] | None = None


class MqttEndpoint(BaseModel):
    host: str
    port: int
    use_tls: bool
    username: str
    password: str
    keepalive_s: int = 30


class Topics(BaseModel):
    hello: str
    keepalive: str
    health: str
    status: str
    command: str
    ack: str
    config: str
    observation: str


class DeviceApiCredential(BaseModel):
    token: str


class ProvisionResponse(BaseModel):
    node_id: str
    node_type: str
    hub_id: str
    mqtt: MqttEndpoint
    topics: Topics
    device_api: DeviceApiCredential


class DeviceDesiredFirmware(BaseModel):
    node_id: str
    firmware_id: str
    firmware_version: str
    app_sha256: str = ""
    app_size_bytes: int = 0


class DeviceApiTokenResponse(BaseModel):
    node_id: str
    device_api_token: str


class DesiredStateBody(BaseModel):
    firmware_version: str = ""
    config_version: int = 0
    calibration_version: int = 0
    classifier_version: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


class NodeLifecycleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lifecycle_state: Literal["active", "deactivated"]


class OutputCommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol_version: Literal[1] = 1
    message_type: Literal["output-test"] | None = None
    action: Literal[
        "RELAY_1_ON",
        "RELAY_1_OFF",
        "AUDIO_PLAY_HTTPS",
        "AUDIO_PLAY_FILE",
        "AUDIO_STOP",
    ]
    duration_s: int | None = Field(default=None, ge=1, le=3600)
    url: str | None = Field(default=None, min_length=12, max_length=384)
    path: str | None = Field(default=None, min_length=1, max_length=192)
    action_type: Literal["output-test"] | None = None
    expires_at_utc: datetime | None = None

    @field_validator("expires_at_utc")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at_utc must include a timezone")
        return value.astimezone(UTC)

    @field_validator("url")
    @classmethod
    def require_https_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized.startswith("https://"):
            raise ValueError("url must be an https:// URL")
        return normalized

    @field_validator("path")
    @classmethod
    def normalize_audio_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized or ".." in normalized or "\x00" in normalized:
            raise ValueError(
                "path must be a relative media filename or /media/... path"
            )
        return normalized

    @model_validator(mode="after")
    def validate_command_fields(self) -> "OutputCommandBody":
        if self.action == "RELAY_1_ON":
            if self.duration_s is None:
                raise ValueError("RELAY_1_ON requires duration_s")
            if self.url is not None or self.path is not None:
                raise ValueError("RELAY_1_ON does not take url or path")
        elif self.action == "RELAY_1_OFF":
            if self.duration_s is not None:
                raise ValueError("RELAY_1_OFF does not take duration_s")
            if self.url is not None or self.path is not None:
                raise ValueError("RELAY_1_OFF does not take url or path")
        elif self.action == "AUDIO_PLAY_HTTPS":
            if self.url is None:
                raise ValueError("AUDIO_PLAY_HTTPS requires url")
            if self.duration_s is not None or self.path is not None:
                raise ValueError("AUDIO_PLAY_HTTPS does not take duration_s or path")
        elif self.action == "AUDIO_PLAY_FILE":
            if self.path is None:
                raise ValueError("AUDIO_PLAY_FILE requires path")
            if self.duration_s is not None or self.url is not None:
                raise ValueError("AUDIO_PLAY_FILE does not take duration_s or url")
        elif self.action == "AUDIO_STOP":
            if (
                self.duration_s is not None
                or self.url is not None
                or self.path is not None
            ):
                raise ValueError("AUDIO_STOP does not take duration_s, url, or path")
        if (
            self.action_type is not None
            and self.message_type is not None
            and self.action_type != self.message_type
        ):
            raise ValueError("action_type and message_type must match")
        message_type = self.message_type or self.action_type
        if message_type is not None and self.action != "RELAY_1_ON":
            raise ValueError("message_type is only valid for RELAY_1_ON")
        if message_type != self.message_type:
            return self.model_copy(update={"message_type": message_type})
        return self


class OutputCommandView(BaseModel):
    node_id: str
    topic: str
    action: str
    duration_s: int | None = None
    url: str | None = None
    path: str | None = None
    protocol_version: Literal[1] = 1
    message_type: str | None = None
    action_type: str | None = None
    expires_at_utc: datetime
    published: Literal[True] = True


class ObservationClassification(BaseModel):
    """L2 source hypothesis under acoustic.classification (may be null)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    classification_schema: Literal["l2"] = Field(default="l2", alias="schema")
    version: int = Field(default=1, ge=1)
    source_family: str | None = Field(default=None, min_length=1, max_length=64)
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    hints: dict[str, Any] = Field(default_factory=dict)


class ObservationBearing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deg: float = Field(ge=0, lt=360, allow_inf_nan=False)
    reference: Literal["node"] = "node"
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class ObservationIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: UUID
    node_id: str = Field(min_length=1, max_length=64)
    hub_id: str = Field(default="", max_length=64)
    sequence_number: int = Field(ge=0)
    # Optional physical/acoustic continuity across Observation report episodes.
    # Omitted or null on older firmware; Hub does not mint or manage tracks.
    track_id: UUID | None = None


class ObservationContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_time_utc: datetime
    report_generated_time_utc: AwareDatetime | None = None
    capture_timestamp_monotonic_us: int = Field(ge=0)
    timing_quality: Literal["synchronized", "estimated", "unsynchronized"]
    clock_offset_ms: float | None = Field(default=None, allow_inf_nan=False)
    timestamp_uncertainty_ms: float = Field(ge=0, allow_inf_nan=False)
    interval_duration_ms: float = Field(ge=0, allow_inf_nan=False)
    episode_duration_ms: float | None = Field(ge=0, allow_inf_nan=False)
    # Omitted: this report does not state acoustic-start knowledge.
    # JSON null: the publisher states that the acoustic start is unknown.
    # A timestamp: that UTC is the frozen candidate acoustic start.
    # Offset sign is not a firmware generation identifier.
    acoustic_start_utc: datetime | None = None
    emission_kind: Literal["start", "periodic", "end", "complete"]
    termination_reason: (
        Literal["natural", "invalid_hold", "ota_reboot", "report_rotation"] | None
    ) = None
    # Working Critical Path mark (ADR 0003). Omit/null on normal Observations.
    # Only known value accepted today; unknown strings reject via Literal.
    origin: Literal["critical_path"] | None = None

    @field_validator("report_generated_time_utc")
    @classmethod
    def normalize_generation_time(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    @field_validator("event_time_utc")
    @classmethod
    def require_timezone_and_normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("event_time_utc must include a timezone")
        return value.astimezone(UTC)

    @field_validator("acoustic_start_utc")
    @classmethod
    def normalize_acoustic_start(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("acoustic_start_utc must include a timezone")
        return value.astimezone(UTC)

    @model_serializer(mode="wrap")
    def omit_unstated_acoustic_start(self, serializer, _info):
        """Keep an omitted acoustic start omitted in JSON.

        A default of null would otherwise become an explicit unknown start
        on the next validation, including Hub list readback.
        """
        payload = serializer(self)
        if (
            isinstance(payload, dict)
            and "acoustic_start_utc" not in self.model_fields_set
        ):
            payload.pop("acoustic_start_utc", None)
        return payload

    @model_validator(mode="after")
    def couple_acoustic_start_and_episode(self):
        stated = "acoustic_start_utc" in self.model_fields_set
        if not stated:
            if self.episode_duration_ms is None:
                raise ValueError("episode_duration_ms is required unless acoustic start is stated")
            return self
        if self.acoustic_start_utc is None and self.episode_duration_ms is not None:
            raise ValueError("unknown acoustic start cannot carry an episode duration")
        return self


class ObservationSpatial(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bearing: ObservationBearing | None = None
    position: Any | None = None


class ObservationL0Rms(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mean_dbfs: float | None = Field(default=None, le=0, allow_inf_nan=False)
    min_dbfs: float | None = Field(default=None, le=0, allow_inf_nan=False)
    max_dbfs: float | None = Field(default=None, le=0, allow_inf_nan=False)


class ObservationL0Bands(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mean_dbfs: list[float | None] = Field(min_length=4, max_length=4)
    fraction: list[float | None] = Field(min_length=4, max_length=4)


class ObservationL0Hl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mean_db: float | None = Field(default=None, allow_inf_nan=False)


class ObservationL0T1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rms_stdev_db: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    rms_range_db: float | None = Field(default=None, allow_inf_nan=False)


class ObservationL0T2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rms_slope_db_per_s: float | None = Field(default=None, allow_inf_nan=False)


class ObservationL0T3(BaseModel):
    model_config = ConfigDict(extra="forbid")

    crest_max_db: float | None = Field(default=None, allow_inf_nan=False)
    high_crest_count: int | None = Field(default=None, ge=0)
    high_crest_rate: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class ObservationL0T6(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hl_slope_db_per_s: float | None = Field(default=None, allow_inf_nan=False)


class ObservationL0Measurements(BaseModel):
    """Combined-scene L0 aggregate (not per-source). Strict nested schema."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    measurement_schema: Literal["l0"] = Field(alias="schema")
    version: int = Field(ge=1)
    band_plan_version: int = Field(ge=1)
    crest_threshold_version: int = Field(ge=1)
    crest_threshold_db: float = Field(allow_inf_nan=False)
    mic_index: int = Field(ge=0)
    sample_rate_hz: int = Field(gt=0)
    analysis_window_ms: int = Field(gt=0)
    window_count: int = Field(ge=0)
    clipped_window_count: int = Field(ge=0)
    n_crest: int = Field(ge=0)
    rms: ObservationL0Rms
    bands: ObservationL0Bands
    hl: ObservationL0Hl
    t1: ObservationL0T1
    t2: ObservationL0T2
    t3: ObservationL0T3
    t6: ObservationL0T6


class ObservationL1FeatureStats(BaseModel):
    """Mean/stdev pair for one L1 scalar feature."""

    model_config = ConfigDict(extra="forbid")

    mean: float | None = Field(default=None, allow_inf_nan=False)
    stdev: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ObservationL1Signature(BaseModel):
    """Interval-scoped L1 Acoustic Signature (schema l1)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    signature_schema: Literal["l1"] = Field(alias="schema")
    version: int = Field(ge=1)
    sample_rate_hz: int = Field(gt=0)
    analysis_window_ms: int = Field(gt=0)
    fft_size: int = Field(gt=0)
    freq_min_hz: float = Field(ge=0, allow_inf_nan=False)
    freq_max_hz: float = Field(gt=0, allow_inf_nan=False)
    window_count: int = Field(ge=0)
    invalid_window_count: int = Field(ge=0)
    centroid_hz: ObservationL1FeatureStats
    bandwidth_hz: ObservationL1FeatureStats
    dominant_hz: ObservationL1FeatureStats
    flatness: ObservationL1FeatureStats


class ObservationL2FeatureStats(BaseModel):
    """One L2 dynamics feature: valid_count plus optional mean/stdev."""

    model_config = ConfigDict(extra="forbid")

    valid_count: int = Field(ge=0)
    mean: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    stdev: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_count_null_rules(self) -> "ObservationL2FeatureStats":
        if self.valid_count == 0:
            if self.mean is not None or self.stdev is not None:
                raise ValueError(
                    "mean and stdev must be null when valid_count is 0"
                )
            return self
        if self.mean is None:
            raise ValueError("mean is required when valid_count >= 1")
        if self.valid_count == 1:
            if self.stdev is not None:
                raise ValueError("stdev must be null when valid_count is 1")
        elif self.stdev is None:
            raise ValueError("stdev is required when valid_count >= 2")
        return self


class ObservationL2Dynamics(BaseModel):
    """Interval-scoped L2 Acoustic Dynamics (schema l2, contract version 1 only)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    dynamics_schema: Literal["l2"] = Field(alias="schema")
    version: Literal[1]
    sample_rate_hz: int = Field(gt=0)
    analysis_window_ms: int = Field(gt=0)
    fft_size: int = Field(gt=0)
    freq_min_hz: float = Field(ge=0, allow_inf_nan=False)
    freq_max_hz: float = Field(gt=0, allow_inf_nan=False)
    frame_hop_samples: int = Field(gt=0)
    window_count: int = Field(ge=0)
    invalid_window_count: int = Field(ge=0)
    history_overflow: bool
    spectral_flux: ObservationL2FeatureStats
    envelope_cv: ObservationL2FeatureStats
    dominant_delta_hz: ObservationL2FeatureStats

    @model_validator(mode="after")
    def overflow_option_a(self) -> "ObservationL2Dynamics":
        if not self.history_overflow:
            return self
        if self.window_count != 0 or self.invalid_window_count != 0:
            raise ValueError(
                "history_overflow requires window_count and invalid_window_count to be 0"
            )
        for name in ("spectral_flux", "envelope_cv", "dominant_delta_hz"):
            feature = getattr(self, name)
            if (
                feature.valid_count != 0
                or feature.mean is not None
                or feature.stdev is not None
            ):
                raise ValueError(
                    "history_overflow requires all L2 feature metrics to be cleared"
                )
        return self


class ObservationHypothesisItem(BaseModel):
    """One EAR-local source/event hypothesis (tier is not a calibrated probability)."""

    model_config = ConfigDict(extra="forbid")

    family: str = Field(min_length=1, max_length=64)
    tier: Literal["possible", "probable"]


class ObservationAssessmentPathNode(BaseModel):
    """One node in an ear_hyp_v2 taxonomy path (confidence is independent of depth)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class ObservationAssessmentV1(BaseModel):
    """EAR preliminary assessment (schema ear_hyp_v1). Not Hub classification."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    assessment_schema: Literal["ear_hyp_v1"] = Field(alias="schema")
    version: Literal[1] = 1
    primary: ObservationHypothesisItem
    alternates: list[ObservationHypothesisItem] = Field(default_factory=list, max_length=8)
    clutter: ObservationHypothesisItem | None = None


class ObservationAssessmentV2(BaseModel):
    """
    EAR hierarchical assessment (schema ear_hyp_v2).

    Ordered root→deepest path with independent per-node confidence.
    Not a reinterpretation of ear_hyp_v1 (which uses primary.family + tier).
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    assessment_schema: Literal["ear_hyp_v2"] = Field(alias="schema")
    version: Literal[1] = 1
    path: list[ObservationAssessmentPathNode] = Field(min_length=1, max_length=8)


def _assessment_schema_discriminator(value: Any) -> str:
    if isinstance(value, dict):
        schema = value.get("schema", value.get("assessment_schema"))
        return schema if isinstance(schema, str) else ""
    schema = getattr(value, "assessment_schema", None)
    return schema if isinstance(schema, str) else ""


ObservationAssessment = Annotated[
    Annotated[ObservationAssessmentV1, Tag("ear_hyp_v1")]
    | Annotated[ObservationAssessmentV2, Tag("ear_hyp_v2")],
    Discriminator(_assessment_schema_discriminator),
]


class ObservationEvidencePathVotes(BaseModel):
    """Compact detection-path votes (0/1 in v1; stronger scores later via schema bump)."""

    model_config = ConfigDict(extra="forbid")

    impulse: int = Field(ge=0, le=1)
    sustained: int = Field(ge=0, le=1)
    modulated: int = Field(ge=0, le=1)
    long_tone: int = Field(ge=0, le=1)


class ObservationEvidence(BaseModel):
    """Compact structured evidence supporting assessment (schema ear_ev_v1)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    evidence_schema: Literal["ear_ev_v1"] = Field(alias="schema")
    version: Literal[1] = 1
    contrast_to_background_db: float | None = Field(default=None, allow_inf_nan=False)
    duration_ms_so_far: int | None = Field(default=None, ge=0)
    path_votes: ObservationEvidencePathVotes | None = None
    crest_max_db: float | None = Field(default=None, allow_inf_nan=False)
    flatness_mean: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    dominant_hz_mean: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    spectral_flux_mean: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ObservationEvidenceWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    from_ms: int
    duration_ms: int = Field(gt=0)
    quality: Literal["ok", "degraded"]


class ObservationEvidenceLevel(ObservationEvidenceWindow):
    rms_dbfs: float = Field(le=0, allow_inf_nan=False)


class ObservationEvidenceQualifier(ObservationEvidenceWindow):
    producer: str = Field(min_length=1, max_length=64)
    window_seq: int = Field(gt=0)
    distance: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    streak_windows: int | None = Field(default=None, gt=0)


class ObservationAdmissionEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    candidate_id: str = Field(min_length=1, max_length=32)
    created_ms: int
    promoted_ms: int
    first_evidence_start_ms: int
    last_evidence_end_ms: int
    evidence_count: int = Field(gt=0)
    gap_events: int = Field(ge=0)
    invalid_levels: int = Field(ge=0)
    retention_omitted: int = Field(ge=0)
    payload_omitted: int = Field(ge=0)
    qualifier: ObservationEvidenceQualifier
    levels: list[ObservationEvidenceLevel] = Field(max_length=32)

    @model_validator(mode="after")
    def check_history(self):
        if not (
            self.first_evidence_start_ms <= self.created_ms
            <= self.last_evidence_end_ms <= self.promoted_ms
        ):
            raise ValueError("invalid Candidate evidence bounds")
        if (
            len(self.levels) + self.invalid_levels + self.retention_omitted
            + self.payload_omitted != self.evidence_count
        ):
            raise ValueError("Candidate level counts do not reconcile")
        previous = self.first_evidence_start_ms
        for level in self.levels:
            if level.from_ms < previous:
                raise ValueError("Candidate levels must be in acoustic order")
            previous = level.from_ms
        for window in [self.qualifier, *self.levels]:
            if (
                window.from_ms < self.first_evidence_start_ms
                or window.from_ms + window.duration_ms > self.last_evidence_end_ms
            ):
                raise ValueError("window outside Candidate evidence bounds")
        return self


class ObservationEvidenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_id: str = Field(min_length=1, max_length=64)
    input_start_offset_ms: int
    input_end_offset_ms: int
    available_offset_ms: int | None = None
    validity: Literal["usable", "degraded", "invalid"]

    @model_validator(mode="after")
    def check_interval(self):
        if self.input_end_offset_ms < self.input_start_offset_ms or (
            self.available_offset_ms is not None
            and self.available_offset_ms < self.input_end_offset_ms
        ):
            raise ValueError("invalid evidence result interval")
        return self


class ObservationProducerCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    producer: str = Field(min_length=1, max_length=64)
    scope: Literal["admission", "current", "observation"]
    association: Literal["candidate_owned"]
    status: Literal["supported", "non_supporting", "unavailable", "insufficient"]
    unavailable_reason: Literal["missing", "invalid", "stale"] | None = None
    eligible_windows: int = Field(ge=0)
    supporting_windows: int = Field(ge=0)
    first_input_offset_ms: int | None = None
    last_input_offset_ms: int | None = None
    representative: ObservationEvidenceResult | None = None

    @model_validator(mode="after")
    def check_counts(self):
        if self.supporting_windows > self.eligible_windows:
            raise ValueError("support exceeds eligible evidence")
        if (self.first_input_offset_ms is None) != (self.last_input_offset_ms is None):
            raise ValueError("coverage bounds must be supplied together")
        if (
            self.first_input_offset_ms is not None
            and self.last_input_offset_ms is not None
            and self.last_input_offset_ms < self.first_input_offset_ms
        ):
            raise ValueError("invalid coverage bounds")
        return self


class ObservationEvidenceV2(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    evidence_schema: Literal["ear_ev_v2"] = Field(alias="schema")
    version: Literal[2]
    admission: ObservationAdmissionEvidence | None = None
    coverage: list[ObservationProducerCoverage] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def unique_coverage(self):
        keys = {(item.producer, item.scope) for item in self.coverage}
        if len(keys) != len(self.coverage):
            raise ValueError("duplicate producer coverage")
        return self


ObservationEvidenceEnvelope = Annotated[
    ObservationEvidence | ObservationEvidenceV2, Field(discriminator="evidence_schema")
]


class ObservationDebugWindowSnapshot(BaseModel):
    """One analysis-window snapshot for development diagnostics."""

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=0)
    rms: float | None = Field(default=None, allow_inf_nan=False)
    crest: float | None = Field(default=None, allow_inf_nan=False)
    flatness: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    flux: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    dom: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ObservationDebug(BaseModel):
    """Development-only diagnostics (schema ear_dbg_v1). Not for production assessment."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    debug_schema: Literal["ear_dbg_v1"] = Field(alias="schema")
    version: Literal[1] = 1
    background_rms_dbfs: float | None = Field(default=None, le=0, allow_inf_nan=False)
    gate: str | None = Field(default=None, min_length=1, max_length=64)
    lifecycle_decision: str | None = Field(default=None, min_length=1, max_length=64)
    window_snapshots: list[ObservationDebugWindowSnapshot] = Field(
        default_factory=list, max_length=64
    )


class ObservationMicLevelChannel(BaseModel):
    """One microphone in schema ear_mic_levels_v1.

    RMS is the sample-weighted mean of linear power. Peak is the maximum
    valid-window peak. Neither is the schema l0 dBFS mean.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    index: int = Field(ge=0, le=3)
    valid_window_count: int = Field(ge=0)
    invalid_window_count: int = Field(ge=0)
    valid_sample_count: int = Field(ge=0)
    clipped_window_count: int = Field(ge=0)
    rms_dbfs: float | None = Field(default=None, ge=-120, le=0, allow_inf_nan=False)
    peak_dbfs: float | None = Field(default=None, ge=-120, le=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def levels_match_counts(self) -> "ObservationMicLevelChannel":
        if (self.rms_dbfs is None) != (self.peak_dbfs is None):
            raise ValueError("rms_dbfs and peak_dbfs are present together")
        if self.valid_window_count == 0:
            if (
                self.rms_dbfs is not None
                or self.valid_sample_count != 0
                or self.clipped_window_count != 0
            ):
                raise ValueError("valid window counts do not match levels")
        elif self.rms_dbfs is None or self.valid_sample_count == 0:
            raise ValueError("valid windows require finite levels and samples")
        elif self.clipped_window_count > self.valid_window_count:
            raise ValueError("clipped windows exceed valid windows")
        elif self.peak_dbfs is not None and self.peak_dbfs + 1e-3 < self.rms_dbfs:
            raise ValueError("peak_dbfs is below rms_dbfs")
        return self


class ObservationMicLevels(BaseModel):
    """Optional per-microphone report-interval levels. Omission stays valid."""

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    levels_schema: Literal["ear_mic_levels_v1"] = Field(alias="schema")
    version: Literal[1]
    coverage: Literal["complete", "partial", "empty", "unavailable"]
    window_count: int = Field(ge=0)
    first_window_end_mono_us: int | None = None
    last_window_end_mono_us: int | None = None
    microphones: list[ObservationMicLevelChannel] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def coverage_rules(self) -> "ObservationMicLevels":
        indexes = [item.index for item in self.microphones]
        if indexes != list(range(len(indexes))):
            raise ValueError("microphone indexes must be dense from 0")
        span_set = self.first_window_end_mono_us is not None
        if span_set != (self.last_window_end_mono_us is not None):
            raise ValueError("window span must be supplied together")
        if span_set and (
            self.coverage != "partial"
            or self.window_count == 0
            or self.last_window_end_mono_us < self.first_window_end_mono_us
        ):
            raise ValueError("window span is only valid for a partial aggregate")
        if self.coverage == "partial" and self.window_count > 0 and not span_set:
            raise ValueError("partial aggregate requires the retained window span")
        if self.coverage in ("empty", "unavailable") and (
            self.window_count != 0 or span_set
        ):
            raise ValueError("empty and unavailable intervals have no windows")
        if self.coverage == "complete" and (self.window_count == 0 or span_set):
            raise ValueError("complete coverage has windows and no partial span")
        for item in self.microphones:
            if item.valid_window_count + item.invalid_window_count > self.window_count:
                raise ValueError("channel windows exceed the coherent window count")
            if self.window_count == 0 and (
                item.valid_window_count != 0 or item.invalid_window_count != 0
            ):
                raise ValueError("channel counts require coherent windows")
        return self


class ObservationAcoustic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_level_dbfs: float | None = Field(default=None, le=0, allow_inf_nan=False)
    measurements: ObservationL0Measurements
    signature: ObservationL1Signature | None = None
    dynamics: ObservationL2Dynamics | None = None
    classification: ObservationClassification | None = None
    assessment: ObservationAssessment | None = None
    evidence: ObservationEvidenceEnvelope | None = None
    debug: ObservationDebug | None = None
    channels: ObservationMicLevels | None = None


class ObservationBody(BaseModel):
    """Hierarchical Observation protocol v1 (breaking; flat payloads rejected)."""

    model_config = ConfigDict(extra="forbid")

    protocol_version: Literal[1]
    message_type: Literal["observation"]
    identity: ObservationIdentity
    context: ObservationContext
    acoustic: ObservationAcoustic
    spatial: ObservationSpatial

    @model_validator(mode="after")
    def termination_reason_rules(self) -> "ObservationBody":
        kind = self.context.emission_kind
        term = self.context.termination_reason
        if kind in ("end", "complete"):
            if term is None:
                raise ValueError("termination_reason is required for end and complete")
        elif term is not None:
            raise ValueError("termination_reason is only allowed on end or complete")
        evidence = self.acoustic.evidence
        if isinstance(evidence, ObservationEvidenceV2):
            if evidence.admission is not None and kind != "start":
                raise ValueError("Candidate admission evidence is only allowed on START")
            expected = {"start": "admission", "periodic": "current"}.get(kind, "observation")
            if any(entry.scope != expected for entry in evidence.coverage):
                raise ValueError("coverage scope does not match report emission kind")
        return self


class ObservationView(ObservationBody):
    received_time_utc: datetime


class PaginationMeta(BaseModel):
    """Shared list pagination metadata for Hub collection endpoints."""

    total_count: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_pages: int = Field(ge=0)
    order: Literal["newest", "oldest"]
    snapshot_id: int | None = None


# Backward-compatible alias used by observation OpenAPI/tests.
ObservationPaginationMeta = PaginationMeta


class ObservationListEnvelope(BaseModel):
    """Paginated observation reports. Retains resource-specific ``reports`` key."""

    pagination: PaginationMeta
    reports: list[ObservationView]


class ObservationCountView(BaseModel):
    """Observation report rows and distinct observation_id values (optional node filter)."""

    total: int = Field(ge=0, description="Observation report rows (MQTT payloads / DB rows).")
    unique_observations: int = Field(
        ge=0,
        description="Distinct identity.observation_id values among those reports.",
    )


class DeviceDetailFields(BaseModel):
    management_source: Literal["local", "regional"] = "local"
    regional_hub_id: str | None = None
    node_type: str
    hardware_revision: str
    chip_mac: str | None = None
    chip_variant: str | None = None
    provisioning_state: str
    lifecycle_state: Literal["active", "deactivated"]
    availability: str
    status: Literal["online", "offline"]
    pending_configuration_change: bool
    desired: dict[str, Any]
    reported: dict[str, Any]
    last_seen_at: str | None
    installation: InstallationMetadataBody | None = None
    created_at: str | None = None
    first_installation_completed_at: str | None = None
    installation_updated_at: str | None = None
    observation_statistics: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Device-reported counters and rolling buckets. Server-measured admission "
            "includes its configured owner and source: Hub in Hub-owned mode, or "
            "Observations after the Local report-ownership cutover."
        ),
    )
    owner_type: Literal["user", "group"] | None = None
    owner_id: str | None = None
    owner_display_name: str | None = None
    monitoring: dict[str, Any] | None = None


class NodeView(DeviceDetailFields):
    node_id: str


class DeviceDetailView(DeviceDetailFields):
    device_id: str
    hub_id: str


class DeviceSummaryView(BaseModel):
    management_source: Literal["local", "regional"] = "local"
    regional_hub_id: str | None = None
    device_id: str
    hub_id: str
    node_type: str
    hardware_revision: str
    chip_mac: str | None = None
    chip_variant: str | None = None
    provisioning_state: str
    lifecycle_state: Literal["active", "deactivated"]
    status: Literal["online", "offline"]
    availability: str
    created_at: str | None = None
    last_seen_at: str | None
    installation: InstallationMetadataBody | None = None
    owner_type: Literal["user", "group"] | None = None
    owner_id: str | None = None
    owner_display_name: str | None = None


class DeviceListEnvelope(BaseModel):
    pagination: PaginationMeta
    items: list[DeviceSummaryView]


class CreateUserBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=128)

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("display_name must not be blank")
        return normalized


class UserStatusBody(BaseModel):
    status: Literal["active", "disabled"]


class LinkExternalIdentityBody(BaseModel):
    provider: Literal["github"]
    provider_subject: str = Field(pattern=r"^[0-9]{1,32}$")


class UserIdentityView(BaseModel):
    identity_id: str
    provider: str
    provider_subject: str
    status: Literal["active", "disabled"]
    created_at: datetime
    last_authenticated_at: datetime | None


class ManagementSourceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    management_source: Literal["local", "regional"]


class RegionalOwnerIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity_id: UUID
    identity_type: Literal["user", "group"]
    display_name: str = Field(min_length=1, max_length=128)
    status: Literal["active", "disabled"]
    identity_source: Literal["regional"]
    regional_hub_id: str = Field(min_length=1, max_length=64)


class RegionalOwnerImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regional_hub_id: str = Field(min_length=1, max_length=64)
    dry_run: bool = False
    clean: bool = False
    items: list[RegionalOwnerIdentity]


class RegionalAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignment_id: UUID
    owner_type: Literal["user", "group"]
    owner_id: UUID
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None

    @field_validator("valid_from", "valid_to")
    @classmethod
    def normalize_utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None


class RegionalDeviceAssignments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regional_device_id: UUID
    local_device_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)
    current_assignment_id: UUID | None
    assignments: list[RegionalAssignment]

    @model_validator(mode="after")
    def validate_history(self) -> "RegionalDeviceAssignments":
        seen = set()
        previous = None
        for row in self.assignments:
            if row.assignment_id in seen or (row.valid_to is not None and row.valid_to < row.valid_from):
                raise ValueError("duplicate or invalid Regional assignment interval")
            if previous is not None and (previous.valid_to is None or previous.valid_to > row.valid_from):
                raise ValueError("Regional assignment intervals overlap or are out of order")
            seen.add(row.assignment_id)
            previous = row
        current = previous.assignment_id if previous is not None and previous.valid_to is None else None
        expected_revision = 2 * len(seen) + sum(row.valid_to is not None for row in self.assignments)
        if current != self.current_assignment_id or self.revision != expected_revision:
            raise ValueError("Regional current assignment or revision does not match history")
        return self


class RegionalAssignmentImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hub_id: str = Field(min_length=1, max_length=64)
    regional_hub_id: str = Field(min_length=1, max_length=64)
    dry_run: bool = False
    planned_identities: list[RegionalOwnerIdentity] = Field(default_factory=list)
    items: list[RegionalDeviceAssignments]

    @model_validator(mode="after")
    def validate_scope(self) -> "RegionalAssignmentImport":
        if len({item.local_device_id for item in self.items}) != len(self.items) or len({
            item.regional_device_id for item in self.items
        }) != len(self.items):
            raise ValueError("duplicate device in Regional assignment inventory")
        if self.planned_identities and not self.dry_run:
            raise ValueError("planned identities are supported only during dry runs")
        if any(item.regional_hub_id != self.regional_hub_id for item in self.planned_identities):
            raise ValueError("planned owner belongs to another Regional Hub")
        return self


class UserView(BaseModel):
    identity_source: Literal["local", "regional"] = "local"
    regional_hub_id: str | None = None
    user_id: str
    display_name: str
    status: Literal["active", "disabled"]
    created_at: datetime
    updated_at: datetime
    external_identities: list[UserIdentityView]


class UserListEnvelope(BaseModel):
    """Paginated users. Uses the shared ``items`` collection key."""

    pagination: PaginationMeta
    items: list[UserView]


class DeviceOwnerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_type: Literal["user", "group"] | None = None
    owner_id: str | None = None

    @model_validator(mode="after")
    def require_owner_pair(self) -> "DeviceOwnerBody":
        if (self.owner_type is None) != (self.owner_id is None):
            raise ValueError("owner_type and owner_id must be provided together")
        return self


class OwnershipAssignmentView(BaseModel):
    assignment_id: str
    regional_assignment_id: str | None = None
    owner_type: Literal["user", "group"]
    owner_id: str
    owner_display_name: str
    valid_from: datetime
    valid_to: datetime | None


class DeviceOwnershipView(BaseModel):
    node_id: str
    current_owner_type: Literal["user", "group"] | None
    current_owner_id: str | None
    current_owner_display_name: str | None
    assignments: list[OwnershipAssignmentView]
    superseded_assignments: list[OwnershipAssignmentView] = Field(default_factory=list)


class CreateGroupBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    owner_user_id: str | None = None

    @field_validator("name")
    @classmethod
    def normalize_group_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must not be blank")
        return normalized


class GroupMemberBody(BaseModel):
    role: Literal["owner", "member", "viewer"]


class GroupStatusBody(BaseModel):
    status: Literal["active", "disabled"]


class GroupMemberView(BaseModel):
    user_id: str
    display_name: str
    role: Literal["owner", "member", "viewer"]


class GroupView(BaseModel):
    identity_source: Literal["local", "regional"] = "local"
    regional_hub_id: str | None = None
    group_id: str
    name: str
    status: Literal["active", "disabled"]
    created_by_user_id: str | None
    created_at: datetime
    updated_at: datetime
    members: list[GroupMemberView]


class GroupListEnvelope(BaseModel):
    """Paginated groups. Uses the shared ``items`` collection key."""

    pagination: PaginationMeta
    items: list[GroupView]
