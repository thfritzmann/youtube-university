"""Branding assets: the app icon and the header logo (red play button wearing a graduation cap).

These tests avoid Pillow so they run with the runtime requirements only; the
ICO/PNG headers are parsed directly.
"""

from __future__ import annotations

import struct
import unittest

from youtube_university import gui

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def ico_sizes(data: bytes) -> list[tuple[int, int]]:
    """Return the (width, height) of every image stored in an ICO file."""
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert reserved == 0 and kind == 1, "not an ICO file"
    sizes = []
    for index in range(count):
        width, height = struct.unpack_from("<BB", data, 6 + index * 16)
        sizes.append((width or 256, height or 256))
    return sizes


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == PNG_SIGNATURE, "not a PNG file"
    return struct.unpack_from(">II", data, 16)


class BrandingAssetTests(unittest.TestCase):
    def test_assets_are_found_in_a_source_checkout(self) -> None:
        for name in ("app.ico", "logo.png", "logo-64.png"):
            path = gui._asset_path(name)
            self.assertIsNotNone(path, f"{name} should be resolvable")
            self.assertTrue(path.exists())
        self.assertIsNone(gui._asset_path("does-not-exist.png"))

    def test_icon_contains_all_window_sizes(self) -> None:
        ico = gui._asset_path("app.ico")
        assert ico is not None
        sizes = ico_sizes(ico.read_bytes())
        for expected in ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)):
            self.assertIn(expected, sizes)

    def test_logo_pngs_are_square_rgba(self) -> None:
        master = gui._asset_path("logo.png")
        small = gui._asset_path("logo-64.png")
        assert master is not None and small is not None
        data = master.read_bytes()
        self.assertEqual(png_size(data), (512, 512))
        # colour type 6 = truecolour with alpha (transparent background)
        self.assertEqual(data[25], 6)
        self.assertEqual(png_size(small.read_bytes()), (64, 64))

    def test_logo_is_mostly_red_button_with_dark_cap_on_top(self) -> None:
        """Sanity check the composition: red button below, cap above, transparent corners."""
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed (build-time dependency only)")
        logo = Image.open(gui._asset_path("logo.png")).convert("RGBA")
        w, h = logo.size
        # top-left corner is transparent
        self.assertEqual(logo.getpixel((int(w * 0.08), int(h * 0.08)))[3], 0)
        # bottom centre: red play button
        r, g, b, a = logo.getpixel((int(w * 0.50), int(h * 0.80)))
        self.assertGreater(r, 150)
        self.assertLess(g, 90)
        self.assertLess(b, 90)
        self.assertGreater(a, 200)
        # top centre: dark cap board
        r, g, b, a = logo.getpixel((int(w * 0.50), int(h * 0.19)))
        self.assertLess(r, 110)
        self.assertLess(g, 130)
        self.assertGreater(b, 50)
        self.assertGreater(a, 200)
        # right side of the cap: gold tassel cord
        r, g, b, a = logo.getpixel((int(w * 0.66), int(h * 0.295)))
        self.assertGreater(r, 180)
        self.assertGreater(g, 130)
        self.assertLess(b, 120)


if __name__ == "__main__":
    unittest.main()
