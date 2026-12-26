import json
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

import check_screenshot_quality as quality
import frame_asc_screenshots as framer

EXAMPLE = Path(__file__).resolve().parent / "screenshots.example.json"


def noisy(size, seed):
    rnd = random.Random(seed)
    small = Image.new("RGB", (size[0] // 8, size[1] // 8))
    small.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(small.width * small.height)])
    return small.resize(size)


class SelfTest(unittest.TestCase):
    def test_self_test_all_targets(self):
        spec = framer.load_spec(EXAMPLE)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(framer.run_self_test(spec, Path(d), list(spec["targets"])), 0)


@unittest.skipIf(Image is None, "Pillow not installed")
class FrameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.raw = self.root / "raw"
        self.out = self.root / "out"
        sizes = {"iphone-6-9": (660, 1434), "ipad-13": (1032, 1376), "macos": (1440, 900)}
        spec = framer.load_spec(EXAMPLE)
        for key, target in spec["targets"].items():
            for slide in framer.slides_for_target(spec["slides"], target):
                path = self.raw / key / slide["filename"]
                path.parent.mkdir(parents=True, exist_ok=True)
                noisy(sizes[key], hash(path.name) & 0xFFFF).save(path)

    def tearDown(self):
        self.tmp.cleanup()

    def run_framer(self, *extra):
        return framer.main(["--spec", str(EXAMPLE), "--input-dir", str(self.raw), "--output-dir", str(self.out), *extra])

    def test_frames_every_target_at_asc_size(self):
        self.assertEqual(self.run_framer(), 0)
        pngs = sorted(self.out.rglob("*.png"))
        self.assertEqual(len(pngs), 5)  # macos carries one slide
        self.assertTrue(quality.check_asc([self.out]))

    def test_missing_capture_fails(self):
        (self.raw / "ipad-13" / "02-map.png").unlink()
        self.assertEqual(self.run_framer(), 1)

    def test_blank_capture_fails(self):
        Image.new("RGB", (660, 1434), (255, 255, 255)).save(self.raw / "iphone-6-9" / "01-home.png")
        self.assertEqual(self.run_framer(), 1)
        self.assertEqual(self.run_framer("--skip-quality-check"), 0)

    def test_spec_relative_dirs(self):
        spec = json.loads(EXAMPLE.read_text())
        spec["raw_dir"], spec["output_dir"] = "raw", "framed"
        path = self.root / "screenshots.json"
        path.write_text(json.dumps(spec))
        self.assertEqual(framer.main(["--spec", str(path)]), 0)
        self.assertEqual(len(list((self.root / "framed").rglob("*.png"))), 5)


if __name__ == "__main__":
    unittest.main()
