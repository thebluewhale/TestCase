"""Reconstruct actual local-detail supporting windows for diagnostics/correspondence."""

import numpy as np

from review_anomaly_v3.candidates.visual import detail_reference_votes, local_detail_loss, shot_ids
from review_anomaly_v3.observations.visual import METRICS


def joint_votes(current, references, cfg):
    """Expose the same individual votes used by the production aggregate."""
    return detail_reference_votes(current, references, cfg)


def explain_peak(z, event, cfg, *, verify_count=True):
    """Reconstruct the actual triggering fine windows inside a coarse peak bbox.

    Two references per side are chosen by number of supporting triggering windows,
    then by distance to the peak. They are representative, not the entire baseline.
    All per-window supporting sample IDs are retained separately.
    """
    if not (cfg.local_detail_reference_guard and cfg.local_detail_spectral_guard):
        raise ValueError("This audit requires both local detail evidence guards")
    metrics, times, boxes = z["metrics"], z["times_sec"], z["boxes_px"]
    p = event["peak_sample"]
    if event["code"] != "VISUAL_DETAIL_DROP" or event["box_px"] == boxes[0].tolist():
        raise ValueError("Only local detail events have bilateral fine-window evidence")
    scenes, _ = shot_ids(z["scene_thumbnails"], times, cfg)
    if int(scenes[p]) != event["scene_id"]:
        raise ValueError("Saved event and measured scene disagree")
    distances = abs(times - times[p])
    neighbors = (
        (scenes == scenes[p])
        & (distances > cfg.baseline_exclusion_sec)
        & (distances <= cfg.baseline_window_sec)
    )
    before, after = neighbors & (times < times[p]), neighbors & (times > times[p])
    if before.sum() < 2 or after.sum() < 2:
        raise ValueError("Local detail peak has no bilateral baseline")
    current = metrics[p]
    baseline = np.quantile(metrics[neighbors], cfg.baseline_quantile, axis=0)
    past = np.quantile(metrics[before], cfg.baseline_quantile, axis=0)
    future = np.quantile(metrics[after], cfg.baseline_quantile, axis=0)
    past_low = np.quantile(metrics[before], 1 - cfg.baseline_quantile, axis=0)
    future_low = np.quantile(metrics[after], 1 - cfg.baseline_quantile, axis=0)
    votes = joint_votes(current, metrics, cfg)
    b = event["box_px"]
    inside = (
        (z["groups"] == f"dense{cfg.window_sizes[0]}")
        & (boxes[:, 0] >= b[0])
        & (boxes[:, 1] >= b[1])
        & (boxes[:, 2] <= b[2])
        & (boxes[:, 3] <= b[3])
    )
    triggered = (
        inside
        & (baseline[:, 1] >= cfg.min_baseline_gradient)
        & (baseline[:, 0] >= cfg.min_contrast)
        & (np.minimum(past[:, 1], future[:, 1]) >= cfg.min_baseline_gradient)
        & local_detail_loss(
            current,
            np.minimum(past[:, 1], future[:, 1]),
            np.maximum(past_low[:, 4], future_low[:, 4]),
            np.minimum(past[:, 3], future[:, 3]),
            cfg,
        )
        & (votes[before].sum(axis=0) >= cfg.min_local_reference_samples)
        & (votes[after].sum(axis=0) >= cfg.min_local_reference_samples)
    )
    ids = np.flatnonzero(triggered)
    if verify_count and len(ids) != event["region_count"]:
        raise ValueError("Peak triggering windows disagree with the saved event")
    counts = votes[:, triggered].sum(axis=1)
    selected = []
    for mask in (before, after):
        ranked = sorted(
            np.flatnonzero(mask & (counts > 0)),
            key=lambda j: (-int(counts[j]), float(distances[j]), int(j)),
        )
        selected.append(sorted(map(int, ranked[:2])))
    refs = selected[0] + [p] + selected[1]
    interval = np.flatnonzero(
        (times >= event["start_sec"]) & (times <= event["last_time_sec"]) & (scenes == scenes[p])
    )
    trajectory = sorted({int(interval[0]), int(interval[len(interval) // 2]), int(interval[-1])})

    def sample(j):
        return {
            "sample": int(j),
            "frame_index": int(z["frame_indices"][j]),
            "time_sec": float(times[j]),
            "supporting_windows": int(counts[j]),
            "role": "peak" if j == p else "before" if j < p else "after",
        }

    return {
        "event": event,
        "reference_frames": [sample(j) for j in refs],
        "trajectory_samples": trajectory,
        "trajectory_note": "Fixed peak bbox at start/middle/last; not a track or support list.",
        "baseline_samples": [int(j) for j in np.flatnonzero(neighbors)],
        "windows": [
            {
                "region_index": int(r),
                "box_px": boxes[r].tolist(),
                "peak_metrics": dict(zip(METRICS, map(float, current[r]), strict=True)),
                "before_support_samples": np.flatnonzero(before & votes[:, r]).tolist(),
                "after_support_samples": np.flatnonzero(after & votes[:, r]).tolist(),
                "reference_metrics": [
                    {
                        **sample(j),
                        "joint_vote": bool(votes[j, r]),
                        "metrics": dict(zip(METRICS, map(float, metrics[j, r]), strict=True)),
                    }
                    for j in refs
                ],
            }
            for r in ids
        ],
    }
