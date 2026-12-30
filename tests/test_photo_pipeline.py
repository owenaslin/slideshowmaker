"""Tests for the ffmpeg commands that turn photos and clips into video pieces.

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

from slideshowmaker.rendering import _frame_count, _photo_cmd, _transition_cmd, _video_cmd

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

    def frames(self, name):
        out = self.run_cmd(["ffprobe", "-v", "error", "-select_streams", "v",
                            "-show_entries", "packet=pts_time", "-of", "csv=p=0", self.path(name)])
        return len(out.split())

    def audio_seconds(self, name):
        """Length of sound actually stored (not just the declared duration)."""
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", self.path(name), "-map", "0:a:0",
                            "-f", "s16le", "-ac", "1", "-ar", "44100", "-"], capture_output=True)
        return len(r.stdout) / 2 / 44100

    def assert_piece(self, name, dur):
        self.assertEqual(self.frames(name), _frame_count(dur, 30))
        self.assertAlmostEqual(self.audio_seconds(name), dur, delta=0.01)

    def test_photo_formats(self):
        for name in ("p.jpg", "p.png", "p.gif"):    # the GIF is animated
            with self.subTest(name):
                args = [] if name.endswith("gif") else ["-frames:v", "1"]
                src = self.make(name, *args)
                self.run_cmd(_photo_cmd(src, VF, "30", 1.5, ENC, 1,
                                        self.path("body.mkv"), self.path("still.mkv")))
                self.assert_piece("body.mkv", 1.5)
                self.assertEqual(self.frames("still.mkv"), 1)

    def make_clip(self, name, video_dur=2, audio_dur=2):
        """A 60 fps clip, like a phone's; audio_dur=None leaves it silent."""
        audio = ["-f", "lavfi", "-i", f"sine=d={audio_dur}:r=48000"] if audio_dur else []
        self.run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=s=320x180:r=60:d={video_dur}",
                      *audio, "-pix_fmt", "yuv420p", *ENC, self.path(name)])
        return self.path(name)

    def test_video_pieces_have_exact_lengths(self):
        cases = {"normal": (2, 2), "silent": (2, None), "picture ends early": (1.6, 2),
                 "sound ends early": (2, 1.4)}
        for label, (video_dur, audio_dur) in cases.items():
            with self.subTest(label):
                src = self.make_clip("src.mp4", video_dur, audio_dur)
                self.run_cmd(_video_cmd(src, VF, "30", 2.0, 0.5, audio_dur is not None, ENC, 1,
                                        self.path("body.mkv"), self.path("head.mkv"), self.path("tail.mkv")))
                self.assert_piece("body.mkv", 1.0)
                self.assert_piece("head.mkv", 0.5)
                self.assert_piece("tail.mkv", 0.5)

    def test_video_used_up_by_its_transitions(self):
        src = self.make_clip("src.mp4", 1, 1)
        self.run_cmd(_video_cmd(src, VF, "30", 1.0, 0.5, True, ENC, 1,
                                None, self.path("head.mkv"), self.path("tail.mkv")))
        self.assert_piece("head.mkv", 0.5)
        self.assert_piece("tail.mkv", 0.5)

    def test_transition_pieces_have_full_length_audio_and_video(self):
        still = self.make("still.mkv", "-frames:v", "1", "-vf", VF, "-c:v", "ffv1")
        clip = self.path("clip.mkv")
        self.run_cmd(_video_cmd(self.make_clip("src.mp4"), VF, "30", 2.0, 0.5, True, ENC, 1,
                                None, clip, None))
        for a, b in ((still, still), (still, clip), (clip, still), (clip, clip)):
            with self.subTest(a=os.path.basename(a), b=os.path.basename(b)):
                self.run_cmd(_transition_cmd(a, a is still, b, b is still, "fade", 0.5, "30",
                                             ENC, 1, self.path("t.mkv")))
                self.assert_piece("t.mkv", 0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
