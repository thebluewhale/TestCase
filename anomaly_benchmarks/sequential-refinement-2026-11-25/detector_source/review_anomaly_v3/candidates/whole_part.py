"""전체/부분 관측의 시간적 중첩 근거. 분류명만으로 가림을 면제하지 않는다."""

import numpy as np


def whole_part_support(data, track, other, stamp, cfg):
    if not data.get("review_whole_part"):
        return None
    names = {track["description"].lower(), other["description"].lower()}
    if names != {"person", "clothing"}:
        return None
    recent = [
        o for o in track["observations"] if stamp - cfg.part_window_sec <= o["time_sec"] <= stamp
    ]
    pairs = []
    for obs in recent:
        eligible = [
            o
            for o in other["observations"]
            if abs(o["time_sec"] - obs["time_sec"]) <= cfg.min_pair_sec and o["time_sec"] <= stamp
        ]
        if eligible:
            pairs.append((obs, min(eligible, key=lambda o: abs(o["time_sec"] - obs["time_sec"]))))
    if (
        len(pairs) < cfg.part_min_samples
        or pairs[-1][0]["time_sec"] - pairs[0][0]["time_sec"] < cfg.part_min_duration_sec - 1e-6
    ):
        return None
    if stamp - pairs[-1][0]["time_sec"] > cfg.reference_sec * 1.5:
        return None
    offsets, ratios, overlaps = [], [], []
    for first, second in pairs:
        a, b = np.array(first["bbox_xywh"]), np.array(second["bbox_xywh"])
        area_a, area_b = np.prod(a[2:]), np.prod(b[2:])
        ext = np.maximum(0, np.minimum(a[:2] + a[2:], b[:2] + b[2:]) - np.maximum(a[:2], b[:2]))
        inter = float(np.prod(ext))
        overlap = inter / (area_a + area_b - inter)
        if overlap < cfg.part_min_iou:
            return None
        overlaps.append(float(overlap))
        offsets.append((a[:2] + a[2:] / 2 - b[:2] - b[2:] / 2) / np.hypot(*a[2:]))
        ratios.append(a[2:] / b[2:])
    offset_variation = float(
        np.linalg.norm(np.array(offsets) - np.median(offsets, axis=0), axis=1).max()
    )
    scale_variation = float(np.max(np.abs(np.array(ratios) / np.median(ratios, axis=0) - 1)))
    if (
        offset_variation > cfg.part_max_relative_variation
        or scale_variation > cfg.part_max_scale_variation
    ):
        return None
    proof = {
        "state": "whole_part_possible",
        "track_id": track["track_id"],
        "related_track": other["track_id"],
        "time_sec": stamp,
        "sample_times_sec": [p[0]["time_sec"] for p in pairs],
        "minimum_iou": min(overlaps),
        "offset_variation": offset_variation,
        "scale_variation": scale_variation,
        "suppressed_guard": "OVERLAP_OCCLUSION_POSSIBLE",
        "scope": "Co-located whole/part observations; other occluders and anomalies still checked",
    }
    reviews = data.setdefault("whole_part_reviews", [])
    prior = next(
        (
            p
            for p in reviews
            if (p["track_id"], p["related_track"], p["time_sec"])
            == (proof["track_id"], proof["related_track"], stamp)
        ),
        None,
    )
    if prior:
        return prior
    if len(reviews) >= cfg.part_max_reviews:
        return None
    reviews.append(proof)
    return proof
