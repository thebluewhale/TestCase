"""늦은 박스 변화와 전체/부분 겹침 해제에 실제 급변 근거를 요구한다."""

import copy
import time

import av
import numpy as np
from PIL import Image

from review_anomaly_v3.candidates.objects import guards, shot_at
from review_anomaly_v3.observations.object_guard_review import verify_geometry
from review_anomaly_v3.observations.object_onset import inspect_onset


def refine_changes(path, events, times, data, cfg):
    scheduled, wanted = [], set()
    tracks = {t["track_id"]: t for t in data["tracks"]}
    for event in events:
        stamp = event["start_sec"] if event["kind"] == "termination" else event["end_sec"]
        parts = [
            r
            for r in data.get("whole_part_reviews", [])
            if r["track_id"] == event["track_id"] and abs(r["time_sec"] - stamp) < 1e-6
        ]
        reopened = event["status"] == "candidate" and bool(parts)
        delayed = (
            event["kind"] == "change"
            and event["status"] == "deferred"
            and set(event["guards"]) <= {"LOCAL_CONTENT_PRESERVED", "OVERLAP_OCCLUSION_POSSIBLE"}
            and bool(event["guards"])
        )
        if not reopened and not delayed:
            continue
        original = copy.deepcopy(event)
        context = {
            "state": "unavailable",
            "reason": "CHANGE_EVENT_OR_CONTEXT_BUDGET",
            "original": original,
            "part_reviews": parts,
        }
        event["change_refinement"] = context
        # 검증 실패시 전체/부분 추정만으로 해제했던 가림 대안을 복원한다.
        if reopened:
            event.update(
                status="deferred",
                guards=sorted(set(event["guards"] + ["OVERLAP_OCCLUSION_POSSIBLE"])),
            )
            event["related_tracks"] = sorted(
                set(event.get("related_tracks", []) + [p["related_track"] for p in parts])
            )
        start = original["start_sec"] - cfg.onset_lookback_sec
        end = original["end_sec"] + cfg.reference_sec
        if len(scheduled) >= cfg.change_max_events or start < times[0] or end > times[-1]:
            continue
        indices = np.flatnonzero((times >= start - 1e-6) & (times <= end + 1e-6)).tolist()
        if (
            not 8 <= len(indices) <= cfg.temporal_max_frames
            or len(wanted.union(indices)) > cfg.change_frame_budget
        ):
            continue
        if any(shot_at(float(times[i]), data["shots"]) != event["shot_id"] for i in indices):
            context["reason"] = "CHANGE_SHOT_BOUNDARY"
            continue
        scheduled.append((event, indices, reopened))
        wanted.update(indices)
    if not scheduled:
        return
    deadline = time.monotonic() + cfg.change_max_seconds
    frames = {}
    try:
        with av.open(str(path)) as container:
            for i, frame in enumerate(container.decode(video=0)):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if i in wanted:
                    gray = frame.to_image().convert("L")
                    scale = min(1.0, 640 / max(gray.size))
                    frames[i] = np.asarray(
                        gray.resize(
                            (round(gray.width * scale), round(gray.height * scale)),
                            Image.Resampling.BILINEAR,
                        )
                    )
                if i >= max(wanted):
                    break
        for event, indices, reopened in scheduled:
            context = event["change_refinement"]
            original = context["original"]
            images = [frames[i] for i in indices]
            thumbs = [
                np.asarray(Image.fromarray(f).resize((160, 90), Image.Resampling.BILINEAR))
                for f in images
            ]
            onset = inspect_onset(
                thumbs, times[indices], original["bbox_xywh"], (data["width"], data["height"]), cfg
            )
            context.update(state="unresolved", reason="CHANGE_NO_STABLE_ABRUPT_ONSET", onset=onset)
            if onset["state"] != "localized":
                continue
            before, after = onset["before_sec"], onset["after_sec"]
            track = tracks[event["track_id"]]
            prior = [o for o in track["observations"] if o["time_sec"] <= before]
            if not prior or before - prior[-1]["time_sec"] > cfg.reference_sec * 1.5:
                context["reason"] = "CHANGE_NO_PRIOR_OBSERVATION"
                continue
            normal, _ = guards(data, track, prior[-1], cfg)
            if normal:
                context.update(reason="CHANGE_PRIOR_GUARDED", prior_guards=normal)
                continue
            box = prior[-1]["bbox_xywh"]
            if reopened:
                check = inspect_onset(
                    thumbs, times[indices], box, (data["width"], data["height"]), cfg
                )
                if check["state"] != "localized" or check["before_sec"] != before:
                    context["reason"] = "CHANGE_PRIOR_REGION_DISAGREES"
                    continue
                context.update(
                    state="supported",
                    reason="PART_OVERLAP_AND_ABRUPT_ONSET",
                    frame_times_sec=times[indices].tolist(),
                )
                event.update(
                    status="candidate",
                    guards=original["guards"],
                    related_tracks=original.get("related_tracks", []),
                )
            else:
                if after > original["start_sec"]:
                    context["reason"] = "CHANGE_NOT_DELAYED"
                    continue
                check = verify_geometry(
                    images, times[indices], box, (data["width"], data["height"]), cfg, deadline
                )
                context["geometry"] = check
                if check["state"] != "supported" or check["onset"]["before_sec"] != before:
                    context["reason"] = "CHANGE_GEOMETRY_UNCONFIRMED"
                    continue
                context.update(
                    state="supported",
                    reason="CHANGE_DELAYED_GEOMETRY",
                    frame_times_sec=times[indices].tolist(),
                )
                event.update(
                    status="candidate",
                    guards=[],
                    related_tracks=[],
                    start_sec=before,
                    end_sec=after,
                    context_times=[before, after],
                    context_frame_times_sec=[before, after],
                    bbox_xywh=box.copy(),
                    codes=check["appearance"]["codes"],
                    termination_refinement=check["appearance"],
                    image_context=check["onset"]["image_context"],
                )
    except Exception as exc:
        for event, _, _ in scheduled:
            c = event["change_refinement"]
            if c["state"] == "unavailable":
                c.update(
                    reason="CHANGE_TIME_BUDGET"
                    if isinstance(exc, TimeoutError)
                    else "CHANGE_CHECK_FAILED",
                    error_type=type(exc).__name__,
                )
