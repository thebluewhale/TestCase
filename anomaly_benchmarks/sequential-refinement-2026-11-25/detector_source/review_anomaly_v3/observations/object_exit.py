"""추적 종료 전부터의 실제 연속 대응으로 화면 가장자리 퇴장을 검증한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds
from review_anomaly_v3.observations.object_guard_review import stable_background
from review_anomaly_v3.observations.object_reacquisition import SearchBudget


def inspect_exit(frames, times, box, image_size, ending, cfg, deadline):
    import cv2

    result = dict(state="unresolved", reason="EXIT_INSUFFICIENT_SEQUENCE")
    times = np.asarray(times)
    if not 8 <= len(frames) <= cfg.temporal_max_frames or len(frames) != len(times):
        return result
    split = int(np.searchsorted(times, ending))
    if (
        split < 5
        or len(times) - split < 3
        or np.diff(times).min() <= 0
        or np.diff(times).max() > cfg.temporal_max_gap_sec
    ):
        return result
    reference = frames[0]
    left, top, right, bottom = pixel_bounds(box, image_size, reference.shape)
    # 외곽 배경 혼입을 줄이되 전체 원래 영역과 별도로 보존한다.
    dx, dy = round((right - left) * 0.25), round((bottom - top) * 0.25)
    x0, y0 = left + dx, top + dy
    template = reference[y0 : bottom - dy, x0 : right - dx]
    h, w = template.shape
    if min(h, w) < 12 or template.std() < cfg.seed_tracking.min_std:
        result["reason"] = "EXIT_UNINFORMATIVE_TEMPLATE"
        return result
    height, width = reference.shape
    matches, positions = [], []
    result.update(
        matches=matches, frame_times_sec=times.tolist(), reference_time_sec=float(times[0])
    )
    velocity = None
    for n, (stamp, frame) in enumerate(zip(times, frames, strict=True)):
        if time.monotonic() >= deadline:
            raise SearchBudget
        ox = oy = 0
        patch = template
        predicted = None
        if n >= split:
            if velocity is None:
                velocity = np.polyfit(times[:n] - times[0], np.asarray(positions), 1)[0]
            predicted = np.asarray(positions[split - 1]) + velocity * (stamp - times[split - 1])
            px, py = np.rint(predicted).astype(int)
            ox, oy = max(0, -px), max(0, -py)
            ex, ey = min(w, width - px), min(h, height - py)
            if ex - ox < 12 or ey - oy < 12 or (ex - ox) * (ey - oy) < 0.4 * w * h:
                result["reason"] = "EXIT_INSUFFICIENT_VISIBLE_SUPPORT"
                return result
            patch = template[oy:ey, ox:ex]
        ph, pw = patch.shape
        scores = cv2.matchTemplate(frame, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, location = cv2.minMaxLoc(scores)
        x, y = location
        scores[max(0, y - ph // 2) : y + ph // 2 + 1, max(0, x - pw // 2) : x + pw // 2 + 1] = -1
        competitor = float(scores.max())
        point = np.array([x - ox, y - oy], dtype=float)
        match = dict(
            time_sec=float(stamp),
            score=float(score),
            competitor_score=competitor,
            bbox_xywh=[float(point[0] - dx), float(point[1] - dy), right - left, bottom - top],
            visible_template_fraction=float(ph * pw / (h * w)),
        )
        matches.append(match)
        if score < cfg.reacquire_min_score or score - competitor < cfg.reacquire_margin:
            result["reason"] = "EXIT_NO_UNIQUE_MATCH"
            return result
        reverse = cv2.matchTemplate(reference, frame[y : y + ph, x : x + pw], cv2.TM_CCOEFF_NORMED)
        _, rs, _, rl = cv2.minMaxLoc(reverse)
        match.update(
            reverse_score=float(rs), reverse_iou=iou([x0 + ox, y0 + oy, pw, ph], [*rl, pw, ph])
        )
        if rs < cfg.reacquire_min_score or match["reverse_iou"] < cfg.reacquire_consistency_iou:
            result["reason"] = "EXIT_REVERSE_MISMATCH"
            return result
        if predicted is not None and np.linalg.norm(point - predicted) > 3:
            result["reason"] = "EXIT_PATH_DISCONTINUITY"
            return result
        positions.append(point)
    positions = np.asarray(positions)
    steps = np.diff(positions, axis=0)
    lengths = np.linalg.norm(steps, axis=1)
    displacement = positions[-1] - positions[0]
    distance = float(np.linalg.norm(displacement))
    if lengths.min() < 0.5 or distance < cfg.motion_min_displacement_diagonals * np.hypot(w, h):
        result["reason"] = "EXIT_NOT_SUSTAINED"
        return result
    speeds = lengths / np.diff(times) / np.hypot(right - left, bottom - top)
    align = (steps @ displacement) / (lengths * distance)
    if (
        speeds.max() > min(cfg.motion_max_speed_diagonals, cfg.center_speed_diagonals / 2)
        or speeds.max() / np.median(speeds) > cfg.motion_max_speed_ratio
        or align.min() < cfg.motion_min_direction_cosine
    ):
        result["reason"] = "EXIT_DISCONTINUOUS_PATH"
        return result
    final = matches[-1]["bbox_xywh"]
    fx, fy, fw, fh = final
    touches = (
        (fx <= cfg.border_fraction * width and displacement[0] < 0)
        or (fx + fw >= (1 - cfg.border_fraction) * width and displacement[0] > 0)
        or (fy <= cfg.border_fraction * height and displacement[1] < 0)
        or (fy + fh >= (1 - cfg.border_fraction) * height and displacement[1] > 0)
    )
    if not touches:
        result["reason"] = "EXIT_BORDER_NOT_REACHED"
        return result
    for m in matches:
        b = m["bbox_xywh"]
        m["source_bbox_xywh"] = [
            b[0] * image_size[0] / width,
            b[1] * image_size[1] / height,
            b[2] * image_size[0] / width,
            b[3] * image_size[1] / height,
        ]
    thumbs = [
        np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR)) for f in frames
    ]
    background = stable_background(
        thumbs, [m["source_bbox_xywh"] for m in matches], image_size, cfg
    )
    result["background"] = background
    if background["state"] != "stable":
        result["reason"] = "EXIT_BACKGROUND_CHANGED"
        return result
    result.update(
        state="continuous",
        reason="CONTINUOUS_BORDER_EXIT",
        scope="Visible rigid path across track ending; no inference from absence",
        velocity_px_sec=velocity.tolist(),
    )
    return result


def verify_moving_exit(path, events, times, data, cfg):
    tracks = {t["track_id"]: t for t in data["tracks"]}
    scheduled, wanted = [], set()
    for event in events:
        if (
            event["status"] != "candidate"
            or event["codes"] != ["OBJECT_TRACK_END"]
            or event.get("termination_refinement", {}).get("reason")
            != "REACQUIRE_UNSTABLE_REFERENCE"
        ):
            continue
        event["motion_context"] = dict(state="unavailable", reason="EXIT_CONTEXT_OR_BUDGET")
        if len(scheduled) >= cfg.motion_max_events:
            continue
        start = event["start_sec"] - 0.3
        observations = [
            o for o in tracks[event["track_id"]]["observations"] if o["time_sec"] <= start + 1e-6
        ]
        if not observations or start - observations[-1]["time_sec"] > cfg.min_pair_sec:
            continue
        anchor = observations[-1]
        ids = np.flatnonzero(
            (times >= anchor["time_sec"] - 1e-6) & (times <= event["start_sec"] + 0.2 + 1e-6)
        ).tolist()
        if (
            not 8 <= len(ids) <= cfg.temporal_max_frames
            or len(wanted.union(ids)) > cfg.motion_frame_budget
            or any(shot_at(float(times[i]), data["shots"]) != event["shot_id"] for i in ids)
        ):
            continue
        scheduled.append((event, ids, anchor["bbox_xywh"]))
        wanted.update(ids)
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.motion_max_seconds
    frames = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise SearchBudget
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    scale = min(1.0, 640 / max(gray.size))
                    frames[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * scale), round(gray.height * scale)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event, ids, box in scheduled:
            context = inspect_exit(
                [frames[i] for i in ids],
                times[ids],
                box,
                (data["width"], data["height"]),
                event["start_sec"],
                cfg,
                deadline,
            )
            event["motion_context"] = context
            if context["state"] == "continuous":
                context["original"] = {
                    k: copy.deepcopy(event[k])
                    for k in ("status", "guards", "codes", "start_sec", "end_sec", "bbox_xywh")
                }
                event["status"] = "deferred"
                event["guards"] = [*event["guards"], "CONTINUOUS_OBJECT_MOTION"]
    except Exception as exc:
        for event, _, _ in scheduled:
            if event["motion_context"]["state"] == "unavailable":
                event["motion_context"].update(
                    reason="EXIT_TIME_BUDGET"
                    if isinstance(exc, SearchBudget)
                    else "EXIT_CHECK_FAILED",
                    error_type=type(exc).__name__,
                )
