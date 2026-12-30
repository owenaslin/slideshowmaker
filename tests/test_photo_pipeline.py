"""Tests for the ffmpeg commands that turn photos and clips into video pieces.

The command tests are pure logic. The encode tests run real (tiny) encodes and
are skipped without ffmpeg, unless REQUIRE_FFMPEG is set (as in CI):

    python -m unittest tests.test_photo_pipeline
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker import rendering
from slideshowmaker.rendering import (
    RenderMixin, _frame_count, _photo_cmd, _transition_cmd, _video_cmd,
)

ENC = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"]
VF = "scale=160:90,format=yuv420p"


class _Var:
    def __init__(self, val):
        self._v = val

    def get(self):
        return self._v

    def set(self, v):
        self._v = v


class RenderApp(RenderMixin):
    """RenderMixin with the app state a full render reads, and no window."""

    def __init__(self, output="", music=()):
        settings = dict(
            output_path=output, fps="30", resolution="1280x720  (720p landscape)",
            video_encoder="Software", video_quality="Fast", _prog_var=0,
            transition_type="Crossfade", transition_dur=0.5, photo_dur=1.0,
            sync_to_beat=False, fit_to_music=False, use_blur_bg=True,
            mute_videos=False, use_ducking=True, loop_music=True,
            fade_music_out=True, fade_music_dur=1.0,
            crossfade_songs=True, crossfade_songs_dur=0.5,
        )
        for name, val in settings.items():
            setattr(self, name, _Var(val))
        self.music_files = list(music)
        self.captions = {}
        self._encoder = "libx264"
        self._rendering = True
        self._ffmpeg_procs = []
        self._procs_lock = threading.Lock()

    def after(self, _ms, fn):
        fn()

    def _set_status(self, _text):
        pass

    def _set_busy(self, _busy):
        pass


class HardwareDecodeTest(unittest.TestCase):
    CMD = ["ffmpeg", "-y", "-i", "clip.mov", "out.mkv"]

    def runs(self, encoder, exit_codes):
        """The commands _run_video issues when they end with `exit_codes`."""
        app = RenderApp()
        app._encoder = encoder
        results = [(rc, "") for rc in exit_codes]
        with mock.patch.object(rendering, "HW_DECODE_ARGS", ["-hwaccel", "test"]), \
                mock.patch.object(app, "_run_proc", side_effect=results) as run:
            app._run_video(self.CMD, ".", "failed")
        return [c.args[0] for c in run.call_args_list]

    def test_gpu_used_with_hardware_encoder(self):
        self.assertEqual(self.runs("h264_qsv", [0]),
                         [["ffmpeg", "-hwaccel", "test", *self.CMD[1:]]])

    def test_falls_back_to_software(self):
        self.assertEqual(self.runs("h264_qsv", [1, 0])[-1], self.CMD)

    def test_cancelled_clip_is_not_retried(self):
        app = RenderApp()
        app._encoder = "h264_qsv"

        def cancelled(*_):
            app._rendering = False
            return 1, ""
        with mock.patch.object(rendering, "HW_DECODE_ARGS", ["-hwaccel", "test"]), \
                mock.patch.object(app, "_run_proc", side_effect=cancelled) as run:
            app._run_video(self.CMD, ".", "failed")
        self.assertEqual(run.call_count, 1)

    def test_software_setting_skips_gpu(self):
        self.assertEqual(self.runs("libx264", [0]), [self.CMD])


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


@unittest.skipUnless(shutil.which("ffmpeg") or os.environ.get("REQUIRE_FFMPEG"),
                     "ffmpeg not installed")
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

    def test_unusable_gpu_still_renders_clip(self):
        # The real arguments on Windows; elsewhere, ones that cannot work.
        args = rendering.HW_DECODE_ARGS or ["-hwaccel", "d3d11va", "-max_error_rate", "0"]
        app = RenderApp()
        app._encoder = "h264_qsv"
        cmd = _video_cmd(self.make_clip("src.mp4"), VF, "30", 2.0, 0.5, True, ENC, 1,
                         self.path("body.mkv"), None, self.path("tail.mkv"))
        with mock.patch.object(rendering, "HW_DECODE_ARGS", args):
            app._run_video(cmd, self.dir, "failed")
        self.assert_piece("body.mkv", 1.5)
        self.assert_piece("tail.mkv", 0.5)

    def test_full_render_keeps_its_whole_length(self):
        photo = self.make("p.jpg", "-frames:v", "1")
        clip = self.make_clip("src.mp4")
        music = self.path("m.mp3")
        self.run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=d=3", music])
        # Crossfades overlap a video's own footage: 1 + (2 - 2*0.5) + 1 s, + 2 * 0.5 s.
        expected = 4.0
        for label, tracks in (("silent", ()), ("music", (music,)), ("playlist", (music, music))):
            with self.subTest(label):
                out = self.path(f"{label}.mp4")
                RenderApp(out, tracks)._do_render([photo, clip, photo])
                self.assertEqual(self.frames(out), 120)
                self.assertAlmostEqual(self.audio_seconds(out), expected, delta=0.06)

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
