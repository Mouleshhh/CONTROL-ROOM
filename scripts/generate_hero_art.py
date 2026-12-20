"""Generate offline 1280x720 Obsidian & Kintsugi Gold placeholder hero artwork."""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
HERO_DIR = ROOT / "assets" / "hero"
HERO_PATH = HERO_DIR / "hero_game.png"

WIDTH, HEIGHT = 1280, 720


def _build_radial_bg() -> Image.Image:
    """Create a rich matte-obsidian canvas with a warm bronze ambient glow."""
    bg = Image.new("RGBA", (WIDTH, HEIGHT), (20, 20, 19, 255))
    glow = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)

    # Warm bronze-gold sculptural spotlight off-center right
    cx, cy = int(WIDTH * 0.68), int(HEIGHT * 0.44)
    for step in range(28, 0, -1):
        ratio = step / 28.0
        rx = int(520 * ratio)
        ry = int(420 * ratio)
        alpha = int(14 * (1.0 - ratio) ** 1.4)
        color = (212, 175, 90, alpha) if step < 16 else (120, 96, 48, alpha)
        gdraw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=color)

    # Secondary cool charcoal highlight
    gdraw.ellipse((int(WIDTH * 0.12), int(HEIGHT * 0.1), int(WIDTH * 0.72), int(HEIGHT * 0.9)), fill=(38, 35, 30, 36))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=38))
    return Image.alpha_composite(bg, glow)


def _draw_obsidian_facets(canvas: Image.Image) -> Image.Image:
    """Layer sculptural angular obsidian shards evoking luxury armor / ceramic plates."""
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    facets = [
        # Back dramatic monoliths
        ([(760, -20), (1320, -20), (1320, 480), (960, 340)], (26, 25, 22, 235), (58, 52, 38, 120)),
        ([(520, 740), (1080, 310), (1320, 420), (1320, 740)], (22, 21, 19, 240), (50, 45, 33, 130)),
        # Center-right sculptural armor crest silhouette
        ([(810, 80), (1035, 165), (975, 425), (725, 335)], (32, 30, 26, 248), (82, 72, 48, 150)),
        ([(1035, 165), (1210, 245), (1120, 560), (975, 425)], (24, 23, 20, 250), (66, 58, 40, 140)),
        ([(725, 335), (975, 425), (860, 660), (630, 550)], (20, 19, 17, 245), (60, 53, 36, 135)),
        # Left tapered blade-like shadow shard
        ([(480, 190), (810, 80), (725, 335), (555, 430)], (28, 26, 23, 220), (70, 61, 42, 110)),
        # Foreground floating bevel prism
        ([(890, 205), (1010, 255), (955, 450), (815, 380)], (36, 33, 28, 250), (118, 98, 56, 165)),
    ]
    for pts, fill, edge in facets:
        d.polygon(pts, fill=fill)
        d.line(pts + [pts[0]], fill=edge, width=2)

    return Image.alpha_composite(canvas, layer)


def _draw_astrolabe_arcs(canvas: Image.Image) -> Image.Image:
    """Add hairline golden geometric arcs for a refined editorial HUD feel."""
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = 915, 335

    for r, a_start, a_end, alpha, width in (
        (195, 195, 350, 95, 2),
        (248, 22, 155, 70, 1),
        (305, 145, 290, 55, 1),
        (360, -35, 95, 40, 1),
    ):
        bbox = (cx - r, cy - r, cx + r, cy + r)
        d.arc(bbox, start=a_start, end=a_end, fill=(212, 175, 90, alpha), width=width)

    # Subtle diagonal gold guide hairline
    d.line([(610, 640), (1210, 55)], fill=(212, 175, 90, 38), width=1)
    d.line([(720, 690), (1260, 165)], fill=(232, 201, 123, 26), width=1)
    # Minimal tick dots along key radius
    for deg in (210, 245, 280, 315):
        rad = math.radians(deg)
        px = cx + 195 * math.cos(rad)
        py = cy + 195 * math.sin(rad)
        d.ellipse((px - 3, py - 3, px + 3, py + 3), fill=(232, 201, 123, 180))

    return Image.alpha_composite(canvas, layer)


def _draw_kintsugi_veins(canvas: Image.Image) -> Image.Image:
    """Render branching molten kintsugi gold seams with soft amber luminescence."""
    veins = [
        # Primary diagonal fracture seam across sculptural crest
        [(565, 590), (655, 520), (725, 335), (815, 380), (955, 450), (1035, 165), (1165, 80), (1255, 12)],
        # Secondary fork downward right
        [(955, 450), (1015, 505), (1120, 560), (1185, 650), (1240, 710)],
        # Upper ridge seam
        [(725, 335), (675, 255), (760, 160), (810, 80), (885, 18)],
        # Fine hairline offshoots
        [(815, 380), (785, 465), (825, 540), (805, 625)],
        [(1035, 165), (1095, 210), (1210, 245), (1275, 232)],
        [(655, 520), (590, 490), (510, 508)],
    ]

    glow_layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow_layer)
    for path in veins:
        gdraw.line(path, fill=(212, 175, 90, 125), width=8, joint="curve")
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=9))

    core_layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(core_layer)
    for idx, path in enumerate(veins):
        w_outer = 4 if idx < 2 else 2
        w_inner = 2 if idx < 2 else 1
        cdraw.line(path, fill=(212, 175, 90, 235), width=w_outer, joint="curve")
        cdraw.line(path, fill=(248, 231, 178, 245), width=w_inner, joint="curve")

    out = Image.alpha_composite(canvas, glow_layer)
    return Image.alpha_composite(out, core_layer)


def _add_subtle_gold_dust_and_vignette(canvas: Image.Image) -> Image.Image:
    """Sprinkle restrained gold flecks and darken outer edges cleanly."""
    rng = random.Random(1585)
    dust = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(dust)
    for _ in range(95):
        x = rng.randint(480, WIDTH - 20)
        y = rng.randint(30, HEIGHT - 30)
        r = rng.choice((1, 1, 1, 2))
        alpha = rng.randint(40, 155)
        ddraw.ellipse((x - r, y - r, x + r, y + r), fill=(232, 201, 123, alpha))

    out = Image.alpha_composite(canvas, dust)

    # Smooth edge vignette blending into matte charcoal #141413
    vig = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    px = vig.load()
    for y in range(HEIGHT):
        ny = (y / HEIGHT) * 2.0 - 1.0
        bottom_fade = max(0.0, (y - HEIGHT * 0.62) / (HEIGHT * 0.38))
        for x in range(WIDTH):
            nx = (x / WIDTH) * 2.0 - 1.0
            left_fade = max(0.0, (WIDTH * 0.42 - x) / (WIDTH * 0.42))
            radial = max(0.0, math.sqrt((nx * 0.95) ** 2 + (ny * 1.05) ** 2) - 0.62)
            a = min(1.0, max(radial * 0.85, left_fade ** 1.35 * 0.96, bottom_fade ** 1.5 * 0.88))
            px[x, y] = (20, 20, 19, int(a * 255))

    return Image.alpha_composite(out, vig)


def generate_hero_art() -> Path:
    """Create assets/hero/hero_game.png and return its path."""
    HERO_DIR.mkdir(parents=True, exist_ok=True)
    img = _build_radial_bg()
    img = _draw_obsidian_facets(img)
    img = _draw_astrolabe_arcs(img)
    img = _draw_kintsugi_veins(img)
    img = _add_subtle_gold_dust_and_vignette(img)
    img.convert("RGB").save(HERO_PATH, format="PNG", optimize=True)
    return HERO_PATH


if __name__ == "__main__":
    path = generate_hero_art()
    print(f"Generated hero artwork: {path}")
