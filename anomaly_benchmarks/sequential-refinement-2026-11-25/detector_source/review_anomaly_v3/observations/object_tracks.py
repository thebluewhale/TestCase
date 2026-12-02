"""Provider observations for candidate detection. No ground-truth/benchmark imports."""

import json
import math
from pathlib import Path

from review_anomaly_v3.io import sha256_file


def offset(value):
    if not isinstance(value, str) or not value.endswith("s"):
        raise ValueError("Invalid API time offset")
    number = float(value[:-1])
    if not math.isfinite(number) or number < 0:
        raise ValueError("Invalid API time offset")
    return number


def parse_tracks(raw: dict, width: int, height: int, duration: float, cfg) -> dict:
    results = raw.get("annotationResults")
    if not isinstance(results, list) or len(results) != 1:
        raise ValueError("Exactly one video's annotation is required")
    result = results[0]
    if result.get("error", {}).get("code", 0):
        raise ValueError("Provider annotation failed")
    shots = []
    for shot in result.get("shotAnnotations", []):
        start, end = offset(shot.get("startTimeOffset", "0s")), offset(shot["endTimeOffset"])
        if not 0 <= start < end <= duration + 0.05:
            raise ValueError("Invalid API shot bounds")
        if shots and start < shots[-1][1] - 1e-6:
            raise ValueError("Overlapping or unsorted shots")
        shots.append([start, min(end, duration)])
    tracks, reasons, observed = [], [], 0
    all_tracks = result.get("objectAnnotations", [])
    if len(all_tracks) > cfg.max_tracks:
        reasons.append("OBJECT_TRACK_LIMIT")
    for index, track in enumerate(all_tracks[: cfg.max_tracks]):
        frames = track.get("frames", [])
        if observed + len(frames) > cfg.max_observations:
            reasons.append("OBJECT_OBSERVATION_LIMIT")
            break  # Never interpret a truncated track as an actual termination.
        confidence = float(track.get("confidence", 0))
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("Invalid track confidence")
        observations, previous = [], -1.0
        for frame in frames:
            time = offset(frame.get("timeOffset", "0s"))
            if time <= previous or time >= duration:
                raise ValueError("Duplicate/unsorted/out-of-range API timestamp")
            previous = time
            rect = frame["normalizedBoundingBox"]
            left, top, right, bottom = [
                float(rect.get(k, 0)) for k in ("left", "top", "right", "bottom")
            ]
            box = [left * width, top * height, (right - left) * width, (bottom - top) * height]
            if not all(math.isfinite(v) for v in box) or min(box[2:]) <= 0:
                raise ValueError("Invalid API bbox")
            observations.append({"time_sec": time, "bbox_xywh": box})
        observed += len(observations)
        tracks.append(
            {
                "track_id": f"annotation-0-track-{index}",
                "description": track.get("entity", {}).get("description", ""),
                "entity_metadata": track.get("entity", {}),
                "confidence": confidence,
                "version": track.get("version"),
                "observations": observations,
            }
        )
    if not shots:
        reasons.append("SHOT_OBSERVATIONS_MISSING")
    return {
        "version": "object-observations-v1",
        "width": width,
        "height": height,
        "duration_sec": duration,
        "tracks": tracks,
        "shots": shots,
        "incomplete_reasons": reasons,
    }


def load_observations(api: Path, source, cfg) -> tuple[dict, dict, dict]:
    request = json.loads((api / "request.json").read_text())
    if request.get("status") != "completed":
        raise ValueError("API run is not complete")
    if request.get("source_sha256") != source.sha256:
        raise ValueError("API input hash mismatch")
    raw_path = api / "raw_response.json"
    if sha256_file(raw_path) != request.get("response_sha256"):
        raise ValueError("API response hash mismatch")
    if source.rotation_ccw_deg or abs(source.video_origin_sec) > 1e-6:
        raise ValueError("Object profile currently requires zero video origin and no rotation")
    raw = json.loads(raw_path.read_text())
    parsed = parse_tracks(
        raw, source.display_width, source.display_height, source.duration_sec, cfg
    )
    return parsed, request, raw
