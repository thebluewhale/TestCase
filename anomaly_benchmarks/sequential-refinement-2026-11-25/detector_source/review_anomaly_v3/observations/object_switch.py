"""두 외형이 전 구간에 따로 존재할 때만 추적 연결 오류를 보류한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds
from review_anomaly_v3.observations.object_reacquisition import SearchBudget


def correspondence(frame, template, anchor, anchor_box, cfg, deadline):
    import cv2

    if time.monotonic() >= deadline:
        raise SearchBudget
    h, w = template.shape
    scores = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    scores[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = -1
    margin = float(score - scores.max())
    result = {"bbox_xywh": [x, y, w, h], "score": float(score), "margin": margin}
    if score < cfg.reacquire_min_score or margin < cfg.reacquire_margin:
        return {**result, "valid": False}
    reverse = cv2.matchTemplate(anchor, frame[y : y + h, x : x + w], cv2.TM_CCOEFF_NORMED)
    _, reverse_score, _, location = cv2.minMaxLoc(reverse)
    overlap = iou(anchor_box, [*location, w, h])
    return {
        **result,
        "reverse_score": float(reverse_score),
        "reverse_iou": overlap,
        "valid": bool(
            reverse_score >= cfg.reacquire_min_score and overlap >= cfg.reacquire_consistency_iou
        ),
    }


def overlap_fraction(a, b):
    extent = np.maximum(
        0, np.minimum(np.array(a[:2]) + a[2:], np.array(b[:2]) + b[2:]) - np.maximum(a[:2], b[:2])
    )
    return float(np.prod(extent) / min(a[2] * a[3], b[2] * b[3]))


def inspect_switch(frames, times, boxes, image_size, cfg, deadline):
    result = {"state": "unresolved", "reason": "SWITCH_INSUFFICIENT_SEQUENCE"}
    times = np.asarray(times)
    if not 4 <= len(frames) <= cfg.switch_max_frames or len(frames) != len(times):
        return result
    if (
        np.diff(times).min() <= 0
        or np.diff(times).max() > cfg.temporal_max_gap_sec
        or times[-1] - times[0] < cfg.reference_sec - 1e-6
    ):
        return result
    result.update(
        frame_times_sec=times.tolist(),
        paths=[],
        analysis_size=[frames[0].shape[1], frames[0].shape[0]],
        source_size=list(image_size),
    )
    for endpoint, box in zip((0, len(frames) - 1), boxes, strict=True):
        x, y, w, h = box
        if x < 0 or y < 0 or x + w > image_size[0] or y + h > image_size[1]:
            result["reason"] = "SWITCH_REGION_BOUNDARY"
            return result
        left, top, right, bottom = pixel_bounds(box, image_size, frames[endpoint].shape)
        template = frames[endpoint][top:bottom, left:right]
        if min(template.shape) < 12 or float(template.std()) < cfg.seed_tracking.min_std:
            result["reason"] = "SWITCH_UNINFORMATIVE_TEMPLATE"
            return result
        anchor_box = [left, top, right - left, bottom - top]
        other = len(frames) - 1 if endpoint == 0 else 0
        cross = correspondence(frames[other], template, frames[endpoint], anchor_box, cfg, deadline)
        if not cross["valid"]:
            result.update(reason="SWITCH_ENDPOINT_NOT_PRESERVED", failed_match=cross)
            return result
        ox, oy, ow, oh = cross["bbox_xywh"]
        # 양 끝의 원본 외형만 사용한다. 중간 프레임으로 템플릿을 갱신하지 않는다.
        anchors = [
            (endpoint, template, anchor_box),
            (other, frames[other][oy : oy + oh, ox : ox + ow], cross["bbox_xywh"]),
        ]
        path = {"endpoint_index": endpoint, "cross_match": cross, "matches": []}
        result["paths"].append(path)
        for stamp, frame in zip(times, frames, strict=True):
            attempts = [
                {
                    **correspondence(frame, tpl, frames[idx], abox, cfg, deadline),
                    "anchor_index": idx,
                }
                for idx, tpl, abox in anchors
            ]
            valid = [m for m in attempts if m["valid"]]
            if not valid:
                result.update(reason="SWITCH_FRAME_NOT_PRESERVED", failed_matches=attempts)
                return result
            if (
                len(valid) == 2
                and iou(valid[0]["bbox_xywh"], valid[1]["bbox_xywh"])
                < cfg.reacquire_consistency_iou
            ):
                result["reason"] = "SWITCH_ANCHOR_DISAGREEMENT"
                return result
            chosen = max(valid, key=lambda m: m["score"])
            path["matches"].append({**chosen, "time_sec": float(stamp), "anchor_matches": attempts})
    first, second = [p["matches"] for p in result["paths"]]
    if any(
        overlap_fraction(a["bbox_xywh"], b["bbox_xywh"]) > cfg.switch_max_overlap
        for a, b in zip(first, second, strict=True)
    ):
        result["reason"] = "SWITCH_OBJECTS_NOT_SEPARATE"
        return result
    # 진짜 급격한 이동/카메라 컷을 따로 존재한다는 이유만으로 면제하지 않는다.
    paths = [np.array([m["bbox_xywh"][:2] for m in p], dtype=float) for p in (first, second)]
    steps = [np.diff(p, axis=0) for p in paths]
    diagonal = float(np.hypot(*frames[0].shape))
    max_speed = max(
        float((np.linalg.norm(s, axis=1) / np.diff(times) / diagonal).max()) for s in steps
    )
    smallest = min(float(np.hypot(*p[0]["bbox_xywh"][2:])) for p in (first, second))
    disagreement = float(np.linalg.norm(steps[0] - steps[1], axis=1).max() / smallest)
    result.update(max_speed_frame_diagonals=max_speed, relative_step_diagonals=disagreement)
    if (
        max_speed > cfg.switch_max_speed_frame_diagonals
        or disagreement > cfg.switch_max_relative_step
    ):
        result["reason"] = "SWITCH_DISCONTINUOUS_PATH"
        return result
    result.update(
        state="separate",
        reason="DISTINCT_OBJECTS_PERSIST",
        scope="Short association check; not identity or normal certification",
    )
    return result


def verify_track_switch(path, events, times, data, cfg):
    scheduled, wanted = [], set()
    tracks = {t["track_id"]: t for t in data["tracks"]}
    for event in events:
        if (
            event["status"] != "candidate"
            or event["kind"] != "change"
            or len(event["raw_ids"]) != 1
        ):
            continue
        reason = "SWITCH_EVENT_BUDGET"
        if len(scheduled) < cfg.switch_max_events:
            obs = tracks[event["track_id"]]["observations"]
            ends = [
                next((o for o in obs if abs(o["time_sec"] - t) < 1e-6), None)
                for t in (event["start_sec"], event["end_sec"])
            ]
            indices = np.flatnonzero(
                (times >= event["start_sec"] - 1e-6) & (times <= event["end_sec"] + 1e-6)
            ).tolist()
            reason = "SWITCH_CONTEXT_UNAVAILABLE"
            if (
                all(ends)
                and 4 <= len(indices) <= cfg.switch_max_frames
                and all(
                    shot_at(float(times[i]), data["shots"]) == event["shot_id"] for i in indices
                )
            ):
                if (
                    max(
                        abs(times[indices[0]] - event["start_sec"]),
                        abs(times[indices[-1]] - event["end_sec"]),
                    )
                    <= cfg.min_pair_sec
                ):
                    reason = "SWITCH_FRAME_BUDGET"
                    if len(wanted.union(indices)) <= cfg.switch_frame_budget:
                        scheduled.append((event, indices, [o["bbox_xywh"] for o in ends]))
                        wanted.update(indices)
                        continue
        event["switch_context"] = {"state": "unavailable", "reason": reason}
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.switch_max_seconds
    decoded = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise SearchBudget
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    scale = min(1.0, 640 / max(gray.size))
                    decoded[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * scale), round(gray.height * scale)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event, indices, boxes in scheduled:
            result = inspect_switch(
                [decoded[i] for i in indices],
                times[indices],
                boxes,
                (data["width"], data["height"]),
                cfg,
                deadline,
            )
            event["switch_context"] = result
            if result["state"] == "separate":
                result["original"] = {
                    k: copy.deepcopy(event[k])
                    for k in ("status", "guards", "codes", "start_sec", "end_sec", "bbox_xywh")
                }
                event["status"] = "deferred"
                event["guards"] = [*event["guards"], "DISTINCT_OBJECTS_PERSIST"]
    except Exception as exc:
        for event, _, _ in scheduled:
            if "switch_context" not in event:
                event["switch_context"] = {
                    "state": "unavailable",
                    "reason": "SWITCH_TIME_BUDGET"
                    if isinstance(exc, SearchBudget)
                    else "SWITCH_CHECK_FAILED",
                    "error_type": type(exc).__name__,
                }
