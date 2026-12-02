import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from review_anomaly_v3.evaluation.dataset import Asset, Dataset
from review_anomaly_v3.io import sha256_file, write_json


def ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
        timeout=45,
    )


def generate_fixtures(root: Path) -> Path:
    """Deterministic local media; no borrowed files and no claim of real advertisement labels."""
    root.mkdir(parents=True, exist_ok=False)
    frames = root / "source"
    frames.mkdir()
    durations = [0.08, 0.12, 0.24, 0.08, 0.16, 0.12, 0.2, 0.08]
    concat = []
    for i, duration in enumerate(durations):
        image = Image.new("RGB", (160, 96), "#eeeeee")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 35, 25), fill="red")
        draw.rectangle((120, 65, 159, 95), fill="blue")
        draw.rectangle((40 + i * 5, 35, 70 + i * 5, 60), fill="green")
        draw.text((45, 5), str(i), fill="black")
        name = f"frame-{i}.png"
        image.save(frames / name)
        concat += [f"file '{name}'", f"duration {duration}"]
    concat.append(f"file 'frame-{len(durations) - 1}.png'")
    listing = frames / "frames.txt"
    listing.write_text("\n".join(concat) + "\n")
    base = root / "control.mp4"
    ffmpeg(
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(listing),
        "-fps_mode",
        "vfr",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(base),
    )
    rate = 48000
    t = np.arange(rate) / rate
    channels = np.stack(
        [0.2 * np.sin(2 * np.pi * 440 * t), 0.1 * np.sin(2 * np.pi * 880 * t)], axis=1
    )
    audio = root / "tone.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes((channels * 32767).astype("<i2").tobytes())
    offset = root / "offset.mkv"
    ffmpeg(
        "-i",
        str(base),
        "-itsoffset",
        "0.25",
        "-i",
        str(audio),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "pcm_s16le",
        str(offset),
    )
    rotated = root / "rotated.mp4"
    try:
        ffmpeg("-display_rotation", "90", "-i", str(base), "-c", "copy", str(rotated))
    except subprocess.CalledProcessError as exc:
        if b"Unrecognized option 'display_rotation'" not in exc.stderr:
            raise
        # FFmpeg 5 (the CPU Docker base) uses the output-stream metadata option.
        ffmpeg("-i", str(base), "-c", "copy", "-metadata:s:v:0", "rotate=90", str(rotated))
    entries = [
        Asset(
            id=name,
            path=file.name,
            sha256=sha256_file(file),
            lineage="phase0-fixture-v1",
            split="dev",
            kind="control",
            verdict="uncertain",
            review_status="pending",
            source="v3 deterministic procedural fixture",
            usage_note="Generated locally; no external media",
            note=note,
        )
        for name, file, note in [
            ("control-vfr", base, "PTS interval variation; not a labeled advertisement"),
            ("offset-audio", offset, "Audio begins +0.25s relative to first video PTS, stereo PCM"),
            (
                "rotated-vfr",
                rotated,
                "90-degree display matrix; red top-left / blue bottom-right before rotation",
            ),
        ]
    ]
    path = root / "manifest.json"
    write_json(path, Dataset(entries=entries).model_dump(mode="json"))
    write_json(
        root / "recipe.json",
        {
            "version": "phase0-fixture-v1",
            "durations_sec": durations,
            "audio_offset_sec": 0.25,
            "rotation_ccw_deg": 90,
            "sample_rate": rate,
            "purpose": "time/coordinate/evidence regression; not anomaly quality evaluation",
        },
    )
    return path


def generate_visual_fixtures(root: Path) -> Path:
    """Owned temporal/spatial quality regression media, never user examples."""
    from PIL import ImageFilter

    root.mkdir(parents=True, exist_ok=False)
    random = np.random.default_rng(20261016)
    pixels = random.integers(30, 225, size=(128, 192, 3), dtype=np.uint8)
    original = Image.fromarray(pixels)
    for kind in (
        "control",
        "blur",
        "local_blur",
        "pixelation",
        "pan",
        "fade",
        "persistent_pixelation",
        "diagonal",
        "stripes",
        "single_edge",
        "alternating_background",
        "soft_corner",
    ):
        directory = root / kind
        directory.mkdir()
        for index in range(48):
            image = original.copy()
            if kind == "blur" and 16 <= index < 32:
                image = image.filter(ImageFilter.GaussianBlur(4))
            if kind == "local_blur" and 16 <= index < 32:
                patch = image.crop((32, 32, 160, 96)).filter(ImageFilter.GaussianBlur(4))
                image.paste(patch, (32, 32))
            if kind == "pixelation" and 16 <= index < 32:
                patch = image.crop((32, 32, 160, 96)).resize((8, 4), Image.Resampling.NEAREST)
                image.paste(patch.resize((128, 64), Image.Resampling.NEAREST), (32, 32))
            if kind == "persistent_pixelation":
                patch = image.crop((32, 32, 160, 96)).resize((16, 8), Image.Resampling.NEAREST)
                image.paste(patch.resize((128, 64), Image.Resampling.NEAREST), (32, 32))
            if kind in ("diagonal", "stripes", "single_edge"):
                y, x = np.indices((128, 192))
                pattern = (
                    128 + 70 * np.sin((x + y) * 2 * np.pi / 20)
                    if kind == "diagonal"
                    else np.where((y // 8) % 2, 200, 50)
                    if kind == "stripes"
                    else np.where(x > y, 200, 50)
                )
                image = Image.fromarray(np.repeat(pattern[..., None], 3, axis=2).astype(np.uint8))
            if kind == "pan":
                image = Image.fromarray(np.roll(pixels, index * 4, axis=1))
            if kind == "alternating_background":
                # A small region alternates low-contrast noise and a smooth ramp.
                # Neither is a valid sharp reference; the intervening flat fill is intentional.
                patch = np.full((32, 32), 128, dtype=np.uint8)
                if not 16 <= index < 32:
                    if (index // 4) % 2:
                        patch = np.tile(np.linspace(120, 135, 32).astype(np.uint8), (32, 1))
                    else:
                        patch = np.random.default_rng(739).integers(
                            125, 131, (32, 32), dtype=np.uint8
                        )
                image.paste(Image.fromarray(patch).convert("RGB"), (32, 32))
            if kind == "soft_corner":
                patch = np.full((192, 192), 100, dtype=np.uint8)
                if 16 <= index < 24:
                    patch[8:, 8:] = 130
                corner = Image.fromarray(patch).filter(ImageFilter.GaussianBlur(4))
                image.paste(corner.crop((0, 0, 128, 128)).convert("RGB"), (0, 0))
            if kind == "fade":
                gain = 1 - 0.8 * np.sin(np.pi * index / 47) ** 2
                image = Image.fromarray((pixels * gain).astype(np.uint8))
            image.save(directory / f"frame-{index:03d}.png")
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
            str(root / f"{kind}.mp4"),
        )
    path = root / "recipe.json"
    write_json(
        path,
        {
            "version": "visual-fixtures-v4",
            "seed": 20261016,
            "fps": 8,
            "frames": 48,
            "degradation_interval_sec": [2, 4],
            "pixelation_box_px": [32, 32, 160, 96],
            "local_blur_box_px": [32, 32, 160, 96],
            "persistent_pixelation": {
                "interval_sec": [0, 6],
                "block_size_px": 8,
                "box_px": [32, 32, 160, 96],
            },
            "controls": [
                "control",
                "pan",
                "fade",
                "diagonal",
                "stripes",
                "single_edge",
                "alternating_background",
                "soft_corner",
            ],
            "alternating_background": {
                "box_px": [32, 32, 64, 64],
                "flat_interval_sec": [2, 4],
                "reference_states": "0.5s alternating low-contrast noise (seed 739) / smooth ramp",
            },
            "soft_corner": {
                "box_px": [0, 0, 128, 128],
                "appearance_interval_sec": [2, 3],
                "description": "Single 100/130 luma corner at (8,8), Gaussian radius 4; no grid",
            },
            "purpose": "Owned regression fixtures, separate from user development labels",
        },
    )
    return path
