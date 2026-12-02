"""Actual-PTS local sequences and conservative continuity diagnostics."""

import bisect
import math
from pathlib import Path

import numpy as np
from PIL import Image


def sequence_frames(
    index: list[dict], anchor: int, context_sec: float, interval: float
) -> list[dict]:
    times = [row["time_sec"] for row in index]
    center = next(row["time_sec"] for row in index if row["index"] == anchor)
    lo, hi = max(times[0], center - context_sec), min(times[-1], center + context_sec)
    targets = [lo + i * interval for i in range(math.floor((hi - lo) / interval) + 1)]
    targets += [center, hi]
    selected = {}
    for target in sorted(targets):
        position = bisect.bisect_left(times, target - 1e-9)
        if position < len(index) and times[position] <= hi + 1e-9:
            selected[index[position]["index"]] = index[position]
    return sorted(selected.values(), key=lambda row: (row["time_sec"], row["index"]))


def continuity(
    root: Path, rows: list[dict], evidence: dict, max_gap: float, cut_mae: float
) -> dict:
    """A large thumbnail change is a possible cut/flash/motion, never proof of a cut."""
    pairs, previous = [], None
    for row in rows:
        with Image.open(root / evidence[row["index"]].path) as image:
            thumb = np.asarray(image.convert("L").resize((64, 64)), dtype=np.float32) / 255
        if previous is not None:
            prior_row, prior_image = previous
            dt = row["time_sec"] - prior_row["time_sec"]
            mae = float(np.mean(np.abs(thumb - prior_image)))
            guards = []
            if dt <= 0 or dt > max_gap + 1e-9:
                guards.append("SEQUENCE_OBSERVATION_GAP")
            if mae >= cut_mae:
                guards.append("POSSIBLE_CUT_OR_LARGE_CHANGE")
            pairs.append(
                {
                    "before_index": prior_row["index"],
                    "after_index": row["index"],
                    "gap_sec": dt,
                    "thumbnail_mae": mae,
                    "guards": guards,
                }
            )
        previous = row, thumb
    guards = sorted({g for pair in pairs for g in pair["guards"]})
    if len(rows) < 3:
        guards.append("SEQUENCE_TOO_SHORT")
    return {"pairs": pairs, "guards": guards}
