"""객체 대조 평가의 사람용 보기. 저장된 평가/근거만 읽고 검출 결과는 바꾸지 않는다."""

import json
from importlib.resources import files
from pathlib import Path

from review_anomaly_v3.io import contained_path

KINDS = {
    "steady": "변화 없음",
    "occlusion": "가림",
    "exit": "화면 밖 이동",
    "out_of_view": "화면 밖 이동",
    "cut": "장면 전환",
    "camera": "카메라 이동",
    "visible": "대상이 보이는 원본",
    "disappear": "객체 소실",
    "position": "위치 급변",
    "area": "크기 급변",
    "aspect": "비율 급변",
}
EXPLANATIONS = {
    "OBJECT_TRACK_END": (
        "대상을 따라가던 기록이 중간에 끊겼고, 해당 위치의 영상도 달라졌습니다. "
        "실제 소실인지 다른 위치로 이동한 것인지 확인이 필요합니다."
    ),
    "OBJECT_POSITION_JUMP": (
        "짧은 시간에 시스템이 잡은 대상 위치가 크게 바뀌었습니다. 영상에서도 대상이 "
        "갑자기 이동하는지 확인해 주세요."
    ),
    "OBJECT_AREA_JUMP": (
        "앞뒤 프레임에서 시스템이 잡은 대상 영역의 크기가 크게 달라졌습니다. 실제 "
        "크기 변화인지 추적 영역이 바뀐 것인지 확인해 주세요."
    ),
    "OBJECT_ASPECT_JUMP": (
        "시스템이 잡은 대상 영역의 가로·세로 비율이 갑자기 바뀌었습니다. 실제 "
        "변형인지 회전이나 추적 오차인지 확인해 주세요."
    ),
    "OBJECT_IOU_DROP": (
        "앞뒤 프레임에서 같은 대상으로 잡은 두 영역이 덜 겹칩니다. 위치·크기 변화 "
        "또는 추적 오차일 수 있습니다."
    ),
}
EXPECTED = {
    "disappear": "대상이 갑자기 사라지도록 만들었습니다.",
    "position": "대상이 중간 이동 과정 없이 오른쪽으로 옮겨지도록 만들었습니다.",
    "area": "대상이 갑자기 커지도록 만들었습니다.",
    "aspect": "대상이 갑자기 가로로 늘어나고 세로로 줄어들도록 만들었습니다.",
    "steady": "같은 대상이 같은 위치와 모양을 유지하는 정상 대조입니다.",
    "occlusion": "가림막이 연속적으로 움직여 대상을 가리는 정상 변화입니다.",
    "exit": "대상이 연속적으로 이동해 화면 밖으로 나가는 정상 변화입니다.",
    "cut": "배경과 대상 위치가 함께 바뀌는 장면 전환입니다.",
    "camera": "배경과 대상이 함께 수평으로 움직이는 정상 변화입니다.",
}


def present_case(root, sample, row, samples):
    name = sample["id"]
    path = contained_path(root, f"reports/{name}/report.json")
    report = json.loads(path.read_text()) if path.exists() else {}
    evidence = {e["id"]: e for e in report.get("evidence", [])}
    events = sample.get("events", [])
    original = sample["stratum"] == "lasot_original"
    scores = row.get("events", [])
    matched = bool(scores) and scores[0]["detected"]
    code_matched = matched and scores[0]["code_detected"]
    coverage = row.get("coverage") or {}
    incomplete = coverage.get("observability") != "verifiable"
    if events:
        if code_matched:
            result, tone = "변화 위치와 유형을 찾음", "found"
            explanation = (
                "만들어 둔 결함의 시각·위치와 검수 후보가 맞고, 변화 유형도 맞았습니다. "
                "최종 결함 판정은 사람이 확인합니다."
            )
        elif matched:
            result, tone = "위치는 찾았지만 유형이 다름", "review"
            explanation = (
                "변화가 일어난 시각과 위치는 찾았지만, 검수 설명의 유형은 의도한 결함과 "
                "다릅니다. 아래 시스템 근거와 영상을 비교해 주세요."
            )
        else:
            result, tone = "만들어 둔 결함을 놓침", "miss"
            explanation = (
                "라벨에 있는 결함과 시각·위치가 맞는 검수 후보를 내지 못했습니다. "
                "정상이라는 뜻이 아닙니다."
            )
        if row.get("target_pre_event_observed_fraction") == 0:
            explanation += (
                " 변화 직전에는 대상 위치가 관측되지 않아 전후를 비교할 근거가 부족했습니다."
            )
    elif original:
        result, tone = "후보를 직접 확인해 주세요", "review"
        explanation = (
            "이 원본에는 AI 결함 정답이 없습니다. 지적된 변화가 자연스러운 움직임인지 "
            "검수할 문제인지 사람이 판단해 주세요."
        )
    elif incomplete:
        result, tone = "정상 대조 · 판단 근거 부족", "unknown"
        explanation = (
            "정상 변화를 만든 영상이지만 시스템은 일부 구간을 충분히 검사하지 "
            "못했습니다. 후보가 없더라도 정상 판정으로 볼 수 없습니다."
        )
    elif row["displayed_candidates"]:
        result, tone = "정상 대조에 후보가 있음", "review"
        explanation = (
            "정상으로 만든 변화에서 검수 후보가 나왔습니다. 자연스러운 변화까지 지적한 "
            "것인지 확인해 주세요."
        )
    else:
        result, tone = "정상 대조 · 지적 없음", "quiet"
        explanation = (
            "이 대조 영상에서는 검수 후보가 나오지 않았습니다. 모든 대상과 시점을 "
            "정상으로 보증하는 결과는 아닙니다."
        )
    reason = coverage.get("reason", "")
    if "NO_USABLE_TRACKS" in reason:
        observation = "객체 위치를 충분히 따라가지 못해 검사를 마치지 못했습니다."
    elif "OBJECT_CONTEXT_UNRESOLVED" in reason:
        observation = "일부 변화는 가림이나 카메라 움직임 때문인지 확인할 근거가 부족했습니다."
    elif incomplete:
        observation = "검사가 완료되지 않았거나 판단할 근거가 부족한 구간이 있습니다."
    else:
        observation = (
            "관측된 객체의 검사를 마쳤습니다. 관측되지 않은 대상이나 시간은 놓칠 수 있습니다."
        )
    raw_path = contained_path(root, f"reports/{name}/object_candidates.json")
    raw = json.loads(raw_path.read_text()) if raw_path.exists() else {}
    motion_evidence = []
    moving = [
        e for e in raw.get("events", []) if e.get("motion_context", {}).get("state") == "continuous"
    ]
    for event in moving:
        motion = event["motion_context"]
        observation += (
            f" {event['start_sec']:.2f}초에 추적이 끊겼지만 "
            f"{len(motion['frame_times_sec'])}개 연속 프레임에서 "
            "대상의 외형과 완만한 이동을 확인해 "
            "소실 지적을 보류했습니다. 위치가 갑자기 바뀌거나 관측이 끊겼으면 보류하지 않습니다. "
            "아래 원본 프레임은 이동 확인 근거이며 정상 인증은 아닙니다."
        )
        targets = [
            motion["reference_time_sec"],
            motion["reference_time_sec"] + 0.1,
            motion["frame_times_sec"][-1],
        ]
        frames = [
            e
            for e in report.get("evidence", [])
            if e["kind"] == "frame" and e["id"].startswith("object-frame-")
        ]
        for target in targets:
            if not frames:
                continue
            item = min(frames, key=lambda e: abs(e["source_time_sec"] - target))
            rel = f"reports/{name}/{item['path']}"
            contained_path(root, rel)
            if not any(e["path"] == rel for e in motion_evidence):
                motion_evidence.append(
                    {"path": rel, "time": item["source_time_sec"], "label": "연속 이동 확인 원본"}
                )
    switch_evidence = []
    for event in raw.get("events", []):
        context = event.get("switch_context", {})
        if context.get("state") != "separate":
            continue
        observation += (
            f" {event['start_sec']:.2f}–{event['end_sec']:.2f}초에 추적 상자가 바뀌었지만, "
            f"원본 {len(context['frame_times_sec'])}개 프레임에서 이전 대상과 새 대상의 외형이 "
            "각각 따로 유지되는 것을 확인했습니다. 다른 대상으로 추적 연결이 바뀐 근거가 있어 "
            "크기·위치 등의 급변 지적을 보류했습니다. 전체 영상의 정상 인증은 아닙니다."
        )
        for stamp in context["frame_times_sec"]:
            frames = [
                e
                for e in report.get("evidence", [])
                if e["kind"] == "frame" and e["id"].startswith("object-frame-")
            ]
            if not frames:
                continue
            item = min(frames, key=lambda e: abs(e["source_time_sec"] - stamp))
            rel = f"reports/{name}/{item['path']}"
            contained_path(root, rel)
            if not any(e["path"] == rel for e in switch_evidence):
                switch_evidence.append(
                    {
                        "path": rel,
                        "time": item["source_time_sec"],
                        "label": "두 대상의 공존 확인 원본",
                    }
                )
    distributed = sum(
        "DISTRIBUTED_LOCAL_CHANGE" in e.get("guards", []) for e in raw.get("raw_events", [])
    )
    if distributed:
        observation += (
            f" 추적 상자가 급변한 원시 구간 {distributed}건은 중간 프레임에서도 변화가 "
            "이어지고 뚜렷한 국소 급변이 없어 지적을 보류했습니다. 정상 확정은 아닙니다."
        )
    recovered = sum(
        "RECOVERED_MOVING_OCCLUSION_POSSIBLE" in e.get("guards", [])
        for e in raw.get("raw_events", [])
    )
    if recovered:
        observation += (
            f" 원시 구간 {recovered}건은 변화 영역이 여러 프레임 동안 이동하고, "
            "전후 같은 위치의 외형이 복원되어 일시적 가림 가능성으로 지적을 보류했습니다. "
            "동일 객체나 정상 여부를 확정한 것은 아닙니다."
        )
    boundary = sum(
        e.get("recovery_context", {}).get("reason") == "RECOVERY_CONTEXT_BOUNDARY"
        for e in raw.get("raw_events", [])
    )
    if boundary:
        observation += (
            " 일부 후보는 영상 끝이나 컷 때문에 가림 전후 외형을 비교할 문맥이 부족해 "
            "그대로 유지했습니다."
        )
    candidates = []
    for candidate in row.get("candidate_events", []):
        finding = next((f for f in report.get("findings", []) if f["id"] == candidate["id"]), {})
        images = []
        for ref in finding.get("evidence_ids", []):
            item = evidence.get(ref)
            if item and item["kind"] in {"crop", "frame"}:
                rel = f"reports/{name}/{item['path']}"
                contained_path(root, rel)
                images.append(
                    {
                        "path": rel,
                        "time": item["source_time_sec"],
                        "label": "종료 뒤 다시 찾은 외형"
                        if "reacquired-crop" in item["id"]
                        else "지적 영역 확대"
                        if item["kind"] == "crop"
                        else "원본 프레임",
                    }
                )
        reasons = [
            EXPLANATIONS.get(c, "대상 변화가 관측되어 영상 확인이 필요합니다.")
            for c in candidate["codes"]
        ]
        if any(
            r.get("support", {}).get("method") == "changed_pixels_contained"
            for r in candidate.get("corroborating_regions", [])
        ):
            whole_part = any(
                r.get("method") == "whole_part" for r in candidate.get("corroborating_regions", [])
            )
            reasons.append(
                (
                    "사람과 의상 추적이 같은 급변을 각각 지적했습니다. "
                    if whole_part
                    else "보조 추적도 같은 시각에 변화를 찾았습니다. "
                )
                + "두 영역의 실제 급변 시각이 같고, 병합할 영역에서 변한 픽셀의 90% 이상이 "
                "대표 지적 영역에 포함되어 한 건으로 모았습니다. "
                "각 추적의 원래 유형·영역·판정은 상세 리포트에 보존했습니다."
            )
        guard = candidate.get("guard_refinement", {})
        if guard.get("state") == "supported":
            reasons.append(
                "처음에는 장면 전환 경계 또는 겹친 추적 기록 때문에 지적을 보류했습니다. "
                "대상이 있던 곳과 다시 나타난 곳을 제외한 배경은 유지됐고, "
                "직후 두 프레임에서 고유한 외형과 위치·비율 변화를 확인해 후보로 표시했습니다. "
                "원래 보류 근거는 상세 리포트에 남아 있으며 동일 객체나 결함 확정은 아닙니다."
            )
        change = candidate.get("change_refinement", {})
        if change.get("state") == "supported":
            reasons.append(
                "추적 박스 기록뿐 아니라 실제 연속 프레임에서 한 번의 뚜렷한 변화와 "
                "안정된 전후 상태를 확인했습니다. 사람·의상 겹침이나 늦게 기록된 박스 변화의 "
                "원래 근거를 보존한 검수 후보입니다."
            )
        onset = candidate.get("onset_refinement", {})
        if onset.get("state") == "localized":
            reasons.append(
                f"추적 기록은 {onset['original']['start_sec']:.2f}초까지 남았지만, "
                f"실제 영상의 급변은 {onset['before_sec']:.2f}–{onset['after_sec']:.2f}초에서 "
                "확인했습니다. 종료 전 구간을 다시 비교하여 지적 시각을 앞당겼습니다. "
                "급변 전후 외형과 배경이 안정적인지 확인한 후보이며 결함 확정은 아닙니다."
            )
        refinement = candidate.get("termination_refinement", {})
        if refinement.get("state") == "reclassified":
            reasons.append(
                (
                    "처음에는 추적 기록이 끊겨 소실 가능성으로 잡았습니다. "
                    if candidate.get("kind") == "termination"
                    else "늦게 기록된 박스 변화의 실제 발생 시각을 다시 확인했습니다. "
                )
                + "직후 두 프레임에서 비슷한 외형을 다시 찾아 위치·크기·비율 변화를 확인했습니다. "
                "이 설명은 외형 대응 근거이며 동일 객체를 확정한 것은 아닙니다. "
                "노란 영역은 변화 전 위치이고, 다시 찾은 외형은 "
                "추가 확대 이미지로 비교할 수 있습니다."
            )
        candidates.append(
            {
                "id": candidate["id"],
                "start": candidate["start_sec"],
                "end": candidate["end_sec"],
                "reasons": reasons,
                "bbox": finding.get("bbox"),
                "images": images,
            }
        )
    pair = samples.get(sample.get("pair_id"))
    if pair and pair["id"] == name:
        pair = None
    if pair:
        pair_note = "같은 대상이 변하지 않는 대조 영상입니다. 왼쪽과 같은 시각으로 비교하세요."
    elif original:
        pair_note = (
            "별도의 정상 정답 영상이 없는 LaSOT 원본입니다. 합성 영상을 정상 "
            "대조로 대신 붙이지 않았습니다."
        )
    elif sample.get("pair_id") == name:
        pair_note = "선택한 영상 자체가 변화 없는 정상 대조입니다."
    else:
        pair_note = "연결된 정상 대조 영상이 없습니다."
    expected = (
        "AI 결함 정답이 없는 원본입니다. 시스템이 지적한 부분의 유용성을 확인해 주세요."
        if original
        else EXPECTED.get(sample["kind"], "영상의 변화를 확인해 주세요.")
    )
    first_time = events[0]["start_sec"] if events else candidates[0]["start"] if candidates else 3.0
    return {
        "id": name,
        "filename": Path(sample["video"]).name,
        "video": sample["video"],
        "group": "원본" if original else "합성 결함" if events else "정상 대조",
        "kind": KINDS.get(sample["kind"], sample["kind"]),
        "result": result,
        "tone": tone,
        "explanation": explanation,
        "observation": observation,
        "expected": expected,
        "expected_time": events[0]["start_sec"] if events else None,
        "pair_video": pair["video"] if pair else None,
        "pair_filename": Path(pair["video"]).name if pair else None,
        "pair_note": pair_note,
        "candidates": candidates,
        "motion_evidence": motion_evidence,
        "switch_evidence": switch_evidence,
        "count": row["displayed_candidates"],
        "focus_time": first_time,
        "report": f"reports/{name}/report.html" if path.exists() else None,
    }


def write_review_index(root, plan, summary):
    samples = {s["id"]: s for s in plan["samples"]}
    results = {r["id"]: r for r in summary["results"]}
    cases = [
        present_case(root, sample, results[sample["id"]], samples) for sample in plan["samples"]
    ]
    human_path = root / "human_review.json"
    if human_path.exists():
        human = {r["sample_id"]: r for r in json.loads(human_path.read_text())["samples"]}
        for case in cases:
            label = human.get(case["id"])
            if label is None:
                continue
            if label["video_sha256"] != samples[case["id"]]["video_sha256"]:
                raise ValueError("Human review refers to different video")
            if label["human_judgment"] == "no_defect":
                case["expected"] = "사람 검수: " + label["comment_verbatim"]
                if case["count"]:
                    case["result"] = f"사람 확인 정상 · 오탐 {case['count']}건"
                    case["tone"] = "review"
                    case["explanation"] = (
                        "사람이 결함 없음을 확인한 영상에서 시스템이 후보를 냈습니다. "
                        "현재 기준으로 불필요한 지적이며, "
                        "아래 근거는 오탐 원인을 분석하기 위한 자료입니다."
                    )
                else:
                    case["result"] = "사람 확인 정상 · 지적 없음"
                    case["tone"] = "quiet"
                    case["explanation"] = (
                        "사람이 결함 없음을 확인한 영상입니다. 이번 실행에서는 후보를 "
                        "내지 않았습니다. 아래 관찰 한계는 별도로 확인해 주세요."
                    )
            else:
                case["explanation"] += " 이 영상의 결함 자체는 사람 검수로 확인되었습니다."
    # file://에서도 fetch 없이 작동한다. 인라인 JSON이 script 태그를 닫지 못하게 한다.
    data = json.dumps(cases, ensure_ascii=False).replace("<", "\\u003c").replace("&", "\\u0026")
    template = files(__package__).joinpath("object_review.html").read_text()
    document = template.replace("__CASE_DATA__", data)
    (root / "review.html").write_text(document)
