"""Experimental integer-translation correspondence; no labels or reference assets.

Matching uses a context ring outside the candidate. Only localization uses a softened
image/coarse sampling. Quality comparisons always use unwarped source pixels.
Unresolved matches must never be interpreted as evidence of normality.
"""

from dataclasses import asdict, dataclass

import numpy as np
from PIL import Image, ImageFilter

from review_anomaly_v3.observations.visual import METRICS, measure


@dataclass(frozen=True)
class MotionConfig:
    margin_px: int = 32
    exclusion_margin_px: int = 4
    radius_px: int = 32
    coarse_step_px: int = 4
    coarse_blur_radius: float = 2.0
    min_context_std: float = 5.0
    max_context_mae: float = 5.0
    uniqueness_distance_px: int = 8
    min_uniqueness_gap: float = 0.2
    min_uniqueness_ratio: float = 1.15
    max_roundtrip_px: int = 1
    max_sample_gap_sec: float = 0.5
    max_chain_sec: float = 3.0
    max_hops: int = 12
    max_center_mae: float = 5.0
    preserved_gradient_ratio: float = 0.7
    preserved_detail_ratio: float = 0.8
    max_flat_gradient: float = 1.0
    flat_delta: float = 0.75

    def __post_init__(self):
        if (
            self.margin_px <= self.exclusion_margin_px
            or self.exclusion_margin_px < 0
            or self.coarse_step_px < 1
            or self.radius_px < self.coarse_step_px
            or self.uniqueness_distance_px < self.coarse_step_px
            or self.max_hops < 1
        ):
            raise ValueError("Invalid motion search geometry/budget")
        if any(not np.isfinite(v) or v < 0 for v in asdict(self).values()):
            raise ValueError("Motion configuration must be finite and nonnegative")


DEFAULT_CONFIG = MotionConfig()


def soften(gray, cfg):
    return np.asarray(
        Image.fromarray(gray).filter(ImageFilter.GaussianBlur(cfg.coarse_blur_radius)),
        dtype=np.uint8,
    )


def _search(source, target, source_soft, target_soft, box, cfg):
    x0, y0, x1, y1 = map(int, box)
    m, pad, step, radius = (
        cfg.margin_px,
        cfg.exclusion_margin_px,
        cfg.coarse_step_px,
        cfg.radius_px,
    )
    height, width = source.shape
    left, top, right, bottom = x0 - m, y0 - m, x1 + m, y1 + m
    if left < 0 or top < 0 or right > width or bottom > height:
        return {"status": "unresolved", "reason": "CONTEXT_OUTSIDE_FRAME"}
    mask = np.ones((bottom - top, right - left), dtype=bool)
    mask[m - pad : y1 - y0 + m + pad, m - pad : x1 - x0 + m + pad] = False
    template = source[top:bottom, left:right].astype(np.float32)
    context_std = float(template[mask].std())
    if context_std < cfg.min_context_std:
        return {"status": "unresolved", "reason": "LOW_CONTEXT_TEXTURE", "context_std": context_std}
    dx_min, dx_max = max(-radius, -left), min(radius, width - right)
    dy_min, dy_max = max(-radius, -top), min(radius, height - bottom)
    dxs = np.arange(dx_min, dx_max + 1, step, dtype=int)
    dys = np.arange(dy_min, dy_max + 1, step, dtype=int)
    # Always include zero, including searches near an image edge.
    dxs, dys = np.unique(np.append(dxs, 0)), np.unique(np.append(dys, 0))
    offsets = np.array([(dx, dy) for dy in dys for dx in dxs])
    yy, xx = np.nonzero(mask[::step, ::step])
    yy, xx = yy * step, xx * step
    values = target_soft[top + offsets[:, 1, None] + yy, left + offsets[:, 0, None] + xx].astype(
        np.float32
    )
    errors = np.abs(values - source_soft[top + yy, left + xx]).mean(axis=1)
    best = int(np.argmin(errors))
    coarse_dx, coarse_dy = offsets[best]
    distant = np.max(abs(offsets - offsets[best]), axis=1) >= cfg.uniqueness_distance_px
    if not distant.any():
        return {"status": "unresolved", "reason": "INSUFFICIENT_SEARCH_ALTERNATIVES"}
    first, second = float(errors[best]), float(errors[distant].min())
    if second - first < cfg.min_uniqueness_gap or second < cfg.min_uniqueness_ratio * max(
        first, 0.1
    ):
        return {
            "status": "unresolved",
            "reason": "AMBIGUOUS_CONTEXT_MATCH",
            "coarse_mae": first,
            "alternative_mae": second,
        }
    yy, xx = np.nonzero(mask)
    fine = np.array(
        [
            (dx, dy)
            for dy in range(max(dy_min, coarse_dy - step), min(dy_max, coarse_dy + step) + 1)
            for dx in range(max(dx_min, coarse_dx - step), min(dx_max, coarse_dx + step) + 1)
        ]
    )
    values = target[top + fine[:, 1, None] + yy, left + fine[:, 0, None] + xx].astype(np.float32)
    errors = np.abs(values - template[mask]).mean(axis=1)
    best = int(np.argmin(errors))
    dx, dy = map(int, fine[best])
    mae = float(errors[best])
    result = {
        "context_mae": mae,
        "context_std": context_std,
        "coarse_mae": first,
        "alternative_mae": second,
        "offset_px": [dx, dy],
    }
    if abs(dx) == radius or abs(dy) == radius:
        return {**result, "status": "unresolved", "reason": "SEARCH_RADIUS_REACHED"}
    if mae > cfg.max_context_mae:
        return {**result, "status": "unresolved", "reason": "CONTEXT_CHANGED"}
    return {**result, "status": "matched", "box_px": [x0 + dx, y0 + dy, x1 + dx, y1 + dy]}


def match_pair(source, target, box, cfg=DEFAULT_CONFIG, source_soft=None, target_soft=None):
    if (
        source.ndim != 2
        or source.shape != target.shape
        or source.dtype != np.uint8
        or target.dtype != np.uint8
    ):
        raise ValueError("Motion input must be equally sized uint8 source-luma images")
    if len(box) != 4 or any(int(v) != v for v in box):
        raise ValueError("Motion bbox must contain four integer coordinates")
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= source.shape[1] and 0 <= y0 < y1 <= source.shape[0]):
        raise ValueError("Motion bbox is outside the source")
    source_soft = soften(source, cfg) if source_soft is None else source_soft
    target_soft = soften(target, cfg) if target_soft is None else target_soft
    forward = _search(source, target, source_soft, target_soft, box, cfg)
    if forward["status"] != "matched":
        return forward
    backward = _search(target, source, target_soft, source_soft, forward["box_px"], cfg)
    if backward["status"] != "matched":
        return {
            "status": "unresolved",
            "reason": "REVERSE_MATCH_FAILED",
            "forward": forward,
            "backward": backward,
        }
    error = int(np.max(abs(np.asarray(backward["box_px"]) - box)))
    return {
        "status": "matched" if error <= cfg.max_roundtrip_px else "unresolved",
        "reason": "ROUNDTRIP_VERIFIED" if error <= cfg.max_roundtrip_px else "ROUNDTRIP_MISMATCH",
        "box_px": forward["box_px"],
        "roundtrip_error_px": error,
        "forward": forward,
        "backward": backward,
    }


def track_reference(frames, soft_frames, times, scenes, start, end, box, cfg=DEFAULT_CONFIG):
    if start == end or abs(times[end] - times[start]) > cfg.max_chain_sec + 1e-9:
        return {"status": "unresolved", "reason": "REFERENCE_TIME_OUTSIDE_BUDGET"}
    if abs(end - start) > cfg.max_hops:
        return {"status": "unresolved", "reason": "HOP_BUDGET"}
    direction = 1 if end > start else -1
    hops, current_box = [], list(box)
    for a in range(start, end, direction):
        b = a + direction
        if scenes[a] != scenes[b] or abs(times[b] - times[a]) > cfg.max_sample_gap_sec + 1e-9:
            return {"status": "unresolved", "reason": "SHOT_OR_SAMPLE_GAP", "hops": hops}
        result = match_pair(frames[a], frames[b], current_box, cfg, soft_frames[a], soft_frames[b])
        hops.append({"from_sample": a, "to_sample": b, **result})
        if result["status"] != "matched":
            return {"status": "unresolved", "reason": result["reason"], "hops": hops}
        current_box = result["box_px"]
    x0, y0, x1, y1 = box
    u0, v0, u1, v1 = current_box
    current = frames[start][y0:y1, x0:x1]
    reference = frames[end][v0:v1, u0:u1]
    a, b = measure(current, cfg.flat_delta), measure(reference, cfg.flat_delta)
    mae = float(np.abs(current.astype(float) - reference).mean())
    both_flat = max(float(a[1]), float(b[1])) < cfg.max_flat_gradient
    preserved = mae <= cfg.max_center_mae and (
        both_flat
        or (
            a[1] / (b[1] + 0.1) >= cfg.preserved_gradient_ratio
            and a[3] / (b[3] + 0.1) >= cfg.preserved_detail_ratio
        )
    )
    return {
        "status": "detail_preserved" if preserved else "change_remains",
        "reason": "NATIVE_CORRESPONDENCE_COMPARED",
        "reference_sample": end,
        "reference_box_px": current_box,
        "hops": hops,
        "center_mae": mae,
        "current_metrics": dict(zip(METRICS, map(float, a), strict=True)),
        "aligned_reference_metrics": dict(zip(METRICS, map(float, b), strict=True)),
    }
