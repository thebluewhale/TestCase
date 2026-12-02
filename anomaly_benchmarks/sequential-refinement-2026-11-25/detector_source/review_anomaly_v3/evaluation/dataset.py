import json
import shutil
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from review_anomaly_v3.io import contained_path, sha256_file, write_json
from review_anomaly_v3.schemas.models import Box, Category, Model, TimeRange


class Label(Model):
    id: str
    category: Category
    code: str
    time_range: TimeRange | None = None
    bbox: Box | None = None
    severity: Literal["critical", "warning", "info"]
    observability: Literal["verifiable", "not_verifiable"]
    evidence_note: str
    expected_source: str


class Asset(Model):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    lineage: str = Field(min_length=1)
    campaign: str | None = None
    split: Literal["dev", "holdout"]
    kind: Literal["actual", "synthetic", "control", "intended_effect", "uncertain"]
    verdict: Literal["normal", "defect", "uncertain"]
    review_status: Literal["pending", "confirmed"] = "pending"
    reviewer: str | None = None
    source: str
    usage_note: str
    control_id: str | None = None
    labels: list[Label] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def confirmed_label(self) -> Self:
        if self.review_status == "confirmed":
            if not self.reviewer:
                raise ValueError("Confirmed assets require a reviewer")
            if self.verdict == "defect" and not self.labels:
                raise ValueError("Confirmed defects require localized labels")
        return self


class Dataset(Model):
    schema_version: Literal["1.0"] = "1.0"
    entries: list[Asset]

    @model_validator(mode="after")
    def split_integrity(self) -> Self:
        ids = [e.id for e in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate asset ID")
        for field in ("lineage", "campaign", "sha256"):
            groups: dict[str, str] = {}
            for entry in self.entries:
                value = getattr(entry, field)
                if value is None:
                    continue
                if value in groups and groups[value] != entry.split:
                    raise ValueError(f"Split leakage in {field}: {value}")
                groups[value] = entry.split
        by_id = {e.id: e for e in self.entries}
        for entry in self.entries:
            if entry.control_id:
                control = by_id.get(entry.control_id)
                if (
                    control is None
                    or control.lineage != entry.lineage
                    or control.split != entry.split
                ):
                    raise ValueError("Invalid control/lineage relation")
        return self


def load_dataset(path: Path, verify_files: bool = True) -> Dataset:
    dataset = Dataset.model_validate_json(path.read_text())
    if verify_files:
        for item in dataset.entries:
            file = contained_path(path.parent, item.path)
            if not file.is_file() or sha256_file(file) != item.sha256:
                raise ValueError(f"Missing/modified dataset asset: {item.id}")
    return dataset


def add_asset(manifest: Path, source_file: Path, metadata_file: Path) -> Asset:
    """Copy a source into this dataset. Source files are never referenced at runtime."""
    dataset = load_dataset(manifest) if manifest.exists() else Dataset(entries=[])
    metadata = json.loads(metadata_file.read_text())
    digest = sha256_file(source_file)
    asset_id = metadata["id"]
    relative = f"media/{digest[:16]}{source_file.suffix.lower()}"
    entry = Asset.model_validate({**metadata, "path": relative, "sha256": digest})
    updated = Dataset(entries=[*dataset.entries, entry])
    manifest.parent.mkdir(parents=True, exist_ok=True)
    destination = contained_path(manifest.parent, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        shutil.copyfile(source_file, destination)
    if sha256_file(destination) != digest:
        raise ValueError("Dataset copy hash mismatch")
    write_json(manifest, updated.model_dump(mode="json"))
    return next(e for e in updated.entries if e.id == asset_id)


def dataset_summary(dataset: Dataset) -> dict:
    categories = [
        "audio",
        "visual_quality",
        "object_temporal",
        "structure",
        "texture",
        "physical_interaction",
        "reference_difference",
    ]
    confirmed = [e for e in dataset.entries if e.review_status == "confirmed"]
    real_counts = {
        category: sum(
            e.kind == "actual" and any(label.category == category for label in e.labels)
            for e in confirmed
        )
        for category in categories
    }
    return {
        "assets": len(dataset.entries),
        "confirmed": len(confirmed),
        "pending": len(dataset.entries) - len(confirmed),
        "confirmed_by_kind": {
            k: sum(e.kind == k for e in confirmed)
            for k in ("actual", "synthetic", "control", "intended_effect")
        },
        "by_split": {s: sum(e.split == s for e in dataset.entries) for s in ("dev", "holdout")},
        "confirmed_actual_defects_by_category": real_counts,
        "missing_actual_defect_categories": [k for k, v in real_counts.items() if not v],
        "quality_gate": "not_evaluated",
        "note": "라벨/자료 현황입니다. 검출기의 성능 측정 결과가 아닙니다.",
    }
