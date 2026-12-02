"""Contextual DSP proposals. Every output remains an unconfirmed candidate."""

import numpy as np

from review_anomaly_v3.config import AudioConfig


def runs(mask):
    edges = np.diff(np.r_[False, mask, False].astype(int))
    return zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True)


def audio_candidates(observations: dict, cfg: AudioConfig) -> list[dict]:
    groups = {}
    for row in observations["rows"]:
        groups.setdefault((row["segment"], row["channel"]), []).append(row)
    proposals = []
    hop = observations["hop_samples"] / observations["sample_rate"]
    context = max(2, round(0.1 / hop))
    for (segment, channel), rows in groups.items():
        levels = np.array([r["rms_dbfs"] if r["rms_dbfs"] is not None else -160 for r in rows])
        flat = np.array([r["spectral_flatness"] or 0 for r in rows])

        def add(code, a, b, metrics, rows=rows, channel=channel, segment=segment):
            proposals.append(
                {
                    "code": code,
                    "channel": channel,
                    "segment": segment,
                    "start_sec": rows[a]["start_sec"],
                    "end_sec": rows[b - 1]["end_sec"],
                    "sample_start": rows[a]["sample_start"],
                    "sample_end": rows[b - 1]["sample_start"] + rows[b - 1]["sample_count"],
                    "metrics": metrics,
                }
            )

        for a, b in runs([r["silent"] for r in rows]):
            duration = rows[b - 1]["end_sec"] - rows[a]["start_sec"]
            if not cfg.min_dropout_sec <= duration <= cfg.max_dropout_sec:
                continue
            if a < context + 2 or b + context + 2 > len(rows):
                continue  # Beginning/end silence has no two-sided activity reference.
            before, after = levels[a - context - 2 : a - 2], levels[b + 2 : b + context + 2]
            # Boundary windows overlap the mute; compare the immediately outside full windows.
            if min(np.median(before), np.median(after)) < cfg.active_dbfs:
                continue
            edge = min(levels[a - 2], levels[b + 1])
            if edge < cfg.active_dbfs or edge - max(levels[a], levels[b - 1]) < 20:
                continue
            add(
                "AUDIO_DROPOUT",
                a,
                b,
                {
                    "duration_sec": duration,
                    "context_rms_dbfs": float(min(np.median(before), np.median(after))),
                },
            )

        for a, b in runs([r["full_scale_run"] and r["full_scale_fraction"] >= 0.005 for r in rows]):
            add(
                "AUDIO_CLIPPING",
                a,
                b,
                {
                    "sample_peak": max(r["sample_peak"] for r in rows[a:b]),
                    "full_scale_fraction": max(r["full_scale_fraction"] for r in rows[a:b]),
                },
            )

        last_level = -context * 10
        for i in range(context + 2, len(rows) - context - 2):
            if i - last_level < context * 3:
                continue
            before, after = levels[i - context - 1 : i - 1], levels[i + 1 : i + context + 1]
            left, right = float(np.median(before)), float(np.median(after))
            if min(left, right) < -45 or abs(right - left) < cfg.level_jump_db:
                continue
            if max(np.ptp(before), np.ptp(after)) > 3:
                continue
            if abs(levels[i + 1] - levels[i - 1]) < cfg.level_jump_db * 0.8:
                continue
            add(
                "AUDIO_LEVEL_JUMP",
                i - 1,
                i + 2,
                {"change_db": right - left, "before_rms_dbfs": left, "after_rms_dbfs": right},
            )
            last_level = i

        noise = (flat > 0.45) & (levels >= cfg.active_dbfs)
        noise &= np.array([r["zero_crossing_rate"] > 0.3 for r in rows])
        for a, b in runs(noise):
            duration = rows[b - 1]["end_sec"] - rows[a]["start_sec"]
            if duration < 0.08 or a < context or b + context > len(rows):
                continue
            reference = float(
                max(np.median(flat[a - context : a]), np.median(flat[b : b + context]))
            )
            if (
                min(np.median(levels[a - context : a]), np.median(levels[b : b + context]))
                < cfg.active_dbfs
            ):
                continue
            if float(np.median(flat[a:b])) - reference < 0.25:
                continue
            add(
                "AUDIO_NOISE_CHANGE",
                a,
                b,
                {"spectral_flatness": float(np.median(flat[a:b])), "context_flatness": reference},
            )
    return sorted(proposals, key=lambda p: (p["start_sec"], p["channel"], p["code"]))
