"""Unconfirmed box-change and track-end candidates; no inference from GT labels."""

import math
from bisect import bisect_left

import numpy as np

from review_anomaly_v3.candidates.whole_part import whole_part_support


def iou(a, b):
    a, b = np.asarray(a), np.asarray(b)
    extent = np.maximum(0, np.minimum(a[:2] + a[2:], b[:2] + b[2:]) - np.maximum(a[:2], b[:2]))
    intersection = float(np.prod(extent))
    return intersection / (a[2] * a[3] + b[2] * b[3] - intersection)


def shot_at(time, shots):
    return next((i for i, (start, end) in enumerate(shots) if start <= time < end), None)


def union(a, b):
    left, top = min(a[0], b[0]), min(a[1], b[1])
    return [left, top, max(a[0] + a[2], b[0] + b[2]) - left, max(a[1] + a[3], b[1] + b[3]) - top]


def guards(data, track, observation, cfg):
    time, box = observation["time_sec"], observation["bbox_xywh"]
    w, h = data["width"], data["height"]
    reasons, related = [], []
    if (
        min(box[0] / w, box[1] / h, 1 - (box[0] + box[2]) / w, 1 - (box[1] + box[3]) / h)
        <= cfg.border_fraction
    ):
        reasons.append("BORDER_EXIT_POSSIBLE")
    for other in data["tracks"]:
        if other["track_id"] == track["track_id"] or other["confidence"] < cfg.min_confidence:
            continue
        frames = other["observations"]
        slot = bisect_left(other["times_sec"], time)
        neighbors = frames[max(0, slot - 1) : slot + 1]
        near = min(neighbors, key=lambda o: abs(o["time_sec"] - time)) if neighbors else None
        if near and abs(near["time_sec"] - time) <= cfg.reference_sec * 1.5:
            b = near["bbox_xywh"]
            intersection = max(0, min(box[0] + box[2], b[0] + b[2]) - max(box[0], b[0])) * max(
                0, min(box[1] + box[3], b[1] + b[3]) - max(box[1], b[1])
            )
            if (
                intersection / (box[2] * box[3]) >= cfg.overlap_cover
                and whole_part_support(data, track, other, time, cfg) is None
            ):
                reasons.append("OVERLAP_OCCLUSION_POSSIBLE")
                related.append(other["track_id"])
        if frames and track["description"] and track["description"] == other["description"]:
            first = frames[0]
            delta = first["time_sec"] - time
            if (
                0 <= delta <= cfg.successor_window_sec
                and shot_at(time, data["shots"]) == shot_at(first["time_sec"], data["shots"])
                and iou(box, first["bbox_xywh"]) >= cfg.successor_iou
            ):
                reasons.append("POSSIBLE_TRACK_SUCCESSOR")
                related.append(other["track_id"])
    return sorted(set(reasons)), sorted(set(related))


def propose_objects(data, cfg):
    events, diagnostics = [], []
    reasons = list(data["incomplete_reasons"])
    for track in data["tracks"]:
        track["times_sec"] = [o["time_sec"] for o in track["observations"]]
    for track in data["tracks"]:
        if len(events) >= cfg.max_events:
            reasons.append("OBJECT_EVENT_LIMIT")
            break
        frames = track["observations"]
        tid = track["track_id"]
        if len(frames) < cfg.min_track_samples or track["confidence"] < cfg.min_confidence:
            diagnostics.append({"track_id": tid, "state": "insufficient_track"})
            continue
        previous_iou, previous_dt = None, None
        for left, right in zip(frames, frames[1:], strict=False):
            if len(events) >= cfg.max_events:
                reasons.append("OBJECT_EVENT_LIMIT")
                break
            a, b = left["bbox_xywh"], right["bbox_xywh"]
            start, end = left["time_sec"], right["time_sec"]
            dt = end - start
            shot = shot_at(start, data["shots"])
            if shot is None or shot != shot_at(end, data["shots"]):
                diagnostics.append(
                    {
                        "track_id": tid,
                        "state": "shot_boundary_or_unknown",
                        "start_sec": start,
                        "end_sec": end,
                    }
                )
                previous_iou = None
                continue
            if not cfg.min_pair_sec <= dt <= cfg.max_pair_sec:
                diagnostics.append(
                    {
                        "track_id": tid,
                        "state": "observation_gap_then_resumed",
                        "start_sec": start,
                        "end_sec": end,
                    }
                )
                previous_iou = None
                continue
            area = abs((b[2] * b[3]) / (a[2] * a[3]) - 1)
            aspect = abs((b[2] / b[3]) / (a[2] / a[3]) - 1)
            speed = (
                math.hypot(b[0] + b[2] / 2 - a[0] - a[2] / 2, b[1] + b[3] / 2 - a[1] - a[3] / 2)
                / math.hypot(a[2], a[3])
                / dt
            )
            overlap = iou(a, b)
            drop = (
                max(0, previous_iou - overlap)
                if previous_iou is not None and 0.5 <= dt / previous_dt <= 2
                else 0.0
            )
            factor = max(0.5, dt / cfg.reference_sec)
            codes = []
            for condition, code in (
                (area + 1e-9 >= cfg.area_change * factor, "OBJECT_AREA_JUMP"),
                (aspect + 1e-9 >= cfg.aspect_change * factor, "OBJECT_ASPECT_JUMP"),
                (speed >= cfg.center_speed_diagonals, "OBJECT_POSITION_JUMP"),
                (drop + 1e-9 >= cfg.iou_drop * factor, "OBJECT_IOU_DROP"),
            ):
                if condition:
                    codes.append(code)
            previous_iou, previous_dt = overlap, dt
            if codes:
                normal, related = guards(data, track, right, cfg)
                if (shot > 0 and start - data["shots"][shot][0] <= cfg.cut_guard_sec) or (
                    shot < len(data["shots"]) - 1
                    and data["shots"][shot][1] - end <= cfg.cut_guard_sec
                ):
                    normal.append("SHOT_EDGE")
                events.append(
                    {
                        "track_id": tid,
                        "kind": "change",
                        "shot_id": shot,
                        "codes": codes,
                        "start_sec": start,
                        "end_sec": end,
                        "bbox_xywh": union(a, b),
                        "context_times": [start, end],
                        "guards": normal,
                        "related_tracks": related,
                        "metrics": {
                            "delta_sec": dt,
                            "area_change": area,
                            "aspect_change": aspect,
                            "center_speed_diagonals": speed,
                            "iou": overlap,
                            "iou_drop": drop,
                        },
                    }
                )
        if len(events) >= cfg.max_events:
            reasons.append("OBJECT_EVENT_LIMIT")
            break
        last = frames[-1]
        time = last["time_sec"]
        shot = shot_at(time, data["shots"])
        normal, related = guards(data, track, last, cfg)
        if data["duration_sec"] - time <= cfg.end_guard_sec:
            normal.append("VIDEO_END")
        elif shot is None:
            normal.append("SHOT_UNKNOWN")
        elif data["shots"][shot][1] - time <= cfg.cut_guard_sec:
            normal.append("SHOT_EDGE")
        end = min(data["duration_sec"] - 1e-6, time + cfg.context_sec)
        if end > time:
            events.append(
                {
                    "track_id": tid,
                    "kind": "termination",
                    "shot_id": shot,
                    "codes": ["OBJECT_TRACK_END"],
                    "start_sec": time,
                    "end_sec": end,
                    "bbox_xywh": last["bbox_xywh"],
                    "context_times": [time, end],
                    "guards": normal,
                    "related_tracks": related,
                    "metrics": {
                        "track_samples": len(frames),
                        "track_confidence": track["confidence"],
                    },
                }
            )
    events.sort(key=lambda e: (e["start_sec"], e["track_id"]))
    if len(events) > cfg.max_events:
        reasons.append("OBJECT_EVENT_LIMIT")
        events = events[: cfg.max_events]
    for index, event in enumerate(events):
        event.update(
            id=f"object-raw-{index:04d}", status="deferred" if event["guards"] else "needs_context"
        )
    return {
        "version": "object-candidates-v1",
        "raw_events": events,
        "diagnostics": diagnostics,
        "incomplete_reasons": sorted(set(reasons)),
    }


def merge_candidates(events, cfg):
    merged = []
    for event in sorted(
        (e for e in events if e["status"] == "candidate"),
        key=lambda e: (e["track_id"], e["start_sec"]),
    ):
        prior = merged[-1] if merged else None
        if (
            prior
            and prior["track_id"] == event["track_id"]
            and prior["kind"] == event["kind"]
            and prior["shot_id"] == event["shot_id"]
            and event["start_sec"] - prior["end_sec"] <= cfg.merge_gap_sec
        ):
            prior["end_sec"] = max(prior["end_sec"], event["end_sec"])
            prior["bbox_xywh"] = union(prior["bbox_xywh"], event["bbox_xywh"])
            prior["codes"] = sorted(set(prior["codes"] + event["codes"]))
            prior["raw_ids"].append(event["id"])
        else:
            merged.append({**event, "raw_ids": [event["id"]]})
    for i, event in enumerate(merged):
        event["id"] = f"object-{i:03d}"
    return sorted(merged, key=lambda e: e["start_sec"])
