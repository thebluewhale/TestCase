"""보류된 종료에서 배경과 고유 외형의 급변 근거를 함께 재확인한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds
from review_anomaly_v3.observations.object_onset import inspect_onset
from review_anomaly_v3.observations.object_reacquisition import SearchBudget, classify_sequence

ALLOWED_GUARDS = {"SHOT_EDGE", "OVERLAP_OCCLUSION_POSSIBLE", "POSSIBLE_TRACK_SUCCESSOR"}


def eligible(event):
    if event["kind"] != "termination" or event["status"] != "deferred":
        return False
    reasons = set(event["guards"])
    return (
        bool(reasons)
        and reasons <= ALLOWED_GUARDS
        or (
            reasons == {"LOCAL_CONTENT_PRESERVED"}
            and event.get("onset_refinement", {}).get("reason") == "ONSET_SHOT_OR_VIDEO_BOUNDARY"
        )
    )


def stable_background(frames, boxes, image_size, cfg):
    """전후 대상 영역 밖의 배경을 전체 창에서 비교한다. 이동/컷 정합으로 면제하지 않는다."""
    mask = np.ones(frames[0].shape, dtype=bool)
    for box in boxes:
        left, top, right, bottom = pixel_bounds(box, image_size, mask.shape)
        mask[max(0, top - 2) : bottom + 2, max(0, left - 2) : right + 2] = False
    support = float(mask.mean())
    result = {"state": "unresolved", "support": support}
    if support < cfg.guard_background_min_fraction or int(mask.sum()) < 100:
        return result
    reference = frames[0][mask].astype(float)
    if float(reference.std()) < cfg.min_context_std:
        return result
    differences = np.abs(np.asarray([f[mask] for f in frames], dtype=float) - reference)
    mae = float(differences.mean(axis=1).max())
    changed = float((differences >= cfg.duplicate_pixel_delta).mean(axis=1).max())
    result.update(max_mae=mae, max_changed_fraction=changed)
    if mae <= cfg.patch_preserved_mae and changed <= cfg.guard_background_max_changed_fraction:
        result["state"] = "stable"
    return result


def verify_geometry(frames, times, box, image_size, cfg, deadline):
    """실제 급변 + 안정된 전후 외형/배경 + 두 후속 기하 대응을 모두 요구한다."""
    thumbs = [
        np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR)) for f in frames
    ]
    onset = inspect_onset(thumbs, times, box, image_size, cfg)
    result = {"state": "unresolved", "reason": "GUARD_NO_ABRUPT_ONSET", "onset": onset}
    if onset["state"] != "localized":
        return result
    start = onset["before_sec"]
    requested = [
        start - cfg.reference_sec,
        start,
        start + cfg.reference_sec,
        start + 2 * cfg.reference_sec,
    ]
    indices = [int(np.argmin(abs(times - t))) for t in requested]
    actual = times[indices]
    if (
        len(set(indices)) != 4
        or max(abs(actual - requested)) > cfg.min_pair_sec
        or max(np.diff(actual)) > cfg.max_pair_sec
    ):
        result["reason"] = "GUARD_TIME_RESOLUTION"
        return result
    prior, before, first, second = [frames[i] for i in indices]
    left, top, right, bottom = pixel_bounds(box, image_size, before.shape)
    match = classify_sequence(
        before,
        prior,
        [first, second],
        [left, top, right - left, bottom - top],
        actual[1:],
        cfg,
        deadline,
    )
    result["appearance"] = match
    if match["state"] != "reclassified":
        result["reason"] = "GUARD_NO_UNIQUE_GEOMETRIC_MATCH"
        return result
    match["reference_time_sec"] = float(actual[0])
    boxes = [box]
    for item in match["matches"]:
        x, y, w, h = item["bbox_xywh"]
        item["source_bbox_xywh"] = [
            x * image_size[0] / before.shape[1],
            y * image_size[1] / before.shape[0],
            w * image_size[0] / before.shape[1],
            h * image_size[1] / before.shape[0],
        ]
        boxes.append(item["source_bbox_xywh"])
    background = stable_background(thumbs, boxes, image_size, cfg)
    result["background"] = background
    if background["state"] != "stable":
        result["reason"] = "GUARD_BACKGROUND_CHANGED"
        return result
    result.update(state="supported", reason="GUARD_STABLE_BACKGROUND_AND_GEOMETRY")
    return result


def review_guarded_terminations(path, events, times, data, cfg):
    tracks = {t["track_id"]: t for t in data["tracks"]}
    scheduled, wanted = [], set()
    for event in events:
        if not eligible(event):
            continue
        reason = "GUARD_EVENT_BUDGET"
        if len(scheduled) < cfg.guard_review_max_events:
            start, end = (event["start_sec"] + d * cfg.guard_review_window_sec for d in (-1, 1))
            reason = "GUARD_VIDEO_BOUNDARY"
            if start >= times[0] and end <= times[-1]:
                indices = np.flatnonzero((times >= start - 1e-6) & (times <= end + 1e-6)).tolist()
                reason = "GUARD_FRAME_BUDGET_OR_SAMPLE_COUNT"
                if (
                    8 <= len(indices) <= cfg.temporal_max_frames
                    and len(wanted.union(indices)) <= cfg.guard_review_frame_budget
                ):
                    scheduled.append((event, indices))
                    wanted.update(indices)
                    continue
        event["guard_refinement"] = {"state": "unavailable", "reason": reason}
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.guard_review_max_seconds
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
            if time.monotonic() >= deadline:
                raise SearchBudget
            frames = [decoded[i] for i in indices]
            track = tracks[event["track_id"]]
            # 급변 시각을 먼저 찾고 직전 관측 영역에서 같은 검증을 수행한다.
            thumbs = [
                np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR))
                for f in frames
            ]
            rough = inspect_onset(
                thumbs, times[indices], event["bbox_xywh"], (data["width"], data["height"]), cfg
            )
            check = {"state": "unresolved", "reason": "GUARD_NO_ABRUPT_ONSET", "onset": rough}
            event["guard_refinement"] = check
            if rough["state"] != "localized":
                continue
            prior = [o for o in track["observations"] if o["time_sec"] <= rough["before_sec"]]
            if not prior or rough["before_sec"] - prior[-1]["time_sec"] > cfg.reference_sec * 1.5:
                check["reason"] = "GUARD_NO_PRIOR_OBSERVATION"
                continue
            box = prior[-1]["bbox_xywh"]
            if (
                min(
                    box[0] / data["width"],
                    box[1] / data["height"],
                    1 - (box[0] + box[2]) / data["width"],
                    1 - (box[1] + box[3]) / data["height"],
                )
                <= cfg.border_fraction
            ):
                check["reason"] = "GUARD_PRIOR_BORDER"
                continue
            event["guard_refinement"] = {"state": "pending"}
            check = verify_geometry(
                frames, times[indices], box, (data["width"], data["height"]), cfg, deadline
            )
            event["guard_refinement"] = check
            if check["state"] != "supported":
                continue
            before = check["onset"]["before_sec"]
            after = check["onset"]["after_sec"]
            if before != rough["before_sec"]:
                check.update(state="unresolved", reason="GUARD_PRIOR_REGION_DISAGREES")
                continue
            # 겹친 다른 트랙이 급변 전부터 보였다면 가림 대안을 유지한다.
            related = [tracks[t] for t in event.get("related_tracks", []) if t in tracks]
            if any(
                any(
                    abs(o["time_sec"] - before) <= cfg.reference_sec * 1.5
                    and o["time_sec"] <= before
                    and iou(o["bbox_xywh"], box) >= 0.2
                    for o in t["observations"]
                )
                for t in related
            ):
                check.update(state="unresolved", reason="GUARD_PREEXISTING_OCCLUDER")
                continue
            if related and not any(
                abs(o["time_sec"] - check["appearance"]["frame_times_sec"][1])
                <= cfg.reference_sec * 1.5
                and iou(o["bbox_xywh"], check["appearance"]["matches"][0]["source_bbox_xywh"])
                >= cfg.successor_iou
                for t in related
                for o in t["observations"]
            ):
                check.update(state="unresolved", reason="GUARD_SUCCESSOR_DISAGREES")
                continue
            original = copy.deepcopy({k: v for k, v in event.items() if k != "guard_refinement"})
            check["original"] = original
            event.update(
                start_sec=before,
                end_sec=after,
                context_times=[before, after],
                context_frame_times_sec=[before, after],
                bbox_xywh=box.copy(),
                status="candidate",
                guards=[],
                shot_id=shot_at(before, data["shots"]),
                image_context=check["onset"]["image_context"],
                termination_refinement=check["appearance"],
            )
    except Exception as exc:
        for event, _ in scheduled:
            result = event.get("guard_refinement")
            if (
                result is None
                or result.get("state") == "pending"
                or (result.get("state") == "supported" and "original" not in result)
            ):
                event["guard_refinement"] = {
                    "state": "unavailable",
                    "reason": "GUARD_TIME_BUDGET"
                    if isinstance(exc, SearchBudget)
                    else "GUARD_REVIEW_FAILED",
                    "error_type": type(exc).__name__,
                }
