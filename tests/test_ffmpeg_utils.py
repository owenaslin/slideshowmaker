"""Unit tests for encoder arguments and probe caching. No ffmpeg needed."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker import ffmpeg_utils as fu


class EncoderArgsTest(unittest.TestCase):
    def test_software_balanced(self):
        self.assertEqual(
            fu.encoder_video_args("libx264", "Balanced"),
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])

    def test_every_encoder_and_tier_is_fully_substituted(self):
        for enc in fu._ENCODER_SPECS:
            for tier in fu.QUALITY_TIERS:
                with self.subTest(encoder=enc, tier=tier):
                    args = fu.encoder_video_args(enc, tier)
                    self.assertEqual(args[:2], ["-c:v", enc])
                    self.assertNotIn("{", "".join(args))

    def test_unknown_tier_and_encoder_fall_back(self):
        self.assertEqual(fu.encoder_video_args("h264_nvenc", "Nope"),
                         fu.encoder_video_args("h264_nvenc", "Balanced"))
        self.assertEqual(fu.encoder_video_args("nope", "Fast"),
                         fu.encoder_video_args("libx264", "Fast"))
        self.assertEqual(fu.encoder_sessions("nope"), fu.encoder_sessions("libx264"))

    def test_hardware_sessions_are_limited(self):
        for enc in fu._HW_CANDIDATES:
            self.assertLess(fu.encoder_sessions(enc), fu.encoder_sessions("libx264"))


class ProbeCacheTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, self.path)

    def test_reprobes_only_when_mtime_changes(self):
        with mock.patch.object(fu, "ffprobe_duration", side_effect=[3.0, 7.0]) as probe:
            os.utime(self.path, (1000, 1000))
            self.assertEqual(fu.cached_duration(self.path), 3.0)
            self.assertEqual(fu.cached_duration(self.path), 3.0)
            self.assertEqual(probe.call_count, 1)
            os.utime(self.path, (2000, 2000))
            self.assertEqual(fu.cached_duration(self.path), 7.0)

    def test_audio_duration_falls_back_and_peek_never_probes(self):
        with mock.patch.object(fu, "ffprobe_accurate_audio_duration", return_value=0.0), \
                mock.patch.object(fu, "ffprobe_duration", return_value=9.0) as est:
            self.assertIsNone(fu.peek_audio_duration(self.path))
            est.assert_not_called()
            self.assertEqual(fu.cached_audio_duration(self.path), 9.0)
            self.assertEqual(fu.peek_audio_duration(self.path), 9.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
