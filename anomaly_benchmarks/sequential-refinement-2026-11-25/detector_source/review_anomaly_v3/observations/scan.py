import time
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

from review_anomaly_v3.config import VisualConfig
from review_anomaly_v3.ingest.media import MediaError
from review_anomaly_v3.observations.visual import METRICS, measure_regions, region_layout
from review_anomaly_v3.schemas.models import InputManifest


@dataclass
class VisualScan:
    metrics: np.ndarray
    times: np.ndarray
    indices: np.ndarray
    boxes: np.ndarray
    groups: list[str]
    thumbs: np.ndarray
    stop_reason: str | None


def scan_video(path: Path, source: InputManifest, cfg: VisualConfig) -> VisualScan:
    width, height = source.display_width, source.display_height
    if min(width, height) < 16:
        raise MediaError(
            "VISUAL_RESOLUTION_TOO_SMALL", "화질 관측에는 각 축 16픽셀 이상이 필요합니다."
        )
    boxes, groups = region_layout(width, height, cfg.window_sizes, cfg.stride_fraction)
    if len(boxes) > cfg.max_regions:
        raise MediaError("VISUAL_REGION_BUDGET", "원본 영역 수가 개발 분석 예산을 초과했습니다.")
    rows, times, indices, thumbs = [], [], [], []
    next_time = 0.0
    stop = None
    clock = time.perf_counter()
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for index, frame in enumerate(container.decode(stream)):
            if time.perf_counter() - clock > cfg.max_analysis_sec:
                stop = "VISUAL_DEADLINE"
                break
            if frame.pts is None or frame.time_base is None:
                raise MediaError("VIDEO_PTS_MISSING", "화질 관측의 원본 PTS를 확인할 수 없습니다.")
            t = float(frame.pts * frame.time_base) - source.video_origin_sec
            if t + 1e-9 < next_time:
                continue
            if (
                len(rows) >= cfg.max_samples
                or (len(rows) + 1) * len(boxes) * len(METRICS) * 4 > cfg.max_observation_bytes
            ):
                stop = "VISUAL_SAMPLE_BUDGET"
                break
            image = frame.to_image()
            if source.rotation_ccw_deg:
                image = image.rotate(source.rotation_ccw_deg, expand=True)
            if image.size != (width, height):
                raise MediaError("VISUAL_SIZE_CHANGED", "화질 관측 중 표시 크기가 변경됐습니다.")
            gray = image.convert("L")
            rows.append(
                measure_regions(np.asarray(gray, dtype=np.float32), boxes, groups, cfg.flat_delta)
            )
            times.append(t)
            indices.append(index)
            thumbs.append(np.asarray(gray.resize((32, 32)), dtype=np.uint8))
            # Clock-aligned requests; never substitute their target time for the actual PTS.
            next_time = (
                np.floor((t + 1e-9) / cfg.sample_interval_sec) + 1
            ) * cfg.sample_interval_sec
    if not rows:
        raise MediaError("VISUAL_NO_SAMPLES", stop or "화질 관측 프레임이 없습니다.")
    return VisualScan(
        np.stack(rows),
        np.asarray(times),
        np.asarray(indices),
        boxes,
        groups,
        np.stack(thumbs),
        stop,
    )
