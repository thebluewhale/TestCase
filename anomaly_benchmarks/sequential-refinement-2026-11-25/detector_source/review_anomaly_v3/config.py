import hashlib
import json
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class InputConfig(ConfigModel):
    max_duration_sec: float = Field(gt=0)
    max_bytes: int = Field(gt=0)
    max_pixels: int = Field(gt=0)


class EvidenceConfig(ConfigModel):
    sample_interval_sec: float = Field(gt=0)
    max_frames: int = Field(gt=0, le=100)
    max_audio_preview_sec: float = Field(gt=0, le=30)
    max_html_bytes: int = Field(gt=0)
    probe_timeout_sec: float = Field(gt=0)
    sample_times_sec: list[float] | None = None

    @model_validator(mode="after")
    def sample_schedule(self):
        if self.sample_times_sec is not None:
            times = self.sample_times_sec
            if not times or any(t < 0 for t in times) or sorted(set(times)) != times:
                raise ValueError("Sample times must be nonnegative, unique and increasing")
            if len(times) > self.max_frames:
                raise ValueError("Requested sample times exceed max_frames")
        return self


class CloudConfig(ConfigModel):
    request_timeout_sec: float = Field(gt=0)
    operation_timeout_sec: float = Field(gt=0)
    max_inline_bytes: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)


class VisualConfig(ConfigModel):
    weak_blur_enabled: bool = False
    weak_blur_gradient_ratio: float = Field(default=0.10, gt=0, lt=1)
    weak_blur_detail_ratio: float = Field(default=0.65, gt=0, lt=1)
    weak_blur_flat_increase: float = Field(default=0.10, gt=0, le=1)
    motion_context_enabled: bool = False
    motion_radius_px: int = Field(default=64, ge=8, le=64)
    motion_max_seconds: float = Field(default=60, gt=0)
    motion_max_frame_bytes: int = Field(default=768 * 1024**2, gt=0)
    motion_max_windows: int = Field(default=3000, ge=1)
    temporal_block_peak_guard: bool = False
    local_detail_reference_guard: bool = False
    min_local_reference_samples: int = Field(default=2, ge=2)
    local_detail_spectral_guard: bool = False
    local_detail_ratio_max: float = Field(default=0.8, gt=0, lt=1)
    temporal_block_grid_guard: bool = False
    spatial_block_enabled: bool = False
    spatial_seed_periodicity: float = Field(default=0.55, gt=0, le=1)
    spatial_grow_periodicity: float = Field(default=0.25, gt=0, le=1)
    spatial_seed_flat_fraction: float = Field(default=0.70, gt=0, le=1)
    spatial_grow_flat_fraction: float = Field(default=0.60, gt=0, le=1)
    spatial_seed_concentration: float = Field(default=8.0, gt=1)
    spatial_grow_concentration: float = Field(default=6.0, gt=1)
    spatial_min_seeds: int = Field(default=2, ge=1)
    sample_interval_sec: float = Field(gt=0)
    window_sizes: list[int] = Field(min_length=1)
    stride_fraction: float = Field(gt=0, le=1)
    flat_delta: float = Field(ge=0)
    baseline_window_sec: float = Field(gt=0)
    baseline_exclusion_sec: float = Field(ge=0)
    baseline_quantile: float = Field(gt=0, lt=1)
    min_baseline_samples: int = Field(ge=2)
    min_baseline_gradient: float = Field(gt=0)
    min_contrast: float = Field(gt=0)
    detail_drop_ratio: float = Field(gt=0, lt=1)
    gradient_drop_ratio: float = Field(gt=0, lt=1)
    flat_increase: float = Field(gt=0, le=1)
    block_concentration: float = Field(gt=1)
    block_increase_ratio: float = Field(gt=1)
    block_flat_fraction: float = Field(gt=0, le=1)
    grid_periodicity_min: float = Field(gt=0, le=1)
    grid_periodicity_gain: float = Field(gt=0, le=1)
    cut_mae: float = Field(gt=0)
    cut_histogram_l1: float = Field(gt=0)
    cut_guard_sec: float = Field(ge=0)
    exposure_mean_delta: float = Field(gt=0)
    min_support: int = Field(ge=2)
    max_sample_gap_sec: float = Field(gt=0)
    association_iou: float = Field(gt=0, le=1)
    merge_grid_px: int = Field(ge=4)
    max_regions: int = Field(gt=0)
    max_samples: int = Field(gt=0)
    max_observation_bytes: int = Field(gt=0)
    max_analysis_sec: float = Field(gt=0)
    max_report_candidates: int = Field(gt=0, le=50)

    @model_validator(mode="after")
    def valid_windows(self):
        if self.weak_blur_enabled and not (
            self.motion_context_enabled
            and self.local_detail_reference_guard
            and self.local_detail_spectral_guard
        ):
            raise ValueError("Weak blur requires motion, reference and spectral detail guards")
        if self.weak_blur_enabled and min(self.window_sizes) < 32:
            raise ValueError("Weak blur requires native windows of at least 32 pixels")
        if self.weak_blur_enabled and (
            self.weak_blur_gradient_ratio > self.gradient_drop_ratio
            or self.weak_blur_detail_ratio > self.local_detail_ratio_max
            or self.weak_blur_flat_increase > self.flat_increase
        ):
            raise ValueError("Weak blur requires stricter energy loss and no higher flat threshold")
        if self.motion_context_enabled and not (
            self.local_detail_reference_guard and self.local_detail_spectral_guard
        ):
            raise ValueError("Motion context requires reference and spectral detail guards")
        if (
            self.spatial_grow_periodicity > self.spatial_seed_periodicity
            or self.spatial_grow_flat_fraction > self.spatial_seed_flat_fraction
            or self.spatial_grow_concentration > self.spatial_seed_concentration
        ):
            raise ValueError("Spatial grow thresholds must not exceed seed thresholds")
        if self.window_sizes != sorted(set(self.window_sizes)) or min(self.window_sizes) < 16:
            raise ValueError("Visual windows must be unique, increasing and >=16 pixels")
        if self.baseline_exclusion_sec >= self.baseline_window_sec:
            raise ValueError("Baseline exclusion must be smaller than its window")
        if self.max_sample_gap_sec < self.sample_interval_sec:
            raise ValueError("Maximum sample gap cannot be less than sampling interval")
        return self


class AudioConfig(ConfigModel):
    window_sec: float = Field(default=0.02, ge=0.01, le=0.05)
    hop_sec: float = Field(default=0.01, ge=0.005, le=0.025)
    silence_dbfs: float = Field(default=-60, ge=-100, le=-40)
    active_dbfs: float = Field(default=-35, ge=-50, le=-15)
    min_dropout_sec: float = Field(default=0.06, ge=0.04, le=0.2)
    max_dropout_sec: float = Field(default=0.5, ge=0.2, le=2)
    level_jump_db: float = Field(default=12, ge=6, le=30)
    max_channels: int = Field(default=8, ge=1, le=32)
    max_windows: int = Field(default=100000, ge=1)
    max_analysis_sec: float = Field(default=60, gt=0)
    max_report_candidates: int = Field(default=30, ge=1, le=50)

    @model_validator(mode="after")
    def valid_audio_windows(self):
        if self.hop_sec > self.window_sec:
            raise ValueError("Audio hop must not exceed its window")
        if self.min_dropout_sec > self.max_dropout_sec:
            raise ValueError("Audio dropout duration bounds are reversed")
        if self.silence_dbfs >= self.active_dbfs:
            raise ValueError("Audio silence threshold must be below activity threshold")
        return self


class SeedTrackingConfig(ConfigModel):
    sample_interval_sec: float = Field(default=0.1, ge=0.05, le=0.3)
    max_width: int = Field(default=640, ge=160, le=1280)
    max_frames: int = Field(default=1200, ge=3, le=2400)
    max_seconds: float = Field(default=60, gt=0, le=300)
    max_seeds: int = Field(default=6, ge=1, le=6)
    min_side_px: int = Field(default=12, ge=8)
    min_std: float = Field(default=8, gt=0)
    min_match: float = Field(default=0.88, gt=0, lt=1)
    strong_match: float = Field(default=0.95, gt=0, le=1)
    ambiguity_margin: float = Field(default=0.05, gt=0, lt=1)
    scales: list[float] = Field(
        default_factory=lambda: [0.6, 0.75, 0.9, 1, 1.1, 1.25, 1.4, 1.6, 1.8]
    )
    api_overlap_iou: float = Field(default=0.3, gt=0, le=1)

    @model_validator(mode="after")
    def tracking_bounds(self):
        if self.strong_match < self.min_match:
            raise ValueError("Strong match must not be below acceptance threshold")
        if not self.scales or len(self.scales) > 10 or any(not 0.5 <= v <= 2 for v in self.scales):
            raise ValueError("Bounded template scales required")
        return self


class ObjectConfig(ConfigModel):
    seed_tracking: SeedTrackingConfig = Field(default_factory=SeedTrackingConfig)
    min_confidence: float = Field(default=0.5, ge=0, le=1)
    min_track_samples: int = Field(default=3, ge=2)
    min_pair_sec: float = Field(default=0.02, gt=0)
    max_pair_sec: float = Field(default=0.35, gt=0)
    reference_sec: float = Field(default=0.1, gt=0)
    area_change: float = Field(default=0.5, gt=0)
    aspect_change: float = Field(default=0.4, gt=0)
    center_speed_diagonals: float = Field(default=4.0, gt=0)
    iou_drop: float = Field(default=0.4, gt=0, le=1)
    cut_guard_sec: float = Field(default=0.2, ge=0)
    end_guard_sec: float = Field(default=0.3, ge=0)
    border_fraction: float = Field(default=0.03, ge=0, lt=0.25)
    overlap_cover: float = Field(default=0.65, gt=0, le=1)
    successor_iou: float = Field(default=0.6, gt=0, le=1)
    successor_window_sec: float = Field(default=0.5, gt=0)
    context_sec: float = Field(default=0.2, gt=0)
    merge_gap_sec: float = Field(default=0.15, ge=0)
    patch_preserved_mae: float = Field(default=5.0, gt=0)
    patch_changed_mae: float = Field(default=15.0, gt=0)
    camera_max_mae: float = Field(default=10.0, gt=0)
    camera_min_support: float = Field(default=0.55, ge=0.5, le=1)
    camera_improvement: float = Field(default=0.4, gt=0, lt=1)
    min_context_std: float = Field(default=6.0, ge=0)
    temporal_frame_budget: int = Field(default=256, ge=4, le=1024)
    temporal_max_frames: int = Field(default=24, ge=4, le=64)
    temporal_max_gap_sec: float = Field(default=0.06, gt=0)
    temporal_active_mae: float = Field(default=3.0, gt=0)
    temporal_max_peak_share: float = Field(default=0.65, gt=0, lt=1)
    temporal_tile_peak_share: float = Field(default=0.8, gt=0, lt=1)
    temporal_tile_mae: float = Field(default=15.0, gt=0)
    recovery_context_sec: float = Field(default=0.8, ge=0.4, le=2)
    recovery_anchor_sec: float = Field(default=0.2, gt=0, le=0.3)
    recovery_max_frames: int = Field(default=64, ge=8, le=128)
    recovery_frame_budget: int = Field(default=256, ge=8, le=1024)
    recovery_max_peak_share: float = Field(default=0.75, gt=0, lt=1)
    recovery_max_mae: float = Field(default=5.0, gt=0)
    recovery_max_tile_mae: float = Field(default=10.0, gt=0)
    recovery_min_std: float = Field(default=12.0, gt=0)
    recovery_min_correlation: float = Field(default=0.98, gt=0, le=1)
    recovery_pixel_delta: float = Field(default=25.0, gt=0)
    recovery_min_fraction: float = Field(default=0.03, gt=0, lt=1)
    recovery_min_motion_sec: float = Field(default=0.2, gt=0)
    recovery_min_sweep: float = Field(default=0.12, gt=0)
    recovery_max_step: float = Field(default=0.3, gt=0)
    change_max_events: int = Field(default=6, ge=1, le=16)
    change_frame_budget: int = Field(default=144, ge=8, le=384)
    change_max_seconds: float = Field(default=20.0, gt=0, le=60)
    part_window_sec: float = Field(default=0.6, ge=0.4, le=1)
    part_min_samples: int = Field(default=5, ge=3, le=12)
    part_min_duration_sec: float = Field(default=0.4, ge=0.2, le=1)
    part_min_iou: float = Field(default=0.6, ge=0.5, le=0.95)
    part_max_relative_variation: float = Field(default=0.03, gt=0, le=0.1)
    part_max_scale_variation: float = Field(default=0.15, gt=0, le=0.3)
    part_max_reviews: int = Field(default=128, ge=1, le=512)
    switch_max_events: int = Field(default=4, ge=1, le=12)
    switch_max_frames: int = Field(default=12, ge=4, le=24)
    switch_frame_budget: int = Field(default=48, ge=4, le=288)
    switch_max_seconds: float = Field(default=10.0, gt=0, le=60)
    switch_max_overlap: float = Field(default=0.1, ge=0, le=0.2)
    switch_max_speed_frame_diagonals: float = Field(default=0.75, gt=0, le=1)
    switch_max_relative_step: float = Field(default=0.05, gt=0, le=0.1)
    motion_follow_sec: float = Field(default=0.3, ge=0.2, le=0.5)
    motion_max_events: int = Field(default=4, ge=1, le=12)
    motion_frame_budget: int = Field(default=96, ge=8, le=512)
    motion_max_seconds: float = Field(default=10.0, gt=0, le=60)
    motion_max_speed_diagonals: float = Field(default=2.0, gt=0)
    motion_max_speed_ratio: float = Field(default=1.75, ge=1, le=3)
    motion_min_direction_cosine: float = Field(default=0.95, ge=0.8, le=1)
    motion_min_displacement_diagonals: float = Field(default=0.1, gt=0, le=1)
    guard_review_window_sec: float = Field(default=0.3, ge=0.2, le=0.5)
    guard_review_max_events: int = Field(default=4, ge=1, le=12)
    guard_review_frame_budget: int = Field(default=128, ge=8, le=512)
    guard_review_max_seconds: float = Field(default=20.0, gt=0, le=120)
    guard_background_min_fraction: float = Field(default=0.5, ge=0.5, lt=1)
    guard_background_max_changed_fraction: float = Field(default=0.01, gt=0, le=0.05)
    onset_lookback_sec: float = Field(default=0.4, gt=0, le=1)
    onset_max_events: int = Field(default=4, ge=1, le=12)
    onset_frame_budget: int = Field(default=96, ge=8, le=512)
    onset_max_seconds: float = Field(default=5.0, gt=0, le=30)
    onset_min_peak_share: float = Field(default=0.8, gt=0, lt=1)
    reacquire_max_events: int = Field(default=4, ge=1, le=12)
    reacquire_max_seconds: float = Field(default=20.0, gt=0, le=120)
    reacquire_min_score: float = Field(default=0.94, gt=0, le=1)
    reacquire_margin: float = Field(default=0.05, gt=0, lt=1)
    reacquire_consistency_iou: float = Field(default=0.8, gt=0, le=1)
    duplicate_pixel_delta: float = Field(default=20.0, gt=0)
    duplicate_max_pairs: int = Field(default=12, ge=1, le=32)
    duplicate_frame_budget: int = Field(default=144, ge=8, le=384)
    duplicate_max_seconds: float = Field(default=10.0, gt=0, le=60)
    duplicate_min_pixels: int = Field(default=32, ge=1)
    duplicate_change_containment: float = Field(default=0.9, gt=0, le=1)
    max_tracks: int = Field(default=200, ge=1)
    max_observations: int = Field(default=30000, ge=1)
    max_events: int = Field(default=2000, ge=1)
    max_context_events: int = Field(default=100, ge=1)
    max_report_candidates: int = Field(default=12, ge=1, le=30)

    @model_validator(mode="after")
    def object_bounds(self):
        if self.min_pair_sec >= self.max_pair_sec:
            raise ValueError("Object observation interval bounds reversed")
        if self.patch_preserved_mae >= self.patch_changed_mae:
            raise ValueError("Object patch change thresholds reversed")
        return self


class StructureConfig(ConfigModel):
    sample_interval_sec: float = Field(default=2.0, gt=0)
    max_frames: int = Field(default=8, ge=1, le=24)
    max_output_tokens: int = Field(default=4096, ge=512, le=16384)


class TextureConfig(ConfigModel):
    sample_interval_sec: float = Field(default=3.0, gt=0)
    max_frames: int = Field(default=6, ge=1, le=24)
    max_crop_reviews: int = Field(default=6, ge=1, le=24)
    min_crop_side_px: int = Field(default=64, ge=8, le=512)
    fft_max_side_px: int = Field(default=512, ge=64, le=1024)
    max_output_tokens: int = Field(default=4096, ge=512, le=16384)


class PhysicalConfig(ConfigModel):
    discovery_interval_sec: float = Field(default=1.0, gt=0)
    max_discovery_frames: int = Field(default=12, ge=3, le=24)
    context_sec: float = Field(default=1.5, ge=0.5, le=2.0)
    sequence_interval_sec: float = Field(default=0.25, ge=0.2, le=0.5)
    max_sequence_gap_sec: float = Field(default=0.5, gt=0)
    possible_cut_mae: float = Field(default=0.3, gt=0, le=1)
    max_event_reviews: int = Field(default=3, ge=1, le=3)
    max_output_tokens: int = Field(default=6144, ge=1024, le=16384)

    @model_validator(mode="after")
    def sequence_bounds(self):
        if self.max_sequence_gap_sec < self.sequence_interval_sec:
            raise ValueError("Maximum sequence gap must cover its sampling interval")
        return self


class Config(ConfigModel):
    input: InputConfig
    evidence: EvidenceConfig
    cloud: CloudConfig
    visual: VisualConfig | None = None
    audio: AudioConfig | None = None
    objects: ObjectConfig | None = None
    structure: StructureConfig | None = None
    texture: TextureConfig | None = None
    physical: PhysicalConfig | None = None

    def digest(self) -> str:
        raw = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()


def load_config(path: Path | None = None) -> Config:
    if path is not None:
        raw = path.read_text()
    else:
        resource = files("review_anomaly_v3").joinpath("default.yaml")
        if resource.is_file():
            raw = resource.read_text()
        else:
            # Editable checkout only; never search sibling projects or the current directory.
            raw = (Path(__file__).resolve().parents[1] / "config/default.yaml").read_text()
    return Config.model_validate(yaml.safe_load(raw))
