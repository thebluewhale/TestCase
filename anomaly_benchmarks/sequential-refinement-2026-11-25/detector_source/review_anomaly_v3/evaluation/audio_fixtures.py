"""Owned audio-in-video controls and injected defects; no sibling assets or models."""

import wave
from pathlib import Path

import numpy as np

from review_anomaly_v3.evaluation.fixtures import ffmpeg
from review_anomaly_v3.io import sha256_file, write_json


def generate_audio_fixtures(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=False)
    rate = 48000
    t = np.arange(4 * rate) / rate
    carrier = np.sin(2 * np.pi * 440 * t)
    base = np.stack([0.2 * carrier, 0.2 * np.sin(2 * np.pi * 880 * t)], axis=1)
    recipes = []
    names = [
        "tone",
        "silence",
        "fade",
        "beats",
        "boundary_silence",
        "antiphase",
        "no_audio",
        "dropout",
        "clipping",
        "level_jump",
        "noise_change",
        "intentional_pause",
        "offset_dropout",
        "aac_dropout",
        "pts_gap",
        "mono_8k",
    ]
    for name in names:
        samples = base.copy()
        if name == "silence":
            samples[:] = 0
        if name == "fade":
            samples *= np.minimum(1, np.minimum(t, 4 - t))[:, None]
        if name == "beats":
            samples *= (0.5 + 0.5 * np.sin(2 * np.pi * 2 * t) ** 2)[:, None]
        if name == "boundary_silence":
            samples[(t < 0.2) | (t >= 3.8)] = 0
        if name == "antiphase":
            samples[:, 1] = -samples[:, 0]
        if name in ("dropout", "intentional_pause", "offset_dropout", "aac_dropout"):
            samples[(t >= 2) & (t < 2.1), 1] = 0
        if name == "clipping":
            mask = (t >= 2) & (t < 2.3)
            samples[mask, 0] = np.clip(2 * carrier[mask], -1, 1)
        if name == "level_jump":
            samples[t < 2, 0] *= 0.15
        if name == "noise_change":
            mask = (t >= 2) & (t < 2.3)
            samples[mask, 0] = np.random.default_rng(20261020).normal(0, 0.15, mask.sum())
        sample_rate = rate
        if name == "mono_8k":
            samples = samples[::6, :1]
            sample_rate = 8000
        wav = root / f"{name}.wav"
        with wave.open(str(wav), "wb") as stream:
            stream.setnchannels(samples.shape[1])
            stream.setsampwidth(2)
            stream.setframerate(sample_rate)
            stream.writeframes((samples * 32767).astype("<i2").tobytes())
        suffix = ".mp4" if name == "aac_dropout" else ".mkv"
        target = root / f"{name}{suffix}"
        inputs = ["-f", "lavfi", "-i", "color=c=gray:s=96x64:r=10:d=4"]
        options = ["-map", "0:v", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
        if name != "no_audio":
            if name == "offset_dropout":
                inputs += ["-itsoffset", "0.25"]
            inputs += ["-i", str(wav)]
            options += ["-map", "1:a", "-c:a", "aac" if name == "aac_dropout" else "pcm_s16le"]
            if name == "pts_gap":
                options += ["-af", "asetpts=PTS+gte(T\\,2)*0.25/TB"]
        ffmpeg(*inputs, *options, str(target))
        recipes.append(
            {
                "id": name,
                "path": target.name,
                "sha256": sha256_file(target),
                "purpose": "synthetic regression, not real-world quality acceptance",
            }
        )
    path = root / "recipe.json"
    write_json(
        path,
        {
            "version": "audio-fixtures-v1",
            "seed": 20261020,
            "entries": recipes,
            "injections": {
                "dropout": {"channel": 1, "interval_sec": [2, 2.1]},
                "clipping": {"channel": 0, "interval_sec": [2, 2.3]},
                "level_jump": {"channel": 0, "boundary_sec": 2},
                "noise_change": {"channel": 0, "interval_sec": [2, 2.3]},
            },
            "intentional_pause": "Identical PCM to dropout: semantics cannot be inferred from DSP",
            "offset_dropout": "same channel-1 dropout, video time 2.25–2.35s",
            "pts_gap": "+0.25s PTS jump after 2s; must not be interpreted as PCM silence",
        },
    )
    return path
