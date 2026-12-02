import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from review_anomaly_v3.config import Config
from review_anomaly_v3.io import sha256_file
from review_anomaly_v3.schemas.models import Box, Evidence, InputManifest, TimeRange


def crop_evidence(
    root: Path,
    frame: Evidence,
    box: Box,
    evidence_id: str | None = None,
    description: str | None = None,
) -> Evidence:
    with Image.open(root / frame.path) as image:
        left, top = int(box.x_min * image.width), int(box.y_min * image.height)
        right = min(image.width, int(np.ceil(box.x_max * image.width)))
        bottom = min(image.height, int(np.ceil(box.y_max * image.height)))
        patch = image.crop((left, top, right, bottom))
        actual = Box(
            x_min=left / image.width,
            y_min=top / image.height,
            x_max=right / image.width,
            y_max=bottom / image.height,
        )
    item_id = evidence_id or f"{frame.id}-crop"
    path = f"evidence/{item_id}.png"
    patch.save(root / path)
    return Evidence(
        id=item_id,
        kind="crop",
        path=path,
        sha256=sha256_file(root / path),
        mime_type="image/png",
        source_time_sec=frame.source_time_sec,
        source_box=actual,
        width=patch.width,
        height=patch.height,
        description=description or "사용자가 지정한 원본 픽셀 크롭 (결함 위치 자동 검출 아님)",
    )


def audio_evidence(root: Path, source: InputManifest, config: Config) -> list[Evidence]:
    audio = source.audio
    if audio is None:
        return []
    samples = np.memmap(root / audio.pcm_path, dtype="<f4", mode="r").reshape(-1, audio.channels)
    # A listening preview ends at the first PTS discontinuity; it never joins a gap silently.
    end_offset = 0
    previous_end = None
    for chunk in audio.chunks:
        tolerance = max(1.5 / audio.sample_rate, 1.5 * float(Fraction(chunk.time_base)))
        if previous_end is not None and abs(chunk.start_sec - previous_end) > tolerance:
            break
        end_offset = chunk.sample_offset + chunk.sample_count
        previous_end = chunk.end_sec
    count = min(end_offset, int(config.evidence.max_audio_preview_sec * audio.sample_rate))
    last_chunk = next(c for c in audio.chunks if c.sample_offset + c.sample_count >= count)
    # Keep the endpoint on the original PTS axis, including container timestamp quantization.
    preview_end = last_chunk.start_sec + (count - last_chunk.sample_offset) / audio.sample_rate
    preview = np.clip(samples[:count], -1, 1)
    path = "evidence/audio-preview.wav"
    with wave.open(str(root / path), "wb") as out:
        out.setnchannels(audio.channels)
        out.setsampwidth(2)
        out.setframerate(audio.sample_rate)
        out.writeframes((preview * 32767).astype("<i2").tobytes())
    start = audio.chunks[0].start_sec
    artifacts = [
        Evidence(
            id="audio-preview",
            kind="audio_preview",
            path=path,
            sha256=sha256_file(root / path),
            mime_type="audio/wav",
            time_range=TimeRange(start_sec=start, end_sec=preview_end),
            description="청취용 16-bit 사본. 원본 측정용 PCM은 별도 보존; 전체 음질 검수 미수행.",
        )
    ]
    width, height = 1000, 140 * audio.channels + 45
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    lo, hi = source.timeline_start_sec, source.timeline_end_sec
    for channel in range(audio.channels):
        center = 70 + 140 * channel
        draw.text((10, center - 60), f"Channel {channel + 1} / source timeline", fill="black")
        draw.line((20, center, width - 20, center), fill="#bbb")
        for chunk in audio.chunks:
            data = samples[chunk.sample_offset : chunk.sample_offset + chunk.sample_count, channel]
            step = max(1, int(audio.sample_rate * (hi - lo) / (width - 40)))
            for i in range(0, len(data), step):
                x = 20 + int(
                    (chunk.start_sec + i / audio.sample_rate - lo) / (hi - lo) * (width - 40)
                )
                part = data[i : i + step]
                draw.line(
                    (
                        x,
                        center - int(np.clip(part.max(), -1, 1) * 50),
                        x,
                        center - int(np.clip(part.min(), -1, 1) * 50),
                    ),
                    fill="#245a99",
                )
    draw.text((20, height - 25), f"{lo:.3f}s", fill="black")
    draw.text((width - 100, height - 25), f"{hi:.3f}s", fill="black")
    path = "evidence/waveform.png"
    image.save(root / path)
    artifacts.append(
        Evidence(
            id="waveform",
            kind="waveform",
            path=path,
            sha256=sha256_file(root / path),
            mime_type="image/png",
            width=width,
            height=height,
            time_range=TimeRange(start_sec=lo, end_sec=hi),
            description="원본 영상 시간축의 채널별 파형. PTS 공백을 연결하지 않음; 결함 판정 아님.",
        )
    )
    return artifacts
