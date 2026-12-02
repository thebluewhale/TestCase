"""No-reference source-pixel measurements, without media names, labels or reference assets."""

import numpy as np

MEASUREMENT_VERSION = "visual-luma-v2"

METRICS = [
    "contrast_std",
    "gradient_rms",
    "laplacian_rms",
    "detail_ratio",
    "flat_fraction",
    "block_concentration",
    "mean_luma",
    "clipped_fraction",
    "grid_periodicity",
    "grid_peak_periodicity",
]


def grid_repetition(dx, dy):
    """Raw correlation and shared local peaks of x/y line-gradient autocorrelation.

    Broad smooth edges can have high correlation at short lags without repeating.
    A peak must exceed both adjacent lags on both axes at the same lag. 1e-6 is
    a numerical tie tolerance, not a confidence/probability threshold.
    """
    lines = [dx.mean(axis=-2), dy.mean(axis=-1)]
    correlations = []
    peaks = []
    limit = min(64, min(line.shape[-1] for line in lines) // 2)
    if limit < 4:
        zero = np.zeros(dx.shape[:-2], dtype=np.float32)
        return zero, zero.copy()
    for line in lines:
        centered = line - line.mean(axis=-1, keepdims=True)
        nfft = 1 << (2 * line.shape[-1] - 1).bit_length()
        spectrum = np.fft.rfft(centered, n=nfft, axis=-1)
        corr = np.fft.irfft(spectrum * spectrum.conj(), n=nfft, axis=-1)
        normalized = corr / (corr[..., :1] + 1e-6)
        middle = normalized[..., 4 : limit + 1]
        correlations.append(middle)
        peaks.append(
            (middle > normalized[..., 3:limit] + 1e-6)
            & (middle > normalized[..., 5 : limit + 2] + 1e-6)
        )
    shared = np.minimum(*correlations)
    raw = np.maximum(0, shared.max(axis=-1)).astype(np.float32)
    peaked = np.maximum(0, np.where(peaks[0] & peaks[1], shared, 0).max(axis=-1))
    return raw, peaked.astype(np.float32)


def grid_periodicity(dx, dy):
    """The original v1 correlation value, retained for callers and historical replay."""
    return grid_repetition(dx, dy)[0]


def measure(patches: np.ndarray, flat_delta: float = 0.75) -> np.ndarray:
    """Last two axes are pixels. Luma is 8-bit range, never resized for measurements.

    detail_ratio = RMS 4-neighbour Laplacian / RMS first differences.
    block_concentration = min of x/y maximum line mean divided by axis mean.
    Concentration is deliberately not a codec or pixelation probability.
    """
    p = patches.astype(np.float32, copy=False)
    dx, dy = np.abs(np.diff(p, axis=-1)), np.abs(np.diff(p, axis=-2))
    gx, gy = dx.mean(axis=(-2, -1)), dy.mean(axis=(-2, -1))
    gradient = np.sqrt((np.square(dx).mean(axis=(-2, -1)) + np.square(dy).mean(axis=(-2, -1))) / 2)
    lap = (
        4 * p[..., 1:-1, 1:-1]
        - p[..., :-2, 1:-1]
        - p[..., 2:, 1:-1]
        - p[..., 1:-1, :-2]
        - p[..., 1:-1, 2:]
    )
    lap_rms = np.sqrt(np.square(lap).mean(axis=(-2, -1)))
    flat = ((dx[..., :-1, :] <= flat_delta) & (dy[..., :, :-1] <= flat_delta)).mean(axis=(-2, -1))
    concentration = np.minimum(
        dx.mean(axis=-2).max(axis=-1) / (gx + 0.1), dy.mean(axis=-1).max(axis=-1) / (gy + 0.1)
    )
    periodicity, peaked_periodicity = grid_repetition(dx, dy)
    return np.stack(
        [
            p.std(axis=(-2, -1)),
            gradient,
            lap_rms,
            lap_rms / (gradient + 0.1),
            flat,
            concentration,
            p.mean(axis=(-2, -1)),
            ((p <= 2) | (p >= 253)).mean(axis=(-2, -1)),
            periodicity,
            peaked_periodicity,
        ],
        axis=-1,
    ).astype(np.float32)


def region_layout(width: int, height: int, sizes: list[int], stride_fraction: float):
    boxes, groups = [(0, 0, width, height)], ["global"]
    for row in range(4):
        for col in range(4):
            box = (
                col * width // 4,
                row * height // 4,
                (col + 1) * width // 4,
                (row + 1) * height // 4,
            )
            if box[2] - box[0] >= 3 and box[3] - box[1] >= 3:
                boxes.append(box)
                groups.append("tile4x4")
    for size in sizes:
        if min(width, height) < size:
            continue
        # Finest windows cover the image; overlapping larger windows avoid grid-edge dilution.
        stride = max(min(sizes), round(size * stride_fraction))
        xs = sorted(set([*range(0, width - size + 1, stride), width - size]))
        ys = sorted(set([*range(0, height - size + 1, stride), height - size]))
        for y in ys:
            for x in xs:
                boxes.append((x, y, x + size, y + size))
                groups.append(f"dense{size}")
    return np.asarray(boxes, dtype=np.int32), groups


def measure_regions(
    gray: np.ndarray, boxes: np.ndarray, groups: list[str], flat_delta: float = 0.75
) -> np.ndarray:
    result = np.empty((len(boxes), len(METRICS)), dtype=np.float32)
    coarse = next((i for i, g in enumerate(groups) if g.startswith("dense")), len(boxes))
    for i in range(coarse):
        x0, y0, x1, y1 = boxes[i]
        result[i] = measure(gray[y0:y1, x0:x1], flat_delta)
    # Bound temporary patch arrays; no full-video pixel cache or all-window expansion.
    for start in range(coarse, len(boxes), 128):
        end = min(start + 128, len(boxes))
        # Batches can cross scales. Group by shape before stacking.
        for group in set(groups[start:end]):
            ids = [i for i in range(start, end) if groups[i] == group]
            patches = np.stack([gray[y0:y1, x0:x1] for x0, y0, x1, y1 in boxes[ids]])
            result[ids] = measure(patches, flat_delta)
    return result
