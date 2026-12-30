"""Unit tests for the slideshow timing model: per-clip durations, crossfade
padding, and the fit-to-music solver.

Pure logic only — no ffmpeg/ffprobe and no disk access (image paths are matched
by extension), so these run anywhere with just the standard library:

    python -m unittest discover -s tests      # everything, from the repo root
    python tests/test_timing.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.rendering import RenderMixin


class _Var:
    """Minimal stand-in for a tk variable."""

    def __init__(self, val):
        self._v = val

    def get(self):
        return self._v

    def set(self, v):
        self._v = v


class FakeApp(RenderMixin):
    """RenderMixin with just the attributes the timing methods read."""

    def __init__(self, *, photo_dur=5.0, transition="Crossfade", t_dur=1.0,
                 sync=False, fit=False, music=(), bpm=120.0, music_total=0.0):
        self.photo_dur       = _Var(photo_dur)
        self.transition_type = _Var(transition)
        self.transition_dur  = _Var(t_dur)
        self.sync_to_beat    = _Var(sync)
        self.fit_to_music    = _Var(fit)
        self.music_files     = list(music)
        self.cached_bpm      = bpm
        self._music_total_val = music_total

    # Override so the solver doesn't need ffprobe/real audio files.
    def _music_total(self):
        return self._music_total_val


IMG = ["a.jpg", "b.png", "c.jpeg", "d.jpg", "e.png", "f.jpg"]


class ClipDurationsTest(unittest.TestCase):
    def test_no_transition_unpadded(self):
        durs, t = FakeApp(transition="None (Cut)")._clip_durations(IMG[:3], None, 5.0)
        self.assertEqual(durs, [5.0, 5.0, 5.0])
        self.assertEqual(t, 0.0)

    def test_crossfade_pads_borders(self):
        # interior photo padded 2x, the two ends padded 1x each
        durs, t = FakeApp()._clip_durations(IMG[:3], None, 5.0)
        self.assertEqual(durs, [6.0, 7.0, 6.0])
        self.assertEqual(t, 1.0)

    def test_single_clip_no_padding(self):
        durs, t = FakeApp()._clip_durations(IMG[:1], None, 5.0)
        self.assertEqual(durs, [5.0])

    def test_title_image_treated_as_padded_image(self):
        durs, t = FakeApp()._clip_durations(IMG[:2], "title.jpg", 3.0)
        self.assertEqual(durs, [4.0, 7.0, 6.0])

    def test_transition_capped_to_half_shortest_clip(self):
        # photo_dur 1.0 with a requested 3.0s transition -> capped at 0.5
        durs, t = FakeApp(photo_dur=1.0, t_dur=3.0)._clip_durations(IMG[:3], None, 1.0)
        self.assertEqual(t, 0.5)

    def test_every_photo_on_screen_for_full_duration(self):
        # After trimming the crossfade overlap off each border, each image's
        # visible "body" should equal the set photo duration.
        photo = 5.0
        durs, t = FakeApp()._clip_durations(IMG[:4], None, photo)
        n = len(durs)
        for i in range(n):
            start = 0.0 if i == 0 else t
            end = durs[i] if i == n - 1 else durs[i] - t
            self.assertAlmostEqual(end - start, photo, places=6)


def _timeline_total(app, files, title=None, title_dur=5.0, photo_dur=None):
    durs, t = app._clip_durations(files, title, title_dur, photo_dur=photo_dur)
    num_trans = max(0, len(durs) - 1) if t > 0 else 0
    return sum(durs) - num_trans * t


class FitToMusicTest(unittest.TestCase):
    def test_fit_all_images_hits_target(self):
        app = FakeApp(fit=True, music=["s.mp3"], music_total=30.0)
        p = app._fit_photo_dur(IMG[:5], None, 5.0)
        # total = n*P + (n-1)*t  ->  P = (30 - 4) / 5 = 5.2
        self.assertAlmostEqual(p, 5.2, places=2)
        self.assertAlmostEqual(_timeline_total(app, IMG[:5], photo_dur=p), 30.0, places=1)

    def test_fit_no_transition_hits_target(self):
        app = FakeApp(fit=True, transition="None (Cut)", music=["s.mp3"], music_total=30.0)
        p = app._fit_photo_dur(IMG[:6], None, 5.0)
        self.assertAlmostEqual(p, 5.0, places=2)

    def test_fit_with_no_music_returns_manual(self):
        app = FakeApp(fit=True, photo_dur=4.0, music_total=0.0)
        self.assertEqual(app._fit_photo_dur(IMG[:3], None, 5.0), 4.0)

    def test_fit_with_no_photos_returns_manual(self):
        # Title image is not stretchable (uses its own duration); no real photos.
        app = FakeApp(fit=True, photo_dur=4.0, music=["s.mp3"], music_total=30.0)
        self.assertEqual(app._fit_photo_dur([], "title.jpg", 5.0), 4.0)

    def test_effective_dur_respects_toggle(self):
        off = FakeApp(fit=False, photo_dur=4.0, music=["s.mp3"], music_total=30.0)
        self.assertEqual(off._effective_photo_dur(IMG[:5], None, 5.0), 4.0)
        on = FakeApp(fit=True, photo_dur=4.0, music=["s.mp3"], music_total=30.0)
        self.assertAlmostEqual(on._effective_photo_dur(IMG[:5], None, 5.0), 5.2, places=2)

    def test_fit_clamps_to_bounds(self):
        # Absurdly long music with one photo clamps at the 120s ceiling.
        app = FakeApp(fit=True, music=["s.mp3"], music_total=100000.0)
        self.assertEqual(app._fit_photo_dur(IMG[:1], None, 5.0), 120.0)


class PlaylistApp(RenderMixin):
    """RenderMixin with fixed song lengths instead of probed files."""

    def __init__(self, durs, *, crossfade=True, xf=2.0):
        self._durs = list(durs)
        self.crossfade_songs     = _Var(crossfade)
        self.crossfade_songs_dur = _Var(xf)

    def _song_durations(self):
        return list(self._durs)


class PlaylistLengthTest(unittest.TestCase):
    def test_each_join_overlaps_by_the_crossfade(self):
        self.assertEqual(PlaylistApp([60, 50, 40])._music_total(), 146.0)

    def test_no_overlap_when_off_or_single_song(self):
        self.assertEqual(PlaylistApp([60, 50], crossfade=False)._music_total(), 110)
        self.assertEqual(PlaylistApp([60])._music_total(), 60)
        self.assertEqual(PlaylistApp([])._music_total(), 0.0)

    def test_crossfade_capped_by_shortest_song(self):
        self.assertAlmostEqual(PlaylistApp([60, 2])._crossfade_dur(), 0.9)

    def test_crossfade_has_a_floor(self):
        self.assertEqual(PlaylistApp([60, 50], xf=0)._crossfade_dur(), 0.1)


class SkipNameListTest(unittest.TestCase):
    def test_lists_names_and_caps(self):
        self.assertEqual(RenderMixin._skip_name_list(["/x/a.jpg"]), "  • a.jpg")
        lines = RenderMixin._skip_name_list([f"/x/{i}.jpg" for i in range(12)]).splitlines()
        self.assertEqual(len(lines), 11)
        self.assertEqual(lines[-1], "  … and 2 more")


if __name__ == "__main__":
    unittest.main(verbosity=2)
