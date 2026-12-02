"""V3-owned compressed correspondence regressions, separate from user benchmarks."""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from review_anomaly_v3.evaluation.fixtures import ffmpeg
from review_anomaly_v3.io import sha256_file, write_json


def generate_motion_fixtures(root: Path):
    root.mkdir(parents=True, exist_ok=False)
    random = np.random.default_rng(20261017)
    gray = random.integers(30, 225, (192, 512), dtype=np.uint8)
    world = Image.fromarray(gray).convert("RGB")
    kinds = (
        "moving_normal",
        "moving_blur",
        "moving_dark",
        "static_blur",
        "static_dark",
        "overlay",
        "moving_mild_blur",
        "static_mild_blur",
    )
    recipe = {}
    for kind in kinds:
        directory = root / kind
        directory.mkdir()
        for index in range(48):
            t = index / 8
            offset = round(64 * min(1, max(0, t - 1)) * min(1, max(0, 5 - t)))
            if kind.startswith("static") or kind == "overlay":
                offset = 0
            pixels = world.copy()
            patch = (144, 80, 208, 144)
            if kind == "moving_normal":
                pixels.paste((128, 128, 128), patch)
            elif 1.5 <= t < 4.5:
                if kind.endswith("blur"):
                    radius = 4 if "mild" in kind else 8
                    pixels.paste(
                        pixels.crop(patch).filter(ImageFilter.GaussianBlur(radius)), patch[:2]
                    )
                else:
                    # An intended flat overlay is pixel-identical to a dark defect here.
                    # No matcher may claim it inferred intent from these pixels alone.
                    pixels.paste((0, 0, 0), patch)
            pixels.crop((offset, 0, offset + 256, 192)).save(directory / f"frame-{index:03d}.png")
        target = root / f"{kind}.mp4"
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
        recipe[kind] = {"path": target.name, "sha256": sha256_file(target)}
    write_json(
        root / "recipe.json",
        {
            "version": "motion-fixtures-v1",
            "seed": 20261017,
            "fps": 8,
            "frames": 48,
            "source_size_px": [512, 192],
            "display_size_px": [256, 192],
            "world_patch_xyxy": [144, 80, 208, 144],
            "blur_radius": 8,
            "mild_blur_radius": 4,
            "effect_interval_sec": [1.5, 4.5],
            "camera_offset_px": "round(64*clip(t-1,0,1)*clip(5-t,0,1)); static/overlay use 0",
            "moving_normal": "Permanent flat surface moves with the textured world; no defect",
            "overlay": "Intended replacement; identical pixels to static_dark, intent unresolved",
            "files": recipe,
        },
    )
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    generate_motion_fixtures(parser.parse_args().output)
