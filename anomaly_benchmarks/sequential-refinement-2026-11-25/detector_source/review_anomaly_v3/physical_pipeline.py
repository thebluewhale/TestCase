"""Independent interaction discovery followed by actual-time dense event review."""

import json
from pathlib import Path

from review_anomaly_v3.adapters.physical import request_physical
from review_anomaly_v3.config import Config
from review_anomaly_v3.evidence.build import crop_evidence
from review_anomaly_v3.evidence.sampling import extract_frames, select_frames
from review_anomaly_v3.io import write_json
from review_anomaly_v3.observations.physical import resolve_observation
from review_anomaly_v3.observations.physical_context import continuity, sequence_frames
from review_anomaly_v3.schemas.models import Box, Coverage, Finding, InputManifest, TimeRange
from review_anomaly_v3.settings import Settings


def physical_review(
    path: Path,
    root: Path,
    source: InputManifest,
    config: Config,
    settings: Settings,
    replay: Path | None = None,
):
    cfg = config.physical
    if cfg is None:
        raise ValueError("PHYSICAL_CONFIG_REQUIRED")
    index = json.loads((root / "frames_index.json").read_text())
    by_index = {row["index"]: row for row in index}
    chosen, limited = select_frames(index, cfg.discovery_interval_sec, cfg.max_discovery_frames)
    items, discovery_frames = extract_frames(
        path, root, source, chosen, "physical-discovery", "상호작용 자동 탐색 · 원본 표시 프레임"
    )
    plan = {
        "source_sha256": source.sha256,
        "discovery_frames": chosen,
        "discovery_interval_sec": cfg.discovery_interval_sec,
        "sample_budget_limited": limited,
        "context_sec": cfg.context_sec,
        "sequence_interval_sec": cfg.sequence_interval_sec,
        "max_event_reviews": cfg.max_event_reviews,
        "scope": "sampled_interactions_only",
        "shot_coverage": "not_measured",
        "automatic_label_targeting": False,
    }
    write_json(root / "physical/plan.json", plan)
    calls, events, findings, missing, inspected = [], [], [], [], set()
    if limited:
        missing.append({"event_id": None, "reason": "PHYSICAL_DISCOVERY_SAMPLE_BUDGET"})

    def call(name, frames, evidence, stage, event=None):
        result = request_physical(
            [root / evidence[r["index"]].path for r in frames],
            root / "physical/calls" / name,
            {
                "source_sha256": source.sha256,
                "display_width": source.display_width,
                "display_height": source.display_height,
            },
            {"frames": frames, "interaction": event},
            stage,
            config,
            settings,
            replay / "physical/calls" / name if replay else None,
        )
        calls.append({"call_id": name, **result})
        if result["status"] != "completed":
            missing.append({"event_id": name, "reason": result["error_code"]})
        return result

    if len(chosen) < 3:
        discovery = None
        missing.append({"event_id": None, "reason": "PHYSICAL_DISCOVERY_TOO_SHORT"})
    else:
        discovery = call("discovery", chosen, discovery_frames, "discover")
    discovered = []
    if discovery and discovery["status"] == "completed":
        observation = discovery["observation"]
        if observation["limited"]:
            missing.append({"event_id": None, "reason": observation["reason_ko"]})
        discovered = observation["events"]
    for ordinal, interaction in enumerate(discovered):
        event_id = f"physical-event-{ordinal:03d}"
        record = {"id": event_id, "interaction": interaction, "status": "pending"}
        events.append(record)
        if ordinal >= cfg.max_event_reviews:
            record.update(status="not_verifiable", guards=["PHYSICAL_EVENT_BUDGET"])
            missing.append({"event_id": event_id, "reason": "PHYSICAL_EVENT_BUDGET"})
            continue
        rows = sequence_frames(
            index, interaction["anchor_frame_index"], cfg.context_sec, cfg.sequence_interval_sec
        )
        sequence_items, sequence_evidence = extract_frames(
            path, root, source, rows, event_id, "상호작용 전후 시퀀스 · 원본 시각/픽셀"
        )
        items += sequence_items
        diagnostics = continuity(
            root, rows, sequence_evidence, cfg.max_sequence_gap_sec, cfg.possible_cut_mae
        )
        record.update(frames=rows, continuity=diagnostics)
        if len(rows) < 3:
            record.update(status="not_verifiable", guards=["SEQUENCE_TOO_SHORT"])
            missing.append({"event_id": event_id, "reason": "SEQUENCE_TOO_SHORT"})
            continue
        result = call(event_id, rows, sequence_evidence, "review", interaction)
        if result["status"] != "completed":
            record.update(status="failed", reason=result["error_code"])
            continue
        observation = result["observation"]
        status, guards = resolve_observation(observation, diagnostics["guards"])
        record.update(status=status, guards=guards, observation=observation)
        # Preserve per-reference native crops even when the causal comparison is withheld.
        linked, crops = [], {}
        for position, role in enumerate(("before", "during", "after")):
            ref = observation[role]
            if ref is None:
                continue
            frame = sequence_evidence[ref["frame_index"]]
            crop = crop_evidence(
                root,
                frame,
                Box.model_validate(ref["bbox"]),
                evidence_id=f"{event_id}-{position}-{role}-crop",
                description=f"상호작용 {role} · 원본 크롭 · 결함 미확정",
            )
            items.append(crop)
            crops[role] = crop
            linked += [frame.id, crop.id]
        record["evidence_ids"] = linked
        if status == "not_verifiable":
            missing.append({"event_id": event_id, "reason": ", ".join(guards)})
            continue
        inspected.update(row["time_sec"] for row in rows)
        if status != "suspected":
            continue
        before = by_index[observation["before"]["frame_index"]]
        after = by_index[observation["after"]["frame_index"]]
        end = min(
            source.duration_sec,
            index[after["index"] + 1]["time_sec"]
            if after["index"] + 1 < len(index)
            else source.duration_sec,
        )
        source_note = (
            "모델의 영상 관찰에 근거한 추론"
            if observation["expectation_basis"] == "visible_sequence"
            else "모델의 물리적 가설(사용자 제공 기준 아님)"
        )
        findings.append(
            Finding(
                id=event_id,
                category="physical_interaction",
                code=f"PHYSICAL_{observation['code'].upper()}",
                stage="candidate",
                outcome="uncertain",
                severity="warning",
                description_ko="상호작용 후 변화 불일치 의심 — 확인 필요",
                time_range=TimeRange(start_sec=before["time_sec"], end_sec=end),
                bbox=crops["during"].source_box,
                evidence_ids=linked,
                observed=(
                    "접촉/행동: "
                    + observation["action_ko"]
                    + "\n전: "
                    + observation["observed_before_ko"]
                    + "\n중: "
                    + observation["observed_during_ko"]
                    + "\n후: "
                    + observation["observed_after_ko"]
                ),
                expected=observation["expected_ko"],
                expected_source=source_note + ": " + observation["expectation_basis_ko"],
                normal_alternative=observation["normal_alternative_ko"],
                metrics={
                    "sequence_frames": float(len(rows)),
                    "max_observed_gap_sec": max(p["gap_sec"] for p in diagnostics["pairs"]),
                    "max_thumbnail_mae": max(p["thumbnail_mae"] for p in diagnostics["pairs"]),
                },
            )
        )
    failed = any(c["status"] != "completed" for c in calls)
    incomplete = bool(missing)
    no_interaction = bool(
        discovery
        and discovery["status"] == "completed"
        and discovery["observation"]["status"] == "no_interaction"
    )
    summary = {
        "plan": plan,
        "calls": calls,
        "events": events,
        "unverified": missing,
        "incomplete": incomplete,
        "candidate_count": len(findings),
        "logical_requests": sum(c["logical_requests"] for c in calls),
        "actual_cost": None,
        "quality_gate": "not_evaluated",
    }
    write_json(root / "physical/observations.json", summary)
    coverage = Coverage(
        check_id="physical_interaction",
        execution="failed" if failed else "completed",
        observability="not_verifiable"
        if incomplete
        else "not_applicable"
        if no_interaction
        else "verifiable",
        reason="PHYSICAL_REQUEST_FAILED"
        if failed
        else "PHYSICAL_LIMIT_OR_UNVERIFIABLE"
        if incomplete
        else "PHYSICAL_NO_INTERACTION_IN_SAMPLES"
        if no_interaction
        else "PHYSICAL_SAMPLED_EVENTS_ONLY",
        inspected_times_sec=sorted(inspected),
    )
    notes = [
        "물리 상호작용 초기 후보 검사: 자동 탐색 사건의 전/중/후 표본만 검사합니다.",
        "기대 변화는 모델 관찰/물리 가설이며 사용자 기준·실측 물성·제품 스펙이 아닙니다.",
        "가림·대상 불명·컷/큰 화면 변화·관측 공백·기대 불명은 판단 불가로 보존합니다.",
        "원본 시각과 픽셀 크롭을 보존하지만 공급자 내부 이미지 처리 해상도는 보장하지 않습니다.",
        "탐색 누락·짧은 사건·창 밖 사건·작은 대상과 샷 경계 검출의 한계가 있습니다.",
        "실제 물리 결함 성능은 미측정입니다. 후보/미검출은 결함 확정/정상 인증이 아닙니다.",
    ]
    for item in missing:
        notes.append(f"물리 {item['event_id'] or '탐색'}: {item['reason']}")
    return findings, items, coverage, notes, incomplete
