"""The Quran videos must draw tanween as in the printed Mushaf, without an extra small meem."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "bot"))
import render

FATHATAN, DAMMATAN, KASRATAN, HIGH, LOW = "\u064B", "\u064C", "\u064D", "\u06E2", "\u06ED"


class Marks(unittest.TestCase):
    def test_open_tanween_has_no_meem(self):
        for stored, drawn in ((FATHATAN + LOW, "\u08F0"), (DAMMATAN + LOW, "\u08F1"), (KASRATAN + HIGH, "\u08F2")):
            self.assertEqual(render.mushaf_marks("م" + stored), "م" + drawn)

    def test_real_meem_before_ba_stays(self):
        for stored, drawn in ((FATHATAN + HIGH, "\u064E" + HIGH), (DAMMATAN + HIGH, "\u064F" + HIGH),
                              (KASRATAN + LOW, "\u0650" + LOW)):
            self.assertEqual(render.mushaf_marks("م" + stored + " ب"), "م" + drawn + " ب")

    def test_other_text_is_untouched(self):
        for text in ("بِسْمِ ٱللَّهِ", "مِنۢ بَعْدِ", "عَلِيمًا"):
            self.assertEqual(render.mushaf_marks(text), text)


if __name__ == "__main__":
    unittest.main()
