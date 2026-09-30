"""Generate MinerU Desktop application icons (deterministic, no font dependency).

Usage:
    .venv/bin/python desktop/tools/make_icons.py

Outputs into desktop/src-tauri/icons/:
    32x32.png, 128x128.png, 128x128@2x.png, 512.png, icon.ico, icon.icns
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

TOP_COLOR = (79, 70, 229)      # indigo-600
BOTTOM_COLOR = (30, 41, 59)    # slate-800
STROKE_COLOR = (255, 255, 255)
LINE_COLOR = (165, 180, 252)   # indigo-300


def make_base(size: int) -> Image.Image:
    """Render the icon at `size` pixels (power-of-two canvas)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Vertical gradient background.
    for y in range(size):
        t = y / max(size - 1, 1)
        color = tuple(int(TOP_COLOR[i] + (BOTTOM_COLOR[i] - TOP_COLOR[i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color + (255,))

    # Rounded-corner mask.
    radius = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    img.putalpha(mask)

    # Letter "M" (thick strokes).
    w = max(int(size * 0.09), 2)
    left = int(size * 0.30)
    right = int(size * 0.70)
    top = int(size * 0.30)
    bottom = int(size * 0.60)
    mid_x = size // 2
    mid_y = int(size * 0.50)
    draw.line([(left, bottom), (left, top)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(left, top), (mid_x, mid_y)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(mid_x, mid_y), (right, top)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(right, top), (right, bottom)], fill=STROKE_COLOR + (255,), width=w, joint="curve")

    # Document text lines.
    line_h = max(int(size * 0.035), 2)
    line_w = int(size * 0.50)
    x0 = (size - line_w) // 2
    for i, y in enumerate((int(size * 0.68), int(size * 0.76), int(size * 0.84))):
        width = line_w if i < 2 else int(line_w * 0.6)
        draw.rounded_rectangle([x0, y, x0 + width, y + line_h], radius=line_h // 2, fill=LINE_COLOR + (255,))
    return img


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    sizes = {
        "32x32.png": 32,
        "128x128.png": 128,
        "128x128@2x.png": 256,
        "512.png": 512,
    }
    for name, size in sizes.items():
        make_base(size).save(OUT_DIR / name)
        print(f"wrote {name}")

    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    make_base(256).save(OUT_DIR / "icon.ico", format="ICO", sizes=[(s, s) for s in ico_sizes])
    print("wrote icon.ico")

    icns_sizes = [16, 32, 64, 128, 256, 512, 1024]
    make_base(1024).save(OUT_DIR / "icon.icns", format="ICNS")
    print("wrote icon.icns")


if __name__ == "__main__":
    main()
