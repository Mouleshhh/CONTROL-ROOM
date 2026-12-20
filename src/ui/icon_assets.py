"""Runtime icon and asset lookup helpers for source and PyInstaller builds."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw

AlertLevel = Literal["normal", "warn", "crit"]

STATUS_DOT_COLORS: dict[AlertLevel, tuple[int, int, int, int]] = {
    "normal": (132, 174, 118, 255),  # Muted sage-emerald
    "warn": (212, 175, 90, 255),     # Kintsugi Gold #D4AF5A
    "crit": (201, 74, 74, 255),      # Muted crimson #C94A4A
}


def get_assets_dir() -> Path:
    """Resolve the bundled assets directory (source or PyInstaller _MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_assets = Path(sys._MEIPASS) / "assets"  # type: ignore[attr-defined]
        if meipass_assets.exists():
            return meipass_assets
    return Path(__file__).resolve().parents[2] / "assets"


def get_writable_assets_dir() -> Path:
    """Resolve the writable project assets directory (for user-supplied hero artwork)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidate = exe_dir.parent.parent / "assets"
        if candidate.exists():
            return candidate
        return exe_dir / "assets"
    return Path(__file__).resolve().parents[2] / "assets"


def get_ico_path() -> Path:
    """Return path to assets/control_room.ico."""
    return get_assets_dir() / "control_room.ico"


def get_logo_png_path() -> Path:
    """Return path to assets/control_room.png."""
    return get_assets_dir() / "control_room.png"


def load_tray_icon(level: AlertLevel = "normal", size: int = 64) -> Image.Image:
    """Load the custom CR icon and overlay a crisp status indicator dot."""
    png_path = get_logo_png_path()
    ico_path = get_ico_path()

    if png_path.exists():
        base = Image.open(png_path).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    elif ico_path.exists():
        base = Image.open(ico_path).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    else:
        base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(base)
        d.rounded_rectangle(
            (4, 4, size - 4, size - 4),
            radius=12,
            fill=(20, 20, 19, 255),
            outline=(212, 175, 90, 255),
            width=3,
        )

    draw = ImageDraw.Draw(base)
    r = max(5, size // 6)
    cx = size - r - 2
    cy = size - r - 2
    draw.ellipse((cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2), fill=(20, 20, 19, 255))
    draw.ellipse(
        (cx - r, cy - r, cx + r, cy + r),
        fill=STATUS_DOT_COLORS.get(level, STATUS_DOT_COLORS["normal"]),
    )
    return base
