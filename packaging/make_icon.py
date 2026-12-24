#!/usr/bin/env python3
"""Generate the YouTube University logo and Windows icon.

The logo is a red play button wearing a graduation cap (mortarboard with a
gold tassel).  It is drawn procedurally at a high resolution and downsampled
so every size stays crisp.

Outputs (in packaging/assets/):
  app.ico        multi-resolution Windows icon (16 ... 256 px) for the exe,
                 installer, shortcuts and the app window
  logo.png       512 px master for the README
  logo-64.png    64 px image shown in the app header

Run from anywhere:  python packaging/make_icon.py
Requires Pillow (build-time only, not needed at runtime).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ASSETS = Path(__file__).resolve().parent / "assets"
OUT_ICO = ASSETS / "app.ico"
OUT_PNG = ASSETS / "logo.png"
OUT_PNG_SMALL = ASSETS / "logo-64.png"

ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
MASTER_SIZE = 1024  # rendered at this size, then downsampled

# Palette
RED_TOP = "#ff6367"
RED_BOTTOM = "#c9242c"
WHITE = "#ffffff"
CAP_FACE_TOP = "#4b5f8a"
CAP_FACE_BOTTOM = "#2a3650"
CAP_RIM = "#8096c4"
CAP_SIDE = "#182136"
CAP_BAND = "#26324c"
GOLD_TOP = "#ffd768"
GOLD_BOTTOM = "#e9a91f"
GOLD_BAND = "#c4871a"


def _mask(size: int) -> Image.Image:
    return Image.new("L", (size, size), 0)


def _vgradient(size: int, top: str, bottom: str) -> Image.Image:
    """Vertical gradient image (top colour -> bottom colour)."""
    grad = ImageOps.colorize(Image.linear_gradient("L"), top, bottom).convert("RGBA")
    return grad.resize((size, size), Image.BICUBIC)


def _fill(size: int, mask: Image.Image, top: str, bottom: str | None = None) -> Image.Image:
    """Return a transparent layer containing a gradient clipped to ``mask``."""
    grad = _vgradient(size, top, bottom or top)
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    layer.paste(grad, (0, 0), mask)
    return layer


def _rounded_mask(size: int, box: tuple[float, float, float, float], radius: float) -> Image.Image:
    mask = _mask(size)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    return mask


def _soft_corners(mask: Image.Image, radius: float) -> Image.Image:
    """Round the corners of a hard-edged polygon mask (blur + threshold)."""
    if radius < 1:
        return mask
    blurred = mask.filter(ImageFilter.GaussianBlur(radius))
    return blurred.point(lambda v: 255 if v >= 128 else 0)


def render(size: int = MASTER_SIZE) -> Image.Image:
    """Render the 'play button wearing a graduation cap' logo at ``size`` px."""
    s = float(size)
    u = lambda v: v * s  # unit (0..1) -> pixels

    # ------------------------------------------------------------------
    # 1. Red play button (rounded rectangle with a soft top gloss)
    # ------------------------------------------------------------------
    button_mask = _rounded_mask(
        size, (u(0.115), u(0.405), u(0.885), u(0.915)), radius=u(0.135)
    )
    logo = _fill(size, button_mask, RED_TOP, RED_BOTTOM)

    # gloss: soft white highlight across the upper part of the button, clipped to it
    gloss = _mask(size)
    ImageDraw.Draw(gloss).ellipse((u(0.17), u(0.35), u(0.83), u(0.70)), fill=64)
    gloss = gloss.filter(ImageFilter.GaussianBlur(u(0.06)))
    gloss = ImageChops.multiply(gloss, button_mask)
    gloss_layer = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    gloss_layer.putalpha(gloss)
    logo = Image.alpha_composite(logo, gloss_layer)

    # white play triangle with rounded corners
    tri = _mask(size)
    ImageDraw.Draw(tri).polygon(
        [(u(0.412), u(0.553)), (u(0.412), u(0.767)), (u(0.632), u(0.660))], fill=255
    )
    tri = _soft_corners(tri, u(0.020))
    # subtle shadow under the triangle so it lifts off the red
    shadow = tri.filter(ImageFilter.GaussianBlur(u(0.012)))
    shadow_layer = Image.new("RGBA", (size, size), (90, 8, 14, 0))
    shadow_layer.putalpha(shadow.point(lambda v: int(v * 0.35)))
    logo = Image.alpha_composite(logo, _shift(shadow_layer, size, 0, int(u(0.012))))
    logo = Image.alpha_composite(logo, _fill(size, tri, WHITE))

    # ------------------------------------------------------------------
    # 2. Graduation cap (drawn separately, then perched on the button)
    # ------------------------------------------------------------------
    cap = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 2a. skull cap: the part that hugs the button, peeking out below the board
    skull_mask = _rounded_mask(size, (u(0.365), u(0.315), u(0.635), u(0.505)), radius=u(0.085))
    skull = _fill(size, skull_mask, CAP_BAND, "#1d2740")
    cap = Image.alpha_composite(cap, skull)

    # 2b. board thickness (dark under-edge, shifted down slightly)
    dx, dy = 0.0, 0.050
    board = [(u(0.150), u(0.270)), (u(0.500), u(0.100)), (u(0.850), u(0.270)), (u(0.500), u(0.440))]
    under_mask = _mask(size)
    ImageDraw.Draw(under_mask).polygon([(x + u(dx), y + u(dy)) for x, y in board], fill=255)
    under_layer = _fill(size, under_mask, CAP_SIDE)
    # round the lower point of the thickness a little
    cap = Image.alpha_composite(cap, under_layer)

    # 2c. board top face (gradient + light rim so it stands out on dark headers)
    board_mask = _mask(size)
    ImageDraw.Draw(board_mask).polygon(board, fill=255)
    face = _fill(size, board_mask, CAP_FACE_TOP, CAP_FACE_BOTTOM)
    # discard anything outside the mask (outline is drawn on its own layer)
    face.putalpha(ImageChops.multiply(face.getchannel("A"), board_mask))
    cap = Image.alpha_composite(cap, face)

    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(rim).line(board + [board[0]], fill=CAP_RIM, width=int(u(0.010)), joint="curve")
    rim.putalpha(ImageChops.multiply(rim.getchannel("A"), board_mask))
    cap = Image.alpha_composite(cap, rim)

    # 2d. tassel: button at the centre, cord to the right corner, drop + fringe
    tassel = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    cord_mask = _mask(size)
    cd = ImageDraw.Draw(cord_mask)
    cord_pts = [(u(0.500), u(0.270)), (u(0.660), u(0.302)), (u(0.850), u(0.272)), (u(0.850), u(0.405))]
    cd.line(cord_pts, fill=255, width=int(u(0.022)), joint="curve")
    knob_r = 0.036
    cd.ellipse((u(0.500 - knob_r), u(0.270 - knob_r), u(0.500 + knob_r), u(0.270 + knob_r)), fill=255)
    body_mask = _rounded_mask(size, (u(0.812), u(0.395), u(0.888), u(0.575)), radius=u(0.030))
    cord_mask = ImageChops.lighter(cord_mask, body_mask)
    tassel = Image.alpha_composite(tassel, _fill(size, cord_mask, GOLD_TOP, GOLD_BOTTOM))

    band_mask = _mask(size)
    ImageDraw.Draw(band_mask).rounded_rectangle(
        (u(0.812), u(0.398), u(0.888), u(0.432)), radius=u(0.014), fill=255
    )
    band_mask = ImageChops.multiply(band_mask, body_mask)
    tassel = Image.alpha_composite(tassel, _fill(size, band_mask, GOLD_BAND))

    cap = Image.alpha_composite(cap, tassel)

    # 2e. perch the cap on the button: a hint of shadow underneath sells the fit
    cap_shadow = cap.getchannel("A").filter(ImageFilter.GaussianBlur(u(0.018)))
    cap_shadow_layer = Image.new("RGBA", (size, size), (70, 6, 10, 0))
    cap_shadow_layer.putalpha(cap_shadow.point(lambda v: int(v * 0.40)))
    logo = Image.alpha_composite(logo, _shift(cap_shadow_layer, size, 0, int(u(0.022))))
    logo = Image.alpha_composite(logo, cap)
    return logo


def _shift(layer: Image.Image, size: int, dx: int, dy: int) -> Image.Image:
    """Return ``layer`` shifted by (dx, dy) on a transparent canvas of ``size``."""
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.alpha_composite(layer, (dx, dy))
    return out


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    master = render(MASTER_SIZE)

    # Master PNG for README / docs
    master.resize((512, 512), Image.LANCZOS).save(OUT_PNG, format="PNG", optimize=True)

    # Small PNG for the Tkinter header
    master.resize((64, 64), Image.LANCZOS).save(OUT_PNG_SMALL, format="PNG", optimize=True)

    # Multi-resolution ICO: downsample the master for each size and embed them all
    frames = [master.resize(sz, Image.LANCZOS) for sz in ICON_SIZES]
    largest = frames[-1]
    rest = frames[:-1]
    try:
        largest.save(OUT_ICO, format="ICO", sizes=ICON_SIZES, append_images=rest)
    except TypeError:  # very old Pillow without append_images for ICO
        largest.save(OUT_ICO, format="ICO", sizes=ICON_SIZES)

    print(f"wrote {OUT_ICO}")
    print(f"wrote {OUT_PNG}")
    print(f"wrote {OUT_PNG_SMALL}")


if __name__ == "__main__":
    main()
