"""Extract adaptive accent and scrim colors from hero artwork using Pillow."""

from __future__ import annotations

import colorsys
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PIL import Image

logger = logging.getLogger(__name__)

# Clean dark-samurai fallback for monochrome or missing artwork.
FALLBACK_ACCENT_RGB = (230, 57, 70)   # #E63946 Crimson
FALLBACK_TINT_RGB = (13, 17, 26)      # #0D111A Obsidian


@dataclass(frozen=True)
class AdaptiveTheme:
    """CSS color tokens derived dynamically from the active hero image."""

    accent: str
    accent_hover: str
    accent_soft: str
    accent_glow: str
    border_glow: str
    bg_tint: str
    bg_scrim: str
    bg_scrim_focus: str
    fallback_used: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _hsv_to_rgb255(h: float, s: float, v: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def _build_theme(
    accent_rgb: tuple[int, int, int],
    tint_rgb: tuple[int, int, int],
    *,
    fallback_used: bool,
) -> AdaptiveTheme:
    ah, sat, val = colorsys.rgb_to_hsv(accent_rgb[0] / 255.0, accent_rgb[1] / 255.0, accent_rgb[2] / 255.0)
    # Keep accent vibrant and legible over frosted dark glass.
    vivid_rgb = _hsv_to_rgb255(ah, max(0.52, min(0.88, sat)), max(0.76, min(0.95, val)))
    hover_rgb = _hsv_to_rgb255(ah, max(0.38, min(0.80, sat * 0.88)), min(1.0, max(0.88, val + 0.12)))

    tr, tg, tb = tint_rgb
    ar, ag, ab = vivid_rgb

    return AdaptiveTheme(
        accent=_rgb_to_hex(vivid_rgb),
        accent_hover=_rgb_to_hex(hover_rgb),
        accent_soft=f"rgba({ar}, {ag}, {ab}, 0.18)",
        accent_glow=f"rgba({ar}, {ag}, {ab}, 0.42)",
        border_glow=f"rgba({ar}, {ag}, {ab}, 0.68)",
        bg_tint=_rgb_to_hex(tint_rgb),
        bg_scrim=(
            f"linear-gradient(135deg, rgba({tr}, {tg}, {tb}, 0.72) 0%, "
            f"rgba({tr}, {tg}, {tb}, 0.36) 52%, rgba({tr}, {tg}, {tb}, 0.64) 100%)"
        ),
        bg_scrim_focus=f"rgba({tr}, {tg}, {tb}, 0.48)",
        fallback_used=fallback_used,
    )


def extract_theme_from_image(image_path: Path | None) -> AdaptiveTheme:
    """Analyze a hero image and return adaptive Obsidian + Accent CSS variables."""
    if image_path is None or not image_path.exists():
        return _build_theme(FALLBACK_ACCENT_RGB, FALLBACK_TINT_RGB, fallback_used=True)

    try:
        with Image.open(image_path) as raw:
            sample = raw.convert("RGB")
            sample.thumbnail((160, 90), Image.Resampling.BILINEAR)
            pixels = list(sample.getdata())
    except Exception as exc:
        logger.warning("Theme extraction failed for %s: %s", image_path, exc)
        return _build_theme(FALLBACK_ACCENT_RGB, FALLBACK_TINT_RGB, fallback_used=True)

    # 24 hue buckets (15° each) weighted by saturation * value
    bucket_weights = [0.0] * 24
    bucket_sums: list[list[float]] = [[0.0, 0.0, 0.0] for _ in range(24)]
    dark_sum = [0.0, 0.0, 0.0]
    dark_count = 0
    chromatic_pixels = 0

    for r, g, b in pixels:
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        h, s, v = colorsys.rgb_to_hsv(rf, gf, bf)

        # Accumulate dominant dark mood tint
        if 0.04 <= v <= 0.38:
            dark_sum[0] += r
            dark_sum[1] += g
            dark_sum[2] += b
            dark_count += 1

        # Ignore near-black, near-white, and desaturated grays for accent extraction.
        if v < 0.20 or v > 0.95 or s < 0.22:
            continue

        chromatic_pixels += 1
        weight = (s ** 1.4) * (v ** 0.9)
        idx = int(h * 24) % 24
        bucket_weights[idx] += weight
        bucket_sums[idx][0] += r * weight
        bucket_sums[idx][1] += g * weight
        bucket_sums[idx][2] += b * weight

    # Compute deep obsidian tint capped low so white text always pops cleanly.
    if dark_count > 10:
        tr = max(8, min(28, int(dark_sum[0] / dark_count * 0.45)))
        tg = max(8, min(26, int(dark_sum[1] / dark_count * 0.45)))
        tb = max(10, min(32, int(dark_sum[2] / dark_count * 0.45)))
        tint_rgb = (tr, tg, tb)
    else:
        tint_rgb = FALLBACK_TINT_RGB

    # Near-monochrome image -> clean Crimson/Obsidian fallback
    if len(pixels) == 0 or (chromatic_pixels / len(pixels)) < 0.02:
        return _build_theme(FALLBACK_ACCENT_RGB, tint_rgb, fallback_used=True)

    best_idx = max(range(24), key=lambda i: bucket_weights[i])
    w = bucket_weights[best_idx]
    if w <= 0.0:
        return _build_theme(FALLBACK_ACCENT_RGB, tint_rgb, fallback_used=True)

    ar = int(round(bucket_sums[best_idx][0] / w))
    ag = int(round(bucket_sums[best_idx][1] / w))
    ab = int(round(bucket_sums[best_idx][2] / w))
    return _build_theme((ar, ag, ab), tint_rgb, fallback_used=False)
