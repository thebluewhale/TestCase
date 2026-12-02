"""종료 뒤 움직이는 외형이 모든 중간 프레임에서 연속인지 보수적으로 확인한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds
from review_anomaly_v3.observations.object_guard_review import stable_background
from review_anomaly_v3.observations.object_reacquisition import SearchBudget


def inspect_motion(frames, times, box, image_size, reference_sec, cfg, deadline):
    import cv2

    result = {"state": "unresolved", "reason": "MOTION_INSUFFICIENT_SEQUENCE"}
    if not 8 <= len(frames) <= cfg.temporal_max_frames or len(frames) != len(times):
        return result
    times = np.asarray(times)
    gaps = np.diff(times)
    reference_index = int(np.argmin(abs(times - reference_sec)))
    if (
        gaps.min() <= 0
        or gaps.max() > cfg.temporal_max_gap_sec
        or abs(times[reference_index] - reference_sec) > cfg.min_pair_sec
        or reference_index < 2
        or times[-1] - reference_sec < 2 * cfg.reference_sec - 1e-6
    ):
        return result
    reference = frames[reference_index]
    left, top, right, bottom = pixel_bounds(box, image_size, reference.shape)
    template = reference[top:bottom, left:right]
    if min(template.shape) < 12 or float(template.std()) < cfg.seed_tracking.min_std:
        result["reason"] = "MOTION_UNINFORMATIVE_TEMPLATE"
        return result
    height, width = template.shape
    reference_box = [left, top, width, height]
    matches = []
    result.update(
        frame_times_sec=times.tolist(),
        reference_time_sec=float(times[reference_index]),
        matches=matches,
    )
    for stamp, frame in zip(times, frames, strict=True):
        if time.monotonic() >= deadline:
            raise SearchBudget
        scores = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, location = cv2.minMaxLoc(scores)
        x, y = location
        scores[
            max(0, y - height // 2) : y + height // 2 + 1,
            max(0, x - width // 2) : x + width // 2 + 1,
        ] = -1
        competitor = float(scores.max())
        found = [x, y, width, height]
        match = {
            "time_sec": float(stamp),
            "score": float(score),
            "competitor_score": competitor,
            "bbox_xywh": found,
            "source_bbox_xywh": [
                x * image_size[0] / reference.shape[1],
                y * image_size[1] / reference.shape[0],
                width * image_size[0] / reference.shape[1],
                height * image_size[1] / reference.shape[0],
            ],
        }
        matches.append(match)
        if score < cfg.reacquire_min_score or score - competitor < cfg.reacquire_margin:
            result["reason"] = "MOTION_NO_UNIQUE_MATCH"
            return result
        reverse = cv2.matchTemplate(
            reference, frame[y : y + height, x : x + width], cv2.TM_CCOEFF_NORMED
        )
        _, reverse_score, _, reverse_location = cv2.minMaxLoc(reverse)
        match.update(
            reverse_score=float(reverse_score),
            reverse_iou=iou(reference_box, [*reverse_location, width, height]),
        )
        if (
            reverse_score < cfg.reacquire_min_score
            or match["reverse_iou"] < cfg.reacquire_consistency_iou
        ):
            result["reason"] = "MOTION_REVERSE_MISMATCH"
            return result
    positions = np.array([m["bbox_xywh"][:2] for m in matches], dtype=float)
    if np.max(np.linalg.norm(positions[: reference_index + 1] - [left, top], axis=1)) > 1.5:
        result["reason"] = "MOTION_UNSTABLE_REFERENCE"
        return result
    steps = np.diff(positions[reference_index:], axis=0)
    lengths = np.linalg.norm(steps, axis=1)
    active = np.flatnonzero(lengths >= 0.5)
    if len(active) < 4 or not np.array_equal(active, np.arange(active[0], len(lengths))):
        result["reason"] = "MOTION_NOT_SUSTAINED"
        return result
    motion_times = times[reference_index:]
    duration = float(motion_times[-1] - motion_times[active[0]])
    displacement = positions[-1] - positions[reference_index + active[0]]
    distance = float(np.linalg.norm(displacement))
    speeds = lengths / np.diff(motion_times) / np.hypot(width, height)
    if (
        distance < cfg.motion_min_displacement_diagonals * np.hypot(width, height)
        or duration < 2 * cfg.reference_sec - 1e-6
    ):
        result["reason"] = "MOTION_TOO_SHORT"
        return result
    alignment = (steps[active] @ displacement) / (lengths[active] * distance)
    speed_ratio = float(speeds[active].max() / np.median(speeds[active]))
    result.update(
        max_speed_diagonals=float(speeds.max()),
        speed_peak_ratio=speed_ratio,
        min_direction_cosine=float(alignment.min()),
        motion_duration_sec=duration,
    )
    if (
        speeds.max() > min(cfg.motion_max_speed_diagonals, cfg.center_speed_diagonals / 2)
        or speed_ratio > cfg.motion_max_speed_ratio
        or alignment.min() < cfg.motion_min_direction_cosine
    ):
        result["reason"] = "MOTION_DISCONTINUOUS_PATH"
        return result
    thumbs = [
        np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR)) for f in frames
    ]
    background = stable_background(
        thumbs, [m["source_bbox_xywh"] for m in matches], image_size, cfg
    )
    result["background"] = background
    if background["state"] != "stable":
        result["reason"] = "MOTION_BACKGROUND_CHANGED"
        return result
    result.update(
        state="continuous",
        reason="CONTINUOUS_OBJECT_MOTION",
        scope="Short rigid translation evidence; not identity or normal certification",
    )
    return result


def verify_continuous_motion(path, events, times, image_size, shots, cfg):
    scheduled, wanted = [], set()
    for event in events:
        if (
            event["status"] != "candidate"
            or event["codes"] != ["OBJECT_TRACK_END"]
            or event.get("termination_refinement", {}).get("reason")
            != "REACQUIRE_UNSTABLE_SUCCESSOR"
        ):
            continue
        reason = "MOTION_EVENT_BUDGET"
        if len(scheduled) < cfg.motion_max_events:
            start = event["start_sec"] - cfg.reference_sec
            end = event["start_sec"] + cfg.motion_follow_sec
            reason = "MOTION_CONTEXT_BOUNDARY"
            if (
                start >= times[0]
                and end <= times[-1]
                and shot_at(start, shots) == event["shot_id"] == shot_at(end, shots)
            ):
                indices = np.flatnonzero((times >= start - 1e-6) & (times <= end + 1e-6)).tolist()
                reason = "MOTION_FRAME_BUDGET"
                if (
                    8 <= len(indices) <= cfg.temporal_max_frames
                    and len(wanted.union(indices)) <= cfg.motion_frame_budget
                    and all(shot_at(float(times[i]), shots) == event["shot_id"] for i in indices)
                ):
                    scheduled.append((event, indices))
                    wanted.update(indices)
                    continue
        event["motion_context"] = {"state": "unavailable", "reason": reason}
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.motion_max_seconds
    decoded = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise SearchBudget
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    factor = min(1.0, 640 / max(gray.size))
                    decoded[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * factor), round(gray.height * factor)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event, indices in scheduled:
            result = inspect_motion(
                [decoded[i] for i in indices],
                times[indices],
                event["bbox_xywh"],
                image_size,
                event["start_sec"],
                cfg,
                deadline,
            )
            event["motion_context"] = result
            if result["state"] == "continuous":
                result["original"] = {
                    k: copy.deepcopy(event[k])
                    for k in ("status", "guards", "codes", "start_sec", "end_sec", "bbox_xywh")
                }
                event["status"] = "deferred"
                event["guards"] = [*event["guards"], "CONTINUOUS_OBJECT_MOTION"]
    except Exception as exc:
        for event, _ in scheduled:
            if "motion_context" not in event:
                event["motion_context"] = {
                    "state": "unavailable",
                    "reason": "MOTION_TIME_BUDGET"
                    if isinstance(exc, SearchBudget)
                    else "MOTION_CHECK_FAILED",
                    "error_type": type(exc).__name__,
                }
