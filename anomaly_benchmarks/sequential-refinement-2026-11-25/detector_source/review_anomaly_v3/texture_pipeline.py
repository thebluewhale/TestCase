"""Sampled material discovery, native crops, spectral observations and VLM candidates."""

import json
from pathlib import Path

from review_anomaly_v3.adapters.texture import request_texture
from review_anomaly_v3.config import Config
from review_anomaly_v3.evidence.build import crop_evidence
from review_anomaly_v3.evidence.sampling import extract_frames, select_frames
from review_anomaly_v3.io import write_json
from review_anomaly_v3.observations.texture import patch_metrics
from review_anomaly_v3.schemas.models import Box, Coverage, Finding, InputManifest, TimeRange
from review_anomaly_v3.settings import Settings


def texture_review(
    path: Path,
    root: Path,
    source: InputManifest,
    config: Config,
    settings: Settings,
    replay: Path | None = None,
):
    cfg = config.texture
    if cfg is None:
        raise ValueError("TEXTURE_CONFIG_REQUIRED")
    index = json.loads((root / "frames_index.json").read_text())
    chosen, budget_limited = select_frames(index, cfg.sample_interval_sec, cfg.max_frames)
    items, frames = extract_frames(
        path, root, source, chosen, "texture", "텍스처 검사 자동 시간 표본 · 원본 표시 해상도"
    )
    plan = {
        "source_sha256": source.sha256,
        "frames": chosen,
        "strategy": "uniform_display_time_first_at_or_after",
        "single_sample_policy": "midpoint",
        "multiple_sample_policy": "include_endpoints",
        "scope": "sampled_frames_and_discovered_regions_only",
        "shot_coverage": "not_measured",
        "budget_limited": budget_limited,
        "sample_interval_sec": cfg.sample_interval_sec,
        "max_crop_reviews": cfg.max_crop_reviews,
        "crop_order": "first_region_per_frame_then_second_region_per_frame",
    }
    write_json(root / "texture/plan.json", plan)
    calls, regions, missing, inspected, findings = [], [], [], set(), []
    if budget_limited:
        missing.append({"reason": "TEXTURE_SAMPLE_BUDGET", "time_sec": None})

    def call(images, name, row, context, stage):
        result = request_texture(
            images,
            root / "texture/calls" / name,
            {
                "source_sha256": source.sha256,
                "frame": row,
                "display_width": source.display_width,
                "display_height": source.display_height,
            },
            context,
            stage,
            config,
            settings,
            replay / "texture/calls" / name if replay else None,
        )
        calls.append(
            {"call_id": name, "frame_index": row["index"], "time_sec": row["time_sec"], **result}
        )
        if result["status"] != "completed":
            missing.append(
                {"time_sec": row["time_sec"], "call_id": name, "reason": result["error_code"]}
            )
        return result

    for row in chosen:
        frame = frames[row["index"]]
        name = f"frame-{row['index']:06d}-locate"
        result = call([root / frame.path], name, row, {}, "locate")
        if result["status"] != "completed":
            continue
        observation = result["observation"]
        if observation["limited"]:
            missing.append(
                {"time_sec": row["time_sec"], "call_id": name, "reason": observation["reason_ko"]}
            )
        if observation["status"] == "no_target" and not observation["limited"]:
            inspected.add(row["time_sec"])
        for ordinal, target in enumerate(observation["regions"]):
            region_id = f"texture-{row['index']:06d}-{ordinal}"
            crop = crop_evidence(
                root,
                frame,
                Box.model_validate(target["bbox"]),
                evidence_id=f"{region_id}-crop",
                description="자동 탐색 표면 · 원본 픽셀 크롭 · 검사 대상(결함 확정 아님)",
            )
            items.append(crop)
            regions.append(
                {
                    "id": region_id,
                    "ordinal": ordinal,
                    "frame": row,
                    "target": target,
                    "crop": crop.model_dump(mode="json"),
                    "status": "pending",
                }
            )
    reviewed = 0
    # Avoid spending the entire crop budget on the beginning of a multi-frame video.
    for region in sorted(regions, key=lambda r: (r["ordinal"], r["frame"]["index"])):
        row, crop = region["frame"], region["crop"]
        if min(crop["width"], crop["height"]) < cfg.min_crop_side_px:
            reason = "TEXTURE_CROP_TOO_SMALL"
        elif reviewed >= cfg.max_crop_reviews:
            reason = "TEXTURE_CROP_BUDGET"
        else:
            reason = None
        if reason:
            region.update(status="not_verifiable", reason=reason)
            missing.append(
                {"time_sec": row["time_sec"], "region_id": region["id"], "reason": reason}
            )
            continue
        metrics = patch_metrics(root / crop["path"], cfg.fft_max_side_px)
        region["metrics"] = metrics
        context = {
            "kind": region["target"]["kind"],
            "description_ko": region["target"]["description_ko"],
            "full_image_crop_box": crop["source_box"],
            "native_patch_metrics": metrics,
            "metrics_scope": "center_native_pixel_window_not_resized_not_skin_mask",
        }
        result = call(
            [root / frames[row["index"]].path, root / crop["path"]],
            region["id"] + "-review",
            row,
            context,
            "crop",
        )
        reviewed += 1
        if result["status"] != "completed":
            region.update(status="failed", reason=result["error_code"])
            continue
        observation = result["observation"]
        region.update(status=observation["status"], observation=observation)
        if observation["status"] == "not_verifiable":
            missing.append(
                {
                    "time_sec": row["time_sec"],
                    "region_id": region["id"],
                    "reason": observation["observed_ko"],
                }
            )
            continue
        inspected.add(row["time_sec"])
        if observation["status"] != "suspected":
            continue
        end = min(
            source.duration_sec,
            index[row["index"] + 1]["time_sec"]
            if row["index"] + 1 < len(index)
            else source.duration_sec,
        )
        if end <= row["time_sec"]:
            end = min(source.duration_sec, row["time_sec"] + row["duration_sec"])
        findings.append(
            Finding(
                id=region["id"],
                category="texture",
                code=f"TEXTURE_{observation['code'].upper()}",
                outcome="uncertain",
                severity="warning",
                stage="candidate",
                description_ko="피부 질감 이상 의심 — 확인 필요"
                if observation["code"] == "waxy_skin"
                else "표면 질감 뭉개짐 의심 — 확인 필요",
                time_range=TimeRange(start_sec=row["time_sec"], end_sec=end)
                if end > row["time_sec"]
                else None,
                bbox=Box.model_validate(crop["source_box"]),
                evidence_ids=[frames[row["index"]].id, crop["id"]],
                observed=(
                    observation["observed_ko"]
                    + "\n미세 질감: "
                    + observation["microdetail_ko"]
                    + "\n반사: "
                    + observation["highlights_ko"]
                    + "\n표면 연속성: "
                    + observation["continuity_ko"]
                ),
                normal_alternative=observation["normal_alternative_ko"],
                metrics=metrics,
            )
        )
    failed = any(c["status"] != "completed" for c in calls)
    incomplete = bool(missing)
    no_target = not regions and not incomplete
    summary = {
        "plan": plan,
        "calls": calls,
        "regions": regions,
        "unverified": missing,
        "incomplete": incomplete,
        "candidate_count": len(findings),
        "logical_requests": sum(c["logical_requests"] for c in calls),
        "crop_reviews": reviewed,
        "actual_cost": None,
        "quality_gate": "not_evaluated",
    }
    write_json(root / "texture/observations.json", summary)
    coverage = Coverage(
        check_id="texture",
        execution="failed" if failed else "completed",
        observability="not_verifiable"
        if incomplete
        else "not_applicable"
        if no_target
        else "verifiable",
        reason="TEXTURE_REQUEST_FAILED"
        if failed
        else "TEXTURE_SAMPLE_LIMIT_OR_VISIBILITY"
        if incomplete
        else "TEXTURE_NO_TARGET_IN_SAMPLES"
        if no_target
        else "TEXTURE_SAMPLED_REGIONS_ONLY",
        inspected_times_sec=sorted(inspected),
    )
    notes = [
        "텍스처 초기 후보 검사: 자동 시간 표본·모델이 찾은 피부/표면만 검사합니다.",
        "원본 크롭 중앙 창 FFT는 보조 관측이며, 낮은 고주파만으로 결함을 판정하지 않습니다.",
        "작은 대상·가림·초점·조명·리터칭·재질 불명은 판독 한계로 보존합니다.",
        "사각형 영역은 피부 마스크가 아닙니다. 제공자 내부 이미지 축소 여부는 보장하지 않습니다.",
        "샷별/전 프레임·시간적 플리커·물리 상호작용은 검사하지 않았습니다.",
        "실제 텍스처 결함 라벨셋의 recall/오탐률은 미측정이며, 후보는 확정 결함이 아닙니다.",
    ]
    for item in missing:
        at = f"{item['time_sec']:.3f}초" if item["time_sec"] is not None else "전체 표본"
        notes.append(f"텍스처 {at}: {item['reason']}")
    return findings, items, coverage, notes, incomplete
