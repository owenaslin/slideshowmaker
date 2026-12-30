"""A finished video must be exactly as long as its timeline, however many pieces
it is joined from: the music's fade-out is placed by the timeline, so any extra
length plays in silence. Renders real videos, so it needs ffmpeg: skipped without
it, unless REQUIRE_FFMPEG is set (as in CI), when it fails."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker import rendering
from tests.test_cancel import FakeApp, _Var

PHOTOS = 24


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def _length(path, stream):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", f"{stream}:0",
         "-show_entries", "stream=duration", "-of", "csv=p=0", path],
        capture_output=True, text=True, check=True).stdout
    return float(out)


@unittest.skipUnless(shutil.which("ffmpeg") or os.environ.get("REQUIRE_FFMPEG"),
                     "ffmpeg not installed")
class RenderLengthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.photo = os.path.join(cls.dir, "photo.jpg")
        cls.song = os.path.join(cls.dir, "song.wav")
        _ffmpeg("-f", "lavfi", "-i", "color=teal:size=64x36", "-frames:v", "1", cls.photo)
        _ffmpeg("-f", "lavfi", "-i", "sine=300:duration=3", cls.song)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def check(self, transition, photo_dur, music=True):
        app = FakeApp("never cancelled")
        app.output_path = _Var(os.path.join(self.dir, "out.mp4"))
        app.resolution = _Var("")
        app.photo_dur = _Var(photo_dur)
        app.transition_type, app.transition_dur = _Var(transition), _Var(0.2)
        app.music_files = [self.song] if music else []
        with mock.patch.object(rendering, "detect_video_encoder", return_value="libx264"), \
                mock.patch.dict(rendering.RES_VALUES, {"": "64:36"}):
            app._do_render([self.photo] * PHOTOS)
        joins = 0 if transition == "None (Cut)" else PHOTOS - 1
        expected = PHOTOS * photo_dur + joins * 0.2
        for stream in "va":
            self.assertAlmostEqual(_length(app.output_path.get(), stream), expected,
                                   delta=0.1, msg=stream)

    def test_whole_frame_photos(self):
        for transition in ("Crossfade", "Dip to Black", "None (Cut)"):
            with self.subTest(transition):
                self.check(transition, 0.5)

    def test_photos_that_are_not_a_whole_number_of_frames(self):
        # As fit-to-music and beat-sync produce.
        for transition in ("Crossfade", "None (Cut)"):
            with self.subTest(transition):
                self.check(transition, 0.512)

    def test_without_music(self):
        self.check("Crossfade", 0.5, music=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
