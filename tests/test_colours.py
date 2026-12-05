"""Named colours: useful when right, silent when unsure."""
import unittest

from samhati import colours


class TestNames(unittest.TestCase):
    def test_an_exact_token_is_named(self):
        self.assertEqual(colours.name_for("#0072f5"), "Geekblue")
        self.assertEqual(colours.name_for("#0072F5"), "Geekblue", "case must not matter")

    def test_a_short_hex_is_understood(self):
        self.assertEqual(colours.name_for("#fff"), colours.name_for("#ffffff"))

    def test_a_nearby_colour_is_named(self):
        # one channel off from #0072f5 by two units
        self.assertEqual(colours.name_for("#0072f7"), "Geekblue")

    def test_a_colour_far_from_any_token_is_not_named(self):
        self.assertEqual(colours.name_for("#ff0000"), "",
                         "red is not close to anything in the table")

    def test_nonsense_is_not_named(self):
        for value in ("", "not-a-colour", "#12", "#gggggg", None):
            self.assertEqual(colours.name_for(value), "", repr(value))

    def test_describe_shows_both(self):
        self.assertEqual(colours.describe("#0072f5"), "#0072f5 (Geekblue)")
        self.assertEqual(colours.describe("#ff0000"), "#ff0000")

    def test_the_table_is_vendored_data_not_a_guess(self):
        table = colours.table()
        self.assertGreater(len(table), 50)
        self.assertEqual(table["#0072f5"], "Geekblue")


class TestIntegration(unittest.TestCase):
    def test_the_design_document_names_its_palette(self):
        from pathlib import Path
        import tempfile
        from samhati import webclone

        with tempfile.TemporaryDirectory() as d:
            page = Path(d) / "a.html"
            page.write_text("<html><head><style>body{background:#0072f5}</style></head>"
                            "<body><h1>x</h1></body></html>")
            tokens = webclone.extract_tokens(page.read_text())
            self.assertIn("#0072f5", tokens["colors"])
            described = [colours.describe(c) for c in tokens["colors"]]
        self.assertTrue(any("Geekblue" in c for c in described), described)


if __name__ == "__main__":
    unittest.main()
