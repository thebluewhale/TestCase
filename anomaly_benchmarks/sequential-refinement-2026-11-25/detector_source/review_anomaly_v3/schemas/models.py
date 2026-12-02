from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ExecutionState = Literal["completed", "failed", "skipped", "unsupported"]
Observability = Literal["verifiable", "not_verifiable", "not_applicable"]
Outcome = Literal["supported", "not_supported", "uncertain", "not_evaluated"]
Category = Literal[
    "audio",
    "visual_quality",
    "object_temporal",
    "structure",
    "texture",
    "physical_interaction",
    "reference_difference",
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class TimeRange(Model):
    start_sec: float
    end_sec: float

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end_sec <= self.start_sec:
            raise ValueError("Time range must be a nonempty [start, end) interval")
        return self


class Box(Model):
    x_min: float = Field(ge=0, le=1)
    y_min: float = Field(ge=0, le=1)
    x_max: float = Field(ge=0, le=1)
    y_max: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.x_max <= self.x_min or self.y_max <= self.y_min:
            raise ValueError("Bounding box must have positive area")
        return self


class AudioChunk(Model):
    pts: int
    time_base: str
    start_sec: float
    end_sec: float
    sample_offset: int = Field(ge=0)
    sample_count: int = Field(gt=0)


class AudioInfo(Model):
    stream_index: int
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    layout: str
    source_format: str
    pcm_path: str
    pcm_format: Literal["float32_le_interleaved"] = "float32_le_interleaved"
    chunks: list[AudioChunk]
    discontinuities: list[TimeRange] = Field(default_factory=list)


class FrameInfo(Model):
    index: int = Field(ge=0)
    pts: int
    time_base: str
    time_sec: float = Field(ge=0)
    duration_sec: float = Field(ge=0)
    evidence_id: str | None = None


class InputManifest(Model):
    name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0)
    media_type: Literal["video"] = "video"
    video_stream_index: int
    video_origin_sec: float
    video_time_base: str
    duration_sec: float = Field(gt=0)
    timeline_start_sec: float
    timeline_end_sec: float
    coded_width: int = Field(gt=0)
    coded_height: int = Field(gt=0)
    display_width: int = Field(gt=0)
    display_height: int = Field(gt=0)
    rotation_ccw_deg: Literal[0, 90, 180, 270]
    sample_aspect_ratio: str
    frame_count: int = Field(gt=0)
    variable_frame_intervals: bool
    audio: AudioInfo | None = None
    limitations: list[str] = Field(default_factory=list)


class Evidence(Model):
    id: str
    kind: Literal["frame", "crop", "audio_preview", "waveform"]
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mime_type: str
    source_time_sec: float | None = None
    time_range: TimeRange | None = None
    source_box: Box | None = None
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    channel: int | None = Field(default=None, ge=0)
    description: str

    @model_validator(mode="after")
    def required_coordinates(self) -> Self:
        if self.kind in ("frame", "crop"):
            if self.source_time_sec is None or self.width is None or self.height is None:
                raise ValueError("Visual evidence requires a timestamp and dimensions")
        elif self.time_range is None:
            raise ValueError("Audio evidence requires its original timeline interval")
        if self.kind == "crop" and self.source_box is None:
            raise ValueError("Crop evidence requires its original display coordinates")
        if self.kind in ("audio_preview", "waveform") and self.source_box is not None:
            raise ValueError("Audio evidence has no spatial box")
        return self


class Coverage(Model):
    check_id: str
    required: bool = True
    execution: ExecutionState
    observability: Observability
    reason: str
    inspected_times_sec: list[float] = Field(default_factory=list)


class Finding(Model):
    id: str
    category: Category
    code: str
    outcome: Outcome
    severity: Literal["critical", "warning", "info"]
    description_ko: str
    time_range: TimeRange | None = None
    bbox: Box | None = None
    evidence_ids: list[str] = Field(min_length=1)
    observed: str
    expected: str | None = None
    expected_source: str | None = None
    normal_alternative: str | None = None
    stage: Literal["candidate", "verified"] = "candidate"
    metrics: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def audio_has_no_box(self) -> Self:
        if self.category == "audio" and self.bbox is not None:
            raise ValueError("Audio evidence has no bounding box")
        return self


class Execution(Model):
    run_id: str
    pipeline_version: str
    config_sha256: str
    started_at: str
    status: Literal["succeeded", "partial", "failed"]
    timings_sec: dict[str, float]
    error_code: str | None = None
    error_message: str | None = None


def review_status(coverage: list[Coverage], findings: list[Finding]) -> str:
    if any(f.severity != "info" and f.outcome != "not_supported" for f in findings):
        return "review_required"
    applicable = [c for c in coverage if c.required and c.observability != "not_applicable"]
    if not applicable or any(
        c.execution != "completed" or c.observability != "verifiable" for c in applicable
    ):
        return "inconclusive"
    return "no_issue_detected"


class Report(Model):
    report_type: Literal["anomaly"] = "anomaly"
    engine_version: Literal["v3"] = "v3"
    schema_version: Literal["1.0", "1.1"] = "1.1"
    profile: Literal[
        "foundation",
        "visual_quality",
        "audio_quality",
        "object_temporal",
        "structure",
        "texture",
        "physical_interaction",
    ] = "foundation"
    input: InputManifest | None
    execution: Execution
    coverage: list[Coverage]
    findings: list[Finding] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    review_status: Literal["review_required", "inconclusive", "no_issue_detected"]
    limitations: list[str]

    @model_validator(mode="after")
    def integrity(self) -> Self:
        if self.review_status != review_status(self.coverage, self.findings):
            raise ValueError("review_status conflicts with coverage/findings")
        ids = [e.id for e in self.evidence]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate evidence ID")
        if len({f.id for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate finding ID")
        for finding in self.findings:
            if not set(finding.evidence_ids).issubset(ids):
                raise ValueError("Unresolved evidence reference")
        if self.input is not None:
            lo, hi = self.input.timeline_start_sec, self.input.timeline_end_sec
            for evidence in self.evidence:
                if (
                    evidence.source_time_sec is not None
                    and not lo <= evidence.source_time_sec <= hi
                ):
                    raise ValueError("Evidence timestamp outside source timeline")
                if evidence.time_range and not (
                    lo <= evidence.time_range.start_sec < evidence.time_range.end_sec <= hi + 1e-6
                ):
                    raise ValueError("Evidence interval outside source timeline")
            for finding in self.findings:
                if finding.time_range and not (
                    lo <= finding.time_range.start_sec < finding.time_range.end_sec <= hi + 1e-6
                ):
                    raise ValueError("Finding interval outside source timeline")
        return self
