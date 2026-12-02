"""Shot-local temporal and intrinsic spatial rules; no labels or reference media."""

from collections import deque

import numpy as np

from review_anomaly_v3.config import VisualConfig


def box_iou(a, b) -> float:
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return float(intersection / union) if union else 0.0


def shot_ids(thumbs: np.ndarray, times: np.ndarray, cfg: VisualConfig):
    scenes = np.zeros(len(times), dtype=np.int32)
    changes = []
    for i in range(1, len(times)):
        a, b = thumbs[i - 1].astype(float), thumbs[i].astype(float)
        mae = float(np.abs(a - b).mean())
        ha, _ = np.histogram(a, bins=16, range=(0, 256))
        hb, _ = np.histogram(b, bins=16, range=(0, 256))
        hist = float(np.abs(ha - hb).sum() / a.size)
        cut = (mae > cfg.cut_mae and hist > cfg.cut_histogram_l1) or times[i] - times[
            i - 1
        ] > cfg.max_sample_gap_sec
        scenes[i] = scenes[i - 1] + int(cut)
        if cut:
            changes.append(float(times[i]))
    return scenes, changes


def components(boxes, scores, width, height, cell, seeds=None, min_seeds=0):
    """Merge overlapping/adjacent measurement regions, retaining an explicit coarse bbox."""
    if not len(boxes):
        return []
    grid = np.zeros(((height + cell - 1) // cell, (width + cell - 1) // cell), dtype=bool)
    for x0, y0, x1, y1 in boxes:
        grid[y0 // cell : (y1 + cell - 1) // cell, x0 // cell : (x1 + cell - 1) // cell] = True
    results = []
    for sy, sx in zip(*np.nonzero(grid), strict=True):
        if not grid[sy, sx]:
            continue
        queue = deque([(sy, sx)])
        grid[sy, sx] = False
        xs, ys = [], []
        while queue:
            y, x = queue.popleft()
            xs.append(x)
            ys.append(y)
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < grid.shape[0] and 0 <= xx < grid.shape[1] and grid[yy, xx]:
                    grid[yy, xx] = False
                    queue.append((yy, xx))
        b = (
            min(xs) * cell,
            min(ys) * cell,
            min(width, (max(xs) + 1) * cell),
            min(height, (max(ys) + 1) * cell),
        )
        if seeds is not None:
            # Count seed centers in the actual connected cells, not the enclosing bbox.
            cells = set(zip(ys, xs, strict=True))
            centers = (boxes[:, :2] + boxes[:, 2:]) // (2 * cell)
            seed_count = sum(
                bool(seed) and (int(y), int(x)) in cells
                for seed, (x, y) in zip(seeds, centers, strict=True)
            )
            if seed_count < min_seeds:
                continue
        overlap = (
            (boxes[:, 0] < b[2])
            & (boxes[:, 2] > b[0])
            & (boxes[:, 1] < b[3])
            & (boxes[:, 3] > b[1])
        )
        results.append((list(map(int, b)), float(np.max(scores[overlap])), int(overlap.sum())))
    return results


def spatial_blocks(current, boxes, groups, cfg):
    """Seed-and-grow square-grid evidence, independent of temporal reference quality."""
    if not cfg.spatial_block_enabled:
        return []
    fine = np.array([g == f"dense{cfg.window_sizes[0]}" for g in groups])
    grow = (
        fine
        & (current[:, 0] >= cfg.min_contrast)
        & (current[:, 4] >= cfg.spatial_grow_flat_fraction)
        & (current[:, 5] >= cfg.spatial_grow_concentration)
        & (current[:, 8] >= cfg.spatial_grow_periodicity)
    )
    seeds = (
        (current[:, 4] >= cfg.spatial_seed_flat_fraction)
        & (current[:, 5] >= cfg.spatial_seed_concentration)
        & (current[:, 8] >= cfg.spatial_seed_periodicity)
    )
    return components(
        boxes[grow],
        current[grow, 5],
        int(boxes[0, 2]),
        int(boxes[0, 3]),
        cfg.merge_grid_px,
        seeds=seeds[grow],
        min_seeds=cfg.spatial_min_seeds,
    )


def local_detail_loss(current, gradient, flat, spectral, cfg: VisualConfig):
    """Joint loss evidence; weak blur trades flatness for stricter energy losses."""
    gradient_ratio = current[..., 1] / (gradient + 0.1)
    detail_ratio = current[..., 3] / (spectral + 0.1)
    flat_gain = current[..., 4] - flat
    loss = (gradient_ratio < cfg.gradient_drop_ratio) & (flat_gain > cfg.flat_increase)
    if cfg.local_detail_spectral_guard:
        loss &= detail_ratio < cfg.local_detail_ratio_max
    if cfg.weak_blur_enabled:
        loss |= (
            (gradient_ratio < cfg.weak_blur_gradient_ratio)
            & (detail_ratio < cfg.weak_blur_detail_ratio)
            & (flat_gain > cfg.weak_blur_flat_increase)
        )
    return loss


def detail_reference_votes(current, references, cfg: VisualConfig):
    return (
        (references[:, :, 0] >= cfg.min_contrast)
        & (references[:, :, 1] >= cfg.min_baseline_gradient)
        & local_detail_loss(
            current, references[:, :, 1], references[:, :, 4], references[:, :, 3], cfg
        )
    )


def detail_reference_support(current, references, cfg: VisualConfig):
    """Count actual reference frames jointly supporting local detail loss per region.

    Independent quantiles can combine contrast from a smooth ramp with gradients from
    low-contrast noise, although neither frame supplies a valid sharp reference.
    """
    return detail_reference_votes(current, references, cfg).sum(axis=0)


def propose(
    metrics,
    times,
    boxes,
    groups,
    thumbs,
    duration,
    cfg: VisualConfig,
    *,
    capture_support=False,
    detail_exclusions=None,
    detail_admissions=None,
):
    # Native motion review removes only positively explained local windows.
    # Callers must archive originals separately before supplying this mask.
    if detail_exclusions is not None and (
        detail_exclusions.shape != metrics.shape[:2] or detail_exclusions.dtype != np.bool_
    ):
        raise ValueError("Detail exclusions must be a boolean sample-by-region mask")
    if detail_admissions is not None and (
        detail_admissions.shape != metrics.shape[:2] or detail_admissions.dtype != np.bool_
    ):
        raise ValueError("Detail admissions must be a boolean sample-by-region mask")
    if cfg.temporal_block_peak_guard and metrics.shape[-1] < 10:
        raise ValueError("Peak guard requires visual-luma-v2 measurements; rescan the source video")
    scenes, cuts = shot_ids(thumbs, times, cfg)
    width, height = int(boxes[0, 2]), int(boxes[0, 3])
    dense = np.array([g.startswith("dense") for g in groups])
    fine = np.array([g == f"dense{cfg.window_sizes[0]}" for g in groups])
    events, active, diagnostics = [], [], []
    for i, t in enumerate(times):
        distances = np.abs(times - t)
        neighbors = (
            (scenes == scenes[i])
            & (distances <= cfg.baseline_window_sec)
            & (distances > cfg.baseline_exclusion_sec)
        )
        reason = None
        if neighbors.sum() < cfg.min_baseline_samples:
            reason = "INSUFFICIENT_SAME_SHOT_BASELINE"
        elif any(abs(t - c) <= cfg.cut_guard_sec for c in cuts):
            reason = "CUT_GUARD"
        proposals = []
        detail_rejected = block_rejected = 0
        reference_rejected = 0
        peak_rejected = 0
        current = metrics[i]
        spatial_reason = (
            "SPATIAL_RULE_DISABLED"
            if not cfg.spatial_block_enabled
            else "CUT_GUARD"
            if any(abs(t - c) <= cfg.cut_guard_sec for c in cuts)
            else None
        )
        spatial = spatial_blocks(current, boxes, groups, cfg) if spatial_reason is None else []
        if reason is None:
            baseline = np.quantile(metrics[neighbors], cfg.baseline_quantile, axis=0)
            before = neighbors & (times < t)
            after = neighbors & (times > t)
            bilateral = before.sum() >= 2 and after.sum() >= 2
            if bilateral:
                past = np.quantile(metrics[before], cfg.baseline_quantile, axis=0)
                future = np.quantile(metrics[after], cfg.baseline_quantile, axis=0)
                past_low = np.quantile(metrics[before], 1 - cfg.baseline_quantile, axis=0)
                future_low = np.quantile(metrics[after], 1 - cfg.baseline_quantile, axis=0)
            exposure = abs(float(current[0, 6] - np.median(metrics[neighbors, 0, 6])))
            if exposure > cfg.exposure_mean_delta:
                reason = "EXPOSURE_CHANGE_AMBIGUOUS"
            else:
                detail_ratio = current[:, 3] / (baseline[:, 3] + 0.1)
                gradient_ratio = current[:, 1] / (baseline[:, 1] + 0.1)
                valid_baseline = (baseline[:, 1] >= cfg.min_baseline_gradient) & (
                    baseline[:, 0] >= cfg.min_contrast
                )
                detail = np.zeros(len(boxes), dtype=bool)
                if bilateral:
                    local_gradient = current[:, 1] / (np.minimum(past[:, 1], future[:, 1]) + 0.1)
                    local_flat = current[:, 4] - np.maximum(past_low[:, 4], future_low[:, 4])
                    detail = (
                        valid_baseline
                        & (np.minimum(past[:, 1], future[:, 1]) >= cfg.min_baseline_gradient)
                        & (local_gradient < cfg.gradient_drop_ratio)
                        & (local_flat > cfg.flat_increase)
                    )
                    if cfg.local_detail_spectral_guard:
                        # A lower-amplitude texture can lose gradient energy without losing
                        # high-frequency structure. Require both sides to support detail loss.
                        spectral_loss = (
                            current[:, 3] / (np.minimum(past[:, 3], future[:, 3]) + 0.1)
                            < cfg.local_detail_ratio_max
                        )
                        detail_rejected = int(np.sum(detail & fine & ~spectral_loss))
                        detail &= spectral_loss
                    if cfg.weak_blur_enabled:
                        detail |= (
                            valid_baseline
                            & (np.minimum(past[:, 1], future[:, 1]) >= cfg.min_baseline_gradient)
                            & local_detail_loss(
                                current,
                                np.minimum(past[:, 1], future[:, 1]),
                                np.maximum(past_low[:, 4], future_low[:, 4]),
                                np.minimum(past[:, 3], future[:, 3]),
                                cfg,
                            )
                        )
                    if cfg.local_detail_reference_guard:
                        supported = (
                            detail_reference_support(current, metrics[before], cfg)
                            >= cfg.min_local_reference_samples
                        ) & (
                            detail_reference_support(current, metrics[after], cfg)
                            >= cfg.min_local_reference_samples
                        )
                        reference_rejected = int(np.sum(detail & fine & ~supported))
                        detail &= supported
                    if detail_admissions is not None:
                        # Only explicitly verified native windows can extend the
                        # legacy proposal set during the final reconstruction.
                        detail |= detail_admissions[i]
                if detail_exclusions is not None:
                    detail &= ~detail_exclusions[i]
                global_blur = (
                    valid_baseline[0]
                    and detail_ratio[0] < cfg.detail_drop_ratio
                    and gradient_ratio[0] < cfg.detail_drop_ratio
                )
                if global_blur:
                    proposals.append(
                        (
                            "VISUAL_DETAIL_DROP",
                            [0, 0, width, height],
                            float(1 / max(float(detail_ratio[0]), 0.01)),
                            1,
                        )
                    )
                else:
                    mask = detail & fine
                    proposals += [
                        ("VISUAL_DETAIL_DROP", b, s, n)
                        for b, s, n in components(
                            boxes[mask],
                            np.minimum(10, 1 / np.maximum(local_gradient[mask], 0.01))
                            if bilateral
                            else np.array([]),
                            width,
                            height,
                            cfg.merge_grid_px,
                        )
                    ]
                growth = current[:, 5] / (baseline[:, 5] + 0.1)
                blocked = (
                    dense
                    & (current[:, 0] >= cfg.min_contrast)
                    & (current[:, 5] >= cfg.block_concentration)
                    & (current[:, 4] >= cfg.block_flat_fraction)
                    & (growth >= cfg.block_increase_ratio)
                )
                if bilateral:
                    blocked &= (
                        current[:, 5] / (np.maximum(past[:, 5], future[:, 5]) + 0.1)
                        >= cfg.block_increase_ratio
                    )
                else:
                    blocked[:] = False
                repeated = (
                    dense
                    & (current[:, 8] >= cfg.grid_periodicity_min)
                    & (current[:, 4] >= cfg.block_flat_fraction)
                    & (current[:, 0] >= cfg.min_contrast)
                )
                if bilateral:
                    repeated &= (
                        current[:, 8] - np.minimum(past[:, 8], future[:, 8])
                        >= cfg.grid_periodicity_gain
                    )
                else:
                    repeated[:] = False
                blocked |= repeated
                if cfg.temporal_block_grid_guard:
                    # A single strong edge or a periodic texture alone is insufficient.
                    grid_evidence = (current[:, 8] >= cfg.grid_periodicity_min) & (
                        current[:, 5] >= cfg.block_concentration
                    )
                    block_rejected = int(np.sum(blocked & ~grid_evidence))
                    blocked &= grid_evidence
                if cfg.temporal_block_peak_guard:
                    periodic_peaks = current[:, 9] >= cfg.grid_periodicity_min
                    peak_rejected = int(np.sum(blocked & ~periodic_peaks))
                    blocked &= periodic_peaks
                growth = np.maximum(growth, current[:, 8] / cfg.grid_periodicity_min)
                proposals += [
                    ("VISUAL_BLOCKINESS", b, s, n)
                    for b, s, n in components(
                        boxes[blocked], growth[blocked], width, height, cfg.merge_grid_px
                    )
                ]
        # Avoid duplicate spatial/temporal proposals for the same phenotype and frame.
        for box, score, count in spatial:
            overlap = [
                j
                for j, (code, other, _, _) in enumerate(proposals)
                if code == "VISUAL_BLOCKINESS" and box_iou(box, other) >= cfg.association_iou
            ]
            if overlap:
                j = overlap[0]
                code, other, old_score, old_count = proposals[j]
                proposals[j] = (code, other, max(score, old_score), max(count, old_count))
            else:
                proposals.append(("VISUAL_BLOCKINESS", box, score, count))
        diagnostics.append(
            {
                "time_sec": float(t),
                "scene_id": int(scenes[i]),
                "rule_skip_reason": reason,
                "spatial_rule_skip_reason": spatial_reason,
                "spatial_candidate_regions": len(spatial),
                "temporal_detail_windows_rejected": detail_rejected,
                "temporal_detail_reference_windows_rejected": reference_rejected,
                "temporal_block_windows_rejected": block_rejected,
                "temporal_block_peak_windows_rejected": peak_rejected,
                "low_texture_fraction": float(np.mean(current[dense, 0] < cfg.min_contrast))
                if dense.any()
                else 1,
                "frame_candidate_regions": len(proposals),
            }
        )
        remaining = []
        for event in active:
            if t - event["last_time_sec"] > cfg.max_sample_gap_sec or event["scene_id"] != int(
                scenes[i]
            ):
                events.append(event)
            else:
                remaining.append(event)
        active = remaining
        used = set()
        for code, box, score, region_count in sorted(proposals, key=lambda x: -x[2]):
            spatial_support = int(
                code == "VISUAL_BLOCKINESS"
                and any(box_iou(box, b) >= cfg.association_iou for b, _, _ in spatial)
            )
            choices = [
                (box_iou(e["last_box_px"], box), k)
                for k, e in enumerate(active)
                if k not in used and e["code"] == code
            ]
            overlap, k = max(choices, default=(0, -1))
            if overlap >= cfg.association_iou:
                event = active[k]
                used.add(k)
                event["last_time_sec"] = float(t)
                event["support"] += 1
                event["spatial_support_samples"] += spatial_support
                event["last_box_px"] = box
                if capture_support:
                    event["support_history"].append(
                        {"sample": i, "box_px": box, "region_count": region_count}
                    )
                if score > event["score"]:
                    event.update(score=score, box_px=box, peak_sample=i, region_count=region_count)
            else:
                active.append(
                    dict(
                        code=code,
                        start_sec=float(t),
                        last_time_sec=float(t),
                        support=1,
                        spatial_support_samples=spatial_support,
                        last_box_px=box,
                        box_px=box,
                        score=score,
                        peak_sample=i,
                        scene_id=int(scenes[i]),
                        region_count=region_count,
                    )
                )
                used.add(len(active) - 1)
                if capture_support:
                    active[-1]["support_history"] = [
                        {"sample": i, "box_px": box, "region_count": region_count}
                    ]
    events += active
    retained = []
    for event in events:
        if event["support"] < cfg.min_support:
            continue
        event["end_sec"] = min(duration, event["last_time_sec"] + cfg.sample_interval_sec)
        event["rank_score"] = float(event["score"] * np.sqrt(event["support"]))
        event.pop("last_box_px")
        retained.append(event)
    retained.sort(key=lambda e: (e["start_sec"], e["code"], e["box_px"]))
    for i, event in enumerate(retained):
        event["id"] = f"visual-{i + 1:04d}"
    return retained, diagnostics, cuts
