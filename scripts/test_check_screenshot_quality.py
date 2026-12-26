import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

import check_screenshot_quality as c

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# Downscaled copies of Cirque's 1.0 blank macOS map and a good iPhone map.
MACOS = FIXTURES / "blank-map-macos-1.0.png"
IPHONE = FIXTURES / "good-map-iphone.png"


@unittest.skipIf(Image is None, "Pillow not installed")
class CheckerTests(unittest.TestCase):
    def blank_for(self, path, preset):
        img = Image.open(path)
        return c.is_blank_map(img, c.PRESETS[preset])

    def test_real_blank_macos_map_rejected(self):
        blank, reason, m = self.blank_for(MACOS, "framed-macos")
        print(f"macos/03-map.png: {m} -> {reason}")
        self.assertTrue(blank)

    def test_real_iphone_map_accepted(self):
        blank, reason, m = self.blank_for(IPHONE, "framed-ios")
        print(f"iphone-6-9/03-map.png: {m} -> {reason}")
        self.assertFalse(blank)

    def test_auto_preset_picks_macos_for_framed_size(self):
        self.assertEqual(c.auto_preset((2880, 1800)), "framed-macos")
        self.assertEqual(c.auto_preset((1320, 2868)), "raw-ios")

    def test_cli_exit_codes(self):
        self.assertEqual(c.main(["--preset", "framed-macos", str(MACOS)]), 1)
        self.assertEqual(c.main(["--preset", "framed-ios", str(IPHONE)]), 0)

    def test_solid_color_rejected(self):
        img = Image.new("RGB", (1000, 1000), (80, 80, 80))
        self.assertTrue(c.is_blank_map(img, c.PRESETS["raw-ios"])[0])

    def test_noisy_image_accepted(self):
        rnd = random.Random(1)
        img = Image.new("RGB", (400, 400))
        img.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(400 * 400)])
        self.assertFalse(c.is_blank_map(img, c.PRESETS["raw-ios"])[0])

    def test_mostly_flat_with_small_pins_rejected(self):
        img = Image.new("RGB", (1000, 1000), (80, 80, 80))
        for x in range(100, 160):
            for y in range(500, 540):
                img.putpixel((x, y), (255, 255, 255))
        self.assertTrue(c.is_blank_map(img, c.PRESETS["raw-ios"])[0])

    def test_smooth_gradient_accepted(self):
        img = Image.new("RGB", (1000, 1000))
        img.putdata([((x * 255) // 999, (y * 255) // 999, 128) for y in range(1000) for x in range(1000)])
        self.assertFalse(c.is_blank_map(img, c.PRESETS["raw-ios"])[0])

    def _dark_textured(self, noise):
        rnd = random.Random(3)
        img = Image.new("RGB", (400, 400))
        data = []
        for y in range(400):
            for x in range(400):
                base = 20 + (x + y) // 20  # dark gradient, 20..60
                n = rnd.randrange(-noise, noise + 1) if noise else 0
                v = max(0, base + n)
                data.append((v, v + 6, v + 2))
        img.putdata(data)
        return img

    def test_dark_textured_map_accepted(self):
        img = self._dark_textured(noise=12)
        blank, reason, m = c.is_blank_map(img, c.PRESETS["raw-ios"])
        self.assertFalse(blank, f"{reason} {m}")

    def test_flat_dark_map_rejected(self):
        img = Image.new("RGB", (400, 400), (30, 36, 32))
        self.assertTrue(c.is_blank_map(img, c.PRESETS["raw-ios"])[0])

    def test_stable_compare_cli(self):
        with tempfile.TemporaryDirectory() as d:
            a, b, blank = Path(d, "a.png"), Path(d, "b.png"), Path(d, "blank.png")
            rnd = random.Random(2)
            data = [tuple(rnd.randrange(256) for _ in range(3)) for _ in range(200 * 200)]
            img = Image.new("RGB", (200, 200))
            img.putdata(data)
            img.save(a)
            img.save(b)
            Image.new("RGB", (200, 200), (10, 10, 10)).save(blank)
            args = ["--preset", "raw-ios", "--stable"]
            self.assertEqual(c.main([*args, str(a), str(b)]), 0)
            self.assertEqual(c.main([*args, str(a), str(blank)]), 1)
            other = Image.new("RGB", (200, 200))
            other.putdata(data[::-1])
            other.save(b)
            self.assertEqual(c.main([*args, str(a), str(b)]), 1)

    def test_blank_screen_rejected_and_ui_accepted(self):
        self.assertTrue(c.is_blank_screen(Image.new("RGB", (660, 1434), (255, 255, 255)))[0])
        self.assertFalse(c.is_blank_screen(Image.open(IPHONE))[0])

    def test_sparse_list_screen_accepted(self):
        img = Image.new("RGB", (660, 1434), (242, 242, 247))
        for row in range(8):
            y = 200 + row * 120
            for x in range(40, 620):
                for dy in range(70):
                    img.putpixel((x, y + dy), (255, 255, 255))
            for x in range(70, 300):
                for dy in range(25, 45):
                    img.putpixel((x, y + dy), (20, 20, 20))
        self.assertFalse(c.is_blank_screen(img)[0])

    def test_asc_sizes(self):
        self.assertEqual(c.asc_display((1320, 2868)), "iPhone 6.9/6.7")
        self.assertEqual(c.asc_display((2752, 2064)), "iPad 13")
        self.assertEqual(c.asc_display((2880, 1800)), "Mac")
        self.assertIsNone(c.asc_display((1000, 1000)))

    def test_asc_cli(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d, "iphone-6-9", "01.png")
            good.parent.mkdir()
            Image.new("RGB", (1320, 2868), (1, 2, 3)).save(good)
            self.assertEqual(c.main(["--asc", d]), 0)
            Image.new("RGBA", (1320, 2868)).save(Path(d, "iphone-6-9", "02.png"))
            self.assertEqual(c.main(["--asc", d]), 1)
            Path(d, "iphone-6-9", "02.png").unlink()
            Image.new("RGB", (1300, 2800)).save(Path(d, "iphone-6-9", "03.png"))
            self.assertEqual(c.main(["--asc", d]), 1)


if __name__ == "__main__":
    unittest.main()
