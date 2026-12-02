"""Frame-aligned single-target tracking metrics, not AI anomaly detection scores."""

import json
import math
from pathlib import Path
from typing import Literal, Self

import numpy as np
from pydantic import Field, StrictInt, model_validator

from review_anomaly_v3.evaluation.lasot import load_inputs, load_labels, spans
from review_anomaly_v3.io import contained_path, sha256_file, write_json
from review_anomaly_v3.schemas.models import Model


class Observation(Model):
    frame_index: StrictInt = Field(ge=1)
    track_id: str = Field(min_length=1)
    bbox_xywh: tuple[float, float, float, float]

    @model_validator(mode="after")
    def positive_box(self) -> Self:
        if not all(math.isfinite(v) for v in self.bbox_xywh) or min(self.bbox_xywh[2:]) <= 0:
            raise ValueError("Predicted boxes require finite xywh and positive size")
        return self


class SequencePrediction(Model):
    sequence_id: str
    status: Literal["completed", "failed", "skipped"]
    reason: str | None = None
    observations: list[Observation]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        indices = [o.frame_index for o in self.observations]
        if indices != sorted(set(indices)):
            raise ValueError("Observations must be unique and ordered by frame")
        if self.status != "completed" and (self.observations or not self.reason):
            raise ValueError("Failed/skipped runs require a reason and no scored observations")
        return self


class Predictions(Model):
    schema_version: Literal["lasot-predictions-v1"]
    inputs_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_id: str = Field(min_length=1)
    tracker: str = Field(min_length=1)
    sequences: list[SequencePrediction]

    @model_validator(mode="after")
    def unique(self) -> Self:
        names = [s.sequence_id for s in self.sequences]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate predicted sequence")
        return self


def box_iou(first: np.ndarray, second: np.ndarray) -> float:
    extent = np.maximum(
        0,
        np.minimum(first[:2] + first[2:], second[:2] + second[2:])
        - np.maximum(first[:2], second[:2]),
    )
    intersection = float(np.prod(extent))
    return intersection / float(np.prod(first[2:]) + np.prod(second[2:]) - intersection)


def score_sequence(labels, prediction: SequencePrediction | None) -> dict:
    count = len(labels.boxes)
    status = prediction.status if prediction else "missing"
    observations = prediction.observations if prediction and status == "completed" else []
    if any(o.frame_index > count for o in observations):
        raise ValueError("Predicted frame exceeds sequence length")
    by_frame = {o.frame_index: o for o in observations}
    visible = labels.visible
    observed = np.zeros(count, dtype=bool)
    overlap = np.zeros(count, dtype=float)
    errors = []
    adjacent_changes = 0
    for index, observation in by_frame.items():
        i = index - 1
        observed[i] = True
        if not visible[i]:
            continue
        predicted = np.asarray(observation.bbox_xywh)
        overlap[i] = box_iou(labels.boxes[i], predicted)
        errors.append(
            float(
                np.linalg.norm(
                    labels.boxes[i, :2]
                    + labels.boxes[i, 2:] / 2
                    - predicted[:2]
                    - predicted[2:] / 2
                )
            )
        )
        previous = by_frame.get(index - 1)
        if i > 0 and visible[i - 1] and previous and previous.track_id != observation.track_id:
            adjacent_changes += 1
    visible_count = int(visible.sum())
    attempted = status == "completed"
    reappearances = []
    for run in spans(visible):
        start, end = run["start_frame"], run["end_frame"]
        if start == 1:
            continue
        # Localization recovery, not proof of identity recovery.
        hits = [i for i in range(start, end + 1) if overlap[i - 1] >= 0.5]
        reappearances.append(
            {
                "frame": start,
                "visible_until_frame": end,
                "localization_recovery_delay_frames": hits[0] - start if hits else None,
            }
        )
    return {
        "status": status,
        "reason": prediction.reason if prediction else "sequence missing",
        "frames": count,
        "visible_frames": visible_count,
        "not_visible_frames": int((~visible).sum()),
        "full_occlusion_frames": int(labels.full_occlusion.sum()),
        "out_of_view_frames": int(labels.out_of_view.sum()),
        "observed_visible_frames": int((observed & visible).sum()),
        "observations_when_not_visible": int((observed & ~visible).sum()),
        "unobserved_visible_frames": int((~observed & visible).sum()),
        "iou_sum_visible": float(overlap[visible].sum()),
        "localized_visible_frames_iou_ge_0_5": int((visible & (overlap >= 0.5)).sum()),
        "mean_iou_visible": float(overlap[visible].mean()) if attempted and visible_count else None,
        "mean_iou_observed_visible": float(overlap[visible & observed].mean())
        if attempted and (visible & observed).any()
        else None,
        "mean_center_error_observed_px": float(np.mean(errors)) if errors else None,
        "adjacent_visible_track_id_changes": adjacent_changes if attempted else None,
        "unobserved_visible_spans": spans(visible & ~observed) if attempted else None,
        "reappearances": reappearances if attempted else None,
    }


def evaluate_tracking(
    root: Path, manifest_path: Path, predictions_path: Path, output: Path
) -> dict:
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads(manifest_path.read_text())
    if manifest["schema_version"] != "lasot-evaluation-v1":
        raise ValueError("Unsupported evaluation manifest")
    inputs_path = manifest_path.parent.parent / "inputs.json"
    if sha256_file(inputs_path) != manifest["inputs_sha256"]:
        raise ValueError("Input manifest changed")
    predictions = Predictions.model_validate_json(predictions_path.read_text())
    if predictions.inputs_sha256 != manifest["inputs_sha256"]:
        raise ValueError("Predictions belong to a different dataset/input contract")
    entries = manifest["sequences"]
    names = [e["sequence_id"] for e in entries]
    if not names or len(names) != len(set(names)):
        raise ValueError("Empty/duplicate registered sequences")
    input_rows = json.loads(inputs_path.read_text())["sequences"]
    registered_inputs = {row["sequence_id"]: row for row in input_rows}
    if len(registered_inputs) != len(input_rows) or set(registered_inputs) != set(names):
        raise ValueError("Evaluation/input sequence lists differ")
    for entry in entries:
        source = registered_inputs[entry["sequence_id"]]
        if (
            entry["frames_sha256"] != source["frames_sha256"]
            or entry["frame_count"] != source["frame_count"]
            or f"{entry['path']}/img" != source["image_directory"]
        ):
            raise ValueError("Evaluation/input sequence metadata differ")
    by_name = {s.sequence_id: s for s in predictions.sequences}
    if set(by_name) - set(names):
        raise ValueError("Unknown predicted sequence")
    rows = []
    for entry in entries:
        data = load_inputs(root, entry["path"], entry["sequence_id"])
        if data.frames_sha256 != entry["frames_sha256"] or len(data.frames) != entry["frame_count"]:
            raise ValueError("Registered frames changed")
        for name, expected in entry["annotations_sha256"].items():
            if sha256_file(contained_path(root, f"{entry['path']}/{name}")) != expected:
                raise ValueError("Registered annotations changed")
        labels = load_labels(root, entry["path"], len(data.frames))
        rows.append(
            {
                "sequence_id": entry["sequence_id"],
                **score_sequence(labels, by_name.get(entry["sequence_id"])),
            }
        )
    completed = sum(row["status"] == "completed" for row in rows)
    visible = sum(row["visible_frames"] for row in rows)
    result = {
        "schema_version": "lasot-tracking-evaluation-v1",
        "run_id": predictions.run_id,
        "tracker": predictions.tracker,
        "quality_gate": "not_evaluated",
        "status": "completed"
        if completed == len(rows)
        else "partial"
        if completed
        else "failed"
        if any(row["status"] == "failed" for row in rows)
        else "not_evaluated",
        "metric_scope": "frame-weighted dev tracking; not official LaSOT/OPE or anomaly scores",
        "inputs_sha256": manifest["inputs_sha256"],
        "evaluation_manifest_sha256": sha256_file(manifest_path),
        "predictions_sha256": sha256_file(predictions_path),
        "sequence_count": len(rows),
        "completed_sequences": completed,
        "visible_frames_denominator": visible,
        "visible_observation_fraction_end_to_end": (
            sum(r["observed_visible_frames"] for r in rows) / visible
        )
        if completed and visible
        else None,
        "visible_success_fraction_iou_ge_0_5_end_to_end": (
            sum(r["localized_visible_frames_iou_ge_0_5"] for r in rows) / visible
        )
        if completed and visible
        else None,
        "mean_iou_visible_end_to_end": (sum(r["iou_sum_visible"] for r in rows) / visible)
        if completed and visible
        else None,
        "notes": [
            "All visible frames remain in the denominator, including failed/missing runs.",
            "No completed sequences means no measured tracking score.",
            "Unobserved frames in completed runs score zero IoU; no interpolation.",
            "Occlusion/out-of-view observations are diagnostic, not anomaly false positives.",
            "No per-frame oracle target selection; the adapter must declare target association.",
        ],
        "sequences": rows,
    }
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "summary.json", result)
    write_json(output / "predictions_snapshot.json", predictions.model_dump(mode="json"))
    write_json(output / "evaluation_manifest_snapshot.json", manifest)
    return result
