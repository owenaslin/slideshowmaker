"""Cancelling a render: Create must stay locked until the old render has really
stopped, and the output file must not be touched. No ffmpeg or tkinter needed."""

import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker import rendering


class _Button:
    state = None

    def config(self, state):
        self.state = state


class _Var:
    def __init__(self, v):
        self.v = v

    def get(self):
        return self.v

    def set(self, v):
        self.v = v


class FakeApp(rendering.RenderMixin):
    """A one-photo, two-song render whose ffmpeg calls are only recorded."""

    def __init__(self, cancel_on):
        settings = dict(
            output_path="/nonexistent/out.mp4", fps="30", resolution="", photo_dur=1.0,
            transition_type="None (Cut)", sync_to_beat=False, fit_to_music=False,
            use_blur_bg=False, loop_music=True, use_ducking=True, mute_videos=False)
        for name, value in settings.items():
            setattr(self, name, _Var(value))
        self.music_files = ["a.mp3", "b.mp3"]
        self.captions = {}
        self._rendering = True
        self._ffmpeg_procs, self._procs_lock = [], threading.Lock()
        self._render_btn, self._cancel_btn = _Button(), _Button()
        self._render_btn.state = "disabled"
        self._prog_var = _Var(0)
        self.editing = False
        self.status = ""
        self.queue, self.ran = [], []
        self._cancel_on = cancel_on

    def after(self, _ms, fn):
        self.queue.append(fn)

    def _set_status(self, msg):
        self.status = msg

    def _set_busy(self, on):
        pass

    def _set_editing_enabled(self, on):
        self.editing = on

    def ffmpeg(self, cmd, **_):
        self.ran.append(cmd)
        if self._cancel_on in cmd[-1]:
            self._cancel_render()
        proc = mock.MagicMock(returncode=0, stderr=b"")
        proc.communicate.return_value = ("", "")
        return proc

    def render(self):
        with mock.patch.object(rendering.subprocess, "Popen", self.ffmpeg), \
                mock.patch.object(rendering.subprocess, "run", self.ffmpeg), \
                mock.patch.object(rendering, "detect_video_encoder", return_value="libx264"), \
                mock.patch.object(rendering, "cached_audio_duration", return_value=5.0), \
                mock.patch.object(rendering, "peek_audio_duration", return_value=5.0):
            self._render_thread(["a.jpg"], None, 5.0)


class CancelTest(unittest.TestCase):
    def check(self, cancel_on):
        app = FakeApp(cancel_on)
        app.render()
        self.assertTrue(any(cancel_on in c[-1] for c in app.ran), "never reached that step")
        self.assertNotIn("/nonexistent/out.mp4", [c[-1] for c in app.ran])
        self.assertEqual((app._render_btn.state, app.editing), ("disabled", False))
        with mock.patch.dict(sys.modules, {"tkinter": mock.MagicMock()}):
            while app.queue:
                app.queue.pop(0)()
        self.assertEqual((app._render_btn.state, app.editing), ("normal", True))
        self.assertEqual(app.status, "Cancelled.")
        self.assertFalse(any(os.path.exists(c[-1]) for c in app.ran), "temp file left behind")

    def test_while_encoding_clips(self):
        self.check("clip_00000")

    def test_while_joining_clips(self):
        self.check("tmp_video")

    def test_while_preparing_the_playlist(self):
        self.check(".m4a")


if __name__ == "__main__":
    unittest.main(verbosity=2)
