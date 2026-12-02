"""Post-analysis event matching. Never imported by the detector."""

import statistics

from review_anomaly_v3.candidates.visual import box_iou

MATCHING_POLICY = {
    "version": "visual-events-v1",
    "temporal_iou_min": 0.30,
    "spatial_iou_min": 0.25,
    "category": "visual_quality",
    "matching": "one_to_one_descending_temporal_times_spatial_iou",
    "candidate_codes": ["VISUAL_DETAIL_DROP", "VISUAL_BLOCKINESS"],
    "note": "Quality-candidate localization, not exact defect subtype classification. "
    "Unmatched predictions on incompletely labeled videos require review, not automatic FP labels.",
}


def visual_review_complete(report):
    """Execution completed alone does not mean the inspection was verifiable."""
    return any(
        c.check_id == "visual_quality"
        and c.execution == "completed"
        and c.observability == "verifiable"
        for c in report.coverage
    )


def confirmed_normal_control(asset, report):
    return (
        asset.verdict == "normal"
        and asset.review_status == "confirmed"
        and visual_review_complete(report)
    )


def validate_reused_report(report, asset, config):
    if (
        report.input is None
        or report.input.sha256 != asset.sha256
        or report.profile != "visual_quality"
        or report.execution.config_sha256 != config.digest()
    ):
        raise ValueError("Cached report source, profile or configuration mismatch")


def temporal_iou(a, b):
    intersection = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    union = max(a[1], b[1]) - min(a[0], b[0])
    return intersection / union if union > 0 else 0


def compare_control_candidates(events, control_events):
    """Spatial/temporal overlap is a diagnostic, not proof of the same physical cause."""
    overlap, unmatched = [], []
    for event in events:
        matches = []
        for control in control_events:
            t = temporal_iou(
                (event["start_sec"], event["end_sec"]),
                (control["start_sec"], control["end_sec"]),
            )
            s = box_iou(event["box_px"], control["box_px"])
            if t >= MATCHING_POLICY["temporal_iou_min"] and s >= MATCHING_POLICY["spatial_iou_min"]:
                matches.append((t * s, control["id"], t, s))
        if matches:
            _, cid, t, s = max(matches)
            overlap.append(
                {
                    "candidate_id": event["id"],
                    "control_candidate_id": cid,
                    "temporal_iou": t,
                    "spatial_iou": s,
                }
            )
        else:
            unmatched.append(event["id"])
    return {
        "overlapping_control": overlap,
        "without_control_overlap": unmatched,
        "note": "Many-to-one geometric diagnostic across visual phenotypes; "
        "absence in control does not establish a true injected defect.",
    }


def pair_alignment(control_input, defect_input, control_frames, defect_frames):
    """Check display coordinates and every decoded frame PTS before direct pair comparison."""
    reasons = []
    geometry = ("display_width", "display_height", "rotation_ccw_deg")
    if any(control_input[k] != defect_input[k] for k in geometry):
        reasons.append("DISPLAY_GEOMETRY_MISMATCH")
    ct = [f["time_sec"] for f in control_frames]
    dt = [f["time_sec"] for f in defect_frames]
    intervals = [b - a for ts in (ct, dt) for a, b in zip(ts, ts[1:], strict=False)]
    if not intervals or any(t <= 0 for t in intervals):
        reasons.append("INVALID_FRAME_TIMELINE")
    tolerance = statistics.median(intervals) / 2 if intervals and min(intervals) > 0 else 0
    delta = (
        max((abs(a - b) for a, b in zip(ct, dt, strict=True)), default=0)
        if len(ct) == len(dt)
        else None
    )
    if len(ct) != len(dt):
        reasons.append("FRAME_COUNT_MISMATCH")
    if delta is not None and delta > tolerance:
        reasons.append("FRAME_TIMELINE_MISMATCH")
    duration_delta = abs(control_input["duration_sec"] - defect_input["duration_sec"])
    if duration_delta > tolerance:
        reasons.append("DURATION_MISMATCH")
    return {
        "aligned": not reasons,
        "reasons": reasons,
        "control_frame_count": len(ct),
        "defect_frame_count": len(dt),
        "max_frame_time_delta_sec": delta,
        "tolerance_sec": tolerance,
        "duration_delta_sec": duration_delta,
        "note": "Half-frame tolerance; metadata/PTS compatibility only, "
        "not proof of pixel identity outside the injection.",
    }


def score_events(labels, events, width, height, control_events=None):
    pairs = []
    preexisting = []
    for li, label in enumerate(labels):
        if label.category != "visual_quality" or label.time_range is None or label.bbox is None:
            continue
        gt_time = (label.time_range.start_sec, label.time_range.end_sec)
        b = label.bbox
        gt_box = [b.x_min * width, b.y_min * height, b.x_max * width, b.y_max * height]
        for pi, event in enumerate(events):
            if event["code"] not in MATCHING_POLICY["candidate_codes"]:
                continue
            t = temporal_iou(gt_time, (event["start_sec"], event["end_sec"]))
            s = box_iou(gt_box, event["box_px"])
            if t < MATCHING_POLICY["temporal_iou_min"] or s < MATCHING_POLICY["spatial_iou_min"]:
                continue
            existed = any(
                temporal_iou((e["start_sec"], e["end_sec"]), (event["start_sec"], event["end_sec"]))
                >= MATCHING_POLICY["temporal_iou_min"]
                and box_iou(e["box_px"], event["box_px"]) >= MATCHING_POLICY["spatial_iou_min"]
                for e in (control_events or [])
            )
            if existed:
                preexisting.append(event["id"])
                continue
            pairs.append((t * s, li, pi, t, s))
    used_l, used_p, matches = set(), set(), []
    for _, li, pi, t, s in sorted(pairs, reverse=True):
        if li in used_l or pi in used_p:
            continue
        used_l.add(li)
        used_p.add(pi)
        matches.append(
            {
                "label_id": labels[li].id,
                "candidate_id": events[pi]["id"],
                "temporal_iou": t,
                "spatial_iou": s,
            }
        )
    duplicates = {pi for _, li, pi, _, _ in pairs if li in used_l and pi not in used_p}
    return {
        "ground_truth_events": len(labels),
        "matched_events": len(matches),
        "missed_label_ids": [label.id for i, label in enumerate(labels) if i not in used_l],
        "matches": matches,
        "duplicate_candidates": len(duplicates),
        "unmatched_candidates": len(events) - len(used_p),
        "preexisting_control_candidate_ids": sorted(set(preexisting)),
    }
