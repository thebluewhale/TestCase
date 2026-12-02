"""Candidate-independent static structure sampling on the displayed video timeline."""

import json
from pathlib import Path

from review_anomaly_v3.adapters.structure import request_frame
from review_anomaly_v3.config import Config
from review_anomaly_v3.evidence.build import crop_evidence
from review_anomaly_v3.evidence.sampling import extract_frames, select_frames
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.schemas.models import Coverage, Finding, InputManifest, TimeRange
from review_anomaly_v3.settings import Settings


def structure_review(
    path: Path,
    root: Path,
    source: InputManifest,
    config: Config,
    settings: Settings,
    replay: Path | None = None,
):
    cfg = config.structure
    if cfg is None:
        raise ValueError("STRUCTURE_CONFIG_REQUIRED")
    if sha256_file(path) != source.sha256:
        raise ValueError("STRUCTURE_SOURCE_CHANGED")
    index = json.loads((root / "frames_index.json").read_text())
    chosen, budget_limited = select_frames(index, cfg.sample_interval_sec, cfg.max_frames)
    items, frames = extract_frames(
        path, root, source, chosen, "structure", "구조 검사 자동 시간 표본 · 원본 표시 해상도"
    )
    plan = {
        "source_sha256": source.sha256,
        "strategy": "uniform_display_time_first_at_or_after",
        "single_sample_policy": "midpoint",
        "multiple_sample_policy": "include_endpoints",
        "scope": "sampled_frames_only",
        "sample_interval_sec": cfg.sample_interval_sec,
        "budget_limited": budget_limited,
        "frames": chosen,
        "shot_coverage": "not_measured",
    }
    write_json(root / "structure/plan.json", plan)
    findings, results, inspected, missing = [], [], [], []
    incomplete = budget_limited
    labels = {"hands": "손·손가락", "face": "얼굴", "body": "신체 연결", "text": "문자 형태"}
    for row in chosen:
        item = frames[row["index"]]
        call_name = f"frame-{row['index']:06d}"
        result = request_frame(
            root / item.path,
            root / "structure/calls" / call_name,
            {
                "source_sha256": source.sha256,
                "frame": row,
                "display_width": item.width,
                "display_height": item.height,
            },
            config,
            settings,
            replay / "structure/calls" / call_name if replay else None,
        )
        results.append({"frame_index": row["index"], "time_sec": row["time_sec"], **result})
        if result["status"] != "completed":
            incomplete = True
            missing.append({"time_sec": row["time_sec"], "reason": result["error_code"]})
            continue
        inspected.append(row["time_sec"])
        for category, check in result["observation"].items():
            if check["limited"] or check["status"] == "not_verifiable":
                incomplete = True
                missing.append(
                    {"time_sec": row["time_sec"], "check": category, "reason": check["reason_ko"]}
                )
            for region in check["regions"]:
                from review_anomaly_v3.schemas.models import Box

                box = Box.model_validate(region["bbox"])
                finding_id = f"structure-{len(findings) + 1:04d}"
                crop = crop_evidence(
                    root,
                    item,
                    box,
                    evidence_id=f"{finding_id}-crop",
                    description=f"{labels[category]} 후보 · 원본 픽셀 크롭 · 결함 미확정",
                )
                items.append(crop)
                # A single frame does not establish persistence until the next sampled frame.
                end = min(
                    source.duration_sec,
                    index[row["index"] + 1]["time_sec"]
                    if row["index"] + 1 < len(index)
                    else source.duration_sec,
                )
                if end <= row["time_sec"]:
                    end = min(source.duration_sec, row["time_sec"] + row["duration_sec"])
                interval = (
                    TimeRange(start_sec=row["time_sec"], end_sec=end)
                    if end > row["time_sec"]
                    else None
                )
                findings.append(
                    Finding(
                        id=finding_id,
                        category="structure",
                        code=f"STRUCTURE_{category.upper()}",
                        outcome="uncertain",
                        severity="warning",
                        stage="candidate",
                        description_ko=f"{labels[category]} 구조 이상 의심 — 확인 필요",
                        time_range=interval,
                        bbox=box,
                        evidence_ids=[item.id, crop.id],
                        observed=region["observed_ko"],
                        normal_alternative=region["normal_alternative_ko"],
                    )
                )
    summary = {
        "plan": plan,
        "frames": results,
        "incomplete": incomplete,
        "unverified": missing,
        "candidate_count": len(findings),
        "quality_gate": "not_evaluated",
        "logical_requests": sum(r["logical_requests"] for r in results),
        "actual_cost": None,
    }
    write_json(root / "structure/observations.json", summary)
    failed = any(r["status"] != "completed" for r in results)
    coverage = Coverage(
        check_id="structure",
        execution="failed" if failed else "completed",
        observability="not_verifiable" if incomplete else "verifiable",
        reason=(
            "STRUCTURE_FRAME_REQUEST_FAILED"
            if failed
            else "STRUCTURE_SAMPLE_LIMIT_OR_VISIBILITY"
            if incomplete
            else "STRUCTURE_SAMPLED_FRAMES_ONLY"
        ),
        inspected_times_sec=inspected,
    )
    notes = [
        "정적 구조 1차 후보 검사: 자동 시간 표본만 판독. 샷별·전 프레임 검사를 보장하지 않습니다.",
        "손·얼굴·신체·문자 VLM 관찰이며 결함 확정/제품 정합성/철자 검사가 아닙니다.",
        "작거나 가려진 대상의 누락 가능성, 별도 대상 검출·크롭 재판독·시간적 검증은 후속입니다.",
        "실제 구조 결함 라벨셋의 recall/오탐률은 미측정입니다. 후보가 없어도 정상 인증이 아닙니다.",
    ]
    if incomplete:
        notes.append("구조 판독 미완료: structure/observations.json의 unverified 참조.")
    if budget_limited:
        notes.append("STRUCTURE_SAMPLE_BUDGET: 표본 상한으로 시간 간격을 늘렸습니다.")
    for item in missing:
        notes.append(f"구조 {item['time_sec']:.3f}초 {item.get('check', '')}: {item['reason']}")
    return findings, items, coverage, notes, incomplete
