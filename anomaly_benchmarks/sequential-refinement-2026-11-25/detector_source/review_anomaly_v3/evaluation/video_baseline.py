"""Bounded LaSOT video baseline; conversion is distinct from inference and scoring."""

import json
import math
import shutil
import subprocess
from pathlib import Path

import av
import numpy as np

from review_anomaly_v3.evaluation.lasot import (
    ANNOTATIONS,
    load_inputs,
    load_labels,
    register_dataset,
)
from review_anomaly_v3.evaluation.tracking import box_iou
from review_anomaly_v3.io import contained_path, sha256_file, write_json

PLAN = (
    ("book-3", 1, "visible"),
    ("bottle-12", 100, "occlusion"),
    ("bottle-1", 1887, "out_of_view"),
)
FPS = 30
FRAME_COUNT = 300


def prepare_baseline(source: Path, output: Path) -> dict:
    source_inputs = source / "prepared/inputs.json"
    inputs = json.loads(source_inputs.read_text())
    original = json.loads((source / "prepared/evaluation/manifest.json").read_text())
    if sha256_file(source_inputs) != original["inputs_sha256"]:
        raise ValueError("Source input manifest changed")
    by_name = {s["sequence_id"]: s for s in inputs["sequences"]}
    by_label = {s["sequence_id"]: s for s in original["sequences"]}
    output.mkdir(parents=True, exist_ok=False)
    dataset = output / "dataset"
    clips, records = [], []
    for name, start, kind in PLAN:
        item = by_name[name]
        relative = str(Path(item["image_directory"]).parent)
        data = load_inputs(source, relative, name)
        if data.frames_sha256 != item["frames_sha256"]:
            raise ValueError("Source frames changed")
        for filename, expected in by_label[name]["annotations_sha256"].items():
            if sha256_file(contained_path(source, f"{relative}/{filename}")) != expected:
                raise ValueError("Source labels changed")
        labels = load_labels(source, relative, len(data.frames))
        end = start + FRAME_COUNT - 1
        if end > len(data.frames):
            raise ValueError("Clip exceeds source")
        destination = dataset / "sequences" / name
        (destination / "img").mkdir(parents=True)
        for index, frame in enumerate(data.frames[start - 1 : end], 1):
            shutil.copyfile(frame, destination / f"img/{index:08d}.jpg")
        video = output / "videos" / f"{name}.mp4"
        video.parent.mkdir(exist_ok=True)
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-n",
            "-framerate",
            str(FPS),
            "-start_number",
            "1",
            "-i",
            str(destination / "img/%08d.jpg"),
            "-frames:v",
            str(FRAME_COUNT),
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(video),
        ]
        subprocess.run(command, check=True, capture_output=True, timeout=120)
        mapping = []
        with av.open(str(video)) as container:
            for index, frame in enumerate(container.decode(video=0), 1):
                timestamp = float(frame.pts * frame.time_base)
                if abs(timestamp - (index - 1) / FPS) > 1e-6:
                    raise ValueError("Unexpected encoded PTS")
                mapping.append(
                    {
                        "frame_index": index,
                        "source_frame_index": start + index - 1,
                        "pts_sec": timestamp,
                    }
                )
                encoded_width, encoded_height = frame.width, frame.height
        if len(mapping) != FRAME_COUNT:
            raise ValueError("Encoded frame count mismatch")
        write_json(output / "maps" / f"{name}.json", mapping)
        # Ground truth is only written into the local evaluation dataset, never the API input.
        np.savetxt(destination / "groundtruth.txt", labels.boxes[start - 1 : end], delimiter=",")
        for filename, flags in (
            ("full_occlusion.txt", labels.full_occlusion),
            ("out_of_view.txt", labels.out_of_view),
        ):
            (destination / filename).write_text(
                ",".join(str(int(x)) for x in flags[start - 1 : end])
            )
        shutil.copyfile(contained_path(source, f"{relative}/nlp.txt"), destination / "nlp.txt")
        window = {
            "source_sequence": name,
            "start_frame": start,
            "end_frame": end,
            "assigned_fps": FPS,
            "native_fps": None,
        }
        records.append(
            {
                "id": name,
                "path": f"sequences/{name}",
                "frames": FRAME_COUNT,
                "lineage": f"lasot:{name}",
                "source_window": window,
                "annotations_sha256": {n: sha256_file(destination / n) for n in ANNOTATIONS},
            }
        )
        clips.append(
            {
                "sequence_id": name,
                "selection_kind": kind,
                **window,
                "video": video.relative_to(output).as_posix(),
                "video_sha256": sha256_file(video),
                "map_sha256": sha256_file(output / "maps" / f"{name}.json"),
                "frame_count": FRAME_COUNT,
                "width": data.width,
                "height": data.height,
                "encoded_width": encoded_width,
                "encoded_height": encoded_height,
                "duration_sec": FRAME_COUNT / FPS,
                "encode_command": command,
            }
        )
    write_json(
        dataset / "intake_manifest.json",
        {
            "status": "complete",
            "dataset": "Derived LaSOT development clips, not a new download",
            "selected_sequences": [r["id"] for r in records],
            "sequences": records,
            "parent_inputs_sha256": sha256_file(source_inputs),
            **original["source"],
        },
    )
    registered = register_dataset(dataset, output / "prepared", receipt_name="intake_manifest.json")
    plan = {
        "schema_version": "lasot-video-baseline-v1",
        "clips": clips,
        "parent_inputs_sha256": sha256_file(source_inputs),
        "inputs_sha256": registered["inputs_sha256"],
        "max_submissions": 3,
        "selection": "GT-selected development windows, not holdout",
        "association": "One GT match at local frame 1 with IoU >= 0.5; lock track ID thereafter",
        "features": ["SHOT_CHANGE_DETECTION", "OBJECT_TRACKING"],
        "model": "builtin/stable",
        "total_video_sec": sum(c["duration_sec"] for c in clips),
    }
    write_json(output / "plan.json", plan)
    return plan


def seconds(value: str) -> float:
    if not isinstance(value, str) or not value.endswith("s"):
        raise ValueError("Invalid time offset")
    result = float(value[:-1])
    if not math.isfinite(result) or result < 0:
        raise ValueError("Invalid time offset")
    return result


def normalize_response(raw: dict, clip: dict) -> dict:
    """Preserve API tracks without labels, interpolation or re-identification."""
    tracks, shots = [], []
    results = raw.get("annotationResults")
    if not isinstance(results, list) or not results:
        raise ValueError("Missing annotation results")
    for ai, result in enumerate(results):
        if result.get("error", {}).get("code", 0):
            raise ValueError(f"Annotation failed: {result['error']}")
        for shot in result.get("shotAnnotations", []):
            start = seconds(shot.get("startTimeOffset", "0s"))
            end = seconds(shot["endTimeOffset"])
            if not start <= end <= clip["duration_sec"] + 1 / clip["assigned_fps"]:
                raise ValueError("Invalid shot range")
            shots.append({"start_sec": start, "end_sec": end})
        for ti, track in enumerate(result.get("objectAnnotations", [])):
            observations, indices, previous = [], set(), -1.0
            for frame in track.get("frames", []):
                time = seconds(frame.get("timeOffset", "0s"))
                index = int(math.floor(time * clip["assigned_fps"] + 0.5)) + 1
                if time <= previous or index in indices or not 1 <= index <= clip["frame_count"]:
                    raise ValueError("Duplicate/out-of-order/out-of-range API observation")
                previous = time
                indices.add(index)
                box = frame["normalizedBoundingBox"]
                left, top, right, bottom = [
                    float(box.get(k, 0)) for k in ("left", "top", "right", "bottom")
                ]
                if not all(math.isfinite(v) for v in (left, top, right, bottom)):
                    raise ValueError("Invalid normalized API bbox")
                if right <= left or bottom <= top:
                    raise ValueError("Empty API bbox")
                width, height = clip["encoded_width"], clip["encoded_height"]
                observations.append(
                    {
                        "frame_index": index,
                        "time_sec": time,
                        "source_frame_index": clip["start_frame"] + index - 1,
                        "mapping_error_sec": time - (index - 1) / clip["assigned_fps"],
                        "outside_frame": any(v < 0 or v > 1 for v in (left, top, right, bottom)),
                        "bbox_xywh": [
                            left * width,
                            top * height,
                            (right - left) * width,
                            (bottom - top) * height,
                        ],
                    }
                )
            tracks.append(
                {
                    "track_id": f"annotation-{ai}-track-{ti}",
                    "entity_metadata": track.get("entity", {}),
                    "confidence": track.get("confidence"),
                    "version": track.get("version"),
                    "observations": observations,
                    "intervals_sec": [
                        b["time_sec"] - a["time_sec"]
                        for a, b in zip(observations, observations[1:], strict=False)
                    ],
                }
            )
    return {"tracks": tracks, "shots": shots, "target_association": "not_performed"}


def associate_once(
    normalized: dict, first_box: np.ndarray, anchor_visible: bool
) -> tuple[list, dict]:
    """Evaluation-only GT association at frame 1. API inference never receives this box."""
    candidates = []
    if anchor_visible:
        for track in normalized["tracks"]:
            for observation in track["observations"]:
                if observation["frame_index"] == 1:
                    candidates.append(
                        (box_iou(first_box, np.array(observation["bbox_xywh"])), track)
                    )
    candidates.sort(key=lambda pair: (-pair[0], pair[1]["track_id"]))
    winner = candidates[0] if candidates and candidates[0][0] >= 0.5 else None
    audit = {
        "protocol": "GT association once at frame 1; track locked, no re-selection",
        "anchor_visible": bool(anchor_visible),
        "threshold": 0.5,
        "best_anchor_iou": candidates[0][0] if candidates else None,
        "selected_track_id": winner[1]["track_id"] if winner else None,
        "matched": winner is not None,
    }
    if winner is None:
        return [], audit
    track = winner[1]
    return [
        {
            "frame_index": o["frame_index"],
            "track_id": track["track_id"],
            "bbox_xywh": o["bbox_xywh"],
        }
        for o in track["observations"]
    ], audit
