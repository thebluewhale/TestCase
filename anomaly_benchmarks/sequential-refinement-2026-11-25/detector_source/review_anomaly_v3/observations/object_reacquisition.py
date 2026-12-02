"""이미 검출된 종료 후보의 유형만 보완한다. 후보 삭제/확정/새 추적 생성은 하지 않는다."""

import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at
from review_anomaly_v3.observations.object_context import pixel_bounds


class SearchBudget(Exception):
    pass


def search(image, template, cfg, deadline):
    import cv2

    candidates = []
    seen = set()

    def sweep(xs, ys):
        for sx in xs:
            for sy in ys:
                if time.monotonic() >= deadline:
                    raise SearchBudget
                if not 0.5 <= sx <= 2 or not 0.5 <= sy <= 2:
                    continue
                w, h = round(template.shape[1] * sx), round(template.shape[0] * sy)
                if (w, h) in seen or min(w, h) < 12 or w > image.shape[1] or h > image.shape[0]:
                    continue
                seen.add((w, h))
                scaled = cv2.resize(template, (w, h), interpolation=cv2.INTER_CUBIC)
                if float(scaled.std()) < cfg.seed_tracking.min_std:
                    continue
                scores = cv2.matchTemplate(image, scaled, cv2.TM_CCOEFF_NORMED)
                _, score, _, loc = cv2.minMaxLoc(scores)
                scores[
                    max(0, loc[1] - h // 2) : loc[1] + h // 2 + 1,
                    max(0, loc[0] - w // 2) : loc[0] + w // 2 + 1,
                ] = -1
                candidates.append((float(score), [loc[0], loc[1], w, h], float(scores.max())))

    sweep(cfg.seed_tracking.scales, cfg.seed_tracking.scales)
    if not candidates:
        return {"state": "no_match"}
    for delta in (0.05, 0.025):
        _, box, _ = max(candidates, key=lambda x: x[0])
        sx, sy = box[2] / template.shape[1], box[3] / template.shape[0]
        sweep([sx + i * delta for i in range(-2, 3)], [sy + i * delta for i in range(-2, 3)])
    # 축척을 정수 픽셀로 반올림할 때 빠진 인접 크기도 확인한다.
    _, box, _ = max(candidates, key=lambda x: x[0])
    sweep(
        [(box[2] + i) / template.shape[1] for i in range(-2, 3)],
        [(box[3] + i) / template.shape[0] for i in range(-2, 3)],
    )
    score, box, secondary = max(candidates, key=lambda x: x[0])
    competitor = max([secondary] + [s for s, b, _ in candidates if iou(box, b) < 0.2])
    state = (
        "matched"
        if score >= cfg.reacquire_min_score and score - competitor >= cfg.reacquire_margin
        else "ambiguous"
        if score >= cfg.reacquire_min_score
        else "no_match"
    )
    return {
        "state": state,
        "score": score,
        "competitor_score": competitor,
        "bbox_xywh": box,
        "evaluations": len(seen),
    }


def classify_sequence(before, previous, after, box, times, cfg, deadline):
    import cv2

    x, y, w, h = box
    template = before[y : y + h, x : x + w]
    if min(template.shape) < 12 or float(template.std()) < cfg.seed_tracking.min_std:
        return {"state": "unavailable", "reason": "REACQUIRE_DETAIL"}
    prior = previous[y : y + h, x : x + w]
    stable = float(cv2.matchTemplate(prior, template, cv2.TM_CCOEFF_NORMED)[0, 0])
    if float(prior.std()) < cfg.seed_tracking.min_std or stable < cfg.reacquire_min_score:
        return {
            "state": "unresolved",
            "reason": "REACQUIRE_UNSTABLE_REFERENCE",
            "reference_score": stable,
        }
    matches = []
    for frame in after:
        found = search(frame, template, cfg, deadline)
        matches.append(found)
        if found["state"] != "matched":
            return {
                "state": "unresolved",
                "reason": "REACQUIRE_NO_UNIQUE_MATCH",
                "matches": matches,
            }
        bx, by, bw, bh = found["bbox_xywh"]
        patch = cv2.resize(frame[by : by + bh, bx : bx + bw], (w, h), interpolation=cv2.INTER_CUBIC)
        reverse = cv2.matchTemplate(before, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(reverse)
        found["reverse_score"] = float(score)
        found["reverse_iou"] = iou(box, [loc[0], loc[1], w, h])
        if score < cfg.reacquire_min_score or found["reverse_iou"] < cfg.reacquire_consistency_iou:
            return {
                "state": "unresolved",
                "reason": "REACQUIRE_REVERSE_MISMATCH",
                "matches": matches,
            }
    if iou(matches[0]["bbox_xywh"], matches[1]["bbox_xywh"]) < cfg.reacquire_consistency_iou:
        return {"state": "unresolved", "reason": "REACQUIRE_UNSTABLE_SUCCESSOR", "matches": matches}
    codes = []
    metrics = []
    for index, match in enumerate(matches):
        bx, by, bw, bh = match["bbox_xywh"]
        area = abs(bw * bh / (w * h) - 1)
        aspect = abs((bw / bh) / (w / h) - 1)
        speed = float(
            np.hypot(bx + bw / 2 - x - w / 2, by + bh / 2 - y - h / 2)
            / np.hypot(w, h)
            / (times[index + 1] - times[0])
        )
        code = []
        if speed >= cfg.center_speed_diagonals:
            code.append("OBJECT_POSITION_JUMP")
        if area >= cfg.area_change:
            code.append("OBJECT_AREA_JUMP")
        if aspect >= cfg.aspect_change:
            code.append("OBJECT_ASPECT_JUMP")
        codes.append(code)
        metrics.append(
            {"area_change": area, "aspect_change": aspect, "center_speed_diagonals": speed}
        )
    if not codes[0] or codes[0] != codes[1]:
        return {
            "state": "unresolved",
            "reason": "REACQUIRE_NO_STABLE_GEOMETRIC_CHANGE",
            "matches": matches,
        }
    return {
        "state": "reclassified",
        "original_codes": ["OBJECT_TRACK_END"],
        "codes": codes[0],
        "reference_score": stable,
        "matches": matches,
        "geometry": metrics,
        "frame_times_sec": list(map(float, times)),
        "scope": "Appearance correspondence, not identity confirmation",
    }


def refine_terminations(path, events, times, image_size, shots, cfg):
    scheduled = []
    for event in events:
        if event["codes"] != ["OBJECT_TRACK_END"]:
            continue
        reason = "REACQUIRE_EVENT_BUDGET"
        if len(scheduled) < cfg.reacquire_max_events:
            start = event["start_sec"]
            requested = [
                start - cfg.reference_sec,
                start,
                start + cfg.reference_sec,
                start + 2 * cfg.reference_sec,
            ]
            reason = "REACQUIRE_BOUNDARY"
            if (
                requested[0] >= times[0]
                and requested[-1] <= times[-1]
                and all(shot_at(t, shots) == event["shot_id"] for t in requested)
            ):
                indices = [int(np.argmin(abs(times - t))) for t in requested]
                actual = times[indices]
                reason = "REACQUIRE_TIME_RESOLUTION"
                if (
                    len(set(indices)) == 4
                    and np.max(abs(actual - requested)) <= cfg.min_pair_sec
                    and np.max(np.diff(actual)) <= cfg.max_pair_sec
                ):
                    scheduled.append((event, indices))
                    continue
        event["termination_refinement"] = {"state": "unavailable", "reason": reason}
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.reacquire_max_seconds
    wanted = {i for _, indices in scheduled for i in indices}
    frames = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise SearchBudget
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    factor = min(1.0, 640 / max(gray.size))
                    frames[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * factor), round(gray.height * factor)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event, indices in scheduled:
            prior, first, second, third = [frames[i] for i in indices]
            left, top, right, bottom = pixel_bounds(event["bbox_xywh"], image_size, first.shape)
            result = classify_sequence(
                first,
                prior,
                [second, third],
                [left, top, right - left, bottom - top],
                times[indices[1:]],
                cfg,
                deadline,
            )
            result["reference_time_sec"] = float(times[indices[0]])
            for match in result.get("matches", []):
                if "bbox_xywh" in match:
                    x, y, w, h = match["bbox_xywh"]
                    match["source_bbox_xywh"] = [
                        x * image_size[0] / first.shape[1],
                        y * image_size[1] / first.shape[0],
                        w * image_size[0] / first.shape[1],
                        h * image_size[1] / first.shape[0],
                    ]
            event["termination_refinement"] = result
            if result["state"] == "reclassified":
                event["codes"] = result["codes"]
                event["metrics"]["reacquisition_min_score"] = min(
                    m["score"] for m in result["matches"]
                )
    except Exception as exc:
        for event, _ in scheduled:
            if "termination_refinement" not in event:
                event["termination_refinement"] = {
                    "state": "unavailable",
                    "reason": "REACQUIRE_TIME_BUDGET"
                    if isinstance(exc, SearchBudget)
                    else "REACQUIRE_FAILED",
                    "error_type": type(exc).__name__,
                }
