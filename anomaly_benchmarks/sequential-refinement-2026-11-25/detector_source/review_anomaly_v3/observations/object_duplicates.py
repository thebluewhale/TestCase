"""전체/부분 또는 보조 경로의 동일 급변을 실제 픽셀 근거로 묶는다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import iou, shot_at, union
from review_anomaly_v3.observations.object_context import changed_support, pixel_bounds
from review_anomaly_v3.observations.object_onset import inspect_onset


def eligible_pair(primary, other, data, cfg):
    if (
        primary["status"] != "candidate"
        or other["status"] != "candidate"
        or primary["track_id"] == other["track_id"]
        or primary["shot_id"] != other["shot_id"]
    ):
        return None
    if abs(primary["start_sec"] - other["start_sec"]) > cfg.merge_gap_sec:
        return None
    a, b = primary["track_id"], other["track_id"]
    if a.startswith("seed-") or b.startswith("seed-"):
        # API의 명시적 기하 변화와 보조 종료만. 다른 종류 결함을 무조건 합치지 않는다.
        if (
            not a.startswith("seed-")
            and b.startswith("seed-")
            and primary["kind"] == "change"
            and other["codes"] == ["OBJECT_TRACK_END"]
            and set(primary["codes"])
            & {"OBJECT_AREA_JUMP", "OBJECT_ASPECT_JUMP", "OBJECT_POSITION_JUMP"}
        ):
            return "supplemental_geometry"
        return None
    if (
        set(primary["codes"]) != set(other["codes"])
        or iou(primary["bbox_xywh"], other["bbox_xywh"]) < cfg.part_min_iou
    ):
        return None
    if any(
        {r["track_id"], r["related_track"]} == {a, b}
        and abs(r["time_sec"] - primary["start_sec"]) <= cfg.onset_lookback_sec
        for r in data.get("whole_part_reviews", [])
    ):
        return "whole_part"
    return None


def shared_change(frames, times, primary, other, image_size, cfg):
    combined = union(primary["bbox_xywh"], other["bbox_xywh"])
    thumbs = [
        np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR)) for f in frames
    ]
    onset = inspect_onset(thumbs, times, combined, image_size, cfg)
    result = dict(state="unresolved", reason="DUPLICATE_NO_SHARED_ABRUPT_ONSET", onset=onset)
    if onset["state"] != "localized":
        return result
    before, after = onset["before_sec"], onset["after_sec"]
    # 두 후보의 시간 범위에서 확인된 단일 변화만 허용한다.
    for e in (primary, other):
        if before < e["start_sec"] - cfg.reference_sec or after > e["end_sec"] + cfg.reference_sec:
            result["reason"] = "DUPLICATE_TIME_DISAGREES"
            return result
    ia = int(np.argmin(abs(times - before)))
    ib = ia + 1
    # 각 영역에서도 동일한 급변을 요구한다. 배경 조건은 결합 영역에서 확인한다.
    for e in (primary, other):
        left, top, right, bottom = pixel_bounds(e["bbox_xywh"], image_size, frames[0].shape)
        patches = np.asarray([f[top:bottom, left:right] for f in frames], dtype=float)
        if min(patches.shape[1:]) < 12:
            result["reason"] = "DUPLICATE_REGION_TOO_SMALL"
            return result
        steps = np.abs(np.diff(patches, axis=0)).mean(axis=(1, 2))
        if (
            int(steps.argmax()) != ia
            or steps[ia] / max(steps.sum(), 1e-6) < cfg.onset_min_peak_share
            or steps[ia] < cfg.patch_changed_mae
        ):
            result["reason"] = "DUPLICATE_REGION_CHANGE_DISAGREES"
            return result
    support = changed_support(
        frames[ia], frames[ib], other["bbox_xywh"], primary["bbox_xywh"], image_size, cfg
    )
    result["support"] = support
    if not support["supported"]:
        result["reason"] = "DUPLICATE_CHANGED_PIXELS_OUTSIDE"
        return result
    result.update(state="supported", reason="SAME_LOCALIZED_CHANGE", frame_times_sec=times.tolist())
    return result


def merge_shared_changes(path, events, times, data, cfg):
    ordered = sorted(
        events,
        key=lambda e: (e["track_id"].startswith("seed-"), -e["bbox_xywh"][2] * e["bbox_xywh"][3]),
    )
    pairs, wanted = [], set()
    for n, primary in enumerate(ordered):
        for other in ordered[n + 1 :]:
            method = eligible_pair(primary, other, data, cfg)
            if method is None:
                continue
            check = dict(
                state="unavailable",
                reason="DUPLICATE_CONTEXT_OR_BUDGET",
                other_id=other["id"],
                method=method,
            )
            primary.setdefault("duplicate_checks", []).append(check)
            if len(pairs) >= cfg.duplicate_max_pairs:
                continue
            start = min(primary["start_sec"], other["start_sec"]) - 0.2
            end = max(primary["end_sec"], other["end_sec"]) + 0.2
            ids = np.flatnonzero((times >= start - 1e-6) & (times <= end + 1e-6)).tolist()
            if (
                not 8 <= len(ids) <= cfg.temporal_max_frames
                or len(wanted.union(ids)) > cfg.duplicate_frame_budget
                or (
                    any(shot_at(float(times[i]), data["shots"]) != primary["shot_id"] for i in ids)
                    and not (
                        method == "whole_part"
                        and all(
                            e.get("guard_refinement", {}).get("state") == "supported"
                            for e in (primary, other)
                        )
                    )
                )
            ):
                continue
            pairs.append((primary, other, ids, check))
            wanted.update(ids)
    if not pairs:
        return
    deadline = time.monotonic() + cfg.duplicate_max_seconds
    frames = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if i in wanted:
                    im = frame.to_image().convert("L")
                    scale = min(1.0, 640 / max(im.size))
                    frames[i] = np.asarray(
                        im.resize(
                            (round(im.width * scale), round(im.height * scale)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for primary, other, ids, check in pairs:
            if time.monotonic() >= deadline:
                raise TimeoutError
            if primary["status"] != "candidate" or other["status"] != "candidate":
                check.update(state="skipped", reason="DUPLICATE_ALREADY_MERGED")
                continue
            proof = shared_change(
                [frames[i] for i in ids],
                times[ids],
                primary,
                other,
                (data["width"], data["height"]),
                cfg,
            )
            check.update(proof)
            if proof["state"] != "supported":
                continue
            original = copy.deepcopy(other)
            primary.setdefault("corroborating_tracks", []).append(other["track_id"])
            primary.setdefault("corroborating_regions", []).append(
                dict(
                    track_id=other["track_id"],
                    bbox_xywh=other["bbox_xywh"].copy(),
                    support=proof["support"],
                    original=original,
                    method=check["method"],
                )
            )
            primary["raw_ids"] = sorted(set(primary["raw_ids"] + other["raw_ids"]))
            primary.setdefault("duplicate_frame_times_sec", []).extend(proof["frame_times_sec"])
            other.update(
                status="corroborating",
                merged_into=primary["id"],
                duplicate_refinement=dict(original=original, proof=proof),
            )
    except Exception as exc:
        for _, _, _, check in pairs:
            if check["state"] == "unavailable":
                check.update(
                    reason="DUPLICATE_TIME_BUDGET"
                    if isinstance(exc, TimeoutError)
                    else "DUPLICATE_CHECK_FAILED",
                    error_type=type(exc).__name__,
                )
