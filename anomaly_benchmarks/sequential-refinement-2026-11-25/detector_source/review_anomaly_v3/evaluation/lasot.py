"""LaSOT development intake. Ground truth stays in the evaluation layer."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from review_anomaly_v3.io import contained_path, sha256_file, write_json

ANNOTATIONS = ("groundtruth.txt", "full_occlusion.txt", "out_of_view.txt", "nlp.txt")


@dataclass(frozen=True)
class SequenceInput:
    """Image-only input; no target box, visibility labels or text description."""

    sequence_id: str
    frames: tuple[Path, ...]
    width: int
    height: int
    frames_sha256: str


@dataclass(frozen=True)
class SequenceLabels:
    boxes: np.ndarray
    full_occlusion: np.ndarray
    out_of_view: np.ndarray

    @property
    def visible(self) -> np.ndarray:
        return ~(self.full_occlusion | self.out_of_view)


def load_inputs(root: Path, relative: str, sequence_id: str) -> SequenceInput:
    if not re.fullmatch(r"[a-zA-Z0-9_]+-[0-9]+", sequence_id):
        raise ValueError("Invalid sequence ID")
    directory = contained_path(root, relative)
    images = contained_path(root, f"{relative}/img")
    frames = tuple(sorted(images.glob("*.jpg")))
    if not frames or any(p.name != f"{i:08d}.jpg" for i, p in enumerate(frames, 1)):
        raise ValueError(f"Missing/non-contiguous frames: {sequence_id}")
    fingerprint = hashlib.sha256()
    size = None
    for frame in frames:
        contained_path(directory, f"img/{frame.name}")
        with Image.open(frame) as image:
            if image.format != "JPEG" or (size is not None and image.size != size):
                raise ValueError(f"Unexpected image format/dimensions: {frame}")
            size = image.size
        fingerprint.update(f"{frame.name}:{sha256_file(frame)}\n".encode())
    assert size is not None
    return SequenceInput(sequence_id, frames, *size, fingerprint.hexdigest())


def load_labels(root: Path, relative: str, frame_count: int) -> SequenceLabels:
    paths = {name: contained_path(root, f"{relative}/{name}") for name in ANNOTATIONS}
    boxes = np.loadtxt(paths["groundtruth.txt"], delimiter=",", ndmin=2)
    flags = []
    for name in ("full_occlusion.txt", "out_of_view.txt"):
        tokens = re.split(r"[,\s]+", paths[name].read_text().strip())
        if len(tokens) != frame_count or any(t not in {"0", "1"} for t in tokens):
            raise ValueError(f"Invalid visibility labels: {name}")
        flags.append(np.array([t == "1" for t in tokens], dtype=bool))
    if boxes.shape != (frame_count, 4) or not np.isfinite(boxes).all():
        raise ValueError("Invalid bbox shape/values")
    visible = ~(flags[0] | flags[1])
    if (boxes[:, 2:] < 0).any() or (boxes[visible, 2:] <= 0).any():
        raise ValueError("Invalid bbox size (visible frames require positive area)")
    if not paths["nlp.txt"].read_text().strip():
        raise ValueError("Missing target description")
    return SequenceLabels(boxes, *flags)


def spans(mask: np.ndarray) -> list[dict]:
    """One-based, inclusive frame spans. No invented FPS/timestamps."""
    result = []
    start = None
    for i, value in enumerate([*mask, False], 1):
        if value and start is None:
            start = i
        if not value and start is not None:
            result.append({"start_frame": start, "end_frame": i - 1})
            start = None
    return result


def register_dataset(
    root: Path, output: Path, *, receipt_name: str = "download_manifest.json"
) -> dict:
    receipt_path = contained_path(root, receipt_name)
    receipt = json.loads(receipt_path.read_text())
    records = receipt["sequences"]
    ids = [r["id"] for r in records]
    if (
        receipt["status"] != "complete"
        or not ids
        or len(ids) != len(set(ids))
        or set(ids) != set(receipt["selected_sequences"])
    ):
        raise ValueError("Incomplete/duplicate/mismatched downloaded sequence list")
    if output.exists():
        raise FileExistsError(output)
    inputs, entries, selections = [], [], []
    for record in records:
        relative, name = record["path"], record["id"]
        data = load_inputs(root, relative, name)
        count = len(data.frames)
        if count != record["frames"]:
            raise ValueError(f"Downloaded frame count changed: {name}")
        labels = load_labels(root, relative, count)
        hashes = {n: sha256_file(contained_path(root, f"{relative}/{n}")) for n in ANNOTATIONS}
        if hashes != record["annotations_sha256"]:
            raise ValueError(f"Downloaded annotations changed: {name}")
        inputs.append(
            {
                "sequence_id": name,
                "image_directory": f"{relative}/img",
                "frame_pattern": "%08d.jpg",
                "first_frame": 1,
                "frame_count": count,
                "width": data.width,
                "height": data.height,
                "frames_sha256": data.frames_sha256,
            }
        )
        groups = {
            "visible": labels.visible,
            "full_occlusion": labels.full_occlusion,
            "out_of_view": labels.out_of_view,
        }
        runs = {key: spans(mask) for key, mask in groups.items()}
        reappearances = [r["start_frame"] for r in runs["visible"] if r["start_frame"] > 1]
        entries.append(
            {
                "sequence_id": name,
                "path": relative,
                "lineage": record.get("lineage", f"lasot:{name}"),
                "source_window": record.get("source_window"),
                "split": "dev",
                "source_split": "test",
                "frame_count": count,
                "frames_sha256": data.frames_sha256,
                "annotations_sha256": hashes,
                "frame_counts": {key: int(mask.sum()) for key, mask in groups.items()},
                "spans": runs,
                "reappearance_frames": reappearances,
            }
        )
        for kind, candidates in runs.items():
            if candidates:
                # One bounded diagnostic window per type/sequence, not a scoring subset.
                run = max(candidates, key=lambda r: r["end_frame"] - r["start_frame"])
                start = max(1, run["start_frame"] - (0 if kind == "visible" else 30))
                selections.append(
                    {
                        "sequence_id": name,
                        "kind": kind,
                        "event_span": run,
                        "start_frame": start,
                        "end_frame": min(count, start + 299),
                    }
                )
        for frame in reappearances:
            selections.append(
                {
                    "sequence_id": name,
                    "kind": "reappearance",
                    "event_frame": frame,
                    "start_frame": max(1, frame - 30),
                    "end_frame": min(count, frame + 60),
                }
            )
    output.mkdir(parents=True, exist_ok=False)
    write_json(
        output / "inputs.json",
        {
            "schema_version": "lasot-inputs-v1",
            "native_fps": None,
            "frame_index": "one-based",
            "sequences": inputs,
        },
    )
    input_hash = sha256_file(output / "inputs.json")
    manifest = {
        "schema_version": "lasot-evaluation-v1",
        "purpose": "tracking development only",
        "quality_gate": "not_evaluated",
        "ai_defect_labels": False,
        "source_receipt": receipt_name,
        "download_manifest_sha256": sha256_file(receipt_path)
        if receipt_name == "download_manifest.json"
        else None,
        "intake_manifest_sha256": sha256_file(receipt_path),
        "source": {
            key: receipt.get(key)
            for key in (
                "official_homepage",
                "mirror",
                "mirror_revision",
                "official_split_source",
            )
        },
        "inputs_sha256": input_hash,
        "native_fps": None,
        "bbox_convention": "LaSOT source pixel xywh; no origin conversion or clipping",
        "sequences": entries,
    }
    write_json(output / "evaluation/manifest.json", manifest)
    write_json(
        output / "evaluation/windows.json",
        {
            "purpose": "GT-selected diagnostics only; full sequences remain scoring denominator",
            "frame_bounds": "one-based inclusive",
            "windows": selections,
        },
    )
    write_json(
        output / "predictions_template.json",
        {
            "schema_version": "lasot-predictions-v1",
            "inputs_sha256": input_hash,
            "run_id": "not-run",
            "tracker": "not-run",
            "sequences": [
                {"sequence_id": name, "status": "skipped", "reason": "not run", "observations": []}
                for name in ids
            ],
        },
    )
    return manifest
