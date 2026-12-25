"""The non-GUI modules must import on a Python without tkinter."""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ImportTest(unittest.TestCase):
    def test_logic_modules_do_not_need_tkinter(self):
        code = ("import sys; sys.modules['tkinter'] = None\n"   # makes imports fail
                "import slideshowmaker.rendering, slideshowmaker.ffmpeg_utils\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
