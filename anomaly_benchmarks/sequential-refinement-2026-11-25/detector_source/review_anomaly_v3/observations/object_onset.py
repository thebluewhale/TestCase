"""추적 종료가 지연된 경우 제한된 과거 구간의 실제 국소 급변을 확인한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import guards, shot_at
from review_anomaly_v3.observations.object_context import inspect_context, pixel_bounds


def inspect_onset(frames, times, box, image_size, cfg):
    """안정된 두 외형 사이의 단일 급변만 반환한다. 정상/동일 객체 확정이 아니다."""
    if not 8 <= len(frames) <= cfg.temporal_max_frames or len(frames) != len(times):
        return {"state": "unavailable", "reason": "ONSET_SAMPLE_COUNT"}
    times = np.asarray(times)
    gaps = np.diff(times)
    if gaps.min() <= 0 or gaps.max() > cfg.temporal_max_gap_sec:
        return {"state": "unavailable", "reason": "ONSET_SAMPLE_GAP"}
    left, top, right, bottom = pixel_bounds(box, image_size, frames[0].shape)
    if min(right - left, bottom - top) < 16:
        return {"state": "unavailable", "reason": "ONSET_REGION_TOO_SMALL"}
    patches = np.asarray([f[top:bottom, left:right] for f in frames], dtype=np.float32)
    steps = np.abs(np.diff(patches, axis=0)).mean(axis=(1, 2))
    peak = int(steps.argmax())
    share = float(steps[peak] / max(float(steps.sum()), 1e-6))
    result = {
        "state": "unresolved",
        "reason": "ONSET_NO_STABLE_ABRUPT_CHANGE",
        "times_sec": times.tolist(),
        "step_mae": steps.tolist(),
        "peak_share": share,
    }
    if (
        times[peak] - times[0] < cfg.reference_sec - 1e-6
        or times[-1] - times[peak + 1] < cfg.reference_sec - 1e-6
    ):
        result["reason"] = "ONSET_STABLE_CONTEXT_TOO_SHORT"
        return result
    before, after = patches[peak], patches[peak + 1]
    stable = max(
        float(np.abs(patches[: peak + 1] - before).mean(axis=(1, 2)).max()),
        float(np.abs(patches[peak + 1 :] - after).mean(axis=(1, 2)).max()),
    )
    result["stable_mae"] = stable
    if (
        share < cfg.onset_min_peak_share
        or float(steps[peak]) < cfg.patch_changed_mae
        or stable > cfg.patch_preserved_mae
        or float(before.std()) < cfg.min_context_std
    ):
        return result
    context = inspect_context(frames[peak], frames[peak + 1], box, image_size, cfg)
    result["image_context"] = context
    if (
        context["state"] != "measured"
        or not context["background_stable"]
        or context["camera_motion_possible"]
    ):
        result["reason"] = "ONSET_BACKGROUND_UNRESOLVED"
        return result
    result.update(
        state="localized",
        reason="ONSET_STABLE_ABRUPT_CHANGE",
        before_sec=float(times[peak]),
        after_sec=float(times[peak + 1]),
    )
    return result


def refine_delayed_terminations(path, events, times, data, cfg):
    """내용 유지로만 보류된 종료를 재검토. 다른 보류/기존 후보는 변경하지 않는다."""
    tracks = {t["track_id"]: t for t in data["tracks"]}
    scheduled, wanted = [], set()
    for event in events:
        if (
            event["kind"] != "termination"
            or event["status"] != "deferred"
            or event["guards"] != ["LOCAL_CONTENT_PRESERVED"]
        ):
            continue
        reason = "ONSET_EVENT_OR_FRAME_BUDGET"
        if len(scheduled) < cfg.onset_max_events:
            start = event["start_sec"] - cfg.onset_lookback_sec
            end = event["context_times"][-1]
            reason = "ONSET_SHOT_OR_VIDEO_BOUNDARY"
            if (
                start >= times[0]
                and end <= times[-1]
                and all(shot_at(t, data["shots"]) == event["shot_id"] for t in (start, end))
            ):
                indices = np.flatnonzero((times >= start - 1e-6) & (times <= end + 1e-6)).tolist()
                reason = "ONSET_FRAME_BUDGET_OR_SAMPLE_COUNT"
                if (
                    8 <= len(indices) <= cfg.temporal_max_frames
                    and len(wanted.union(indices)) <= cfg.onset_frame_budget
                    and all(
                        shot_at(float(times[i]), data["shots"]) == event["shot_id"] for i in indices
                    )
                ):
                    scheduled.append((event, indices))
                    wanted.update(indices)
                    continue
        event["onset_refinement"] = {"state": "unavailable", "reason": reason}
    if not scheduled:
        return
    frames = {}
    deadline = time.monotonic() + cfg.onset_max_seconds
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if i in wanted:
                    frames[i] = np.asarray(
                        frame.to_image().convert("L").resize((160, 90), Image.Resampling.BILINEAR)
                    )
                if i >= max(wanted):
                    break
        for event, indices in scheduled:
            if time.monotonic() >= deadline:
                raise TimeoutError
            result = inspect_onset(
                [frames[i] for i in indices],
                times[indices],
                event["bbox_xywh"],
                (data["width"], data["height"]),
                cfg,
            )
            event["onset_refinement"] = result
            if result["state"] != "localized":
                continue
            before, after = result["before_sec"], result["after_sec"]
            track = tracks[event["track_id"]]
            observations = [o for o in track["observations"] if o["time_sec"] <= before]
            observation = observations[-1] if observations else None
            if (
                after > event["start_sec"]
                or observation is None
                or before - observation["time_sec"] > cfg.reference_sec * 1.5
            ):
                result.update(state="unresolved", reason="ONSET_NO_PRIOR_OBSERVATION")
                continue
            normal, _ = guards(data, track, observation, cfg)
            if normal:
                result.update(state="unresolved", reason="ONSET_PRIOR_GUARDED", prior_guards=normal)
                continue
            # 원래 API 박스/시각을 보존하고, 보정된 시각에도 같은 판정을 요구한다.
            check = inspect_onset(
                [frames[i] for i in indices],
                times[indices],
                observation["bbox_xywh"],
                (data["width"], data["height"]),
                cfg,
            )
            if check["state"] != "localized" or check["before_sec"] != before:
                result.update(state="unresolved", reason="ONSET_PRIOR_REGION_DISAGREES")
                continue
            original = {
                k: copy.deepcopy(event[k])
                for k in (
                    "start_sec",
                    "end_sec",
                    "context_times",
                    "context_frame_times_sec",
                    "bbox_xywh",
                    "status",
                    "guards",
                    "image_context",
                )
            }
            result.update(
                state="localized", original=original, image_context=check["image_context"]
            )
            event.update(
                start_sec=before,
                end_sec=after,
                context_times=[before, after],
                context_frame_times_sec=[before, after],
                bbox_xywh=observation["bbox_xywh"].copy(),
                status="candidate",
                guards=[],
                image_context=check["image_context"],
            )
    except Exception as exc:
        for event, _ in scheduled:
            if "onset_refinement" not in event or (
                event["onset_refinement"].get("state") == "localized"
                and "original" not in event["onset_refinement"]
            ):
                event["onset_refinement"] = {
                    "state": "unavailable",
                    "reason": "ONSET_TIME_BUDGET"
                    if isinstance(exc, TimeoutError)
                    else "ONSET_FAILED",
                    "error_type": type(exc).__name__,
                }
