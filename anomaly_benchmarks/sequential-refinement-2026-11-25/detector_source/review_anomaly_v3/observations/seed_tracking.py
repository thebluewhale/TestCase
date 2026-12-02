"""첫 프레임 탐색 박스에서 시작하는 제한된 외형 추적. GT/파일명 기반 분기 없음."""

import math
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at


def initial_boxes(record, data, cfg):
    selected, diagnostics = [], []
    width, height = data["width"], data["height"]
    for index, seed in enumerate(record["observation"]["objects"][: cfg.max_seeds]):
        b = seed["bbox"]
        box = [
            b["x_min"] * width,
            b["y_min"] * height,
            (b["x_max"] - b["x_min"]) * width,
            (b["y_max"] - b["y_min"]) * height,
        ]
        covered = any(
            sum(
                0 <= o["time_sec"] <= 0.5 and iou(box, o["bbox_xywh"]) >= cfg.api_overlap_iou
                for o in tr["observations"]
            )
            >= 3
            for tr in data["tracks"]
            if tr["confidence"] >= 0.5
        )
        if covered or any(iou(box, other["box"]) >= 0.6 for other in selected):
            diagnostics.append(
                {"seed": index, "state": "API_ALREADY_OBSERVED" if covered else "DUPLICATE_SEED"}
            )
            continue
        selected.append({"id": f"seed-{index}", "description": seed["description"], "box": box})
    return selected, diagnostics


def match(image, template, previous, cfg):
    import cv2

    # 휘도 기반 비교로 인코딩 색차 서브샘플링의 축척 오차를 줄인다.
    image = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    template = cv2.cvtColor(template, cv2.COLOR_RGB2GRAY)
    x, y, w, h = previous
    radius = max(8, round(max(w, h) * 0.25))
    left, top = max(0, x - radius), max(0, y - radius)
    right, bottom = min(image.shape[1], x + w + radius), min(image.shape[0], y + h + radius)
    patch = image[top:bottom, left:right]
    current = cv2.resize(template, (w, h), interpolation=cv2.INTER_CUBIC)
    if patch.shape[0] >= h and patch.shape[1] >= w:
        scores = cv2.matchTemplate(patch, current, cv2.TM_CCOEFF_NORMED)
        _, value, _, loc = cv2.minMaxLoc(scores)
        if value >= cfg.strong_match:
            return [loc[0] + left, loc[1] + top, w, h], float(value), "local"
    candidates = []
    for sx in cfg.scales:
        for sy in cfg.scales:
            tw, th = round(template.shape[1] * sx), round(template.shape[0] * sy)
            if min(tw, th) < cfg.min_side_px or tw > image.shape[1] or th > image.shape[0]:
                continue
            scaled = cv2.resize(template, (tw, th), interpolation=cv2.INTER_CUBIC)
            scores = cv2.matchTemplate(image, scaled, cv2.TM_CCOEFF_NORMED)
            _, value, _, loc = cv2.minMaxLoc(scores)
            box = [loc[0], loc[1], tw, th]
            # 같은 물체 근처의 인접 봉우리를 제외하고 다른 위치의 경쟁 외형을 기록한다.
            scores[
                max(0, loc[1] - th // 2) : loc[1] + th // 2 + 1,
                max(0, loc[0] - tw // 2) : loc[0] + tw // 2 + 1,
            ] = -1
            second = float(scores.max())
            candidates.append((float(value), box, second))
    if not candidates:
        return None, 0.0, "no_match"
    candidates.sort(key=lambda c: c[0], reverse=True)
    value, box, second = candidates[0]
    second = max([second] + [v for v, b, _ in candidates[1:] if iou(box, b) < 0.2])
    if value < cfg.min_match:
        return None, value, "appearance_lost"
    if value - second < cfg.ambiguity_margin:
        return None, value, "ambiguous_match"
    return box, value, "global"


def track_seeds(path, record, data, cfg):
    selected, diagnostics = initial_boxes(record, data, cfg)
    output = {
        "version": "seed-tracking-v1",
        "tracks": [],
        "diagnostics": diagnostics,
        "selected_seeds": len(selected),
        "incomplete_reasons": [],
        "sample_times_sec": [],
        "scope": "First frame only; fixed template; no full object inventory or identity guarantee",
        "discovery_limited": record["observation"]["limited"],
    }
    if not selected:
        return output
    import cv2

    if (record["width"], record["height"]) != (data["width"], data["height"]):
        raise ValueError("SEED_DIMENSION_MISMATCH")
    scale = min(1.0, cfg.max_width / data["width"])
    size = (round(data["width"] * scale), round(data["height"] * scale))
    factor_x, factor_y = data["width"] / size[0], data["height"] / size[1]
    active = []
    clock = time.perf_counter()
    next_time = 0.0
    with av.open(str(path)) as container:
        for frame in container.decode(video=0):
            t = float(frame.pts * frame.time_base)
            if t + 1e-6 < next_time:
                continue
            if (
                len(output["sample_times_sec"]) >= cfg.max_frames
                or time.perf_counter() - clock > cfg.max_seconds
            ):
                output["incomplete_reasons"].append("SEED_TRACKING_BUDGET")
                for item in active:
                    item["track"]["end_state"] = "budget"
                break
            next_time = t + cfg.sample_interval_sec - 1e-6
            output["sample_times_sec"].append(t)
            image = np.asarray(frame.to_image().resize(size, Image.Resampling.BILINEAR))
            if not active and t == 0:
                for seed in selected:
                    x, y, w, h = seed["box"]
                    left, top = max(0, math.floor(x / factor_x)), max(0, math.floor(y / factor_y))
                    right, bottom = (
                        min(size[0], math.ceil((x + w) / factor_x)),
                        min(size[1], math.ceil((y + h) / factor_y)),
                    )
                    template = image[top:bottom, left:right].copy()
                    if (
                        min(template.shape[:2]) < cfg.min_side_px
                        or np.mean(np.std(template.astype(float), axis=(0, 1))) < cfg.min_std
                    ):
                        diagnostics.append(
                            {"seed": seed["id"], "state": "INSUFFICIENT_SEED_DETAIL"}
                        )
                        output["incomplete_reasons"].append("SEED_DETAIL_UNVERIFIABLE")
                        continue
                    track = {
                        "track_id": seed["id"],
                        "description": seed["description"],
                        "confidence": 1.0,
                        "method": "fixed-template-NCC; score is not identity probability",
                        "observations": [],
                        "end_state": "video_end",
                    }
                    active.append(
                        {
                            "track": track,
                            "template": template,
                            "box": [left, top, right - left, bottom - top],
                            "scores": [],
                            "shot": shot_at(0, data["shots"]),
                        }
                    )
                    output["tracks"].append(track)
            for item in list(active):
                tr = item["track"]
                if shot_at(t, data["shots"]) != item["shot"]:
                    tr["end_state"] = "shot_change"
                    active.remove(item)
                    continue
                box, score, mode = (
                    (item["box"], 1.0, "initial")
                    if t == 0
                    else match(image, item["template"], item["box"], cfg)
                )
                if box is None:
                    scores = item["scores"][-3:]
                    recent_strong = len(scores) >= 3 and min(scores) >= cfg.strong_match
                    tr["end_state"] = (
                        "abrupt_loss" if mode == "appearance_lost" and recent_strong else mode
                    )
                    diagnostics.append(
                        {
                            "track_id": tr["track_id"],
                            "state": tr["end_state"],
                            "time_sec": t,
                            "match_score": score,
                        }
                    )
                    if tr["end_state"] != "abrupt_loss":
                        output["incomplete_reasons"].append("SEED_APPEARANCE_UNRESOLVED")
                    active.remove(item)
                    continue
                item["box"] = box
                item["scores"].append(score)
                x, y, w, h = box
                tr["observations"].append(
                    {
                        "time_sec": t,
                        "bbox_xywh": [x * factor_x, y * factor_y, w * factor_x, h * factor_y],
                        "appearance_score": score,
                        "search": mode,
                    }
                )
            if not active:
                break
    output["elapsed_sec"] = time.perf_counter() - clock
    output["incomplete_reasons"] = sorted(set(output["incomplete_reasons"]))
    output["opencv_version"] = cv2.__version__
    return output
