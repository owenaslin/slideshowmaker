"""Unit tests for list reordering and for the per-file state (captions, invalid
marks) that has to follow files in and out of the media list. tkinter is stubbed
when it isn't installed; no window is ever created."""

import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slideshowmaker.helpers import ext_pattern, shift_items

try:
    from slideshowmaker import media
except ImportError:
    with mock.patch.dict(sys.modules, {"tkinter": mock.MagicMock()}):
        from slideshowmaker import media


class ShiftItemsTest(unittest.TestCase):
    def check(self, sel, step, order, moved):
        items = list("abcde")
        self.assertEqual(shift_items(items, sel, step), moved)
        self.assertEqual("".join(items), order)

    def test_moves_blocks_and_split_selections(self):
        self.check([1, 2], -1, "bcade", [0, 1])
        self.check([1, 2], 1, "adbce", [2, 3])
        self.check([1, 3], -1, "badce", [0, 2])
        self.check([1, 3], 1, "acbed", [2, 4])

    def test_no_move_when_empty_or_at_the_end(self):
        self.check([], -1, "abcde", [])
        self.check([0, 2], -1, "abcde", [])
        self.check([2, 4], 1, "abcde", [])

    def test_ext_pattern(self):
        self.assertEqual(ext_pattern({".png", ".jpg"}), "*.jpg *.png")


class _Listbox:
    def __init__(self):
        self.sel = []

    def curselection(self):
        return tuple(self.sel)

    def selection_clear(self, *_):
        self.sel = []

    def selection_set(self, i):
        self.sel.append(i)

    def see(self, _):
        pass


class FakeApp(media.MediaMixin):
    def __init__(self, files):
        self.media_files = list(files)
        self.captions = {p: f"caption {p}" for p in files}
        self._invalid_files = set(files)
        self._media_clipboard = []
        self._listbox = _Listbox()
        self.refreshes = 0

    def _refresh_list(self):
        self.refreshes += 1

    def _set_status(self, msg):
        pass


class FileStateTest(unittest.TestCase):
    def test_remove_forgets_only_the_removed_files(self):
        app = FakeApp("abc")
        app._listbox.sel = [0, 2]
        app._remove_selected()
        self.assertEqual(app.media_files, ["b"])
        self.assertEqual(set(app.captions), {"b"})
        self.assertEqual(app._invalid_files, {"b"})

    def test_clear_forgets_everything(self):
        app = FakeApp("abc")
        with mock.patch.object(media.messagebox, "askyesno", return_value=True):
            app._clear_all()
        self.assertEqual((app.media_files, app.captions, app._invalid_files), ([], {}, set()))

    def test_cut_and_paste_keeps_caption_and_mark(self):
        app = FakeApp("abc")
        app._listbox.sel = [0]
        app._cut_selected()
        app._paste_clipboard()
        self.assertEqual(app.media_files, ["b", "c", "a"])
        self.assertEqual(set(app.captions), set("abc"))
        self.assertEqual(app._invalid_files, set("abc"))

    def test_second_cut_forgets_the_unpasted_first(self):
        app = FakeApp("abc")
        for _ in range(2):
            app._listbox.sel = [0]
            app._cut_selected()
        self.assertEqual(set(app.captions), {"b", "c"})

    def test_probe_result_sets_and_clears_the_mark(self):
        app = FakeApp("ab")
        app._set_file_valid("a", True)
        self.assertEqual(app._invalid_files, {"b"})
        app._set_file_valid("a", True)               # unchanged: no redraw
        self.assertEqual(app.refreshes, 1)
        app._set_file_valid("a", False)
        self.assertEqual(app._invalid_files, {"a", "b"})

    def test_late_probe_result_for_a_removed_file_is_ignored(self):
        app = FakeApp("a")
        app._set_file_valid("gone", False)
        self.assertNotIn("gone", app._invalid_files)


class ValidatingApp(FakeApp):
    """Queues after() callbacks, as Tk does, until the test drains them."""

    def __init__(self, files, on_probe=lambda: None):
        super().__init__(files)
        self._invalid_files = set()
        self._validation_stop = threading.Event()
        self._on_probe = on_probe
        self.queue, self.statuses = [], []

    def after(self, _ms, fn):
        self.queue.append(fn)

    def _set_status(self, msg):
        self.statuses.append(msg)

    def _probe_file(self, path):
        self._on_probe()
        return False

    def validate(self):
        self._validate_files_async(list(self.media_files))
        for t in threading.enumerate():
            if t is not threading.current_thread():
                t.join(5)
        while self.queue:
            self.queue.pop(0)()


class ValidationTest(unittest.TestCase):
    def test_summary_counts_files_marked_by_the_last_probes(self):
        app = ValidatingApp("ab")
        app.validate()
        self.assertEqual(app._invalid_files, {"a", "b"})
        self.assertIn("2 invalid", app.statuses[-1])

    def test_file_cut_while_being_probed_is_still_marked(self):
        def cut():
            app._listbox.sel = [0]
            app._cut_selected()
        app = ValidatingApp("a", on_probe=cut)
        app.validate()
        app._paste_clipboard()
        self.assertEqual((app.media_files, app._invalid_files), (["a"], {"a"}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
