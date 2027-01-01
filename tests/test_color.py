"""Tests that photos, SDR video and HDR video all end up in the same colors."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.color import TO_BT709, hdr_to_sdr, write_hdr_lut
from slideshowmaker.ffmpeg_utils import cached_video_color
from tests.test_photo_pipeline import RenderApp


class HdrCurveTest(unittest.TestCase):
    def test_reference_levels(self):
        # Standard HDR signal levels (ITU-R BT.2408): black, and the level of
        # ordinary white, which must come out bright but not clipped.
        for kind, white in (("hlg", 0.75), ("pq", 0.58)):
            with self.subTest(kind):
                self.assertAlmostEqual(hdr_to_sdr((0, 0, 0), kind)[0], 0, delta=0.01)
                level = hdr_to_sdr((white,) * 3, kind)
                self.assertAlmostEqual(min(level), max(level), delta=0.005)   # still neutral
                self.assertTrue(0.9 < level[0] < 1.0, level)

    def test_brighter_in_is_brighter_out(self):
        for kind in ("hlg", "pq"):
            levels = [round(hdr_to_sdr((i / 50,) * 3, kind)[0], 6) for i in range(51)]
            self.assertEqual(levels, sorted(levels))
            self.assertLessEqual(levels[-1], 1.0)


@unittest.skipUnless(shutil.which("ffmpeg") or os.environ.get("REQUIRE_FFMPEG"),
                     "ffmpeg not installed")
class RenderedColorTest(unittest.TestCase):
    COLOR = (200, 60, 40)
    SIZE = 320 * 180

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def ffmpeg(self, *args, data=None):
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], input=data, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace")[-800:])
        return r.stdout

    def source(self, name, vf="null", frames=60, pix_fmt="rgb24", pixel=bytes(COLOR)):
        self.ffmpeg("-f", "rawvideo", "-pix_fmt", pix_fmt, "-s", "320x180", "-r", "30", "-i", "-",
                    "-vf", vf, "-frames:v", str(frames), *(["-crf", "10"] if frames > 1 else []),
                    self.path(name), data=pixel * self.SIZE * frames)
        return self.path(name)

    def assert_color(self, path, seconds):
        for t in seconds:
            # Read it as a player does: an HD video labelled BT.709.
            raw = self.ffmpeg("-ss", str(t), "-i", path, "-frames:v", "1", "-vf",
                              "crop=16:16,scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                              "-f", "rawvideo", "-")
            pixel = tuple(raw[:3])
            for got, want in zip(pixel, self.COLOR):
                self.assertAlmostEqual(got, want, delta=8, msg=f"{pixel} at {t}s")

    def test_photos_and_videos_match(self):
        tagged = "scale=out_color_matrix={0}:out_range=tv,format=yuv420p,setparams=colorspace={0}"
        files = [
            self.source("p.jpg", frames=1),
            self.source("hd.mp4", tagged.format("bt709")),
            self.source("p.png", frames=1),
            self.source("sd.mp4", tagged.format("smpte170m")),
            self.source("full.mp4", "scale=out_color_matrix=bt709:out_range=pc,format=yuvj420p,"
                                    "setparams=colorspace=bt709:range=pc"),
            self.source("unlabelled.mp4", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
                                          "setparams=colorspace=unknown"),
        ]
        self.assertEqual(cached_video_color(files[-1])[0], "unknown")
        for blur in (False, True):
            with self.subTest(blur=blur):
                app = RenderApp(self.path(f"out{blur}.mp4"))
                app.use_blur_bg.set(blur)
                app._do_render(files)
                self.assert_color(app.output_path.get(), [0.3, 1.3, 2, 3, 4, 5.5, 7])
                self.assertEqual(cached_video_color(app.output_path.get()), ("bt709", "bt709", "tv"))

    def test_hdr_video_becomes_sdr(self):
        # COLOR as HLG, worked out from the standard: 203-nit white, BT.2020
        # primaries, inverse display curve, then the HLG signal curve.
        signal = (0.61631, 0.29217, 0.17563)
        pixel = b"".join(round(v * 65535).to_bytes(2, "little") for v in signal)
        hdr = self.source(
            "hdr.mkv", "scale=out_color_matrix=bt2020:out_range=tv,format=yuv420p10le,"
            "setparams=colorspace=bt2020nc:color_primaries=bt2020:color_trc=arib-std-b67",
            pix_fmt="rgb48le", pixel=pixel)
        self.assertEqual(cached_video_color(hdr)[1], "arib-std-b67")
        app = RenderApp(self.path("out.mp4"))
        app._do_render([self.source("p.jpg", frames=1), hdr])
        self.assert_color(app.output_path.get(), [0.3, 1.3, 2.3])

    def test_lut_file_is_usable(self):
        write_hdr_lut(self.path("pq.cube"), "pq", size=5)
        r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=16x16:d=0.1",
                            "-vf", f"format=gbrp10le,lut3d=file=pq.cube,{TO_BT709}", "-f", "null", "-"],
                           cwd=self.dir, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
