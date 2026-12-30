"""Thumbnails must show the whole photo. Needs ffmpeg: skipped without it, unless
REQUIRE_FFMPEG is set (as in CI). The tiled HEIC case also needs ffmpeg 7 or later."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.ffmpeg_utils import make_thumbnail

# 128x128, stored like an iPhone photo but as 2x2 tiles of 64px:
# red, green / blue, yellow.
TILED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tiled.heic")
W, H = 60, 40


@unittest.skipUnless(shutil.which("ffmpeg") or os.environ.get("REQUIRE_FFMPEG"),
                     "ffmpeg not installed")
class ThumbnailTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.out = os.path.join(self.dir, "thumb.ppm")

    def corners(self):
        """Which of red, green and blue are bright near each corner."""
        with open(self.out, "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"P6\n%d %d\n" % (W, H)), data[:20])
        pixels = data[-W * H * 3:]
        spots = [(x, y) for y in (5, H - 6) for x in (5, W - 6)]
        return ["".join(c for c, v in zip("rgb", pixels[(y * W + x) * 3:][:3]) if v > 128)
                for x, y in spots]

    def test_tiled_heic(self):
        info = subprocess.run(["ffmpeg", "-i", TILED], capture_output=True).stderr
        if b"Tile Grid" not in info:
            self.skipTest("this ffmpeg can't assemble tiled photos")
        self.assertTrue(make_thumbnail(TILED, W, H, self.out))
        self.assertEqual(self.corners(), ["r", "g", "b", "rg"])

    def test_heic_name_without_tiles(self):
        photo = os.path.join(self.dir, "plain.heic")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64",
                        "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", photo], check=True)
        self.assertTrue(make_thumbnail(photo, W, H, self.out))
        self.assertEqual(self.corners(), ["r"] * 4)

    def test_unreadable_file(self):
        bad = os.path.join(self.dir, "bad.jpg")
        open(bad, "wb").close()
        self.assertFalse(make_thumbnail(bad, W, H, self.out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
