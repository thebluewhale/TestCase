"""Owned display-frame sampling, independent of labels and inspection category."""

import math
from pathlib import Path

import av

from review_anomaly_v3.io import sha256_file
from review_anomaly_v3.schemas.models import Evidence, InputManifest


def select_frames(index: list[dict], interval: float, limit: int) -> tuple[list[dict], bool]:
    if not index:
        raise ValueError("SAMPLE_EMPTY_TIMELINE")
    last = index[-1]["time_sec"]
    desired = max(1, math.ceil(last / interval) + 1)
    count = min(desired, limit, len(index))
    targets = [last * i / (count - 1) if count > 1 else last / 2 for i in range(count)]
    selected = {}
    cursor = 0
    for target in targets:
        while cursor + 1 < len(index) and index[cursor]["time_sec"] < target:
            cursor += 1
        selected[index[cursor]["index"]] = index[cursor]
    return list(selected.values()), desired > limit


def extract_frames(
    path: Path, root: Path, source: InputManifest, chosen: list[dict], prefix: str, description: str
) -> tuple[list[Evidence], dict[int, Evidence]]:
    if sha256_file(path) != source.sha256:
        raise ValueError("SAMPLE_SOURCE_CHANGED")
    selected = {row["index"]: row for row in chosen}
    items, frames = [], {}
    # Decode sequentially: no nominal-FPS seek, GT time/ROI or temporal candidate dependency.
    with av.open(str(path)) as container:
        for number, frame in enumerate(container.decode(video=0)):
            if number not in selected:
                continue
            row = selected[number]
            if frame.pts != row["pts"] or str(frame.time_base) != row["time_base"]:
                raise ValueError("SAMPLE_FRAME_IDENTITY_CHANGED")
            image = frame.to_image()
            if source.rotation_ccw_deg:
                image = image.rotate(source.rotation_ccw_deg, expand=True)
            rel = f"evidence/{prefix}-{number:06d}.png"
            image.save(root / rel)
            item = Evidence(
                id=f"{prefix}-frame-{number}",
                kind="frame",
                path=rel,
                sha256=sha256_file(root / rel),
                mime_type="image/png",
                source_time_sec=row["time_sec"],
                width=image.width,
                height=image.height,
                description=description,
            )
            items.append(item)
            frames[number] = item
    if len(frames) != len(selected) or sha256_file(path) != source.sha256:
        raise ValueError("SAMPLE_SOURCE_CHANGED")
    return items, frames
