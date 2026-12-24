#!/usr/bin/env python3
"""Generate packaging/assets/app.ico (multi-resolution Windows icon).

Run from anywhere:  python packaging/make_icon.py
Requires Pillow (only needed to (re)generate the icon, not at runtime).
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets" / "app.ico"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def render(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # dark rounded tile
    margin = size * 0.04
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin], radius=size * 0.22, fill=(19, 22, 28, 255)
    )
    # red "play button" panel
    pad = size * 0.19
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad], radius=size * 0.13, fill=(229, 72, 77, 255)
    )
    # white play triangle
    cx, cy = size * 0.52, size * 0.5
    half_h = size * 0.155
    left = size * 0.42
    right = size * 0.66
    draw.polygon([(left, cy - half_h), (left, cy + half_h), (right, cy)], fill=(255, 255, 255, 255))
    return img


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    render(256).save(OUT, format="ICO", sizes=SIZES)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
