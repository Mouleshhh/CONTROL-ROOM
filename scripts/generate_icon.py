"""Generate Obsidian & Kintsugi Gold multi-size assets/control_room.ico using Pillow."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = ROOT / "assets"
ICO_PATH = ASSETS_DIR / "control_room.ico"
PNG_PATH = ASSETS_DIR / "control_room.png"
SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

OBSIDIAN = (20, 20, 19, 255)
PANEL = (27, 26, 24, 255)
BORDER_MUTED = (58, 52, 38, 255)
GOLD_BRIGHT = (232, 201, 123, 255)
GOLD = (212, 175, 90, 255)
GOLD_DEEP = (138, 112, 54, 255)
IVORY = (243, 239, 230, 255)


def _hex_points(cx: float, cy: float, radius: float) -> list[tuple[float, float]]:
    return [
        (cx + radius * math.cos(math.radians(60 * i - 90)),
         cy + radius * math.sin(math.radians(60 * i - 90)))
        for i in range(6)
    ]


def render_emblem(size: int = 512) -> Image.Image:
    """Render the matte obsidian & kintsugi gold CR hexagon emblem."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = cy = size / 2.0
    s = size / 256.0

    # Outer obsidian shield with muted gold hairline
    outer = _hex_points(cx, cy, 118 * s)
    draw.polygon(outer, fill=PANEL)
    bw = max(1, int(5.5 * s))
    draw.line(outer + [outer[0]], fill=BORDER_MUTED, width=bw)
    for vx, vy in outer:
        r = bw / 2.0
        draw.ellipse((vx - r, vy - r, vx + r, vy + r), fill=BORDER_MUTED)

    # Inner matte charcoal face
    inner = _hex_points(cx, cy, 102 * s)
    draw.polygon(inner, fill=OBSIDIAN)

    # Kintsugi gold hexagon border (warm metallic shift around corners)
    hw = max(2, int(6.5 * s))
    seg_colors = [GOLD_BRIGHT, GOLD, GOLD_DEEP, GOLD_DEEP, GOLD, GOLD_BRIGHT]
    for i in range(6):
        draw.line([inner[i], inner[(i + 1) % 6]], fill=seg_colors[i], width=hw)
    for i, (vx, vy) in enumerate(inner):
        r = hw / 2.0 - 0.5
        draw.ellipse((vx - r, vy - r, vx + r, vy + r), fill=seg_colors[i])

    # Delicate kintsugi fracture lines in gold
    crack_w = max(1, int(2.2 * s))
    draw.line([(48 * s, 168 * s), (78 * s, 146 * s), (98 * s, 156 * s)], fill=(212, 175, 90, 140), width=crack_w)
    draw.line([(162 * s, 90 * s), (186 * s, 74 * s), (208 * s, 88 * s)], fill=(232, 201, 123, 140), width=crack_w)

    # Inner hairline telemetry ring + gold arcs
    ring_bbox = (cx - 67 * s, cy - 67 * s, cx + 67 * s, cy + 67 * s)
    draw.ellipse(ring_bbox, outline=(46, 42, 34, 255), width=max(1, int(4 * s)))
    draw.arc(ring_bbox, start=215, end=325, fill=GOLD_BRIGHT, width=max(2, int(6 * s)))
    draw.arc(ring_bbox, start=35, end=145, fill=GOLD_DEEP, width=max(2, int(5 * s)))

    # Crisp geometric "CR" monogram (ivory C, brushed gold R)
    stroke = max(3, int(11.5 * s))
    half = stroke / 2.0
    c_pts = [
        (117 * s, 101 * s),
        (93 * s, 101 * s),
        (82 * s, 112 * s),
        (82 * s, 144 * s),
        (93 * s, 155 * s),
        (117 * s, 155 * s),
    ]
    draw.line(c_pts, fill=IVORY, width=stroke, joint="curve")

    rx = 138 * s
    r_top = 101 * s
    r_mid = 130 * s
    r_bot = 155 * s
    draw.rectangle((rx - half, r_top - half, rx + half, r_bot + half), fill=GOLD)
    r_loop = [
        (rx, r_top),
        (165 * s, r_top),
        (174 * s, r_top + 9 * s),
        (174 * s, r_mid - 9 * s),
        (165 * s, r_mid),
        (rx, r_mid),
    ]
    draw.line(r_loop, fill=GOLD_BRIGHT, width=stroke, joint="curve")
    draw.line([(153 * s, r_mid), (175 * s, r_bot + half * 0.6)], fill=GOLD, width=stroke)

    # Subtle top & bottom horizontal gold ticks
    draw.rounded_rectangle((120 * s, 39 * s, 136 * s, 45 * s), radius=max(1, int(1.5 * s)), fill=GOLD_BRIGHT)
    draw.rounded_rectangle((120 * s, 211 * s, 136 * s, 217 * s), radius=max(1, int(1.5 * s)), fill=GOLD_DEEP)

    return img


def generate_icons() -> tuple[Path, Path]:
    """Save 256px PNG preview and multi-size ICO into assets/."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = render_emblem(512)
    master.resize((256, 256), Image.Resampling.LANCZOS).save(PNG_PATH, format="PNG")
    master.save(ICO_PATH, format="ICO", sizes=SIZES)
    return ICO_PATH, PNG_PATH


if __name__ == "__main__":
    ico, png = generate_icons()
    print(f"Generated {ico} and {png}")
