"""Owned blur-strength/size/duration and normal-context development matrix."""

from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from review_anomaly_v3.evaluation.fixtures import ffmpeg
from review_anomaly_v3.io import sha256_file, write_json


def camera_offset(t, moving):
    return round(64 * min(1, max(0, t - 1)) * min(1, max(0, 5 - t))) if moving else 0


def generate_blur_fixtures(root: Path):
    root.mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(20261020)
    world = Image.fromarray(rng.integers(30, 225, (192, 512), dtype=np.uint8)).convert("RGB")
    cases = []
    for moving in (False, True):
        for radius in (2, 4):
            for size in (32, 64):
                cases.append(
                    dict(
                        id=f"blur-r{radius}-s{size}-{'moving' if moving else 'static'}",
                        kind="blur",
                        moving=moving,
                        radius=radius,
                        size=size,
                        interval=[1.5, 4.5],
                        verdict="defect",
                    )
                )
        for duration in (0.5, 1.0):
            cases.append(
                dict(
                    id=f"blur-short-{duration}-{'moving' if moving else 'static'}",
                    kind="blur",
                    moving=moving,
                    radius=4,
                    size=64,
                    interval=[2.0, 2.0 + duration],
                    verdict="defect",
                )
            )
    for kind in ("permanent_blur", "permanent_flat", "amplitude", "cut", "overlay", "focus"):
        cases.append(
            dict(
                id=f"normal-{kind}",
                kind=kind,
                moving=kind.startswith("permanent"),
                radius=4,
                size=64,
                interval=[1.5, 4.5],
                verdict="normal",
            )
        )
    # Local intentional defocus is physically identical to the injected blur. Keep
    # that control explicit: pattern evidence cannot determine artistic intent.
    for case in cases:
        directory = root / case["id"]
        directory.mkdir()
        size = case["size"]
        patch = [176 - size // 2, 112 - size // 2, 176 + size // 2, 112 + size // 2]
        boxes = []
        for index in range(48):
            t = index / 8
            offset = camera_offset(t, case["moving"])
            pixels = world.copy()
            active = case["interval"][0] <= t < case["interval"][1]
            kind = case["kind"]
            if kind == "permanent_blur" or (active and kind in ("blur", "focus")):
                pixels.paste(
                    pixels.crop(patch).filter(ImageFilter.GaussianBlur(case["radius"])), patch[:2]
                )
            elif kind == "permanent_flat" or (active and kind == "overlay"):
                pixels.paste((128, 128, 128), patch)
            elif active and kind == "amplitude":
                crop = np.asarray(pixels.crop(patch)).astype(float)
                pixels.paste(Image.fromarray(np.uint8(128 + (crop - 128) * 0.12)), patch[:2])
            elif kind == "cut" and t >= 3:
                pixels = Image.new("RGB", world.size, (20, 20, 20))
            pixels.crop((offset, 0, offset + 256, 192)).save(directory / f"frame-{index:03d}.png")
            boxes.append([patch[0] - offset, patch[1], patch[2] - offset, patch[3]])
        target = root / (case["id"] + ".mp4")
        ffmpeg(
            "-framerate",
            "8",
            "-i",
            str(directory / "frame-%03d.png"),
            "-c:v",
            "libx264",
            "-crf",
            "10",
            "-pix_fmt",
            "yuv420p",
            str(target),
        )
        case.update(path=target.name, sha256=sha256_file(target), boxes_by_frame=boxes)
    recipe = {
        "version": "blur-fixtures-v1",
        "seed": 20261020,
        "fps": 8,
        "frames": 48,
        "display_size_px": [256, 192],
        "cases": cases,
        "note": "Development fixtures, not held-out AI defects; radius is not perceptual severity.",
        "focus_note": "Intentional local focus and blur-r4-s64-static have identical pixels.",
    }
    write_json(root / "recipe.json", recipe)
    return recipe
