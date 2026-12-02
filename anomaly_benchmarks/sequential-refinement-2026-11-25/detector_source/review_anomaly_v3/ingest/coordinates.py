from review_anomaly_v3.schemas.models import Box


def crop_to_source(box: Box, crop: Box) -> Box:
    """Map normalized crop coordinates back to the original displayed image."""
    width, height = crop.x_max - crop.x_min, crop.y_max - crop.y_min
    return Box(
        x_min=crop.x_min + box.x_min * width,
        y_min=crop.y_min + box.y_min * height,
        x_max=crop.x_min + box.x_max * width,
        y_max=crop.y_min + box.y_max * height,
    )


def rotate_box_ccw(box: Box, degrees: int) -> Box:
    if degrees % 90:
        raise ValueError("Only orthogonal rotations are supported")
    points = [(box.x_min, box.y_min), (box.x_max, box.y_max)]
    for _ in range((degrees % 360) // 90):
        points = [(y, 1 - x) for x, y in points]
    return Box(
        x_min=min(p[0] for p in points),
        y_min=min(p[1] for p in points),
        x_max=max(p[0] for p in points),
        y_max=max(p[1] for p in points),
    )
