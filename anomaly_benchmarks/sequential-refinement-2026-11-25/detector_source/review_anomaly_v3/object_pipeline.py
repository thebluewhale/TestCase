"""Object candidates from a hash-bound cached API run; never reads benchmark labels."""

import json
from pathlib import Path

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import merge_candidates, propose_objects
from review_anomaly_v3.evidence.build import crop_evidence
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.observations.object_change_onset import refine_changes
from review_anomaly_v3.observations.object_context import (
    changed_support,
    inspect_context,
    resolve_context,
    temporal_context,
)
from review_anomaly_v3.observations.object_duplicates import merge_shared_changes
from review_anomaly_v3.observations.object_exit import verify_moving_exit
from review_anomaly_v3.observations.object_guard_review import review_guarded_terminations
from review_anomaly_v3.observations.object_motion import verify_continuous_motion
from review_anomaly_v3.observations.object_onset import refine_delayed_terminations
from review_anomaly_v3.observations.object_reacquisition import refine_terminations
from review_anomaly_v3.observations.object_recovery import verify_recovery
from review_anomaly_v3.observations.object_switch import verify_track_switch
from review_anomaly_v3.observations.object_tracks import load_observations
from review_anomaly_v3.schemas.models import Box, Coverage, Evidence, Finding, TimeRange

TITLES = {
    "OBJECT_TRACK_END": "추적 종료와 국소 영상 변화 — 소실 여부 확인 필요",
    "OBJECT_AREA_JUMP": "객체 박스 크기 급변 후보",
    "OBJECT_ASPECT_JUMP": "객체 박스 종횡비 급변 후보",
    "OBJECT_POSITION_JUMP": "객체 위치 급변 후보",
    "OBJECT_IOU_DROP": "연속 객체 박스 중첩 감소 후보",
}


def object_review(path: Path, root: Path, source, config, api: Path, seed_api: Path | None = None):
    cfg = config.objects
    if cfg is None:
        raise ValueError("Object configuration required")
    data, request, raw = load_observations(api, source, cfg)
    write_json(root / "object_api_request.json", request)
    write_json(root / "object_api_response.json", raw)
    data["review_whole_part"] = seed_api is not None
    result = propose_objects(data, cfg)
    if seed_api is not None:
        from review_anomaly_v3.adapters.object_seed import load_seeds
        from review_anomaly_v3.observations.seed_tracking import track_seeds

        try:
            record = load_seeds(seed_api, source.sha256)
            write_json(root / "object_seed_discovery.json", record)
            seed_result = track_seeds(path, record, data, cfg.seed_tracking)
            write_json(root / "object_seed_tracking.json", seed_result)
            supplemental = propose_objects(
                {
                    **data,
                    "tracks": seed_result["tracks"],
                    "incomplete_reasons": seed_result["incomplete_reasons"],
                },
                cfg,
            )
            states = {t["track_id"]: t["end_state"] for t in seed_result["tracks"]}
            for event in supplemental["raw_events"]:
                event["id"] = "seed-" + event["id"]
                if event["kind"] == "termination" and states[event["track_id"]] not in {
                    "abrupt_loss",
                    "video_end",
                    "shot_change",
                }:
                    event["status"] = "unresolved"
                    event["guards"].append("SEED_APPEARANCE_UNRESOLVED")
            result["raw_events"].extend(supplemental["raw_events"])
            result["diagnostics"].extend(supplemental["diagnostics"] + seed_result["diagnostics"])
            result["incomplete_reasons"].extend(supplemental["incomplete_reasons"])
            data["tracks"].extend(seed_result["tracks"])
        except Exception as exc:
            result["incomplete_reasons"].append("SEED_TRACKING_FAILED")
            write_json(root / "object_seed_failure.json", {"error_type": type(exc).__name__})
    write_json(root / "object_observations.json", data)
    if len(result["raw_events"]) > cfg.max_events:
        result["raw_events"] = sorted(result["raw_events"], key=lambda e: e["start_sec"])[
            : cfg.max_events
        ]
        result["incomplete_reasons"].append("OBJECT_EVENT_LIMIT")
    pending = [e for e in result["raw_events"] if e["status"] == "needs_context"]
    if len(pending) > cfg.max_context_events:
        result["incomplete_reasons"].append("OBJECT_CONTEXT_LIMIT")
        for e in pending[cfg.max_context_events :]:
            e.update(status="unresolved", guards=e["guards"] + ["CONTEXT_NOT_MEASURED"])
    pending = pending[: cfg.max_context_events]
    frames = json.loads((root / "frames_index.json").read_text())
    times = np.array([f["time_sec"] for f in frames])
    requested = {t for e in pending for t in e["context_times"]}
    indices = {t: int(np.argmin(abs(times - t))) for t in requested}
    wanted = set(indices.values())
    sequences = {}
    detail_wanted = set(sorted(wanted)[: cfg.temporal_frame_budget]) if seed_api else set()
    for event in pending:
        a, b = [indices[t] for t in event["context_times"]]
        if event["kind"] == "change" and 4 <= b - a + 1 <= cfg.temporal_max_frames:
            sequence = list(range(a, b + 1))
            if len(detail_wanted.union(sequence)) <= cfg.temporal_frame_budget:
                sequences[event["id"]] = sequence
                detail_wanted.update(sequence)
    wanted.update(detail_wanted)
    details = {}
    thumbnails = {}
    if wanted:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    thumbnails[i] = np.asarray(gray.resize((160, 90), Image.Resampling.BILINEAR))
                    if i in detail_wanted:
                        factor = min(1.0, 640 / max(gray.size))
                        size = (round(gray.width * factor), round(gray.height * factor))
                        details[i] = np.asarray(gray.resize(size, Image.Resampling.BILINEAR))
                if i >= max(wanted):
                    break
    for event in pending:
        a, b = [indices[t] for t in event["context_times"]]
        event["context_frame_times_sec"] = [float(times[a]), float(times[b])]
        if (
            a == b
            or max(
                abs(times[a] - event["context_times"][0]), abs(times[b] - event["context_times"][1])
            )
            > cfg.max_pair_sec
        ):
            measured = {"state": "unresolved", "reason": "CONTEXT_TIME_RESOLUTION"}
        else:
            measured = inspect_context(
                thumbnails[a],
                thumbnails[b],
                event["bbox_xywh"],
                (source.display_width, source.display_height),
                cfg,
            )
        resolve_context(event, measured, cfg)
        if event["status"] == "candidate" and event["kind"] == "change":
            event["temporal_context"] = {
                "state": "unavailable",
                "reason": "TEMPORAL_COUNT_OR_FRAME_BUDGET",
            }
        if event["status"] == "candidate" and event["id"] in sequences:
            sequence = sequences[event["id"]]
            temporal = temporal_context(
                [details[i] for i in sequence],
                times[sequence],
                event["bbox_xywh"],
                (source.display_width, source.display_height),
                cfg,
            )
            event["temporal_context"] = temporal
            if temporal.get("distributed_change"):
                event["status"] = "deferred"
                event["guards"].append("DISTRIBUTED_LOCAL_CHANGE")
    if seed_api is not None:
        refine_changes(path, result["raw_events"], times, data, cfg)
        refine_delayed_terminations(path, result["raw_events"], times, data, cfg)
        review_guarded_terminations(path, result["raw_events"], times, data, cfg)
    verify_recovery(
        path,
        result["raw_events"],
        times,
        (source.display_width, source.display_height),
        data["shots"],
        cfg,
    )
    events = merge_candidates(result["raw_events"], cfg)
    if seed_api is not None:
        events = merge_seed_duplicates(
            events,
            cfg,
            details=details,
            indices=indices,
            image_size=(source.display_width, source.display_height),
        )
    for event in events:
        if event.get("guard_refinement", {}).get("state") == "supported":
            event["codes"] = event["termination_refinement"]["codes"]
    if seed_api is not None:
        refine_terminations(
            path, events, times, (source.display_width, source.display_height), data["shots"], cfg
        )
        verify_continuous_motion(
            path, events, times, (source.display_width, source.display_height), data["shots"], cfg
        )
        verify_moving_exit(path, events, times, data, cfg)
        verify_track_switch(path, events, times, data, cfg)
    switched = [e for e in events if e.get("switch_context", {}).get("state") == "separate"]
    for event in switched:
        for raw_event in result["raw_events"]:
            if raw_event["id"] in event["raw_ids"]:
                raw_event["switch_context"] = event["switch_context"]
                raw_event["status"] = "deferred"
                raw_event["guards"] = [*raw_event["guards"], "DISTINCT_OBJECTS_PERSIST"]
    moving = [e for e in events if e.get("motion_context", {}).get("state") == "continuous"]
    for event in moving:
        for raw_event in result["raw_events"]:
            if raw_event["id"] in event["raw_ids"]:
                raw_event["motion_context"] = event["motion_context"]
                raw_event["status"] = "deferred"
                raw_event["guards"] = [*raw_event["guards"], "CONTINUOUS_OBJECT_MOTION"]
    if seed_api is not None:
        merge_shared_changes(path, events, times, data, cfg)
        for event in events:
            if event["status"] == "corroborating":
                for raw_event in result["raw_events"]:
                    if raw_event["id"] in event["raw_ids"]:
                        raw_event["pre_merge_status"] = raw_event["status"]
                        raw_event["status"] = "corroborating"
                        raw_event["merged_into"] = event["merged_into"]
    candidates = [e for e in events if e["status"] == "candidate"]
    selected = candidates[: cfg.max_report_candidates]
    if len(selected) < len(candidates):
        result["incomplete_reasons"].append("OBJECT_REPORT_LIMIT")
    evidence, findings = [], []
    schedules = {}
    for event in [*selected, *moving, *switched]:
        target = [
            max(0, event["start_sec"] - cfg.context_sec),
            event["start_sec"],
            min(float(times[-1]), event["end_sec"]),
        ]
        target.extend(event.get("termination_refinement", {}).get("frame_times_sec", []))
        target.extend(event.get("motion_context", {}).get("frame_times_sec", []))
        target.extend(event.get("switch_context", {}).get("frame_times_sec", []))
        target.extend(event.get("change_refinement", {}).get("frame_times_sec", []))
        target.extend(event.get("duplicate_frame_times_sec", []))
        schedules[event["id"]] = sorted({int(np.argmin(abs(times - t))) for t in target})
    wanted = {i for values in schedules.values() for i in values}
    frame_evidence = {}
    if wanted:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if i in wanted:
                    image = frame.to_image()
                    rel = f"evidence/object-frame-{i:06d}.png"
                    image.save(root / rel)
                    item = Evidence(
                        id=f"object-frame-{i}",
                        kind="frame",
                        path=rel,
                        sha256=sha256_file(root / rel),
                        mime_type="image/png",
                        source_time_sec=float(times[i]),
                        width=image.width,
                        height=image.height,
                        description="객체 후보 전후 원본 프레임; 정답 라벨 미사용",
                    )
                    evidence.append(item)
                    frame_evidence[i] = item
                if i >= max(wanted):
                    break
    for event in selected:
        x, y, w, h = event["bbox_xywh"]
        width, height = source.display_width, source.display_height
        coords = [
            max(0, x / width),
            max(0, y / height),
            min(1, (x + w) / width),
            min(1, (y + h) / height),
        ]
        if coords[2] <= coords[0] or coords[3] <= coords[1]:
            result["incomplete_reasons"].append("OBJECT_OUTSIDE_DISPLAY")
            continue
        box = Box(x_min=coords[0], y_min=coords[1], x_max=coords[2], y_max=coords[3])
        refs = [frame_evidence[i] for i in schedules[event["id"]]]
        center = min(refs, key=lambda e: abs(e.source_time_sec - event["start_sec"]))
        crop = crop_evidence(
            root,
            center,
            box,
            evidence_id=event["id"] + "-crop",
            description="자동 후보 영역의 원본 픽셀 크롭; 화면 밖 박스는 표시 범위만 잘라냄",
        )
        evidence.append(crop)
        extra_refs = []
        refinement = event.get("termination_refinement", {})
        if refinement.get("state") == "reclassified":
            bx, by, bw, bh = refinement["matches"][0]["source_bbox_xywh"]
            target_time = refinement["frame_times_sec"][1]
            after_frame = min(refs, key=lambda item: abs(item.source_time_sec - target_time))
            after_box = Box(
                x_min=max(0, bx / width),
                y_min=max(0, by / height),
                x_max=min(1, (bx + bw) / width),
                y_max=min(1, (by + bh) / height),
            )
            after_crop = crop_evidence(
                root,
                after_frame,
                after_box,
                evidence_id=event["id"] + "-reacquired-crop",
                description="추적 종료 뒤 다시 찾은 외형 후보; 동일 객체 확정 아님",
            )
            evidence.append(after_crop)
            extra_refs.append(after_crop.id)
        findings.append(
            Finding(
                id=event["id"],
                category="object_temporal",
                code=event["codes"][0],
                stage="candidate",
                outcome="uncertain",
                severity="warning",
                description_ko=" / ".join(TITLES[c] for c in event["codes"]),
                time_range=TimeRange(start_sec=event["start_sec"], end_sec=event["end_sec"]),
                bbox=box,
                evidence_ids=[crop.id, *extra_refs, *[e.id for e in refs]],
                observed=f"{event['track_id']}: {', '.join(event['codes'])}. "
                + (
                    "종료 뒤 두 프레임에서 대응 외형과 기하 변화를 다시 확인했습니다. "
                    "동일 객체 확정은 아닙니다."
                    if event.get("termination_refinement", {}).get("state") == "reclassified"
                    else "추적기의 박스 변화·단절과 원본 전후 영상을 함께 확인해야 합니다."
                ),
                expected="연속 객체의 움직임과 가림·퇴장·카메라 운동으로 설명되는지 확인",
                expected_source="시간 정렬된 API 관측과 원본 영상; 정답 원본 없음",
                normal_alternative=(
                    "추적 오차·가림·재등장·카메라 운동·의도된 연출 가능성이 남아 있습니다."
                ),
                metrics={**event["metrics"], "raw_events": len(event["raw_ids"])},
            )
        )
    for event in events:
        event["displayed"] = any(f.id == event["id"] for f in findings)
    unresolved = sum(e["status"] == "unresolved" for e in result["raw_events"])
    if unresolved:
        result["incomplete_reasons"].append("OBJECT_CONTEXT_UNRESOLVED")
    result.update(events=events, displayed=len(findings), candidate_count=len(candidates))
    result["incomplete_reasons"] = sorted(set(result["incomplete_reasons"]))
    result["whole_part_reviews"] = data.get("whole_part_reviews", [])
    write_json(root / "object_candidates.json", result)
    usable = any(
        len(t["observations"]) >= cfg.min_track_samples and t["confidence"] >= cfg.min_confidence
        for t in data["tracks"]
    )
    incomplete = bool(result["incomplete_reasons"]) or not usable
    coverage = Coverage(
        check_id="object_temporal",
        execution="skipped" if incomplete else "completed",
        observability="not_verifiable" if incomplete else "verifiable",
        reason=";".join(result["incomplete_reasons"])
        if result["incomplete_reasons"]
        else "OBJECT_TRACK_CANDIDATES_ONLY"
        if usable
        else "NO_USABLE_TRACKS",
        inspected_times_sec=sorted(
            {o["time_sec"] for t in data["tracks"] for o in t["observations"]}
        ),
    )
    notes = [
        "API 및 요청된 첫 프레임 보조 추적의 관측 대상만 검사합니다. 결함을 확정하지 않습니다.",
        "가림·후속 트랙·카메라 운동은 가능한 대안이며 확인된 원인이나 동일 객체 재식별이 아닙니다.",
        "축소 휘도 영상의 제한된 이동·줌 비교입니다. "
        "작은 변화·회전·복잡한 운동은 놓칠 수 있습니다.",
        "정적 외형·해부학 이상은 별도 structure 검사 대상입니다.",
    ]
    if seed_api is not None:
        notes.append(
            "보조 경로는 첫 프레임의 최대 6개 대상에서만 시작합니다. "
            "고정 외형의 이동/축척 비교이며 회전·가림 이후 재식별을 보장하지 않습니다."
        )
    if switched:
        notes.append(
            "추적 연결 전후에 두 외형이 따로 유지되어 일부 급변 후보를 보류했습니다. "
            "원래 후보·두 경로는 object_candidates.json, 확인 원본은 evidence에 보존합니다. "
            "짧은 구간의 추적 연결 검증이며 정상 인증은 아닙니다."
        )
    if moving:
        notes.append(
            "종료 뒤 외형의 연속 이동을 중간 프레임에서 확인해 일부 후보를 보류했습니다. "
            "확인한 짧은 구간의 이동 근거이며 전체 영상의 정상 인증은 아닙니다. "
            "원래 후보와 이동 경로는 object_candidates.json, "
            "원본 확인 프레임은 evidence에 보존합니다."
        )
    notes.append(
        f"원시 이벤트 {len(result['raw_events'])}건, 병합 이벤트 {len(events)}건, "
        f"표시 대상 후보 {len(candidates)}건, "
        f"표시 {len(findings)}건, 맥락 미해결 {unresolved}건. "
        "보류 사유는 object_candidates.json에 보존합니다."
    )
    return findings, evidence, coverage, notes, incomplete


def merge_seed_duplicates(events, config, *, details=None, indices=None, image_size=None):
    """동일 시공간/유형의 API·보조 중복만 병합하고 원시 근거는 모두 보존한다."""
    from review_anomaly_v3.candidates.objects import iou

    output = []
    for event in sorted(events, key=lambda e: e["track_id"].startswith("seed-")):
        # 여러 API 후보 중 실제 근거가 맞는 대상을 모두 검토한다.
        matches = [
            p
            for p in output
            if p["track_id"].startswith("seed-") != event["track_id"].startswith("seed-")
            and p["kind"] == event["kind"]
            and set(p["codes"]) == set(event["codes"])
            and p["shot_id"] == event["shot_id"]
            and abs(p["start_sec"] - event["start_sec"]) <= config.merge_gap_sec
        ]
        prior, support = None, None
        for candidate in matches:
            if iou(candidate["bbox_xywh"], event["bbox_xywh"]) >= 0.6:
                prior, support = candidate, {"method": "box_iou"}
                break
            # 낮은 IoU를 억지로 병합하지 않는다. 같은 전후 시각의 변한 픽셀만 대조한다.
            if details is None or candidate["context_times"] != event["context_times"]:
                continue
            pair = [indices.get(t) for t in event["context_times"]]
            if any(i not in details for i in pair):
                continue
            evidence = changed_support(
                details[pair[0]],
                details[pair[1]],
                event["bbox_xywh"],
                candidate["bbox_xywh"],
                image_size,
                config,
            )
            if evidence["supported"]:
                prior, support = candidate, evidence
                break
        if prior is None:
            output.append(event)
        else:
            prior["raw_ids"].extend(event["raw_ids"])
            prior.setdefault("corroborating_tracks", []).append(event["track_id"])
            prior.setdefault("corroborating_regions", []).append(
                {
                    "track_id": event["track_id"],
                    "bbox_xywh": event["bbox_xywh"],
                    "support": support,
                }
            )
    return sorted(output, key=lambda e: e["start_sec"])
