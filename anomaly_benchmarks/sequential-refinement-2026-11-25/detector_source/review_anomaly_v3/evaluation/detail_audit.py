"""Offline explanation of local detail candidates, never a detector input or filter."""

from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from review_anomaly_v3.candidates.visual_support import explain_peak, joint_votes  # noqa: F401
from review_anomaly_v3.io import sha256_file
from review_anomaly_v3.observations.visual import measure


def decode_samples(path, source, z, requested):
    """Decode exact stored frame indices; validate actual PTS and display orientation."""
    wanted = {int(z["frame_indices"][j]): int(j) for j in requested}
    frames = {}
    with av.open(str(path)) as container:
        for index, frame in enumerate(
            container.decode(container.streams[source.video_stream_index])
        ):
            if index not in wanted:
                continue
            j = wanted[index]
            if frame.pts is None or frame.time_base is None:
                raise ValueError("Audit source has no PTS")
            t = float(frame.pts * frame.time_base) - source.video_origin_sec
            if abs(t - float(z["times_sec"][j])) > 1e-7:
                raise ValueError("Decoded PTS differs from saved observations")
            image = frame.to_image()
            if source.rotation_ccw_deg:
                image = image.rotate(source.rotation_ccw_deg, expand=True)
            if image.size != (source.display_width, source.display_height):
                raise ValueError("Audit display dimensions differ")
            frames[j] = image
            if len(frames) == len(wanted):
                break
    if len(frames) != len(wanted):
        raise ValueError("Some requested audit frames could not be decoded")
    return frames


def save_sheet(path: Path, frames, samples, times, box, peak, title):
    """Annotated display only; unmodified native-size ROI PNGs are saved separately."""
    sheet = Image.new("RGB", (320 * len(samples), 710), "#222222")
    draw = ImageDraw.Draw(sheet)
    for k, j in enumerate(samples):
        source = frames[j]
        context = source.copy()
        ImageDraw.Draw(context).rectangle(box, outline="red", width=5)
        context.thumbnail((300, 400))
        sheet.paste(context, (k * 320 + (320 - context.width) // 2, 30))
        b = [max(0, box[0] - 80), max(0, box[1] - 80)]
        b += [min(source.width, box[2] + 80), min(source.height, box[3] + 80)]
        crop = source.crop(b)
        ImageDraw.Draw(crop).rectangle(
            [box[0] - b[0], box[1] - b[1], box[2] - b[0] - 1, box[3] - b[1] - 1],
            outline="red",
        )
        crop.thumbnail((300, 230))
        sheet.paste(crop, (k * 320 + (320 - crop.width) // 2, 440))
        draw.text((k * 320 + 8, 8), f"{times[j]:.4f}s sample={j}" + (" PEAK" if j == peak else ""))
    draw.text((8, 680), title)
    draw.text((8, 695), "Preview scaled; red box is fixed screen coordinates, NOT an object track.")
    sheet.save(path, quality=88)


def export_event(root, frames, z, explanation, cfg):
    root.mkdir(parents=True, exist_ok=False)
    e = explanation["event"]
    refs = [r["sample"] for r in explanation["reference_frames"]]
    requested = sorted(set(refs + explanation["trajectory_samples"]))
    files = []
    # Verify stored window metrics against freshly decoded native pixels, not previews.
    for j in refs:
        gray = np.asarray(frames[j].convert("L"), dtype=np.float32)
        for w in explanation["windows"]:
            x0, y0, x1, y1 = w["box_px"]
            measured = measure(gray[y0:y1, x0:x1], cfg.flat_delta)
            np.testing.assert_allclose(
                measured, z["metrics"][j, w["region_index"]], rtol=2e-5, atol=2e-5
            )
    for j in requested:
        name = f"sample-{j:04d}-native-roi.png"
        frames[j].crop(e["box_px"]).save(root / name)
        files.append({"path": name, "sha256": sha256_file(root / name), "sample": j})
    for name, samples in (
        ("references.jpg", refs),
        ("trajectory.jpg", explanation["trajectory_samples"]),
    ):
        save_sheet(
            root / name, frames, samples, z["times_sec"], e["box_px"], e["peak_sample"], e["id"]
        )
        files.append({"path": name, "sha256": sha256_file(root / name)})
    return {"files": files, "native_window_measurements_verified": True}
