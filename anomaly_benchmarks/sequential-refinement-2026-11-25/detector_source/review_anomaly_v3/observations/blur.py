"""Positive low-pass evidence for additional candidates, never a normality verdict."""

import numpy as np
from PIL import Image, ImageFilter

BLUR_FIT_POLICY = {
    "version": "native-blur-fit-v1",
    "radii_px": [2, 4, 8],
    "interior_trim_px": 8,
    "max_mae": 3.0,
    "max_mae_ratio": 0.35,
    "min_original_mae": 5.0,
    "min_correlation": 0.80,
    "min_std": 1.0,
    "context_margin_px": 48,
    "context_exclusion_margin_px": 32,
    "reference_selection": "two_outermost_joint_supports_per_side_without_retry",
}


def blur_fit(current, reference):
    """Compare native aligned crops against explicit blur hypotheses.

    Filtering is only a hypothesis test; stored native measurements are untouched.
    Trim the crop boundary where a cropped blur lacks neighboring source pixels.
    Constant replacements cannot pass a residual-pattern correlation requirement.
    """
    if current.shape != reference.shape or min(current.shape) < 32:
        raise ValueError("Blur fit needs equally sized native crops of at least 32 pixels")
    policy = BLUR_FIT_POLICY
    trim = policy["interior_trim_px"]
    a = current[trim:-trim, trim:-trim].astype(float)
    original = reference[trim:-trim, trim:-trim].astype(float)
    raw_mae = float(np.abs(a - original).mean())
    hypotheses = []
    for radius in policy["radii_px"]:
        b = np.asarray(Image.fromarray(reference).filter(ImageFilter.GaussianBlur(radius)))[
            trim:-trim, trim:-trim
        ].astype(float)
        mae = float(np.abs(a - b).mean())
        std_a, std_b = float(a.std()), float(b.std())
        correlation = (
            float(np.mean((a - a.mean()) * (b - b.mean())) / (std_a * std_b))
            if min(std_a, std_b) >= policy["min_std"]
            else 0.0
        )
        ratio = mae / max(raw_mae, 0.1)
        hypotheses.append(
            {
                "radius_px": radius,
                "mae": mae,
                "mae_ratio": ratio,
                "correlation": correlation,
                "current_std": std_a,
                "hypothesis_std": std_b,
                "supported": bool(
                    raw_mae >= policy["min_original_mae"]
                    and mae <= policy["max_mae"]
                    and ratio <= policy["max_mae_ratio"]
                    and correlation >= policy["min_correlation"]
                ),
            }
        )
    return {
        "supported": any(h["supported"] for h in hypotheses),
        "original_mae": raw_mae,
        "hypotheses": hypotheses,
    }
