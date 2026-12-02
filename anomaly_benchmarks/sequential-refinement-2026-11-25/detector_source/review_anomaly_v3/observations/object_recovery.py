"""가림 전후의 같은 위치 외형과 이동하는 변화 영역을 보조 근거로 확인한다."""

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds


def inspect_recovery(frames, times, box, image_size, cfg, *, event_times):
    """외형 복원만으로 짧은 소실을 면제하지 않는다. 정밀 재식별은 아니다."""
    if len(frames) < 8 or len(frames) != len(times) or len(frames) > cfg.recovery_max_frames:
        return {"state": "unavailable", "reason": "RECOVERY_SAMPLE_COUNT"}
    gaps = np.diff(times)
    if gaps.min() <= 0 or gaps.max() > cfg.temporal_max_gap_sec:
        return {"state": "unavailable", "reason": "RECOVERY_SAMPLE_GAP"}
    left, top, right, bottom = pixel_bounds(box, image_size, frames[0].shape)
    if min(right - left, bottom - top) < 16:
        return {"state": "unavailable", "reason": "RECOVERY_REGION_TOO_SMALL"}
    patches = np.asarray([f[top:bottom, left:right] for f in frames], dtype=np.float32)
    first, last = patches[0], patches[-1]
    inner_start = int(np.argmin(abs(times - times[0] - cfg.recovery_anchor_sec)))
    inner_end = int(np.argmin(abs(times - times[-1] + cfg.recovery_anchor_sec)))
    error = abs(first - last)
    anchor_mae = max(
        float(abs(first - patches[inner_start]).mean()),
        float(abs(last - patches[inner_end]).mean()),
    )
    tile_mae = max(
        float(error[y : y + 16, x : x + 16].mean())
        for y in range(0, error.shape[0], 8)
        for x in range(0, error.shape[1], 8)
        if min(error[y : y + 16, x : x + 16].shape) >= 8
    )
    texture = min(float(first.std()), float(last.std()))
    correlation = float(np.corrcoef(first.ravel(), last.ravel())[0, 1]) if texture > 0 else 0.0
    reference = (first + last) / 2
    masks = abs(patches - reference) >= cfg.recovery_pixel_delta
    fractions = masks.mean(axis=(1, 2))
    peak = float(fractions.max())
    active = np.flatnonzero(fractions >= max(cfg.recovery_min_fraction, peak * 0.25))
    centers = []
    for index in active:
        yy, xx = np.nonzero(masks[index])
        centers.append([float(xx.mean()), float(yy.mean())])
    sweep = step = duration = active_gap = 0.0
    if len(centers) >= 2:
        points = np.asarray(centers)
        diagonal = float(np.hypot(right - left, bottom - top))
        sweep = float(np.linalg.norm(points[:, None] - points[None, :], axis=2).max() / diagonal)
        step = float(np.linalg.norm(np.diff(points, axis=0), axis=1).max() / diagonal)
        duration = float(times[active[-1]] - times[active[0]])
        active_gap = float(np.diff(times[active]).max())
    restored = (
        texture >= cfg.recovery_min_std
        and correlation >= cfg.recovery_min_correlation
        and float(error.mean()) <= cfg.recovery_max_mae
        and anchor_mae <= cfg.recovery_max_mae
        and tile_mae <= cfg.recovery_max_tile_mae
    )
    active_in_event = int(
        ((times[active] >= event_times[0] - 1e-6) & (times[active] <= event_times[1] + 1e-6)).sum()
    )
    moving = (
        active_in_event > 0
        and len(active) >= 5
        and duration >= cfg.recovery_min_motion_sec
        and active_gap <= cfg.temporal_max_gap_sec
        and cfg.recovery_min_sweep <= sweep
        and step <= cfg.recovery_max_step
    )
    return {
        "state": "measured",
        "times_sec": [float(t) for t in times],
        "return_mae": float(error.mean()),
        "return_max_tile_mae": tile_mae,
        "anchor_mae": anchor_mae,
        "texture_std": texture,
        "return_correlation": correlation,
        "active_frames": len(active),
        "active_frames_in_event": active_in_event,
        "active_duration_sec": duration,
        "active_max_gap_sec": active_gap,
        "changed_fraction_peak": peak,
        "centroid_sweep_diagonals": sweep,
        "centroid_max_step_diagonals": step,
        "appearance_restored": bool(restored),
        "moving_change_region": bool(moving),
        "recovered_moving_occlusion_possible": bool(restored and moving),
    }


def verify_recovery(path, events, times, image_size, shots, cfg):
    """예산/문맥 부족은 후보를 유지하며 기존 partial을 정상으로 바꾸지 않는다."""
    scheduled = {}
    wanted = set()
    for event in events:
        if event["status"] != "candidate" or event["kind"] != "change":
            continue
        temporal = event.get("temporal_context", {})
        reason = "RECOVERY_ABRUPT_OR_UNMEASURED"
        if (
            temporal.get("state") == "measured"
            and temporal["active_steps"] >= 2
            and temporal["peak_share"] <= cfg.recovery_max_peak_share
        ):
            start, end = (
                event["start_sec"] - cfg.recovery_context_sec,
                event["end_sec"] + cfg.recovery_context_sec,
            )
            reason = "RECOVERY_CONTEXT_BOUNDARY"
            if (
                start >= times[0]
                and end <= times[-1]
                and shot_at(start, shots) == event["shot_id"] == shot_at(end, shots)
            ):
                a, b = [int(np.argmin(abs(times - t))) for t in (start, end)]
                sequence = list(range(a, b + 1))
                reason = "RECOVERY_FRAME_BUDGET"
                if (
                    len(sequence) <= cfg.recovery_max_frames
                    and len(wanted.union(sequence)) <= cfg.recovery_frame_budget
                ):
                    scheduled[event["id"]] = sequence
                    wanted.update(sequence)
                    continue
        event["recovery_context"] = {"state": "unavailable", "reason": reason}
    if not wanted:
        return
    frames = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    factor = min(1.0, 320 / max(gray.size))
                    frames[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * factor), round(gray.height * factor)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event in events:
            if event["id"] not in scheduled:
                continue
            sequence = scheduled[event["id"]]
            measured = inspect_recovery(
                [frames[i] for i in sequence],
                times[sequence],
                event["bbox_xywh"],
                image_size,
                cfg,
                event_times=event["context_times"],
            )
            event["recovery_context"] = measured
            if measured.get("recovered_moving_occlusion_possible"):
                event["status"] = "deferred"
                event["guards"].append("RECOVERED_MOVING_OCCLUSION_POSSIBLE")
    except Exception as exc:
        # 선택적 보완 실패가 원래 후보를 없애지 않게 한다.
        for event in events:
            if event["id"] in scheduled and "recovery_context" not in event:
                event["recovery_context"] = {
                    "state": "unavailable",
                    "reason": "RECOVERY_FAILED",
                    "error_type": type(exc).__name__,
                }
