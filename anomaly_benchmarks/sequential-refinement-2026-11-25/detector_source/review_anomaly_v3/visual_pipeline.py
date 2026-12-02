from dataclasses import replace
from pathlib import Path

import av
import numpy as np

from review_anomaly_v3.candidates.visual import propose
from review_anomaly_v3.config import VisualConfig
from review_anomaly_v3.evidence.build import crop_evidence
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.observations.motion import MotionConfig
from review_anomaly_v3.observations.motion_review import analyze_motion
from review_anomaly_v3.observations.scan import scan_video
from review_anomaly_v3.observations.visual import MEASUREMENT_VERSION, METRICS
from review_anomaly_v3.schemas.models import (
    Box,
    Coverage,
    Evidence,
    Finding,
    InputManifest,
    TimeRange,
)


def visual_review(path: Path, root: Path, source: InputManifest, cfg: VisualConfig):
    scan = scan_video(path, source, cfg)
    events, diagnostics, cuts = propose(
        scan.metrics, scan.times, scan.boxes, scan.groups, scan.thumbs, source.duration_sec, cfg
    )
    original_count = len(events)
    motion = None
    rules_version = "visual-candidates-v5"
    if cfg.motion_context_enabled:
        motion_cfg = replace(
            MotionConfig(),
            radius_px=cfg.motion_radius_px,
            flat_delta=cfg.flat_delta,
            max_sample_gap_sec=cfg.max_sample_gap_sec,
        )
        z = dict(
            metrics=scan.metrics,
            times_sec=scan.times,
            frame_indices=scan.indices,
            boxes_px=scan.boxes,
            groups=np.asarray(scan.groups),
            scene_thumbnails=scan.thumbs,
        )
        motion, exclusions = analyze_motion(
            path,
            source,
            z,
            cfg,
            motion_cfg,
            max_bytes=cfg.motion_max_frame_bytes,
            max_windows=cfg.motion_max_windows,
            max_seconds=cfg.motion_max_seconds,
        )
        write_json(
            root / "visual_candidates_unfiltered.json",
            {
                "candidate_rules_version": "visual-candidates-v7-proposals"
                if cfg.weak_blur_enabled
                else "visual-candidates-v5",
                "total": original_count,
                "events": motion["original_events"],
            },
        )
        write_json(
            root / "visual_motion.json",
            {
                "motion_version": "native-motion-v1",
                "config": motion_cfg.__dict__,
                **motion,
            },
        )
        admissions = np.zeros_like(exclusions)
        for sample, region in motion["weak_admissions"]:
            admissions[sample, region] = True
        np.savez_compressed(
            root / "visual_motion_exclusions.npz",
            detail_exclusions=exclusions,
            weak_admissions=admissions,
        )
        events = motion["experimental_events"]
        rules_version = "visual-candidates-v7" if cfg.weak_blur_enabled else "visual-candidates-v6"
    np.savez_compressed(
        root / "visual_observations.npz",
        metrics=scan.metrics,
        times_sec=scan.times,
        frame_indices=scan.indices,
        boxes_px=scan.boxes,
        groups=scan.groups,
        scene_thumbnails=scan.thumbs,
    )
    write_json(
        root / "visual_observations.json",
        {
            "measurement_version": MEASUREMENT_VERSION,
            "candidate_rules_version": rules_version,
            "diagnostic_note": "rule_skip_reason applies to temporal rules only; "
            "spatial_rule_skip_reason describes the independent spatial path",
            "metrics": METRICS,
            "units": "8-bit RGB-derived luma; original pixels, no resize for metrics",
            "definitions": {
                "detail_ratio": "RMS four-neighbor Laplacian / (RMS first differences + 0.1)",
                "flat_fraction": f"x/y first differences <= {cfg.flat_delta} luma levels",
                "block_concentration": "min(x/y max line-mean gradient / (axis mean + 0.1))",
                "grid_periodicity": "max shared x/y normalized line-gradient autocorrelation "
                "at lags 4..min(64, half axis length)",
                "grid_peak_periodicity": "same shared correlation, restricted to lags where "
                "both axes exceed each adjacent lag by >1e-6; zero if no positive shared peak",
            },
            "regions": len(scan.boxes),
            "samples": len(scan.times),
            "sample_times_sec": scan.times.tolist(),
            "max_sample_gap_sec": float(np.diff(scan.times).max()) if len(scan.times) > 1 else None,
            "scene_boundaries_sec": cuts,
            "stop_reason": scan.stop_reason,
            "frames": diagnostics,
            "global_metrics": scan.metrics[:, 0].tolist(),
            "limitations": [
                "Finite temporal/grid sampling can miss shorter or sub-window defects.",
                "Bounded integer translation only; no general flow/scale/rotation/intent check.",
                "Low texture, camera motion, focus and intended effects can be ambiguous.",
            ],
        },
    )
    full = [0, 0, source.display_width, source.display_height]
    # Whole-frame loss is cheap to review and otherwise loses to many localized flat patches.
    ranked = sorted(events, key=lambda e: (e["box_px"] != full, -e["rank_score"], e["start_sec"]))
    selected = ranked[: cfg.max_report_candidates]
    selected_ids = {e["id"] for e in selected}
    for event in events:
        event["selected_for_evidence"] = event["id"] in selected_ids
        event["displayed"] = False
        event["outcome"] = "uncertain"
        event["localization"] = "measurement_region_not_exact_defect_boundary"
    write_json(
        root / "visual_candidates.json",
        {
            "schema_version": "1.0",
            "stage": "candidate",
            "candidate_rules_version": rules_version,
            "total": len(events),
            "displayed": 0,
            "events": events,
        },
    )
    evidence = []
    findings = []
    wanted = {}
    context = {}
    for event in selected:
        before = max(0, int(np.searchsorted(scan.times, event["start_sec"])) - 1)
        after = min(len(scan.times) - 1, int(np.searchsorted(scan.times, event["end_sec"])))
        samples = sorted(set([before, event["peak_sample"], after]))
        context[event["id"]] = samples
        for sample in samples:
            wanted[int(scan.indices[sample])] = sample
    frames = {}
    if wanted:
        with av.open(str(path)) as container:
            for index, frame in enumerate(container.decode(video=0)):
                if index in wanted:
                    image = frame.to_image()
                    if source.rotation_ccw_deg:
                        image = image.rotate(source.rotation_ccw_deg, expand=True)
                    rel = f"evidence/visual-frame-{index:06d}.png"
                    image.save(root / rel)
                    item = Evidence(
                        id=f"visual-frame-{index}",
                        kind="frame",
                        path=rel,
                        sha256=sha256_file(root / rel),
                        mime_type="image/png",
                        source_time_sec=float(frame.pts * frame.time_base)
                        - source.video_origin_sec,
                        width=image.width,
                        height=image.height,
                        description="화질 후보의 원본 문맥 프레임 (확정 결함 아님)",
                    )
                    frames[wanted[index]] = item
                    evidence.append(item)
                if index >= max(wanted):
                    break
        if len(frames) != len(wanted):
            raise ValueError("Source changed or candidate evidence frame is unavailable")
    for event in selected:
        x0, y0, x1, y1 = event["box_px"]
        w, h = source.display_width, source.display_height
        box = Box(x_min=x0 / w, y_min=y0 / h, x_max=x1 / w, y_max=y1 / h)
        crop = crop_evidence(
            root,
            frames[event["peak_sample"]],
            box,
            evidence_id=event["id"] + "-crop",
            description="자동 탐색한 화질 후보 영역의 원본 픽셀 크롭 (측정 영역)",
        )
        evidence.append(crop)
        detail = event["code"] == "VISUAL_DETAIL_DROP"
        findings.append(
            Finding(
                id=event["id"],
                category="visual_quality",
                code=event["code"],
                outcome="uncertain",
                severity="warning",
                stage="candidate",
                description_ko=("세부 정보·선명도 감소 후보" if detail else "블록 경계 집중 후보"),
                time_range=TimeRange(start_sec=event["start_sec"], end_sec=event["end_sec"]),
                bbox=box,
                evidence_ids=[crop.id, *[frames[s].id for s in context[event["id"]]]],
                observed=(
                    f"원본 시간 표본 {event['support']}개에서 반복 관측. "
                    f"공간 블록 패턴 지원 표본 {event['spatial_support_samples']}개. "
                    "영역은 픽셀 측정 창의 범위입니다."
                ),
                expected=None,
                expected_source=None,
                normal_alternative=(
                    "피사계 심도·패닝·가림·조명·의도된 연출 가능성은 "
                    "맥락 판독 전까지 남아 있습니다."
                ),
                metrics={
                    "rule_score": event["score"],
                    "support_samples": event["support"],
                    "spatial_support_samples": event["spatial_support_samples"],
                    "measurement_regions": event["region_count"],
                },
            )
        )
    for event in events:
        event["displayed"] = event["id"] in selected_ids
    write_json(
        root / "visual_candidates.json",
        {
            "schema_version": "1.0",
            "stage": "candidate",
            "candidate_rules_version": rules_version,
            "total": len(events),
            "displayed": len(findings),
            "events": events,
        },
    )
    reason = "SAMPLED_VISUAL_CANDIDATES_ONLY"
    incomplete = scan.stop_reason is not None or len(selected) < len(events)
    if motion and motion["stop_reason"]:
        incomplete = True
        reason = motion["stop_reason"]
    if scan.stop_reason:
        reason = scan.stop_reason
    elif len(selected) < len(events):
        reason = "VISUAL_CANDIDATE_DISPLAY_LIMIT"
    eligible = any(
        d["rule_skip_reason"] is None or d["spatial_rule_skip_reason"] is None for d in diagnostics
    )
    if not eligible and not incomplete:
        reason = "NO_COMPARABLE_VISUAL_BASELINE"
    coverage = Coverage(
        check_id="visual_quality",
        execution="skipped" if scan.stop_reason else "completed",
        observability="verifiable" if eligible and not incomplete else "not_verifiable",
        reason=reason,
        inspected_times_sec=scan.times.tolist(),
    )
    limitations = [
        "화질 결과는 정량 관측 기반 후보입니다. 결함 종류·의도 여부는 확정하지 않았습니다.",
        "원본 픽셀 전역/4×4/다중 창의 시간 표본을 검사했습니다. "
        "모든 프레임 검사나 정밀 결함 경계가 아닙니다.",
        f"화질 후보 {len(events)}건 중 {len(selected)}건을 표시했습니다. "
        "전체 후보와 측정값은 별도 파일에 보존됩니다.",
    ]
    if motion:
        limitations.append(
            f"움직임 대응 전 후보 {original_count}건과 지지 창 이력은 별도 파일에 보존했습니다. "
            "앞뒤 원본 대응 4개에서 세부 정보가 유지된 "
            f"창 {motion['preserved_windows']}개를 제외했습니다. "
            "대응 불가는 기존 후보를 유지합니다. 정수 평행이동 범위를 넘는 의미 판독은 아닙니다."
        )
        if cfg.weak_blur_enabled:
            limitations.append(
                "약한 블러 추가 경로는 앞뒤 4개 원본 대응의 블러 패턴 적합성을 요구합니다. "
                f"추가 지지 창 {motion['weak_admitted_windows']}개를 채택하고 "
                f"{motion['weak_withheld_windows']}개를 보류했습니다. "
                "보류는 정상 판정이 아니며, 의도된 초점 변화도 후보가 될 수 있습니다."
            )
        if motion["stop_reason"]:
            limitations.append(motion["stop_reason"])
    if scan.stop_reason:
        limitations.append(scan.stop_reason)
    return findings, evidence, coverage, limitations, incomplete
