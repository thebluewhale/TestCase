"""Bounded native-pixel motion review, independent of dataset labels and controls."""

import time
from collections import Counter
from dataclasses import replace

import av
import numpy as np

from review_anomaly_v3.candidates.visual import propose, shot_ids
from review_anomaly_v3.candidates.visual_support import explain_peak
from review_anomaly_v3.observations.blur import BLUR_FIT_POLICY, blur_fit
from review_anomaly_v3.observations.motion import DEFAULT_CONFIG, soften, track_reference


def build_plan(z, source, visual):
    events, _, _ = propose(
        z["metrics"],
        z["times_sec"],
        z["boxes_px"],
        z["groups"],
        z["scene_thumbnails"],
        source.duration_sec,
        visual,
        capture_support=True,
    )
    # Preserve every legacy window and its exact reference choices, even if new
    # proposals change component association. Process these before added windows.
    base_visual = visual.model_copy(update={"weak_blur_enabled": False})
    base_plan = build_plan(z, source, base_visual)[1] if visual.weak_blur_enabled else []
    windows = {(w["sample"], w["region_index"]): w for w in base_plan}
    full = [0, 0, source.display_width, source.display_height]
    for event in events:
        if event["code"] != "VISUAL_DETAIL_DROP":
            continue
        for sample in event["support_history"]:
            if sample["box_px"] == full:
                continue
            peak = {**event, **sample, "peak_sample": sample["sample"]}
            explained = explain_peak(z, peak, visual)
            pending = [
                w
                for w in explained["windows"]
                if (sample["sample"], w["region_index"]) not in windows
            ]
            if not pending:
                continue
            legacy = (
                {
                    w["region_index"]: w
                    for w in explain_peak(
                        z,
                        peak,
                        base_visual,
                        verify_count=False,
                    )["windows"]
                }
                if visual.weak_blur_enabled
                else None
            )
            for w in pending:
                p, r = sample["sample"], w["region_index"]
                key = (p, r)
                if key in windows:
                    continue
                # Weak proposals use the two outermost supporting references per
                # side: nearby fixed-position texture may itself be the moving blur.
                # Legacy review keeps nearest references. Neither path retries failures.
                weak_only = legacy is not None and r not in legacy
                reference_window = legacy[r] if legacy is not None and not weak_only else w
                windows[key] = {
                    "sample": p,
                    "region_index": r,
                    "box_px": w["box_px"],
                    "before": sorted(
                        reference_window["before_support_samples"], reverse=not weak_only
                    )[:2],
                    "after": sorted(reference_window["after_support_samples"], reverse=weak_only)[
                        :2
                    ],
                    "weak_only": weak_only,
                }
    return events, list(windows.values())


def load_frames(path, source, z, requested, cfg, max_bytes):
    needed = len(requested) * source.display_width * source.display_height * 2
    if needed > max_bytes:
        raise MemoryError("MOTION_FRAME_BYTE_BUDGET")
    wanted = {int(z["frame_indices"][j]): j for j in requested}
    frames, soft = {}, {}
    if not wanted:
        return frames, soft
    with av.open(str(path)) as container:
        stream = container.streams[source.video_stream_index]
        for index, frame in enumerate(container.decode(stream)):
            if index not in wanted:
                continue
            j = wanted[index]
            if frame.pts is None or frame.time_base is None:
                raise ValueError("MOTION_PTS_MISSING")
            t = float(frame.pts * frame.time_base) - source.video_origin_sec
            if abs(t - z["times_sec"][j]) > 1e-7:
                raise ValueError("MOTION_PTS_MISMATCH")
            image = frame.to_image()
            if source.rotation_ccw_deg:
                image = image.rotate(source.rotation_ccw_deg, expand=True)
            if image.size != (source.display_width, source.display_height):
                raise ValueError("MOTION_SIZE_MISMATCH")
            frames[j] = np.asarray(image.convert("L"))
            soft[j] = soften(frames[j], cfg)
            if len(frames) == len(wanted):
                break
    if len(frames) != len(wanted):
        raise ValueError("MOTION_FRAMES_MISSING")
    return frames, soft


def analyze_motion(
    path,
    source,
    z,
    visual,
    cfg=DEFAULT_CONFIG,
    *,
    max_bytes=768 * 1024**2,
    max_windows=3000,
    max_seconds=300,
):
    started = time.perf_counter()
    original, plan = build_plan(z, source, visual)
    mask = np.zeros(z["metrics"].shape[:2], dtype=bool)
    admissions = np.zeros_like(mask)
    requested = {
        j
        for w in plan
        for r in w["before"] + w["after"]
        for j in range(min(w["sample"], r), max(w["sample"], r) + 1)
    }
    records, stop = [], None
    try:
        frames, soft = load_frames(path, source, z, requested, cfg, max_bytes)
    except MemoryError as exc:
        frames, soft, stop = {}, {}, str(exc)
    scenes, _ = shot_ids(z["scene_thumbnails"], z["times_sec"], visual)
    for w in plan:
        if stop is None and (
            len(records) >= max_windows or time.perf_counter() - started > max_seconds
        ):
            stop = "MOTION_COMPARISON_BUDGET"
        if stop:
            if w["weak_only"]:
                mask[w["sample"], w["region_index"]] = True
            records.append({**w, "status": "unresolved", "reason": stop, "references": []})
            continue
        p = w["sample"]
        references = []
        for side in ("before", "after"):
            for ref in w[side]:
                result = track_reference(
                    frames,
                    soft,
                    z["times_sec"],
                    scenes,
                    p,
                    ref,
                    w["box_px"],
                    replace(
                        cfg,
                        margin_px=BLUR_FIT_POLICY["context_margin_px"],
                        exclusion_margin_px=BLUR_FIT_POLICY["context_exclusion_margin_px"],
                    )
                    if w["weak_only"]
                    else cfg,
                )
                if w["weak_only"] and result["status"] == "change_remains":
                    x0, y0, x1, y1 = w["box_px"]
                    u0, v0, u1, v1 = result["reference_box_px"]
                    result["blur_fit"] = blur_fit(
                        frames[p][y0:y1, x0:x1], frames[ref][v0:v1, u0:u1]
                    )
                references.append({"side": side, "reference_sample": ref, **result})
        preserved = len(references) == 4 and all(
            r["status"] == "detail_preserved" for r in references
        )
        admitted = len(references) == 4 and all(
            r.get("blur_fit", {}).get("supported", False) for r in references
        )
        withheld = w["weak_only"] and not admitted
        admissions[p, w["region_index"]] = w["weak_only"] and admitted
        mask[p, w["region_index"]] = preserved or withheld
        records.append(
            {
                **w,
                "status": "weak_withheld" if withheld else "explained" if preserved else "retained",
                "reason": "WEAK_BLUR_NOT_CONFIRMED"
                if withheld
                else "FOUR_NATIVE_BLUR_FITS"
                if w["weak_only"]
                else "FOUR_NATIVE_CORRESPONDENCES"
                if preserved
                else "INSUFFICIENT_PRESERVATION_EVIDENCE",
                "references": references,
            }
        )
    filtered, _, _ = propose(
        z["metrics"],
        z["times_sec"],
        z["boxes_px"],
        z["groups"],
        z["scene_thumbnails"],
        source.duration_sec,
        visual.model_copy(update={"weak_blur_enabled": False}),
        detail_exclusions=mask,
        detail_admissions=admissions,
    )
    return {
        "original_events": original,
        "blur_fit_policy": BLUR_FIT_POLICY if visual.weak_blur_enabled else None,
        "weak_admissions": np.argwhere(admissions).tolist(),
        "experimental_events": filtered,
        "window_counts": dict(Counter(w["status"] for w in records)),
        "reference_status_counts": dict(
            Counter(r["status"] for w in records for r in w["references"])
        ),
        "reference_reason_counts": dict(
            Counter(r["reason"] for w in records for r in w["references"])
        ),
        "planned_windows": len(plan),
        "excluded_windows": int(mask.sum()),
        "preserved_windows": sum(w["status"] == "explained" for w in records),
        "weak_withheld_windows": sum(w["weak_only"] and w["status"] != "retained" for w in records),
        "weak_admitted_windows": sum(w["weak_only"] and w["status"] == "retained" for w in records),
        "planned_frames": len(requested),
        "frame_array_bytes": sum(f.nbytes for f in frames.values()) * 2,
        "stop_reason": stop,
        "elapsed_sec": time.perf_counter() - started,
        "windows": records,
    }, mask
