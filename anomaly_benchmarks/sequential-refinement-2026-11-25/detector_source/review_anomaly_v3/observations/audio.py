"""Native PCM observations, retaining channel identity and discontinuous PTS spans."""

import time
from fractions import Fraction
from pathlib import Path

import numpy as np

from review_anomaly_v3.config import AudioConfig
from review_anomaly_v3.ingest.media import MediaError
from review_anomaly_v3.io import contained_path
from review_anomaly_v3.schemas.models import AudioInfo


def contiguous_spans(audio: AudioInfo) -> list[tuple[int, int]]:
    spans = []
    first = 0
    for i, chunk in enumerate(audio.chunks):
        if i == 0:
            continue
        previous = audio.chunks[i - 1]
        tolerance = max(1.5 / audio.sample_rate, 1.5 * float(Fraction(chunk.time_base)))
        if abs(chunk.start_sec - previous.end_sec) > tolerance:
            spans.append((first, i))
            first = i
    if audio.chunks:
        spans.append((first, len(audio.chunks)))
    return spans


def sample_time(audio: AudioInfo, sample: int, *, end: bool = False, offsets=None) -> float:
    # End coordinates belong to the preceding chunk, especially at a PTS discontinuity.
    if offsets is None:
        offsets = np.array([chunk.sample_offset for chunk in audio.chunks])
    index = int(np.searchsorted(offsets, sample, side="left" if end else "right")) - 1
    chunk = audio.chunks[max(0, index)]
    return chunk.start_sec + (sample - chunk.sample_offset) / audio.sample_rate


def load_pcm(root: Path, audio: AudioInfo) -> np.ndarray:
    path = contained_path(root, audio.pcm_path)
    count = sum(chunk.sample_count for chunk in audio.chunks)
    if not count or path.stat().st_size != count * audio.channels * 4:
        raise MediaError("AUDIO_PCM_INVALID", "PCM 크기와 디코딩 표본 수가 다릅니다.")
    return np.memmap(path, dtype="<f4", mode="r").reshape(-1, audio.channels)


def observe_audio(root: Path, audio: AudioInfo, cfg: AudioConfig) -> dict:
    started = time.perf_counter()
    if audio.channels > cfg.max_channels:
        raise MediaError("AUDIO_CHANNEL_LIMIT", "오디오 채널 수가 분석 상한을 초과했습니다.")
    pcm = load_pcm(root, audio)
    window = max(1, round(cfg.window_sec * audio.sample_rate))
    hop = max(1, round(cfg.hop_sec * audio.sample_rate))
    rows, segments, incomplete = [], [], []
    spans = contiguous_spans(audio)
    offsets = np.array([chunk.sample_offset for chunk in audio.chunks])
    for segment, (first, stop) in enumerate(spans):
        start = audio.chunks[first].sample_offset
        last = audio.chunks[stop - 1]
        end = last.sample_offset + last.sample_count
        segments.append({"id": segment, "sample_start": start, "sample_end": end})
        if end - start < window:
            incomplete.append("AUDIO_SHORT_SEGMENT")
        for offset in range(start, end, hop):
            if len(rows) + audio.channels > cfg.max_windows:
                incomplete.append("AUDIO_WINDOW_LIMIT")
                break
            if time.perf_counter() - started > cfg.max_analysis_sec:
                incomplete.append("AUDIO_ANALYSIS_TIMEOUT")
                break
            count = min(window, end - offset)
            samples = np.asarray(pcm[offset : offset + count], dtype=np.float64)
            if not np.isfinite(samples).all():
                raise MediaError("AUDIO_PCM_INVALID", "PCM에 유한하지 않은 값이 있습니다.")
            time_start = sample_time(audio, offset, offsets=offsets)
            time_end = sample_time(audio, offset + count, end=True, offsets=offsets)
            for channel in range(audio.channels):
                x = samples[:, channel]
                rms = float(np.sqrt(np.mean(x * x)))
                peak = float(np.max(np.abs(x)))
                db = float(20 * np.log10(rms)) if rms > 0 else None
                near_full = np.abs(x) >= 0.999
                # A near/full-scale run is a screening signal, not proof of clipping.
                full_scale_run = bool(
                    len(x) >= 3 and np.any(near_full[:-2] & near_full[1:-1] & near_full[2:])
                )
                flatness, high_fraction = None, None
                if rms > 1e-8 and len(x) >= 16:
                    power = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(len(x)))) ** 2
                    power = power[1:]
                    if power.sum() > 1e-16:
                        flatness = float(np.exp(np.mean(np.log(power + 1e-20))) / power.mean())
                        if audio.sample_rate >= 16000:
                            freq = np.fft.rfftfreq(len(x), 1 / audio.sample_rate)[1:]
                            high_fraction = float(power[freq >= 4000].sum() / power.sum())
                rows.append(
                    {
                        "segment": segment,
                        "channel": channel,
                        "sample_start": offset,
                        "sample_count": count,
                        "start_sec": time_start,
                        "end_sec": time_end,
                        "rms": rms,
                        "rms_dbfs": db,
                        "sample_peak": peak,
                        "full_scale_fraction": float(near_full.mean()),
                        "full_scale_run": full_scale_run,
                        "silent": db is None or db < cfg.silence_dbfs,
                        "active": db is not None and db >= cfg.active_dbfs,
                        "spectral_flatness": flatness,
                        "high_band_power_fraction": high_fraction,
                        "zero_crossing_rate": float(np.mean(x[1:] * x[:-1] < 0))
                        if len(x) > 1
                        else 0,
                    }
                )
        if any(reason.endswith(("LIMIT", "TIMEOUT")) for reason in incomplete):
            break
    if len(spans) > 1:
        incomplete.append("AUDIO_PTS_DISCONTINUITY")
    return {
        "version": "audio-observations-v1",
        "sample_rate": audio.sample_rate,
        "channels": audio.channels,
        "layout": audio.layout,
        "window_samples": window,
        "hop_samples": hop,
        "units": {
            "rms_dbfs": "20 log10(RMS / 1.0); zero RMS=null; not LUFS",
            "sample_peak": "absolute decoded sample amplitude; not true peak",
            "spectral_flatness": "Hann-windowed power geometric/arithmetic mean; DC excluded",
            "high_band_power_fraction": ">=4 kHz / non-DC power; rate<16 kHz or silence=null",
            "zero_crossing_rate": "fraction of adjacent samples with opposite signs",
        },
        "segments": segments,
        "rows": rows,
        "incomplete_reasons": sorted(set(incomplete)),
    }
