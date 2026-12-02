import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

from review_anomaly_v3.config import Config
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.schemas.models import (
    AudioChunk,
    AudioInfo,
    Evidence,
    FrameInfo,
    InputManifest,
    TimeRange,
)


class MediaError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass
class DecodedMedia:
    manifest: InputManifest
    frames: list[FrameInfo]
    evidence: list[Evidence]
    audio_error: str | None = None


def probe(path: Path, config: Config) -> dict:
    if not path.is_file():
        raise MediaError("INPUT_NOT_FOUND", "입력 파일을 찾을 수 없습니다.")
    if path.stat().st_size > config.input.max_bytes:
        raise MediaError("INPUT_TOO_LARGE", "개발용 파일 크기 상한을 초과했습니다.")
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(path.resolve()),
            ],
            capture_output=True,
            text=True,
            timeout=config.evidence.probe_timeout_sec,
            check=True,
        )
        return json.loads(result.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise MediaError("INVALID_MEDIA", "미디어 메타데이터를 읽지 못했습니다.") from exc


def rotation(stream: dict) -> int:
    angle = float(stream.get("tags", {}).get("rotate", 0))
    for side in stream.get("side_data_list", []):
        if "rotation" in side:
            angle = float(side["rotation"])
    rounded = round(angle) % 360
    if rounded not in (0, 90, 180, 270) or abs(angle - round(angle)) > 0.01:
        raise MediaError("UNSUPPORTED_ROTATION", "직각 회전이 아닌 표시 행렬은 미지원입니다.")
    return rounded


def audio_float(frame: av.AudioFrame) -> np.ndarray:
    values = frame.to_ndarray()
    channels = len(frame.layout.channels)
    if frame.format.is_planar:
        values = values.T
    else:
        values = values.reshape(-1, channels)
    if np.issubdtype(values.dtype, np.signedinteger):
        values = values.astype(np.float32) / float(2 ** (values.dtype.itemsize * 8 - 1))
    elif values.dtype == np.uint8:
        values = (values.astype(np.float32) - 128) / 128
    else:
        values = values.astype(np.float32)
    if not np.isfinite(values).all():
        raise MediaError("INVALID_AUDIO", "PCM에 유효하지 않은 샘플이 있습니다.")
    return np.asarray(values, dtype="<f4")


def decode_audio(path: Path, output: Path, origin: float, config: Config) -> AudioInfo | None:
    with av.open(str(path)) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        chunks, gaps = [], []
        count = 0
        info = None
        with (output / "audio.f32").open("wb") as pcm:
            for frame in container.decode(stream):
                if frame.pts is None or frame.time_base is None:
                    raise MediaError(
                        "AUDIO_PTS_MISSING", "음원 PTS가 없어 시간 근거를 만들 수 없습니다."
                    )
                values = audio_float(frame)
                current = (frame.sample_rate, len(frame.layout.channels), frame.layout.name)
                if info is None:
                    info = (*current, frame.format.name)
                elif current != info[:3]:
                    raise MediaError(
                        "AUDIO_FORMAT_CHANGED", "음원 중간의 포맷 변경은 미지원입니다."
                    )
                start = float(frame.pts * frame.time_base) - origin
                end = start + frame.samples / frame.sample_rate
                tolerance = max(1.5 / frame.sample_rate, 1.5 * float(frame.time_base))
                if chunks and abs(start - chunks[-1].end_sec) > tolerance:
                    gaps.append(
                        TimeRange(
                            start_sec=min(start, chunks[-1].end_sec),
                            end_sec=max(start, chunks[-1].end_sec),
                        )
                    )
                if count + frame.samples > config.input.max_duration_sec * frame.sample_rate + 8192:
                    raise MediaError(
                        "AUDIO_TOO_LONG", "음원 디코딩 길이가 개발 상한을 초과했습니다."
                    )
                pcm.write(values.tobytes())
                chunks.append(
                    AudioChunk(
                        pts=frame.pts,
                        time_base=str(frame.time_base),
                        start_sec=start,
                        end_sec=end,
                        sample_offset=count,
                        sample_count=frame.samples,
                    )
                )
                count += frame.samples
        if not chunks or info is None:
            raise MediaError("EMPTY_AUDIO", "음원 스트림은 있지만 디코딩된 샘플이 없습니다.")
        return AudioInfo(
            stream_index=stream.index,
            sample_rate=info[0],
            channels=info[1],
            layout=info[2],
            source_format=info[3],
            pcm_path="audio.f32",
            chunks=chunks,
            discontinuities=gaps,
        )


def decode_media(path: Path, output: Path, config: Config) -> DecodedMedia:
    metadata = probe(path, config)
    streams = metadata.get("streams", [])
    videos = [s for s in streams if s["codec_type"] == "video"]
    if not videos or videos[0].get("disposition", {}).get("attached_pic"):
        raise MediaError("VIDEO_REQUIRED", "Phase 0는 영상 입력을 지원합니다.")
    if metadata.get("format", {}).get("format_name", "").endswith("pipe"):
        raise MediaError("VIDEO_REQUIRED", "정지 이미지 입력은 아직 지원하지 않습니다.")
    video = videos[0]
    if video["width"] * video["height"] > config.input.max_pixels:
        raise MediaError("RESOLUTION_TOO_LARGE", "개발용 픽셀 수 상한을 초과했습니다.")
    sar = video.get("sample_aspect_ratio", "1:1")
    if sar not in ("1:1", "0:1", "N/A"):
        raise MediaError("UNSUPPORTED_SAR", "비정방형 픽셀은 명시적 좌표 보정 전까지 미지원입니다.")
    angle = rotation(video)
    output.mkdir(parents=True, exist_ok=True)
    (output / "evidence").mkdir(exist_ok=True)
    frames, evidence = [], []
    origin = None
    next_sample = 0.0
    requested = config.evidence.sample_times_sec
    request_index = 0
    limitations = []
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for index, frame in enumerate(container.decode(stream)):
            if frame.pts is None or frame.time_base is None:
                raise MediaError(
                    "VIDEO_PTS_MISSING", "영상 PTS가 없어 시간 근거를 만들 수 없습니다."
                )
            absolute = float(frame.pts * frame.time_base)
            if origin is None:
                origin = absolute
            time_sec = absolute - origin
            if time_sec < 0 or (frames and time_sec < frames[-1].time_sec):
                raise MediaError("NON_MONOTONIC_PTS", "역행하는 표시 PTS는 아직 지원하지 않습니다.")
            if time_sec > config.input.max_duration_sec:
                raise MediaError("VIDEO_TOO_LONG", "개발용 영상 길이 상한을 초과했습니다.")
            if (frame.width, frame.height) != (video["width"], video["height"]):
                raise MediaError("VIDEO_SIZE_CHANGED", "중간 해상도 변경은 아직 지원하지 않습니다.")
            entry = FrameInfo(
                index=index,
                pts=frame.pts,
                time_base=str(frame.time_base),
                time_sec=time_sec,
                duration_sec=float((frame.duration or 0) * frame.time_base),
            )
            due = (
                request_index < len(requested) and time_sec + 1e-9 >= requested[request_index]
                if requested is not None
                else time_sec + 1e-9 >= next_sample
            )
            if due and len(evidence) < config.evidence.max_frames:
                image = frame.to_image()
                if angle:
                    image = image.rotate(angle, expand=True)
                rel = f"evidence/frame-{index:06d}.png"
                image.save(output / rel)
                entry.evidence_id = f"frame-{index}"
                evidence.append(
                    Evidence(
                        id=entry.evidence_id,
                        kind="frame",
                        path=rel,
                        sha256=sha256_file(output / rel),
                        mime_type="image/png",
                        source_time_sec=time_sec,
                        width=image.width,
                        height=image.height,
                        description=(
                            f"원본 표시 프레임 {index}, {time_sec:.6f}초 (결함 판독 미수행)"
                        ),
                    )
                )
                next_sample = time_sec + config.evidence.sample_interval_sec
                if requested is not None:
                    while (
                        request_index < len(requested)
                        and requested[request_index] <= time_sec + 1e-9
                    ):
                        request_index += 1
            frames.append(entry)
        time_base = str(stream.time_base)
    if not frames or origin is None:
        raise MediaError("EMPTY_VIDEO", "디코딩 가능한 영상 프레임이 없습니다.")
    if requested is not None and request_index < len(requested):
        limitations.append("REQUESTED_SAMPLE_OUTSIDE_DECODED_FRAMES")
    intervals = np.diff([f.time_sec for f in frames])
    tail = frames[-1].duration_sec
    if tail <= 0:
        tail = float(np.median(intervals[intervals > 0])) if np.any(intervals > 0) else 0
        limitations.append("LAST_FRAME_DURATION_ESTIMATED_FROM_PTS")
    if tail <= 0:
        raise MediaError("DURATION_UNKNOWN", "영상 끝 시각을 결정할 수 없습니다.")
    duration = frames[-1].time_sec + tail
    if duration > config.input.max_duration_sec + 1e-6:
        raise MediaError("VIDEO_TOO_LONG", "개발용 영상 길이 상한을 초과했습니다.")
    audio, audio_error = None, None
    try:
        audio = decode_audio(path, output, origin, config)
    except (MediaError, av.error.FFmpegError) as exc:
        audio_error = getattr(exc, "code", "AUDIO_DECODE_FAILED")
        (output / "audio.f32").unlink(missing_ok=True)
        limitations.append(audio_error)
    if len([s for s in streams if s["codec_type"] == "audio"]) > 1:
        limitations.append("ADDITIONAL_AUDIO_STREAMS_NOT_INSPECTED")
    if len(videos) > 1:
        limitations.append("ADDITIONAL_VIDEO_STREAMS_NOT_INSPECTED")
    width, height = video["width"], video["height"]
    display_width, display_height = (height, width) if angle in (90, 270) else (width, height)
    manifest = InputManifest(
        name=path.name,
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        video_stream_index=video["index"],
        video_origin_sec=origin,
        video_time_base=time_base,
        duration_sec=duration,
        timeline_start_sec=min(0, min(c.start_sec for c in audio.chunks)) if audio else 0,
        timeline_end_sec=max(duration, max(c.end_sec for c in audio.chunks)) if audio else duration,
        coded_width=width,
        coded_height=height,
        display_width=display_width,
        display_height=display_height,
        rotation_ccw_deg=angle,
        sample_aspect_ratio=sar,
        frame_count=len(frames),
        variable_frame_intervals=(len(intervals) > 1 and float(np.ptp(intervals)) > 1e-5),
        audio=audio,
        limitations=limitations,
    )
    write_json(output / "input_manifest.json", manifest.model_dump(mode="json"))
    write_json(output / "frames_index.json", [f.model_dump(mode="json") for f in frames])
    return DecodedMedia(manifest, frames, evidence, audio_error)
