"""Hero artwork loading, obsidian vignette blending, and user replacement helpers."""

from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from src.ui.icon_assets import get_assets_dir, get_writable_assets_dir

logger = logging.getLogger(__name__)

OBSIDIAN_RGB = (20, 20, 19)  # #141413
CARD_RGB = (27, 26, 24)      # #1B1A18
GOLD_RIM = (212, 175, 90, 95)

SUPPORTED_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


def get_hero_storage_path() -> Path:
    """Canonical writable path where user-selected hero artwork is stored."""
    return get_writable_assets_dir() / "hero" / "hero_game.png"


def find_hero_image_path() -> Path | None:
    """Locate the highest-priority hero artwork (writable user dir first, bundled fallback)."""
    for base in (get_writable_assets_dir() / "hero", get_assets_dir() / "hero"):
        if not base.exists():
            continue
        for ext in SUPPORTED_EXTENSIONS:
            candidate = base / f"hero_game{ext}"
            if candidate.exists():
                return candidate
        # Allow any image dropped into assets/hero/ if hero_game.* isn't named explicitly.
        for item in sorted(base.iterdir()):
            if item.is_file() and item.suffix.lower() in SUPPORTED_EXTENSIONS:
                return item
    return None


def _apply_obsidian_blend(
    image: Image.Image,
    blend_rgb: tuple[int, int, int] = CARD_RGB,
) -> Image.Image:
    """Blend left and bottom edges smoothly into the dark obsidian card surface."""
    w, h = image.size
    rgba = image.convert("RGBA")

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = overlay.load()
    r, g, b = blend_rgb

    for y in range(h):
        bottom_t = max(0.0, (y - h * 0.60) / (h * 0.40))
        top_t = max(0.0, (h * 0.14 - y) / (h * 0.14))
        for x in range(w):
            left_t = max(0.0, (w * 0.46 - x) / (w * 0.46))
            right_t = max(0.0, (x - w * 0.90) / (w * 0.10))
            alpha = min(
                1.0,
                max(
                    (left_t ** 1.35) * 0.98,
                    (bottom_t ** 1.55) * 0.85,
                    (top_t ** 1.8) * 0.35,
                    (right_t ** 1.8) * 0.25,
                ),
            )
            px[x, y] = (r, g, b, int(alpha * 255))

    blended = Image.alpha_composite(rgba, overlay)

    # Subtle top-right hairline gold rim highlight
    draw = ImageDraw.Draw(blended)
    draw.line([(int(w * 0.42), 1), (w - 2, 1)], fill=GOLD_RIM, width=1)
    draw.line([(w - 2, 1), (w - 2, int(h * 0.48))], fill=GOLD_RIM, width=1)
    return blended


def load_blended_hero(
    target_size: tuple[int, int] = (560, 210),
    blend_rgb: tuple[int, int, int] = CARD_RGB,
) -> Image.Image:
    """Load, Lanczos-crop, and blend the hero artwork for the overview banner."""
    src_path = find_hero_image_path()
    w, h = target_size

    if src_path is not None:
        try:
            with Image.open(src_path) as raw:
                fitted = ImageOps.fit(
                    raw.convert("RGB"),
                    (w, h),
                    method=Image.Resampling.LANCZOS,
                    centering=(0.68, 0.45),
                )
            return _apply_obsidian_blend(fitted, blend_rgb=blend_rgb)
        except Exception as exc:
            logger.warning("Failed to load hero artwork %s: %s", src_path, exc)

    # Clean dark fallback if no file exists
    fallback = Image.new("RGBA", (w, h), (*blend_rgb, 255))
    draw = ImageDraw.Draw(fallback)
    draw.line([(int(w * 0.35), h - 24), (w - 28, 22)], fill=(212, 175, 90, 90), width=2)
    return fallback


def save_user_hero_artwork(source_path: str | Path) -> Path:
    """Convert and store a user-chosen image at assets/hero/hero_game.png."""
    src = Path(source_path)
    dest = get_hero_storage_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        # Cap ultra-large images while keeping crisp >=1280px fidelity.
        max_w, max_h = 2560, 1440
        if rgb.width > max_w or rgb.height > max_h:
            rgb.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        rgb.save(dest, format="PNG", optimize=True)
    logger.info("Saved custom hero artwork to %s", dest)
    return dest
