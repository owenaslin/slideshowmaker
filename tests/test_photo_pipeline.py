"""Tests for the ffmpeg commands that turn still photos into video pieces.

The command tests are pure logic. The encode tests run real (tiny) encodes and
are skipped when ffmpeg/ffprobe are not on PATH:

    python -m unittest tests.test_photo_pipeline
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.rendering import _frame_count, _photo_cmd, _transition_cmd

ENC = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"]
VF = "scale=160:90,format=yuv420p"


class FrameCountTest(unittest.TestCase):
    def test_exact_and_rounded_down(self):
        self.assertEqual(_frame_count(5.0, 30), 150)
        self.assertEqual(_frame_count(0.7, 30), 21)     # 0.7*30 is just under 21 in binary
        self.assertEqual(_frame_count(2.37, 30), 71)    # 71.1: never outlast the audio

    def test_at_least_one(self):
        self.assertEqual(_frame_count(0.001, 24), 1)


class PhotoCommandTest(unittest.TestCase):
    def test_photo_is_decoded_once(self):
        cmd = _photo_cmd("p.jpg", VF, "30", 5.0, ENC, 2, "o.mkv", None)
        # "-loop 1" would decode and scale the full-size photo for every frame.
        self.assertNotIn("-loop", cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertLess(graph.index("scale="), graph.index("loop="))

    def test_photo_body_is_not_all_keyframes(self):
        # The body is copied into the final file, so all-intra would bloat it.
        self.assertNotIn("-g", _photo_cmd("p.jpg", VF, "30", 5.0, ENC, 2, "o.mkv", "s.mkv"))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class EncodeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def run_cmd(self, cmd):
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        return r.stdout

    def make(self, name, *args):
        self.run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=2", *args, self.path(name)])
        return self.path(name)

    def packets(self, name, stream):
        """Packet timestamps of one stream; empty when it holds no data."""
        out = self.run_cmd(["ffprobe", "-v", "error", "-select_streams", stream,
                            "-show_entries", "packet=pts_time", "-of", "csv=p=0", self.path(name)])
        return [float(x.strip(",")) for x in out.split()]

    def assert_piece(self, name, dur):
        self.assertEqual(len(self.packets(name, "v")), _frame_count(dur, 30))
        audio = self.packets(name, "a")
        self.assertTrue(audio, "piece has no audio samples")
        self.assertAlmostEqual(audio[-1], dur, delta=0.06)

    def test_photo_formats(self):
        for name in ("p.jpg", "p.png", "p.gif"):    # the GIF is animated
            with self.subTest(name):
                args = [] if name.endswith("gif") else ["-frames:v", "1"]
                src = self.make(name, *args)
                self.run_cmd(_photo_cmd(src, VF, "30", 1.5, ENC, 1,
                                        self.path("body.mkv"), self.path("still.mkv")))
                self.assert_piece("body.mkv", 1.5)
                self.assertEqual(len(self.packets("still.mkv", "v")), 1)

    def test_transition_pieces_have_full_length_audio_and_video(self):
        still = self.make("still.mkv", "-frames:v", "1", "-vf", VF, "-c:v", "ffv1")
        clip = self.path("clip.mkv")
        self.run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=2",
                      "-f", "lavfi", "-i", "sine=d=2:r=44100", "-pix_fmt", "yuv420p", *ENC, "-g", "1",
                      "-c:a", "pcm_s16le", "-ac", "2", clip])
        sides = {
            "photo-photo": (still, None, still, True),
            "photo-video": (still, None, clip, False),
            "video-photo": (clip, 1.5, still, True),
            "video-video": (clip, 1.5, clip, False),
        }
        for label, (a, a_start, b, b_still) in sides.items():
            with self.subTest(label):
                self.run_cmd(_transition_cmd(a, a_start, b, b_still, "fade", 0.5, "30",
                                             ENC, 1, self.path("t.mkv")))
                self.assert_piece("t.mkv", 0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
