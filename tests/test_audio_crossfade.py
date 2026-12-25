"""Transition pieces must carry exactly as much audio as video. Needs ffmpeg:
skipped without it, unless REQUIRE_FFMPEG is set (as in CI), when it fails."""

import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.rendering import _audio_crossfade


@unittest.skipUnless(shutil.which("ffmpeg") or os.environ.get("REQUIRE_FFMPEG"),
                     "ffmpeg not installed")
class AudioCrossfadeTest(unittest.TestCase):
    def test_inputs_as_long_as_the_fade_keep_full_length(self):
        for dur in (0.1, 1.0, 3.0):
            with self.subTest(dur=dur):
                src = ["-f", "lavfi", "-t", str(dur), "-i"]
                r = subprocess.run(
                    ["ffmpeg", "-v", "error",
                     *src, "sine=300:sample_rate=44100", *src, "sine=700:sample_rate=44100",
                     "-filter_complex", _audio_crossfade(dur), "-map", "[a]",
                     "-ac", "1", "-f", "s16le", "-"],
                    capture_output=True, check=True)
                self.assertAlmostEqual(len(r.stdout) / 2 / 44100, dur, places=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
