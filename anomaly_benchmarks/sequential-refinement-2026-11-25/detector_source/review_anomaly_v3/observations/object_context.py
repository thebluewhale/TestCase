"""Bounded image context for unconfirmed object candidates, without external models."""

import numpy as np


def inspect_context(before, after, box, image_size, cfg):
    height, width = before.shape
    source_width, source_height = image_size
    x, y, w, h = box
    left = max(0, int(x / source_width * width))
    top = max(0, int(y / source_height * height))
    right = min(width, int(np.ceil((x + w) / source_width * width)))
    bottom = min(height, int(np.ceil((y + h) / source_height * height)))
    if right - left < 4 or bottom - top < 4:
        return {"state": "unresolved", "reason": "CONTEXT_REGION_TOO_SMALL"}
    a, b = before.astype(float), after.astype(float)
    patch = float(np.abs(a[top:bottom, left:right] - b[top:bottom, left:right]).mean())
    yy, xx = np.mgrid[4 : height - 4 : 4, 4 : width - 4 : 4]
    outside = ~((xx >= left - 4) & (xx <= right + 4) & (yy >= top - 4) & (yy <= bottom + 4))
    xx, yy = xx[outside], yy[outside]
    if len(xx) < 50 or a[yy, xx].std() < cfg.min_context_std:
        return {"state": "unresolved", "reason": "CONTEXT_UNINFORMATIVE", "patch_mae": patch}
    reference = a[yy, xx]
    static = float(np.abs(reference - b[yy, xx]).mean())
    best = (static, 1.0, 0, 0)
    for scale in (0.8, 0.9, 1.0, 1.1, 1.2, 1.3):
        for dy in (-8, -4, 0, 4, 8):
            for dx in (-12, -8, -4, 0, 4, 8, 12):
                tx = np.rint((xx + 0.5 - width / 2) * scale + width / 2 - 0.5 + dx).astype(int)
                ty = np.rint((yy + 0.5 - height / 2) * scale + height / 2 - 0.5 + dy).astype(int)
                valid = (tx >= 0) & (tx < width) & (ty >= 0) & (ty < height)
                if valid.sum() < len(xx) * cfg.camera_min_support:
                    continue
                error = float(np.abs(reference[valid] - b[ty[valid], tx[valid]]).mean())
                if error < best[0]:
                    best = (error, scale, dx, dy)
    error, scale, dx, dy = best
    camera = (
        (scale != 1.0 or dx != 0 or dy != 0)
        and error <= cfg.camera_max_mae
        and error < static * (1 - cfg.camera_improvement)
    )
    return {
        "state": "measured",
        "patch_mae": patch,
        "background_static_mae": static,
        "background_fit_mae": error,
        "scale": scale,
        "dx_thumb_px": dx,
        "dy_thumb_px": dy,
        "camera_motion_possible": bool(camera),
        "background_stable": static <= cfg.camera_max_mae,
    }


def resolve_context(event, measured, cfg):
    event["image_context"] = measured
    if measured["state"] != "measured":
        event["status"] = "unresolved"
        event["guards"].append(measured["reason"])
    elif measured["camera_motion_possible"]:
        event["status"] = "deferred"
        event["guards"].append("CAMERA_MOTION_POSSIBLE")
    elif measured["patch_mae"] <= cfg.patch_preserved_mae:
        event["status"] = "deferred"
        event["guards"].append("LOCAL_CONTENT_PRESERVED")
    elif event["kind"] == "termination" and (
        not measured["background_stable"] or measured["patch_mae"] < cfg.patch_changed_mae
    ):
        event["status"] = "unresolved"
        event["guards"].append("TRACK_END_CONTEXT_INSUFFICIENT")
    else:
        event["status"] = "candidate"


def pixel_bounds(box, image_size, shape):
    """표시 좌표를 축소 영상에 투영하고 화면 경계로 제한한다."""
    height, width = shape
    sx, sy = width / image_size[0], height / image_size[1]
    x, y, w, h = box
    return (
        max(0, min(width, int(np.floor(x * sx)))),
        max(0, min(height, int(np.floor(y * sy)))),
        max(0, min(width, int(np.ceil((x + w) * sx)))),
        max(0, min(height, int(np.ceil((y + h) * sy)))),
    )


def temporal_context(frames, times, box, image_size, cfg):
    """중간 프레임의 분산된 변화는 보류하되 국소 급변이 있으면 후보를 유지한다."""
    if not 4 <= len(frames) <= cfg.temporal_max_frames or len(times) != len(frames):
        return {"state": "unavailable", "reason": "TEMPORAL_SAMPLE_COUNT"}
    gaps = np.diff(times)
    if min(gaps) <= 0 or max(gaps) > cfg.temporal_max_gap_sec:
        return {"state": "unavailable", "reason": "TEMPORAL_SAMPLE_GAP"}
    left, top, right, bottom = pixel_bounds(box, image_size, frames[0].shape)
    if min(right - left, bottom - top) < 16:
        return {"state": "unavailable", "reason": "TEMPORAL_REGION_TOO_SMALL"}
    patches = np.asarray([f[top:bottom, left:right] for f in frames], dtype=np.float32)
    differences = np.abs(np.diff(patches, axis=0))
    steps = differences.mean(axis=(1, 2))
    total = float(steps.sum())
    peak = float(steps.max() / total) if total else 0.0
    active = int((steps >= cfg.temporal_active_mae).sum())
    # 겹치는 타일로 작은 급변이 전체 ROI 평균에 희석되는 것을 방지한다.
    abrupt_tiles = 0
    tile_count = 0
    for y in range(0, differences.shape[1], 16):
        for x in range(0, differences.shape[2], 16):
            tile = differences[:, y : y + 32, x : x + 32]
            if min(tile.shape[1:]) < 8:
                continue
            values = tile.mean(axis=(1, 2))
            tile_count += 1
            if (
                values.max() >= cfg.temporal_tile_mae
                and values.max() / max(float(values.sum()), 1e-6) >= cfg.temporal_tile_peak_share
            ):
                abrupt_tiles += 1
    return {
        "state": "measured",
        "times_sec": [float(t) for t in times],
        "step_mae": steps.tolist(),
        "peak_share": peak,
        "active_steps": active,
        "tile_count": tile_count,
        "abrupt_tiles": abrupt_tiles,
        "distributed_change": bool(
            active >= 2 and peak <= cfg.temporal_max_peak_share and abrupt_tiles == 0
        ),
    }


def changed_support(before, after, seed_box, api_box, image_size, cfg):
    """이미 후보인 두 경로에서 실제로 변한 보조 픽셀이 API 영역에 포함되는지 확인."""
    left, top, right, bottom = pixel_bounds(seed_box, image_size, before.shape)
    ax, ay, ar, ab = pixel_bounds(api_box, image_size, before.shape)
    changed = np.abs(after.astype(np.float32) - before.astype(np.float32))
    mask = changed[top:bottom, left:right] >= cfg.duplicate_pixel_delta
    count = int(mask.sum())
    yy, xx = np.mgrid[top:bottom, left:right]
    inside = (xx >= ax) & (xx < ar) & (yy >= ay) & (yy < ab)
    overlap = int((mask & inside).sum())
    fraction = overlap / count if count else 0.0
    return {
        "method": "changed_pixels_contained",
        "changed_pixels": count,
        "contained_pixels": overlap,
        "containment": fraction,
        "supported": count >= cfg.duplicate_min_pixels
        and fraction >= cfg.duplicate_change_containment,
    }
