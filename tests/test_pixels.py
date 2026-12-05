"""Pixel fidelity: rendered in a real browser, compared by real arithmetic.

Skipped where there is no browser or no Pillow — the feature reports that absence at
runtime, so a skip here is the same answer the tool would give.
"""
import tempfile
import unittest
from pathlib import Path

from samhati import pixels

PAGE = """<!doctype html><html><body style="margin:0;background:#0d1117">
<h1 style="color:%s;font:48px sans-serif;padding:40px">Acme Store</h1>
</body></html>"""


def ready():
    return pixels.available()["ok"]


@unittest.skipUnless(ready(), "needs a headless browser and Pillow")
class TestCompare(unittest.TestCase):
    def _page(self, root, name, colour):
        path = root / name
        path.write_text(PAGE % colour)
        return path

    def test_a_page_against_itself_is_a_hundred_percent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            page = self._page(root, "a.html", "#3fb950")
            result = pixels.compare_targets(str(page), str(page), width=400, height=200)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["match_pct"], 100.0)
        self.assertEqual(result["differing_pixels"], 0)

    def test_a_colour_change_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a = self._page(root, "a.html", "#3fb950")
            b = self._page(root, "b.html", "#f85149")
            result = pixels.compare_targets(str(a), str(b), width=400, height=200)
        self.assertTrue(result["ok"], result)
        self.assertLess(result["match_pct"], 100.0)
        self.assertGreater(result["differing_pixels"], 100)

    def test_a_moved_element_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a = root / "a.html"
            a.write_text('<!doctype html><body style="margin:0"><p style="padding:10px">x</p>')
            b = root / "b.html"
            b.write_text('<!doctype html><body style="margin:0"><p style="padding:90px">x</p>')
            result = pixels.compare_targets(str(a), str(b), width=300, height=200)
        self.assertLess(result["match_pct"], 100.0, "a moved element was not noticed")

    def test_a_diff_image_is_written(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a = self._page(root, "a.html", "#3fb950")
            b = self._page(root, "b.html", "#f85149")
            diff = root / "out" / "diff.png"
            result = pixels.compare_targets(str(a), str(b), width=400, height=200,
                                            diff_out=diff)
            self.assertTrue(diff.is_file())
        self.assertEqual(result["diff_path"], str(diff))

    def test_different_sizes_compare_over_the_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a = self._page(root, "a.html", "#3fb950")
            first = pixels.screenshot(str(a), width=400, height=200)
            second = pixels.screenshot(str(a), width=300, height=150)
            result = pixels.compare(first["path"], second["path"])
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["identical_size"])
        self.assertLessEqual(result["width"], 300)
        self.assertLessEqual(result["height"], 150)


class TestAvailability(unittest.TestCase):
    def test_absence_is_reported_with_a_fix(self):
        import unittest.mock as mock
        with mock.patch.object(pixels, "browser", return_value=None), \
             mock.patch.object(pixels, "pillow", return_value=False):
            info = pixels.available()
        self.assertFalse(info["ok"])
        self.assertEqual(len(info["missing"]), 2)
        for item in info["missing"]:
            self.assertTrue(item["fix"])

    def test_render_explains_absence(self):
        text = pixels.render({"ok": False, "error": "pixel comparison is unavailable",
                              "missing": [{"what": "a headless browser",
                                           "fix": "install chromium"}]})
        self.assertIn("unavailable", text)
        self.assertIn("install chromium", text)

    def test_a_missing_file_is_reported_not_raised(self):
        result = pixels.screenshot("/definitely/not/here.html")
        if not result["ok"]:
            self.assertTrue(result["error"])
        else:                                   # a browser rendered an error page
            self.assertTrue(Path(result["path"]).is_file())

    def test_the_render_says_what_pixels_cannot_tell_you(self):
        text = pixels.render({"ok": True, "width": 10, "height": 10, "match_pct": 99.0,
                              "differing_pixels": 1, "mean_delta": 0.1, "tolerance": 16,
                              "identical_size": True})
        self.assertIn("screen reader", text)


if __name__ == "__main__":
    unittest.main()
